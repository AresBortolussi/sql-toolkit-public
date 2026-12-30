"""The schema model that every command reads or writes.

It knows nothing about dialects: turning a :class:`Database` into DDL is the
renderer's job. Objects keep the order they were declared in, are looked up by
schema-qualified name, and ``canonical()`` gives a sorted dump for comparisons.
docs/DECISIONS.md explains why it uses Pydantic.
"""

from __future__ import annotations

import json
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from ..errors import DuplicateObjectError, UnresolvedReferenceError
from .types import (
    LogicalType,
    ObjectLifecycle,
    ReferentialAction,
    SqlDialect,
)

#: Bumped when the on-disk schema-IR contract changes incompatibly.
SCHEMA_IR_VERSION = "1.0"


class _Base(BaseModel):
    """Shared config: forbid unknown keys (catch typos), validate on assignment."""

    model_config = ConfigDict(extra="forbid", validate_assignment=True)


class Column(_Base):
    """A single column definition."""

    name: str
    native_type: str = Field(description="Vendor type string as written/introspected.")
    logical_type: LogicalType | None = None
    nullable: bool = True
    default: str | None = Field(default=None, description="Raw SQL default expression.")
    is_identity: bool = Field(default=False, description="IDENTITY / AUTO_INCREMENT / GENERATED.")
    comment: str | None = None

    @field_validator("name", "native_type", mode="before")
    @classmethod
    def _strip(cls, value: Any) -> str:
        if not isinstance(value, str):
            raise ValueError("column name and native_type must be strings")
        text = str(value).strip()
        if not text:
            raise ValueError("column name and native_type must be non-empty")
        return text


class PrimaryKey(_Base):
    """Primary-key constraint (a table has at most one)."""

    name: str | None = None
    columns: list[str] = Field(min_length=1)


class ForeignKey(_Base):
    """Foreign-key constraint.

    ``columns`` in the owning table map positionally to ``ref_columns`` in the
    referenced table. ``deferrable`` records whether the *source* dialect allows
    the constraint check to be deferred within a transaction — the graph engine
    uses this to decide how a cycle may be broken.
    """

    name: str | None = None
    columns: list[str] = Field(min_length=1)
    ref_schema: str | None = None
    ref_table: str
    ref_columns: list[str] = Field(min_length=1)
    on_delete: ReferentialAction = ReferentialAction.NO_ACTION
    on_update: ReferentialAction = ReferentialAction.NO_ACTION
    deferrable: bool = False

    @model_validator(mode="after")
    def _columns_align(self) -> ForeignKey:
        if len(self.columns) != len(self.ref_columns):
            raise ValueError(
                f"foreign key {self.name or self.columns} column count "
                f"({len(self.columns)}) != ref column count ({len(self.ref_columns)})"
            )
        return self


class UniqueConstraint(_Base):
    """UNIQUE constraint over one or more columns."""

    name: str | None = None
    columns: list[str] = Field(min_length=1)


class CheckConstraint(_Base):
    """CHECK constraint carrying its raw boolean expression."""

    name: str | None = None
    expression: str


class Index(_Base):
    """Secondary index (not a constraint)."""

    name: str
    columns: list[str] = Field(min_length=1)
    unique: bool = False


class Table(_Base):
    """A table with its columns and constraints."""

    name: str
    schema_name: str = "public"
    columns: list[Column] = Field(default_factory=list)
    primary_key: PrimaryKey | None = None
    foreign_keys: list[ForeignKey] = Field(default_factory=list)
    unique_constraints: list[UniqueConstraint] = Field(default_factory=list)
    check_constraints: list[CheckConstraint] = Field(default_factory=list)
    indexes: list[Index] = Field(default_factory=list)
    comment: str | None = None
    lifecycle: ObjectLifecycle = ObjectLifecycle.STABLE

    @property
    def qualified_name(self) -> str:
        """Schema-qualified identity, e.g. ``"public.orders"`` (lower-cased)."""
        return f"{self.schema_name.lower()}.{self.name.lower()}"

    @property
    def column_names(self) -> list[str]:
        return [c.name for c in self.columns]

    @model_validator(mode="after")
    def _no_duplicate_columns(self) -> Table:
        seen: set[str] = set()
        for col in self.columns:
            key = col.name.lower()
            if key in seen:
                raise DuplicateObjectError(
                    f"table {self.qualified_name}: duplicate column '{col.name}'"
                )
            seen.add(key)
        return self


