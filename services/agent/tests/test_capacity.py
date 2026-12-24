"""Capacity (docs/adr/0009): questions and background steps are bounded per process, a request beyond the bound is
refused at once with nothing written, and every pool keeps connections for the requests that must stay fast while
questions and steps are under way: another user's status read, handoff and session check."""

from __future__ import annotations

import threading
import time
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor, wait
from contextlib import contextmanager
from datetime import date

import pytest
from agent_keys import VERIFY
from fastapi.testclient import TestClient
from test_api import auth

from casewarden.api import create_app
from casewarden.checkpoints import postgres_checkpointer
from casewarden.config import Settings, settings
from casewarden.db import Database, check_capacity, pool_size
from casewarden.embed import HashEmbedder
from casewarden.models import FakeModel
from casewarden.service import Service

pytestmark = pytest.mark.db
QUESTION = {"question": "What is the overdraft fee?", "as_of": "2026-05-01"}
FACTS = {"complaint_type": "transfer_scam", "event_date": "2026-09-12"}
FAST = 2.0  # seconds: far below the pool wait and any model timeout


class HeldModel(FakeModel):
    """The fake model, whose answers and fact extraction wait while `held` is set, as a slow model server would."""

    def __init__(self) -> None:
        super().__init__()
        self.held, self.release = threading.Event(), threading.Event()
        self.waiting = threading.Semaphore(0)

    def _hold(self) -> None:
        if self.held.is_set():
            self.waiting.release()
            assert self.release.wait(30)

    def answer(self, question, context):
        self._hold()
        return super().answer(question, context)

    def extract_facts(self, complaint):
        self._hold()
        return super().extract_facts(complaint)


class CountingEmbedder(HashEmbedder):
    """Records how many transactions of `db` are open whenever a query is embedded."""

    def __init__(self, db: Database) -> None:
        self.open, self.in_use = 0, []
        as_user = db.as_user

        @contextmanager
        def counted(*args, **kwargs):
            with as_user(*args, **kwargs) as conn:
                self.open += 1
                try:
                    yield conn
                finally:
                    self.open -= 1

        db.as_user = counted  # type: ignore[method-assign]

    def query(self, text):
        self.in_use.append(self.open)
        return super().query(text)


QUESTIONS, STEPS, SPARE = 2, 2, 2


@pytest.fixture()
def sized(seeded) -> Iterator[Database]:
    """A database sized as the deployed service sizes it for QUESTIONS and STEPS."""
    database = Database(settings().dsn("cw_app"), max_size=pool_size(QUESTIONS, STEPS, SPARE))
    yield database
    database.close()


def service_for(db: Database, model, embedder=None, per_user: int = 0) -> Service:
    """Without `per_user`, one user may fill every question slot, so a single asker can saturate the service."""
    size = pool_size(QUESTIONS, STEPS, SPARE)
    return Service(
        db,
        model,
        embedder or HashEmbedder(),
        postgres_checkpointer(settings().dsn("cw_checkpoint"), size),
        step_workers=STEPS,
        question_workers=QUESTIONS,
        questions_per_user=per_user,
    )


def questions(admin) -> int:
    admin.commit()  # a fresh snapshot
    return admin.execute("SELECT count(*) AS n FROM app.questions").fetchone()["n"]


def timed(fn):
    start = time.monotonic()
    result = fn()
    return result, time.monotonic() - start


