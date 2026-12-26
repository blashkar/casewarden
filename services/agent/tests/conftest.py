"""Fixtures for tests against the real Postgres from compose.yaml (`make up`). The database is migrated and
seeded once per session from the generated world with the hash embedder, so no model is needed."""

from __future__ import annotations

import json
import os
import sys
from collections.abc import Iterator

import psycopg
import pytest
from hypothesis import settings as hypothesis_settings
from psycopg.rows import dict_row

from casewarden.config import REPO, settings
from casewarden.db import Database
from casewarden.migrate import migrate
from casewarden.seed import seed

WORLD_PATH = REPO / "corpus" / "out" / "world.json"


@pytest.fixture(scope="session")
def _exporters():
    """One provider for the whole session (the global tracer provider can be set only once), exporting as the
    services do, through ContentFreeExporter, and also raw, for controls that show what the wrapper removes."""
    from opentelemetry import trace
    from opentelemetry.sdk.trace.export import SimpleSpanProcessor
    from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

    from casewarden import telemetry

    exported, raw = InMemorySpanExporter(), InMemorySpanExporter()
    telemetry.use_w3c_propagation()
    provider = telemetry.provider("casewarden-test")  # the services' own sampling
    provider.add_span_processor(SimpleSpanProcessor(telemetry.ContentFreeExporter(exported)))
    provider.add_span_processor(SimpleSpanProcessor(raw))
    trace.set_tracer_provider(provider)
    return exported, raw


@pytest.fixture(scope="session")
def spans(_exporters):
    """Spans as they leave a service."""
    return _exporters[0]


@pytest.fixture(scope="session")
def raw_spans(_exporters):
    """Spans as created, before the export wrapper: for positive controls only."""
    return _exporters[1]


# CI runs Hypothesis derandomised and prints a reproduction blob on failure, so a CI failure replays locally.
hypothesis_settings.register_profile("ci", derandomize=True, print_blob=True, database=None)
hypothesis_settings.register_profile("dev", print_blob=True)
hypothesis_settings.load_profile(os.environ.get("HYPOTHESIS_PROFILE", "dev"))


@pytest.fixture(scope="session")
def world() -> dict:
    """Regenerate the world in-process, so a generator error shows its full traceback."""
    import importlib.util

    spec = importlib.util.spec_from_file_location("corpus_generate", REPO / "corpus" / "generate.py")
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module  # dataclasses look their module up here
    spec.loader.exec_module(module)
    module.main(["--out", str(WORLD_PATH)])
    return json.loads(WORLD_PATH.read_text())


@pytest.fixture(scope="session")
def admin_dsn() -> str:
    dsn = settings().dsn("postgres")
    try:
        psycopg.connect(dsn, connect_timeout=3).close()
    except psycopg.OperationalError:
        pytest.skip("Postgres is not running; start it with `make up`")
    return dsn


@pytest.fixture(scope="session")
def seeded(admin_dsn: str, world: dict) -> dict:
    migrate(admin_dsn)
    seed(WORLD_PATH, "hash", admin_dsn)
    return world


@pytest.fixture()
def fresh(seeded: dict, admin_dsn: str) -> Iterator[dict]:
    """A test that writes runs, drafts or grants gets a re-seeded database afterwards."""
    yield seeded
    seed(WORLD_PATH, "hash", admin_dsn)


@pytest.fixture(scope="session")
def db(seeded: dict) -> Iterator[Database]:
    database = Database(settings().dsn("cw_app"))
    yield database
    database.close()


@pytest.fixture(scope="session")
def users(seeded: dict) -> dict[str, str]:
    return {u["handle"]: u["id"] for u in seeded["users"]}


@pytest.fixture()
def admin(admin_dsn: str) -> Iterator[psycopg.Connection]:
    with psycopg.connect(admin_dsn, row_factory=dict_row) as conn:
        yield conn


# Rate-limit windows start on the clock (app.take_call): a window of this many seconds has its next boundary in
# 2033. Tests that count several calls in one window and are not about the window itself use it, so no boundary can
# fall between their calls; tests about the window use a short one.
LONG_WINDOW = 1_000_000_000
