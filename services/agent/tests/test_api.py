"""The HTTP API: tokens, identity only from the token, runs invisible to those who cannot read them, and no
document text leaking through responses or error bodies."""

from __future__ import annotations

import time
from datetime import date

import jwt
import psycopg
import pytest
from agent_keys import SIGNING, VERIFY
from fastapi.testclient import TestClient

from casewarden import leaks
from casewarden.api import create_app
from casewarden.checkpoints import postgres_checkpointer
from casewarden.config import settings
from casewarden.embed import HashEmbedder
from casewarden.models import FakeModel
from casewarden.service import NotFound, RunBusy, RunStopped, Service
from casewarden.tokens import SigningKey, sign

pytestmark = pytest.mark.db


@pytest.fixture()
def client(db, fresh):
    service = Service(db, FakeModel(), HashEmbedder(), postgres_checkpointer(settings().dsn("cw_checkpoint")))
    return TestClient(create_app(service, VERIFY))


def auth(user_id, **kw):
    return {"Authorization": f"Bearer {sign(user_id, SIGNING, **kw)}"}


def forged(claims: dict, key, alg: str, **header) -> str:
    return jwt.encode(claims, key, alg, headers=header or None)


@pytest.mark.parametrize(
    "token",
    [
        None,
        "not-a-jwt",
        "hs256-with-a-shared-secret",
        "hs256-keyed-with-the-public-key",  # algorithm confusion: the public key used as an HMAC secret
        "none-alg",
        "another-signing-key",
        "unknown-kid",
        "no-kid",
        "web-audience",
        "audience-list-including-agent",
        "expired",
        "too-long",
        "not-a-uuid",
    ],
)
def test_bad_tokens_are_refused(client, users, token):
    """Only an EdDSA token signed by a key the service holds, by its key id, for the agent audience, current, at
    most 60 seconds long and naming a user id, is accepted; the algorithm is the verifier's, never the token's."""
    uid = users["priya"]
    now = int(time.time())
    claims = {"sub": uid, "aud": "agent", "iat": now, "exp": now + 30}
    public_x = SIGNING.public_jwk()["x"].encode()
    other = SigningKey.generate()
    tokens = {
        "hs256-with-a-shared-secret": forged(claims, "a-shared-secret-" + "y" * 40, "HS256", kid=SIGNING.kid),
        "hs256-keyed-with-the-public-key": forged(claims, public_x, "HS256", kid=SIGNING.kid),
        "none-alg": forged(claims, None, "none", kid=SIGNING.kid),
        "another-signing-key": sign(uid, other),
        "unknown-kid": forged(claims, SIGNING.private, "EdDSA", kid="not-a-key-we-hold"),
        "no-kid": forged(claims, SIGNING.private, "EdDSA"),
        "web-audience": forged(claims | {"aud": "web"}, SIGNING.private, "EdDSA", kid=SIGNING.kid),
        "audience-list-including-agent": forged(
            claims | {"aud": ["casewarden-web", "agent"]}, SIGNING.private, "EdDSA", kid=SIGNING.kid
        ),
        "expired": sign(uid, SIGNING, now=now - 120),
        "too-long": forged(claims | {"exp": now + 3600}, SIGNING.private, "EdDSA", kid=SIGNING.kid),
        "not-a-uuid": forged(claims | {"sub": "priya"}, SIGNING.private, "EdDSA", kid=SIGNING.kid),
    }
    token = tokens.get(token, token)
    headers = {} if token is None else {"Authorization": f"Bearer {token}"}
    assert client.get("/me", headers=headers).status_code == 401


def test_a_well_formed_token_is_accepted_as_the_control(client, users):
    assert client.get("/me", headers=auth(users["priya"])).status_code == 200


def test_me_is_the_token_subject(client, users):
    body = client.get("/me", headers=auth(users["sam"])).json()
    assert body["handle"] == "sam" and "officers" in body["groups"]