def test_other_users_stay_fast_while_every_question_and_step_is_under_way(sized, fresh, users, admin):
    model = HeldModel()
    client = TestClient(create_app(service_for(sized, model), VERIFY))
    sam, priya = users["sam"], users["priya"]

    # Before the load: a run of Priya's waiting for her, and a browser session of hers.
    cases = [c["id"] for c in fresh["cases"]]
    waiting = client.post("/complaints", json={"case_id": cases[0]}, headers=auth(priya)).json()["run_id"]
    deadline = time.monotonic() + 10
    while client.get(f"/runs/{waiting}", headers=auth(priya)).json()["waiting_for"] != "confirm_facts":
        assert time.monotonic() < deadline
        time.sleep(0.05)
    session = client.post("/sessions", headers=auth(priya)).json()["session_id"]

    model.held.set()
    try:
        # Every background worker busy with a held step, as Sam starts replies on other cases.
        for case_id in cases[1 : 1 + STEPS]:
            assert client.post("/complaints", json={"case_id": case_id}, headers=auth(sam)).status_code == 202
        # Every question slot busy, and more questions sent at once than there are slots.
        before = questions(admin)
        with ThreadPoolExecutor(QUESTIONS + 6) as pool:
            asked = [
                pool.submit(timed, lambda: client.post("/questions", json=QUESTION, headers=auth(sam)))
                for _ in range(QUESTIONS + 6)
            ]
            for _ in range(QUESTIONS + STEPS):
                assert model.waiting.acquire(timeout=10)  # every slot and worker is now held in the model

            done, held = wait(asked, timeout=FAST)
            assert (len(done), len(held)) == (6, QUESTIONS)
            for r, seconds in (f.result() for f in done):
                assert (r.status_code, r.json()["detail"], seconds < FAST) == (503, "at_capacity", True)
                assert r.headers["Retry-After"]
            # Nothing written for a refused question: only the held ones are recorded.
            assert questions(admin) == before + QUESTIONS

            # Priya, meanwhile, is answered at once.
            status, seconds = timed(lambda: client.get(f"/runs/{waiting}", headers=auth(priya)))
            assert (status.status_code, status.json()["waiting_for"], seconds < FAST) == (200, "confirm_facts", True)
            checked, seconds = timed(
                lambda: client.post("/sessions/check", json={"session_id": session}, headers=auth(priya))
            )
            assert (checked.status_code, seconds < FAST) == (204, True)
            handed, seconds = timed(lambda: client.post(f"/runs/{waiting}/handoff", headers=auth(priya)))
            assert (handed.status_code, handed.json()["status"], seconds < FAST) == (200, "needs_human", True)

            model.release.set()
            assert [f.result(timeout=30)[0].status_code for f in held] == [200] * QUESTIONS
    finally:
        model.release.set()


def test_one_user_at_their_share_is_refused_and_another_user_is_still_answered(sized, fresh, users, admin):
    model = HeldModel()
    service = service_for(sized, model, per_user=QUESTIONS - 1)
    client = TestClient(create_app(service, VERIFY))
    sam, priya = users["sam"], users["priya"]
    model.held.set()
    try:
        with ThreadPoolExecutor(QUESTIONS) as pool:
            mine = [
                pool.submit(client.post, "/questions", json=QUESTION, headers=auth(sam)) for _ in range(QUESTIONS - 1)
            ]
            for _ in mine:
                assert model.waiting.acquire(timeout=10)  # Sam's share is under way, held in the model
            before = questions(admin)

            refused, seconds = timed(lambda: client.post("/questions", json=QUESTION, headers=auth(sam)))
            assert (refused.status_code, refused.json()["detail"], seconds < FAST) == (
                429,
                "own_questions_under_way",
                True,
            )
            assert refused.headers["Retry-After"] and questions(admin) == before  # nothing recorded

            theirs = pool.submit(client.post, "/questions", json=QUESTION, headers=auth(priya))
            assert model.waiting.acquire(timeout=10)  # Priya's question took the slot Sam could not
            model.release.set()
            assert theirs.result(timeout=30).status_code == 200
            assert [f.result(timeout=30).status_code for f in mine] == [200] * (QUESTIONS - 1)
    finally:
        model.release.set()
    # Every share and slot is back once the questions end.
    assert service._asking == {} and service._questions is not None
    assert service._questions._value == QUESTIONS  # type: ignore[attr-defined]


def test_one_users_share_must_be_below_the_total(sized):
    with pytest.raises(ValueError, match=r"CW_QUESTIONS_PER_USER=2 must be below CW_QUESTION_WORKERS=2"):
        service_for(sized, FakeModel(), per_user=QUESTIONS)


