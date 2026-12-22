"""Steps in the background (docs/adr/0009): an action answers 202 once its own writes are committed, the step runs
on a bounded pool as the user who acted, holding the run's lock, and the run page follows GET /runs/{id}."""

from __future__ import annotations

import threading
import time
from datetime import date

import pytest
from agent_keys import VERIFY
from fastapi.testclient import TestClient
from test_api import auth

from casewarden.api import create_app
from casewarden.checkpoints import postgres_checkpointer
from casewarden.config import settings
from casewarden.embed import HashEmbedder
from casewarden.models import FakeModel
from casewarden.service import Service

pytestmark = pytest.mark.db
FACTS = {"complaint_type": "transfer_scam", "event_date": "2026-09-12"}


class Gate:
    """Holds a step at one fault point until opened, so a test can act while it is under way."""

    def __init__(self, point: str):
        self.point, self.reached, self.opened = point, threading.Event(), threading.Event()

    def __call__(self, p: str) -> None:
        if p == self.point and not self.opened.is_set():
            self.reached.set()
            assert self.opened.wait(10)


def client_with(db, workers=2, fault=None) -> TestClient:
    service = Service(
        db,
        FakeModel(),
        HashEmbedder(),
        postgres_checkpointer(settings().dsn("cw_checkpoint")),
        fault,
        step_workers=workers,
    )
    client = TestClient(create_app(service, VERIFY))
    client.service = service  # type: ignore[attr-defined]  # for tests that reach into the worker pool
    return client


def settle(client, run_id, user, wait=10.0) -> dict:
    """Poll the run, as the web page does, until no step is under way."""
    end = time.monotonic() + wait
    while True:
        view = client.get(f"/runs/{run_id}", headers=auth(user)).json()
        if not view["in_progress"] or time.monotonic() > end:
            return view
        time.sleep(0.05)


def approve(client, run_id, user) -> int:
    return client.post(f"/runs/{run_id}/decision", json={"decision": "approve"}, headers=auth(user)).status_code


@pytest.fixture()
def maria(fresh, users):
    return next(c for c in fresh["cases"] if c["customer_id"] == users["maria"])


def test_an_action_answers_202_with_its_writes_committed_and_the_step_finishes_in_the_background(
    db, fresh, users, maria, admin
):
    gate = Gate("model_cited:before")
    client = client_with(db, fault=gate)
    r = client.post("/complaints", json={"case_id": maria["id"]}, headers=auth(users["sam"]))
    run_id = r.json()["run_id"]
    assert r.status_code == 202 and (r.json()["status"], r.json()["in_progress"]) == ("running", True)
    assert settle(client, run_id, users["sam"])["waiting_for"] == "confirm_facts"

    r = client.post(f"/runs/{run_id}/facts", json=FACTS, headers=auth(users["sam"]))
    assert r.status_code == 202 and r.json()["status"] == "running"
    row = admin.execute("SELECT confirmed_event_date::text AS d FROM app.complaints WHERE case_id = %s", (maria["id"],))
    assert row.fetchone()["d"] == "2026-09-12"  # committed before the answer
    assert gate.reached.wait(10)
    during = client.get(f"/runs/{run_id}", headers=auth(users["sam"])).json()
    assert (during["status"], during["in_progress"], during["waiting_for"]) == ("running", True, None)
    busy = client.post(f"/runs/{run_id}/retry", headers=auth(users["sam"]))
    assert busy.status_code == 409 and busy.json() == {"detail": "run_busy"}
    gate.opened.set()
    assert settle(client, run_id, users["sam"])["waiting_for"] == "approve"

    # The approval step runs as the manager who decided: its check reads her recorded decision.
    assert (
        client.post(f"/runs/{run_id}/decision", json={"decision": "approve"}, headers=auth(users["priya"])).status_code
        == 202
    )
    assert settle(client, run_id, users["priya"])["outcome"] == "queued"


