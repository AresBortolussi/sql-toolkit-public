# `sqltoolkit` commands

| Command | What it does |
|---|---|
| `import-design FILE` | Reads a CSV or XLSX design. |
| `import-sheets FILES` | Reads the sheets used by `sql-toolkit convert`, one per table. Pass all the tables that refer to each other. |
| `import-ddl FILE` | Reads SQLite `CREATE TABLE` statements. |
| `inspect-sqlite FILE` | Reads the structure of a SQLite database, opened read-only. |
| `validate`, `normalize` | Check a schema; write it in a canonical form. |
| `plan` | Creation order, cycles and keys to add later. |
| `docs`, `erd` | Markdown documentation; Graphviz DOT diagram. |
| `sqlite-ddl`, `postgres-ddl`, `sqlserver-ddl` | SQL to create the schema. |
| `compile-design` | From the design straight to SQL. |
| `export-sheets` | Back to an Excel sheet. It stops if the sheet would lose something. |
| `diff A B` | What was added and removed. |
| `check-sqlite-roundtrip FILE` | Imports, exports and imports again, then compares. |
| `acceptance-matrix DIALECT` | Types and constraints supported for that database. |

`catalog-*`, `receipt` and `prepare-delivery` are in [Reviewing a change](REVIEW.md).

Results go to standard output, or to a new file with `-o`. An existing file is never replaced. The exit code is 0 when all is well, 2 for bad input and 3 when `--check` finds differences.

## The design file

One row per column: `table,column,type`, and if you like `schema,nullable,primary_key`. Yes and no can be `true/false`, `yes/no` or `1/0`. In an Excel file only the active sheet counts, and formulas are refused.

For `import-sheets`, CSV files use semicolons and the file name is the table name. Say `--schema` if yours isn't `dbo`.

## Where it stops

- `import-ddl` understands a small part of SQLite: tables, columns, primary keys, unique and foreign keys. Views, checks, defaults, generated columns, named constraints and anything that isn't `CREATE TABLE` are refused.
- PostgreSQL output covers tables in the `public` schema with primary, unique and foreign keys. [SQL Server has its own page](SQL_SERVER.md).
- `diff` doesn't guess that a column was renamed, and it doesn't write `ALTER` or `DROP`.
- `plan` is for creating a schema from nothing, not for updating a database that already has data in it.
- A schema that works on one database may behave differently on another. The tests cover each one separately.

I haven't used it on a production system, and it isn't a migration tool.

## What the tests cover

Both packages are installed and tested on Linux, macOS and Windows, also from the built wheels. The generated SQL runs on SQLite, on PostgreSQL 17 and on SQL Server 2022, including tables that refer to each other and inserts that must be refused.
