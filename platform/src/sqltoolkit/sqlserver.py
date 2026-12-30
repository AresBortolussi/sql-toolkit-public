"""Conservative SQL Server DDL renderer. It produces reviewable text and never connects."""

from __future__ import annotations

import hashlib
import re

from .capabilities import (
    MAX_KEY_BYTES, MAX_KEY_COLUMNS, SIMPLE_TYPES, SQLSERVER_ALIASES, SQLSERVER_LENGTH_TYPES,
    SQLSERVER_TEMPORAL, alternation,
)
from .domain.errors import DomainError
from .domain.schema.model import Database


def quote(name: str) -> str:
    if not name or len(name) > 128 or "\x00" in name:
        raise ValueError("SQL Server identifiers must contain 1..128 characters")
    return "[" + name.replace("]", "]]") + "]"



def constraint_name(table: str, kind: str, identity: list[str], explicit: str | None) -> str:
    if explicit:
        return "CONSTRAINT " + quote(explicit) + " "
    fingerprint = hashlib.sha256("\0".join([table, kind, *identity]).encode()).hexdigest()[:20]
    return "CONSTRAINT " + quote(f"sqltk_{kind}_{fingerprint}") + " "

def native_type(value: str) -> str:
    """Validate and render SQL Server native types without executing expressions."""
    kind = value.strip().upper()
    kind = SQLSERVER_ALIASES.get(kind, kind)
    if kind in SIMPLE_TYPES["sqlserver"]:
        return kind
    match = re.fullmatch(rf"({alternation(SQLSERVER_TEMPORAL)})\(([0-7])\)", kind)
    if match:
        return kind
    match = re.fullmatch(
        r"(DECIMAL|NUMERIC)\(([1-9][0-9]?|[1-3][0-9]|38)(?:,([0-9]{1,2}))?\)", kind
    )
    if match:
        precision = int(match.group(2))
        scale = int(match.group(3) or 0)
        if precision > 38 or scale > precision:
            raise ValueError(f"Unsupported SQL Server precision: {value}")
        return kind
    match = re.fullmatch(
        rf"({alternation(SQLSERVER_LENGTH_TYPES)})\(([1-9][0-9]{{0,3}}|MAX)\)", kind
    )
    if match:
        size = match.group(2)
        limit = 4000 if match.group(1) in {"NCHAR", "NVARCHAR"} else 8000
        if size == "MAX" and match.group(1) in {"CHAR", "NCHAR", "BINARY"}:
            raise ValueError(f"MAX is not supported for {match.group(1)}")
        if size != "MAX" and int(size) > limit:
            raise ValueError(f"SQL Server {match.group(1)} limit is {limit}")
        return kind
    raise ValueError(f"Unsupported SQL Server type: {value}")


def index_key_bytes(db: Database, table, columns: list[str]) -> int:
    """Conservative upper bound on encoded SQL Server index key width."""
    total = 0
    for name in columns:
        column = next(item for item in table.columns if item.name.lower() == name.lower())
        kind = native_type(column.native_type)
        match = re.fullmatch(r"(N?CHAR|N?VARCHAR)\(([0-9]+)\)", kind)
        if match:
            total += int(match.group(2)) * (2 if match.group(1).startswith("N") else 1)
            if match.group(1).endswith("VARCHAR"):
                total += 2
        elif kind.endswith("(MAX)"):
            raise ValueError("SQL Server MAX columns cannot be primary/unique keys")
        elif kind in {"BIGINT", "FLOAT", "DATETIME"} or kind.startswith("DATETIME2("):
            total += 8
        elif kind in {"SMALLDATETIME", "INT", "REAL"}:
            total += 4
        elif kind == "UNIQUEIDENTIFIER":
            total += 16
        elif kind in {"TINYINT", "BIT"}:
            total += 1
        elif kind == "SMALLINT":
            total += 2
        elif kind == "DATE":
            total += 3
        elif kind.startswith("TIME("):
            total += 5
        elif kind.startswith("DATETIMEOFFSET("):
            total += 10
        elif kind.startswith(("DECIMAL(", "NUMERIC(")):
            precision = int(re.search(r"\((\d+)", kind).group(1))
            total += (
                5 if precision <= 9 else 9 if precision <= 19 else 13 if precision <= 28 else 17
            )
        elif kind.startswith(("BINARY(", "VARBINARY(")):
            match = re.search(r"\(([0-9]+)\)", kind)
            total += int(match.group(1)) + 2 if match else 1701
        else:
            total += 4
    if total > MAX_KEY_BYTES:
        raise ValueError("SQL Server primary/unique key exceeds 1700 bytes")
    return total


