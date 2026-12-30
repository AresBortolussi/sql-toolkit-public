"""Il comando sql-toolkit.

Esce con 0 se è andato tutto bene, 1 per un errore generico, 2 per un input o un'opzione
che non va, 7 se serve Graphviz e non c'è.
"""
from __future__ import annotations

import shutil
import sys
from enum import Enum
from pathlib import Path
from typing import Annotated, Optional

import typer
from rich.console import Console
from rich.table import Table

from core.exceptions import SqlToolkitError

TOOLKIT_VERSION = "4.0.0a1"

app = typer.Typer(
    name="sql-toolkit",
    help="Converte, ordina e disegna schemi SQL. Non si collega a nessun database.",
    rich_markup_mode="rich",
    no_args_is_help=True,
    add_completion=False,
)

_console = Console()
_err_console = Console(stderr=True)


class SqlDialectChoice(str, Enum):
    SQL_SERVER = "sql_server"
    POSTGRES   = "postgres"
    MYSQL      = "mysql"
    SQLITE     = "sqlite"


SQLGLOT_NAMES = {"sql_server": "tsql", "postgres": "postgres", "mysql": "mysql", "sqlite": "sqlite"}


def _version_callback(show: bool) -> None:
    if show:
        _console.print(f"[bold]sql-toolkit[/bold] v{TOOLKIT_VERSION}")
        raise typer.Exit()


def _handle_toolkit_error(error: SqlToolkitError) -> None:
    _err_console.print(f"\n[red bold]Errore:[/red bold] {error.user_message}")
    raise typer.Exit(code=error.exit_code)


@app.command(name="convert", help="Da un progetto in Excel o CSV alle CREATE TABLE.")
def command_convert(
    input_path: Annotated[
        Path,
        typer.Option("--input", "-i", help="File .xlsx o .csv, oppure una cartella.", exists=True),
    ],
    output_path: Annotated[
        Optional[Path],
        typer.Option("--output", "-o", help="Cartella, file .sql unico oppure '-' per stdout. Senza, stdout."),
    ] = None,
    dialect: Annotated[
        SqlDialectChoice,
        typer.Option("--dialect", help="Database di destinazione."),
    ] = SqlDialectChoice.SQL_SERVER,
    schema: Annotated[
        str, typer.Option("--schema", help="Schema per le tabelle che non ne indicano uno.")
    ] = "",
    config: Annotated[
        Optional[Path],
        typer.Option("--config", help="YAML con titoli di colonna, tipi e separatore propri."),
    ] = None,
    comments: Annotated[
        bool, typer.Option("--comments", help="Salva nel database anche le descrizioni.")
    ] = False,
    encoding: Annotated[str, typer.Option("--encoding", help="Codifica dei CSV.")] = "utf-8",
) -> None:
    """Un foglio per tabella, una riga per colonna. Le tabelle escono nell'ordine in cui crearle."""
    import yaml

    from core import create_tables, sheets

    try:
        rules = sheets.Rules.load(config)
        if input_path.is_dir():
            sources = sorted(path for path in input_path.iterdir()
                             if path.suffix.lower() in {".xlsx", ".csv"} and path.name[0] not in "~.")
        else:
            sources = [input_path]
        tables = [table for source in sources for table in sheets.read(source, rules, schema, encoding)]
        if not tables:
            raise ValueError("Non ho trovato tabelle da convertire")
        scripts = create_tables.scripts(tables, dialect.value, rules, comments=comments)
        if output_path is None or str(output_path) == "-":
            typer.echo("\n".join(scripts.values()), nl=False)
            return
        if output_path.suffix.lower() == ".sql":
            outputs = {output_path: "\n".join(scripts.values())}
        else:
            outputs = {output_path / name: text for name, text in scripts.items()}
        _publish(outputs)
        _err_console.print(f"Tabelle: {len(tables)}. File scritti: {len(outputs)}")
    except (ValueError, OSError, LookupError, yaml.YAMLError) as error:
        _err_console.print(f"Conversione: {error}", markup=False)
        raise typer.Exit(2) from error


def _publish(outputs: dict[Path, str]) -> None:
    """Scrive tutti i file o nessuno, senza mai sostituirne uno."""
    present = [str(path) for path in outputs if path.exists() or path.is_symlink()]
    if present:
        raise ValueError(f"Esiste già: {present[0]}")
    written = []
    try:
        for path, text in outputs.items():
            path.parent.mkdir(parents=True, exist_ok=True)
            with open(path, "x", encoding="utf-8", newline="\n") as stream:
                written.append(path)
                stream.write(text)
    except OSError:
        for path in written:
            path.unlink(missing_ok=True)
        raise


@app.command(name="sort", help="Ordina file DDL SQL in ordine topologico (dipendenze FK).")
def command_sort(
    input_path: Annotated[
        Path,
        typer.Option("--input", "-i", help="Cartella con file .sql o file singolo."),
    ],
    output_path: Annotated[
        Optional[Path],
        typer.Option("--output", "-o", help="File .sql di output. Usa '-' per stdout."),
    ] = None,
    dialect: Annotated[SqlDialectChoice, typer.Option("--dialect", help="Input and output SQL dialect.")] = SqlDialectChoice.SQL_SERVER,
) -> None:
    """Mette ogni tabella dopo quelle a cui si riferisce."""
    try:
        from core.ddl_plan import ordered_ddl
        import os
        import tempfile
        selected = SQLGLOT_NAMES[dialect.value]
        text = ordered_ddl(input_path, selected)
        if output_path is None or str(output_path) == "-":
            sys.stdout.write(text)
        else:
            resolved = output_path.resolve()
            sources = list(input_path.rglob("*.sql")) if input_path.is_dir() else [input_path]
            if output_path.is_symlink() or any(p.resolve() == resolved for p in sources):
                raise ValueError("Output must not replace an input or follow a symlink")
            fd, temporary = tempfile.mkstemp(dir=output_path.parent, prefix=".sqltoolkit-")
            try:
                with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as stream:
                    stream.write(text)
                os.link(temporary, output_path)
            finally:
                Path(temporary).unlink(missing_ok=True)
    except SqlToolkitError as error:
        _handle_toolkit_error(error)
    except Exception as unexpected_error:
        _err_console.print(f"\n[red bold]Errore imprevisto:[/red bold] {unexpected_error}")
        raise typer.Exit(code=1)


