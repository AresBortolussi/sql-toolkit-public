"""Bounded T-SQL renderer checks, plus opt-in disposable server acceptance tests."""

from __future__ import annotations

import os
import uuid

import pytest

from sqltoolkit.domain.schema.model import (
    Column,
    Database,
    ForeignKey,
    PrimaryKey,
    Table,
    UniqueConstraint,
)
from sqltoolkit.domain.schema.types import ReferentialAction, SqlDialect
from sqltoolkit.sqlserver import render


def schema() -> Database:
    a = Table(
        name="parent",
        columns=[
            Column(name="id", native_type="INTEGER", nullable=False),
            Column(name="code", native_type="NVARCHAR(30)", nullable=False),
            Column(name="peer_id", native_type="INTEGER"),
        ],
        primary_key=PrimaryKey(name="pk_parent", columns=["id"]),
        unique_constraints=[UniqueConstraint(name="uq_parent_code", columns=["code"])],
    )
    b = Table(
        name="child",
        columns=[
            Column(name="id", native_type="INT", nullable=False),
            Column(name="parent_id", native_type="INT", nullable=True),
        ],
        primary_key=PrimaryKey(columns=["id"]),
        foreign_keys=[
            ForeignKey(
                name="fk_child_parent",
                columns=["parent_id"],
                ref_table="parent",
                ref_columns=["id"],
                on_delete=ReferentialAction.CASCADE,
            )
        ],
    )
    a.foreign_keys.append(ForeignKey(columns=["peer_id"], ref_table="child", ref_columns=["id"]))
    return Database(dialect=SqlDialect.SQL_SERVER, tables=[a, b])


def test_tsql_subset_quotes_and_creates_cycles_after_tables():
    sql = render(schema())
    assert "CREATE TABLE dbo.[parent]" in sql
    assert "[code] NVARCHAR(30) NOT NULL" in sql
    assert "CONSTRAINT [pk_parent] PRIMARY KEY NONCLUSTERED ([id])" in sql
    assert sql.index("CREATE TABLE dbo.[parent]") < sql.index("ALTER TABLE dbo.[parent]")
    assert sql.index("CREATE TABLE dbo.[child]") < sql.index("ALTER TABLE dbo.[parent]")
    assert "ON DELETE CASCADE" in sql and sql.rstrip().endswith("COMMIT TRANSACTION;")


def test_type_aliases_and_identifier_escaping():
    db = Database(
        tables=[
            Table(
                name="select]table",
                columns=[Column(name="id]value", native_type="int", nullable=False)],
                primary_key=PrimaryKey(columns=["id]value"]),
            )
        ]
    )
    sql = render(db)
    assert "dbo.[select]]table]" in sql and "[id]]value] INT NOT NULL" in sql


@pytest.mark.parametrize(
    "kind",
    [
        "INT; DROP TABLE x",
        "DECIMAL(39,2)",
        "DECIMAL(4,5)",
        "NVARCHAR(4001)",
        "CHAR(MAX)",
        "XML",
        "TIMESTAMP",
        "INT IDENTITY(1,1)",
    ],
)
def test_unsupported_types_are_rejected(kind):
    db = Database(tables=[Table(name="t", columns=[Column(name="x", native_type=kind)])])
    with pytest.raises(ValueError):
        render(db)


def test_fk_types_must_be_compatible():
    db = schema()
    db.tables[0].columns[0].native_type = "BIGINT"
    with pytest.raises(ValueError, match="identical types"):
        render(db)


def test_key_size_limits_are_checked_before_sql_is_emitted():
    db = Database(
        tables=[
            Table(
                name="t",
                columns=[Column(name="a", native_type="NVARCHAR(1000)", nullable=False)],
                primary_key=PrimaryKey(columns=["a"]),
            )
        ]
    )
    with pytest.raises(ValueError, match="1700 bytes"):
        render(db)
    db = Database(
        tables=[
            Table(
                name="t",
                columns=[Column(name="a", native_type="NVARCHAR(MAX)")],
                unique_constraints=[UniqueConstraint(columns=["a"])],
            )
        ]
    )
    with pytest.raises(ValueError, match="MAX columns"):
        render(db)