class Sequence(_Base):
    """Standalone sequence object (Postgres/Oracle/SQL Server)."""

    name: str
    schema_name: str = "public"
    start: int = 1
    increment: int = 1


class View(_Base):
    """A view, carrying its defining SELECT and the objects it reads from."""

    name: str
    schema_name: str = "public"
    definition: str
    depends_on: list[str] = Field(
        default_factory=list,
        description="Qualified names of tables/views this view reads from.",
    )

    @property
    def qualified_name(self) -> str:
        return f"{self.schema_name.lower()}.{self.name.lower()}"


class Database(_Base):
    """Root container of the intermediate schema model."""

    ir_version: str = SCHEMA_IR_VERSION
    name: str | None = None
    dialect: SqlDialect = SqlDialect.GENERIC
    tables: list[Table] = Field(default_factory=list)
    views: list[View] = Field(default_factory=list)
    sequences: list[Sequence] = Field(default_factory=list)

    # Lookup helpers
    def table_map(self) -> dict[str, Table]:
        """Map of ``qualified_name -> Table`` (deterministic insertion order)."""
        return {t.qualified_name: t for t in self.tables}

    def get_table(self, name: str, schema: str | None = None) -> Table | None:
        """Find a table by name (case-insensitive), optionally schema-qualified."""
        target = f"{schema.lower()}.{name.lower()}" if schema else None
        for table in self.tables:
            if target is not None:
                if table.qualified_name == target:
                    return table
            elif table.name.lower() == name.lower():
                return table
        return None

    # Integrity validation
    def validate_references(self, *, default_schema: str = "public") -> Database:
        """Verify FK targets resolve and column counts align.

        Raises:
            DuplicateObjectError: two tables share a qualified name.
            UnresolvedReferenceError: an FK points at a missing table/column.
        """
        seen: set[str] = set()
        for table in self.tables:
            if table.qualified_name in seen:
                raise DuplicateObjectError(
                    f"duplicate table identity '{table.qualified_name}'"
                )
            seen.add(table.qualified_name)

        by_name = self.table_map()
        for table in self.tables:
            for fk in table.foreign_keys:
                ref_schema = (fk.ref_schema or default_schema).lower()
                ref_key = f"{ref_schema}.{fk.ref_table.lower()}"
                target = by_name.get(ref_key)
                if target is None:
                    raise UnresolvedReferenceError(
                        f"{table.qualified_name}: foreign key {fk.name or fk.columns} "
                        f"references unknown table '{ref_key}'"
                    )
                missing = [c for c in fk.ref_columns if c.lower() not in
                           {tc.lower() for tc in target.column_names}]
                if missing:
                    raise UnresolvedReferenceError(
                        f"{table.qualified_name}: foreign key {fk.name or fk.columns} "
                        f"references unknown column(s) {missing} in '{ref_key}'"
                    )
        return self

    # Serialization
    def to_dict(self) -> dict[str, Any]:
        return self.model_dump(mode="json")

    def to_json(self, *, indent: int | None = 2) -> str:
        return json.dumps(self.to_dict(), indent=indent, ensure_ascii=False, sort_keys=False)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> Database:
        return cls.model_validate(data)

    @classmethod
    def from_json(cls, text: str) -> Database:
        return cls.model_validate(json.loads(text))

    def canonical(self) -> dict[str, Any]:
        """Stably-sorted dump for golden files and schema diffing.

        Tables are sorted by qualified name and their FK/unique/check/index lists
        by name so that two logically-equal schemas serialize byte-identically.
        """
        data = self.model_dump(mode="json")
        data["tables"] = sorted(
            data["tables"], key=lambda t: f"{t['schema_name']}.{t['name']}".lower()
        )
        for tbl in data["tables"]:
            tbl["foreign_keys"].sort(key=lambda f: (f.get("name") or "", f["columns"]))
            tbl["unique_constraints"].sort(key=lambda u: (u.get("name") or "", u["columns"]))
            tbl["check_constraints"].sort(key=lambda c: (c.get("name") or "", c["expression"]))
            tbl["indexes"].sort(key=lambda i: i["name"])
        data["views"] = sorted(data["views"], key=lambda v: f"{v['schema_name']}.{v['name']}".lower())
        data["sequences"] = sorted(
            data["sequences"], key=lambda s: f"{s['schema_name']}.{s['name']}".lower()
        )
        return data
