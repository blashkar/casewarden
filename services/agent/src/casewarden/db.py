"""Database access as a user. Every read or write of content goes through `as_user`, which sets the user and the
purpose for one transaction only (set_config(..., true) is SET LOCAL), so a pooled connection never carries one
user's identity into another's request."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from typing import Literal
from uuid import UUID

import psycopg
from psycopg.rows import DictRow, dict_row
from psycopg_pool import ConnectionPool

Purpose = Literal["internal", "customer_letter"]


def _release_locks(conn: psycopg.Connection[DictRow]) -> None:
    conn.execute("SELECT pg_advisory_unlock_all()")


def _reset(conn: psycopg.Connection[DictRow]) -> None:
    """Runs whenever a connection goes back to the pool. as_user only sets the identity for one transaction,
    but if any code ever sets it for the session, this clears it before the next borrower."""
    conn.autocommit = True
    conn.execute("RESET ALL")
    conn.autocommit = False


class Database:
    def __init__(self, dsn: str, min_size: int = 1, max_size: int = 8):
        self.pool: ConnectionPool[psycopg.Connection[DictRow]] = ConnectionPool(
            dsn,
            min_size=min_size,
            max_size=max_size,
            open=True,
            kwargs={"row_factory": dict_row, "autocommit": False},
            reset=_reset,
        )
        # Run locks hold a connection for a whole segment, so they have their own pool and cannot starve the one
        # the segment's queries use.
        self.locks: ConnectionPool[psycopg.Connection[DictRow]] = ConnectionPool(
            dsn,
            min_size=0,
            max_size=max_size,
            open=True,
            kwargs={"row_factory": dict_row, "autocommit": True},
            reset=_release_locks,
        )

    def close(self) -> None:
        self.locks.close()
        self.pool.close()

    @contextmanager
    def run_lock(self, run_id: UUID | str) -> Iterator[bool]:
        """Try to take the lock on one run for the length of the block; yields whether it was taken. A session
        lock, so it is released when the block ends, or with the connection if the process dies."""
        key = int.from_bytes(UUID(str(run_id)).bytes[:8], "big", signed=True)
        with self.locks.connection() as conn:
            row = conn.execute("SELECT pg_try_advisory_lock(%s) AS taken", (key,)).fetchone()
            taken = bool(row and row["taken"])
            try:
                yield taken
            finally:
                if taken:
                    conn.execute("SELECT pg_advisory_unlock(%s)", (key,))

    def embed_models(self) -> set[str]:
        """The embedding models the stored chunk vectors were made with (names only; no user needed)."""
        with self.pool.connection() as conn:
            return {r["m"] for r in conn.execute("SELECT app.embed_models() AS m")}

    @contextmanager
    def as_user(self, user_id: UUID | str, purpose: Purpose = "internal") -> Iterator[psycopg.Connection[DictRow]]:
        """One transaction as `user_id` for `purpose`. Commits on success, rolls back on error."""
        if purpose not in ("internal", "customer_letter"):
            raise ValueError("unknown purpose")
        with self.pool.connection() as conn:
            with conn.transaction():
                conn.execute(
                    "SELECT set_config('app.user_id', %s, true), set_config('app.purpose', %s, true)",
                    (str(UUID(str(user_id))), purpose),
                )
                yield conn
