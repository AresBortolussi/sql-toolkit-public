"""Scrive le CREATE TABLE per SQL Server, PostgreSQL, MySQL e SQLite."""
from __future__ import annotations

from collections.abc import Callable
import re

from core.sheets import Column, Link, Rules, Table, key

DIALECTS = ("sql_server", "postgres", "mysql", "sqlite")

# tipo neutro: (SQL Server, PostgreSQL, MySQL, SQLite)
TYPES = {
    "tinyint": ("TINYINT", "SMALLINT", "TINYINT UNSIGNED", "INTEGER"),
    "smallint": ("SMALLINT", "SMALLINT", "SMALLINT", "INTEGER"),
    "int": ("INT", "INTEGER", "INT", "INTEGER"),
    "bigint": ("BIGINT", "BIGINT", "BIGINT", "INTEGER"),
    "decimal": ("DECIMAL", "NUMERIC", "DECIMAL", "NUMERIC"),
    "money": ("MONEY", "NUMERIC(19,4)", "DECIMAL(19,4)", "NUMERIC"),
    "real": ("REAL", "REAL", "FLOAT", "REAL"),
    "double": ("FLOAT", "DOUBLE PRECISION", "DOUBLE", "REAL"),
    "bool": ("BIT", "BOOLEAN", "BOOLEAN", "INTEGER"),
    "date": ("DATE", "DATE", "DATE", "TEXT"),
    "time": ("TIME", "TIME", "TIME", "TEXT"),
    "datetime": ("DATETIME2", "TIMESTAMP", "DATETIME(6)", "TEXT"),
    "datetimetz": ("DATETIMEOFFSET", "TIMESTAMPTZ", None, "TEXT"),
    "char": ("CHAR", "CHAR", "CHAR", "TEXT"),
    "nchar": ("NCHAR", "CHAR", "CHAR", "TEXT"),
    "varchar": ("VARCHAR", "VARCHAR", "VARCHAR", "TEXT"),
    "nvarchar": ("NVARCHAR", "VARCHAR", "VARCHAR", "TEXT"),
    "text": ("NVARCHAR(MAX)", "TEXT", "LONGTEXT", "TEXT"),
    "binary": ("VARBINARY", "BYTEA", "VARBINARY", "BLOB"),
    "uuid": ("UNIQUEIDENTIFIER", "UUID", "CHAR(36)", "TEXT"),
    "json": ("NVARCHAR(MAX)", "JSONB", "JSON", "TEXT"),
}
SYNONYMS = {
    "int": "integer int4 numerointero intero", "bigint": "int8 long", "smallint": "int2 short",
    "decimal": "numeric number numero decimale", "money": "currency importo valuta",
    "real": "float4 single", "double": "float float8 doubleprecision",
    "bool": "boolean bit booleano logico", "date": "data", "time": "ora",
    "datetime": "datetime2 timestamp smalldatetime dataora timestampwithouttimezone",
    "datetimetz": "datetimeoffset timestamptz timestampwithtimezone",
    "char": "character", "varchar": "charactervarying varchar2", "nvarchar": "string stringa nvarchar2",
    "text": "testo clob ntext longtext mediumtext", "binary": "varbinary blob bytea image binario",
    "uuid": "uniqueidentifier guid", "json": "jsonb",
}
NAMES = {**{name: name for name in TYPES},
         **{word: name for name, words in SYNONYMS.items() for word in words.split()}}
WHOLE = {"tinyint", "smallint", "int", "bigint"}
NUMBERS = WHOLE | {"decimal", "money", "real", "double"}
SIZED = {"char", "nchar", "varchar", "nvarchar", "binary"}
NOW = {"getdate()", "sysdatetime()", "now()", "current_timestamp", "current_timestamp()", "sysdate"}
NEW_UUID = {"newid()", "newsequentialid()", "gen_random_uuid()", "uuid()"}


