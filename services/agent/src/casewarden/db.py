"""Database access as a user. Every read or write of content goes through `as_user`, which sets the user and the
purpose for one transaction only (set_config(..., true) is SET LOCAL), so a pooled connection never carries one
user's identity into another's request."""

from __future__ import annotations

import threading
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


# Limits each connection enforces on the client's side, where the server's statement_timeout cannot reach: a server
# that does not answer at all (a stalled host, a network partition) is given up on rather than waited for forever.
# tcp_user_timeout bounds unacknowledged sends where the platform supports it; elsewhere libpq ignores it.
CLIENT_LIMITS: dict[str, int] = {
    "connect_timeout": 5,
    "keepalives": 1,
    "keepalives_idle": 10,
    "keepalives_interval": 5,
    "keepalives_count": 3,
    "tcp_user_timeout": 30_000,
}


# How long a request waits for a pooled connection before it is answered 503 pool_exhausted. Pools are sized so that
# this is never reached (see pool_size); it bounds the wait if they are not.
POOL_WAIT_SECONDS = 10.0


def pool_size(question_workers: int, step_workers: int, spare: int) -> int:
    """Connections a pool needs: one for each question and each step that can be under way at once, each of which
    holds at most one connection of each pool at a time, plus `spare` for everything else (status reads, handoffs,
    session checks), so that work never waits behind questions and steps."""
    return question_workers + step_workers + spare


def check_capacity(question_workers: int, step_workers: int, pools: dict[str, int]) -> None:
    """Fail at start-up if any pool (by name: its max size) could be filled by questions and steps alone, leaving
    nothing for the requests that must stay fast while they run."""
    for name, size in pools.items():
        if size <= question_workers + step_workers:
            raise ValueError(
                f"the {name} pool holds {size} connections, but CW_QUESTION_WORKERS={question_workers} and "
                f"CW_STEP_WORKERS={step_workers} can hold {question_workers + step_workers} of them at once; "
                f"it needs at least {question_workers + step_workers + 1} (set CW_DB_SPARE_CONNECTIONS to 1 or more)"
            )


def run_lock_key(run_id: UUID | str) -> int:
    """The advisory-lock key of a run: the first eight bytes of its id, as a signed 64-bit integer."""
    return int.from_bytes(UUID(str(run_id)).bytes[:8], "big", signed=True)


class RunLock:
    """A held run lock. `release()` frees it and returns its connection to the pool; a second call does nothing."""

    def __init__(self, pool: ConnectionPool[psycopg.Connection[DictRow]], conn: psycopg.Connection[DictRow], key: int):
        self._pool, self._conn, self._key = pool, conn, key
        self._lock = threading.Lock()
        self.released = False

    def release(self) -> None:
        with self._lock:
            if self.released:
                return
            self.released = True
        try:
            self._conn.execute("SELECT pg_advisory_unlock(%s)", (self._key,))
        finally:
            self._pool.putconn(self._conn)


class Database:
    def __init__(self, dsn: str, min_size: int = 1, max_size: int = 8, wait: float = POOL_WAIT_SECONDS):
        self.pool: ConnectionPool[psycopg.Connection[DictRow]] = ConnectionPool(
            dsn,
            min_size=min_size,
            max_size=max_size,
            timeout=wait,
            open=True,
            kwargs={"row_factory": dict_row, "autocommit": False, **CLIENT_LIMITS},
            reset=_reset,
            # A connection the server dropped (a restart, say) is replaced before it is handed out.
            check=ConnectionPool.check_connection,
        )
        # Run locks hold a connection for a whole segment, so they have their own pool and cannot starve the one
        # the segment's queries use.
        self.locks: ConnectionPool[psycopg.Connection[DictRow]] = ConnectionPool(
            dsn,
            min_size=0,
            max_size=max_size,
            timeout=wait,
            open=True,
            kwargs={"row_factory": dict_row, "autocommit": True, **CLIENT_LIMITS},
            reset=_release_locks,
            check=ConnectionPool.check_connection,
        )

    def close(self) -> None:
        self.locks.close()
        self.pool.close()

    def try_lock_run(self, run_id: UUID | str) -> RunLock | None:
        """Take the lock on one run, or None if another holder has it. A session lock on its own pooled connection:
        it stays held until `release()`, from whichever thread the work moved to, or until the connection closes
        with the process."""
        key = run_lock_key(run_id)
        conn = self.locks.getconn()
        try:
            row = conn.execute("SELECT pg_try_advisory_lock(%s) AS taken", (key,)).fetchone()
        except BaseException:
            self.locks.putconn(conn)
            raise
        if not (row and row["taken"]):
            self.locks.putconn(conn)
            return None
        return RunLock(self.locks, conn, key)

    def run_in_progress(self, run_id: UUID | str) -> bool:
        """Whether any session holds the run's lock, read from pg_locks without taking it."""
        key = run_lock_key(run_id) & 0xFFFFFFFFFFFFFFFF
        with self.locks.connection() as conn:
            row = conn.execute(
                """SELECT EXISTS (SELECT 1 FROM pg_locks WHERE locktype = 'advisory' AND granted
                                  AND classid = %s AND objid = %s AND objsubid = 1) AS held""",
                (key >> 32, key & 0xFFFFFFFF),
            ).fetchone()
        return bool(row and row["held"])

    def embed_models(self, timeout: float = 30.0) -> set[str]:
        """The embedding models the stored chunk vectors were made with (names only; no user needed), within
        `timeout` seconds for both the connection and the query."""
        with self.pool.connection(timeout=timeout) as conn, conn.transaction():
            conn.execute("SELECT set_config('statement_timeout', %s, true)", (f"{int(timeout * 1000)}ms",))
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
