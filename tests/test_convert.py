"""convert: from the sheet to tables that a real database accepts."""
import os
import shlex
import sqlite3
import subprocess

from openpyxl import Workbook
import pytest
from typer.testing import CliRunner

from interface.cli_headless import app

runner = CliRunner()
HEAD = ["Column Name", "Type", "Length", "PK", "Nullable", "Identity", "Unique", "Default",
        "Description", "FK_Table", "FK_Column", "Allowed Values"]
SHEETS = {
    "_notes": [["anything", "at all"]],
    "orders": [HEAD,
        ["id", "bigint", None, "yes", None, "yes"],
        ["person_id", "int", None, None, "no", None, None, None, "Who it's for", "people", "id"],
        ["state", "string", 20, None, "no", None, None, "new", None, None, None, "new, it's paid"],
        ["paid", "bool", None, None, "no", None, None, "false"],
        ["total", "decimal(10,2)", None, None, "no", None, None, "0"],
        ["placed", "datetime", None, None, None, None, None, "GETDATE()"],
        ["note", "text"]],
    "order_lines": [HEAD,
        ["order_id", "bigint", None, "x", None, None, None, None, None, "orders", "id"],
        ["line", "smallint", None, "x"]],
    "people": [HEAD,
        ["id", "int", None, "yes", None, "yes"],
        ["email", "nvarchar", 120, None, "no", None, "yes"],
        ["favourite_order", "bigint", None, None, None, None, None, None, None, "orders", "id"]],
    "returns": [HEAD,
        ["order_id", "bigint", None, "x", None, None, None, None, None, "order_lines", "order_id"],
        ["line", "smallint", None, "x", None, None, None, None, None, "order_lines", "line"]],
}
GOOD = """
INSERT INTO people (email) VALUES ('ada@example.org');
INSERT INTO orders (person_id) VALUES (1);
INSERT INTO order_lines VALUES (1, 1);
INSERT INTO returns VALUES (1, 1);
"""
BAD = [
    "INSERT INTO orders (person_id) VALUES (99);",
    "INSERT INTO orders (person_id, state) VALUES (1, 'lost');",
    "INSERT INTO people (email) VALUES ('ada@example.org');",
    "INSERT INTO returns VALUES (1, 2);",
]


@pytest.fixture
def design(tmp_path):
    book = Workbook()
    book.remove(book.active)
    for name, rows in SHEETS.items():
        sheet = book.create_sheet(name)
        for row in rows:
            sheet.append(row)
    path = tmp_path / "design.xlsx"
    book.save(path)
    return path


def convert(*args):
    return runner.invoke(app, ["convert", "-i", *map(str, args)])


def test_sqlite_accepts_the_tables(design):
    result = convert(design, "--dialect", "sqlite", "--comments")
    assert result.exit_code == 0, result.output
    database = sqlite3.connect(":memory:")
    database.execute("PRAGMA foreign_keys = ON")
    database.executescript(result.stdout)
    database.executescript(GOOD)
    assert database.execute("SELECT state, paid, total FROM orders").fetchall() == [("new", 0, 0)]
    for statement in BAD:
        with pytest.raises(sqlite3.IntegrityError):
            database.execute(statement)


def client(variable, sql):
    """The variable holds the command line of a client connected to an empty test database."""
    return subprocess.run(shlex.split(os.environ[variable]), input=sql, text=True, capture_output=True, timeout=60)


@pytest.mark.parametrize("variable, dialect, begin", [
    ("SQLTK_PSQL", "postgres", "DROP SCHEMA public CASCADE; CREATE SCHEMA public;\n"),
    ("SQLTK_MYSQL", "mysql", "DROP DATABASE IF EXISTS sqltk; CREATE DATABASE sqltk; USE sqltk;\n"),
])
def test_real_servers_accept_the_tables(design, variable, dialect, begin):
    if variable not in os.environ:
        pytest.skip(f"{variable} is not set")
    result = convert(design, "--dialect", dialect, "--comments")
    assert result.exit_code == 0, result.output
    done = client(variable, begin + result.stdout + GOOD)
    assert done.returncode == 0, done.stderr
    use = "USE sqltk;\n" if dialect == "mysql" else ""
    for statement in BAD:
        assert client(variable, use + statement).returncode != 0, statement


def test_sql_server_accepts_the_tables(design):
    if "SQLTK_SQLSERVER_PASSWORD" not in os.environ:
        pytest.skip("SQLTK_SQLSERVER_PASSWORD is not set")
    pymssql = pytest.importorskip("pymssql")
    result = convert(design, "--comments")
    assert result.exit_code == 0, result.output
    connection = pymssql.connect(
        server=os.environ["SQLTK_SQLSERVER_HOST"], user="sa", password=os.environ["SQLTK_SQLSERVER_PASSWORD"],
        database="master", autocommit=True, tds_version="7.4", encryption="off", login_timeout=10, timeout=60)
    cursor = connection.cursor()
    try:
        cursor.execute("CREATE DATABASE SqlToolkitConvert")
        cursor.execute("USE SqlToolkitConvert")
        for script in (result.stdout, GOOD):
            cursor.execute(script)
        for statement in BAD:
            with pytest.raises(pymssql.DatabaseError):
                cursor.execute(statement)
        cursor.execute("SELECT COUNT(*) FROM sys.extended_properties WHERE name = 'MS_Description'")
        assert cursor.fetchone()[0] == 1
    finally:
        cursor.execute("USE master")
        cursor.execute("DROP DATABASE IF EXISTS SqlToolkitConvert")
        connection.close()


