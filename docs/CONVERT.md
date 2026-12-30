# From a spreadsheet to tables

```sh
sql-toolkit convert -i design.xlsx --dialect postgres -o tables/
```

`-i` takes an `.xlsx`, a `.csv` or a folder of them. `--dialect` is `sql_server` (the default), `postgres`, `mysql` or `sqlite`. With `-o` you get one numbered file per table, or a single file if the name ends in `.sql`. Existing files are never replaced.

## The sheet

One sheet per table, one row per column. For a CSV, the file name is the table name. Sheets whose name starts with `_` are skipped, so you can keep notes there. Only the name and the type are required.

| Title | Also accepted | Meaning |
|---|---|---|
| `ColumnName` | Column, Field, Name, Colonna, Campo, Nome | Name of the column |
| `DataType` | Type, Tipo | See below |
| `Length`, `Precision`, `Scale` | Size, Lunghezza, Precisione, Decimali | Or write `varchar(50)` in the type |
| `IsPK` | PK, PrimaryKey, Chiave primaria | Part of the primary key |
| `IsNullable` | Nullable, Annullabile | Empty means yes, except for keys |
| `Required` | NotNull, Obbligatorio | The same, the other way round |
| `IsIdentity` | AutoIncrement, Autoincrementale | The database numbers the rows |
| `IsUnique` | Unique, Univoco | No repeated values |
| `DefaultValue` | Default, Predefinito | A value, or `now()`, `newid()` |
| `AllowedValues` | Values, Valori ammessi | A list separated by commas; becomes a `CHECK` |
| `FK_Table`, `FK_Column` | Tabella collegata, Colonna collegata | The table and column it refers to |
| `Description` | Comment, Notes, Descrizione, Note | Saved in the database with `--comments` |

Capitals, spaces and underscores in the titles don't matter. Yes and no can be written `yes/no`, `sì/no`, `true/false`, `1/0` or `x`.

Two rows that point to different columns of the same table make one key of two columns. If they point to the same column, such as a sender and a receiver, they stay two keys.

To put a table in a schema, call the sheet `sales.orders` or use `--schema`. The schema has to exist already.

## Types

Use the ones you know from any of the four databases; it translates them.

| You write | SQL Server | PostgreSQL | MySQL | SQLite |
|---|---|---|---|---|
| `int`, `bigint`, `smallint` | same | same | same | `INTEGER` |
| `decimal(10,2)` | same | `NUMERIC(10,2)` | same | `NUMERIC(10,2)` |
| `string` | `NVARCHAR(255)` | `VARCHAR(255)` | `VARCHAR(255)` | `TEXT` |
| `text` | `NVARCHAR(MAX)` | `TEXT` | `LONGTEXT` | `TEXT` |
| `bool` | `BIT` | `BOOLEAN` | `BOOLEAN` | `INTEGER` |
| `datetime` | `DATETIME2` | `TIMESTAMP` | `DATETIME(6)` | `TEXT` |
| `uuid` | `UNIQUEIDENTIFIER` | `UUID` | `CHAR(36)` | `TEXT` |
| `json` | `NVARCHAR(MAX)` | `JSONB` | `JSON` | `TEXT` |

SQLite doesn't enforce lengths, and MySQL has no type that keeps the time zone: there `datetimeoffset` is refused.

## Your own names

If your sheets use other titles or types, write them down once and pass the file with `--config`:

```yaml
separator: ";"            # for CSV; without it, it's guessed from the first line
headers:
  name: Nome campo        # one title, or a list
  required: [Mandatory, Obbl.]
types:
  Product code: string    # a type it already knows
  Mappa: GEOGRAPHY        # anything else is written as it is
```

The keys of `headers` are `name`, `type`, `length`, `precision`, `scale`, `primary`, `nullable`, `required`, `identity`, `unique`, `default`, `description`, `ref_table`, `ref_column` and `allowed`.

## When it stops

It checks the whole design before writing. Unknown titles and types, repeated columns, a reference to something that isn't there, a number that isn't a number: it says which sheet and row, and writes nothing.

Tables that refer to each other are fine. The keys that close the circle go in a last file, with `ALTER TABLE`.

## How it is tested

The same design, with circular references, a key of two columns, defaults and allowed values, becomes real tables on SQLite, PostgreSQL, MySQL and SQL Server. Then the tests insert good rows, which must go in, and bad ones, which must not.
