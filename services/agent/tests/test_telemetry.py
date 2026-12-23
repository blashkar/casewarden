"""Tracing: spans for every HTTP request, workflow node and model call, and never any content in them."""

from __future__ import annotations

import json
import re
import time

import pytest
from agent_keys import SIGNING, VERIFY
from fastapi.testclient import TestClient
from opentelemetry.trace import StatusCode

from casewarden.api import create_app
from casewarden.checkpoints import postgres_checkpointer
from casewarden.config import settings
from casewarden.embed import HashEmbedder
from casewarden.models import FakeModel
from casewarden.service import Service
from casewarden.tokens import sign

pytestmark = pytest.mark.db


def test_flows_are_traced_and_spans_carry_no_text(spans, db, fresh, users):
    spans.clear()
    client = TestClient(
        create_app(
            Service(db, FakeModel(), HashEmbedder(), postgres_checkpointer(settings().dsn("cw_checkpoint"))), VERIFY
        )
    )

    def h(handle):
        return {"Authorization": f"Bearer {sign(users[handle], SIGNING)}"}

    q = next(q for q in fresh["questions"] if q["policy_key"] == "transfer-scam-reimbursement")
    for mode in ("pipeline", "agent"):
        client.post(
            "/questions", json={"question": q["question"], "as_of": q["as_of"], "mode": mode}, headers=h("priya")
        )
    case = next(c for c in fresh["cases"] if c["customer_id"] == users["maria"])
    run = client.post("/complaints", json={"case_id": case["id"]}, headers=h("sam")).json()
    client.post(
        f"/runs/{run['run_id']}/facts",
        json={"complaint_type": "transfer_scam", "event_date": "2026-09-12"},
        headers=h("sam"),
    )
    draft = client.get(f"/runs/{run['run_id']}/draft", headers=h("sam")).json()
    client.post(f"/runs/{run['run_id']}/decision", json={"decision": "approve"}, headers=h("priya"))

    finished = spans.get_finished_spans()
    names = {s.name for s in finished}
    assert {
        "http.request",
        "node.retrieve",
        "node.answer",
        "node.verify",
        "node.draft",
        "node.enqueue",
        "model.answer",
        "model.agent_step",
        "model.plan_letter",
        "model.extract_facts",
    } <= names
    routes = {s.attributes.get("http.route") for s in finished if s.name == "http.request"}
    # Route templates only: no raw run id ever appears in a route attribute.
    assert "/runs/{run_id}/decision" in routes
    assert not [r for r in routes if r and re.search(r"[0-9a-f]{8}-[0-9a-f]{4}", str(r))]

    everything = dump(finished)
    texts = [q["question"], case["complaint"]["body"], draft["body"], q["answer"]]
    texts += [d["canary"] for d in fresh["documents"]]
    assert [t[:40] for t in texts if t in everything] == []


def dump(finished) -> str:
    """Every attribute, event and event attribute, and the status description, of every span."""
    return json.dumps(
        [
            {
                "name": s.name,
                "attributes": dict(s.attributes or {}),
                "status": s.status.description,
                "events": [{"name": e.name, "attributes": dict(e.attributes or {})} for e in s.events],
            }
            for s in finished
        ],
        default=str,
    )


@pytest.mark.parametrize("error", [ValueError, KeyError, RuntimeError])
def test_exception_text_never_reaches_a_span(spans, seeded, error):
    from casewarden.models import ModelCall
    from casewarden.telemetry import traced_node

    canary = seeded["documents"][0]["canary"]

    def leaky(state, runtime):
        raise error(f"text from a document: {canary}")

    spans.clear()
    with pytest.raises(error):
        traced_node("draft", "model_cited", leaky)({"run_id": "r"}, None)
    with pytest.raises(error):
        ModelCall("m")("answer", lambda: leaky({}, None))
    assert len(spans.get_finished_spans()) == 2
    assert canary not in dump(spans.get_finished_spans())


def test_a_failing_node_marks_its_span(spans):
    from opentelemetry.trace import StatusCode

    from casewarden.telemetry import traced_node

    def boom(state, runtime):
        raise KeyError("x")

    spans.clear()
    with pytest.raises(KeyError):
        traced_node("draft", "model_cited", boom)({"run_id": "r"}, None)
    (span,) = spans.get_finished_spans()
    assert span.name == "node.draft" and span.status.status_code == StatusCode.ERROR


# ---- the caller's trace (W3C traceparent) --------------------------------------------------------------------------

