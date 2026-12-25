"""Readiness and liveness (docs/adr/0011): GET /ready answers 200 only when the service can work, and otherwise 503
with the failed check's code; GET /health stays 200 whatever the database does."""

from __future__ import annotations

import re
import time
from concurrent.futures import ThreadPoolExecutor

import httpx
import psycopg
import pytest
from agent_keys import VERIFY
from fastapi.testclient import TestClient
from psycopg_pool import PoolTimeout
from tcp_relay import Relay

from casewarden.api import create_app
from casewarden.checkpoints import postgres_checkpointer
from casewarden.config import settings
from casewarden.embed import HashEmbedder
from casewarden.mcp_server import build
from casewarden.models import FakeModel
from casewarden.service import Service

pytestmark = pytest.mark.db


class OtherEmbedder(HashEmbedder):
    name = "ollama:some-other-model"


def service_with(db, embedder=None) -> Service:
    checkpointer = postgres_checkpointer(settings().dsn("cw_checkpoint"))
    service = Service(db, FakeModel(), embedder or HashEmbedder(), checkpointer)
    service.readiness.ttl = 0  # every call checks
    return service


def raising(error: Exception):
    def fail(*_: object, **__: object) -> None:
        raise error

    return fail


def eventually_ready(client, within: float = 10.0) -> bool:
    """Ready within `within` seconds, while liveness answers 200 throughout."""
    end = time.monotonic() + within
    while time.monotonic() < end:
        status, _, live = answers(client)
        assert live == 200
        if status == 200:
            return True
        time.sleep(0.2)
    return False


def answers(client) -> tuple[int, dict, int]:
    ready = client.get("/ready")
    return ready.status_code, ready.json(), client.get("/health").status_code


def test_a_ready_service_answers_200(db, seeded):
    assert answers(TestClient(create_app(service_with(db), VERIFY))) == (200, {"status": "ready"}, 200)


@pytest.mark.parametrize("code", ["database", "checkpointer"])
def test_a_failed_check_answers_503_with_its_code_and_liveness_stays_up(db, seeded, monkeypatch, code):
    service = service_with(db)
    if code == "database":
        monkeypatch.setattr(
            service.db, "embed_models", lambda timeout: (_ for _ in ()).throw(psycopg.OperationalError("x"))
        )
    else:
        monkeypatch.setattr(
            service.readiness.checkpointer.conn, "connection", lambda timeout: (_ for _ in ()).throw(PoolTimeout("x"))
        )
    client = TestClient(create_app(service, VERIFY))
    assert answers(client) == (503, {"detail": "not_ready", "code": code}, 200)


def test_vectors_from_another_embedder_answer_503(db, seeded):
    client = TestClient(create_app(service_with(db, OtherEmbedder()), VERIFY))
    assert answers(client) == (503, {"detail": "not_ready", "code": "embedder_mismatch"}, 200)


def test_the_service_is_ready_again_when_the_database_is_back_without_a_restart(db, seeded, monkeypatch):
    service = service_with(db)
    client = TestClient(create_app(service, VERIFY))
    real, calls = service.db.embed_models, []

    def down_once(timeout):
        calls.append(1)
        if len(calls) == 1:
            raise psycopg.OperationalError("connection refused")
        return real(timeout=timeout)

    monkeypatch.setattr(service.db, "embed_models", down_once)
    assert answers(client)[:2] == (503, {"detail": "not_ready", "code": "database"})
    assert answers(client)[:2] == (200, {"status": "ready"})


def test_connections_the_server_dropped_are_replaced(db, seeded, admin):
    """Every connection of the app and the checkpointer is ended in the database, as a restart would end them. While
    the pools replace them the service may read as not ready for a moment; it is ready again without a restart."""
    client = TestClient(create_app(service_with(db), VERIFY))
    assert eventually_ready(client)
    # This database's connections only: another run, or the local stack, may share the server.
    admin.execute(
        """SELECT pg_terminate_backend(pid) FROM pg_stat_activity
           WHERE usename IN ('cw_app', 'cw_checkpoint') AND datname = current_database()"""
    )
    admin.commit()
    assert eventually_ready(client)


