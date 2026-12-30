"""Type policies shared by DDL adapters and the DBA acceptance matrix."""

import re

SIMPLE_TYPES = {
    "sqlite": (
        "INTEGER", "INT", "BIGINT", "SMALLINT", "REAL", "DOUBLE", "TEXT", "BLOB",
        "BOOLEAN", "DATE", "DATETIME", "TIMESTAMP", "NUMERIC", "DECIMAL", "VARCHAR", "CHAR",
    ),
    "postgres": (
        "SMALLINT", "INTEGER", "INT", "BIGINT", "REAL", "DOUBLE PRECISION", "BOOLEAN",
        "TEXT", "BYTEA", "DATE", "TIME", "TIMESTAMP", "UUID", "JSON", "JSONB",
        "NUMERIC", "DECIMAL", "VARCHAR", "CHAR",
    ),
    "sqlserver": (
        "TINYINT", "SMALLINT", "INT", "BIGINT", "REAL", "FLOAT", "BIT", "DATE",
        "DATETIME", "SMALLDATETIME", "UNIQUEIDENTIFIER",
    ),
}
SQLSERVER_ALIASES = {
    "INTEGER": "INT", "DOUBLE PRECISION": "FLOAT", "BOOLEAN": "BIT",
    "UUID": "UNIQUEIDENTIFIER", "TEXT": "VARCHAR(MAX)", "BLOB": "VARBINARY(MAX)",
}
SQLSERVER_TEMPORAL = ("TIME", "DATETIME2", "DATETIMEOFFSET")
SQLSERVER_LENGTH_TYPES = ("CHAR", "NCHAR", "VARCHAR", "NVARCHAR", "BINARY", "VARBINARY")
MAX_KEY_BYTES = 1700
MAX_KEY_COLUMNS = 16


def alternation(names: tuple[str, ...]) -> str:
    return "|".join(names)


def scalar_type_supported(engine: str, kind: str) -> bool:
    if kind in SIMPLE_TYPES[engine]:
        return True
    args = r"([1-9][0-9]{0,8})(?:,([0-9]{1,9}))?"
    if engine == "sqlite":
        return bool(re.fullmatch(rf"(?:{alternation(SIMPLE_TYPES[engine])})\({args}\)", kind))
    match = re.fullmatch(rf"(NUMERIC|DECIMAL|CHAR|VARCHAR)\({args}\)", kind)
    if match:
        name, size, scale = match.groups()
        if name in {"NUMERIC", "DECIMAL"}:
            return int(size) <= 1000 and int(scale or 0) <= int(size)
        return scale is None and int(size) <= 10485760
    return bool(re.fullmatch(r"(?:TIMESTAMP|TIME)\([0-6]\)", kind))


def acceptance_matrix(engine: str) -> dict:
    parameters = {
        "sqlite": {"declared_length_precision": list(SIMPLE_TYPES["sqlite"])},
        "postgres": {"length": {"CHAR": 10485760, "VARCHAR": 10485760},
                     "numeric_precision": {"DECIMAL": 1000, "NUMERIC": 1000},
                     "numeric_scale": "0..precision", "temporal_precision": {"TIME": "0..6", "TIMESTAMP": "0..6"}},
        "sqlserver": {
            "aliases": SQLSERVER_ALIASES, "temporal_precision": dict.fromkeys(SQLSERVER_TEMPORAL, "0..7"),
            "numeric_precision": {"DECIMAL": 38, "NUMERIC": 38}, "numeric_scale": "0..precision",
            "length": {name: 4000 if name in {"NCHAR", "NVARCHAR"} else 8000 for name in SQLSERVER_LENGTH_TYPES},
            "max_length_allowed": ["VARCHAR", "NVARCHAR", "VARBINARY"],
        },
    }
    constraints = {
        "sqlite": {"primary_key": True, "unique": True, "foreign_keys": "inline; cycles supported"},
        "postgres": {"primary_key": True, "unique": True, "foreign_keys": "second phase; cycles supported"},
        "sqlserver": {
            "primary_key": True, "unique": True, "foreign_keys": "second phase; matching types required",
            "max_key_columns": MAX_KEY_COLUMNS, "max_key_bytes": MAX_KEY_BYTES,
        },
    }
    return {
        "format": "sqltoolkit-acceptance-matrix/v1", "engine": engine,
        "schemas": {"sqlite": ["public", "main"], "postgres": ["public"], "sqlserver": ["dbo", "public -> dbo"]}[engine],
        "types": {"unparameterized": list(SIMPLE_TYPES[engine]), "parameters": parameters[engine]},
        "constraints": constraints[engine],
        "excluded": ["views", "sequences", "secondary indexes", "check constraints", "defaults", "identity columns"],
    }
