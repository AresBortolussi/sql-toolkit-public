import pytest
from typer.testing import CliRunner
from interface.cli_headless import app

runner = CliRunner()

def test_cli_help():
    """Verifica che il comando base help funzioni restituisca exit 0."""
    result = runner.invoke(app, ["--help"])
    assert result.exit_code == 0
    assert "Usage" in result.stdout

def test_cli_invalid_command():
    """Verifica la risposta della CLI a comandi sconosciuti con codice uscita corretto (2)."""
    result = runner.invoke(app, ["unknown-command"])
    assert result.exit_code == 2

def test_cli_erd_invalid_file():
    """Verifica che il comando erd gestisca i file non esistenti elaborati da Typer."""
    result = runner.invoke(app, ["erd", "file-che-non-esiste.xlsx"])
    assert result.exit_code in (2, 3) # Typer error or our error

def test_cli_convert_invalid_file():
    """Verifica che un file assente nel comando convert ritorni errore Typer."""
    result = runner.invoke(app, ["convert", "nessun-input"])
    assert result.exit_code in (2, 3)


def test_guide_creates_editable_template_without_existing_yaml(tmp_path, monkeypatch):
    from openpyxl import load_workbook
    import yaml

    monkeypatch.chdir(tmp_path)
    result = runner.invoke(app, ["guide"], input="1\npostgres\nwarehouse.yaml\norders,people\n")
    assert result.exit_code == 0, result.output
    design = yaml.safe_load((tmp_path / "warehouse.yaml").read_text())
    assert design["Dialect"] == "postgres"
    workbook = load_workbook(tmp_path / "warehouse.xlsx")
    assert workbook.sheetnames == ["_Guida", "orders", "people"]
    assert workbook["orders"]["A1"].value == "ColumnName"
    assert workbook["orders"].data_validations.dataValidation[0].sqref == "B2:B501"
    workbook.close()


def test_template_uses_supplied_paths_and_does_not_prompt(tmp_path):
    source = tmp_path / "specified.yaml"
    source.write_text(
        "ExcelFileName: output.xlsx\nDialect: sqlite\nSheets:\n"
        "  - SheetName: events\n    Columns: [{ColumnName: id, DataType: INTEGER, IsPK: true}]\n"
    )
    target = tmp_path / "custom.xlsx"
    result = runner.invoke(app, ["template", "-i", str(source), "-o", str(target)], input="")
    assert result.exit_code == 0, result.output
    assert target.is_file()