def test_a_result_is_reused_within_its_ttl(db, seeded, monkeypatch):
    service = service_with(db)
    client = TestClient(create_app(service, VERIFY))
    assert eventually_ready(client)
    service.readiness.ttl = 60
    service.readiness._check = None  # a fresh period starts with the next call
    real, calls = service.db.embed_models, []
    monkeypatch.setattr(service.db, "embed_models", lambda timeout: calls.append(1) or real(timeout=timeout))
    for _ in range(5):
        assert client.get("/ready").status_code == 200
    assert len(calls) == 1


def test_the_mcp_server_has_liveness_and_readiness_without_a_token(db, seeded):
    client = TestClient(build(service_with(db), VERIFY).streamable_http_app())
    assert client.get("/health").json() == {"status": "ok"}
    assert (client.get("/ready").status_code, client.get("/ready").json()) == (200, {"status": "ready"})


# ---- a database that stops answering -------------------------------------------------------------------------------


def through(relay, role: str) -> str:
    """The role's DSN, pointed at the relay."""
    dsn = settings().dsn(role)
    return re.sub(r"port=\S+", f"port={relay.port}", re.sub(r"host=\S+", "host=127.0.0.1", dsn))


@pytest.fixture()
def served_through_a_relay(seeded):
    """The real API, under uvicorn on a local port, reaching the database only through a relay."""
    import threading

    import uvicorn

    from casewarden.db import Database

    host, port = re.search(r"host=(\S+)", settings().dsn("cw_app")), re.search(r"port=(\S+)", settings().dsn("cw_app"))
    assert host and port
    relay = Relay(host.group(1), int(port.group(1)))
    db = Database(through(relay, "cw_app"))
    service = Service(db, FakeModel(), HashEmbedder(), postgres_checkpointer(through(relay, "cw_checkpoint")))
    service.readiness.ttl = 0.2
    server = uvicorn.Server(uvicorn.Config(create_app(service, VERIFY), port=0, log_level="warning"))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    while not server.started:
        time.sleep(0.02)
    url = f"http://127.0.0.1:{server.servers[0].sockets[0].getsockname()[1]}"
    yield url, relay, service
    relay.thaw()
    server.should_exit = True
    thread.join(5)
    relay.close()


def test_a_frozen_database_is_not_ready_within_the_bound_and_liveness_stays_quick(served_through_a_relay):
    url, relay, service = served_through_a_relay
    bound = service.readiness.bound
    with httpx.Client(base_url=url, timeout=10) as http:
        assert wait_until(lambda: http.get("/ready").status_code == 200)
        relay.freeze()
        time.sleep(0.3)  # past the last result's ttl
        started = time.monotonic()
        r = http.get("/ready")
        assert r.status_code == 503 and r.json()["code"] in ("database", "checkpointer")
        assert time.monotonic() - started <= bound + 0.5

        def ready_call(_: int) -> float:
            t = time.monotonic()
            with httpx.Client(base_url=url, timeout=10) as c:
                assert c.get("/ready").status_code == 503
            return time.monotonic() - t

        with ThreadPoolExecutor(60) as pool:
            ready = pool.map(ready_call, range(60))
            time.sleep(0.2)
            health_started = time.monotonic()
            assert http.get("/health").status_code == 200
            health = time.monotonic() - health_started
            slowest = max(ready)
        assert health < 0.5, health
        assert slowest <= bound + 1.0, slowest

        relay.thaw()
        assert wait_until(lambda: http.get("/ready").status_code == 200, within=15)


def wait_until(condition, within: float = 10.0) -> bool:
    end = time.monotonic() + within
    while time.monotonic() < end:
        if condition():
            return True
        time.sleep(0.1)
    return False
