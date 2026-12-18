"""Readiness: whether this process can do its work now (GET /ready on the API and the MCP server, docs/adr/0011).

Three checks, each within a short timeout: a query as the app role on its pool, a query on the checkpointer's pool,
and the stored vectors' embedding model against the configured embedder. A failure is reported by a short code,
never a connection string, host or error text. The model server is not checked: a model that is down fails the
requests that need it, each on its own path (an abstention, or a run a person picks up), while reading cases and
runs, and handing a run to a person, still work; taking the service out of rotation would stop those too.

Callers need no token, so a result is reused for `ttl` seconds and only one check runs at a time.
"""

from __future__ import annotations

import threading
import time
from typing import Any, Literal

from .db import Database
from .embed import EmbedderMismatch, check_embedder

Failure = Literal["database", "checkpointer", "embedder_mismatch"]


class Readiness:
    def __init__(self, db: Database, checkpointer: Any, embedder_name: str, ttl: float = 2.0, timeout: float = 2.0):
        self.db, self.checkpointer, self.embedder_name = db, checkpointer, embedder_name
        self.ttl, self.timeout = ttl, timeout
        self._lock = threading.Lock()
        self._checked_at: float | None = None
        self._failure: Failure | None = None

    def failure(self) -> Failure | None:
        """None when ready, else the code of the first check that failed."""
        with self._lock:
            now = time.monotonic()
            if self._checked_at is None or now - self._checked_at >= self.ttl:
                self._failure = self._check()
                self._checked_at = time.monotonic()
            return self._failure

    def _check(self) -> Failure | None:
        try:
            stored = self.db.embed_models(timeout=self.timeout)
        except Exception:
            return "database"
        try:
            with self.checkpointer.conn.connection(timeout=self.timeout) as conn, conn.transaction():
                conn.execute("SELECT set_config('statement_timeout', %s, true)", (f"{int(self.timeout * 1000)}ms",))
                conn.execute("SELECT 1")
        except Exception:
            return "checkpointer"
        try:
            check_embedder(stored, self.embedder_name)
        except EmbedderMismatch:
            return "embedder_mismatch"
        return None
