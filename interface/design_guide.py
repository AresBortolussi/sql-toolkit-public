"""Interactive entry point and YAML-to-workbook path for new designs."""

from io import BytesIO
import os
from pathlib import Path
import tempfile

import typer
import yaml
from openpyxl import Workbook
from openpyxl.styles import Font, PatternFill
from openpyxl.worksheet.datavalidation import DataValidation

HEADERS = (
    "ColumnName", "DataType", "Length", "Precision", "Scale", "IsPK", "IsNullable",
    "IsIdentity", "IsUnique", "DefaultValue", "Description", "FK_Table", "FK_Column", "AllowedValues",
)
DIALECTS = {
    "sqlserver": ("INT", "BIGINT", "NVARCHAR(100)", "BIT", "DECIMAL(18,2)", "DATE", "DATETIME2"),
    "postgres": ("INTEGER", "BIGINT", "TEXT", "BOOLEAN", "NUMERIC(18,2)", "DATE", "TIMESTAMP"),
    "mysql": ("INT", "BIGINT", "VARCHAR(100)", "BOOLEAN", "DECIMAL(18,2)", "DATE", "DATETIME"),
    "sqlite": ("INTEGER", "TEXT", "REAL", "BLOB", "NUMERIC"),
}
CONVERT_NAMES = {"sqlserver": "sql_server", "postgres": "postgres", "mysql": "mysql", "sqlite": "sqlite"}


