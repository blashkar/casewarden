"""I3: checkpoints hold ids, enums and dates only. Run every workflow, dump every table LangGraph writes
(checkpoints, blobs, pending writes), decode them, and look for any document canary, question, complaint or
letter text. The positive control puts text into state and must be caught."""

from __future__ import annotations

from datetime import date

import psycopg
import pytest
from psycopg.rows import dict_row

from casewarden import leaks
from casewarden.checkpoints import postgres_checkpointer
from casewarden.config import settings
from casewarden.embed import HashEmbedder
from casewarden.models import FakeModel
from casewarden.service import Service

pytestmark = pytest.mark.db


def clear_checkpoints() -> None:
    with psycopg.connect(settings().dsn("cw_checkpoint"), autocommit=True) as conn:
        postgres_checkpointer(settings().dsn("cw_checkpoint"))  # make sure the tables exist
        for t in ("checkpoint_writes", "checkpoint_blobs", "checkpoints"):
            conn.execute(f"TRUNCATE lg.{t}")  # noqa: S608 - fixed names


@pytest.fixture(autouse=True)
def empty_checkpoints():
    """Each test starts and ends with no checkpoints, so the control's deliberate leak cannot linger."""
    clear_checkpoints()
    yield
    clear_checkpoints()


def dump_checkpoints() -> str:
    """Every row of every table in the checkpointer's schema, bytes decoded leniently, as one string."""
    out = []
    with psycopg.connect(settings().dsn("cw_checkpoint"), row_factory=dict_row) as conn:
        tables = [r["tablename"] for r in conn.execute("SELECT tablename FROM pg_tables WHERE schemaname = 'lg'")]
        assert {"checkpoints", "checkpoint_blobs", "checkpoint_writes"} <= set(tables)
        for t in tables:
            for row in conn.execute(f"SELECT * FROM lg.{t}"):  # noqa: S608 - names from the catalog
                for v in row.values():
                    out.append(v.decode("utf-8", "replace") if isinstance(v, bytes | memoryview) else str(v))
    return "\n".join(out)


def run_everything(service, users, world):
    q = next(q for q in world["questions"] if q["policy_key"] == "transfer-scam-reimbursement")
    texts = [q["question"]]
    for wf in ("policy_qa", "policy_qa_agent"):
        view = service.ask(users["priya"], q["question"], date.fromisoformat(q["as_of"]), wf)
        texts.append(service.answer_text(users["priya"], view.answer_id)["body"])
    case = next(c for c in world["cases"] if c["customer_id"] == users["maria"])
    view = service.start_complaint(users["sam"], case["id"])
    view = service.confirm_facts(users["sam"], view.run_id, "transfer_scam", date(2026, 9, 12))
    texts.append(service.draft_text(users["sam"], view.run_id)["body"])
    texts.append(case["complaint"]["body"])
    service.decide(users["priya"], view.run_id, "approve")
    return texts


def found_in(dump, texts, world):
    blob = leaks.normalise(dump)
    hits = [t[:40] for t in texts if len(leaks.normalise(t)) > 20 and leaks.normalise(t)[:60] in blob]
    hits += [d["canary"] for d in world["documents"] if leaks.normalise(d["canary"]) in blob]
    return hits


def test_checkpoints_hold_no_text(db, fresh, users):
    service = Service(db, FakeModel(), HashEmbedder(), postgres_checkpointer(settings().dsn("cw_checkpoint")))
    texts = run_everything(service, users, fresh)
    assert found_in(dump_checkpoints(), texts, fresh) == []


def test_control_text_in_state_is_caught(db, fresh, users, monkeypatch):
    from casewarden.graphs import nodes

    real = nodes.model_extract

    def leaky():
        inner = real()

        def node(state, runtime):
            out = inner(state, runtime)
            with runtime.context.db.as_user(runtime.context.user_id) as conn:
                body = conn.execute("SELECT body FROM app.complaints WHERE case_id = %s", (state["case_id"],))
                out["outcome"] = body.fetchone()["body"]  # text in state: what ADR-0003 forbids
            return out

        return node

    monkeypatch.setattr(nodes, "model_extract", leaky)
    service = Service(db, FakeModel(), HashEmbedder(), postgres_checkpointer(settings().dsn("cw_checkpoint")))
    case = next(c for c in fresh["cases"] if c["customer_id"] == users["maria"])
    service.start_complaint(users["sam"], case["id"])
    assert found_in(dump_checkpoints(), [case["complaint"]["body"]], fresh)


def test_the_checkpointer_cannot_read_app_and_the_app_cannot_read_checkpoints(seeded):
    with psycopg.connect(settings().dsn("cw_checkpoint")) as cp, pytest.raises(psycopg.errors.InsufficientPrivilege):
        cp.execute("SELECT 1 FROM app.chunks LIMIT 1")
    with psycopg.connect(settings().dsn("cw_app")) as app, pytest.raises(psycopg.errors.InsufficientPrivilege):
        app.execute("SELECT 1 FROM lg.checkpoints LIMIT 1")
