"""Runnable example: build a schema, plan a safe deployment order.

    python examples/plan_deployment.py

Demonstrates the foundational domain layer end-to-end with a cyclic schema
(``employee.manager_id -> employee`` plus ``order <-> customer``), showing how
cycles are broken by deferring foreign keys to post-creation ALTER statements.
No database, no network, no Rust.
"""

from __future__ import annotations

from sqltoolkit.domain.graph import DependencyGraph
from sqltoolkit.domain.schema import (
    Column,
    Database,
    ForeignKey,
    PrimaryKey,
    SqlDialect,
    Table,
)


def build_demo_schema() -> Database:
    employee = Table(
        name="employee",
        columns=[
            Column(name="id", native_type="BIGINT", nullable=False, is_identity=True),
            Column(name="manager_id", native_type="BIGINT"),
        ],
        primary_key=PrimaryKey(columns=["id"]),
        foreign_keys=[
            ForeignKey(name="fk_emp_mgr", columns=["manager_id"],
                       ref_table="employee", ref_columns=["id"]),
        ],
    )
    customer = Table(
        name="customer",
        columns=[
            Column(name="id", native_type="BIGINT", nullable=False),
            Column(name="last_order_id", native_type="BIGINT"),
        ],
        primary_key=PrimaryKey(columns=["id"]),
        foreign_keys=[
            ForeignKey(name="fk_cust_order", columns=["last_order_id"],
                       ref_table="order", ref_columns=["id"]),
        ],
    )
    order = Table(
        name="order",
        columns=[
            Column(name="id", native_type="BIGINT", nullable=False),
            Column(name="customer_id", native_type="BIGINT", nullable=False),
        ],
        primary_key=PrimaryKey(columns=["id"]),
        foreign_keys=[
            ForeignKey(name="fk_order_cust", columns=["customer_id"],
                       ref_table="customer", ref_columns=["id"]),
        ],
    )
    return Database(dialect=SqlDialect.POSTGRES, tables=[employee, customer, order])


def main() -> None:
    db = build_demo_schema().validate_references()
    plan = DependencyGraph.from_database(db).build_plan()

    print("CREATE order :", " -> ".join(plan.creation_order))
    print("DROP order   :", " -> ".join(plan.drop_order))
    print("cycles       :", plan.cycles)
    print("self refs    :", plan.self_references)
    print("deferred FKs (added via ALTER after creation):")
    for fk in plan.deferred_foreign_keys:
        print(f"  - {fk.table}.{fk.constraint_name} -> {fk.ref_table} ({fk.reason})")
    print("warnings     :")
    for warning in plan.warnings:
        print(f"  - {warning}")
    print("is_safe      :", plan.is_safe)


if __name__ == "__main__":
    main()
