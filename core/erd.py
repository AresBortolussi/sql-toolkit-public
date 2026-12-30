"""Entity-relationship diagrams from CREATE TABLE statements or a design workbook.

The Mermaid and DOT texts are deterministic. PNG and SVG come from the Graphviz
``dot`` program, which receives the DOT text on standard input.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from html import escape
from pathlib import Path
import re
import shutil
import subprocess

import sqlglot
from sqlglot import exp
from sqlglot.errors import ErrorLevel

from core.exceptions import GraphvizNotFoundError


@dataclass
class Column:
    name: str
    type: str
    primary: bool = False
    foreign: bool = False

    @property
    def keys(self) -> list[str]:
        return [key for key, on in (("PK", self.primary), ("FK", self.foreign)) if on]


@dataclass
class Table:
    name: str
    columns: list[Column] = field(default_factory=list)
    # (columns, referenced table) for each foreign key
    links: list[tuple[tuple[str, ...], str]] = field(default_factory=list)


def _name(table: exp.Table) -> str:
    return f"{table.db}.{table.name}" if table.db else table.name


def _target(reference: exp.Reference) -> str:
    target = reference.this
    return _name(target.this if isinstance(target, exp.Schema) else target)


def from_sql(path: Path, dialect: str = "tsql") -> list[Table]:
    """Read the tables of a SQL file. Anything but CREATE TABLE is an error."""
    tables = []
    text = path.read_text(encoding="utf-8-sig")
    for statement in sqlglot.parse(text, read=dialect, error_level=ErrorLevel.RAISE):
        if statement is None:
            continue
        if (not isinstance(statement, exp.Create) or statement.kind != "TABLE"
                or not isinstance(statement.this, exp.Schema)):
            raise ValueError("erd accepts CREATE TABLE statements only")
        schema = statement.this
        table = Table(_name(schema.this))
        for definition in schema.expressions:
            if not isinstance(definition, exp.ColumnDef):
                continue
            kind = definition.args.get("kind")
            column = Column(definition.name, kind.sql(dialect=dialect) if kind else "")
            for constraint in definition.constraints:
                column.primary |= isinstance(constraint.kind, exp.PrimaryKeyColumnConstraint)
                for reference in constraint.find_all(exp.Reference):
                    table.links.append(((column.name,), _target(reference)))
            table.columns.append(column)
        for key in schema.find_all(exp.PrimaryKey):
            names = {node.name.casefold() for node in key.find_all(exp.Identifier)}
            for column in table.columns:
                column.primary |= column.name.casefold() in names
        for key in schema.find_all(exp.ForeignKey):
            table.links.append((tuple(node.name for node in key.expressions), _target(key.args["reference"])))
        tables.append(table)
    return _linked(tables)


def from_workbook(path: Path) -> list[Table]:
    """Read the design accepted by ``convert``: one sheet for each table."""
    from core import sheets

    return _linked([
        Table(item.label,
              [Column(column.name, column.type, column.primary) for column in item.columns],
              [(tuple(link.columns), f"{link.schema}.{link.table}" if link.schema else link.table)
               for link in item.links])
        for item in sheets.read(path, sheets.Rules.load())
    ])


def _linked(tables: list[Table]) -> list[Table]:
    """Resolve references without regard to case or to a missing schema name."""
    if not tables:
        raise ValueError("No table found")
    exact = {table.name.casefold(): table.name for table in tables}
    if len(exact) != len(tables):
        raise ValueError("Duplicate table")
    short: dict[str, list[str]] = {}
    for table in tables:
        short.setdefault(table.name.casefold().rpartition(".")[2], []).append(table.name)
    for table in tables:
        for index, (columns, target) in enumerate(table.links):
            found = exact.get(target.casefold())
            if found is None:
                schema, _, name = target.casefold().rpartition(".")
                candidates = [other for other in short.get(name, []) if not schema or "." not in other]
                if len(candidates) != 1:
                    raise ValueError(f"{table.name} references {target}, which is missing or ambiguous")
                found = candidates[0]
            table.links[index] = (columns, found)
            wanted = {name.casefold() for name in columns}
            for column in table.columns:
                column.foreign |= column.name.casefold() in wanted
    return tables


def mermaid(tables: list[Table]) -> str:
    def word(text: str) -> str:
        return re.sub(r"\W+", "_", text).strip("_") or "_"

    def quoted(text: str) -> str:
        return '"' + text.replace('"', "'") + '"'

    lines = ["erDiagram"]
    for table in tables:
        lines.append(f"    {quoted(table.name)} {{")
        for column in table.columns:
            lines.append(f"        {word(column.type)} {word(column.name)} {', '.join(column.keys)}".rstrip())
        lines.append("    }")
    for table in tables:
        for columns, target in table.links:
            lines.append(f"    {quoted(target)} ||--o{{ {quoted(table.name)} : {quoted(', '.join(columns))}")
    return "\n".join(lines) + "\n"


def dot(tables: list[Table]) -> str:
    number = {table.name: f"t{index}" for index, table in enumerate(tables)}
    lines = ["digraph erd {", "  rankdir=LR;", '  node [shape=plaintext, fontname="Helvetica", fontsize=11];']
    for table in tables:
        rows = ['<tr><td colspan="3" bgcolor="#1f3a5f"><font color="white"><b>'
                f"{escape(table.name)}</b></font></td></tr>"]
        for index, column in enumerate(table.columns):
            rows.append(f'<tr><td port="c{index}">{" ".join(column.keys)}</td>'
                        f'<td align="left">{escape(column.name)}</td>'
                        f'<td align="left">{escape(column.type)}</td></tr>')
        lines.append(f'  {number[table.name]} [label=<<table border="0" cellborder="1" '
                     f'cellspacing="0" cellpadding="4">{"".join(rows)}</table>>];')
    for table in tables:
        positions = {column.name.casefold(): index for index, column in enumerate(table.columns)}
        for columns, target in table.links:
            port = positions.get(columns[0].casefold()) if columns else None
            source = number[table.name] + ("" if port is None else f":c{port}")
            lines.append(f"  {source} -> {number[target]};")
    return "\n".join([*lines, "}"]) + "\n"


def image(tables: list[Table], kind: str, timeout: int) -> bytes:
    program = shutil.which("dot")
    if program is None:
        raise GraphvizNotFoundError()
    result = subprocess.run([program, f"-T{kind}"], input=dot(tables).encode(),
                            capture_output=True, timeout=timeout, check=False)
    if result.returncode:
        raise ValueError(result.stderr.decode(errors="replace").strip() or "Graphviz failed")
    return result.stdout
