"""LangGraph's Postgres checkpointer, connected as cw_checkpoint: its own schema (`lg`), no access to `app`.
Checkpoints hold ids, enums and dates only (ADR-0003); tests/test_checkpoints.py dumps every table to prove it."""

from __future__ import annotations

import psycopg
from langgraph.checkpoint.postgres import PostgresSaver
from psycopg.rows import dict_row


def postgres_checkpointer(dsn: str) -> PostgresSaver:
    conn = psycopg.connect(dsn, autocommit=True, prepare_threshold=0, row_factory=dict_row)
    saver = PostgresSaver(conn)  # type: ignore[arg-type]
    saver.setup()
    return saver