def test_a_full_service_refuses_an_action_before_writing_anything(db, fresh, users, maria, admin):
    gate = Gate("model_extract:before")
    client = client_with(db, workers=1, fault=gate)
    first = client.post("/complaints", json={"case_id": maria["id"]}, headers=auth(users["sam"])).json()["run_id"]
    assert gate.reached.wait(10)
    jon = next(c for c in fresh["cases"] if c["customer_id"] == users["jon"])
    full = client.post("/complaints", json={"case_id": jon["id"]}, headers=auth(users["sam"]))
    assert full.status_code == 503 and full.headers["Retry-After"] and full.json() == {"detail": "at_capacity"}
    n = admin.execute("SELECT count(*) AS n FROM app.runs WHERE case_id = %s", (jon["id"],)).fetchone()["n"]
    assert n == 0
    gate.opened.set()
    assert settle(client, first, users["sam"])["waiting_for"] == "confirm_facts"
    assert client.post("/complaints", json={"case_id": jon["id"]}, headers=auth(users["sam"])).status_code == 202


class Crash(BaseException):
    """Ends the step as a killed process would; its lock goes with it."""


def test_a_step_that_dies_leaves_the_run_running_and_retryable(db, fresh, users, maria):
    fired = []

    def fault(p):
        if p == "model_cited:before" and not fired:
            fired.append(p)
            raise Crash(p)

    client = client_with(db, fault=fault)
    run_id = client.post("/complaints", json={"case_id": maria["id"]}, headers=auth(users["sam"])).json()["run_id"]
    settle(client, run_id, users["sam"])
    client.post(f"/runs/{run_id}/facts", json=FACTS, headers=auth(users["sam"]))
    dead = settle(client, run_id, users["sam"])
    assert fired and (dead["status"], dead["in_progress"], dead["waiting_for"]) == ("running", False, None)
    assert client.post(f"/runs/{run_id}/retry", headers=auth(users["sam"])).status_code == 202
    assert settle(client, run_id, users["sam"])["waiting_for"] == "approve"


def paused_with_a_recorded_approval(client, db, users, maria, admin) -> tuple[str, dict]:
    """A run at the approval pause whose manager's approval is recorded but was never acted on, as when the service
    stops between committing the approval and resuming the run."""
    from test_approvals import approve as record_approval

    run_id = client.post("/complaints", json={"case_id": maria["id"]}, headers=auth(users["sam"])).json()["run_id"]
    settle(client, run_id, users["sam"])
    client.post(f"/runs/{run_id}/facts", json=FACTS, headers=auth(users["sam"]))
    settle(client, run_id, users["sam"])
    draft = admin.execute("SELECT id, sha256 FROM app.drafts WHERE run_id = %s", (run_id,)).fetchone()
    record_approval(db, users["priya"], draft["id"], maria["id"], draft["sha256"])
    return run_id, draft


def outbox(admin, run_id) -> int:
    return admin.execute("SELECT count(*) AS n FROM app.outbox WHERE run_id = %s", (run_id,)).fetchone()["n"]


def test_the_same_decision_again_resumes_the_run_and_counts_once(db, fresh, users, maria, admin):
    client = client_with(db)
    run_id, draft = paused_with_a_recorded_approval(client, db, users, maria, admin)
    view = client.get(f"/runs/{run_id}", headers=auth(users["priya"])).json()
    assert (view["waiting_for"], view["your_decision"]) == ("approve", "approve")
    assert approve(client, run_id, users["priya"]) == 202
    assert settle(client, run_id, users["priya"])["outcome"] == "queued"
    n = admin.execute("SELECT count(*) AS n FROM app.approvals WHERE draft_id = %s", (draft["id"],)).fetchone()["n"]
    assert (n, outbox(admin, run_id)) == (1, 1)


