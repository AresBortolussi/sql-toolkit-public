# Reviewing a change

## Compare a live schema before and after

`catalog-postgres` and `catalog-sqlserver` are the only commands that connect to a database. They read its structure, never the rows.

```sh
sqltoolkit catalog-postgres --schema public -o before.json
# ... the schema changes ...
sqltoolkit catalog-postgres --schema public -o after.json
sqltoolkit catalog-diff before.json after.json --check -o differences.json
```

Use an account made for reading metadata, not the application's and not an administrator.

- **PostgreSQL** needs `psql` and takes the connection from the usual settings, for example `PGSERVICE` and a protected password file. It opens a read-only transaction.
- **SQL Server** needs `pip install './platform[sqlserver]'` and the variables `SQLTK_SQLSERVER_HOST`, `SQLTK_SQLSERVER_DATABASE`, `SQLTK_SQLSERVER_USER` and `SQLTK_SQLSERVER_PASSWORD`.

A changed column shows up as one row removed and one added. The comparison only makes sense with the same server version and the same permissions, because an account sees only what it is allowed to see. The limit is 10,000 rows or 16 MiB. View definitions and default values can contain private details: look at the file before passing it on.

## Prove which files you looked at

```sh
sqltoolkit receipt catalog-diff before.json after.json -o receipt.json
sqltoolkit verify-receipt receipt.json catalog-diff before.json after.json
```

A receipt records the version, the operation and the SHA-256 of the files and of the result. Checking it runs the operation again: 0 if it matches, 3 if it doesn't, 2 on an error. It also works with `validate`, `plan` and `diff`. It says nothing about who made it or when; for that you need a signature.

## Prepare everything for the DBA

```sh
sqltoolkit prepare-delivery design.xlsx --baseline before.json --dialect postgres \
  --target-version EXACT_VERSION --image postgres:LOCAL_TAG -o delivery.zip
sqltoolkit verify-delivery delivery.zip --design design.xlsx --baseline before.json
```

The ZIP holds the script, the schema, its documentation and diagram, the plan, the differences, the result of a trial run and the receipt.

The trial creates the schema from nothing in a temporary container with no network and nothing mounted from your computer. The image must already be in Docker, and `--target-version` must be the exact version of the real server. For SQL Server use `mcr.microsoft.com/mssql/server:LOCAL_TAG` on a compatible host, and check the licence of your real environment separately. For SQLite the trial runs in memory: give the version printed by `python -c 'import sqlite3; print(sqlite3.sqlite_version)'` where you'll use it.

The baseline can be a schema or a catalog file. If it is a catalog, the comparison uses the one read after the trial, saved as `target-catalog.json`.

It exits with 0 if the trial went well, 3 if the version is different or the script was refused (the ZIP says why), and 2 if it couldn't start. Repeat `--design` for more files, in the same order. Nothing touches the real database, so the trial can't tell you about locks or about the data you already have.

## Check what's inside the packages

```sh
sqltoolkit package-audit dist/*.whl platform/dist/*.whl -o packages.json
```

It lists hashes, versions, dependencies and declared licences. To include the dependencies you distribute, pass their wheels too.
