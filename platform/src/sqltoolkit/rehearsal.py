"""Execute generated DDL only against a fresh, isolated target."""

from contextlib import contextmanager, closing
import json
import os
import re
import secrets
import sqlite3
import subprocess
import time
import uuid

from .catalog import PG_SQL, SQLSERVER_SQL, MAX_OUTPUT, inventory

IMAGES = {
    "postgres": re.compile(r"(?:docker\.io/library/)?postgres(?::[a-zA-Z0-9._-]+|@sha256:[0-9a-f]{64})"),
    "sqlserver": re.compile(r"mcr\.microsoft\.com/mssql/server(?::[a-zA-Z0-9._-]+|@sha256:[0-9a-f]{64})"),
}
SQLCMD = "/opt/mssql-tools18/bin/sqlcmd"


def docker(*args: str, data: bytes = b"", environment=None, timeout: int = 30) -> subprocess.CompletedProcess:
    try:
        return subprocess.run(
            ["docker", *args], input=data, capture_output=True, env=environment, timeout=timeout,
        )
    except subprocess.TimeoutExpired as exc:
        raise ValueError(f"Docker {args[0]} exceeded {timeout} seconds") from exc


@contextmanager
def isolated_server(engine: str, image: str):
    if not IMAGES[engine].fullmatch(image):
        raise ValueError("Select an explicit official PostgreSQL or Microsoft SQL Server image")
    inspected = docker("image", "inspect", "--format", "{{.Id}}", image)
    if inspected.returncode:
        raise ValueError("The chosen image must already be present in the Docker daemon")
    image_id = inspected.stdout.decode().strip()
    if not re.fullmatch(r"sha256:[0-9a-f]{64}", image_id):
        raise ValueError("Docker returned an invalid image identifier")

    container = "sqltoolkit-review-" + uuid.uuid4().hex
    if engine == "postgres":
        values = {"POSTGRES_HOST_AUTH_METHOD": "trust", "POSTGRES_DB": "review"}
    else:
        password = secrets.token_urlsafe(27) + "Aa4!"
        values = {
            "MSSQL_SA_PASSWORD": password, "SQLCMDPASSWORD": password,
            "MSSQL_PID": "Developer", "ACCEPT_EULA": "Y",
        }
    flags = [flag for key in values for flag in ("--env", key)]
    try:
        started = docker(
            "run", "--detach", "--rm", "--name", container, "--network", "none",
            "--pull", "never", "--security-opt", "no-new-privileges", *flags, image_id,
            environment={**os.environ, **values}, timeout=60,
        )
        if started.returncode:
            raise ValueError("Could not start the disposable database container")
        yield container, image_id
    finally:
        removed = docker("rm", "-f", "-v", container)
        if removed.returncode and b"No such container" not in removed.stderr:
            raise ValueError(f"Could not remove the disposable container {container}")


def postgres_query(container: str, sql: str, schema: str = "public") -> subprocess.CompletedProcess:
    return docker(
        "exec", "-i", container, "psql", "-X", "-w", "-qAt", "-h", "127.0.0.1",
        "-U", "postgres", "-d", "review", "-v", "ON_ERROR_STOP=1",
        "-v", f"schema={schema}", "-f", "-", data=sql.encode(), timeout=20,
    )


def sqlserver_query(container: str, sql: str, database: str = "master", *, wide=False) -> subprocess.CompletedProcess:
    formatting = ("-y", "0") if wide else ("-h", "-1", "-W")
    return docker(
        "exec", "-i", container, SQLCMD, "-S", "127.0.0.1", "-U", "sa",
        "-d", database, "-C", "-b", "-X1", "-l", "4", "-t", "15",
        "-w", "65535", "-u", *formatting, data=sql.encode(), timeout=25,
    )


def decoded(output: bytes) -> str:
    if output.startswith(b"\xff\xfe"):
        return output.decode("utf-16")
    return output.decode("utf-8", errors="replace")


def ready(query, statement: str):
    deadline = time.monotonic() + 150
    while time.monotonic() < deadline:
        response = query(statement)
        if not response.returncode:
            return response.stdout
        time.sleep(1)
    raise ValueError("The disposable database did not become ready in 150 seconds")