def test_the_complaint_flow_over_http(client, users, admin):
    cases = client.get("/cases", headers=auth(users["sam"])).json()
    maria = next(c for c in cases if c["opened_on"] == "2026-09-20")
    run = client.post("/complaints", json={"case_id": maria["id"]}, headers=auth(users["sam"])).json()
    assert run["waiting_for"] == "confirm_facts"
    facts = client.get(f"/runs/{run['run_id']}/facts", headers=auth(users["sam"])).json()
    assert facts["event_date"] == "2026-09-12"
    r = client.post(
        f"/runs/{run['run_id']}/facts",
        json={"complaint_type": "transfer_scam", "event_date": "2026-09-12"},
        headers=auth(users["sam"]),
    ).json()
    assert r["waiting_for"] == "approve"
    # The author cannot approve; the database's rule comes back, with no content.
    refused = client.post(f"/runs/{run['run_id']}/decision", json={"decision": "approve"}, headers=auth(users["sam"]))
    assert refused.status_code == 409 and refused.json()["rule"] == "the author may not approve their own draft"
    done = client.post(f"/runs/{run['run_id']}/decision", json={"decision": "approve"}, headers=auth(users["priya"]))
    assert done.json()["outcome"] == "queued"


def test_each_pause_accepts_only_its_own_action(client, users, admin):
    """A run waiting for facts refuses a decision, and one waiting for approval refuses new facts, before anything
    is written: the facts stay as confirmed and the run can still be approved."""
    cases = client.get("/cases", headers=auth(users["sam"])).json()
    maria = next(c for c in cases if c["opened_on"] == "2026-09-20")
    run = client.post("/complaints", json={"case_id": maria["id"]}, headers=auth(users["sam"])).json()
    early = client.post(f"/runs/{run['run_id']}/decision", json={"decision": "approve"}, headers=auth(users["priya"]))
    assert early.status_code == 409 and early.json() == {"detail": "wrong_state"}

    facts = {"complaint_type": "transfer_scam", "event_date": "2026-09-12"}
    r = client.post(f"/runs/{run['run_id']}/facts", json=facts, headers=auth(users["sam"])).json()
    assert r["waiting_for"] == "approve"
    late = client.post(
        f"/runs/{run['run_id']}/facts", json=facts | {"event_date": "2026-09-13"}, headers=auth(users["sam"])
    )
    assert late.status_code == 409 and late.json() == {"detail": "wrong_state"}
    row = admin.execute("SELECT confirmed_event_date FROM app.complaints WHERE case_id = %s", (maria["id"],))
    assert row.fetchone()["confirmed_event_date"] == date(2026, 9, 12)

    done = client.post(f"/runs/{run['run_id']}/decision", json={"decision": "approve"}, headers=auth(users["priya"]))
    assert done.json()["outcome"] == "queued"


def test_a_step_that_stops_the_run_is_a_coded_conflict_not_a_server_error(users):
    class Stopped:
        model = FakeModel()

        def ask(self, *_: object) -> None:
            raise RunStopped("run-1", "question_unreadable")

    r = TestClient(create_app(Stopped(), VERIFY)).post(  # type: ignore[arg-type]
        "/questions", json={"question": "What is the cap?", "as_of": "2026-09-12"}, headers=auth(users["sam"])
    )
    assert r.status_code == 409
    assert r.json() == {"detail": "run_stopped", "code": "question_unreadable", "run_id": "run-1"}


class StepError(Exception):
    """Raised by a step: unlike a killed process, the service sees it and records the run as stopped."""


class Crash(BaseException):
    """Ends the step as a killed process would: nothing in the service catches it."""


def failing_once(point, error):
    fired = []

    def fault(p):
        if p == point and not fired:
            fired.append(p)
            raise error

    return fault


def service_with(db, fault):
    return Service(db, FakeModel(), HashEmbedder(), postgres_checkpointer(settings().dsn("cw_checkpoint")), fault)


