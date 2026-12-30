import json
import sqlite3
import subprocess
import sys
from pathlib import Path
import pytest
from sqltoolkit.cli import import_ddl, sqlite_ddl, erd


def test_sqlite_import_render_constraint_execution(tmp_path):
    source=tmp_path/'schema.sql'
    source.write_text('CREATE TABLE parent(id INTEGER PRIMARY KEY, name TEXT UNIQUE); CREATE TABLE child(id INTEGER PRIMARY KEY, parent_id INTEGER, FOREIGN KEY(parent_id) REFERENCES parent(id) ON DELETE CASCADE);')
    db=import_ddl(source)
    conn=sqlite3.connect(':memory:');conn.executescript(sqlite_ddl(db))
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute('INSERT INTO child VALUES (1,99)')
    conn.execute("INSERT INTO parent VALUES (99,'p')");conn.execute('INSERT INTO child VALUES (1,99)')
    conn.execute('DELETE FROM parent');assert conn.execute('SELECT count(*) FROM child').fetchone()[0]==0
    dot=erd(db);assert '"public.child" -> "public.parent"' in dot


@pytest.mark.parametrize('ddl',[
    'DROP TABLE t;', "ATTACH DATABASE '/tmp/unwanted.db' AS other;",
    'CREATE TABLE x (id INTEGER DEFAULT 3);', 'CREATE TABLE x (id INTEGER CHECK(id>0));',
    'CREATE VIRTUAL TABLE x USING fts5(body);', 'CREATE TABLE x AS SELECT 1;',
    'CREATE TABLE x(id INTEGER); INSERT INTO x VALUES(3);',
    'CREATE TABLE x(id INTEGER GENERATED ALWAYS AS (3));',
    'CREATE TABLE x(id INTEGER) STRICT;', 'CREATE TABLE x(id INTEGER COLLATE NOCASE);',
    'CREATE TABLE x(id INTEGER PRIMARY KEY AUTOINCREMENT);',
    'CREATE TABLE other.x(id INTEGER);', 'CREATE TABLE x(id INTEGER); CREATE INDEX ix ON x(id);',
    'CREATE TABLE x(id INTEGER, CONSTRAINT c CHECK(id>0));', 'nonsense ???',
])
def test_unsupported_ddl_fails_without_output(tmp_path,ddl):
    source=tmp_path/'schema.sql';source.write_text(ddl)
    output=tmp_path/'out.json'
    result=subprocess.run([sys.executable,'-m','sqltoolkit','import-ddl',str(source),'-o',str(output)],capture_output=True,text=True)
    assert result.returncode==2,result.stderr
    assert not output.exists()
    assert 'Traceback' not in result.stderr


def test_ddl_cli_roundtrip_and_no_clobber(tmp_path):
    source=tmp_path/'schema.sql';source.write_text('CREATE TABLE t(id INTEGER PRIMARY KEY);')
    output=tmp_path/'schema.json'
    cmd=[sys.executable,'-m','sqltoolkit','import-ddl',str(source),'-o',str(output)]
    assert subprocess.run(cmd,capture_output=True).returncode==0
    assert json.loads(output.read_text())['tables'][0]['name']=='t'
    assert subprocess.run(cmd,capture_output=True).returncode==2

@pytest.mark.parametrize('name,content',[
    ('design.xlsx',b'not a workbook'),
    ('design.csv',b'table,column,type,type\nt,id,INTEGER,TEXT\n'),
])
def test_bad_design_cli_has_predictable_error(tmp_path,name,content):
    source=tmp_path/name;source.write_bytes(content)
    result=subprocess.run([sys.executable,'-m','sqltoolkit','import-design',str(source)],capture_output=True,text=True)
    assert result.returncode==2
    assert not result.stdout
    assert 'Traceback' not in result.stderr

@pytest.mark.parametrize('ddl',[
    'CREATE TABLE t(id INT PRIMARY KEY);',
    'CREATE TABLE t(id INTEGER PRIMARY KEY DESC);',
    'CREATE TABLE t(a INTEGER,b INTEGER,PRIMARY KEY(a,b));',
])
def test_import_rejects_loss_of_pk_nullability_or_order(tmp_path,ddl):
    source=tmp_path/'schema.sql';source.write_text(ddl)
    with pytest.raises(ValueError):import_ddl(source)


def test_diff_ignores_constraint_list_order():
    from sqltoolkit.cli import diff
    from sqltoolkit.domain.schema.model import Database,Table,Column,UniqueConstraint
    db=Database(tables=[Table(name='t',columns=[Column(name='a',native_type='TEXT'),Column(name='b',native_type='TEXT')],unique_constraints=[UniqueConstraint(columns=['a']),UniqueConstraint(columns=['b'])])])
    other=db.model_copy(deep=True);other.tables[0].unique_constraints.reverse()
    assert not diff(db,other)['changed']


def test_inspect_sqlite_reads_schema_only(tmp_path):
    from contextlib import closing
    from sqltoolkit.cli import main

    database = tmp_path / "source #1.sqlite"
    with closing(sqlite3.connect(database)) as conn:
        conn.executescript("""
            CREATE TABLE sample(id INTEGER PRIMARY KEY, label TEXT);
            INSERT INTO sample VALUES (1, 'private value');
        """)
    original = database.read_bytes()
    output = tmp_path / "schema.json"
    assert main(["inspect-sqlite", str(database), "-o", str(output)]) == 0
    payload = output.read_text()
    assert json.loads(payload)["tables"][0]["name"] == "sample"
    assert "private value" not in payload
    assert database.read_bytes() == original
    journal = database.with_name(database.name + "-journal")
    assert main(["inspect-sqlite", str(database), "-o", str(journal)]) == 2
    assert not journal.exists()


def test_inspect_sqlite_rejects_unsupported_objects(tmp_path):
    from contextlib import closing
    from sqltoolkit.cli import main

    database = tmp_path / "source.sqlite"
    with closing(sqlite3.connect(database)) as conn:
        conn.executescript("CREATE TABLE sample(id INTEGER); CREATE INDEX ix ON sample(id);")
    output = tmp_path / "schema.json"
    assert main(["inspect-sqlite", str(database), "-o", str(output)]) == 2
    assert not output.exists()


def test_sqlite_roundtrip_command_checks_foreign_keys_and_quoted_names(tmp_path, capsys):
    from sqltoolkit.cli import main

    source = tmp_path / "schema.sql"
    source.write_text("""
        CREATE TABLE parent(id INTEGER PRIMARY KEY, label TEXT UNIQUE);
        CREATE TABLE "child record"(id INTEGER PRIMARY KEY,
            parent_label TEXT REFERENCES parent(label) ON DELETE CASCADE);
    """, encoding="utf-8")
    assert main(["check-sqlite-roundtrip", str(source)]) == 0
    assert json.loads(capsys.readouterr().out)["changed"] is False
