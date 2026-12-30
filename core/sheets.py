"""Legge un progetto di database da un foglio Excel o da un CSV.

Un foglio per tabella, una riga per colonna. I titoli si riconoscono in inglese e in
italiano, senza badare a maiuscole, spazi e trattini bassi. Chi usa altri nomi li
aggiunge in un file YAML, senza toccare il programma.
"""
from __future__ import annotations

import csv
from dataclasses import dataclass, field
import io
from pathlib import Path
import re
from typing import Any, Iterable

import yaml

HEADERS = {
    "name": ("ColumnName", "Column", "Field", "Name", "Colonna", "Campo", "Nome"),
    "type": ("DataType", "Type", "Tipo", "TipoDato"),
    "length": ("Length", "Size", "Lunghezza"),
    "precision": ("Precision", "Precisione"),
    "scale": ("Scale", "Decimals", "Decimali"),
    "primary": ("IsPK", "PK", "PrimaryKey", "ChiavePrimaria"),
    "nullable": ("IsNullable", "Nullable", "Annullabile"),
    "required": ("Required", "NotNull", "Obbligatorio"),
    "identity": ("IsIdentity", "Identity", "AutoIncrement", "Autoincrementale"),
    "unique": ("IsUnique", "Unique", "Univoco"),
    "default": ("DefaultValue", "Default", "Predefinito"),
    "description": ("Description", "Comment", "Notes", "Descrizione", "Commento", "Note"),
    "ref_table": ("FK_Table", "ReferencesTable", "TabellaFK", "TabellaCollegata"),
    "ref_column": ("FK_Column", "ReferencesColumn", "ColonnaFK", "ColonnaCollegata"),
    "allowed": ("AllowedValues", "Values", "ValoriAmmessi"),
}
YES = {"1", "1.0", "true", "t", "y", "yes", "x", "si", "sì", "vero"}
NO = {"", "0", "0.0", "false", "f", "n", "no", "falso", "-"}


def key(text: Any) -> str:
    """"Column Name", "column_name" e "ColumnName" sono lo stesso titolo."""
    return re.sub(r"[\s_\-]+", "", str(text)).casefold()


@dataclass
class Column:
    name: str
    type: str
    length: str = ""
    precision: str = ""
    scale: str = ""
    primary: bool = False
    nullable: bool = True
    identity: bool = False
    unique: bool = False
    default: str = ""
    description: str = ""
    allowed: list[str] = field(default_factory=list)


@dataclass
class Link:
    columns: list[str]
    schema: str
    table: str
    references: list[str]


@dataclass
class Table:
    schema: str
    name: str
    columns: list[Column] = field(default_factory=list)
    links: list[Link] = field(default_factory=list)

    @property
    def label(self) -> str:
        return f"{self.schema}.{self.name}" if self.schema else self.name


@dataclass
class Rules:
    """Quello che cambia da un ufficio all'altro."""
    headers: dict[str, str]
    types: dict[str, str] = field(default_factory=dict)
    separator: str = ""

    @classmethod
    def load(cls, path: Path | None = None) -> "Rules":
        data = {}
        if path is not None:
            data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
            if not isinstance(data, dict) or set(data) - {"headers", "types", "separator"}:
                raise ValueError("La configurazione accetta solo headers, types e separator")
        headers = {key(title): role for role, titles in HEADERS.items() for title in titles}
        extra = data.get("headers") or {}
        types = data.get("types") or {}
        separator = data.get("separator") or ""
        if not isinstance(extra, dict) or not isinstance(types, dict):
            raise ValueError("headers e types devono essere elenchi «nome: valore»")
        if not isinstance(separator, str) or len(separator) > 1:
            raise ValueError("separator deve essere un solo carattere")
        for role, titles in extra.items():
            if role not in HEADERS:
                raise ValueError(f"headers: {role!r} non esiste. Validi: {', '.join(HEADERS)}")
            for title in titles if isinstance(titles, list) else [titles]:
                headers[key(title)] = role
        return cls(headers, {key(name): str(kind) for name, kind in types.items()}, separator)