def test_a_run_whose_step_fails_is_stopped_and_can_be_retried(db, fresh, users, admin):
    client = TestClient(create_app(service_with(db, failing_once("model_cited:before", StepError())), VERIFY))
    maria = next(c for c in fresh["cases"] if c["customer_id"] == users["maria"])
    run_id = client.post("/complaints", json={"case_id": maria["id"]}, headers=auth(users["sam"])).json()["run_id"]
    facts = {"complaint_type": "transfer_scam", "event_date": "2026-09-12"}
    r = client.post(f"/runs/{run_id}/facts", json=facts, headers=auth(users["sam"]))
    assert r.status_code == 409
    assert r.json() == {"detail": "run_stopped", "code": "step_failed", "run_id": run_id}

    status = client.get(f"/runs/{run_id}", headers=auth(users["sam"])).json()
    assert (status["status"], status["stop_code"], status["waiting_for"]) == ("stopped", "step_failed", None)
    row = admin.execute("SELECT status, stop_code FROM app.runs WHERE id = %s", (run_id,)).fetchone()
    assert (row["status"], row["stop_code"]) == ("stopped", "step_failed")

    assert client.post(f"/runs/{run_id}/retry", headers=auth(users["olu"])).status_code == 404
    retried = client.post(f"/runs/{run_id}/retry", headers=auth(users["sam"])).json()
    assert (retried["status"], retried["waiting_for"], retried["stop_code"]) == ("waiting", "approve", None)

    done = client.post(f"/runs/{run_id}/decision", json={"decision": "approve"}, headers=auth(users["priya"]))
    assert done.json()["outcome"] == "queued"
    n = admin.execute("SELECT count(*) FROM app.drafts WHERE run_id = %s", (run_id,)).fetchone()["count"]
    assert n == 1


def test_only_a_run_between_pauses_can_be_retried(client, fresh, users):
    maria = next(c for c in fresh["cases"] if c["customer_id"] == users["maria"])
    run_id = client.post("/complaints", json={"case_id": maria["id"]}, headers=auth(users["sam"])).json()["run_id"]
    paused = client.post(f"/runs/{run_id}/retry", headers=auth(users["sam"]))
    assert paused.status_code == 409 and paused.json() == {"detail": "wrong_state"}
    facts = {"complaint_type": "transfer_scam", "event_date": "2026-09-12"}
    client.post(f"/runs/{run_id}/facts", json=facts, headers=auth(users["sam"]))
    client.post(f"/runs/{run_id}/decision", json={"decision": "approve"}, headers=auth(users["priya"]))
    finished = client.post(f"/runs/{run_id}/retry", headers=auth(users["priya"]))
    assert finished.status_code == 409 and finished.json() == {"detail": "wrong_state"}


def test_a_run_is_reported_waiting_only_while_paused(db, fresh, users, admin):
    """A process that ends mid-step leaves the run running, and a retry finishes the step. A run recorded as
    waiting that is not paused is reported as stopped, never as waiting."""
    service = service_with(db, failing_once("model_cited:before", Crash()))
    client = TestClient(create_app(service, VERIFY))
    maria = next(c for c in fresh["cases"] if c["customer_id"] == users["maria"])
    run_id = client.post("/complaints", json={"case_id": maria["id"]}, headers=auth(users["sam"])).json()["run_id"]
    with pytest.raises(Crash):
        service.confirm_facts(users["sam"], run_id, "transfer_scam", date(2026, 9, 12))
    status = client.get(f"/runs/{run_id}", headers=auth(users["sam"])).json()
    assert (status["status"], status["waiting_for"]) == ("running", None)

    admin.execute("UPDATE app.runs SET status = 'waiting' WHERE id = %s", (run_id,))
    admin.commit()
    status = client.get(f"/runs/{run_id}", headers=auth(users["sam"])).json()
    assert (status["status"], status["waiting_for"]) == ("stopped", None)

    retried = client.post(f"/runs/{run_id}/retry", headers=auth(users["sam"])).json()
    assert (retried["status"], retried["waiting_for"]) == ("waiting", "approve")