TRACE_ID, PARENT_ID = "4bf92f3577b34da6a3ce929d0e0e4736", "00f067aa0ba902b7"


def traceparent(flags: str = "01") -> str:
    return f"00-{TRACE_ID}-{PARENT_ID}-{flags}"


def checkpointer():
    return postgres_checkpointer(settings().dsn("cw_checkpoint"))


def background_client(db) -> TestClient:
    """A service that runs steps on its worker pool, as deployed, so a step's spans come from another thread."""
    return TestClient(create_app(Service(db, FakeModel(), HashEmbedder(), checkpointer(), step_workers=2), VERIFY))


def as_user(user_id: str, **headers: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {sign(user_id, SIGNING)}", **headers}


def settled(client, run_id: str, user_id: str) -> None:
    end = time.monotonic() + 10
    while client.get(f"/runs/{run_id}", headers=as_user(user_id)).json()["in_progress"]:
        assert time.monotonic() < end, "the step did not finish"
        time.sleep(0.05)


@pytest.mark.parametrize("flags", ["01", "00"], ids=["sampled", "not-sampled"])
def test_a_request_and_its_background_step_join_the_callers_trace(spans, db, fresh, users, flags):
    """The web server's span is the parent of the API request, and the step the request starts on a worker thread
    (its node and model spans) is in the same trace. The caller's sampled flag changes nothing: all is recorded."""
    client = background_client(db)
    case = next(c for c in fresh["cases"] if c["customer_id"] == users["maria"])
    spans.clear()
    headers = as_user(users["sam"], traceparent=traceparent(flags), tracestate="web=1")
    run = client.post("/complaints", json={"case_id": case["id"]}, headers=headers).json()
    settled(client, run["run_id"], users["sam"])

    finished = spans.get_finished_spans()
    request = next(s for s in finished if s.name == "http.request" and s.attributes["http.route"] == "/complaints")
    assert request.context.trace_id == int(TRACE_ID, 16) and request.context.trace_flags.sampled
    assert request.parent is not None and request.parent.span_id == int(PARENT_ID, 16) and request.parent.is_remote
    step = [s for s in finished if s.attributes.get("casewarden.run_id") == run["run_id"]]
    assert {"node.classify", "node.confirm_facts"} <= {s.name for s in step}, {s.name for s in step}
    assert {s.context.trace_id for s in step} == {int(TRACE_ID, 16)}
    models = [s for s in finished if s.name == "model.extract_facts"]
    assert models and {s.context.trace_id for s in models} == {int(TRACE_ID, 16)}


@pytest.mark.parametrize(
    "header",
    [
        "",
        "not-a-traceparent",
        f"00-{'0' * 32}-{PARENT_ID}-01",  # an all-zero trace id is invalid
        f"00-{TRACE_ID}-{'0' * 16}-01",  # so is an all-zero parent id
        f"ff-{TRACE_ID}-{PARENT_ID}-01",  # version ff is forbidden
        f"00-{TRACE_ID.upper()}-{PARENT_ID}-01",  # upper-case hex is not W3C
        f"00-{TRACE_ID}-{PARENT_ID}-01-extra",  # version 00 has exactly four fields
        "00-" + "a" * 5000,
    ],
)
def test_a_malformed_traceparent_is_ignored_and_never_an_error(spans, db, users, header):
    client = TestClient(create_app(Service(db, FakeModel(), HashEmbedder(), checkpointer()), VERIFY))
    spans.clear()
    r = client.get("/me", headers=as_user(users["sam"], traceparent=header, tracestate="=,%%%," * 40))
    assert r.status_code == 200
    request = next(s for s in spans.get_finished_spans() if s.name == "http.request")
    assert request.parent is None and request.context.trace_id != int(TRACE_ID, 16)


def test_baggage_from_a_caller_never_reaches_a_span(spans, db, users):
    """Only trace context is read; baggage, which could carry anything, is ignored."""
    client = TestClient(create_app(Service(db, FakeModel(), HashEmbedder(), checkpointer()), VERIFY))
    spans.clear()
    carried = "question=what-is-my-balance"
    r = client.get("/me", headers=as_user(users["sam"], traceparent=traceparent(), baggage=carried))
    assert r.status_code == 200 and "what-is-my-balance" not in dump(spans.get_finished_spans())


def test_a_request_has_one_span_and_it_is_casewardens(spans, db, users):
    """The framework adds no spans of its own (raw paths, queries, baggage, exception messages): the request span is
    the one that records the route template only."""
    client = TestClient(create_app(Service(db, FakeModel(), HashEmbedder(), checkpointer()), VERIFY))
    spans.clear()
    client.get("/me?x=1", headers=as_user(users["sam"]))
    assert [s.name for s in spans.get_finished_spans()] == ["http.request"]


# ---- spans from libraries (the MCP SDK and any other) ---------------------------------------------------------------

CANARY = "CANARY-the-customer-wrote-this"


def test_an_mcp_failure_leaves_no_text_in_an_exported_span(spans, raw_spans):
    """The MCP SDK traces every request: a failure's message goes in its status, and a tool name a client chose
    goes in the span's name and attributes. Exported, neither is there; the method and the error code are."""
    import asyncio

    from mcp import Client
    from mcp.server.mcpserver import MCPServer
    from mcp.shared.exceptions import MCPError

    server = MCPServer(name="failing-tools")

    @server.tool()
    def fails(note: str) -> str:
        raise MCPError(-32000, f"{CANARY}: {note}")

    @server.tool()
    def breaks(note: str) -> str:
        raise RuntimeError(f"{CANARY}: {note}")

    async def calls():
        async with Client(server) as client:
            for tool in ("fails", "breaks", f"no-such-tool-{CANARY}"):
                try:
                    await client.call_tool(tool, {"note": CANARY})
                except MCPError:
                    pass

    spans.clear()
    raw_spans.clear()
    asyncio.run(calls())

    exported = spans.get_finished_spans()
    assert CANARY in dump(raw_spans.get_finished_spans())  # control: without the wrapper, the text is there
    assert CANARY not in dump(exported)
    tool_calls = [s for s in exported if s.attributes.get("mcp.method.name") == "tools/call"]
    assert len(tool_calls) == 3 and all(s.status.status_code == StatusCode.ERROR for s in tool_calls)
    assert {s.name for s in tool_calls} == {"tools/call other"}
    assert {s.attributes.get("error.type") for s in tool_calls} >= {"-32000", "tool_error"}


def test_any_librarys_span_keeps_its_codes_and_loses_its_text(spans, raw_spans):
    from opentelemetry import trace

    spans.clear()
    raw_spans.clear()
    with trace.get_tracer("some.http.library").start_as_current_span(
        f"GET /search?q={CANARY}", record_exception=False, set_status_on_exception=False
    ) as span:
        span.set_attributes(
            {"url.full": f"http://x/search?q={CANARY}", "db.statement": CANARY, "http.response.status_code": 500}
        )
        span.set_attribute("error.type", "ValueError")
        span.record_exception(ValueError(CANARY))
        span.set_status(StatusCode.ERROR, CANARY)

    assert CANARY in dump(raw_spans.get_finished_spans())
    (out,) = spans.get_finished_spans()
    assert CANARY not in dump([out])
    assert out.name == "some.http.library" and not out.events and out.status.description is None
    assert dict(out.attributes) == {"http.response.status_code": 500, "error.type": "ValueError"}
    assert out.status.status_code == StatusCode.ERROR and out.context.trace_id == span.get_span_context().trace_id


def test_libraries_read_trace_context_without_baggage():
    """The process-wide propagator is W3C trace context only, so the MCP SDK, which extracts a request's `_meta`
    through it, links a span to a caller's trace and never reads baggage."""
    from mcp.shared._otel import extract_trace_context
    from opentelemetry import baggage, propagate

    assert propagate.get_global_textmap().fields == {"traceparent", "tracestate"}
    context = extract_trace_context({"traceparent": traceparent(), "baggage": f"note={CANARY}"})
    assert context is not None and baggage.get_all(context) == {}


def test_a_librarys_span_links_keep_their_target_and_lose_their_text(spans, raw_spans):
    from opentelemetry import trace
    from opentelemetry.trace import Link

    linked = trace.get_tracer("some.queue.library").start_span("produce")
    linked.end()
    spans.clear()
    raw_spans.clear()
    attributes = {"messaging.message.body": CANARY, "error.type": "TimeoutError"}
    with trace.get_tracer("some.queue.library").start_as_current_span(
        "consume", links=[Link(linked.get_span_context(), attributes)]
    ):
        pass

    assert CANARY in str([dict(link.attributes) for s in raw_spans.get_finished_spans() for link in s.links])
    (out,) = spans.get_finished_spans()
    (link,) = out.links
    assert link.context == linked.get_span_context()
    assert dict(link.attributes) == {"error.type": "TimeoutError"}
