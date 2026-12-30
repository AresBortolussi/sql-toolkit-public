"""Unit tests for the FK dependency graph and deployment planning.

Covers every scenario mandated by the brief: acyclic, diamond, self-reference,
two-node cycle, multi-node cycle, disconnected subgraphs, missing dependencies,
deterministic/stable ordering, creation vs drop, and post-creation ALTER for
cycle breaking.
"""

from __future__ import annotations

import pytest

from sqltoolkit.domain.errors import UnbreakableCycleError
from sqltoolkit.domain.graph import (
    DependencyGraph,
    strongly_connected_components,
    topological_sort,
)
from sqltoolkit.domain.schema import SqlDialect

from tests.conftest import make_db, q


def _plan(edges, **kw):
    db = make_db(edges, **kw)
    return DependencyGraph.from_database(db).build_plan()


def _precedes(order: list[str], first: str, second: str) -> bool:
    return order.index(first) < order.index(second)


# Low-level primitives
def test_topological_sort_linear() -> None:
    order, leftover = topological_sort(
        ["a", "b", "c"], {"a": ["b"], "b": ["c"], "c": []}
    )
    assert leftover == []
    assert order == ["c", "b", "a"]


def test_topological_sort_detects_cycle() -> None:
    order, leftover = topological_sort(["a", "b"], {"a": ["b"], "b": ["a"]})
    assert set(leftover) == {"a", "b"}
    assert order == []


def test_scc_two_node_cycle() -> None:
    comps = strongly_connected_components(["a", "b", "c"], {"a": {"b"}, "b": {"a"}, "c": set()})
    assert ["a", "b"] in comps
    assert ["c"] in comps


def test_scc_multi_node_cycle() -> None:
    comps = strongly_connected_components(
        ["a", "b", "c"], {"a": {"b"}, "b": {"c"}, "c": {"a"}}
    )
    assert comps == [["a", "b", "c"]]


# Acyclic
def test_linear_chain_creation_and_drop() -> None:
    # a -> b -> c  (a depends on b depends on c)
    plan = _plan([("a", "b"), ("b", "c")])
    assert plan.is_safe
    assert plan.cycles == []
    assert plan.creation_order == [q("c"), q("b"), q("a")]
    assert plan.drop_order == list(reversed(plan.creation_order))
    assert plan.deferred_foreign_keys == []


def test_diamond_dependency() -> None:
    # a depends on b and c; b and c depend on d
    plan = _plan([("a", "b"), ("a", "c"), ("b", "d"), ("c", "d")])
    assert plan.is_safe
    order = plan.creation_order
    assert _precedes(order, q("d"), q("b"))
    assert _precedes(order, q("d"), q("c"))
    assert _precedes(order, q("b"), q("a"))
    assert _precedes(order, q("c"), q("a"))
    # deterministic tie-break: b before c
    assert order == [q("d"), q("b"), q("c"), q("a")]


def test_disconnected_subgraphs() -> None:
    plan = _plan([("a", "b"), ("x", "y")])
    assert plan.is_safe
    assert set(plan.creation_order) == {q("a"), q("b"), q("x"), q("y")}
    assert _precedes(plan.creation_order, q("b"), q("a"))
    assert _precedes(plan.creation_order, q("y"), q("x"))


# Cyclic
def test_self_reference_is_broken_by_defer() -> None:
    plan = _plan([("employee", "employee")])
    assert plan.is_safe
    assert plan.self_references == [q("employee")]
    assert q("employee") in plan.creation_order
    assert len(plan.deferred_foreign_keys) == 1
    assert plan.deferred_foreign_keys[0].reason == "self_reference"


def test_two_node_cycle() -> None:
    plan = _plan([("a", "b"), ("b", "a")])
    assert plan.is_safe  # broken via deferral
    assert [q("a"), q("b")] in plan.cycles
    assert set(plan.creation_order) == {q("a"), q("b")}
    # exactly the two intra-cycle FKs are deferred
    assert len(plan.deferred_foreign_keys) == 2
    assert {d.reason for d in plan.deferred_foreign_keys} == {"cycle"}


def test_multi_node_cycle() -> None:
    plan = _plan([("a", "b"), ("b", "c"), ("c", "a")])
    assert plan.is_safe
    assert plan.cycles == [[q("a"), q("b"), q("c")]]
    assert len(plan.deferred_foreign_keys) == 3


def test_cycle_plus_acyclic_tail() -> None:
    # a<->b cycle, and c depends on a (acyclic edge must be preserved)
    plan = _plan([("a", "b"), ("b", "a"), ("c", "a")])
    assert plan.is_safe
    assert _precedes(plan.creation_order, q("a"), q("c"))
    # only the two cycle edges deferred, not c->a
    assert len(plan.deferred_foreign_keys) == 2


def test_unbreakable_cycle_when_dialect_lacks_alter_fk() -> None:
    db = make_db([("a", "b"), ("b", "a")], dialect=SqlDialect.SQLITE)
    graph = DependencyGraph.from_database(db)
    with pytest.raises(UnbreakableCycleError):
        graph.build_plan(supports_deferred_fk_via_alter=False)


# Missing / external dependency
def test_missing_dependency_is_external_not_fatal() -> None:
    # child references 'ghost' which is not declared as a table
    from sqltoolkit.domain.schema import Column, Database, ForeignKey, PrimaryKey, Table

    db = Database(
        tables=[
            Table(
                name="child",
                columns=[
                    Column(name="id", native_type="INTEGER"),
                    Column(name="ghost_id", native_type="INTEGER"),
                ],
                primary_key=PrimaryKey(columns=["id"]),
                foreign_keys=[
                    ForeignKey(columns=["ghost_id"], ref_table="ghost", ref_columns=["id"])
                ],
            )
        ]
    )
    plan = DependencyGraph.from_database(db).build_plan()
    assert plan.is_safe
    assert plan.creation_order == [q("child")]
    assert q("ghost") in plan.external_dependencies
    assert any("ghost" in w for w in plan.warnings)


# Determinism
def test_output_is_deterministic() -> None:
    edges = [("a", "d"), ("b", "d"), ("c", "d"), ("e", "a"), ("e", "b")]
    first = _plan(edges)
    second = _plan(list(reversed(edges)))
    assert first.creation_order == second.creation_order
    assert first.drop_order == second.drop_order


def test_independent_nodes_sorted() -> None:
    plan = _plan([], extra_nodes=["z", "m", "a"])
    assert plan.creation_order == [q("a"), q("m"), q("z")]