@app.command(name="erd", help="Genera diagramma ERD da DDL SQL o Excel.")
def command_erd(
    input_path: Annotated[
        Path,
        typer.Option("--input", "-i", help="File .sql con CREATE TABLE, oppure .xlsx."),
    ],
    output_path: Annotated[
        Optional[Path],
        typer.Option("--output", "-o", help="File nuovo: .mmd, .dot, .svg o .png. Senza, Mermaid su stdout."),
    ] = None,
    dialect: Annotated[SqlDialectChoice, typer.Option("--dialect", help="Dialetto del file SQL.")] = SqlDialectChoice.SQL_SERVER,
    timeout: Annotated[int, typer.Option("--timeout", help="Secondi concessi a Graphviz.")] = 120,
) -> None:
    """Il formato segue l'estensione del file. PNG e SVG richiedono Graphviz."""
    import subprocess

    from core import erd

    to_stdout = output_path is None or str(output_path) == "-"
    kind = "mmd" if to_stdout else output_path.suffix.lower().lstrip(".")
    try:
        if kind not in {"mmd", "dot", "svg", "png"}:
            raise ValueError("L'estensione di output deve essere .mmd, .dot, .svg o .png")
        if input_path.suffix.lower() == ".sql":
            tables = erd.from_sql(input_path, SQLGLOT_NAMES[dialect.value])
        elif input_path.suffix.lower() == ".xlsx":
            tables = erd.from_workbook(input_path)
        else:
            raise ValueError("Il file di input deve essere .sql o .xlsx")
        if kind in {"svg", "png"}:
            content = erd.image(tables, kind, timeout)
        else:
            content = (erd.mermaid(tables) if kind == "mmd" else erd.dot(tables)).encode()
        if to_stdout:
            typer.echo(content.decode(), nl=False)
        else:
            with open(output_path, "xb") as stream:     # mai sovrascrivere
                stream.write(content)
    except SqlToolkitError as error:
        _handle_toolkit_error(error)
    except (ValueError, OSError, subprocess.TimeoutExpired) as exc:
        _err_console.print(f"ERD: {exc}", markup=False)
        raise typer.Exit(2) from exc


@app.command(name="template", help="Genera template Excel strutturato da YAML di design DB.")
def command_template(
    input_path: Annotated[
        Path,
        typer.Option("--input", "-i", help="File .yaml di design del database."),
    ],
    output_path: Annotated[
        Optional[Path],
        typer.Option("--output", "-o", help="Cartella di output per il workbook .xlsx."),
    ] = None,
) -> None:
    """Dal file YAML al foglio da compilare."""
    from .design_guide import template
    import yaml

    try:
        typer.echo(template(input_path, output_path))
    except (ValueError, OSError, yaml.YAMLError) as exc:
        _err_console.print(f"Template: {exc}", markup=False)
        raise typer.Exit(2) from exc


@app.command(name="guide", help="Crea da zero un design YAML e un workbook compilabile.")
def command_guide() -> None:
    from .design_guide import guide
    import yaml

    try:
        guide()
    except (ValueError, OSError, yaml.YAMLError) as exc:
        _err_console.print(f"Guida: {exc}", markup=False)
        raise typer.Exit(2) from exc


@app.command(name="doctor", help="Verifica le dipendenze di sistema del toolkit.")
def command_doctor() -> None:
    """Graphviz è facoltativo: serve solo per i diagrammi PNG e SVG."""
    from importlib.util import find_spec

    _console.print("\n[bold cyan]SQL Toolkit v" + TOOLKIT_VERSION + "[/bold cyan]\n")
    checks: list[tuple[str, str, str]] = [
        ("Python", "OK" if sys.version_info >= (3, 11) else "FAIL", sys.version.split()[0]),
    ]
    for package in ("rich", "typer", "sqlglot", "openpyxl", "yaml"):
        found = find_spec(package) is not None
        checks.append((package, "OK" if found else "FAIL", "" if found else "reinstallare sql-toolkit"))
    graphviz = shutil.which("dot")
    checks.append(("Graphviz", "OK" if graphviz else "--", graphviz or "facoltativo, per erd in PNG e SVG"))

    table = Table(show_header=True, header_style="bold magenta")
    for title in ("Componente", "Stato", "Note"):
        table.add_column(title)
    colours = {"OK": "green", "FAIL": "red", "--": "yellow"}
    for name, state, note in checks:
        table.add_row(name, f"[{colours[state]}]{state}[/]", note)
    _console.print(table)
    if any(state == "FAIL" for _, state, _ in checks):
        raise typer.Exit(code=1)


@app.callback()
def main_callback(
    version: Annotated[
        Optional[bool],
        typer.Option("--version", "-V", callback=_version_callback, is_eager=True,
                     help="Mostra la versione del toolkit."),
    ] = None,
) -> None:
    """Converte, ordina e disegna schemi SQL. Non si collega a nessun database."""


if __name__ == "__main__":
    app()
