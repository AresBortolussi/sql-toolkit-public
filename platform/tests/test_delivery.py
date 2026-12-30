import hashlib
import json
import os
from pathlib import Path
import sqlite3
import subprocess
from zipfile import ZipFile

import pytest

from sqltoolkit.cli import main


def design_at(tmp_path: Path) -> Path:
    from openpyxl import Workbook

    book = Workbook()
    child = book.active
    child.title = "orders"
    parent = book.create_sheet("people")
    for sheet in (child, parent):
        sheet.append(["ColumnName", "DataType", "IsPK", "FK_Table", "FK_Column"])
        sheet.append(["id", "INTEGER", True])
    child.append(["person_id", "INTEGER", False, "people", "id"])
    path = tmp_path / "design.xlsx"
    book.save(path)
    return path


def invoke(tmp_path, dialect, version, baseline, *args, name="delivery.zip"):
    book = design_at(tmp_path)
    path = tmp_path / name
    code = main([
        "prepare-delivery", str(book), "--baseline", str(baseline), "--dialect", dialect,
        "--target-version", version, "-o", str(path), *args,
    ])
    return code, path, book


def test_sqlite_delivery_hashes_the_report_and_validates_actual_version(tmp_path):
    baseline = tmp_path / "baseline.json"
    baseline.write_text('{"dialect":"sqlite","tables":[]}')
    code, path, book = invoke(tmp_path, "sqlite", sqlite3.sqlite_version, baseline)
    assert code == 0
    with ZipFile(path) as output:
        receipt = json.loads(output.read("receipt.json"))
        assert set(receipt["artifacts"]) == set(output.namelist()) - {"receipt.json"}
        for name, digest in receipt["artifacts"].items():
            assert hashlib.sha256(output.read(name)).hexdigest() == digest
        assert receipt["inputs"]["designs"] == [hashlib.sha256(book.read_bytes()).hexdigest()]
        assert json.loads(output.read("rehearsal.json"))["status"] == "passed"
        assert json.loads(output.read("differences.json"))["changed"]
        assert b'digraph' in output.read("diagram.dot")
    code, bad_path, _ = invoke(tmp_path, "sqlite", "0.0.0", baseline, name="mismatch.zip")
    assert code == 3
    with ZipFile(bad_path) as output:
        assert json.loads(output.read("rehearsal.json"))["phase"] == "version"
    assert invoke(tmp_path, "sqlite", sqlite3.sqlite_version, baseline)[0] == 2


def baseline_catalog(tmp_path, engine):
    path = tmp_path / "catalog.json"
    path.write_text(json.dumps({
        "format": "sqltoolkit-catalog/v1", "engine": engine,
        "schema": "dbo" if engine == "sqlserver" else "public",
        "entries": [{
            "object_name": "sheets", "kind": "object", "position": 0, "name": "sheets",
            "native_type": "U" if engine == "sqlserver" else "r", "nullable": None, "definition": None,
        }],
    }))
    return path


def assert_native_delivery(path):
    with ZipFile(path) as output:
        rehearsal = json.loads(output.read("rehearsal.json"))
        diff = json.loads(output.read("differences.json"))
        catalog = json.loads(output.read("target-catalog.json"))
        assert rehearsal["status"] == "passed"
        assert rehearsal["tables_observed"] == 2
        assert rehearsal["image_id"].startswith("sha256:")
        assert diff["changed"]
        assert {obj["name"] for obj in catalog["entries"] if obj["kind"] == "object"} == {"orders", "people"}


@pytest.mark.skipif(not os.getenv("SQLTK_POSTGRES_CONTAINER"), reason="requires PostgreSQL container image")
def test_delivery_rehearses_in_a_separate_postgres_container(tmp_path):
    container = os.environ["SQLTK_POSTGRES_CONTAINER"]
    version = subprocess.check_output([
        "docker", "exec", container, "psql", "-U", "postgres", "-qAtc", "SHOW server_version_num",
    ], text=True)
    number = int(version.strip())
    code, path, _ = invoke(tmp_path, "postgres", f"{number // 10000}.{number % 10000}",
                           baseline_catalog(tmp_path, "postgres"), "--image", "postgres:17")
    assert code == 0
    assert_native_delivery(path)


@pytest.mark.skipif(not os.getenv("SQLTK_SQLSERVER_HOST"), reason="requires SQL Server container image")
def test_delivery_rehearses_in_a_separate_sql_server_container(tmp_path):
    import pymssql

    with pymssql.connect(
        os.environ["SQLTK_SQLSERVER_HOST"], user="sa", password=os.environ["SQLTK_SQLSERVER_PASSWORD"],
        database="master", tds_version="7.4", encryption="off",
    ) as connection:
        cursor = connection.cursor()
        cursor.execute("SELECT CAST(SERVERPROPERTY('ProductVersion') AS nvarchar(32))")
        version = cursor.fetchone()[0]
    code, path, _ = invoke(tmp_path, "sqlserver", version, baseline_catalog(tmp_path, "sqlserver"),
                           "--image", "mcr.microsoft.com/mssql/server:2022-latest")
    assert code == 0
    assert_native_delivery(path)


def test_verify_delivery_detects_changed_artifacts_and_inputs(tmp_path):
    baseline = tmp_path / "baseline.json"
    baseline.write_text('{"dialect":"sqlite","tables":[]}')
    code, package, book = invoke(tmp_path, "sqlite", sqlite3.sqlite_version, baseline)
    assert code == 0
    args = ["verify-delivery", str(package), "--design", str(book), "--baseline", str(baseline)]
    assert main(args) == 0
    baseline.write_bytes(baseline.read_bytes() + b"\n")
    assert main(args) == 3

    damaged = tmp_path / "damaged.zip"
    with ZipFile(package) as source, ZipFile(damaged, "w") as target:
        for name in source.namelist():
            target.writestr(name, b"tampered" if name == "deployment.sql" else source.read(name))
    assert main(["verify-delivery", str(damaged)]) == 3


def test_acceptance_matrix_and_postgres_argument_policy(capsys):
    from sqltoolkit.capabilities import scalar_type_supported

    assert main(["acceptance-matrix", "postgres"]) == 0
    matrix = json.loads(capsys.readouterr().out)
    assert "JSONB" in matrix["types"]["unparameterized"]
    assert matrix["types"]["parameters"]["temporal_precision"]["TIMESTAMP"] == "0..6"
    assert scalar_type_supported("postgres", "TIMESTAMP(0)")
    assert not scalar_type_supported("postgres", "TEXT(30)")
    assert not scalar_type_supported("postgres", "NUMERIC(3,4)")
