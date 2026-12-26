"""Per-user rate limits on model-calling actions (docs/adr/0010): counted in the database for the token's user,
shared by every process, checked before anything else, and never on the handoff that stops a letter."""

from __future__ import annotations

import time
from concurrent.futures import ThreadPoolExecutor
from datetime import date

import pytest
from agent_keys import VERIFY
from conftest import LONG_WINDOW
from fastapi.testclient import TestClient
from test_api import auth

from casewarden.api import create_app
from casewarden.checkpoints import postgres_checkpointer
from casewarden.config import settings
from casewarden.embed import HashEmbedder
from casewarden.models import FakeModel
from casewarden.service import RateLimit, RateLimited, Service

pytestmark = pytest.mark.db
FACTS = {"complaint_type": "transfer_scam", "event_date": "2026-09-12"}


def service_with(db, calls: int | None, window: int = LONG_WINDOW, workers: int = 0) -> Service:
    checkpointer = postgres_checkpointer(settings().dsn("cw_checkpoint"))
    limit = RateLimit(calls, window) if calls is not None else None
    return Service(db, FakeModel(), HashEmbedder(), checkpointer, step_workers=workers, rate_limit=limit)


@pytest.fixture()
def maria(fresh, users):
    return next(c for c in fresh["cases"] if c["customer_id"] == users["maria"])


def test_concurrent_calls_at_the_limit_let_exactly_the_limit_through(db, fresh, users):
    service = service_with(db, calls=5)

    def one(_: int) -> bool:
        try:
            service.take_call(users["sam"])
            return True
        except RateLimited:
            return False

    with ThreadPoolExecutor(16) as pool:
        allowed = list(pool.map(one, range(16)))
    assert allowed.count(True) == 5


def test_a_limited_action_answers_429_and_writes_nothing_but_the_count(db, fresh, users, maria, admin):
    service = service_with(db, calls=1, workers=1)
    client = TestClient(create_app(service, VERIFY))
    service.take_call(users["sam"])  # the window's one call
    r = client.post("/complaints", json={"case_id": maria["id"]}, headers=auth(users["sam"]))
    assert r.status_code == 429 and r.json() == {"detail": "rate_limited"}
    assert 1 <= int(r.headers["Retry-After"]) <= LONG_WINDOW
    assert admin.execute("SELECT count(*) AS n FROM app.runs").fetchone()["n"] == 0
    assert service._slots is not None and service._slots.acquire(blocking=False)  # the worker was never taken


def test_the_budget_is_the_users_across_processes_and_not_anyone_elses(db, fresh, users):
    """Two services stand for the API and the MCP server: they share one count per user."""
    api, mcp = service_with(db, calls=3), service_with(db, calls=3)
    api.take_call(users["sam"])
    api.take_call(users["sam"])
    mcp.take_call(users["sam"])
    with pytest.raises(RateLimited):
        mcp.take_call(users["sam"])
    api.take_call(users["priya"])  # another user's budget is untouched


def at_the_start_of_a_window(admin, window: int) -> None:
    """Wait, by the database's clock, until a new window has just begun, so the next calls fall in one window."""
    now = float(admin.execute("SELECT extract(epoch FROM clock_timestamp()) AS t").fetchone()["t"])
    time.sleep(window - now % window + 0.05)


def test_retry_after_is_when_the_window_ends(db, fresh, users, admin):
    service = service_with(db, calls=1, window=2)
    at_the_start_of_a_window(admin, 2)
    service.take_call(users["sam"])
    with pytest.raises(RateLimited) as e:
        service.take_call(users["sam"])
    assert 1 <= e.value.retry_after <= 2
    time.sleep(e.value.retry_after)
    service.take_call(users["sam"])  # a new window


def test_each_model_calling_action_counts_and_a_handoff_never_does(db, fresh, users, maria):
    service = service_with(db, calls=2)
    view = service.start_complaint(users["sam"], maria["id"])
    service.confirm_facts(users["sam"], view.run_id, "transfer_scam", date(2026, 9, 12))
    with pytest.raises(RateLimited):
        service.recover(users["sam"], view.run_id)
    with pytest.raises(RateLimited):
        service.ask(users["sam"], "What is the overdraft fee?", date(2026, 5, 1))
    assert service.hand_to_person(users["sam"], view.run_id).status == "needs_human"


UNKNOWN = "00000000-0000-4000-8000-00000000dead"
LIMITED_ROUTES = [
    ("/questions", {"question": "What is the overdraft fee?", "as_of": "2026-05-01"}),
    ("/complaints", {"case_id": "00000000-0000-4000-8000-000000000001"}),
    ("/runs/00000000-0000-4000-8000-000000000002/facts", FACTS),
    ("/runs/00000000-0000-4000-8000-000000000002/decision", {"decision": "approve"}),
    ("/runs/00000000-0000-4000-8000-000000000002/retry", None),
]


@pytest.mark.parametrize("calls", [None, 30], ids=["no limit", "limit"])
@pytest.mark.parametrize("path, body", LIMITED_ROUTES, ids=[p for p, _ in LIMITED_ROUTES])
def test_a_token_for_an_unknown_user_is_refused_on_every_limited_route(db, fresh, path, body, calls):
    client = TestClient(create_app(service_with(db, calls), VERIFY))
    r = client.post(path, json=body, headers=auth(UNKNOWN))
    assert r.status_code == 401 and r.json() == {"detail": "unknown_user"}


def test_the_long_test_window_has_no_boundary_for_years():
    """Windows start on the clock, so LONG_WINDOW's next boundary is a fixed date. A year's warning before it comes,
    a test counting calls in one window could straddle it: then pick a longer window."""
    next_boundary = (time.time() // LONG_WINDOW + 1) * LONG_WINDOW
    assert next_boundary - time.time() > 365 * 24 * 3600
