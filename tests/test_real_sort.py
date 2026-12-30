from pathlib import Path
import sqlite3
import pytest
from typer.testing import CliRunner
from core.ddl_plan import ordered_ddl
from interface.cli_headless import app


def test_cli_sort_is_headless_and_stdout_clean(tmp_path):
    p=tmp_path/'source.sql'
    p.write_text('CREATE TABLE child (id INT, parent INT REFERENCES parent(id)); CREATE TABLE parent (id INT PRIMARY KEY);')
    result=CliRunner().invoke(app,['sort','--input',str(p),'--output','-','--dialect','sqlite'],input='')
    assert result.exit_code == 0,result.output
    assert result.stdout.index('CREATE TABLE parent') < result.stdout.index('CREATE TABLE child')
    conn=sqlite3.connect(':memory:')
    conn.executescript(result.stdout)
    conn.close()


@pytest.mark.parametrize('sql',[
    'DROP TABLE parent;',
    'CREATE TABLE child(id INT REFERENCES missing(id));',
    'CREATE TABLE a(id INT REFERENCES b(id)); CREATE TABLE b(id INT REFERENCES a(id));',
    'CREATE TABLE a(id INT); CREATE TABLE a(id INT);',
])
def test_unsafe_or_incomplete_plans_fail(tmp_path,sql):
    p=tmp_path/'bad.sql';p.write_text(sql)
    with pytest.raises(ValueError):ordered_ddl(p,'sqlite')


def test_output_no_clobber(tmp_path):
    p=tmp_path/'source.sql';p.write_text('CREATE TABLE a(id INT);')
    out=tmp_path/'result.sql';out.write_text('keep')
    result=CliRunner().invoke(app,['sort','--input',str(p),'--output',str(out)],input='')
    assert result.exit_code != 0
    assert out.read_text()=='keep'


def test_postgres_identifiers_preserve_quoted_case(tmp_path):
    source = tmp_path / "tables.sql"
    source.write_text(
        'CREATE TABLE child (id INT REFERENCES "Parent"(id)); '
        'CREATE TABLE "Parent" (id INT PRIMARY KEY); CREATE TABLE parent (id INT PRIMARY KEY);'
    )
    ordered = ordered_ddl(source, "postgres")
    assert ordered.index('CREATE TABLE "Parent"') < ordered.index("CREATE TABLE child")
    assert "CREATE TABLE parent" in ordered


def test_sqlite_main_and_unqualified_references_match(tmp_path):
    source = tmp_path / "tables.sql"
    source.write_text(
        "CREATE TABLE child(id INTEGER REFERENCES parent(id)); "
        "CREATE TABLE main.parent(id INTEGER PRIMARY KEY);"
    )
    ddl = ordered_ddl(source, "sqlite")
    with sqlite3.connect(":memory:") as connection:
        connection.executescript(ddl)
        assert connection.execute("PRAGMA foreign_key_list(child)").fetchone()[2] == "parent"


def test_reorder_many_files_is_deterministic_and_satisfies_every_dependency(tmp_path):
    import random
    import sqlglot

    rng = random.Random(383)
    parents = {i: rng.sample(range(i), k=min(i, 3)) for i in range(70)}
    names = list(parents)
    rng.shuffle(names)
    for position, table in enumerate(names):
        links = "".join(f", parent_{index} INT REFERENCES t{parent}(id)"
                        for index, parent in enumerate(parents[table]))
        (tmp_path / f"{position:03}.sql").write_text(f"CREATE TABLE t{table}(id INT PRIMARY KEY{links});")
    first = ordered_ddl(tmp_path, "postgres")
    actual = [statement.this.this.name for statement in sqlglot.parse(first, read="postgres")]
    indexes = {name: index for index, name in enumerate(actual)}
    assert len(indexes) == 70
    assert all(indexes[f"t{parent}"] < indexes[f"t{table}"]
               for table, refs in parents.items() for parent in refs)
    for path in sorted(tmp_path.glob("*.sql")):
        path.rename(path.with_name(f"z{69 - int(path.stem):03}.sql"))
    assert ordered_ddl(tmp_path, "postgres") == first