def test_referential_actions_need_supported_local_semantics():
    db = schema()
    db.tables[1].foreign_keys[0].on_delete = ReferentialAction.SET_NULL
    db.tables[1].columns[1].nullable = False
    with pytest.raises(ValueError, match="SET NULL"):
        render(db)
    db = schema()
    db.tables[1].foreign_keys[0].on_update = ReferentialAction.SET_DEFAULT
    with pytest.raises(ValueError, match="SET DEFAULT"):
        render(db)
    db = schema()
    db.tables[1].foreign_keys[0].on_delete = ReferentialAction.RESTRICT
    assert "ON DELETE NO ACTION" in render(db)


def test_unsupported_objects_and_dialects_fail_closed():
    db = schema()
    db.views.append(
        __import__("sqltoolkit.domain.schema.model", fromlist=["View"]).View(
            name="v", definition="SELECT 1"
        )
    )
    with pytest.raises(ValueError, match="views"):
        render(db)


def test_cli_emits_tsql_without_opening_a_connection(tmp_path, capsys):
    from sqltoolkit.cli import main

    source = tmp_path / "schema.json"
    source.write_text(schema().to_json(), encoding="utf-8")
    assert main(["sqlserver-ddl", str(source)]) == 0
    first = capsys.readouterr().out
    assert "SET XACT_ABORT ON;" in first
    assert main(["sqlserver-ddl", str(source)]) == 0
    assert capsys.readouterr().out == first
    db = schema()
    db.dialect = SqlDialect.POSTGRES
    with pytest.raises(ValueError, match="generic or sql_server"):
        render(db)


@pytest.mark.skipif(
    not os.getenv("SQLTK_SQLSERVER_HOST"),
    reason="requires disposable SQL Server Developer instance",
)
def test_real_sql_server_cycle_constraints_and_types():
    import pymssql

    host = os.environ["SQLTK_SQLSERVER_HOST"]
    password = os.environ["SQLTK_SQLSERVER_PASSWORD"]
    database = "SqlToolkitTest" + uuid.uuid4().hex
    master = pymssql.connect(
        server=host,
        user="sa",
        password=password,
        database="master",
        login_timeout=60,
        timeout=30,
        tds_version="7.4",
        encryption="off",
        autocommit=True,
    )
    try:
        cursor = master.cursor()
        cursor.execute("CREATE DATABASE [" + database + "]")
    finally:
        master.close()
    connection = pymssql.connect(
        server=host,
        user="sa",
        password=password,
        database=database,
        login_timeout=60,
        timeout=30,
        tds_version="7.4",
        encryption="off",
    )
    try:
        cursor = connection.cursor()
        cursor.execute(render(schema()))
        connection.commit()
        from sqltoolkit.catalog import sqlserver_on_connection
        catalog = sqlserver_on_connection(connection, "dbo")
        assert any(row["kind"] == "foreign-key-column" and row["native_type"] == "parent_id"
                   and "[parent].[id]" in row["definition"] for row in catalog["entries"])
        assert any(row["kind"] == "column" and row["name"] == "code" for row in catalog["entries"])
        cursor.execute("INSERT INTO dbo.[parent] (id,code,peer_id) VALUES (1,'p',NULL)")
        cursor.execute("INSERT INTO dbo.[child] (id,parent_id) VALUES (2,1)")
        cursor.execute("UPDATE dbo.[parent] SET peer_id=2 WHERE id=1")
        connection.commit()
        with pytest.raises(pymssql.IntegrityError):
            cursor.execute("UPDATE dbo.[child] SET parent_id=999 WHERE id=2")
        connection.rollback()
        cursor.execute("SELECT COUNT(*) FROM dbo.[parent]")
        assert cursor.fetchone()[0] == 1
    finally:
        connection.close()
    master = pymssql.connect(
        server=host,
        user="sa",
        password=password,
        database="master",
        login_timeout=60,
        timeout=30,
        tds_version="7.4",
        encryption="off",
        autocommit=True,
    )
    try:
        cursor = master.cursor()
        cursor.execute("ALTER DATABASE [" + database + "] SET SINGLE_USER WITH ROLLBACK IMMEDIATE")
        cursor.execute("DROP DATABASE [" + database + "]")
    finally:
        master.close()