def publish(path: Path, data: bytes) -> None:
    fd, source = tempfile.mkstemp(prefix=".sqltoolkit-", dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        os.link(source, path)
    finally:
        Path(source).unlink(missing_ok=True)


def read_design(source: Path) -> dict:
    if not source.is_file():
        raise ValueError("Indica un file YAML esistente")
    with source.open("rb") as stream:
        data = stream.read(1024 * 1024 + 1)
    if len(data) > 1024 * 1024:
        raise ValueError("Il design YAML supera 1 MiB")
    result = yaml.safe_load(data)
    if not isinstance(result, dict):
        raise ValueError("Il design YAML deve contenere una mappa")
    return result


def workbook_from_design(design: dict) -> tuple[str, bytes]:
    name = design.get("ExcelFileName", "design.xlsx")
    dialect = design.get("Dialect", "sqlserver")
    sheets = design.get("Sheets")
    if not isinstance(name, str) or Path(name).name != name or "\\" in name or not name.lower().endswith(".xlsx"):
        raise ValueError("ExcelFileName deve essere un nome .xlsx senza directory")
    if not isinstance(dialect, str) or dialect not in DIALECTS:
        raise ValueError("Dialect deve essere sqlserver, postgres, mysql o sqlite")
    if not isinstance(sheets, list) or not 1 <= len(sheets) <= 100:
        raise ValueError("Sheets deve contenere da 1 a 100 tabelle")
    book = Workbook()
    instructions = book.active
    instructions.title = "_Guida"
    instructions.append(["SQL Toolkit", "Guida al progetto"])
    instructions.append(["1", "Apri un foglio tabella e aggiungi una riga per colonna."])
    instructions.append(["2", "Compila ColumnName e DataType. Indica PK e proprietà opzionali."])
    instructions.append(["3", "Per un legame usa FK_Table e FK_Column. Crea anche la tabella referenziata."])
    instructions.append(["4", f"sql-toolkit convert -i FILE.xlsx --dialect {CONVERT_NAMES[dialect]} -o schema.sql"])
    instructions.column_dimensions["A"].width = 16
    instructions.column_dimensions["B"].width = 97
    seen = {"_guida"}
    total_rows = 0
    for definition in sheets:
        if not isinstance(definition, dict):
            raise ValueError("Ogni elemento di Sheets deve avere SheetName e Columns")
        sheet_name = definition.get("SheetName")
        if (not isinstance(sheet_name, str) or not 1 <= len(sheet_name) <= 31
                or sheet_name != sheet_name.strip() or sheet_name.startswith("_")
                or any(c in ":\\/?*[]" or ord(c) < 32 for c in sheet_name)
                or sheet_name.casefold() in seen):
            raise ValueError(f"Nome foglio non valido o duplicato: {sheet_name!r}")
        seen.add(sheet_name.casefold())
        rows = definition.get("Columns", [])
        if not isinstance(rows, list) or len(rows) > 10000:
            raise ValueError(f"{sheet_name}: Columns deve avere al massimo 10.000 righe")
        total_rows += len(rows)
        if total_rows > 10000:
            raise ValueError("Il design supera 10.000 righe complessive")
        worksheet = book.create_sheet(sheet_name)
        worksheet.append(HEADERS)
        worksheet.freeze_panes = "C2"
        for cell in worksheet[1]:
            cell.font = Font(color="FFFFFF", bold=True)
            cell.fill = PatternFill("solid", fgColor="24374A")
            worksheet.column_dimensions[cell.column_letter].width = 21
        for row in rows:
            if not isinstance(row, dict):
                raise ValueError(f"{sheet_name}: colonna YAML non valida")
            normalized = {{"Descrizione": "Description", "ValoriAmmessi": "AllowedValues"}.get(k, k): v
                          for k, v in row.items()}
            if len(normalized) != len(row) or set(normalized) - set(HEADERS):
                raise ValueError(f"{sheet_name}: intestazioni sconosciute o duplicate")
            for key, value in normalized.items():
                if key == "AllowedValues" and isinstance(value, list):
                    normalized[key] = ", ".join(map(str, value))
                elif not isinstance(value, (str, bool, int, float, type(None))):
                    raise ValueError(f"{sheet_name}: {key} richiede un valore semplice")
            worksheet.append([normalized.get(key) for key in HEADERS])
            for cell in worksheet[worksheet.max_row]:
                if isinstance(cell.value, str):
                    cell.data_type = "s"
        validation = DataValidation(type="list", formula1='"' + ",".join(DIALECTS[dialect]) + '"',
                                    allow_blank=True, showErrorMessage=False)
        worksheet.add_data_validation(validation)
        validation.add(f"B2:B{max(501, worksheet.max_row)}")
    book.active = 0
    output = BytesIO()
    book.save(output)
    return name, output.getvalue()


def template(source: Path, destination: Path | None) -> Path:
    name, payload = workbook_from_design(read_design(source))
    path = destination or source.with_name(name)
    if path.is_dir() or path.suffix.lower() != ".xlsx":
        path = path / name
    path.parent.mkdir(parents=True, exist_ok=True)
    publish(path, payload)
    return path


def guide(choice: str | None = None) -> None:
    if choice is None:
        typer.echo("Guida al progetto: 1) crea design e workbook  2) usa un YAML esistente")
        choice = typer.prompt("Percorso", default="1")
    if choice == "2":
        result = template(Path(typer.prompt("File YAML")), None)
        typer.echo(f"Workbook: {result}")
        return
    if choice != "1":
        raise ValueError("Scegli 1 oppure 2")
    dialect = typer.prompt("Dialetto (sqlserver, postgres, mysql, sqlite)", default="sqlserver")
    source = Path(typer.prompt("File YAML da creare", default="design.yaml"))
    names = [name.strip() for name in typer.prompt("Nomi delle tabelle, separati da virgola", default="Tabella").split(",")]
    design = {
        "ExcelFileName": source.with_suffix(".xlsx").name,
        "Dialect": dialect,
        "Sheets": [{"SheetName": name, "Columns": []} for name in names],
    }
    filename, content = workbook_from_design(design)
    workbook = source.with_name(filename)
    if source.suffix.lower() not in {".yaml", ".yml"} or source.exists() or workbook.exists():
        raise ValueError("Usa un nuovo nome .yaml/.yml senza un workbook omonimo")
    yaml_data = yaml.safe_dump(design, allow_unicode=True, sort_keys=False).encode("utf-8")
    publish(source, yaml_data)
    try:
        publish(workbook, content)
    except OSError:
        source.unlink()
        raise
    typer.echo(f"Design: {source}\nWorkbook: {workbook}")
