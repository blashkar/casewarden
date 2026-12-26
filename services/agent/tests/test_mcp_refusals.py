"""What an MCP client receives when a call is refused, over the streamable HTTP transport: a tool error whose text
begins with its code. The SDK passes a tool error's text on and replaces any other error's with a bare message, so
these tests read the text the client gets, not the exception behind it."""

from __future__ import annotations

import json

import pytest
from agent_keys import SIGNING, VERIFY
from conftest import LONG_WINDOW
from fastapi.testclient import TestClient

from casewarden.checkpoints import postgres_checkpointer
from casewarden.config import settings
from casewarden.embed import HashEmbedder
from casewarden.mcp_server import build
from casewarden.models import FakeModel
from casewarden.service import RateLimit, Service
from casewarden.tokens import sign

pytestmark = pytest.mark.db
URL = "http://127.0.0.1:8200"  # the server's own address: it refuses other Host headers
SEARCH = {"query": "overdraft fee", "as_of": "2026-05-01"}
ASK = {"question": "What is the overdraft fee?", "as_of": "2026-05-01"}
UNKNOWN = "00000000-0000-4000-8000-00000000dead"


class McpClient:
    """A client session over HTTP: initialize, then tools/call, reading the JSON-RPC result from the event stream."""

    def __init__(self, service: Service, user_id: str):
        self.http = TestClient(build(service, VERIFY, URL).streamable_http_app(), base_url=URL)
        self.http.__enter__()
        token = sign(user_id, SIGNING)
        self.headers = {"Accept": "application/json, text/event-stream", "Authorization": f"Bearer {token}"}
        hello = {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "test", "version": "1"}}
        r = self.post({"jsonrpc": "2.0", "id": 0, "method": "initialize", "params": hello})
        self.headers["mcp-session-id"] = r.headers["mcp-session-id"]
        self.post({"jsonrpc": "2.0", "method": "notifications/initialized"})

    def post(self, body):
        r = self.http.post("/mcp", json=body, headers=self.headers)
        assert r.status_code in (200, 202), r.text
        return r

    def call(self, tool: str, arguments: dict) -> tuple[bool, str]:
        """(refused, the text the client receives)."""
        params = {"name": tool, "arguments": arguments}
        r = self.post({"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": params})
        data = next(json.loads(line[5:]) for line in r.text.splitlines() if line.startswith("data:"))
        result = data["result"]
        return bool(result.get("isError")), " ".join(c.get("text", "") for c in result["content"])

    def close(self):
        self.http.__exit__(None, None, None)


@pytest.fixture()
def client(db, fresh, users):
    clients: list[McpClient] = []

    def open_as(user_id: str, calls: int = 1000) -> McpClient:
        checkpointer = postgres_checkpointer(settings().dsn("cw_checkpoint"))
        service = Service(db, FakeModel(), HashEmbedder(), checkpointer, rate_limit=RateLimit(calls, LONG_WINDOW))
        c = McpClient(service, user_id)
        clients.append(c)
        return c

    yield open_as
    for c in clients:
        c.close()


@pytest.mark.parametrize(("tool", "args"), [("search_policies", SEARCH), ("ask_policy_question", ASK)])
def test_a_rate_limited_call_says_when_to_retry(client, users, tool, args):
    c = client(users["sam"], calls=1)
    assert c.call(tool, args)[0] is False
    refused, text = c.call(tool, args)
    assert refused and "rate_limited: retry after " in text and text.rstrip().endswith("seconds")


@pytest.mark.parametrize(("tool", "args"), [("search_policies", SEARCH), ("ask_policy_question", ASK)])
@pytest.mark.parametrize("as_of", ["1999-12-31", "9999-12-31"])
def test_an_as_of_out_of_range_is_invalid_input_naming_the_field(client, users, tool, args, as_of):
    refused, text = client(users["sam"]).call(tool, args | {"as_of": as_of})
    assert refused and "invalid_input: as_of must be between 2000-01-01 and one year from today" in text


@pytest.mark.parametrize(("tool", "args"), [("search_policies", SEARCH), ("ask_policy_question", ASK)])
def test_a_token_for_an_unknown_user_is_refused_by_code(client, tool, args):
    refused, text = client(UNKNOWN).call(tool, args)
    assert refused and "unknown_user:" in text


@pytest.mark.parametrize(("tool", "field"), [("search_policies", "query"), ("ask_policy_question", "question")])
def test_text_outside_the_limits_is_invalid_input_over_http(client, users, tool, field):
    args = (SEARCH if tool == "search_policies" else ASK) | {field: "  "}
    refused, text = client(users["sam"]).call(tool, args)
    assert refused and f"invalid_input: {field} must be" in text


@pytest.mark.parametrize(("tool", "args"), [("search_policies", SEARCH), ("ask_policy_question", ASK)])
def test_an_accepted_call_is_not_an_error(client, users, tool, args):
    assert client(users["sam"]).call(tool, args)[0] is False
