"""Unit tests for the intermediate schema model."""

from __future__ import annotations

import pytest

from sqltoolkit.domain.errors import DuplicateObjectError, UnresolvedReferenceError
from sqltoolkit.domain.schema import (
    Column,
    Database,
    ForeignKey,
    PrimaryKey,
    Table,
)


def _table(name: str, cols: list[str], fks: list[ForeignKey] | None = None) -> Table:
    return Table(
        name=name,
        schema_name="public",
        columns=[Column(name=c, native_type="INTEGER") for c in cols],
        primary_key=PrimaryKey(columns=[cols[0]]),
        foreign_keys=fks or [],
    )


def test_qualified_name_is_lowercase() -> None:
    tbl = _table("Orders", ["Id"])
    assert tbl.qualified_name == "public.orders"


def test_duplicate_column_rejected() -> None:
    with pytest.raises(DuplicateObjectError):
        Table(
            name="t",
            columns=[
                Column(name="id", native_type="INTEGER"),
                Column(name="ID", native_type="INTEGER"),
            ],
        )


def test_fk_column_count_mismatch_rejected() -> None:
    with pytest.raises(ValueError, match="column count"):
        ForeignKey(columns=["a", "b"], ref_table="other", ref_columns=["x"])


def test_validate_references_ok() -> None:
    db = Database(
        tables=[
            _table("parent", ["id"]),
            _table(
                "child",
                ["id", "parent_id"],
                fks=[ForeignKey(columns=["parent_id"], ref_table="parent", ref_columns=["id"])],
            ),
        ]
    )
    assert db.validate_references() is db


def test_validate_references_unknown_table() -> None:
    db = Database(
        tables=[
            _table(
                "child",
                ["id", "parent_id"],
                fks=[ForeignKey(columns=["parent_id"], ref_table="ghost", ref_columns=["id"])],
            )
        ]
    )
    with pytest.raises(UnresolvedReferenceError, match="ghost"):
        db.validate_references()


def test_validate_references_unknown_column() -> None:
    db = Database(
        tables=[
            _table("parent", ["id"]),
            _table(
                "child",
                ["id", "parent_id"],
                fks=[ForeignKey(columns=["parent_id"], ref_table="parent", ref_columns=["nope"])],
            ),
        ]
    )
    with pytest.raises(UnresolvedReferenceError, match="nope"):
        db.validate_references()


def test_duplicate_table_identity_rejected() -> None:
    db = Database(tables=[_table("t", ["id"]), _table("T", ["id"])])
    with pytest.raises(DuplicateObjectError):
        db.validate_references()


def test_json_roundtrip_is_lossless() -> None:
    db = Database(
        name="demo",
        tables=[
            _table("parent", ["id"]),
            _table(
                "child",
                ["id", "parent_id"],
                fks=[ForeignKey(columns=["parent_id"], ref_table="parent", ref_columns=["id"])],
            ),
        ],
    )
    restored = Database.from_json(db.to_json())
    assert restored == db


def test_canonical_is_order_independent() -> None:
    a = Database(tables=[_table("a", ["id"]), _table("b", ["id"])])
    b = Database(tables=[_table("b", ["id"]), _table("a", ["id"])])
    assert a.canonical() == b.canonical()


def test_extra_keys_forbidden() -> None:
    with pytest.raises(ValueError):
        Column.model_validate({"name": "x", "native_type": "INT", "bogus": 1})