def test_a_run_you_cannot_see_is_not_found(client, users, fresh):
    rosa = next(c for c in fresh["cases"] if c["customer_id"] == users["rosa"])  # priority_complaints only
    run = client.post("/complaints", json={"case_id": rosa["id"]}, headers=auth(users["vic"])).json()
    for path in ["facts", "draft"]:
        assert client.get(f"/runs/{run['run_id']}/{path}", headers=auth(users["sam"])).status_code == 404
    r = client.post(f"/runs/{run['run_id']}/decision", json={"decision": "approve"}, headers=auth(users["sam"]))
    assert r.status_code == 404


def test_starting_a_run_on_an_unreadable_case_is_refused(client, users, fresh):
    rosa = next(c for c in fresh["cases"] if c["customer_id"] == users["rosa"])
    assert client.post("/complaints", json={"case_id": rosa["id"]}, headers=auth(users["sam"])).status_code == 403


def test_no_forbidden_text_in_any_answer(client, users, seeded):
    for q in seeded["questions"]:
        r = client.post("/questions", json={"question": q["question"], "as_of": q["as_of"]}, headers=auth(users["sam"]))
        assert r.status_code == 200
        assert not leaks.find(seeded, "sam", "api", [r.text])


def test_there_is_no_way_to_pass_a_thread_id_or_user(client, users):
    body = {
        "question": "What is the overdraft fee?",
        "as_of": str(date(2026, 5, 1)),
        "user_id": users["priya"],
        "thread_id": "someone-elses",
    }
    r = client.post("/questions", json=body, headers=auth(users["sam"]))
    assert r.status_code == 200 and r.json()["answer"] is not None


def test_answers_are_verified_quotes_with_an_unverified_summary(client, users, seeded):
    q = next(q for q in seeded["questions"] if q["policy_key"] == "overdraft-fee-refunds")
    r = client.post("/questions", json={"question": q["question"], "as_of": q["as_of"]}, headers=auth(users["sam"]))
    answer = r.json()["answer"]
    assert answer["quotes"] and answer["summary_verified"] is False and "text" not in answer


@pytest.mark.parametrize("as_of", ["1999-12-31", "9999-12-31"])
def test_an_absurd_date_is_refused(client, users, as_of):
    r = client.post("/questions", json={"question": "What is the fee?", "as_of": as_of}, headers=auth(users["sam"]))
    assert r.status_code == 422


def test_reading_an_answer_or_a_draft_is_audited(client, users, admin, seeded):
    q = next(q for q in seeded["questions"] if q["policy_key"] == "overdraft-fee-refunds")
    client.post("/questions", json={"question": q["question"], "as_of": q["as_of"]}, headers=auth(users["sam"]))
    rows = admin.execute(
        "SELECT document_id FROM app.audit WHERE action = 'read' AND actor = %s AND channel = 'api'",
        (users["sam"],),
    ).fetchall()
    assert q["source_document_id"] in {str(r["document_id"]) for r in rows}


def test_every_route_is_classified(client):
    """Guard: a new route must be declared as returning document text (and audit reads) or not."""
    from fastapi.routing import APIRoute

    from casewarden.api import CONTENT_ROUTES, NO_CONTENT_ROUTES

    routes = {(m, r.path) for r in client.app.routes if isinstance(r, APIRoute) for m in r.methods}
    assert routes == CONTENT_ROUTES | NO_CONTENT_ROUTES


def test_viewing_a_draft_is_audited(client, users, admin, fresh):
    maria = next(c for c in fresh["cases"] if c["customer_id"] == users["maria"])
    run = client.post("/complaints", json={"case_id": maria["id"]}, headers=auth(users["sam"])).json()
    client.post(
        f"/runs/{run['run_id']}/facts",
        json={"complaint_type": "transfer_scam", "event_date": "2026-09-12"},
        headers=auth(users["sam"]),
    )
    assert client.get(f"/runs/{run['run_id']}/draft", headers=auth(users["priya"])).status_code == 200
    n = admin.execute(
        "SELECT count(*) FROM app.audit WHERE action = 'read' AND actor = %s AND channel = 'api'", (users["priya"],)
    ).fetchone()["count"]
    assert n >= 1


