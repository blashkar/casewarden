"""Readiness: whether this process can do its work now (GET /ready on the API and the MCP server, docs/adr/0011).

Three checks, in order: a query as the app role on its pool (`database`), a query on the checkpointer's pool
(`checkpointer`), and the stored vectors' embedding model against the configured embedder (`embedder_mismatch`). A
failure is reported by its code, never a connection string, host or error text. The model server is not checked: a
model that is down fails the requests that need it, each on its own path (an abstention, or a run a person picks
up), while reading cases and runs, and handing a run to a person, still work.

The answer is bounded whatever the database does. A check runs on its own thread, one at a time: a caller waits for
it at most `bound` seconds and is then told the code of the check still running, while the check carries on and a
later caller gets its result. A finished result is reused for `ttl` seconds. Callers wait without holding a thread.
"""

from __future__ import annotations

import asyncio
import threading
import time
from concurrent.futures import Future
from typing import Any, Literal

from .db import Database
from .embed import EmbedderMismatch, check_embedder

Failure = Literal["database", "checkpointer", "embedder_mismatch"]


class Readiness:
    def __init__(
        self,
        db: Database,
        checkpointer: Any,
        embedder_name: str,
        ttl: float = 2.0,
        bound: float = 2.0,
        timeout: float = 1.0,
    ):
        self.db, self.checkpointer, self.embedder_name = db, checkpointer, embedder_name
        self.ttl, self.bound, self.timeout = ttl, bound, timeout
        self._guard = threading.Lock()
        self._check: Future[Failure | None] | None = None
        self._finished_at: float | None = None
        self._stage: Failure = "database"

    async def failure(self) -> Failure | None:
        """None when ready, else the code of the check that failed, or that has not finished within `bound`."""
        check = self._current()
        try:
            return await asyncio.wait_for(asyncio.shield(asyncio.wrap_future(check)), self.bound)
        except TimeoutError:
            return self._stage

    def _current(self) -> Future[Failure | None]:
        """The check under way, or a finished one still fresh, or a new one; never two at once."""
        with self._guard:
            check = self._check
            fresh = self._finished_at is not None and time.monotonic() - self._finished_at < self.ttl
            if check is not None and (not check.done() or fresh):
                return check
            check = Future()
            self._check = check
            threading.Thread(target=self._run, args=(check,), name="casewarden-ready", daemon=True).start()
            return check

    def _run(self, check: Future[Failure | None]) -> None:
        try:
            result = self._checks()
        except BaseException as e:  # never leave a waiter without an answer
            self._finish()
            check.set_exception(e)
            return
        self._finish()
        check.set_result(result)

    def _finish(self) -> None:
        with self._guard:
            self._finished_at = time.monotonic()

    def _checks(self) -> Failure | None:
        self._stage = "database"
        try:
            stored = self.db.embed_models(timeout=self.timeout)
        except Exception:
            return "database"
        self._stage = "checkpointer"
        try:
            with self.checkpointer.conn.connection(timeout=self.timeout) as conn, conn.transaction():
                conn.execute("SELECT set_config('statement_timeout', %s, true)", (f"{int(self.timeout * 1000)}ms",))
                conn.execute("SELECT 1")
        except Exception:
            return "checkpointer"
        self._stage = "embedder_mismatch"
        try:
            check_embedder(stored, self.embedder_name)
        except EmbedderMismatch:
            return "embedder_mismatch"
        return None
