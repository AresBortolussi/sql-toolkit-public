"""Dialect and logical-type vocabulary for the intermediate schema model.

The platform deliberately keeps TWO type representations side by side:

* ``native_type`` — the vendor-specific type string as written/introspected
  (e.g. ``"NVARCHAR(100)"``, ``"int4"``, ``"NUMBER(10,2)"``). Never lossy.
* ``logical_type`` — an optional, dialect-agnostic classification
  (:class:`LogicalType`) used for portability checks and cross-dialect
  rendering. May be ``None`` when a native type has no clean logical mapping.

Design rule: *do not hide vendor
differences — model them explicitly and warn when a construct is not portable.*
"""

from __future__ import annotations

from enum import Enum


class SqlDialect(str, Enum):
    """SQL dialects the platform can target or introspect."""

    POSTGRES = "postgres"
    MYSQL = "mysql"
    MARIADB = "mariadb"
    SQL_SERVER = "sql_server"
    SQLITE = "sqlite"
    ORACLE = "oracle"
    #: Vendor-neutral logical schema (no rendering; used as an exchange format).
    GENERIC = "generic"


class LogicalType(str, Enum):
    """Dialect-agnostic column type classification.

    Intentionally small and stable. Adapters map native types to/from these.
    """

    BOOLEAN = "boolean"
    SMALLINT = "smallint"
    INTEGER = "integer"
    BIGINT = "bigint"
    DECIMAL = "decimal"
    REAL = "real"
    DOUBLE = "double"
    CHAR = "char"
    VARCHAR = "varchar"
    TEXT = "text"
    BINARY = "binary"
    DATE = "date"
    TIME = "time"
    TIMESTAMP = "timestamp"
    TIMESTAMPTZ = "timestamptz"
    UUID = "uuid"
    JSON = "json"
    ENUM = "enum"
    #: Anything the platform cannot classify; always treated as non-portable.
    UNKNOWN = "unknown"


class ReferentialAction(str, Enum):
    """Foreign-key referential actions (ON DELETE / ON UPDATE)."""

    NO_ACTION = "no_action"
    RESTRICT = "restrict"
    CASCADE = "cascade"
    SET_NULL = "set_null"
    SET_DEFAULT = "set_default"


class ObjectLifecycle(str, Enum):
    """Maturity marker for schema objects and plugins."""

    EXPERIMENTAL = "experimental"
    STABLE = "stable"
    DEPRECATED = "deprecated"
