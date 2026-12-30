"""Non-interactive schema workbench. Never connects to a production database."""
from __future__ import annotations

import argparse
import csv
import hashlib
import io
import json
import os
from pathlib import Path
import re
import sys
import tempfile
import zipfile

from pydantic import ValidationError

from . import __version__
from .capabilities import scalar_type_supported
from .receipt import receipt
from .domain.schema.model import Database, Table, Column, PrimaryKey
from .domain.graph.dependency_graph import DependencyGraph
from .domain.errors import DomainError

MAX_INPUT = 16 * 1024 * 1024


def read_text(path: Path) -> str:
    return read_bytes(path).decode("utf-8-sig")


def read_bytes(path: Path) -> bytes:
    if not path.is_file():
        raise ValueError("Input must be a regular file of at most 16 MiB")
    with path.open("rb") as stream:
        data = stream.read(MAX_INPUT + 1)
    if len(data) > MAX_INPUT:
        raise ValueError("Input must be a regular file of at most 16 MiB")
    return data


def checked(db: Database) -> Database:
    """Validate both ends of constraints."""
    if db.ir_version != "1.0":
        raise ValueError(f"Unsupported IR version: {db.ir_version}")
    db.validate_references()
    for table in db.tables:
        if not table.name.strip() or not table.schema_name.strip() or not table.columns:
            raise ValueError("Tables require a nonempty schema, name and columns")
        cols = {c.name.lower(): c for c in table.columns}
        groups = [f.columns for f in table.foreign_keys]
        groups += [u.columns for u in table.unique_constraints]
        groups += [i.columns for i in table.indexes]
        if table.primary_key:
            groups.append(table.primary_key.columns)
        for group in groups:
            if len(set(c.lower() for c in group)) != len(group):
                raise ValueError(f"{table.qualified_name}: duplicate constraint columns")
            if any(c.lower() not in cols for c in group):
                raise ValueError(f"{table.qualified_name}: constraint references missing local column")
        for fk in table.foreign_keys:
            target = db.get_table(fk.ref_table, fk.ref_schema or "public")
            assert target is not None
            keys = ([target.primary_key.columns] if target.primary_key else [])
            keys += [u.columns for u in target.unique_constraints]
            keys += [i.columns for i in target.indexes if i.unique]
            if [c.lower() for c in fk.ref_columns] not in [[c.lower() for c in k] for k in keys]:
                raise ValueError(f"{table.qualified_name}: FK target has no matching primary/unique key")
    return db


def load(path: Path) -> Database:
    return checked(Database.from_json(read_text(path)))


def json_text(value: object) -> str:
    return json.dumps(value, ensure_ascii=False, indent=2, sort_keys=True) + "\n"


def emit(text: str, output: str, inputs: list[Path]) -> None:
    if output == "-":
        binary = getattr(sys.stdout, "buffer", None)
        if binary is None:
            sys.stdout.write(text)
        else:
            binary.write(text.encode("utf-8"))
        return
    write_file(text.encode("utf-8"), Path(output), inputs)