def render(db: Database) -> str:
    """Render public/dbo tables with PK, unique and FK constraints; fail closed otherwise."""
    from .cli import checked

    checked(db)
    if db.dialect.value not in {"generic", "sql_server"}:
        raise ValueError("SQL Server renderer accepts generic or sql_server IR only")
    if db.views or db.sequences:
        raise ValueError("SQL Server views and sequences are not supported by this renderer")
    from .ddl_templates import TableDDL, render_script

    statements = []
    deferred: list[str] = []
    column_types: dict[tuple[str, str], str] = {}
    for table in sorted(db.tables, key=lambda item: item.qualified_name):
        if table.schema_name.lower() not in {"public", "dbo"}:
            raise ValueError("SQL Server renderer currently maps public/dbo schema only")
        if table.check_constraints or table.indexes:
            raise ValueError("CHECK constraints and secondary indexes are not supported")
        if len(table.columns) > 1024:
            raise ValueError("SQL Server tables support at most 1024 columns")
        table_name = "dbo." + quote(table.name)
        definitions = []
        for column in table.columns:
            kind = native_type(column.native_type)
            if column.default is not None or column.is_identity:
                raise ValueError("Defaults and identity columns are not supported")
            column_types[(table.qualified_name, column.name.lower())] = kind
            definitions.append(
                "  "
                + quote(column.name)
                + " "
                + kind
                + (" NOT NULL" if not column.nullable else " NULL")
            )
        if table.primary_key:
            if len(table.primary_key.columns) > MAX_KEY_COLUMNS:
                raise ValueError("SQL Server primary keys support at most 16 columns")
            index_key_bytes(db, table, table.primary_key.columns)
            name = constraint_name(table.name, "pk", table.primary_key.columns, table.primary_key.name)
            definitions.append(
                "  "
                + name
                + "PRIMARY KEY NONCLUSTERED ("
                + ", ".join(quote(column) for column in table.primary_key.columns)
                + ")"
            )
        for constraint in table.unique_constraints:
            if len(constraint.columns) > MAX_KEY_COLUMNS:
                raise ValueError("SQL Server unique constraints support at most 16 columns")
            index_key_bytes(db, table, constraint.columns)
            name = constraint_name(table.name, "uq", constraint.columns, constraint.name)
            definitions.append(
                "  "
                + name
                + "UNIQUE ("
                + ", ".join(quote(column) for column in constraint.columns)
                + ")"
            )
        statements.append(TableDDL(table_name, [definition.lstrip() for definition in definitions]))
        for fk in table.foreign_keys:
            if fk.deferrable:
                raise ValueError("SQL Server does not support deferrable foreign keys")
            if "set_default" in {fk.on_delete.value, fk.on_update.value}:
                raise ValueError("SET DEFAULT actions require default expressions, which this renderer rejects")
            if "set_null" in {fk.on_delete.value, fk.on_update.value}:
                local_columns = {column.name.lower(): column for column in table.columns}
                if any(not local_columns[name.lower()].nullable for name in fk.columns):
                    raise ValueError("SET NULL actions require nullable foreign key columns")
            target = db.get_table(fk.ref_table, fk.ref_schema or "public")
            if target is None:
                raise DomainError("Foreign key target missing")
            for local, remote in zip(fk.columns, fk.ref_columns, strict=True):
                left = column_types[(table.qualified_name, local.lower())]
                # Target type is validated in the normal render pass; resolve it directly here.
                right_column = next(
                    column for column in target.columns if column.name.lower() == remote.lower()
                )
                right = native_type(right_column.native_type)
                if left != right:
                    raise ValueError(
                        f"SQL Server FK columns must have identical types: {local} and {remote}"
                    )
            identity = [*fk.columns, fk.ref_schema or "public", fk.ref_table, *fk.ref_columns]
            name = constraint_name(table.name, "fk", identity, fk.name)
            def action(item):
                if item.value == "restrict":
                    return "NO ACTION"
                return item.value.upper().replace("_", " ")
            if fk.on_delete == fk.on_update and fk.on_delete.value == "no_action":
                actions = ""
            else:
                actions = (
                    " ON DELETE " + action(fk.on_delete) + " ON UPDATE " + action(fk.on_update)
                )
            deferred.append(
                "ALTER TABLE "
                + table_name
                + " WITH CHECK ADD "
                + name
                + "FOREIGN KEY ("
                + ", ".join(map(quote, fk.columns))
                + ") REFERENCES dbo."
                + quote(fk.ref_table)
                + " ("
                + ", ".join(map(quote, fk.ref_columns))
                + ")"
                + actions
                + ";"
            )
    return render_script("sqlserver", statements, deferred)