def test_a_different_decision_is_refused_and_never_resumes_the_run(db, fresh, users, maria, admin):
    """The recorded approval is not overturned by a later Reject, and a Reject never queues the letter."""
    client = client_with(db)
    run_id, _ = paused_with_a_recorded_approval(client, db, users, maria, admin)
    r = client.post(f"/runs/{run_id}/decision", json={"decision": "reject"}, headers=auth(users["priya"]))
    assert r.status_code == 409 and r.json() == {"detail": "already_decided", "decision": "approve"}
    view = settle(client, run_id, users["priya"])
    assert (view["status"], view["waiting_for"], outbox(admin, run_id)) == ("waiting", "approve", 0)


def test_a_recorded_approval_can_still_be_stopped_by_handing_the_run_to_a_person(db, fresh, users, maria, admin):
    client = client_with(db)
    run_id, _ = paused_with_a_recorded_approval(client, db, users, maria, admin)
    handed = client.post(f"/runs/{run_id}/handoff", headers=auth(users["priya"])).json()
    assert handed["status"] == "needs_human" and outbox(admin, run_id) == 0
    assert approve(client, run_id, users["priya"]) == 409 and outbox(admin, run_id) == 0


def test_a_failure_taking_the_lock_releases_the_worker(db, fresh, users, maria, monkeypatch):
    """With one worker, an error between reserving it and starting the step leaves it free for the next action."""
    client = client_with(db, workers=1)
    service = client.service
    real, calls = service.db.try_lock_run, []

    def failing_once(run_id):
        calls.append(run_id)
        if len(calls) == 1:
            raise TimeoutError("no lock connection free")
        return real(run_id)

    monkeypatch.setattr(service.db, "try_lock_run", failing_once)
    with pytest.raises(TimeoutError):
        client.post("/complaints", json={"case_id": maria["id"]}, headers=auth(users["sam"]))
    r = client.post("/complaints", json={"case_id": maria["id"]}, headers=auth(users["sam"]))
    assert r.status_code == 202 and settle(client, r.json()["run_id"], users["sam"])["waiting_for"] == "confirm_facts"


def test_a_step_the_executor_refuses_releases_the_worker_and_the_lock(db, fresh, users, maria, monkeypatch):
    client = client_with(db, workers=1)
    service = client.service
    run_id = client.post("/complaints", json={"case_id": maria["id"]}, headers=auth(users["sam"])).json()["run_id"]
    settle(client, run_id, users["sam"])
    real = service._pool.submit
    monkeypatch.setattr(service._pool, "submit", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("shut down")))
    with pytest.raises(RuntimeError):
        client.post(f"/runs/{run_id}/facts", json=FACTS, headers=auth(users["sam"]))
    monkeypatch.setattr(service._pool, "submit", real)
    view = client.get(f"/runs/{run_id}", headers=auth(users["sam"])).json()
    assert (view["in_progress"], view["waiting_for"]) == (False, "confirm_facts")
    assert client.post(f"/runs/{run_id}/facts", json=FACTS, headers=auth(users["sam"])).status_code == 202
    assert settle(client, run_id, users["sam"])["waiting_for"] == "approve"


def test_a_complaint_run_whose_first_step_never_started_can_be_retried(db, fresh, users, maria, admin, monkeypatch):
    """The run is written, but its first step is never accepted: it reads as running, not in progress, and a retry
    starts it from the beginning, so the case is not left blocked by its own open run."""
    client = client_with(db, workers=1)
    service = client.service
    real = service._pool.submit
    monkeypatch.setattr(service._pool, "submit", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("shut down")))
    with pytest.raises(RuntimeError):
        client.post("/complaints", json={"case_id": maria["id"]}, headers=auth(users["sam"]))
    monkeypatch.setattr(service._pool, "submit", real)
    run_id = str(admin.execute("SELECT id FROM app.runs WHERE case_id = %s", (maria["id"],)).fetchone()["id"])
    view = client.get(f"/runs/{run_id}", headers=auth(users["sam"])).json()
    assert (view["status"], view["in_progress"], view["waiting_for"]) == ("running", False, None)
    assert client.post(f"/runs/{run_id}/retry", headers=auth(users["sam"])).status_code == 202
    assert settle(client, run_id, users["sam"])["waiting_for"] == "confirm_facts"
    n = admin.execute("SELECT count(*) AS n FROM app.runs WHERE case_id = %s", (maria["id"],)).fetchone()["n"]
    assert n == 1