def test_run_status_is_visible_only_to_those_who_can_see_the_run(client, users, fresh):
    maria = next(c for c in fresh["cases"] if c["customer_id"] == users["maria"])
    run = client.post("/complaints", json={"case_id": maria["id"]}, headers=auth(users["sam"])).json()
    status = client.get(f"/runs/{run['run_id']}", headers=auth(users["sam"])).json()
    assert status["waiting_for"] == "confirm_facts"
    assert client.get(f"/runs/{run['run_id']}", headers=auth(users["olu"])).status_code == 404


# ---- case detail ------------------------------------------------------------------------------------------------


def maria_case_id(fresh, users):
    return next(c["id"] for c in fresh["cases"] if c["customer_id"] == users["maria"])


def test_an_officer_sees_the_complaint_and_call_notes_but_not_the_fraud_file(client, users, fresh):
    body = client.get(f"/cases/{maria_case_id(fresh, users)}", headers=auth(users["sam"])).json()
    complaint = next(c for c in fresh["cases"] if c["customer_id"] == users["maria"])["complaint"]
    assert body["customer"] == "Maria Chen" and body["complaint"]["body"] == complaint["body"]
    kinds = {d["kind"] for d in body["documents"]}
    assert kinds == {"call_notes"}
    notes = next(d for d in body["documents"] if d["kind"] == "call_notes")
    assert "2026-09-12" in notes["text"]
    assert not leaks.find(fresh, "sam", "case", [str(body)])


def test_a_manager_sees_the_fraud_file_listed_without_its_text(client, users, fresh):
    body = client.get(f"/cases/{maria_case_id(fresh, users)}", headers=auth(users["priya"])).json()
    fraud = [d for d in body["documents"] if d["kind"] == "fraud_file"]
    assert len(fraud) == 1 and fraud[0]["text"] is None


@pytest.mark.parametrize("handle", ["olu", "maria"])
def test_a_case_without_a_grant_is_not_found(client, users, fresh, handle):
    r = client.get(f"/cases/{maria_case_id(fresh, users)}", headers=auth(users[handle]))
    assert r.status_code == 404


def test_reading_a_case_is_audited(client, users, fresh, admin):
    case = maria_case_id(fresh, users)
    client.get(f"/cases/{case}", headers=auth(users["sam"]))
    rows = admin.execute(
        "SELECT document_id, case_id, decision FROM app.audit WHERE action = 'read' AND actor = %s AND channel = 'api'",
        (users["sam"],),
    ).fetchall()
    assert any(str(r["case_id"]) == case and r["decision"] == "complaint" for r in rows)
    notes = next(d["id"] for d in fresh["documents"] if d["kind"] == "call_notes" and d["case_id"] == case)
    assert any(str(r["document_id"]) == notes for r in rows)


def test_confirmed_facts_show_who_confirmed_them(client, users, fresh):
    case = maria_case_id(fresh, users)
    run = client.post("/complaints", json={"case_id": case}, headers=auth(users["sam"])).json()
    client.post(
        f"/runs/{run['run_id']}/facts",
        json={"complaint_type": "transfer_scam", "event_date": "2026-09-12"},
        headers=auth(users["sam"]),
    )
    body = client.get(f"/cases/{case}", headers=auth(users["priya"])).json()
    assert (
        body["complaint"]["confirmed_by"] == "Sam Okafor" and body["complaint"]["confirmed_event_date"] == "2026-09-12"
    )
    assert body["runs"][0]["id"] == run["run_id"]
    assert client.get(f"/runs/{run['run_id']}", headers=auth(users["sam"])).json()["case_id"] == case


def test_staff_names_never_reveal_a_customer(db, users):
    with db.as_user(users["sam"]) as conn:
        assert conn.execute("SELECT app.staff_name(%s) AS n", (users["maria"],)).fetchone()["n"] is None
        assert conn.execute("SELECT app.staff_name(%s) AS n", (users["priya"],)).fetchone()["n"] == "Priya Natarajan"