def read(path: Path, rules: Rules, schema: str = "", encoding: str = "utf-8") -> list[Table]:
    """Le tabelle di un file. I fogli che iniziano con "_" sono appunti e si saltano."""
    if path.suffix.lower() == ".csv":
        text = path.read_text(encoding="utf-8-sig" if encoding.lower() in {"utf-8", "utf8"} else encoding)
        first = text.partition("\n")[0]
        separator = rules.separator or max(";,\t|", key=first.count)
        sheets = [(path.stem, csv.reader(io.StringIO(text, newline=""), delimiter=separator, strict=True))]
        tables = [table(name, rows, rules, schema) for name, rows in sheets]
    elif path.suffix.lower() == ".xlsx":
        from openpyxl import load_workbook
        book = load_workbook(path, read_only=True, data_only=True, keep_links=False)
        try:
            tables = [table(sheet.title, sheet.iter_rows(values_only=True), rules, schema)
                      for sheet in book.worksheets if not sheet.title.startswith("_")]
        finally:
            book.close()
    else:
        raise ValueError(f"{path.name}: serve un file .xlsx o .csv")
    return [item for item in tables if item is not None]


def table(title: str, rows: Iterable, rules: Rules, schema: str = "") -> Table | None:
    lines = [["" if cell is None else str(cell).strip() for cell in row] for row in rows]
    lines = [(number, line) for number, line in enumerate(lines, 1) if any(line)]
    if not lines:
        return None
    prefix, dot, name = title.strip().partition(".")
    result = Table(prefix if dot else schema, name if dot else prefix)
    if not result.name:
        raise ValueError(f"{title}: manca il nome della tabella")

    roles = []
    for heading in lines[0][1]:
        role = rules.headers.get(key(heading)) if heading else None
        if heading and role is None:
            raise ValueError(f"{title}: non so cosa sia la colonna «{heading}». Aggiungila in headers con --config")
        if role and role in roles:
            raise ValueError(f"{title}: due titoli per la stessa cosa ({role})")
        roles.append(role)
    if not {"name", "type"} <= set(roles):
        raise ValueError(f"{title}: servono almeno il nome della colonna e il tipo")

    single: list[tuple[str, str, str, str]] = []
    seen = set()
    for number, line in lines[1:]:
        cells = {role: value for role, value in zip(roles, line) if role}
        where = f"{title}, riga {number}"
        if not cells["name"] or not cells["type"]:
            raise ValueError(f"{where}: servono il nome della colonna e il tipo")
        if cells["name"].casefold() in seen:
            raise ValueError(f"{where}: la colonna {cells['name']} c'è già")
        seen.add(cells["name"].casefold())
        primary = flag(cells.get("primary", ""), where)
        nullable = not primary
        if cells.get("nullable"):
            nullable = flag(cells["nullable"], where)
        elif cells.get("required"):
            nullable = not flag(cells["required"], where)
        if primary and nullable:
            raise ValueError(f"{where}: una chiave primaria non può essere vuota")
        result.columns.append(Column(
            cells["name"], cells["type"], cells.get("length", ""), cells.get("precision", ""),
            cells.get("scale", ""), primary, nullable, flag(cells.get("identity", ""), where),
            flag(cells.get("unique", ""), where), cells.get("default", ""), cells.get("description", ""),
            [value.strip() for value in cells.get("allowed", "").split(",") if value.strip()],
        ))
        if cells.get("ref_table"):
            other_schema, dot, other = cells["ref_table"].partition(".")
            single.append((cells["name"], other_schema if dot else result.schema,
                           other if dot else other_schema, cells.get("ref_column") or cells["name"]))
        elif cells.get("ref_column"):
            raise ValueError(f"{where}: c'è la colonna collegata ma non la tabella")
    if not result.columns:
        raise ValueError(f"{title}: nessuna colonna")

    # Due righe verso colonne diverse della stessa tabella sono una chiave composta;
    # verso la stessa colonna (mittente e destinatario, per dire) sono due chiavi.
    groups: dict[tuple[str, str], list[tuple[str, str]]] = {}
    for column, other_schema, other, reference in single:
        groups.setdefault((other_schema, other), []).append((column, reference))
    for (other_schema, other), pairs in groups.items():
        references = [reference for _, reference in pairs]
        if len({reference.casefold() for reference in references}) == len(pairs):
            result.links.append(Link([column for column, _ in pairs], other_schema, other, references))
        else:
            result.links += [Link([column], other_schema, other, [reference]) for column, reference in pairs]
    return result


def flag(value: str, where: str) -> bool:
    if value.casefold() in YES:
        return True
    if value.casefold() in NO:
        return False
    raise ValueError(f"{where}: «{value}» non è né sì né no")