def target_catalog(engine: str, query) -> dict:
    if engine == "postgres":
        result = query(PG_SQL)
        if result.returncode:
            raise ValueError("Could not inventory the rehearsal PostgreSQL schema")
        if len(result.stdout) > MAX_OUTPUT:
            raise ValueError("Rehearsal catalog exceeds 16 MiB")
        rows = (json.loads(row) for row in result.stdout.splitlines() if row.strip())
        return inventory("postgres", "public", rows)

    statement = SQLSERVER_SQL.replace("%s", "N'dbo'").rstrip().removesuffix(";")
    result = query("SET NOCOUNT ON;\n" + statement + "\nFOR JSON PATH, INCLUDE_NULL_VALUES;", wide=True)
    if result.returncode:
        raise ValueError("Could not inventory the rehearsal SQL Server schema")
    output = decoded(result.stdout)
    if len(output) > MAX_OUTPUT:
        raise ValueError("Rehearsal catalog exceeds 16 MiB")
    start = output.find("[")
    if start < 0:
        raise ValueError("The rehearsal SQL Server catalog returned no JSON")
    rows, _ = json.JSONDecoder().raw_decode("".join(output[start:].splitlines()))
    return inventory("sqlserver", "dbo", rows)


def status(engine: str, expected: str, actual: str, **extra) -> dict:
    return {"engine": engine, "expected_version": expected, "actual_version": actual, **extra}


def rehearse(engine: str, version: str, sql: str, *, image: str | None, capture_catalog: bool):
    if not re.fullmatch(r"[0-9]+(?:\.[0-9]+){1,3}", version):
        raise ValueError("Use the exact numeric target server version")
    if engine == "sqlite":
        if image or capture_catalog:
            raise ValueError("SQLite rehearsal uses in-memory SQLite and a schema IR baseline")
        report = status(engine, version, sqlite3.sqlite_version, isolation="in_memory")
        if version != sqlite3.sqlite_version:
            return {**report, "status": "failed", "phase": "version"}, None
        with closing(sqlite3.connect(":memory:")) as connection:
            try:
                connection.executescript(sql)
                table_count = connection.execute(
                    "SELECT count(*) FROM sqlite_schema WHERE type='table'"
                ).fetchone()[0]
                if connection.execute("PRAGMA foreign_key_check").fetchone():
                    raise sqlite3.IntegrityError("foreign key check failed")
            except sqlite3.Error as exc:
                return {**report, "status": "failed", "phase": "apply", "error": str(exc)}, None
        return {**report, "status": "passed", "tables_observed": table_count}, None

    if image is None:
        raise ValueError("PostgreSQL and SQL Server require --image with an already-loaded target image")
    with isolated_server(engine, image) as (container, image_id):
        if engine == "postgres":
            def query(statement):
                return postgres_query(container, statement)

            version_response = ready(query, "SELECT current_setting('server_version_num');")
            number = int(version_response.strip())
            actual = f"{number // 10000}.{number % 10000}"
        else:
            def master(statement):
                return sqlserver_query(container, statement)

            version_response = ready(master, "SET NOCOUNT ON; SELECT CAST(SERVERPROPERTY('ProductVersion') AS nvarchar(32));")
            actual = decoded(version_response).strip()

            def query(statement, wide=False):
                return sqlserver_query(container, statement, database="review", wide=wide)

        report = status(engine, version, actual, isolation="network_none", image_id=image_id)
        if version != actual:
            return {**report, "status": "failed", "phase": "version"}, None
        if engine == "sqlserver" and master("CREATE DATABASE [review];").returncode:
            raise ValueError("Could not create the disposable SQL Server database")
        applied = query(sql)
        if applied.returncode:
            # Server diagnostics are bounded; credentials are supplied out of band.
            error = decoded(applied.stderr or applied.stdout).strip()[:2500]
            return {**report, "status": "failed", "phase": "apply", "error": error}, None
        snapshot = target_catalog(engine, query)
        expected_objects = sum(entry["kind"] == "object" for entry in snapshot["entries"])
        return {**report, "status": "passed", "tables_observed": expected_objects}, snapshot if capture_catalog else None