def quote(name: str, dialect: str) -> str:
    if not name or any(ord(char) < 32 for char in name):
        raise ValueError(f"Nome non valido: {name!r}")
    if dialect == "sql_server":
        return "[" + name.replace("]", "]]") + "]"
    mark = "`" if dialect == "mysql" else '"'
    return mark + name.replace(mark, mark * 2) + mark


def literal(text: str, dialect: str) -> str:
    if dialect == "mysql":
        text = text.replace("\\", "\\\\")
    return ("N'" if dialect == "sql_server" and not text.isascii() else "'") + text.replace("'", "''") + "'"


def sql_type(column: Column, dialect: str, rules: Rules) -> tuple[str, str]:
    """Il tipo neutro, vuoto se deciso dalla configurazione, e quello da scrivere."""
    match = re.fullmatch(r"([^()]+?)\s*(?:\(\s*(\w+)\s*(?:,\s*(\d+)\s*)?\))?", column.type)
    if not match:
        raise ValueError(f"tipo {column.type!r} non valido")
    word, first, second = match.groups()
    written = [value for value in (column.length, column.precision, column.scale) if value]
    if first and written:
        raise ValueError("la lunghezza è scritta sia nel tipo sia nella sua cella")
    custom = rules.types.get(key(word))
    neutral = NAMES.get(key(custom or word))
    if neutral is None:
        if custom:
            return "", custom       # tipo proprio del database, scritto così com'è
        raise ValueError(f"tipo {column.type!r} sconosciuto. Aggiungilo in types con --config")
    target = TYPES[neutral][DIALECTS.index(dialect)]
    if target is None:
        raise ValueError(f"{dialect} non ha un tipo che conserva il fuso orario: usa datetime")

    size = first or column.length
    if neutral == "decimal":
        precision, scale = number(first or column.precision or "18"), number(second or column.scale or (
            "0" if first or column.precision else "2"))
        if not 0 < precision <= 38 or scale > precision:
            raise ValueError(f"precisione {precision},{scale} non valida")
        return neutral, f"{target}({precision},{scale})"
    if neutral in SIZED:
        endless = str(size).upper() == "MAX"
        length = 0 if endless else number(size or ("1" if "char" == neutral[-4:] and "var" not in neutral else "255"))
        if not endless and length < 1:
            raise ValueError("la lunghezza deve essere maggiore di zero")
        if dialect == "sqlite" or target == "BYTEA":
            return neutral, target
        limit = {"sql_server": 4000 if neutral[0] == "n" else 8000, "mysql": 16383}.get(dialect, 10485760)
        if "var" not in neutral and neutral != "binary":
            if endless:
                raise ValueError("char ha una lunghezza fissa: per testi lunghi usa text")
            return neutral, f"{target}({length})"
        if endless or length > limit:
            long = {"sql_server": f"{target}(MAX)", "postgres": "TEXT",
                    "mysql": "LONGBLOB" if neutral == "binary" else "LONGTEXT"}
            return neutral, long[dialect]
        return neutral, f"{target}({length})"
    if first or written:
        raise ValueError(f"{column.type} non vuole una lunghezza")
    return neutral, target


def number(text: str) -> int:
    match = re.fullmatch(r"(\d+)(?:\.0)?", str(text))      # Excel scrive 50 anche come 50.0
    if not match:
        raise ValueError(f"{text!r} non è un numero intero")
    return int(match.group(1))


def value(text: str, neutral: str, dialect: str) -> str:
    """Un valore predefinito o ammesso, scritto secondo il tipo della colonna."""
    low = text.casefold()
    if low == "null":
        return "NULL"
    if low in NOW:
        return {"mysql": "CURRENT_TIMESTAMP(6)"}.get(dialect, "CURRENT_TIMESTAMP")
    if low in NEW_UUID:
        found = {"sql_server": "NEWID()", "postgres": "gen_random_uuid()", "mysql": "(UUID())"}.get(dialect)
        if not found:
            raise ValueError("SQLite non genera UUID da solo")
        return found
    if neutral == "bool":
        if low not in {"0", "1", "true", "false", "0.0", "1.0"}:
            raise ValueError(f"{text!r} non è un valore vero/falso")
        on = low in {"1", "true", "1.0"}
        return ("TRUE" if on else "FALSE") if dialect == "postgres" else str(int(on))
    if neutral in NUMBERS:
        if not re.fullmatch(r"[+-]?\d+(\.\d+)?", text):
            raise ValueError(f"{text!r} non è un numero")
        return text.removesuffix(".0") if neutral in WHOLE else text
    if len(text) > 1 and text[0] == text[-1] == "'":
        text = text[1:-1].replace("''", "'")
    return literal(text, dialect)


