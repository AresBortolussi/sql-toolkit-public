"""Map the default workbook/semicolon CSV layout to the Workbench IR."""

from collections.abc import Iterable
import csv
import io
from pathlib import Path
import re
import zipfile

from .domain.schema.model import (
    CheckConstraint, Column, Database, ForeignKey, PrimaryKey, Table, UniqueConstraint,
)


FIELDS = {
    "ColumnName", "DataType", "Length", "Precision", "Scale", "IsPK", "IsNullable",
    "IsIdentity", "IsUnique", "DefaultValue", "Description", "FK_Table", "FK_Column",
    "AllowedValues",
}
TYPE = re.compile(r"[A-Za-z][A-Za-z0-9_]*(?: [A-Za-z][A-Za-z0-9_]*)*(?:\((?:[0-9]+(?:,[0-9]+)?|MAX)\))?",
                  re.IGNORECASE)


def boolean(value: str, *, default: bool = False) -> bool:
    if not value:
        return default
    flag = value.casefold()
    if flag in {"1", "1.0", "true", "y", "yes", "sì", "si"}:
        return True
    if flag in {"0", "0.0", "false", "n", "no"}:
        return False
    raise ValueError(f"Unknown boolean: {value!r}")


def native_type(row: dict[str, str]) -> str:
    kind = row["DataType"].upper()
    if not TYPE.fullmatch(kind):
        raise ValueError("DataType requires an explicit native SQL type")
    length, precision, scale = (row.get(field, "") for field in ("Length", "Precision", "Scale"))
    if "(" in kind and any((length, precision, scale)):
        raise ValueError("Choose type arguments or separate length/precision/scale")
    if length:
        if precision or scale or not re.fullmatch(r"[1-9][0-9]*|MAX", length.upper()):
            raise ValueError("Invalid length")
        kind += f"({length.upper()})"
    elif precision or scale:
        if not precision.isascii() or not precision.isdecimal() or not scale.isascii() or not scale.isdecimal():
            raise ValueError("Precision and scale must both be explicit integers")
        if not 0 <= int(scale) <= int(precision) or int(precision) == 0:
            raise ValueError("Invalid precision or scale")
        kind += f"({precision},{scale})"
    return kind


def parse_table(name: str, schema: str, header, rows) -> Table:
    if not {"ColumnName", "DataType"} <= set(header) or set(header) - FIELDS or len(set(header)) != len(header):
        raise ValueError(f"{name}: unexpected headers")
    table = Table(name=name, schema_name=schema)
    for count, values in enumerate(rows, 1):
        if count > 10000:
            raise ValueError(f"{name}: more than 10,000 rows")
        if not any(value is not None and value != "" for value in values):
            continue
        if len(values) != len(header):
            raise ValueError(f"{name}: row {count + 1} has the wrong number of cells")
        row = dict(zip(header, (str(v).strip() if v is not None else "" for v in values)))
        if any(value.startswith("=") for value in row.values()):
            raise ValueError(f"{name}: formulas are not supported")
        column = row["ColumnName"]
        if not column or not row["DataType"]:
            raise ValueError(f"{name}: row {count + 1} needs a column and type")
        primary = boolean(row.get("IsPK", ""))
        table.columns.append(Column(
            name=column, native_type=native_type(row),
            nullable=boolean(row.get("IsNullable", ""), default=not primary),
            is_identity=boolean(row.get("IsIdentity", "")),
            default=row.get("DefaultValue") or None, comment=row.get("Description") or None,
        ))
        if primary:
            if table.primary_key is None:
                table.primary_key = PrimaryKey(columns=[column])
            else:
                table.primary_key.columns.append(column)
        if boolean(row.get("IsUnique", "")):
            table.unique_constraints.append(UniqueConstraint(columns=[column]))
        target, ref_column = row.get("FK_Table", ""), row.get("FK_Column", "")
        if target:
            ref_schema, sep, ref_table = target.partition(".")
            table.foreign_keys.append(ForeignKey(
                columns=[column], ref_schema=ref_schema if sep else (None if schema == "public" else schema),
                ref_table=ref_table if sep else target, ref_columns=[ref_column or column],
            ))
        elif ref_column:
            raise ValueError(f"{name}: FK_Column requires FK_Table")
        if row.get("AllowedValues"):
            choices = [value.strip() for value in row["AllowedValues"].split(",")]
            if not all(choices):
                raise ValueError(f"{name}: empty value in AllowedValues")
            identifier = '"' + column.replace('"', '""') + '"'
            literals = ", ".join("'" + value.replace("'", "''") + "'" for value in choices)
            table.check_constraints.append(CheckConstraint(expression=f"{identifier} IN ({literals})"))
    return Table.model_validate(table.model_dump())


def import_sheets(files: Iterable[tuple[Path, bytes]], schema: str) -> Database:
    tables = []
    for path, data in files:
        if path.suffix.lower() == ".csv":
            rows = csv.reader(io.StringIO(data.decode("utf-8-sig"), newline=""), delimiter=";", strict=True)
            tables.append(parse_table(path.stem, schema, next(rows, ()), rows))
        elif path.suffix.lower() == ".xlsx":
            from openpyxl import load_workbook
            with zipfile.ZipFile(io.BytesIO(data)) as archive:
                if sum(entry.file_size for entry in archive.infolist()) > 64 * 1024 * 1024:
                    raise ValueError("Expanded workbook exceeds 64 MiB")
            book = load_workbook(io.BytesIO(data), read_only=True, keep_links=False)
            try:
                for sheet in book.worksheets:
                    if sheet.title == "_Guida":
                        continue
                    rows = iter(sheet.iter_rows(values_only=True))
                    tables.append(parse_table(sheet.title, schema, next(rows, ()), rows))
            finally:
                book.close()
        else:
            raise ValueError("The design requires a semicolon CSV or an XLSX workbook")
        if len(tables) > 1000:
            raise ValueError("The design exceeds 1,000 tables")
    if not tables:
        raise ValueError("The design contains no tables")
    return Database(tables=tables)
