"""Create the roles and apply the migrations. Runs as the Postgres admin; objects are created as cw_owner.

Roles:
- cw_owner: owns the schema; migrations only. Trusted: as owner it could turn RLS off, so it is never used by
  a running service, and it is not a member of cw_acl.
- cw_app: the agent service. Subject to every policy.
- cw_checkpoint: LangGraph's checkpointer; schema `lg` only, no access to `app`.
- cw_dispatch: sends queued letters; reads the outbox and the drafts it points to.
- cw_audit: reads the audit table only.
- cw_acl: NOLOGIN, BYPASSRLS; owns the SECURITY DEFINER functions (membership, approval checks) and nothing
  else. Ownership is handed over here, by the admin, after the migrations run.
"""

from __future__ import annotations

import argparse
import hashlib
import time
from collections.abc import Callable
from pathlib import Path

import psycopg
from psycopg import sql
from psycopg.rows import tuple_row

from .config import REPO, _env, settings

MIGRATIONS = REPO / "db" / "migrations"
LOGIN_ROLES = ("cw_owner", "cw_app", "cw_checkpoint", "cw_dispatch", "cw_audit")


def create_roles(conn: psycopg.Connection) -> None:
    # Keep the passwords below out of the server log, even when statement logging is on.
    conn.execute("SET LOCAL log_statement = 'none'")
    conn.execute("SET LOCAL log_min_duration_statement = -1")
    for role in LOGIN_ROLES:
        password = _env(f"{role.upper()}_PASSWORD")
        exists = conn.execute("SELECT 1 FROM pg_roles WHERE rolname = %s", (role,)).fetchone()
        verb = "ALTER" if exists else "CREATE"
        conn.execute(
            sql.SQL("{} ROLE {} LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOBYPASSRLS PASSWORD {}").format(
                sql.SQL(verb), sql.Identifier(role), sql.Literal(password)
            )
        )
    if not conn.execute("SELECT 1 FROM pg_roles WHERE rolname = 'cw_acl'").fetchone():
        conn.execute("CREATE ROLE cw_acl NOLOGIN BYPASSRLS")
    db = settings().db_name
    conn.execute(sql.SQL("REVOKE ALL ON DATABASE {} FROM PUBLIC").format(sql.Identifier(db)))
    conn.execute(
        sql.SQL("GRANT CONNECT ON DATABASE {} TO {}").format(
            sql.Identifier(db), sql.SQL(", ").join(sql.Identifier(r) for r in LOGIN_ROLES)
        )
    )
    conn.execute("REVOKE CREATE ON SCHEMA public FROM PUBLIC")
    conn.execute(sql.SQL("GRANT CREATE ON DATABASE {} TO cw_owner").format(sql.Identifier(db)))


class MigrationChanged(SystemExit):
    pass


def apply(conn: psycopg.Connection, migrations: Path = MIGRATIONS) -> list[str]:
    """Apply new migrations in name order. Until v0.1, migrations are rewritten in place (ADR-0005), so an
    applied file whose hash has changed stops everything: the database no longer matches the repo."""
    conn.execute("CREATE EXTENSION IF NOT EXISTS vector")
    conn.execute("CREATE EXTENSION IF NOT EXISTS btree_gist")
    conn.execute(
        "CREATE TABLE IF NOT EXISTS public.schema_migrations (name text PRIMARY KEY, sha256 text NOT NULL, "
        "applied_at timestamptz NOT NULL DEFAULT now())"
    )
    conn.execute("GRANT SELECT ON public.schema_migrations TO cw_owner")
    with conn.cursor(row_factory=tuple_row) as cur:
        done = {r[0]: r[1] for r in cur.execute("SELECT name, sha256 FROM public.schema_migrations")}
    applied = []
    pending = []
    for path in sorted(migrations.glob("*.sql")):
        digest = hashlib.sha256(path.read_bytes()).hexdigest()
        if path.name in done:
            if done[path.name] != digest:
                raise MigrationChanged(f"{path.name} changed after it was applied; run `make reset`")
            continue
        pending.append((path, digest))
    if pending:
        # A migration may replace a definer function, which only its owner can do; they go back to cw_acl below,
        # in the same transaction.
        hand_definers(conn, "cw_owner")
    for path, digest in pending:
        conn.execute("SET ROLE cw_owner")
        conn.execute(path.read_text())
        conn.execute("RESET ROLE")
        conn.execute("INSERT INTO public.schema_migrations (name, sha256) VALUES (%s, %s)", (path.name, digest))
        applied.append(path.name)
    hand_definers(conn, "cw_acl")
    # The checkpointer's own schema; its tables are created by langgraph's setup() as cw_checkpoint, in migrate().
    conn.execute("CREATE SCHEMA IF NOT EXISTS lg AUTHORIZATION cw_checkpoint")
    conn.execute("ALTER ROLE cw_checkpoint SET search_path = lg")
    conn.execute("REVOKE ALL ON SCHEMA lg FROM PUBLIC")
    return applied


def hand_definers(conn: psycopg.Connection, role: str) -> None:
    """Give every SECURITY DEFINER function in `app` to `role`: cw_acl after migrating, so they run with its
    narrow rights, not the owner's. Done by the admin, so cw_owner never needs membership in a BYPASSRLS role."""
    with conn.cursor(row_factory=tuple_row) as cur:
        rows = cur.execute("""SELECT p.oid::regprocedure::text FROM pg_proc p
                              JOIN pg_namespace n ON n.oid = p.pronamespace
                              WHERE n.nspname = 'app' AND p.prosecdef""").fetchall()
    for (signature,) in rows:
        conn.execute(sql.SQL("ALTER FUNCTION {} OWNER TO {}").format(sql.SQL(signature), sql.Identifier(role)))


# What a server that is still starting answers. Errors at connect carry no SQLSTATE, so they are told apart by
# message; anything else, such as a wrong password, is not waited out.
STARTING = (
    "connection refused",
    "the database system is starting up",
    "the database system is shutting down",
    "server closed the connection unexpectedly",
)


def connect_when_ready(
    dsn: str,
    wait: float = 30.0,
    connect: Callable[[str], psycopg.Connection] = psycopg.connect,
    sleep: Callable[[float], None] = time.sleep,
) -> psycopg.Connection:
    """Connect, retrying with growing pauses for up to `wait` seconds while the server is still starting. Any other
    error, and the last refusal, propagate."""
    pause, waited = 0.25, 0.0
    while True:
        try:
            return connect(dsn)
        except psycopg.OperationalError as e:
            starting = any(s in str(e).lower() for s in STARTING)
            if not starting or waited + pause > wait:
                raise
            sleep(pause)
            waited += pause
            pause = min(pause * 2, 4.0)


def migrate(dsn: str | None = None, checkpoint_dsn: str | None = None) -> list[str]:
    """Create the roles, apply the migrations, then create or upgrade LangGraph's checkpoint tables as
    cw_checkpoint. This is the only place the checkpoint tables are created; services only check them."""
    from .checkpoints import create_tables

    with connect_when_ready(dsn or settings().dsn("postgres")) as conn:
        with conn.transaction():
            create_roles(conn)
            applied = apply(conn)
    create_tables(checkpoint_dsn or settings().dsn("cw_checkpoint"))
    return applied


def main(argv: list[str] | None = None) -> None:
    argparse.ArgumentParser(description=__doc__.splitlines()[0]).parse_args(argv)
    applied = migrate()
    print("applied:", ", ".join(applied) if applied else "nothing new")


if __name__ == "__main__":
    main()
