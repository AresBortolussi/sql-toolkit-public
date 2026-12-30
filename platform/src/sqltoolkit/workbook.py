"""Export only schema designs that the workbook can round-trip."""

from io import BytesIO
from pathlib import Path
import re

from .domain.schema.model import Database
from .sheets import import_sheets


HEADERS = (
    "ColumnName", "DataType", "IsPK", "IsNullable", "IsIdentity",
    "IsUnique", "DefaultValue", "Description", "FK_Table", "FK_Column",
)
INVALID_TAB = re.compile(r"[\\/:?*\[\]]")


def export_sheets(db: Database) -> bytes:
    from openpyxl import Workbook

    schemas = {table.schema_name for table in db.tables}
    if len(schemas) != 1 or db.views or db.sequences or db.name is not None:
        raise ValueError("Workbook export requires one schema with tables only and no database name")
    schema = next(iter(schemas))
    book = Workbook()
    book.remove(book.active)
    for table in sorted(db.tables, key=lambda item: item.qualified_name):
        if len(table.name) > 31 or INVALID_TAB.search(table.name):
            raise ValueError(f"{table.qualified_name}: invalid Excel worksheet name")
        if table.check_constraints or table.indexes or table.comment:
            raise ValueError(f"{table.qualified_name}: workbook cannot preserve checks, indexes or table comments")
        columns = table.primary_key.columns if table.primary_key else []
        uniques = {tuple(key.columns) for key in table.unique_constraints}
        references = {}
        for key in table.foreign_keys:
            if len(key.columns) != 1 or key.columns[0] in references:
                raise ValueError(f"{table.qualified_name}: workbook needs one single-column FK per spreadsheet row")
            references[key.columns[0]] = key
        sheet = book.create_sheet(table.name)
        sheet.append(HEADERS)
        sheet.freeze_panes = "C2"
        for column in table.columns:
            key = references.get(column.name)
            target = f"{key.ref_schema}.{key.ref_table}" if key and key.ref_schema else key.ref_table if key else ""
            values = (
                column.name, column.native_type, column.name in columns, column.nullable,
                column.is_identity, (column.name,) in uniques, column.default or "",
                column.comment or "", target, key.ref_columns[0] if key else "",
            )
            sheet.append(values)
            for cell in sheet[sheet.max_row]:
                if isinstance(cell.value, str):
                    cell.data_type = "s"
    stream = BytesIO()
    book.save(stream)
    payload = stream.getvalue()
    verified = import_sheets([(Path("design.xlsx"), payload)], schema)
    if db.canonical()["tables"] != verified.canonical()["tables"]:
        raise ValueError("Workbook re-import changes the schema; export the canonical JSON instead")
    return payload
