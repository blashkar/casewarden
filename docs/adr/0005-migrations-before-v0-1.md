# ADR-0005: Migrations are rewritten in place until v0.1, and drift fails loudly

Status: accepted

## Context

The schema changed with almost every review finding during the first build. Adding a numbered migration for each
fix would leave a long chain of corrections for a schema nobody has deployed. Rewriting applied files in place,
however, lets an existing database drift from the repo while `migrate` reports nothing to do.

## Decision

Until v0.1 is tagged, files in `db/migrations` may be rewritten, and `make reset` (drop, migrate, seed) is the way
to pick up a change. `schema_migrations` stores each applied file's SHA-256; `migrate` stops with
"<file> changed after it was applied; run `make reset`" when a hash differs. From v0.1 on, applied migrations are
never edited; every change is a new numbered file.

## Consequences

Drift cannot go unnoticed: `tests/test_migrate.py` copies the migrations, edits one, and expects `migrate` to
stop. Local databases are disposable until v0.1, which is true of a synthetic-data project.
