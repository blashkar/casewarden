"""LangGraph's Postgres checkpointer, connected as cw_checkpoint: its own schema (`lg`), no access to `app`.
Checkpoints hold ids, enums and dates only (ADR-0003); tests/test_checkpoints.py dumps every table to prove it.

The checkpoint tables are created once, by the migration (`casewarden-migrate`, the stack's setup service), never
by a service starting: two processes creating them at once on a fresh database collide in Postgres's catalog even
with IF NOT EXISTS. A service only checks that they are there and current.
"""

from __future__ import annotations

import functools
import time

import psycopg
from langgraph.checkpoint.postgres import PostgresSaver
from psycopg.conninfo import make_conninfo
from psycopg.rows import DictRow, dict_row
from psycopg_pool import ConnectionPool

from .db import CLIENT_LIMITS, POOL_WAIT_SECONDS

# Taken around LangGraph's table setup, so callers that run it at the same time wait for each other.
SETUP_LOCK = 0x6377_6C67_7365_7470  # "cwlgsetp"


class CheckpointTablesMissing(RuntimeError):
    """The checkpoint tables are absent or older than this version of LangGraph expects."""


def create_tables(dsn: str, wait: float = 120.0) -> None:
    """Create or upgrade LangGraph's checkpoint tables, as cw_checkpoint, holding a session advisory lock for the
    whole setup so concurrent callers run one after another instead of colliding.

    The lock is polled, not waited for inside a statement: LangGraph's migrations include CREATE INDEX
    CONCURRENTLY, which waits for every open transaction, so a caller blocked in pg_advisory_lock() would deadlock
    with the holder. Between attempts a waiting caller has no transaction open."""
    conninfo = make_conninfo(dsn, **CLIENT_LIMITS)
    with psycopg.connect(conninfo, autocommit=True, prepare_threshold=0, row_factory=dict_row) as conn:
        deadline = time.monotonic() + wait
        while not conn.execute("SELECT pg_try_advisory_lock(%s) AS ok", (SETUP_LOCK,)).fetchone()["ok"]:  # type: ignore[index]
            if time.monotonic() > deadline:
                raise TimeoutError("another process has been creating the checkpoint tables for too long")
            time.sleep(0.1)
        try:
            PostgresSaver(conn).setup()
        finally:
            conn.execute("SELECT pg_advisory_unlock(%s)", (SETUP_LOCK,))


def check_tables(pool: ConnectionPool[psycopg.Connection[DictRow]]) -> None:
    """Fail with a clear message unless the checkpoint tables exist at the version LangGraph expects."""
    expected = len(PostgresSaver.MIGRATIONS) - 1
    try:
        with pool.connection() as conn:
            row = conn.execute("SELECT max(v) AS v FROM checkpoint_migrations").fetchone()
    except psycopg.errors.UndefinedTable:
        row = None
    version = row["v"] if row else None
    if version is None or version < expected:
        raise CheckpointTablesMissing(
            f"the checkpoint tables are missing or out of date (version {version}, expected {expected}); "
            "run casewarden-migrate"
        )


@functools.cache
def postgres_checkpointer(dsn: str, max_size: int = 8) -> PostgresSaver:
    """The process's checkpointer for `dsn`, over a small pool: steps on several threads do not share one connection,
    a connection the server dropped is replaced before it is handed out, and every service in the process shares the
    one pool rather than opening its own. It creates no tables: it checks the migration's are there."""
    pool: ConnectionPool[psycopg.Connection[DictRow]] = ConnectionPool(
        dsn,
        min_size=1,
        max_size=max_size,
        timeout=POOL_WAIT_SECONDS,
        open=True,
        kwargs={"autocommit": True, "prepare_threshold": 0, "row_factory": dict_row, **CLIENT_LIMITS},
        check=ConnectionPool.check_connection,
    )
    try:
        check_tables(pool)
    except BaseException:
        pool.close()
        raise
    return PostgresSaver(pool)  # type: ignore[arg-type]
