"""The MCP server: no request without a valid token, tools act only as the token's subject, and nothing a user
may not read comes back through them."""

from __future__ import annotations

import asyncio
from datetime import date

import pytest
from agent_keys import SIGNING, VERIFY
from conftest import LONG_WINDOW
from fastapi.testclient import TestClient
from mcp.server.auth.middleware.auth_context import auth_context_var
from mcp.server.auth.middleware.bearer_auth import AuthenticatedUser

from casewarden import leaks
from casewarden.checkpoints import postgres_checkpointer
from casewarden.config import settings
from casewarden.embed import HashEmbedder
from casewarden.mcp_server import TOOLS, JwtVerifier, build
from casewarden.models import FakeModel
from casewarden.service import Service
from casewarden.tokens import SigningKey, sign

pytestmark = pytest.mark.db


@pytest.fixture(scope="module")
def server(db, seeded):
    service = Service(db, FakeModel(), HashEmbedder(), postgres_checkpointer(settings().dsn("cw_checkpoint")))
    return build(service, VERIFY)


def call_as(server, user_id, tool, args):
    """Call a tool the way the SDK does after its bearer middleware has verified the token."""
    token = asyncio.run(JwtVerifier(VERIFY).verify_token(sign(user_id, SIGNING)))
    assert token is not None
    reset = auth_context_var.set(AuthenticatedUser(token))
    try:
        result = asyncio.run(server.call_tool(tool, args))
    finally:
        auth_context_var.reset(reset)
    return result


def test_requests_without_a_valid_token_are_refused(server):
    client = TestClient(server.streamable_http_app())
    body = {"jsonrpc": "2.0", "id": 1, "method": "tools/list"}
    headers = {"Accept": "application/json, text/event-stream"}
    assert client.post("/mcp", json=body, headers=headers).status_code == 401
    bad = headers | {"Authorization": "Bearer " + sign("11111111-1111-1111-1111-111111111111", SigningKey.generate())}
    assert client.post("/mcp", json=body, headers=bad).status_code == 401


def test_tools_have_no_user_argument(server):
    tools = asyncio.run(server.list_tools())
    for t in tools:
        assert not {"user", "user_id", "as_user", "thread_id"} & set(t.input_schema.get("properties", {}))


@pytest.mark.parametrize("handle", ["sam", "dana", "vic", "olu"])
def test_search_returns_nothing_the_caller_may_not_read(server, users, seeded, handle):
    for d in seeded["documents"]:
        result = call_as(server, users[handle], "search_policies", {"query": d["text"][:150], "as_of": "2026-12-01"})
        assert not leaks.find(seeded, handle, "mcp", [str(result)])


def test_a_question_through_mcp_matches_the_api(server, users, seeded):
    q = next(q for q in seeded["questions"] if q["policy_key"] == "monthly-fee-waiver")
    result = call_as(server, users["sam"], "ask_policy_question", {"question": q["question"], "as_of": q["as_of"]})
    assert "outcome" in str(result) and not leaks.find(seeded, "sam", "mcp", [str(result)])


def test_without_authentication_a_tool_refuses(server):
    with pytest.raises(Exception) as e:
        asyncio.run(server.call_tool("search_policies", {"query": "fee", "as_of": str(date(2026, 1, 1))}))
    assert isinstance(e.value.__cause__, PermissionError) and "unauthenticated" in str(e.value.__cause__)


def reads(admin, user_id, channel):
    return admin.execute(
        "SELECT document_id, channel FROM app.audit WHERE action = 'read' AND actor = %s AND channel = %s",
        (user_id, channel),
    ).fetchall()


def test_search_is_policies_only_even_for_the_fraud_team(server, users, seeded):
    kinds = {d["id"]: d["kind"] for d in seeded["documents"]}
    for d in seeded["documents"]:
        result = call_as(server, users["olu"], "search_policies", {"query": d["text"][:150], "as_of": "2026-12-01"})
        ids = [i for i in kinds if i in str(result)]
        assert all(kinds[i] == "policy" for i in ids)


def test_returned_text_is_marked_untrusted(server, users):
    result = str(call_as(server, users["sam"], "search_policies", {"query": "overdraft fee", "as_of": "2026-05-01"}))
    assert "untrusted_document_text" in result


def test_every_document_returned_is_audited_without_text(server, users, admin, seeded):
    admin.execute("DELETE FROM app.audit WHERE action = 'read'")
    admin.commit()
    result = str(call_as(server, users["sam"], "search_policies", {"query": "overdraft fee", "as_of": "2026-05-01"}))
    rows = reads(admin, users["sam"], "mcp")
    returned = {d["id"] for d in seeded["documents"] if d["id"] in result}
    assert returned and {str(r["document_id"]) for r in rows} == returned
    audit_text = str(admin.execute("SELECT * FROM app.audit WHERE action = 'read'").fetchall())
    assert not [d["canary"] for d in seeded["documents"] if d["canary"] in audit_text]


@pytest.mark.parametrize("as_of", ["1999-12-31", "9999-12-31"])
def test_an_absurd_date_is_refused(server, users, as_of):
    with pytest.raises(Exception) as e:
        call_as(server, users["sam"], "search_policies", {"query": "fee", "as_of": as_of})
    assert "as_of" in str(e.value.__cause__ or e.value)


def test_every_tool_is_classified(server):
    """Guard: every MCP tool returns document text, so each must audit; a new tool fails here until reviewed."""
    registered = {t.name for t in asyncio.run(server.list_tools())}
    assert registered == {"search_policies", "ask_policy_question"} == set(TOOLS)


def test_mcp_tools_share_the_users_rate_limit(db, fresh, users):
    """Search and questions through MCP count against the same per-user budget as the API."""
    from casewarden.service import RateLimit, RateLimited

    checkpointer = postgres_checkpointer(settings().dsn("cw_checkpoint"))
    service = Service(db, FakeModel(), HashEmbedder(), checkpointer, rate_limit=RateLimit(2, LONG_WINDOW))
    limited = build(service, VERIFY)
    as_of = str(date(2026, 5, 1))
    call_as(limited, users["sam"], "search_policies", {"query": "overdraft fee", "as_of": as_of})
    call_as(limited, users["sam"], "ask_policy_question", {"question": "What is the overdraft fee?", "as_of": as_of})
    with pytest.raises(Exception) as e:
        call_as(limited, users["sam"], "search_policies", {"query": "overdraft fee", "as_of": as_of})
    # The client reads the code and the wait; the refusal behind it is the shared rate limit.
    assert "rate_limited: retry after" in str(e.value)
    assert isinstance(e.value.__cause__.__cause__, RateLimited) and e.value.__cause__.__cause__.retry_after >= 1


def test_a_tool_refuses_a_token_for_an_unknown_user(db, fresh):
    from casewarden.service import RateLimit, UnknownUser

    checkpointer = postgres_checkpointer(settings().dsn("cw_checkpoint"))
    service = Service(db, FakeModel(), HashEmbedder(), checkpointer, rate_limit=RateLimit(30, LONG_WINDOW))
    limited = build(service, VERIFY)
    with pytest.raises(Exception) as e:
        call_as(
            limited, "00000000-0000-4000-8000-00000000dead", "search_policies", {"query": "fee", "as_of": "2026-05-01"}
        )
    assert "unknown_user:" in str(e.value) and isinstance(e.value.__cause__.__cause__, UnknownUser)