@pytest.mark.parametrize(
    ("setting", "value"),
    [
        ("CW_STEP_WORKERS", "0"),
        ("CW_QUESTIONS_PER_USER", "0"),
        ("CW_DB_SPARE_CONNECTIONS", "0"),
        ("CW_STEP_WORKERS", "-1"),
    ],
)
def test_the_deployed_service_refuses_a_bound_below_one(monkeypatch, setting, value):
    """0 would mean no bound at all, and a negative value none that makes sense: either is refused by name."""
    monkeypatch.setenv(setting, value)
    with pytest.raises(ValueError, match=rf"^{setting} must be 1 or more, not {value}$"):
        Settings().check_bounds()


@pytest.mark.parametrize("value", ["1", "0", "-1"])
def test_the_deployed_service_needs_two_question_slots_or_more(monkeypatch, value):
    monkeypatch.setenv("CW_QUESTION_WORKERS", value)
    with pytest.raises(ValueError, match=rf"^CW_QUESTION_WORKERS must be 2 or more, not {value}: one user's share"):
        Settings().check_bounds()


@pytest.mark.parametrize(("workers", "share"), [("2", 1), ("3", 1), ("4", 2), ("6", 3)])
def test_an_unset_share_is_half_the_question_slots(monkeypatch, workers, share):
    monkeypatch.setenv("CW_QUESTION_WORKERS", workers)
    for unset in (None, ""):  # absent, or empty as compose passes it
        if unset is None:
            monkeypatch.delenv("CW_QUESTIONS_PER_USER", raising=False)
        else:
            monkeypatch.setenv("CW_QUESTIONS_PER_USER", unset)
        settings_ = Settings()
        settings_.check_bounds()
        assert settings_.questions_per_user == share


@pytest.mark.parametrize("share", ["3", "4"])
def test_the_deployed_service_refuses_a_share_at_or_above_the_total(monkeypatch, share):
    monkeypatch.setenv("CW_QUESTION_WORKERS", "3")
    monkeypatch.setenv("CW_QUESTIONS_PER_USER", share)
    with pytest.raises(ValueError, match=f"CW_QUESTIONS_PER_USER={share} must be below CW_QUESTION_WORKERS=3"):
        Settings().check_bounds()
    monkeypatch.setenv("CW_QUESTIONS_PER_USER", "2")
    Settings().check_bounds()


def test_the_mcp_server_needs_no_step_workers(monkeypatch):
    """It runs no background steps, so it does not check that bound."""
    monkeypatch.setenv("CW_STEP_WORKERS", "0")
    Settings().check_bounds(steps=False)


def test_build_service_checks_the_bounds_before_opening_a_pool(monkeypatch):
    from casewarden import api

    monkeypatch.setenv("CW_QUESTION_WORKERS", "0")
    monkeypatch.setattr(api, "settings", Settings)
    monkeypatch.setattr(api, "Database", lambda *a, **k: pytest.fail("a pool was opened"))
    with pytest.raises(ValueError, match="CW_QUESTION_WORKERS must be 2 or more, not 0"):
        api.build_service()


def test_a_question_slot_is_freed_when_the_question_fails(sized, fresh, users):
    """A model error ends the question; the slot is free for the next one."""

    class Failing(FakeModel):
        def answer(self, question, context):
            raise RuntimeError("model server gone")

    service = service_for(sized, Failing())
    client = TestClient(create_app(service, VERIFY), raise_server_exceptions=False)
    for _ in range(QUESTIONS + 2):
        assert client.post("/questions", json=QUESTION, headers=auth(users["sam"])).status_code != 503
    assert service._questions is not None and service._questions._value == QUESTIONS  # type: ignore[attr-defined]


@pytest.mark.parametrize("mode", ["pipeline", "agent"])
def test_a_query_is_embedded_while_no_connection_is_held(sized, fresh, users, mode):
    """Embedding may call a model server; a pooled connection held meanwhile is one other requests cannot use."""
    embedder = CountingEmbedder(sized)
    client = TestClient(create_app(service_for(sized, FakeModel(), embedder), VERIFY))
    assert client.post("/questions", json=QUESTION | {"mode": mode}, headers=auth(users["sam"])).status_code == 200
    assert embedder.in_use and set(embedder.in_use) == {0}