def test_a_question_whose_step_never_started_is_answered_by_a_retry(db, fresh, users, admin, monkeypatch):
    client = client_with(db)
    service = client.service
    real = service._invoke

    def dies_before_starting(user_id, run, payload):
        raise Crash("process ended")

    monkeypatch.setattr(service, "_invoke", dies_before_starting)
    with pytest.raises(Crash):
        service.ask(users["sam"], "What is the overdraft fee?", date(2026, 5, 1))
    monkeypatch.setattr(service, "_invoke", real)
    run_id = str(admin.execute("SELECT id FROM app.runs ORDER BY created_at DESC LIMIT 1").fetchone()["id"])
    assert client.post(f"/runs/{run_id}/retry", headers=auth(users["sam"])).status_code == 202
    view = settle(client, run_id, users["sam"])
    assert (view["status"], view["verify_result"]) == ("done", "ok")


def test_a_finished_run_still_cannot_be_retried(db, fresh, users, maria):
    client = client_with(db)
    run_id = client.post("/complaints", json={"case_id": maria["id"]}, headers=auth(users["sam"])).json()["run_id"]
    settle(client, run_id, users["sam"])
    client.post(f"/runs/{run_id}/facts", json=FACTS, headers=auth(users["sam"]))
    settle(client, run_id, users["sam"])
    approve(client, run_id, users["priya"])
    assert settle(client, run_id, users["priya"])["outcome"] == "queued"
    r = client.post(f"/runs/{run_id}/retry", headers=auth(users["priya"]))
    assert r.status_code == 409 and r.json() == {"detail": "wrong_state"}


def handed_off_after_the_first_read(client, db, user):
    """Make the next action see the run before a handoff by someone else commits, and take the lock after it: the
    handoff runs right after the action's first read of the run."""
    service = client.service
    other = Service(db, FakeModel(), HashEmbedder(), postgres_checkpointer(settings().dsn("cw_checkpoint")))
    real, reads = service._run, []

    def run_then_handoff(user_id, run_id):
        row = real(user_id, run_id)
        reads.append(run_id)
        if len(reads) == 1:
            other.hand_to_person(user, run_id)
        return row

    return run_then_handoff


def counts(admin, run_id) -> tuple[int, int, int]:
    one = (
        "SELECT (SELECT count(*) FROM app.drafts WHERE run_id = %s) AS d, "
        "(SELECT count(*) FROM app.approvals a JOIN app.drafts x ON x.id = a.draft_id WHERE x.run_id = %s) AS a, "
        "(SELECT count(*) FROM app.outbox WHERE run_id = %s) AS o"
    )
    row = admin.execute(one, (run_id, run_id, run_id)).fetchone()
    return row["d"], row["a"], row["o"]


@pytest.mark.parametrize("action", ["retry", "facts", "decision"])
def test_a_run_handed_to_a_person_meanwhile_is_not_reopened(db, fresh, users, maria, admin, monkeypatch, action):
    fault = None
    if action == "retry":  # a stopped run, which Retry would otherwise continue

        def fault(p):
            if p == "model_cited:before":
                raise RuntimeError("step failed")

    client = client_with(db, fault=fault)
    run_id = client.post("/complaints", json={"case_id": maria["id"]}, headers=auth(users["sam"])).json()["run_id"]
    settle(client, run_id, users["sam"])
    if action != "facts":
        client.post(f"/runs/{run_id}/facts", json=FACTS, headers=auth(users["sam"]))
        settle(client, run_id, users["sam"])
    before = counts(admin, run_id)
    actor = users["priya"] if action == "decision" else users["sam"]
    monkeypatch.setattr(client.service, "_run", handed_off_after_the_first_read(client, db, users["sam"]))
    body = {"facts": FACTS, "decision": {"decision": "approve"}}.get(action)
    r = client.post(f"/runs/{run_id}/{action}", json=body, headers=auth(actor))
    assert r.status_code == 409 and r.json() == {"detail": "wrong_state"}
    row = admin.execute("SELECT status FROM app.runs WHERE id = %s", (run_id,)).fetchone()
    assert row["status"] == "needs_human" and counts(admin, run_id) == before


