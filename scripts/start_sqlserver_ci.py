"""Start a disposable, local SQL Server Developer container for CI integration tests."""

from __future__ import annotations

import os
import secrets
import subprocess
import sys
import time


def run(command: list[str], *, environment=None, capture=False) -> subprocess.CompletedProcess:
    return subprocess.run(
        command,
        env=environment,
        check=True,
        text=True,
        stdout=subprocess.PIPE if capture else subprocess.DEVNULL,
        stderr=subprocess.PIPE if capture else subprocess.DEVNULL,
    )


def main() -> int:
    password = secrets.token_urlsafe(24) + "Aa1!"
    print("::add-mask::" + password, flush=True)
    envfile = os.environ["GITHUB_ENV"]
    with open(envfile, "a", encoding="utf-8") as stream:
        stream.write("SQLTK_SQLSERVER_HOST=127.0.0.1\n")
        stream.write("SQLTK_SQLSERVER_PASSWORD=" + password + "\n")
    environment = {
        **os.environ,
        "MSSQL_SA_PASSWORD": password,
        "SQLTK_SQLSERVER_PASSWORD": password,
    }
    run(
        [
            "docker",
            "run",
            "--detach",
            "--rm",
            "--name",
            "sql-toolkit-sqlserver",
            "--memory",
            "3g",
            "--publish",
            "1433:1433",
            "--env",
            "ACCEPT_EULA=Y",
            "--env",
            "MSSQL_PID=Developer",
            "--env",
            "MSSQL_SA_PASSWORD",
            "mcr.microsoft.com/mssql/server:2022-latest",
        ],
        environment=environment,
    )
    # Poll a real TDS login and query. Do not log connection strings, passwords or
    # container environment. The GitHub Linux x86 runner matches supported images.
    probe = (
        "import os,pymssql; c=pymssql.connect(server='127.0.0.1',user='sa',"
        "password=os.environ['SQLTK_SQLSERVER_PASSWORD'],database='master',"
        "login_timeout=5,timeout=5,tds_version='7.4',encryption='off'); "
        "q=c.cursor(); q.execute('SELECT 1'); assert q.fetchone()[0]==1; c.close()"
    )
    for _ in range(90):
        result = subprocess.run(
            [sys.executable, "-c", probe],
            env=environment,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        if result.returncode == 0:
            print("Disposable SQL Server is accepting TDS connections.", flush=True)
            return 0
        time.sleep(2)
    run(["docker", "stop", "sql-toolkit-sqlserver"])
    raise SystemExit("Disposable SQL Server did not become ready within 180 seconds")


if __name__ == "__main__":
    raise SystemExit(main())