def test_sql_server_output(design):
    from sqlglot import exp, parse
    result = convert(design, "--schema", "sales", "--comments")
    assert result.exit_code == 0, result.output
    text = result.stdout
    assert len([item for item in parse(text, read="tsql") if isinstance(item, exp.Create)]) == 4
    assert "[id] BIGINT IDENTITY(1,1) NOT NULL" in text
    assert "[state] NVARCHAR(20) NOT NULL DEFAULT 'new'" in text
    assert "CHECK ([state] IN ('new', 'it''s paid'))" in text
    assert "N'Who it''s for', N'SCHEMA', N'sales', N'TABLE', N'orders', N'COLUMN', N'person_id'" in text
    assert "FOREIGN KEY ([order_id], [line]) REFERENCES [sales].[order_lines] ([order_id], [line])" in text


def test_files_are_numbered_in_creation_order_and_never_replaced(design, tmp_path):
    output = tmp_path / "sql"
    assert convert(design, "-o", output).exit_code == 0
    names = sorted(path.name for path in output.iterdir())
    assert len(names) == 5 and names[-1] == "005_foreign_keys.sql"      # people and orders refer to each other
    assert "ALTER TABLE" in (output / names[-1]).read_text()
    before = {path: path.read_bytes() for path in output.iterdir()}
    again = convert(design, "-o", output)
    assert again.exit_code == 2 and "Esiste già" in again.output
    assert before == {path: path.read_bytes() for path in output.iterdir()}


def test_italian_csv_with_its_own_rules(tmp_path):
    source = tmp_path / "clienti.csv"
    source.write_text("Nome campo;Tipo;Lunghezza;Chiave primaria;Obbligatorio\n"
                      "codice;Codice interno;;sì;\nragione sociale;stringa;80;;sì\nposizione;Mappa;;;\n",
                      encoding="utf-8")
    refused = convert(source)
    assert refused.exit_code == 2 and "Nome campo" in refused.output
    rules = tmp_path / "rules.yaml"
    rules.write_text("headers: {name: Nome campo}\ntypes: {Codice interno: int, Mappa: GEOGRAPHY}\n")
    result = convert(source, "--config", rules)
    assert result.exit_code == 0, result.output
    assert result.stdout == (
        "CREATE TABLE [clienti] (\n    [codice] INT NOT NULL,\n    [ragione sociale] NVARCHAR(80) NOT NULL,\n"
        "    [posizione] GEOGRAPHY NULL,\n    CONSTRAINT [PK_clienti] PRIMARY KEY ([codice])\n);\n")


def test_two_keys_to_the_same_column_stay_separate(tmp_path):
    (tmp_path / "people.csv").write_text("name,type,pk\nid,int,1\n")
    (tmp_path / "messages.csv").write_text(
        "name,type,fk_table,fk_column\nsender,int,people,id\nreceiver,int,people,id\n")
    result = convert(tmp_path, "--dialect", "postgres")
    assert result.exit_code == 0, result.output
    assert result.stdout.count("FOREIGN KEY") == 2


@pytest.mark.parametrize("rows, dialect, message", [
    ("name,type\nid,wibble", "postgres", "sconosciuto"),
    ("name,type\nid,int\nID,int", "postgres", "c'è già"),
    ("name,type,pk,nullable\nid,int,yes,yes", "postgres", "chiave primaria"),
    ("name,type,pk\nid,int,maybe", "postgres", "né sì né no"),
    ("name,type,fk_table\nid,int,ghosts", "postgres", "non è nel progetto"),
    ("name,type,default\nn,int,1); DROP TABLE x", "postgres", "non è un numero"),
    ("name,type\nseen,datetimeoffset", "mysql", "fuso orario"),
    ("name,type,identity\nid,int,yes", "mysql", "chiave primaria"),
    ("name,type,length\nid,varchar(20),30", "mysql", "sia nel tipo"),
])
def test_bad_sheets_are_refused(tmp_path, rows, dialect, message):
    source = tmp_path / "t.csv"
    source.write_text(rows + "\n", encoding="utf-8")
    result = convert(source, "--dialect", dialect)
    assert result.exit_code == 2
    assert message in " ".join(result.output.split())
    assert "Traceback" not in result.output


def test_text_cannot_escape_its_quotes(tmp_path):
    source = tmp_path / "t.csv"
    source.write_text("name,type,default,description\nn]a`m\"e,string,\\'; DROP TABLE t; --,it's \\ fine\n")
    for dialect, expected in [("mysql", "'\\\\''; DROP TABLE t; --'"), ("postgres", "'\\''; DROP TABLE t; --'")]:
        result = convert(source, "--dialect", dialect, "--comments")
        assert result.exit_code == 0, result.output
        assert expected in result.stdout


def test_the_sheet_made_by_template_can_be_converted(tmp_path):
    source = tmp_path / "design.yaml"
    source.write_text("ExcelFileName: d.xlsx\nDialect: mysql\nSheets:\n"
                      "  - SheetName: events\n    Columns: [{ColumnName: id, DataType: INT, IsPK: true}]\n")
    assert runner.invoke(app, ["template", "-i", str(source)]).exit_code == 0
    result = convert(tmp_path / "d.xlsx", "--dialect", "mysql")
    assert result.exit_code == 0 and "`id` INT NOT NULL" in result.stdout
