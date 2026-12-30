"""The erd and doctor commands, run through the command line."""
import shutil

from openpyxl import Workbook
import pytest
from typer.testing import CliRunner

from interface.cli_headless import app

runner = CliRunner()
SQL = """
CREATE TABLE dbo.Orders (
  id INT NOT NULL PRIMARY KEY,
  person_id INT NOT NULL REFERENCES dbo.People(id),
  item_a INT, item_b INT,
  CONSTRAINT fk_item FOREIGN KEY (item_a, item_b) REFERENCES Items (a, b)
);
CREATE TABLE dbo.People (id INT NOT NULL, name NVARCHAR(50), CONSTRAINT pk PRIMARY KEY (id));
CREATE TABLE dbo.Items (a INT, b INT, PRIMARY KEY (a, b));
"""


@pytest.fixture
def source(tmp_path):
    path = tmp_path / "schema.sql"
    path.write_text(SQL)
    return path


def erd(*args):
    return runner.invoke(app, ["erd", *map(str, args)])


def test_mermaid_shows_keys_and_links(source):
    result = erd("-i", source)
    assert result.exit_code == 0, result.output
    assert '    "dbo.Orders" {\n        INTEGER id PK\n        INTEGER person_id FK\n' in result.stdout
    assert "NVARCHAR_50 name" in result.stdout
    assert "        INTEGER a PK\n        INTEGER b PK\n" in result.stdout
    assert '"dbo.People" ||--o{ "dbo.Orders" : "person_id"' in result.stdout
    assert '"dbo.Items" ||--o{ "dbo.Orders" : "item_a, item_b"' in result.stdout


def test_workbook_of_convert_is_accepted(tmp_path):
    workbook = Workbook()
    orders, people = workbook.active, workbook.create_sheet("People")
    orders.title = "Orders"
    for sheet in (orders, people):
        sheet.append(["ColumnName", "DataType", "IsPK", "FK_Table", "FK_Column"])
        sheet.append(["id", "INT", 1])
    orders.append(["person_id", "INT", 0, "People", "id"])
    workbook.save(tmp_path / "design.xlsx")
    result = erd("-i", tmp_path / "design.xlsx")
    assert result.exit_code == 0, result.output
    assert '"People" ||--o{ "Orders" : "person_id"' in result.stdout


@pytest.mark.skipif(not shutil.which("dot"), reason="Graphviz is not installed")
@pytest.mark.parametrize("suffix, start", [("png", b"\x89PNG"), ("svg", b"<?xml")])
def test_images(source, tmp_path, suffix, start):
    target = tmp_path / f"out.{suffix}"
    assert erd("-i", source, "-o", target).exit_code == 0
    assert target.read_bytes().startswith(start)


def test_dot_escapes_names(tmp_path):
    path = tmp_path / "odd.sql"
    path.write_text('CREATE TABLE "a<b&c" ("x>y" INT);')
    assert erd("-i", path, "-o", tmp_path / "out.dot").exit_code == 0
    assert "a&lt;b&amp;c" in (tmp_path / "out.dot").read_text()


def test_images_without_graphviz_explain_what_to_install(source, tmp_path, monkeypatch):
    monkeypatch.setattr("core.erd.shutil.which", lambda name: None)
    result = erd("-i", source, "-o", tmp_path / "out.png")
    assert result.exit_code == 7
    assert not (tmp_path / "out.png").exists()


@pytest.mark.parametrize("sql", [
    "SELECT 1;", "", "DROP TABLE a;",
    "CREATE TABLE a (id INT REFERENCES missing(id));",
    "CREATE TABLE a (id INT); CREATE TABLE A (id INT);",
])
def test_refused_input(tmp_path, sql):
    path = tmp_path / "bad.sql"
    path.write_text(sql)
    assert erd("-i", path).exit_code == 2


def test_output_is_never_replaced(source, tmp_path):
    target = tmp_path / "out.mmd"
    target.write_text("mine")
    assert erd("-i", source, "-o", target).exit_code == 2
    assert target.read_text() == "mine"


def test_doctor(monkeypatch):
    assert runner.invoke(app, ["doctor"]).exit_code == 0
    monkeypatch.setattr("importlib.util.find_spec", lambda name: None)
    result = runner.invoke(app, ["doctor"])
    assert result.exit_code == 1 and "FAIL" in result.stdout