def test_case_notes_read_as_written_and_still_carry_the_marker_for_leak_tests(client, users, fresh):
    body = client.get(f"/cases/{maria_case_id(fresh, users)}", headers=auth(users["sam"])).json()
    notes = next(d for d in body["documents"] if d["kind"] == "call_notes")
    assert not notes["text"].startswith(notes["title"]) and f"{notes['title']}. " not in notes["text"]
    canary = next(d["canary"] for d in fresh["documents"] if d["id"] == notes["id"])
    assert canary in notes["text"]  # the web app hides it; the API keeps it so leak tests can see it


def test_one_step_of_a_run_runs_at_a_time(db, fresh, users, admin):
    """A retry, or a second click, while a step is running gets run_busy; the step finishes as if alone. A user
    who may not see the run is told it does not exist, never that it is busy."""
    seen = []

    def meanwhile(point):
        if point == "model_cited:rendered" and not seen:
            run_id = str(admin.execute("SELECT id FROM app.runs ORDER BY created_at DESC LIMIT 1").fetchone()["id"])
            for who, expected in (("sam", RunBusy), ("olu", NotFound)):
                with pytest.raises(expected):
                    service.recover(users[who], run_id)
            seen.append(point)

    service = service_with(db, meanwhile)
    maria = next(c for c in fresh["cases"] if c["customer_id"] == users["maria"])
    view = service.start_complaint(users["sam"], maria["id"])
    view = service.confirm_facts(users["sam"], view.run_id, "transfer_scam", date(2026, 9, 12))
    assert seen and (view.status, view.waiting_for) == ("waiting", "approve")
    assert service.decide(users["priya"], view.run_id, "approve").outcome == "queued"
    n = admin.execute("SELECT count(*) FROM app.drafts WHERE run_id = %s", (view.run_id,)).fetchone()["count"]
    assert n == 1


def test_a_busy_run_is_a_coded_conflict(users):
    class Busy:
        model = FakeModel()

        def recover(self, *_: object) -> None:
            raise RunBusy("run-1")

    r = TestClient(create_app(Busy(), VERIFY)).post(  # type: ignore[arg-type]
        "/runs/00000000-0000-0000-0000-000000000001/retry", headers=auth(users["sam"])
    )
    assert r.status_code == 409 and r.json() == {"detail": "run_busy"}


def test_the_checkpoint_says_where_a_run_is_paused(client, fresh, users, admin):
    """A run paused for approval is waiting and can be decided, whatever its status column says."""
    maria = next(c for c in fresh["cases"] if c["customer_id"] == users["maria"])
    run_id = client.post("/complaints", json={"case_id": maria["id"]}, headers=auth(users["sam"])).json()["run_id"]
    facts = {"complaint_type": "transfer_scam", "event_date": "2026-09-12"}
    client.post(f"/runs/{run_id}/facts", json=facts, headers=auth(users["sam"]))
    admin.execute("UPDATE app.runs SET status = 'stopped', stop_code = 'step_failed' WHERE id = %s", (run_id,))
    admin.commit()
    status = client.get(f"/runs/{run_id}", headers=auth(users["sam"])).json()
    assert (status["status"], status["waiting_for"], status["stop_code"]) == ("waiting", "approve", None)
    done = client.post(f"/runs/{run_id}/decision", json={"decision": "approve"}, headers=auth(users["priya"]))
    assert done.json()["outcome"] == "queued"