def constraint(kind: str, table: Table, columns: list[str], dialect: str) -> str:
    """Un nome leggibile e corto: PostgreSQL si ferma a 63 caratteri."""
    from hashlib import sha256
    name = "_".join([kind, table.name, *columns])
    if len(name.encode()) > 60:
        name = name.encode()[:51].decode(errors="ignore") + "_" + sha256(name.encode()).hexdigest()[:8]
    return "CONSTRAINT " + quote(name, dialect)


def full_name(schema: str, name: str, dialect: str) -> str:
    return ".".join(quote(part, dialect) for part in (schema, name) if part)


def foreign_key(table: Table, link: Link, dialect: str) -> str:
    # SQLite collega solo tabelle dello stesso file e non vuole lo schema.
    target = full_name("" if dialect == "sqlite" else link.schema, link.table, dialect)
    return (f"{constraint('FK', table, link.columns, dialect)} "
            f"FOREIGN KEY ({', '.join(quote(name, dialect) for name in link.columns)}) "
            f"REFERENCES {target} ({', '.join(quote(name, dialect) for name in link.references)})")


def create(table: Table, dialect: str, rules: Rules, *, later: list[Link] = (), comments: bool = False) -> str:
    """Una tabella. Le chiavi in ``later`` restano fuori: vanno aggiunte dopo."""
    quoted = lambda names: ", ".join(quote(name, dialect) for name in names)  # noqa: E731
    keys = [column.name for column in table.columns if column.primary]
    counters = [column for column in table.columns if column.identity]
    if len(counters) > 1:
        raise ValueError(f"{table.label}: una sola colonna può numerarsi da sola")
    lines, tail, notes = [], [], []
    inline_key = dialect == "sqlite" and bool(counters)
    for column in table.columns:
        try:
            neutral, kind = sql_type(column, dialect, rules)
            parts = [quote(column.name, dialect), kind]
            if column.identity:
                if neutral not in WHOLE or column.default:
                    raise ValueError("chi si numera da sola deve essere un intero senza valore predefinito")
                if dialect in {"mysql", "sqlite"} and keys != [column.name]:
                    raise ValueError(f"in {dialect} chi si numera da sola deve essere la chiave primaria")
                parts.append({"sql_server": "IDENTITY(1,1)", "mysql": "AUTO_INCREMENT",
                              "postgres": "GENERATED BY DEFAULT AS IDENTITY"}.get(dialect, ""))
            if inline_key and column.identity:
                parts.append("PRIMARY KEY AUTOINCREMENT")
            else:
                parts.append("NULL" if column.nullable else "NOT NULL")
            if column.default:
                parts.append("DEFAULT " + value(column.default, neutral, dialect))
            if comments and column.description and dialect == "mysql":
                parts.append("COMMENT " + literal(column.description, dialect))
            if column.allowed:
                values = ", ".join(value(item, neutral, dialect) for item in column.allowed)
                tail.append(f"{constraint('CK', table, [column.name], dialect)} "
                            f"CHECK ({quote(column.name, dialect)} IN ({values}))")
        except ValueError as error:
            raise ValueError(f"{table.label}.{column.name}: {error}") from None
        lines.append(" ".join(part for part in parts if part))
        if column.unique and not column.primary:
            tail.append(f"{constraint('UQ', table, [column.name], dialect)} UNIQUE ({quoted([column.name])})")
        if comments and column.description:
            notes.append((column.name, column.description))
    if keys and not inline_key:
        lines.append(f"{constraint('PK', table, [], dialect)} PRIMARY KEY ({quoted(keys)})")
    lines += tail + [foreign_key(table, link, dialect) for link in table.links if link not in later]

    name = full_name(table.schema, table.name, dialect)
    text = f"CREATE TABLE {name} (\n    " + ",\n    ".join(lines) + "\n);\n"
    return text + "".join(COMMENTS[dialect](table, *note) for note in notes)


