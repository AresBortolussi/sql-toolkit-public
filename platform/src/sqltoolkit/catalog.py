"""Bounded catalog inventory, independent of the schema renderer."""

from contextlib import closing
import json
import os
import subprocess
import tempfile

MAX_ROWS = 10000
MAX_OUTPUT = 16 * 1024 * 1024

PG_SQL = """
BEGIN TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY;
SET LOCAL statement_timeout = '10s';
SET LOCAL search_path = pg_catalog;
WITH relations AS (
    SELECT c.oid, c.relname::text AS object_name, c.relkind::text AS kind
    FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
    WHERE n.nspname = :'schema' AND c.relkind IN ('r','p','v','m','f','S')
), entries AS (
    SELECT r.object_name, 'object' AS kind, 0 AS position, r.object_name AS name,
           r.kind AS native_type, NULL::boolean AS nullable,
           CASE WHEN r.kind IN ('v','m') THEN pg_get_viewdef(r.oid, false) END AS definition
    FROM relations r
    UNION ALL
    SELECT r.object_name, 'column', a.attnum, a.attname,
           format_type(a.atttypid, a.atttypmod), NOT a.attnotnull,
           pg_get_expr(d.adbin, d.adrelid, false)
    FROM relations r
    JOIN pg_attribute a ON a.attrelid = r.oid AND a.attnum > 0 AND NOT a.attisdropped
    LEFT JOIN pg_attrdef d ON d.adrelid = r.oid AND d.adnum = a.attnum
    WHERE r.kind <> 'S'
    UNION ALL
    SELECT r.object_name, 'constraint', 0, c.conname, c.contype::text,
           NULL, pg_get_constraintdef(c.oid, false)
    FROM relations r JOIN pg_constraint c ON c.conrelid = r.oid
    UNION ALL
    SELECT r.object_name, 'index', 0, i.relname, NULL, NULL, pg_get_indexdef(i.oid)
    FROM relations r JOIN pg_index x ON x.indrelid = r.oid
    JOIN pg_class i ON i.oid = x.indexrelid
)
SELECT row_to_json(entry)::text
FROM (
    SELECT * FROM entries ORDER BY object_name, kind, position, name LIMIT 10001
) AS entry;
ROLLBACK;
"""

SQLSERVER_SQL = """
WITH relations AS (
    SELECT o.object_id, o.name COLLATE DATABASE_DEFAULT AS object_name, o.type AS kind
    FROM sys.objects o JOIN sys.schemas s ON s.schema_id = o.schema_id
    WHERE s.name = %s AND o.type IN ('U','V','SO','ET') AND o.is_ms_shipped = 0
), entries AS (
    SELECT r.object_name, 'object' AS kind, 0 AS position, r.object_name AS name,
           RTRIM(r.kind) COLLATE DATABASE_DEFAULT AS native_type, CAST(NULL AS bit) AS nullable,
           OBJECT_DEFINITION(r.object_id) COLLATE DATABASE_DEFAULT AS definition
    FROM relations r
    UNION ALL
    SELECT r.object_name, 'column', c.column_id, c.name COLLATE DATABASE_DEFAULT,
           CONCAT(SCHEMA_NAME(t.schema_id), '.', t.name, ' [bytes=', c.max_length,
                  ', precision=', c.precision, ', scale=', c.scale, ']') COLLATE DATABASE_DEFAULT,
           c.is_nullable, COALESCE(cc.definition COLLATE DATABASE_DEFAULT, dc.definition COLLATE DATABASE_DEFAULT)
    FROM relations r JOIN sys.columns c ON c.object_id = r.object_id
    JOIN sys.types t ON t.user_type_id = c.user_type_id
    LEFT JOIN sys.computed_columns cc ON cc.object_id = c.object_id AND cc.column_id = c.column_id
    LEFT JOIN sys.default_constraints dc ON dc.object_id = c.default_object_id
    UNION ALL
    SELECT r.object_name, 'constraint', 0, c.name COLLATE DATABASE_DEFAULT, RTRIM(c.type) COLLATE DATABASE_DEFAULT, NULL,
           OBJECT_DEFINITION(c.object_id) COLLATE DATABASE_DEFAULT
    FROM relations r JOIN sys.objects c ON c.parent_object_id = r.object_id
    WHERE c.type IN ('PK','UQ','F','C','D')
    UNION ALL
    SELECT r.object_name, 'foreign-key-column', fc.constraint_column_id, f.name COLLATE DATABASE_DEFAULT,
           p.name COLLATE DATABASE_DEFAULT, NULL, CONCAT(QUOTENAME(OBJECT_SCHEMA_NAME(f.referenced_object_id)),
           '.', QUOTENAME(OBJECT_NAME(f.referenced_object_id)), '.', QUOTENAME(target.name),
           ' ON DELETE ', f.delete_referential_action_desc, ' ON UPDATE ', f.update_referential_action_desc) COLLATE DATABASE_DEFAULT
    FROM relations r JOIN sys.foreign_keys f ON f.parent_object_id = r.object_id
    JOIN sys.foreign_key_columns fc ON fc.constraint_object_id = f.object_id
    JOIN sys.columns p ON p.object_id = fc.parent_object_id AND p.column_id = fc.parent_column_id
    JOIN sys.columns target ON target.object_id = fc.referenced_object_id AND target.column_id = fc.referenced_column_id
    UNION ALL
    SELECT r.object_name, 'index-column', ic.index_column_id, i.name COLLATE DATABASE_DEFAULT, c.name COLLATE DATABASE_DEFAULT, NULL,
           CONCAT(i.type_desc, ' KEY ', ic.key_ordinal, ' UNIQUE ', i.is_unique,
                  ' DESC ', ic.is_descending_key, ' INCLUDED ', ic.is_included_column,
                  ' FILTER ', i.filter_definition) COLLATE DATABASE_DEFAULT
    FROM relations r JOIN sys.indexes i ON i.object_id = r.object_id AND i.name IS NOT NULL
    JOIN sys.index_columns ic ON ic.object_id = i.object_id AND ic.index_id = i.index_id
    JOIN sys.columns c ON c.object_id = ic.object_id AND c.column_id = ic.column_id
)
SELECT TOP (10001) object_name, kind, position, name, native_type, nullable, definition
FROM entries ORDER BY object_name, kind, position, name;
"""


