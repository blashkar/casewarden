"""LangGraph's Postgres checkpointer, connected as cw_checkpoint: its own schema (`lg`), no access to `app`.
Checkpoints hold ids, enums and dates only (ADR-0003); tests/test_checkpoints.py dumps every table to prove it."""

from __future__ import annotations

import functools

from langgraph.checkpoint.postgres import PostgresSaver
from psycopg.rows import dict_row
from psycopg_pool import ConnectionPool

from .db import CLIENT_LIMITS


@functools.cache
def postgres_checkpointer(dsn: str, max_size: int = 8) -> PostgresSaver:
    """The process's checkpointer for `dsn`, over a small pool: steps on several threads do not share one connection,
    a connection the server dropped is replaced before it is handed out, and every service in the process shares the
    one pool rather than opening its own."""
    pool: ConnectionPool = ConnectionPool(
        dsn,
        min_size=1,
        max_size=max_size,
        open=True,
        kwargs={"autocommit": True, "prepare_threshold": 0, "row_factory": dict_row, **CLIENT_LIMITS},
        check=ConnectionPool.check_connection,
    )
    saver = PostgresSaver(pool)  # type: ignore[arg-type]
    saver.setup()
    return saver