def _comment_sql_server(table: Table, column: str, text: str) -> str:
    levels = (("SCHEMA", table.schema or "dbo"), ("TABLE", table.name), ("COLUMN", column))
    path = ", ".join(f"N'{kind}', N'{name.replace(chr(39), chr(39) * 2)}'" for kind, name in levels)
    return f"EXEC sys.sp_addextendedproperty N'MS_Description', N'{text.replace(chr(39), chr(39) * 2)}', {path};\n"


COMMENTS: dict[str, Callable[[Table, str, str], str]] = {
    "sql_server": _comment_sql_server,
    "postgres": lambda table, column, text: (
        f"COMMENT ON COLUMN {full_name(table.schema, table.name, 'postgres')}.{quote(column, 'postgres')} "
        f"IS {literal(text, 'postgres')};\n"),
    "mysql": lambda *_: "",       # già scritto accanto alla colonna
    "sqlite": lambda table, column, text: f"-- {column}: {' '.join(text.split())}\n",
}


def in_order(tables: list[Table]) -> tuple[list[Table], dict[str, list[Link]]]:
    """Prima le tabelle a cui le altre si riferiscono.

    Se due tabelle si riferiscono a vicenda non c'è un ordine giusto: le chiavi che
    chiudono il giro vengono restituite a parte, per aggiungerle alla fine.
    """
    names = {table.label.casefold(): table for table in tables}
    if len(names) != len(tables):
        raise ValueError("Due tabelle hanno lo stesso nome")
    label = lambda link: Table(link.schema, link.table).label.casefold()  # noqa: E731
    for table in tables:
        for link in table.links:
            other = names.get(label(link))
            if other is None:
                raise ValueError(f"{table.label} si riferisce a {link.table}, che non è nel progetto")
            columns = {column.name.casefold() for column in other.columns}
            for reference in link.references:
                if reference.casefold() not in columns:
                    raise ValueError(f"{table.label} si riferisce a {other.label}.{reference}, che non esiste")
    waiting = {name: {label(link) for link in table.links} - {name} for name, table in names.items()}
    ordered, later = [], {}
    while waiting:
        ready = min((name for name, needs in waiting.items() if not needs & waiting.keys()), default=None)
        if ready is None:
            ready = min(waiting, key=lambda name: (len(waiting[name] & waiting.keys()), name))
            table = names[ready]
            later[table.label] = [link for link in table.links if label(link) in waiting and label(link) != ready]
        del waiting[ready]
        ordered.append(names[ready])
    return ordered, later


def scripts(tables: list[Table], dialect: str, rules: Rules, *, comments: bool = False) -> dict[str, str]:
    """Nome del file e testo, nell'ordine in cui eseguirli."""
    if dialect == "sqlite" and any(table.schema for table in tables):
        raise ValueError("SQLite non ha schemi: togli --schema e il prefisso dai nomi")
    ordered, later = in_order(tables)
    if dialect == "sqlite":
        later = {}          # controlla le chiavi quando scrive i dati, non quando crea le tabelle
    width = max(3, len(str(len(ordered))))
    result = {}
    for position, table in enumerate(ordered, 1):
        safe = re.sub(r"[^\w.-]+", "_", table.label)
        result[f"{position:0{width}}_{safe}.sql"] = create(
            table, dialect, rules, later=later.get(table.label, []), comments=comments)
    last = "".join(
        f"ALTER TABLE {full_name(table.schema, table.name, dialect)} ADD {foreign_key(table, link, dialect)};\n"
        for table in ordered for link in later.get(table.label, []))
    if last:
        result[f"{len(ordered) + 1:0{width}}_foreign_keys.sql"] = last
    return result
