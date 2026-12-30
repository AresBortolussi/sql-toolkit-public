"""Shared test helpers for the platform foundation suite."""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterable

from sqltoolkit.domain.schema import (
    Column,
    Database,
    ForeignKey,
    PrimaryKey,
    SqlDialect,
    Table,
)


def make_db(
    edges: Iterable[tuple[str, str]],
    *,
    extra_nodes: Iterable[str] = (),
    dialect: SqlDialect = SqlDialect.GENERIC,
) -> Database:
    """Build a valid :class:`Database` from ``(source, target)`` FK edges.

    Each node becomes a table with an ``id`` primary key; each edge adds an FK
    column on the source table referencing the target's ``id``. Edge endpoints
    that are not declared as nodes are still referenced (used to exercise the
    external/missing-dependency path).
    """
    declared: set[str] = set(extra_nodes)
    dep_map: dict[str, list[str]] = defaultdict(list)
    edge_list = list(edges)
    for src, dst in edge_list:
        declared.add(src)
        dep_map[src].append(dst)
    # Targets are declared as tables too, UNLESS the caller wants them external.
    for _, dst in edge_list:
        declared.add(dst)

    tables: list[Table] = []
    for name in sorted(declared):
        columns = [Column(name="id", native_type="INTEGER", nullable=False)]
        fks: list[ForeignKey] = []
        for i, dst in enumerate(dep_map.get(name, [])):
            col = f"{dst}_fk{i}"
            columns.append(Column(name=col, native_type="INTEGER"))
            fks.append(
                ForeignKey(
                    name=f"fk_{name}_{dst}_{i}",
                    columns=[col],
                    ref_table=dst,
                    ref_columns=["id"],
                )
            )
        tables.append(
            Table(
                name=name,
                schema_name="public",
                columns=columns,
                primary_key=PrimaryKey(columns=["id"]),
                foreign_keys=fks,
            )
        )
    return Database(dialect=dialect, tables=tables)


def q(name: str) -> str:
    """Qualified name helper matching ``make_db`` (schema ``public``)."""
    return f"public.{name.lower()}"
