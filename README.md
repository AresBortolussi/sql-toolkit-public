# SQL Toolkit

Finds the mistakes in a database schema before the database does. It reads SQL, Excel, CSV or JSON on your computer and writes files for you to look at. It never runs a migration for you.

There are two commands:

| Command | Use it to |
|---|---|
| `sqltoolkit` | Check a schema, work out the order in which to create the tables, write the SQL for PostgreSQL, SQL Server or SQLite, and see what changed between two versions. |
| `sql-toolkit` | Turn an Excel or CSV design into tables for SQL Server, PostgreSQL, MySQL or SQLite, put existing scripts in the right order and draw diagrams. |

It's still in development (0.5.0a1 and 4.0.0a1). [Here is what I've tested and where it stops](docs/WORKBENCH.md#where-it-stops).

## Try it

```sh
python3 -m venv .venv
. .venv/bin/activate
pip install . './platform[excel,test]'
```

Say you have these two tables. They're in the wrong order: `Orders` points to a table that doesn't exist yet.

```sql
CREATE TABLE dbo.Orders (id INT PRIMARY KEY, customer_id INT NOT NULL REFERENCES dbo.Customers(id), placed DATE);
CREATE TABLE dbo.Customers (id INT PRIMARY KEY, name NVARCHAR(80));
```

```sh
sql-toolkit sort -i schema.sql -o ordered.sql     # Customers first, then Orders
sql-toolkit erd  -i schema.sql                    # diagram as Mermaid text
sql-toolkit erd  -i schema.sql -o schema.svg      # needs Graphviz
```

```mermaid
erDiagram
    "dbo.Orders" {
        INTEGER id PK
        INTEGER customer_id FK
        DATE placed
    }
    "dbo.Customers" {
        INTEGER id PK
        NVARCHAR_80 name
    }
    "dbo.Customers" ||--o{ "dbo.Orders" : "customer_id"
```

If the design is in a spreadsheet, with one sheet per table and one row per column:

```sh
sql-toolkit convert -i design.xlsx --dialect postgres              # to the screen
sql-toolkit convert -i design.xlsx --dialect mysql -o tables/      # numbered files, in creation order
```

The titles can be in English or Italian, and [you can teach it yours](docs/CONVERT.md).

To check a design before writing any SQL:

```sh
sqltoolkit import-design platform/examples/design.csv -o schema.json
sqltoolkit validate schema.json
sqltoolkit plan schema.json                       # creation order, cycles, deferred keys
sqltoolkit sqlserver-ddl schema.json -o schema.sql
```

## What to expect

If it meets SQL it doesn't understand, it stops and says so. It won't skip a line and carry on. `sort` also stops on circular references, missing tables and duplicates.

It doesn't overwrite files, and the same input always gives the same output. Only `catalog-postgres` and `catalog-sqlserver` connect to a database, and they only read its structure.

## Documentation

- [From a spreadsheet to tables](docs/CONVERT.md)
- [`sqltoolkit` commands and limits](docs/WORKBENCH.md)
- [SQL Server](docs/SQL_SERVER.md)
- [Reviewing a change to a real database](docs/REVIEW.md)
- [Why it is built this way](docs/DECISIONS.md)

## Layout

| Path | Contents |
|---|---|
| `platform/` | The `sqltoolkit` package: schema model, dependency graph, renderers, catalog readers, receipts. |
| `interface/`, `core/` | The `sql-toolkit` command: conversion, ordering, diagrams, guided design. |
| `docs/` | Commands, limits and choices. |
| `tests/`, `platform/tests/` | One suite per package. |

## Tests and packages

```sh
python -m pytest -q tests
(cd platform && python -m pytest -q)
```

Every push runs both suites on Linux, macOS and Windows, and tries the SQL on PostgreSQL 17, MySQL 8.4 and SQL Server 2022 in throwaway containers. `python -m hatchling build` creates the wheel of the CLI; the same command in `platform/` creates the Workbench's. The Docker image contains both and starts `sqltoolkit`.

## Where it comes from

February 2026. Working as a consultant on large projects, I kept running into the same needs, and a tool like this was missing. So I started one.

The first versions were shaped by those needs. I then cleared out everything that only made sense there, and rebuilt it to work with any project and any of the usual databases. AI helped me finish it, code included.

## Licence

The code is here to be read. To use it, copy it or build on it, [ask me first](LICENSE).
