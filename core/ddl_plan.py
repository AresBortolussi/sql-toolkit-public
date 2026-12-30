"""Bounded, noninteractive CREATE TABLE ordering through the SQL AST.

Does not execute statements. Missing dependencies, cycles, non-table statements
and cross-database identities are errors instead of silently incomplete output.
"""
from __future__ import annotations
import heapq
from pathlib import Path
import sqlglot
from sqlglot import exp
from sqlglot.errors import ErrorLevel


def ordered_ddl(input_path: Path, dialect: str = "tsql") -> str:
    paths = sorted(input_path.rglob("*.sql")) if input_path.is_dir() else [input_path]
    if not paths or len(paths) > 1000:
        raise ValueError("Expected 1..1000 SQL files")
    default_schema = {"tsql": "dbo", "sqlite": "main"}.get(dialect, "public")
    lowercase_ascii = str.maketrans("ABCDEFGHIJKLMNOPQRSTUVWXYZ", "abcdefghijklmnopqrstuvwxyz")
    tables = {}
    dependencies = {}
    total = 0
    def identifier(node, fallback=""):
        if node is None:
            return fallback
        if dialect == "postgres" and node.args.get("quoted"):
            return node.name
        if dialect in {"postgres", "sqlite"}:
            return node.name.translate(lowercase_ascii)
        return node.name.casefold()

    def identity(table):
        if not isinstance(table, exp.Table) or table.catalog:
            raise ValueError("Cross-database or unrecognized table identity")
        return identifier(table.args.get("db"), default_schema), identifier(table.this)
    for path in paths:
        if path.is_symlink() or not path.is_file():
            raise ValueError(f"Not a regular SQL source: {path}")
        total += path.stat().st_size
        if total > 16*1024*1024:
            raise ValueError("SQL input exceeds 16 MiB")
        for statement in sqlglot.parse(path.read_text(encoding="utf-8-sig"), read=dialect, error_level=ErrorLevel.RAISE):
            if statement is None:
                continue
            if (not isinstance(statement, exp.Create) or statement.kind != "TABLE"
                    or not isinstance(statement.this, exp.Schema) or statement.expression is not None):
                raise ValueError("sort accepts CREATE TABLE statements only; no statements were executed")
            name = identity(statement.this.this)
            if name in tables:
                raise ValueError(f"Duplicate table: {'.'.join(name)}")
            tables[name] = statement
            refs = set()
            for reference in statement.find_all(exp.Reference):
                target = reference.this
                if not isinstance(target, exp.Schema):
                    raise ValueError("Unsupported foreign-key reference")
                dependency = identity(target.this)
                if dependency != name:
                    refs.add(dependency)
            dependencies[name] = refs
    if not tables:
        raise ValueError("No CREATE TABLE statements found")
    known = set(tables)
    missing = set().union(*dependencies.values()) - known
    if missing:
        raise ValueError("Missing referenced tables: " + ", ".join(".".join(n) for n in sorted(missing)))
    reverse = {n: set() for n in known}
    for node, refs in dependencies.items():
        for ref in refs:
            reverse[ref].add(node)
    ready = [n for n in known if not dependencies[n]]
    heapq.heapify(ready)
    ordered = []
    while ready:
        name = heapq.heappop(ready)
        ordered.append(name)
        for child in sorted(reverse[name]):
            dependencies[child].remove(name)
            if not dependencies[child]:
                heapq.heappush(ready, child)
    if len(ordered) != len(tables):
        raise ValueError("Foreign-key cycle requires an explicit dialect-specific deployment plan")
    return "\n\n".join(tables[n].sql(dialect=dialect, pretty=True, unsupported_level=ErrorLevel.RAISE).rstrip(";")+";" for n in ordered) + "\n"
