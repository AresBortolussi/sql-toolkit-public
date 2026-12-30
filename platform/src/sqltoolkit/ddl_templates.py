"""Render transaction wrappers around validated statements, local and versioned."""

from dataclasses import dataclass
from collections.abc import Sequence

from jinja2 import Environment, PackageLoader, StrictUndefined

ENVIRONMENT = Environment(
    loader=PackageLoader("sqltoolkit", "templates"),
    undefined=StrictUndefined,
    autoescape=False,
    keep_trailing_newline=True,
    trim_blocks=True,
)


@dataclass(frozen=True)
class TableDDL:
    name: str
    definitions: Sequence[str]


def render_tables(tables: list[TableDDL]) -> list[str]:
    create_table = ENVIRONMENT.get_template("table.sql.j2").module.create_table
    return [create_table(table) for table in tables]


def render_script(engine: str, tables: list[TableDDL], foreign_keys: Sequence[str] = ()) -> str:
    template = ENVIRONMENT.get_template(engine + ".sql.j2")
    return template.render(tables=tables, foreign_keys=foreign_keys)
