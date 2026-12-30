"""In which order to create the tables, and which keys must wait.

A foreign key from T to D means "create D before T". Kahn's algorithm gives the
order. Tarjan's, written without recursion so that long chains don't hit the
limit, finds the cycles; the keys that close them are left for an ALTER TABLE at
the end. Ties are broken by name, so the same schema always gives the same plan.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping

from pydantic import BaseModel, Field

from ..errors import UnbreakableCycleError
from ..schema.model import Database


# Low-level, reusable graph primitives
def topological_sort(
    nodes: Iterable[str],
    dependencies: Mapping[str, Iterable[str]],
) -> tuple[list[str], list[str]]:
    """Deterministic Kahn topological sort.

    Args:
        nodes: every node in the graph (nodes with no edges included).
        dependencies: ``node -> iterable of nodes that must come before it``.
            Dependencies pointing at unknown nodes are ignored (the caller is
            expected to report those separately as external dependencies).

    Returns:
        ``(ordered, leftover)`` where ``ordered`` is a valid creation order and
        ``leftover`` is the lexicographically-sorted list of nodes that could
        not be placed because they are involved in a cycle. When the graph is
        acyclic ``leftover`` is empty and ``ordered`` contains every node.
    """
    node_set = set(nodes)
    deps: dict[str, set[str]] = {n: set() for n in node_set}
    dependents: dict[str, set[str]] = {n: set() for n in node_set}
    for node, node_deps in dependencies.items():
        if node not in node_set:
            continue
        for dep in node_deps:
            if dep in node_set and dep != node:
                deps[node].add(dep)
                dependents[dep].add(node)

    in_degree = {n: len(deps[n]) for n in node_set}
    # Sorted queue → deterministic order among independent nodes.
    ready = sorted(n for n, d in in_degree.items() if d == 0)
    ordered: list[str] = []
    while ready:
        node = ready.pop(0)
        ordered.append(node)
        newly_ready: list[str] = []
        for dependent in dependents[node]:
            in_degree[dependent] -= 1
            if in_degree[dependent] == 0:
                newly_ready.append(dependent)
        # Merge while keeping the queue sorted (stable + deterministic).
        for item in sorted(newly_ready):
            _insort(ready, item)

    if len(ordered) != len(node_set):
        leftover = sorted(node_set - set(ordered))
        return ordered, leftover
    return ordered, []


def strongly_connected_components(
    nodes: Iterable[str],
    successors: Mapping[str, Iterable[str]],
) -> list[list[str]]:
    """Tarjan's SCC algorithm, iterative and deterministic.

    Args:
        nodes: all graph nodes.
        successors: ``node -> nodes it points to``.

    Returns:
        A list of components, each a lexicographically-sorted list of node names.
        The list of components is itself deterministically ordered. A component
        of length > 1, or a single node with a self-loop, denotes a cycle.
    """
    node_set = set(nodes)
    succ: dict[str, list[str]] = {
        n: sorted(s for s in successors.get(n, ()) if s in node_set) for n in node_set
    }

    index_counter = 0
    stack: list[str] = []
    on_stack: set[str] = set()
    index: dict[str, int] = {}
    low: dict[str, int] = {}
    components: list[list[str]] = []

    for root in sorted(node_set):
        if root in index:
            continue
        # Iterative DFS: work items are (node, successor-iterator-position).
        work: list[tuple[str, int]] = [(root, 0)]
        while work:
            node, pos = work[-1]
            if pos == 0:
                index[node] = low[node] = index_counter
                index_counter += 1
                stack.append(node)
                on_stack.add(node)
            recursed = False
            neighbours = succ[node]
            while pos < len(neighbours):
                nxt = neighbours[pos]
                pos += 1
                if nxt not in index:
                    work[-1] = (node, pos)
                    work.append((nxt, 0))
                    recursed = True
                    break
                if nxt in on_stack:
                    low[node] = min(low[node], index[nxt])
            if recursed:
                continue
            # Done with this node's neighbours.
            work.pop()
            if work:
                parent = work[-1][0]
                low[parent] = min(low[parent], low[node])
            if low[node] == index[node]:
                component: list[str] = []
                while True:
                    member = stack.pop()
                    on_stack.discard(member)
                    component.append(member)
                    if member == node:
                        break
                components.append(sorted(component))

    # Deterministic component ordering: by first (smallest) member.
    components.sort(key=lambda comp: comp[0])
    return components


def _insort(sorted_list: list[str], value: str) -> None:
    """Insert *value* keeping *sorted_list* sorted (small lists, no bisect dep)."""
    low, high = 0, len(sorted_list)
    while low < high:
        mid = (low + high) // 2
        if sorted_list[mid] < value:
            low = mid + 1
        else:
            high = mid
    sorted_list.insert(low, value)


# Plan value objects
class DeferredForeignKey(BaseModel):
    """An FK that must be added via ALTER after tables are created (cycle break)."""

    table: str
    constraint_name: str | None
    columns: list[str]
    ref_table: str
    ref_columns: list[str]
    reason: str


class DeploymentPlan(BaseModel):
    """The output of :meth:`DependencyGraph.build_plan`.

    Attributes:
        creation_order: safe order in which to CREATE tables.
        drop_order: safe order in which to DROP tables (reverse of creation).
        deferred_foreign_keys: FKs to add via ALTER after creation to break cycles.
        cycles: strongly-connected components with more than one table.
        self_references: tables holding a foreign key onto themselves.
        external_dependencies: FK targets not present in the model (assumed to
            already exist; emitted as warnings, never silently dropped).
        warnings: human-readable advisories.
        is_safe: True when a fully deterministic, cycle-free plan was produced.
    """

    creation_order: list[str] = Field(default_factory=list)
    drop_order: list[str] = Field(default_factory=list)
    deferred_foreign_keys: list[DeferredForeignKey] = Field(default_factory=list)
    cycles: list[list[str]] = Field(default_factory=list)
    self_references: list[str] = Field(default_factory=list)
    external_dependencies: list[str] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)
    is_safe: bool = True


# The graph
class DependencyGraph:
    """Directed FK dependency graph built from the intermediate schema model."""

    def __init__(self) -> None:
        self._nodes: set[str] = set()
        # node -> set of nodes it depends on (must be created first)
        self._deps: dict[str, set[str]] = {}
        # (source_table -> list of (ForeignKey-like record)) for plan building
        self._fk_edges: list[tuple[str, str, object]] = []
        self._external: set[str] = set()
        self._self_refs: set[str] = set()

    @classmethod
    def from_database(cls, db: Database, *, default_schema: str = "public") -> DependencyGraph:
        """Build the graph from a :class:`Database`.

        External FK targets (not present in the model) are recorded as external
        dependencies and produce a warning rather than an edge.
        """
        graph = cls()
        known = db.table_map()
        for table in db.tables:
            graph._nodes.add(table.qualified_name)
            graph._deps.setdefault(table.qualified_name, set())

        for table in db.tables:
            src = table.qualified_name
            for fk in table.foreign_keys:
                ref_schema = (fk.ref_schema or default_schema).lower()
                target = f"{ref_schema}.{fk.ref_table.lower()}"
                if target not in known:
                    graph._external.add(target)
                    continue
                if target == src:
                    graph._self_refs.add(src)
                graph._deps[src].add(target)
                graph._fk_edges.append((src, target, fk))
        return graph

    @property
    def nodes(self) -> list[str]:
        return sorted(self._nodes)

    def successors(self) -> dict[str, set[str]]:
        """``node -> nodes it depends on`` (used for SCC detection)."""
        return {n: set(self._deps.get(n, set())) for n in self._nodes}

    def build_plan(self, *, supports_deferred_fk_via_alter: bool = True) -> DeploymentPlan:
        """Compute a deterministic, cycle-aware deployment plan.

        Cycles are broken by deferring every intra-cycle (and self-referential)
        foreign key to a post-creation ``ALTER TABLE ADD CONSTRAINT``.

        Args:
            supports_deferred_fk_via_alter: dialect capability. Some databases
                (notably SQLite) cannot add a foreign key with ALTER; when this
                is False and a cycle exists, the cycle is genuinely unbreakable.

        Raises:
            UnbreakableCycleError: a cycle exists but the target dialect cannot
                add foreign keys after table creation.
        """
        components = strongly_connected_components(self._nodes, self.successors())
        cyclic_nodes: set[str] = set()
        cycles: list[list[str]] = []
        for comp in components:
            if len(comp) > 1:
                cycles.append(comp)
                cyclic_nodes.update(comp)
        # Self-loops are size-1 SCCs; treat them as cycles too.
        for node in self._self_refs:
            cyclic_nodes.add(node)

        deferred: list[DeferredForeignKey] = []
        reduced_deps: dict[str, set[str]] = {n: set(d) for n, d in self._deps.items()}

        if cyclic_nodes:
            if not supports_deferred_fk_via_alter:
                raise UnbreakableCycleError(
                    "schema contains foreign-key cycles "
                    f"{cycles or sorted(self._self_refs)} but the target dialect "
                    "cannot add foreign keys via ALTER TABLE"
                )
            # Defer every FK whose endpoints are within the same SCC (or self-loop).
            comp_of = {n: frozenset(c) for c in components for n in c}
            for src, target, fk in self._fk_edges:
                same_component = target in comp_of.get(src, frozenset())
                if src == target or same_component:
                    reduced_deps[src].discard(target)
                    deferred.append(
                        DeferredForeignKey(
                            table=src,
                            constraint_name=getattr(fk, "name", None),
                            columns=list(getattr(fk, "columns", [])),
                            ref_table=target,
                            ref_columns=list(getattr(fk, "ref_columns", [])),
                            reason="self_reference" if src == target else "cycle",
                        )
                    )

        creation_order, leftover = topological_sort(self._nodes, reduced_deps)

        warnings: list[str] = []
        for ext in sorted(self._external):
            warnings.append(
                f"foreign key references '{ext}', which is not in the model; "
                "assuming it already exists in the target database"
            )
        if cycles:
            warnings.append(
                f"detected {len(cycles)} foreign-key cycle(s); "
                f"{len(deferred)} constraint(s) deferred to post-creation ALTER"
            )
        if self._self_refs:
            warnings.append(
                f"self-referencing table(s): {sorted(self._self_refs)}"
            )

        # After deferral the reduced graph must be acyclic.
        is_safe = not leftover
        if leftover:  # defensive: should not happen once cycles are deferred
            warnings.append(
                f"internal: nodes still unresolved after deferral: {leftover}"
            )

        # Deterministic ordering of deferred FKs.
        deferred.sort(key=lambda d: (d.table, d.constraint_name or "", d.columns))

        return DeploymentPlan(
            creation_order=creation_order,
            drop_order=list(reversed(creation_order)),
            deferred_foreign_keys=deferred,
            cycles=cycles,
            self_references=sorted(self._self_refs),
            external_dependencies=sorted(self._external),
            warnings=warnings,
            is_safe=is_safe,
        )
