# Why it is built this way

**It writes SQL but doesn't run it.** A script can be read, compared and handed to a colleague. A change already made to a database can't. This is the rule everything else follows from.

**One model for everything.** Whatever you feed it becomes the same schema model, and diagrams, documentation, comparisons and SQL all start from there. The model uses Pydantic, which rejects unknown fields and gives JSON in and out for free. It keeps both the native type and a neutral one, so nothing is lost when the database doesn't change.

**sqlglot to read SQL, no ORM.** The first version looked for `REFERENCES` with regular expressions and got it wrong as soon as the script was a little unusual. SQLAlchemy would have worked, but it is made for applications that talk to a database, and here there is none.

**A real graph for the creation order.** Tables are nodes and foreign keys are edges. Kahn's algorithm gives the order; Tarjan's finds the cycles. When two tables refer to each other, the keys that close the circle are added at the end with `ALTER TABLE`. SQLite can't do that, so there the cycle stays inline. Ties are broken by name, so the same schema always gives the same script.

**No Rust.** There was a Rust module for the sorting. Nothing called it, schemas have hundreds of tables at most, and it made every build harder. I removed it in December 2026.

**Two commands.** `sql-toolkit` came first and works on Excel sheets and files. `sqltoolkit` is the newer one, built on the model. They are packaged separately because each is useful without the other.

**No house rules in the code.** `convert` used to assume SQL Server and the habits of one place: fixed titles, a naming scheme for the files, identities always `BIGINT`. Now it knows the usual names in English and Italian, and what is particular to you goes in a small YAML file.

There used to be more: a menu, a Java generator, a data masker, a linter. I took them out in December 2026 to keep what I actually use and test.