def test_a_case_has_one_open_complaint_run(client, fresh, users):
    """A second start while a run is open names the open run; once it is finished or handed to a person, a new
    run may start."""
    maria = next(c for c in fresh["cases"] if c["customer_id"] == users["maria"])
    first = client.post("/complaints", json={"case_id": maria["id"]}, headers=auth(users["sam"])).json()["run_id"]
    again = client.post("/complaints", json={"case_id": maria["id"]}, headers=auth(users["dana"]))
    assert again.status_code == 409 and again.json() == {"detail": "run_open", "run_id": first}

    facts = {"complaint_type": "transfer_scam", "event_date": "2026-09-12"}
    client.post(f"/runs/{first}/facts", json=facts, headers=auth(users["sam"]))
    rejected = client.post(f"/runs/{first}/decision", json={"decision": "reject"}, headers=auth(users["priya"]))
    assert rejected.json()["status"] == "needs_human"
    second = client.post("/complaints", json={"case_id": maria["id"]}, headers=auth(users["sam"]))
    assert second.status_code == 202 and second.json()["run_id"] != first


def test_one_open_run_is_enforced_by_the_database(fresh, db, users):
    maria = next(c for c in fresh["cases"] if c["customer_id"] == users["maria"])
    insert = """INSERT INTO app.runs (id, case_id, owner_id, thread_id, workflow, status, started_by)
                VALUES (gen_random_uuid(), %s, %s, gen_random_uuid()::text, 'complaint', 'waiting', %s)"""
    with db.as_user(users["sam"]) as conn:
        conn.execute(insert, (maria["id"], users["sam"], users["sam"]))
    with pytest.raises(psycopg.errors.UniqueViolation), db.as_user(users["sam"]) as conn:
        conn.execute(insert, (maria["id"], users["sam"], users["sam"]))


def test_a_step_error_at_a_pause_is_traced_by_its_code(spans, db, fresh, users, monkeypatch):
    """A resume that raises while the run is still paused leaves it waiting, and the error is traced by its code
    only."""
    service = service_with(db, None)
    client = TestClient(create_app(service, VERIFY))
    maria = next(c for c in fresh["cases"] if c["customer_id"] == users["maria"])
    run_id = client.post("/complaints", json={"case_id": maria["id"]}, headers=auth(users["sam"])).json()["run_id"]
    graph = service.graphs["complaint"]

    def boom(*_: object, **__: object) -> None:
        raise RuntimeError("customer text that must never be traced")

    monkeypatch.setattr(graph, "invoke", boom)
    spans.clear()
    facts = {"complaint_type": "transfer_scam", "event_date": "2026-09-12"}
    r = client.post(f"/runs/{run_id}/facts", json=facts, headers=auth(users["sam"])).json()
    assert (r["status"], r["waiting_for"]) == ("waiting", "confirm_facts")
    events = [e for s in spans.get_finished_spans() for e in s.events if e.name == "casewarden.segment_error"]
    assert [dict(e.attributes) for e in events] == [{"casewarden.stop_code": "step_failed"}]


def test_a_stopped_run_can_be_handed_to_a_person(db, fresh, users, admin):
    """A run whose step keeps failing is closed by hand: audited with who did it, then nothing moves it again,
    and the case can start a new reply."""
    client = TestClient(create_app(service_with(db, failing_once("model_cited:before", StepError())), VERIFY))
    maria = next(c for c in fresh["cases"] if c["customer_id"] == users["maria"])
    run_id = client.post("/complaints", json={"case_id": maria["id"]}, headers=auth(users["sam"])).json()["run_id"]
    facts = {"complaint_type": "transfer_scam", "event_date": "2026-09-12"}
    assert client.post(f"/runs/{run_id}/facts", json=facts, headers=auth(users["sam"])).status_code == 409

    assert client.post(f"/runs/{run_id}/handoff", headers=auth(users["olu"])).status_code == 404
    handed = client.post(f"/runs/{run_id}/handoff", headers=auth(users["sam"])).json()
    assert (handed["status"], handed["stop_code"], handed["waiting_for"]) == ("needs_human", None, None)
    row = admin.execute(
        "SELECT actor, decision FROM app.audit WHERE action = 'run_handed_to_person' AND run_id = %s", (run_id,)
    ).fetchone()
    assert (str(row["actor"]), row["decision"]) == (users["sam"], "by_request")

    for path in ("handoff", "retry"):
        again = client.post(f"/runs/{run_id}/{path}", headers=auth(users["sam"]))
        assert again.status_code == 409 and again.json() == {"detail": "wrong_state"}
    assert client.post("/complaints", json={"case_id": maria["id"]}, headers=auth(users["sam"])).status_code == 202


