# SQL Server

```sh
sqltoolkit sqlserver-ddl schema.json -o review.sql
```

The script is for you to read and run. It starts with `XACT_ABORT ON`, creates the tables and adds the foreign keys afterwards, so tables can refer to each other.

## What it can write

- Tables in `dbo`. The schema name `public` becomes `dbo`.
- Columns with an explicit type, nullable or not.
- Primary keys (nonclustered), unique constraints and foreign keys.

| Kind | Types |
|---|---|
| Whole numbers | TINYINT, SMALLINT, INTEGER/INT, BIGINT |
| Decimals | DECIMAL/NUMERIC(p,s), REAL, FLOAT |
| Dates and times | DATE, DATETIME, SMALLDATETIME, TIME(0..7), DATETIME2(0..7), DATETIMEOFFSET(0..7) |
| Text | CHAR, NCHAR, VARCHAR, NVARCHAR(n), VARCHAR(MAX), NVARCHAR(MAX) |
| Binary | BINARY, VARBINARY(n or MAX) |
| Translated | TEXT to VARCHAR(MAX), BLOB to VARBINARY(MAX), BOOLEAN to BIT, UUID to UNIQUEIDENTIFIER |

## What it refuses

Defaults, identities, checks, secondary indexes, views, sequences, computed columns and deferrable constraints. Also `MAX` columns in a key, keys wider than 1700 bytes, and foreign keys whose type doesn't match the column they point to. In all these cases it stops before writing the file.

## How it is tested

`platform/tests/test_sqlserver.py` runs on GitHub against SQL Server 2022 Developer in a temporary container. It creates a database, two tables that refer to each other and a reference that must fail, then drops everything. The image only runs on x86-64 Linux, so I don't test it on Apple Silicon.

References: [CREATE TABLE](https://learn.microsoft.com/en-us/sql/t-sql/statements/create-table-transact-sql?view=sql-server-ver17), [container settings](https://learn.microsoft.com/en-us/sql/linux/sql-server-linux-configure-environment-variables?view=sql-server-linux-ver17), [pymssql](https://pymssql.readthedocs.io/en/latest/ref/pymssql.html).
