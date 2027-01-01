"""The Host and Origin headers the MCP server accepts, whatever address it binds to. Each request carries a valid
token, so only these headers decide. The app is the one main() serves."""

from __future__ import annotations

import json

import pytest
from agent_keys import SIGNING
from fastapi.testclient import TestClient

from casewarden import api, mcp_server, telemetry
from casewarden.tokens import sign

USER = "11111111-1111-4111-8111-111111111111"
INITIALIZE = {
    "jsonrpc": "2.0",
    "id": 0,
    "method": "initialize",
    "params": {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "test", "version": "1"}},
}


class Ready:
    async def failure(self):
        return None


class NoTools:
    """The service behind the server: these requests call no tool, so only readiness is ever asked for."""

    readiness = Ready()


@pytest.fixture(params=["127.0.0.1", "0.0.0.0"])  # noqa: S104 - the container's bind address
def client(request, monkeypatch):
    import uvicorn

    served = {}
    for name in ("CW_AGENT_SIGNING_KEY", "CW_AGENT_SIGNING_KEY_FILE", "CW_AGENT_VERIFY_KEYS_FILE"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("CW_AGENT_VERIFY_KEYS", json.dumps({"keys": [SIGNING.public_jwk()]}))
    monkeypatch.setattr(api, "build_service", lambda **_: NoTools())
    monkeypatch.setattr(telemetry, "setup", lambda name: None)
    monkeypatch.setattr(uvicorn, "run", lambda app, **kwargs: served.update(kwargs, app=app))
    mcp_server.main(["--host", request.param, "--port", "8200"])
    assert (served["host"], served["port"]) == (request.param, 8200)
    with TestClient(served["app"], base_url="http://127.0.0.1:8200") as c:
        yield c


def initialize(client, **headers):
    token = {"Authorization": f"Bearer {sign(USER, SIGNING)}", "Accept": "application/json, text/event-stream"}
    return client.post("/mcp", json=INITIALIZE, headers=token | headers)


@pytest.mark.parametrize("host", ["127.0.0.1:8200", "localhost:8200", "[::1]:8200"])
def test_a_loopback_host_passes_with_its_own_origin_or_none(client, host):
    assert initialize(client, Host=host).status_code == 200
    assert initialize(client, Host=host, Origin=f"http://{host}").status_code == 200


@pytest.mark.parametrize(
    "host", ["attacker.example:8200", "127.0.0.1:9999", "127.0.0.1.attacker.example:8200", "mcp:8200"]
)
def test_a_foreign_host_is_refused(client, host):
    assert initialize(client, Host=host).status_code == 421


@pytest.mark.parametrize(
    "origin", ["http://attacker.example", "http://localhost:3000", "https://127.0.0.1:8200", "null"]
)
def test_a_foreign_origin_is_refused(client, origin):
    assert initialize(client, Origin=origin).status_code == 403


def test_the_health_checks_need_no_token(client):
    assert client.get("/health").status_code == 200
    assert client.get("/ready").json() == {"status": "ready"}