def write_file(data: bytes, path: Path, inputs: list[Path]) -> None:
    if path.is_symlink() or any(path.resolve() == p.resolve() for p in inputs):
        raise ValueError("Output must not overwrite an input or follow a symlink")
    # Never overwrite an existing result implicitly. os.link is atomic/no-clobber.
    fd, temporary = tempfile.mkstemp(prefix=".sqltoolkit-", dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        os.link(temporary, path)
    finally:
        Path(temporary).unlink(missing_ok=True)


def bool_value(value: object, *, default: bool) -> bool:
    if value is None or str(value).strip() == "":
        return default
    key = str(value).strip().lower()
    if key in {"true", "yes", "1"}:
        return True
    if key in {"false", "no", "0"}:
        return False
    raise ValueError(f"Invalid boolean: {value!r}")


def import_design(path: Path) -> Database:
    """Explicit design rows, not speculative inference from business data."""
    if path.suffix.lower() == ".csv":
        reader = csv.DictReader(io.StringIO(read_text(path), newline=""))
        if not reader.fieldnames or len(set(reader.fieldnames)) != len(reader.fieldnames):
            raise ValueError("Design requires unique column headers")
        rows = []
        for row in reader:
            rows.append(row)
            if len(rows) > 100000:
                raise ValueError("Too many design rows")
    elif path.suffix.lower() == ".xlsx":
        from openpyxl import load_workbook
        if path.stat().st_size > MAX_INPUT:
            raise ValueError("Workbook exceeds 16 MiB")
        with zipfile.ZipFile(path) as archive:
            if sum(i.file_size for i in archive.infolist()) > 64 * 1024 * 1024:
                raise ValueError("Expanded workbook exceeds 64 MiB")
        book = load_workbook(path, read_only=True, data_only=False, keep_links=False)
        try:
            if book.active is None:
                raise ValueError("Workbook requires an active worksheet")
            values = iter(book.active.iter_rows(values_only=True))
            header = next(values, ())
            if not header or any(not isinstance(k, str) for k in header) or len(set(header)) != len(header):
                raise ValueError("Workbook requires text column headers")
            rows = []
            for row in values:
                if any(isinstance(v, str) and v.startswith("=") for v in row):
                    raise ValueError("Formulas are not accepted in schema designs")
                if any(v is not None for v in row):
                    rows.append(dict(zip(header, row)))
                if len(rows) > 100000:
                    raise ValueError("Too many design rows")
        finally:
            book.close()
    else:
        raise ValueError("Design format must be .csv or .xlsx")
    if not rows:
        raise ValueError("Design has no columns")
    required = {"table", "column", "type"}
    allowed = required | {"schema", "nullable", "primary_key"}
    groups: dict[tuple[str, str], Table] = {}
    for number, row in enumerate(rows, 2):
        if not required <= set(row) or set(row) - allowed or None in row:
            raise ValueError(f"Row {number}: required headers table,column,type; optional schema,nullable,primary_key")
        if any(row[k] is None or not str(row[k]).strip() for k in required):
            raise ValueError(f"Row {number}: missing required value")
        schema, name = str(row.get("schema") or "public").strip(), str(row["table"]).strip()
        key = (schema.lower(), name.lower())
        table = groups.setdefault(key, Table(name=name, schema_name=schema))
        primary = bool_value(row.get("primary_key"), default=False)
        nullable = bool_value(row.get("nullable"), default=not primary)
        if primary and nullable:
            raise ValueError(f"Row {number}: primary key cannot be nullable")
        column = Column(name=str(row["column"]), native_type=str(row["type"]), nullable=nullable)
        if column.name.lower() in {c.name.lower() for c in table.columns}:
            raise ValueError(f"Row {number}: duplicate column")
        table.columns.append(column)
        if primary:
            if table.primary_key is None:
                table.primary_key = PrimaryKey(columns=[column.name])
            else:
                table.primary_key.columns.append(column.name)
    return checked(Database(tables=list(groups.values())))


def diff(before: Database, after: Database) -> dict:
    """Conservative structural review report; no guessed renames or migration SQL."""
    def tables(db):
        return {(t['schema_name'] + '.' + t['name']).lower(): t for t in db.canonical()['tables']}
    old, new = tables(before), tables(after)
    changes = []
    for name in sorted(old.keys() | new.keys()):
        if name not in new:
            changes.append({"object": name, "operation": "drop_table", "requires_review": True})
        elif name not in old:
            changes.append({"object": name, "operation": "add_table", "requires_review": True})
        elif old[name] != new[name]:
            changes.append({"object": name, "operation": "change_table", "requires_review": True,
                            "before": old[name], "after": new[name]})
    for kind in ("views", "sequences"):
        a = sorted((v.model_dump(mode="json") for v in getattr(before, kind)), key=lambda x: json_text(x))
        b = sorted((v.model_dump(mode="json") for v in getattr(after, kind)), key=lambda x: json_text(x))
        if a != b:
            changes.append({"object": kind, "operation": "change_collection", "requires_review": True,
                            "before": a, "after": b})
    if before.dialect != after.dialect:
        changes.append({"object": "dialect", "operation": "change_dialect", "requires_review": True})
    return {"report_version": "1.0", "changed": bool(changes), "changes": changes,
            "automatic_execution": False}


def quote(name: str) -> str:
    if "\x00" in name:
        raise ValueError("NUL in identifier")
    return '"' + name.replace('"', '""') + '"'


def sqlite_ddl(db: Database) -> str:
    """Render a review script from the bounded SQLite adapter."""
    from .ddl_templates import render_script

    return render_script("sqlite", sqlite_tables(db))


def sqlite_definitions(db: Database) -> list[str]:
    from .ddl_templates import render_tables

    return render_tables(sqlite_tables(db))


def sqlite_tables(db: Database):
    from .ddl_templates import TableDDL

    if db.views or db.sequences:
        raise ValueError("SQLite renderer does not yet support views or sequences")
    if db.dialect.value not in {"generic", "sqlite"}:
        raise ValueError("Cross-dialect conversion requires a dedicated type adapter")
    names = [t.name.lower() for t in db.tables]
    if len(set(names)) != len(names):
        raise ValueError("SQLite cannot flatten duplicate table names from different schemas")
    result = []
    for table in sorted(db.tables, key=lambda t: t.qualified_name):
        if table.schema_name not in {"public", "main"}:
            raise ValueError("SQLite adapter supports public/main schemas only")
        if table.check_constraints or table.indexes:
            raise ValueError("SQLite renderer does not yet support checks or secondary indexes")
        lines = []
        for col in table.columns:
            kind = col.native_type.upper()
            if not scalar_type_supported("sqlite", kind):
                raise ValueError(f"Unsupported SQLite type: {col.native_type}")
            if col.default is not None or col.is_identity:
                raise ValueError("Defaults and identity require explicit adapter support")
            lines.append(quote(col.name) + " " + kind + (" NOT NULL" if not col.nullable else ""))
        if table.primary_key:
            lines.append("PRIMARY KEY (" + ", ".join(map(quote, table.primary_key.columns)) + ")")
        for unique in table.unique_constraints:
            lines.append("UNIQUE (" + ", ".join(map(quote, unique.columns)) + ")")
        for fk in table.foreign_keys:
            if fk.deferrable:
                raise ValueError("Deferred constraints require explicit adapter support")
            action = lambda a: a.value.upper().replace("_", " ")
            lines.append("FOREIGN KEY (" + ", ".join(map(quote, fk.columns)) + ") REFERENCES " + quote(fk.ref_table)
                         + " (" + ", ".join(map(quote, fk.ref_columns)) + ") ON DELETE " + action(fk.on_delete)
                         + " ON UPDATE " + action(fk.on_update))
        result.append(TableDDL(quote(table.name), lines))
    return result


def documentation(db: Database) -> str:
    def esc(value: object) -> str:
        import html

        escaped = html.escape(str(value)).replace("|", "&#124;")
        return re.sub(r"([\\`*_[\]#])", r"\\\1", " ".join(escaped.splitlines()))

    text = ["# Database schema", "", f"Dialect: {db.dialect.value}", ""]
    for table in sorted(db.tables, key=lambda item: item.qualified_name):
        text += ["## " + esc(table.qualified_name), ""]
        if table.comment:
            text += [esc(table.comment), ""]
        text += [
            "| Column | Type | Nullable | Default | Identity | Description |",
            "|---|---|---|---|---|---|",
        ]
        for col in table.columns:
            cells = (col.name, col.native_type, str(col.nullable).lower(), col.default or "",
                     str(col.is_identity).lower(), col.comment or "")
            text.append("| " + " | ".join(map(esc, cells)) + " |")
        text += ["", "Primary key: " + esc(", ".join(table.primary_key.columns) if table.primary_key else "none"), ""]
        for fk in sorted(table.foreign_keys, key=lambda item: (item.name or "", item.columns)):
            target = f"{fk.ref_schema or 'public'}.{fk.ref_table}"
            text.append(f"- Foreign key: {esc(', '.join(fk.columns))} → {esc(target)} "
                        f"({esc(', '.join(fk.ref_columns))}), delete {fk.on_delete.value}, update {fk.on_update.value}")
        for unique in sorted(table.unique_constraints, key=lambda item: (item.name or "", item.columns)):
            text.append("- Unique: " + esc(", ".join(unique.columns)))
        for check in sorted(table.check_constraints, key=lambda item: (item.name or "", item.expression)):
            text.append("- Check: " + esc(check.expression))
        for index in sorted(table.indexes, key=lambda item: item.name):
            text.append(f"- {'Unique index' if index.unique else 'Index'}: {esc(index.name)} "
                        f"({esc(', '.join(index.columns))})")
        text.append("")
    for view in sorted(db.views, key=lambda item: item.qualified_name):
        text += [f"## View {esc(view.qualified_name)}", "", esc(view.definition), ""]
    for sequence in sorted(db.sequences, key=lambda item: (item.schema_name, item.name)):
        text += [f"## Sequence {esc(sequence.schema_name)}.{esc(sequence.name)}", "",
                 f"Start {sequence.start}, increment {sequence.increment}", ""]
    return "\n".join(text) + "\n"


def erd(db: Database) -> str:
    """Portable Graphviz DOT, quoted identifiers and labels, no shell execution."""
    lines = ['digraph schema {', '  rankdir=LR;', '  node [shape=box];']
    for table in sorted(db.tables, key=lambda t: t.qualified_name):
        label = table.qualified_name + "\n" + "\n".join(c.name + ": " + c.native_type for c in table.columns)
        lines.append("  " + json.dumps(table.qualified_name) + " [label=" + json.dumps(label) + "];")
        for fk in table.foreign_keys:
            target = (fk.ref_schema or "public").lower() + "." + fk.ref_table.lower()
            lines.append("  " + json.dumps(table.qualified_name) + " -> " + json.dumps(target) + " [label=" + json.dumps(", ".join(fk.columns)) + "];")
    return "\n".join(lines + ["}", ""])


def import_ddl(path: Path) -> Database:
    return parse_sqlite_ddl(read_text(path))


def inspect_sqlite(path: Path) -> Database:
    """Read table definitions from a local SQLite database without reading rows."""
    import sqlite3
    from contextlib import closing

    if not path.is_file():
        raise ValueError("SQLite input must be an existing regular file")
    uri = path.resolve().as_uri() + "?mode=ro"
    try:
        with closing(sqlite3.connect(uri, uri=True, timeout=1)) as connection:
            connection.execute("PRAGMA query_only = ON")
            connection.execute("PRAGMA trusted_schema = OFF")
            objects = connection.execute(
                "SELECT type, name, sql FROM main.sqlite_schema "
                "WHERE sql IS NOT NULL ORDER BY name LIMIT 10001"
            )
            definitions = []
            size = 0
            for kind, name, definition in objects:
                if kind != "table" or name.lower().startswith("sqlite_"):
                    raise ValueError(f"Unsupported SQLite catalog object: {kind} {name!r}")
                size += len(definition.encode("utf-8")) + 2
                if size > MAX_INPUT or len(definitions) >= 10000:
                    raise ValueError("SQLite catalog exceeds the DDL import limits")
                definitions.append(definition)
    except sqlite3.Error as exc:
        raise ValueError(f"Cannot read SQLite catalog: {exc}") from exc
    return parse_sqlite_ddl(";\n".join(definitions))


def parse_sqlite_ddl(source: str) -> Database:
    """Offline SQLite DDL -> IR, using SQLite's own catalog in an isolated memory DB.

    Authorizer accepts CREATE TABLE and catalog activity only. No scripts, files,
    extensions, PRAGMAs, DML, views, triggers or virtual tables are executed.
    Reject features absent from the IR importer rather than discarding them.
    """
    import sqlite3
    import sqlglot
    from sqlglot import expressions as exp
    from .domain.schema.model import ForeignKey, UniqueConstraint
    from .domain.schema.types import ReferentialAction, SqlDialect
    try:
        statements = sqlglot.parse(source, read="sqlite", error_level="RAISE")
    except sqlglot.errors.SqlglotError as exc:
        raise ValueError("Invalid SQLite DDL: " + str(exc)) from exc
    if not statements or len(statements) > 10000:
        raise ValueError("DDL requires 1..10000 CREATE TABLE statements")
    for statement in statements:
        if not isinstance(statement, exp.Create) or statement.kind != "TABLE" or not isinstance(statement.this, exp.Schema):
            raise ValueError("Only explicit SQLite CREATE TABLE definitions are accepted")
        if statement.expression is not None or statement.this.this.db or statement.this.this.catalog:
            raise ValueError("DDL import supports unqualified table definitions only")
        # This importer deliberately supports exactly the renderer's bounded subset.
        allowed_constraints = (exp.NotNullColumnConstraint, exp.PrimaryKeyColumnConstraint,
                               exp.UniqueColumnConstraint, exp.Reference)
        for item in statement.this.expressions:
            if isinstance(item, exp.ColumnDef):
                if any(not isinstance(c.kind, allowed_constraints) for c in item.constraints):
                    raise ValueError("Unsupported column constraint in DDL import")
            elif not isinstance(item, (exp.PrimaryKey, exp.UniqueColumnConstraint, exp.ForeignKey)):
                raise ValueError("Unsupported table constraint in DDL import")
        if any(isinstance(node, exp.CheckColumnConstraint) for node in statement.walk()):
            raise ValueError("CHECK import is not supported")
        # Reject syntax not represented by SQLite catalog below (including deferred FKs).
        if any(token in source.upper() for token in ("DEFERRABLE", "AUTOINCREMENT", "WITHOUT ROWID", "STRICT", "COLLATE", "ON CONFLICT", "IF NOT EXISTS", "MATCH", "CONSTRAINT", " ASC", " DESC")):
            raise ValueError("DDL contains options not represented by this importer")
    connection = sqlite3.connect(":memory:")
    try:
        allowed = {sqlite3.SQLITE_CREATE_TABLE, sqlite3.SQLITE_CREATE_INDEX,
                   sqlite3.SQLITE_READ, sqlite3.SQLITE_INSERT, sqlite3.SQLITE_UPDATE}
        def authorize(action, first, second, database, trigger):
            if database != "main" or trigger is not None:
                return sqlite3.SQLITE_DENY
            if action == sqlite3.SQLITE_READ:
                return sqlite3.SQLITE_OK
            if action in {sqlite3.SQLITE_INSERT, sqlite3.SQLITE_UPDATE}:
                return sqlite3.SQLITE_OK if first == "sqlite_master" else sqlite3.SQLITE_DENY
            return sqlite3.SQLITE_OK if action in allowed else sqlite3.SQLITE_DENY
        connection.set_authorizer(authorize)
        # Execute original validated text only in this throwaway memory database.
        # Re-rendering the AST can turn INT PRIMARY KEY into INTEGER PRIMARY KEY,
        # which changes SQLite rowid/null semantics.
        connection.executescript(source)
        connection.set_authorizer(None)
        tables = []
        names = [r[0] for r in connection.execute("SELECT name FROM sqlite_master WHERE type='table' ORDER BY name")]
        for name in names:
            if name.startswith("sqlite_"):
                raise ValueError("Internal SQLite tables are not supported")
            table = Table(name=name)
            columns = list(connection.execute("PRAGMA table_info(" + quote(name) + ")"))
            for cid, colname, kind, notnull, default, pk in columns:
                if not kind or default is not None:
                    raise ValueError("Explicit types required; defaults unsupported")
                table.columns.append(Column(name=colname, native_type=kind, nullable=not bool(notnull or pk)))
            primary = [r[1] for r in sorted(columns, key=lambda r: r[5]) if r[5]]
            if any(r[5] and not r[3] for r in columns):
                rowid_alias = len(primary) == 1 and any(r[5] and r[2].upper() == "INTEGER" for r in columns)
                if not rowid_alias:
                    raise ValueError("Nullable SQLite primary keys cannot be imported without changing semantics")
            if primary:
                table.primary_key = PrimaryKey(columns=primary)
            for index in connection.execute("PRAGMA index_list(" + quote(name) + ")"):
                if index[3] == "u":
                    cols = [r[2] for r in connection.execute("PRAGMA index_info(" + quote(index[1]) + ")")]
                    table.unique_constraints.append(UniqueConstraint(columns=cols))
            groups = {}
            for fk in connection.execute("PRAGMA foreign_key_list(" + quote(name) + ")"):
                groups.setdefault(fk[0], []).append(fk)
            for values in groups.values():
                values.sort(key=lambda r: r[1])
                if any(r[4] is None for r in values):
                    raise ValueError("FK target columns must be explicit")
                action = lambda text: ReferentialAction(text.lower().replace(" ", "_"))
                table.foreign_keys.append(ForeignKey(columns=[r[3] for r in values], ref_table=values[0][2],
                    ref_columns=[r[4] for r in values], on_update=action(values[0][5]), on_delete=action(values[0][6])))
            tables.append(table)
        result = checked(Database(dialect=SqlDialect.SQLITE, tables=tables))
        sqlite_ddl(result)  # Reject unsupported types before producing any result.
        return result
    except (sqlite3.Error, sqlglot.errors.SqlglotError) as exc:
        raise ValueError("Invalid or unsupported SQLite DDL: " + str(exc)) from exc
    finally:
        connection.close()


REVIEW_OPERATIONS = ("validate", "plan", "diff", "catalog-diff")


def schema_review(operation: str, databases: list[Database]) -> dict:
    if operation == "diff":
        return diff(*databases)
    db = databases[0]
    if operation == "validate":
        return {
            "valid": True,
            "tables": len(db.tables),
            "schema_sha256": hashlib.sha256(json_text(db.canonical()).encode()).hexdigest(),
        }
    report = DependencyGraph.from_database(db).build_plan().model_dump(mode="json")
    report["scope"] = "structural dependency plan; not executable or dialect-approved"
    return report


def build_receipt(operation: str, paths: list[Path]) -> dict:
    required = 2 if operation in {"diff", "catalog-diff"} else 1
    if len(paths) != required:
        raise ValueError(f"{operation} requires {required} schema inputs")
    inputs = [read_bytes(path) for path in paths]
    if operation == "catalog-diff":
        from .catalog import compare, read_inventory
        report = compare(*(read_inventory(data) for data in inputs))
    else:
        databases = [checked(Database.from_json(data.decode("utf-8-sig"))) for data in inputs]
        report = schema_review(operation, databases)
    result = json_text(report).encode("utf-8")
    return receipt(__version__, operation, inputs, result)


def render_schema(db: Database, dialect: str) -> str:
    if dialect == "postgres":
        from .postgres import render
        return render(db)
    if dialect == "sqlserver":
        from .sqlserver import render
        return render(db)
    return sqlite_ddl(db)


def compile_design(paths: list[Path], layout: str, dialect: str, schema: str | None) -> str:
    if layout == "sheets":
        from .sheets import import_sheets
        inputs = ((path, read_bytes(path)) for path in paths)
        default_schema = "dbo" if dialect == "sqlserver" else "public"
        db = checked(import_sheets(inputs, schema or default_schema))
    else:
        if len(paths) != 1 or schema is not None:
            raise ValueError("Tabular and IR compilation each require one input and use its schema names")
        db = import_design(paths[0]) if layout == "tabular" else load(paths[0])
    return render_schema(db, dialect)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="sqltoolkit", description="Offline schema validation, design import and review. Never applies migrations.")
    parser.add_argument("--version", action="version", version=f"SQL Toolkit {__version__}")
    sub = parser.add_subparsers(dest="command", required=True)
    for engine, schema in (("postgres", "public"), ("sqlserver", "dbo")):
        cmd = sub.add_parser(f"catalog-{engine}", help="Inventory one schema using catalog metadata")
        cmd.add_argument("--schema", default=schema)
        cmd.add_argument("-o", "--output", default="-")
    for name in ("receipt", "verify-receipt"):
        cmd = sub.add_parser(name)
        if name == "verify-receipt":
            cmd.add_argument("receipt", type=Path)
        cmd.add_argument("operation", choices=REVIEW_OPERATIONS)
        cmd.add_argument("schemas", type=Path, nargs="+")
        cmd.add_argument("-o", "--output", default="-")
    arg = sub.add_parser("check-sqlite-roundtrip", help="Report structural changes after SQLite export and re-import")
    arg.add_argument("input", type=Path, help="SQLite CREATE TABLE script")
    arg.add_argument("-o", "--output", default="-")
    for name in ("validate", "normalize", "plan", "docs", "sqlite-ddl", "import-design", "import-ddl", "inspect-sqlite", "erd", "postgres-ddl", "sqlserver-ddl"):
        cmd = sub.add_parser(name)
        cmd.add_argument("input", type=Path)
        cmd.add_argument("-o", "--output", default="-")
    for name in ("diff", "catalog-diff"):
        cmd = sub.add_parser(name)
        cmd.add_argument("before", type=Path)
        cmd.add_argument("after", type=Path)
        cmd.add_argument("-o", "--output", default="-")
        cmd.add_argument("--check", action="store_true", help="Exit 3 when schemas differ")
    cmd = sub.add_parser("acceptance-matrix", help="List supported DDL types and constraints")
    cmd.add_argument("dialect", choices=("postgres", "sqlserver", "sqlite"))
    cmd.add_argument("-o", "--output", default="-")
    cmd = sub.add_parser("verify-delivery", help="Verify bundle and optionally input hashes")
    cmd.add_argument("package", type=Path)
    cmd.add_argument("--design", action="append", type=Path, default=[])
    cmd.add_argument("--baseline", type=Path)
    cmd = sub.add_parser("prepare-delivery", help="Prepare and rehearse a DBA review bundle")
    cmd.add_argument("designs", nargs="+", type=Path)
    cmd.add_argument("--baseline", required=True, type=Path)
    cmd.add_argument("--dialect", choices=("postgres", "sqlserver", "sqlite"), required=True)
    cmd.add_argument("--target-version", required=True)
    cmd.add_argument("--schema")
    cmd.add_argument("--image", help="Preloaded official PostgreSQL or SQL Server image")
    cmd.add_argument("-o", "--output", required=True, type=Path)
    cmd = sub.add_parser("export-sheets", help="Export a loss-checked Excel design")
    cmd.add_argument("input", type=Path)
    cmd.add_argument("-o", "--output", required=True, type=Path)
    cmd = sub.add_parser("compile-design", help="Compile a design to a reviewable DDL script")
    cmd.add_argument("designs", nargs="+", type=Path)
    cmd.add_argument("--layout", choices=("sheets", "tabular", "ir"), required=True)
    cmd.add_argument("--dialect", choices=("postgres", "sqlserver", "sqlite"), required=True)
    cmd.add_argument("--schema", help="Single schema for the workbook layout")
    cmd.add_argument("-o", "--output", default="-")
    cmd = sub.add_parser("import-sheets", help="Read CSV or Excel designs with one sheet per table")
    cmd.add_argument("designs", nargs="+", type=Path)
    cmd.add_argument("--schema", default="dbo")
    cmd.add_argument("-o", "--output", default="-")
    cmd = sub.add_parser("package-audit", help="Inspect dependency and license declarations in wheel files")
    cmd.add_argument("wheels", nargs="+", type=Path)
    cmd.add_argument("-o", "--output", default="-")
    args = parser.parse_args(argv)
    try:
        status = 0
        if args.command == "acceptance-matrix":
            from .capabilities import acceptance_matrix
            emit(json_text(acceptance_matrix(args.dialect)), args.output, [])
            return 0
        if args.command == "verify-delivery":
            from .delivery import verify
            report = verify(args.package, args.design, args.baseline)
            emit(json_text(report), "-", [])
            return 0 if report["matches"] else 3
        if args.command == "prepare-delivery":
            from .delivery import prepare

            if args.output.suffix.lower() != ".zip" or args.output.exists() or args.output.is_symlink():
                raise ValueError("Provide a new .zip file for the delivery bundle")
            package, passed = prepare(args.designs, args.baseline, args.dialect,
                                      args.target_version, args.schema, args.image)
            write_file(package, args.output, [*args.designs, args.baseline])
            return 0 if passed else 3
        if args.command == "export-sheets":
            from .workbook import export_sheets
            if args.output.suffix.lower() != ".xlsx":
                raise ValueError("Workbook output must have an .xlsx extension")
            write_file(export_sheets(load(args.input)), args.output, [args.input])
            return 0
        if args.command == "compile-design":
            sql = compile_design(args.designs, args.layout, args.dialect, args.schema)
            emit(sql, args.output, args.designs)
            return 0
        if args.command == "import-sheets":
            from .sheets import import_sheets
            designs = ((path, read_bytes(path)) for path in args.designs)
            db = checked(import_sheets(designs, args.schema))
            emit(json_text(db.canonical()), args.output, args.designs)
            return 0
        if args.command == "package-audit":
            from .package_audit import wheel_record
            packages = sorted(map(wheel_record, args.wheels), key=lambda row: (row["name"], row["version"], row["sha256"]))
            emit(json_text({"format": "sqltoolkit-package-audit/v1", "packages": packages}), args.output, args.wheels)
            return 0
        if args.command in {"catalog-postgres", "catalog-sqlserver"}:
            from . import catalog
            if not args.schema or len(args.schema) > 128:
                raise ValueError("A schema name of 1 to 128 characters is required")
            action = catalog.postgres if args.command == "catalog-postgres" else catalog.sqlserver
            emit(json_text(action(args.schema)), args.output, [])
            return 0
        if args.command in {"receipt", "verify-receipt"}:
            inputs = args.schemas.copy()
            actual = build_receipt(args.operation, inputs)
            if args.command == "receipt":
                result = json_text(actual)
            else:
                inputs.append(args.receipt)
                expected = json.loads(read_text(args.receipt))
                matches = actual == expected
                result = json_text({"matches": matches, "actual": actual})
                status = 0 if matches else 3
            emit(result, args.output, inputs)
            return status
        inputs = [args.before, args.after] if args.command in {"diff", "catalog-diff"} else [args.input]
        if args.command in {"diff", "catalog-diff"}:
            if args.command == "catalog-diff":
                from .catalog import compare, read_inventory
                report = compare(*(read_inventory(read_bytes(path)) for path in inputs))
            else:
                report = schema_review("diff", [load(args.before), load(args.after)])
            result = json_text(report)
            status = 3 if args.check and report["changed"] else 0
        elif args.command == "check-sqlite-roundtrip":
            source = import_ddl(args.input)
            restored = parse_sqlite_ddl("\n".join(sqlite_definitions(source)))
            report = diff(source, restored)
            result = json_text(report)
            status = 3 if report["changed"] else 0
        else:
            readers = {
                "import-design": import_design,
                "import-ddl": import_ddl,
                "inspect-sqlite": inspect_sqlite,
            }
            if args.command == "inspect-sqlite":
                database = args.input.resolve()
                inputs.extend(database.with_name(database.name + suffix)
                              for suffix in ("-wal", "-shm", "-journal"))
            db = readers.get(args.command, load)(args.input)
            if args.command in {"normalize", *readers}:
                result = json_text(db.canonical())
            elif args.command in REVIEW_OPERATIONS:
                result = json_text(schema_review(args.command, [db]))
            elif args.command in {"postgres-ddl", "sqlserver-ddl"}:
                result = render_schema(db, args.command.removesuffix("-ddl"))
            elif args.command == "erd":
                result = erd(db)
            elif args.command == "docs":
                result = documentation(db)
            else:
                result = sqlite_ddl(db)
        emit(result, args.output, inputs)
        return status
    except (ValueError, OSError, ValidationError, DomainError, ImportError, zipfile.BadZipFile, csv.Error, KeyError) as exc:
        print(json_text({"error": str(exc), "command": args.command}), file=sys.stderr, end="")
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
