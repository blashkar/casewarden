"""One set of input limits for every interface: the API and the MCP tools accept and refuse the same questions and
search queries, and a refused MCP call costs nothing: no rate-limit count, no question slot, no write."""

from __future__ import annotations

import json
import warnings

import pytest
from agent_keys import VERIFY
from conftest import LONG_WINDOW
from fastapi.testclient import TestClient
from test_api import auth
from test_mcp import call_as

from casewarden.api import create_app
from casewarden.checkpoints import postgres_checkpointer
from casewarden.config import settings
from casewarden.embed import HashEmbedder
from casewarden.limits import QUESTION_MAX, QUESTION_MIN, InvalidInput
from casewarden.mcp_server import build
from casewarden.models import FakeModel
from casewarden.service import RateLimit, Service

pytestmark = pytest.mark.db
AS_OF = "2026-05-01"
LENGTHS = [QUESTION_MIN - 1, QUESTION_MIN, QUESTION_MAX, QUESTION_MAX + 1, 400_000]


def text(n: int) -> str:
    return ("fee " * n)[:n]


# Text of an acceptable length that is still refused, and text that is accepted although it has spaces around it.
SPECIAL = {
    "nul": ("What is the fee\x00?", False),
    "lone surrogate": ("What is the fee\ud800?", False),
    "only spaces": ("     ", False),
    "two characters in spaces": ("   ab   ", False),
    "three characters in spaces": ("   fee   ", True),
}
CASES = [(text(n), QUESTION_MIN <= n <= QUESTION_MAX) for n in LENGTHS] + list(SPECIAL.values())
IDS = [f"{n} characters" for n in LENGTHS] + list(SPECIAL)


def service(db, calls: int = 1000) -> Service:
    checkpointer = postgres_checkpointer(settings().dsn("cw_checkpoint"))
    return Service(db, FakeModel(), HashEmbedder(), checkpointer, rate_limit=RateLimit(calls, LONG_WINDOW))


def mcp_accepts(server, user, tool, args) -> bool:
    try:
        call_as(server, user, tool, args)
    except Exception as e:  # the SDK wraps the tool's own error
        assert isinstance(e.__cause__ and e.__cause__.__cause__, InvalidInput), e
        assert str(e.__cause__).startswith("invalid_input: ")
        return False
    return True


@pytest.mark.parametrize(("question", "acceptable"), CASES, ids=IDS)
def test_the_api_and_mcp_agree_on_a_question(db, fresh, users, question, acceptable):
    s = service(db)
    # Sent as JSON text with \u escapes, as a client would send a surrogate; the 422 body must still encode.
    body = json.dumps({"question": question, "as_of": AS_OF})
    api = TestClient(create_app(s, VERIFY)).post(
        "/questions", content=body, headers=auth(users["sam"]) | {"Content-Type": "application/json"}
    )
    assert api.status_code in (200, 422), api.status_code
    if api.status_code == 422:
        assert question not in api.text and "input" not in api.json()["detail"][0]  # the text is never echoed
    args = {"question": question, "as_of": AS_OF}
    over_mcp = mcp_accepts(build(s, VERIFY), users["sam"], "ask_policy_question", args)
    assert (api.status_code == 200) == over_mcp == acceptable


@pytest.mark.parametrize(("query", "acceptable"), CASES, ids=IDS)
def test_a_search_query_has_the_same_limits(db, fresh, users, query, acceptable):
    server = build(service(db), VERIFY)
    assert mcp_accepts(server, users["sam"], "search_policies", {"query": query, "as_of": AS_OF}) == acceptable


STORED = "SELECT (SELECT count(*) FROM app.questions) + (SELECT count(*) FROM app.audit) AS n"


def stored(admin) -> int:
    admin.commit()
    return admin.execute(STORED).fetchone()["n"]


@pytest.mark.parametrize("refused", [text(400_000), SPECIAL["nul"][0], SPECIAL["only spaces"][0]])
@pytest.mark.parametrize(("tool", "field"), [("ask_policy_question", "question"), ("search_policies", "query")])
def test_a_refused_mcp_call_counts_against_nothing_and_writes_nothing(db, fresh, users, admin, tool, field, refused):
    s = service(db, calls=1)  # one call in the window
    server = build(s, VERIFY)
    before = stored(admin)
    assert not mcp_accepts(server, users["sam"], tool, {field: refused, "as_of": AS_OF})
    assert stored(admin) == before
    # The one call in the window is still there for a valid request.
    assert mcp_accepts(server, users["sam"], tool, {field: "What is the overdraft fee?", "as_of": AS_OF})


def test_the_mcp_server_raises_no_deprecation_warning_about_token_resources(db):
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        build(service(db), VERIFY)
    assert not [w for w in caught if "validate_token_resource" in str(w.message)]
