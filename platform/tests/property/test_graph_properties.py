"""Property-based tests for the dependency-graph engine (Hypothesis).

These assert the *laws* the engine must satisfy for arbitrary graphs, not just
the hand-picked cases in the unit suite.
"""

from __future__ import annotations

from hypothesis import given, settings
from hypothesis import strategies as st

from sqltoolkit.domain.graph import DependencyGraph, topological_sort

from tests.conftest import make_db, q

_NODES = [f"t{i}" for i in range(8)]


@st.composite
def dag_edges(draw: st.DrawFn) -> list[tuple[str, str]]:
    """Random *acyclic* edge set: only edges from a later to an earlier node."""
    perm = draw(st.permutations(_NODES))
    edges: list[tuple[str, str]] = []
    for i in range(len(perm)):
        for j in range(i):
            if draw(st.booleans()):
                edges.append((perm[i], perm[j]))  # perm[i] depends on perm[j]
    return edges


@st.composite
def any_edges(draw: st.DrawFn) -> list[tuple[str, str]]:
    """Random edge set that MAY contain cycles and self-references."""
    n = draw(st.integers(min_value=0, max_value=14))
    return [
        (draw(st.sampled_from(_NODES)), draw(st.sampled_from(_NODES)))
        for _ in range(n)
    ]


@given(edges=dag_edges())
@settings(max_examples=200, deadline=None)
def test_acyclic_order_respects_all_dependencies(edges: list[tuple[str, str]]) -> None:
    plan = DependencyGraph.from_database(make_db(edges)).build_plan()
    assert plan.is_safe
    assert plan.cycles == []
    assert plan.deferred_foreign_keys == []
    pos = {name: i for i, name in enumerate(plan.creation_order)}
    for src, dst in edges:
        # dependency (dst) must be created before dependent (src)
        assert pos[q(dst)] < pos[q(src)]


@given(edges=any_edges())
@settings(max_examples=300, deadline=None)
def test_plan_is_total_and_reversible(edges: list[tuple[str, str]]) -> None:
    plan = DependencyGraph.from_database(make_db(edges)).build_plan()
    nodes = {q(n) for e in edges for n in e}
    assert set(plan.creation_order) == nodes
    assert len(plan.creation_order) == len(nodes)  # no duplicates
    assert plan.drop_order == list(reversed(plan.creation_order))
    assert plan.is_safe  # cycles are always broken when ALTER is available


@given(edges=any_edges())
@settings(max_examples=300, deadline=None)
def test_non_deferred_edges_are_ordered(edges: list[tuple[str, str]]) -> None:
    plan = DependencyGraph.from_database(make_db(edges)).build_plan()
    deferred = {(d.table, d.ref_table) for d in plan.deferred_foreign_keys}
    pos = {name: i for i, name in enumerate(plan.creation_order)}
    for src, dst in edges:
        if src == dst:
            continue
        if (q(src), q(dst)) in deferred:
            continue  # deferred to post-creation ALTER, order not required
        assert pos[q(dst)] <= pos[q(src)]


@given(edges=any_edges())
@settings(max_examples=200, deadline=None)
def test_determinism_under_edge_shuffle(edges: list[tuple[str, str]]) -> None:
    a = DependencyGraph.from_database(make_db(edges)).build_plan()
    b = DependencyGraph.from_database(make_db(list(reversed(edges)))).build_plan()
    assert a.creation_order == b.creation_order


@given(edges=any_edges())
@settings(max_examples=200, deadline=None)
def test_low_level_topo_sort_matches_node_set(edges: list[tuple[str, str]]) -> None:
    nodes = {n for e in edges for n in e}
    deps: dict[str, list[str]] = {n: [] for n in nodes}
    for src, dst in edges:
        deps[src].append(dst)
    order, leftover = topological_sort(nodes, deps)
    assert set(order) | set(leftover) == nodes
    assert not (set(order) & set(leftover))
