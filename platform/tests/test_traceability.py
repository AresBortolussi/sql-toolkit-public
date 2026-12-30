import json
from zipfile import ZipFile

from sqltoolkit.cli import main


def test_catalog_comparison_is_reproducible(tmp_path):
    before, after = tmp_path / "before.json", tmp_path / "after.json"
    entry = {
        "object_name": "orders", "kind": "column", "position": 1, "name": "id",
        "native_type": "bigint", "nullable": False, "definition": None,
    }
    catalog = {"format": "sqltoolkit-catalog/v1", "engine": "postgres", "schema": "public"}
    before.write_text(json.dumps({**catalog, "entries": [entry]}))
    after.write_text(json.dumps({**catalog, "entries": [{**entry, "nullable": True}]}))
    result = tmp_path / "diff.json"
    assert main(["catalog-diff", str(before), str(after), "--check", "-o", str(result)]) == 3
    report = json.loads(result.read_text())
    assert report["removed"] == [entry]
    assert report["added"][0]["nullable"] is True
    receipt = tmp_path / "receipt.json"
    args = ["catalog-diff", str(before), str(after)]
    assert main(["receipt", *args, "-o", str(receipt)]) == 0
    assert main(["verify-receipt", str(receipt), *args]) == 0


def test_package_audit_records_declared_license_and_dependency(tmp_path, capsys):
    wheel = tmp_path / "component-1.0-py3-none-any.whl"
    with ZipFile(wheel, "w") as archive:
        archive.writestr("component-1.0.dist-info/METADATA", (
            "Metadata-Version: 2.4\nName: component\nVersion: 1.0\n"
            "License-Expression: MIT\nLicense-File: LICENSE\nRequires-Dist: other>=2\n\n"
        ))
    assert main(["package-audit", str(wheel)]) == 0
    package = json.loads(capsys.readouterr().out)["packages"][0]
    assert package["license_expression"] == "MIT"
    assert package["requires_dist"] == ["other>=2"]


def test_sheet_csv_uses_shared_ir(tmp_path):
    parent = tmp_path / "parent.csv"
    child = tmp_path / "child.csv"
    parent.write_text("ColumnName;DataType;IsPK;Description\nid;INT;1;Parent ID\n")
    child.write_text("ColumnName;DataType;IsPK;FK_Table;FK_Column\nid;INT;1;;\nparent_id;INT;0;parent;id\n")
    output = tmp_path / "schema.json"
    assert main(["import-sheets", str(parent), str(child), "-o", str(output)]) == 0
    data = json.loads(output.read_text())
    assert data["tables"][0]["foreign_keys"][0]["ref_table"] == "parent"
    assert data["tables"][1]["columns"][0]["comment"] == "Parent ID"
    assert main(["validate", str(output)]) == 0
    assert main(["plan", str(output)]) == 0
    assert main(["docs", str(output)]) == 0
    assert main(["erd", str(output)]) == 0


def test_compile_design_workbook_creates_tables_before_foreign_keys(tmp_path):
    from openpyxl import Workbook

    workbook = Workbook()
    child = workbook.active
    child.title = "orders"
    parent = workbook.create_sheet("people")
    for sheet in (child, parent):
        sheet.append(["ColumnName", "DataType", "IsPK", "FK_Table", "FK_Column"])
        sheet.append(["id", "INT", 1])
    child.append(["person_id", "INT", 0, "people", "id"])
    source = tmp_path / "design.xlsx"
    workbook.save(source)
    output = tmp_path / "plan.sql"
    args = ["compile-design", str(source), "--layout", "sheets", "--dialect", "postgres", "-o", str(output)]
    assert main(args) == 0
    sql = output.read_text()
    assert sql.index('CREATE TABLE public."people"') < sql.index("ALTER TABLE")
    assert "REFERENCES" in sql
    assert "DROP TABLE" not in sql
    assert main(args) == 2


def test_sqlite_ddl_can_round_trip_through_an_editable_workbook(tmp_path):
    source = tmp_path / "input.sql"
    source.write_text(
        "CREATE TABLE people(id INTEGER PRIMARY KEY); "
        "CREATE TABLE orders(id INTEGER PRIMARY KEY, person_id INTEGER REFERENCES people(id));"
    )
    schema = tmp_path / "schema.json"
    assert main(["import-ddl", str(source), "-o", str(schema)]) == 0
    book = tmp_path / "editable.xlsx"
    assert main(["export-sheets", str(schema), "-o", str(book)]) == 0
    restored = tmp_path / "restored.json"
    assert main(["import-sheets", str(book), "--schema", "public", "-o", str(restored)]) == 0
    assert json.loads(schema.read_text())["tables"] == json.loads(restored.read_text())["tables"]

    ir = json.loads(schema.read_text())
    ir["tables"][0]["foreign_keys"][0]["on_delete"] = "cascade"
    schema.write_text(json.dumps(ir))
    rejected = tmp_path / "rejected.xlsx"
    assert main(["export-sheets", str(schema), "-o", str(rejected)]) == 2
    assert not rejected.exists()