def inventory(engine: str, schema: str, rows) -> dict:
    entries = []
    size = 0
    for row in rows:
        size += len(json.dumps(row, ensure_ascii=False).encode("utf-8"))
        if len(entries) >= MAX_ROWS or size > MAX_OUTPUT:
            raise ValueError("Catalog exceeds 10,000 rows or 16 MiB")
        entries.append(row)
    if not entries:
        raise ValueError("No visible objects in the selected schema; check its name and metadata permissions")
    entries.sort(key=lambda entry: (entry["object_name"], entry["kind"], entry["position"], entry["name"],
                                    entry["native_type"] or "", entry["definition"] or ""))
    return {"format": "sqltoolkit-catalog/v1", "engine": engine, "schema": schema, "entries": entries}


def postgres(schema: str) -> dict:
    # Connections come from normal libpq configuration (e.g. PGSERVICE). Never echo it.
    with tempfile.TemporaryFile() as output:
        try:
            completed = subprocess.run(
                ["psql", "-X", "-w", "-qAt", "-v", "ON_ERROR_STOP=1",
                 "-v", f"schema={schema}", "-f", "-"],
                input=PG_SQL.encode("utf-8"), stdout=output, stderr=subprocess.DEVNULL,
                env={**os.environ, "PGCONNECT_TIMEOUT": "5", "PGCLIENTENCODING": "UTF8"},
                timeout=20,
            )
        except subprocess.TimeoutExpired as exc:
            raise ValueError("PostgreSQL catalog query timed out") from exc
        if completed.returncode:
            raise ValueError("PostgreSQL catalog query failed; check the libpq profile and permissions")
        if output.tell() > MAX_OUTPUT:
            raise ValueError("Catalog exceeds 16 MiB")
        output.seek(0)
        return inventory("postgres", schema, (json.loads(line) for line in output if line.strip()))


def sqlserver(schema: str) -> dict:
    import pymssql

    variables = ("HOST", "DATABASE", "USER", "PASSWORD")
    config = {name.lower(): os.getenv(f"SQLTK_SQLSERVER_{name}") for name in variables}
    if not all(config.values()):
        raise ValueError("Set SQLTK_SQLSERVER_HOST, DATABASE, USER and PASSWORD for a metadata-only account")
    try:
        with closing(pymssql.connect(
            server=config["host"], database=config["database"], user=config["user"],
            password=config["password"], login_timeout=5, timeout=15, tds_version="7.4",
            encryption="require", autocommit=True,
        )) as connection:
            return sqlserver_on_connection(connection, schema)
    except pymssql.Error as exc:
        raise ValueError("SQL Server catalog query failed; check the connection and metadata permissions") from exc


def sqlserver_on_connection(connection, schema: str) -> dict:
    with closing(connection.cursor(as_dict=True)) as cursor:
        cursor.execute(SQLSERVER_SQL, (schema,))
        return inventory("sqlserver", schema, cursor)


def read_inventory(data: bytes) -> dict:
    document = json.loads(data)
    if not isinstance(document, dict) or set(document) != {"format", "engine", "schema", "entries"}:
        raise ValueError("Expected a complete catalog inventory")
    if document["format"] != "sqltoolkit-catalog/v1" or document["engine"] not in ("postgres", "sqlserver"):
        raise ValueError("Unsupported catalog engine or version")
    schema, entries = document["schema"], document["entries"]
    if not isinstance(schema, str) or not schema or not isinstance(entries, list):
        raise ValueError("Catalog needs a schema name and an entry list")
    fields = {"object_name", "kind", "position", "name", "native_type", "nullable", "definition"}
    for record in entries:
        if (not isinstance(record, dict) or set(record) != fields
                or any(not isinstance(record[key], str) for key in ("object_name", "kind", "name"))
                or type(record["position"]) is not int
                or not isinstance(record["nullable"], (bool, type(None)))
                or any(not isinstance(record[key], (str, type(None))) for key in ("native_type", "definition"))):
            raise ValueError("Invalid catalog entry")
    return inventory(document["engine"], schema, entries)


def compare(before: dict, after: dict) -> dict:
    from collections import Counter

    if (before["engine"], before["schema"]) != (after["engine"], after["schema"]):
        raise ValueError("Compare catalogs of the same engine and schema")
    old, new = (
        Counter(json.dumps(entry, sort_keys=True) for entry in doc["entries"])
        for doc in (before, after)
    )
    added = [json.loads(entry) for entry in sorted((new - old).elements())]
    removed = [json.loads(entry) for entry in sorted((old - new).elements())]
    return {"format": "sqltoolkit-catalog-diff/v1", "engine": before["engine"], "schema": before["schema"],
            "changed": bool(added or removed), "added": added, "removed": removed}
