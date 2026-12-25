"""The checkpoint tables are created once, by the migration; services only check them (casewarden.checkpoints)."""

from __future__ import annotations

import threading
import time
import uuid

import psycopg
import pytest
from psycopg.conninfo import make_conninfo

from casewarden import api, checkpoints
from casewarden.checkpoints import CheckpointTablesMissing, create_tables, postgres_checkpointer
from casewarden.config import settings

pytestmark = pytest.mark.db


@pytest.fixture()
def empty_schema(admin_dsn, seeded):
    """A schema of cw_checkpoint's with no tables, and a cw_checkpoint DSN that uses it, as a fresh database would."""
    name = f"lg_scratch_{uuid.uuid4().hex[:8]}"
    with psycopg.connect(admin_dsn, autocommit=True) as conn:
        conn.execute(f"CREATE SCHEMA {name} AUTHORIZATION cw_checkpoint")
    yield make_conninfo(settings().dsn("cw_checkpoint"), options=f"-c search_path={name}")
    with psycopg.connect(admin_dsn, autocommit=True) as conn:
        conn.execute(f"DROP SCHEMA {name} CASCADE")


def test_concurrent_setups_on_a_fresh_schema_all_succeed(empty_schema):
    """Several processes starting together each wait for the others instead of colliding in the catalog."""
    start, errors = threading.Barrier(6), []

    def setup() -> None:
        start.wait()
        try:
            create_tables(empty_schema)
        except Exception as e:  # noqa: BLE001  # collected and reported below
            errors.append(repr(e))

    threads = [threading.Thread(target=setup) for _ in range(6)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(30)
    assert errors == []
    saver = postgres_checkpointer(empty_schema)  # the tables are there, at the expected version
    saver.conn.close()  # type: ignore[union-attr]
    postgres_checkpointer.cache_clear()


def test_a_service_without_the_checkpoint_tables_fails_fast_and_says_what_to_do(empty_schema):
    began = time.monotonic()
    with pytest.raises(CheckpointTablesMissing, match="run casewarden-migrate"):
        postgres_checkpointer(empty_schema)
    assert time.monotonic() - began < 5
    with psycopg.connect(empty_schema) as conn:  # nothing was created
        assert conn.execute("SELECT to_regclass('checkpoint_migrations')").fetchone() == (None,)


class Recorded:
    """Records the pools build_service opens, to see that each is closed."""

    def __init__(self, monkeypatch):
        monkeypatch.setenv("CW_EMBEDDER", "hash")  # as the tests' database was seeded
        monkeypatch.setenv("CW_MODEL", "fake")
        self.databases: list = []
        self.savers: list = []
        real_db, real_checkpointer = api.Database, api.postgres_checkpointer

        def database(*a, **k):
            self.databases.append(real_db(*a, **k))
            return self.databases[-1]

        def checkpointer(dsn, *a):
            self.savers.append(real_checkpointer(dsn, *a))
            return self.savers[-1]

        checkpointer.cache_clear = real_checkpointer.cache_clear  # type: ignore[attr-defined]
        monkeypatch.setattr(api, "Database", database)
        monkeypatch.setattr(api, "postgres_checkpointer", checkpointer)

    def all_closed(self) -> bool:
        pools = [p for d in self.databases for p in (d.pool, d.locks)] + [s.conn for s in self.savers]
        return bool(pools) and all(p.closed for p in pools)


def test_a_failing_start_closes_every_pool_it_opened(monkeypatch, seeded):
    """The checkpoint check fails: the database pools are closed, and the process can exit at once."""
    recorded = Recorded(monkeypatch)

    def missing(*_a):
        raise CheckpointTablesMissing("run casewarden-migrate")

    monkeypatch.setattr(checkpoints, "postgres_checkpointer", missing)
    monkeypatch.setattr(api, "postgres_checkpointer", missing)
    began = time.monotonic()
    with pytest.raises(CheckpointTablesMissing):
        api.build_service()
    assert time.monotonic() - began < 5 and recorded.databases and recorded.all_closed()


def test_a_start_failing_after_the_checkpointer_closes_its_pool_too(monkeypatch, seeded):
    recorded = Recorded(monkeypatch)

    def broken(*_a, **_k):
        raise RuntimeError("the service could not be built")

    monkeypatch.setattr(api, "Service", broken)
    with pytest.raises(RuntimeError):
        api.build_service()
    assert recorded.savers and recorded.all_closed()