def test_a_step_ending_while_its_status_is_read_never_reads_as_stopped_mid_step(db, fresh, users, maria, monkeypatch):
    """The step ends right after the status read the run's checkpoint. The view is then either still in progress
    or at the pause the step reached, never "running" with no step under way, which would offer Retry and stop
    the page following the run."""
    gate = Gate("model_extract:before")
    client = client_with(db, fault=gate)
    service = client.service
    run_id = client.post("/complaints", json={"case_id": maria["id"]}, headers=auth(users["sam"])).json()["run_id"]
    assert gate.reached.wait(10)
    real = service._snapshot

    def step_ends_right_after(run):
        snapshot = real(run)
        gate.opened.set()
        end = time.monotonic() + 10
        while service.db.run_in_progress(run_id) and time.monotonic() < end:
            time.sleep(0.02)
        return snapshot

    monkeypatch.setattr(service, "_snapshot", step_ends_right_after)
    view = service.status(users["sam"], run_id)
    assert view.in_progress or view.waiting_for == "confirm_facts", (view.status, view.in_progress)


def test_a_step_starting_while_its_status_is_read_reads_as_in_progress(db, fresh, users, maria, monkeypatch):
    """The officer confirms the facts in another tab just after the status has looked for a step under way. The view
    reads the step as in progress, so the page follows it, never as a run stopped mid-step."""
    gate = Gate("retrieve:before")
    client = client_with(db, fault=gate)
    service = client.service
    run_id = client.post("/complaints", json={"case_id": maria["id"]}, headers=auth(users["sam"])).json()["run_id"]
    assert settle(client, run_id, users["sam"])["waiting_for"] == "confirm_facts"
    real, reads = service.db.run_in_progress, []

    def step_starts_right_after(rid):
        held = real(rid)
        reads.append(held)
        if len(reads) == 1:
            assert client.post(f"/runs/{run_id}/facts", json=FACTS, headers=auth(users["sam"])).status_code == 202
            assert gate.reached.wait(10)
        return held

    monkeypatch.setattr(service.db, "run_in_progress", step_starts_right_after)
    view = service.status(users["sam"], run_id)
    gate.opened.set()
    monkeypatch.setattr(service.db, "run_in_progress", real)
    assert reads[0] is False and view.in_progress and view.status == "running", (view.status, view.in_progress)
    assert settle(client, run_id, users["sam"])["waiting_for"] == "approve"  # and the page that follows it sees the end


def test_a_whole_step_run_while_its_status_is_read_reads_where_it_ended(db, fresh, users, maria, monkeypatch):
    """Between the status reading the checkpoint and looking for a step again, the facts are confirmed and the
    whole step runs to the approval pause. The view is in progress or at that pause, never the one before it."""
    client = client_with(db)
    service = client.service
    run_id = client.post("/complaints", json={"case_id": maria["id"]}, headers=auth(users["sam"])).json()["run_id"]
    assert settle(client, run_id, users["sam"])["waiting_for"] == "confirm_facts"
    real, reads = service._snapshot, []

    def whole_step_after_the_first_read(run):
        snapshot = real(run)
        reads.append(1)
        if len(reads) == 1:
            client.post(f"/runs/{run_id}/facts", json=FACTS, headers=auth(users["sam"]))
            end = time.monotonic() + 10
            while service.db.run_in_progress(run_id) and time.monotonic() < end:
                time.sleep(0.02)
        return snapshot

    monkeypatch.setattr(service, "_snapshot", whole_step_after_the_first_read)
    view = service.status(users["sam"], run_id)
    assert view.in_progress or view.waiting_for == "approve", (view.status, view.waiting_for)