def test_an_mcp_search_embeds_while_no_connection_is_held(sized, fresh, users):
    from test_mcp import call_as

    from casewarden.mcp_server import build

    embedder = CountingEmbedder(sized)
    server = build(service_for(sized, FakeModel(), embedder), VERIFY)
    call_as(server, users["sam"], "search_policies", {"query": "overdraft fee", "as_of": str(date(2026, 5, 1))})
    assert embedder.in_use and set(embedder.in_use) == {0}


class HeldEmbedder(HashEmbedder):
    """The hash embedder, whose queries wait while `held` is set, as a slow embedding server would."""

    def __init__(self) -> None:
        self.held, self.release, self.waiting = threading.Event(), threading.Event(), threading.Semaphore(0)

    def query(self, text):
        if self.held.is_set():
            self.waiting.release()
            assert self.release.wait(30)
        return super().query(text)


SEARCH = {"query": "overdraft fee", "as_of": "2026-05-01"}


def refusal(server, user, tool, args) -> str:
    """The code a refused MCP call begins its tool error with."""
    from test_mcp import call_as

    with pytest.raises(Exception) as e:
        call_as(server, user, tool, args)
    # The SDK wraps the tool's own error; the client sees its text, and the cause is the refusal.
    assert e.value.__cause__ is not None and e.value.__cause__.__cause__ is not None
    return str(e.value.__cause__).split(":")[0]


def test_mcp_searches_share_the_question_slots_and_each_users_share(sized, fresh, users):
    """A search may wait on the embedding server, holding an MCP request thread, so it is bounded as a question
    is: by the user's share, then by the slots, refused at once with a coded tool error."""
    from test_mcp import call_as

    from casewarden.mcp_server import build

    embedder = HeldEmbedder()
    service = service_for(sized, FakeModel(), embedder, per_user=QUESTIONS - 1)
    server = build(service, VERIFY)
    embedder.held.set()
    try:
        with ThreadPoolExecutor(QUESTIONS) as pool:
            sams = pool.submit(call_as, server, users["sam"], "search_policies", SEARCH)
            assert embedder.waiting.acquire(timeout=10)
            assert refusal(server, users["sam"], "search_policies", SEARCH) == "own_questions_under_way"
            assert refusal(server, users["sam"], "ask_policy_question", QUESTION) == "own_questions_under_way"
            priyas = pool.submit(call_as, server, users["priya"], "search_policies", SEARCH)
            assert embedder.waiting.acquire(timeout=10)  # every slot is now held
            assert refusal(server, users["dana"], "search_policies", SEARCH) == "at_capacity"
            assert refusal(server, users["dana"], "ask_policy_question", QUESTION) == "at_capacity"
            embedder.release.set()
            assert "untrusted_document_text" in str(sams.result(timeout=30))
            assert "untrusted_document_text" in str(priyas.result(timeout=30))
    finally:
        embedder.release.set()
    assert service._asking == {} and service._questions is not None
    assert service._questions._value == QUESTIONS  # type: ignore[attr-defined]


def test_a_pool_without_room_beyond_questions_and_steps_fails_at_start_up():
    with pytest.raises(ValueError, match=r"CW_QUESTION_WORKERS=4 and CW_STEP_WORKERS=4 .* at least 9"):
        check_capacity(4, 4, {"database": 12, "run lock": 8})
    check_capacity(4, 4, {"database": 9, "run lock": 9})
    assert pool_size(4, 4, 1) == 9


def test_a_request_that_finds_no_connection_is_a_coded_503(seeded, users):
    """The safety net if pools are sized too small: never a 500, and a code apart from at_capacity, since by then
    the request may already have written."""
    db = Database(settings().dsn("cw_app"), max_size=1, wait=0.2)
    taken = db.pool.getconn()  # the pool's only connection, held elsewhere
    try:
        service = Service(db, FakeModel(), HashEmbedder(), postgres_checkpointer(settings().dsn("cw_checkpoint")))
        r = TestClient(create_app(service, VERIFY)).get("/me", headers=auth(users["sam"]))
        assert (r.status_code, r.json()["detail"]) == (503, "pool_exhausted") and r.headers["Retry-After"]
    finally:
        db.pool.putconn(taken)
        db.close()
