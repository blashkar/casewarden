"""Tracing: spans for every HTTP request, workflow node and model call, and never any content in them."""

from __future__ import annotations

import json
import re

import pytest
from fastapi.testclient import TestClient

from casewarden.api import create_app, mint_token
from casewarden.checkpoints import postgres_checkpointer
from casewarden.config import settings
from casewarden.embed import HashEmbedder
from casewarden.models import FakeModel
from casewarden.service import Service

pytestmark = pytest.mark.db
SECRET = "telemetry-test-secret-" + "t" * 40


def test_flows_are_traced_and_spans_carry_no_text(spans, db, fresh, users):
    spans.clear()
    client = TestClient(
        create_app(
            Service(db, FakeModel(), HashEmbedder(), postgres_checkpointer(settings().dsn("cw_checkpoint"))), SECRET
        )
    )

    def h(handle):
        return {"Authorization": f"Bearer {mint_token(users[handle], SECRET)}"}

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