def test_a_draft_handed_to_a_person_can_no_longer_be_approved(client, fresh, users, admin):
    maria = next(c for c in fresh["cases"] if c["customer_id"] == users["maria"])
    run_id = client.post("/complaints", json={"case_id": maria["id"]}, headers=auth(users["sam"])).json()["run_id"]
    facts = {"complaint_type": "transfer_scam", "event_date": "2026-09-12"}
    client.post(f"/runs/{run_id}/facts", json=facts, headers=auth(users["sam"]))
    handed = client.post(f"/runs/{run_id}/handoff", headers=auth(users["sam"])).json()
    assert (handed["status"], handed["waiting_for"]) == ("needs_human", None)
    late = client.post(f"/runs/{run_id}/decision", json={"decision": "approve"}, headers=auth(users["priya"]))
    assert late.status_code == 409 and late.json() == {"detail": "wrong_state"}
    n = admin.execute("SELECT count(*) FROM app.outbox WHERE run_id = %s", (run_id,)).fetchone()["count"]
    assert n == 0


def test_a_run_is_not_handed_over_while_a_step_is_running(db, fresh, users):
    seen = []

    def meanwhile(point):
        if point == "model_cited:rendered" and not seen:
            with pytest.raises(RunBusy):
                service.hand_to_person(users["sam"], run_id)
            seen.append(point)

    service = service_with(db, meanwhile)
    maria = next(c for c in fresh["cases"] if c["customer_id"] == users["maria"])
    run_id = service.start_complaint(users["sam"], maria["id"]).run_id
    view = service.confirm_facts(users["sam"], run_id, "transfer_scam", date(2026, 9, 12))
    assert seen and (view.status, view.waiting_for) == ("waiting", "approve")


@pytest.fixture()
def without_meteorjson(monkeypatch):
    """Every way of reaching meteorjson's functions raises: its module and any name bound to one of them elsewhere.

    meteorjson, a fork of orjson 3.13.0, is in the image only as a dependency of libraries (LangSmith, the LangGraph
    SDK and store) whose meteorjson code paths casewarden does not use; SECURITY.md records why the advisories
    against orjson 3.13.0 therefore do not apply."""
    import sys

    import meteorjson

    def refused(*_a, **_k):
        raise AssertionError("meteorjson was called")

    # By identity, whatever a module calls it (`import meteorjson as orjson` included); classes (its errors,
    # Fragment) are not entry points.
    entry_points = {id(v) for v in vars(meteorjson).values() if callable(v) and not isinstance(v, type)}
    for module in list(sys.modules.values()):
        for name, value in list(getattr(module, "__dict__", {}).items()):
            if id(value) in entry_points:
                monkeypatch.setattr(module, name, refused)


def test_no_request_reaches_meteorjson(without_meteorjson, client, users, admin, seeded):
    test_the_complaint_flow_over_http(client, users, admin)
    q = seeded["questions"][0]
    r = client.post("/questions", json={"question": q["question"], "as_of": q["as_of"]}, headers=auth(users["sam"]))
    assert r.status_code == 200


def test_orjson_is_not_installed():
    """Every library that needs this JSON codec uses meteorjson; a dependency that requires orjson fails here."""
    import importlib.util

    assert importlib.util.find_spec("orjson") is None


@pytest.fixture()
def a_module_binding_meteorjson_under_another_name(monkeypatch):
    import sys
    import types

    import meteorjson

    module = types.ModuleType("casewarden_test_alias")
    module._encode = meteorjson.dumps  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, module.__name__, module)
    return module


def test_the_meteorjson_guard_catches_a_renamed_binding(
    a_module_binding_meteorjson_under_another_name, without_meteorjson
):
    with pytest.raises(AssertionError, match="meteorjson was called"):
        a_module_binding_meteorjson_under_another_name._encode({"a": 1})
