"""The dispatcher contract (ADR-0002): claim, then send, then mark; a letter whose clearance is withdrawn at
any point before sending is held, audited and never sent; a crash between send and mark resends with the same
idempotency key; the state machine refuses every other move."""

from __future__ import annotations

import psycopg
import pytest
from psycopg.rows import dict_row
from test_approvals import approve, case_of, doc, enqueue, start_run, write_draft

from casewarden import dispatch
from casewarden.config import settings

pytestmark = pytest.mark.db
DSN = settings().dsn


@pytest.fixture()
def queued(fresh, db, users):
    case = case_of(fresh, users, "maria")
    run = start_run(db, users["sam"], case)
    notes = doc(fresh, "call_notes", "Maria")
    draft, sha = write_draft(db, users["sam"], run, case, [notes], body="Dear Ms. Chen, ...")
    approve(db, users["priya"], draft, case, sha)
    enqueue(db, users["priya"], run, draft, case)
    return {"run": run, "draft": draft, "case": case, "notes": notes}


LEASE = (
    "CREATE OR REPLACE FUNCTION app.claim_lease() RETURNS interval LANGUAGE sql IMMUTABLE "
    "SET search_path = pg_catalog, pg_temp AS $$ SELECT interval '{}' $$"
)


@pytest.fixture()
def no_lease(admin):
    """A zero lease for the length of a test, so a stale claim can be retried at once; restored after."""
    admin.execute(LEASE.format("0 seconds"))
    admin.commit()
    yield
    admin.execute(LEASE.format("10 minutes"))
    admin.commit()


def status(admin, draft):
    return admin.execute("SELECT status FROM app.outbox WHERE draft_id = %s", (draft,)).fetchone()["status"]


def uncleared(admin, doc_id):
    admin.execute("UPDATE app.documents SET customer_cleared = false WHERE id = %s", (doc_id,))
    admin.commit()


def test_a_queued_letter_is_sent_once(queued, admin):
    sender = dispatch.FakeSender()
    assert dispatch.dispatch(DSN("cw_dispatch"), sender).sent == 1
    assert dispatch.dispatch(DSN("cw_dispatch"), sender).sent == 0
    assert list(sender.delivered.values()) == ["Dear Ms. Chen, ..."]
    assert status(admin, queued["draft"]) == "sent"


def test_revoked_before_claim_is_held_and_audited(queued, admin):
    uncleared(admin, queued["notes"])
    sender = dispatch.FakeSender()
    report = dispatch.dispatch(DSN("cw_dispatch"), sender)
    assert (report.held, report.sent, sender.calls) == (1, 0, 0)
    assert status(admin, queued["draft"]) == "held"
    audit = admin.execute("SELECT action, decision FROM app.audit WHERE run_id = %s", (queued["run"],)).fetchall()
    assert {"action": "letter_held", "decision": "no_longer_valid"} in audit


def test_revoked_between_claim_and_send_is_held_and_never_sent(queued, admin, monkeypatch):
    real_claim = dispatch.claim

    def claim_then_revoke(conn, limit):
        claimed = real_claim(conn, limit)
        with psycopg.connect(DSN("postgres")) as other:
            other.execute("UPDATE app.documents SET customer_cleared = false WHERE id = %s", (queued["notes"],))
        return claimed

    monkeypatch.setattr(dispatch, "claim", claim_then_revoke)
    sender = dispatch.FakeSender()
    report = dispatch.dispatch(DSN("cw_dispatch"), sender)
    assert (report.held, report.sent, sender.calls) == (1, 0, 0)
    assert status(admin, queued["draft"]) == "held"


def test_crash_between_send_and_mark_resends_with_the_same_key(queued, admin, no_lease):
    class CrashAfterSend(dispatch.FakeSender):
        def send(self, idempotency_key, case_id, body):
            super().send(idempotency_key, case_id, body)
            raise ConnectionError("lost the reply")

    sender = CrashAfterSend()
    dispatch.dispatch(DSN("cw_dispatch"), sender)
    assert status(admin, queued["draft"]) == "sending"
    healthy = dispatch.FakeSender(delivered=dict(sender.delivered))
    dispatch.dispatch(DSN("cw_dispatch"), healthy)
    assert status(admin, queued["draft"]) == "sent"
    assert len(healthy.delivered) == 1  # two send calls, one delivery: the key deduplicated it


def test_dispatcher_cannot_read_an_unclaimed_body(queued):
    with psycopg.connect(DSN("cw_dispatch"), row_factory=dict_row) as d:
        assert d.execute("SELECT count(*) FROM app.drafts").fetchone()["count"] == 0


def move(d, draft, to):
    return d.execute(
        "UPDATE app.outbox SET status = %s WHERE draft_id = %s",
        (to, draft),
    ).rowcount


@pytest.mark.parametrize("to", ["sent", "held", "failed", "queued"])
def test_a_queued_letter_must_be_claimed_first(queued, to):
    with psycopg.connect(DSN("cw_dispatch")) as d, pytest.raises(psycopg.errors.CheckViolation):
        move(d, queued["draft"], to)


@pytest.mark.parametrize("to", ["queued", "sending", "sent", "held", "failed"])
def test_a_sent_letter_never_moves_again(queued, admin, to):
    with psycopg.connect(DSN("cw_dispatch"), autocommit=True) as d:
        move(d, queued["draft"], "sending")
        move(d, queued["draft"], "sent")
        try:
            changed = move(d, queued["draft"], to)
        except psycopg.errors.CheckViolation:
            changed = 0
    assert changed == 0 and status(admin, queued["draft"]) == "sent"


def test_control_without_the_body_guard_a_revoked_letter_is_readable(queued, admin, users):
    with admin.transaction(force_rollback=True):
        admin.execute("UPDATE app.outbox SET status = 'sending' WHERE draft_id = %s", (queued["draft"],))
        admin.execute("UPDATE app.documents SET customer_cleared = false WHERE id = %s", (queued["notes"],))
        admin.execute("DROP POLICY dispatch ON app.drafts")
        admin.execute("CREATE POLICY dispatch ON app.drafts FOR SELECT TO cw_dispatch USING (true)")
        admin.execute("SET LOCAL ROLE cw_dispatch")
        assert admin.execute("SELECT count(*) FROM app.drafts").fetchone()["count"] == 1


def test_a_letter_that_keeps_failing_ends_failed(queued, admin, no_lease):
    class Down(dispatch.FakeSender):
        def send(self, idempotency_key, case_id, body):
            raise ConnectionError("provider down")

    for _ in range(3):
        dispatch.dispatch(DSN("cw_dispatch"), Down(), max_attempts=3)
    assert status(admin, queued["draft"]) == "failed"
    actions = [r["action"] for r in admin.execute("SELECT action FROM app.audit WHERE run_id = %s", (queued["run"],))]
    assert "letter_failed" in actions


def claim_as(conn, draft):
    return conn.execute("UPDATE app.outbox SET status = 'sending' WHERE draft_id = %s", (draft,)).rowcount


def test_a_live_claim_cannot_be_taken_over(queued):
    """Two dispatchers, one claim. The second is refused while the lease runs."""
    with psycopg.connect(DSN("cw_dispatch"), autocommit=True) as a, psycopg.connect(DSN("cw_dispatch")) as b:
        assert claim_as(a, queued["draft"]) == 1
        with pytest.raises(psycopg.errors.CheckViolation, match="claimed by another"):
            claim_as(b, queued["draft"])


def test_control_without_a_lease_the_claim_is_taken_over(queued, no_lease):
    with psycopg.connect(DSN("cw_dispatch"), autocommit=True) as a, psycopg.connect(DSN("cw_dispatch")) as b:
        assert claim_as(a, queued["draft"]) == 1
        assert claim_as(b, queued["draft"]) == 1


@pytest.mark.parametrize("column, value", [("claimed_at", "2000-01-01"), ("attempts", "0"), ("sent_at", "2000-01-01")])
def test_dispatcher_cannot_write_bookkeeping(queued, column, value):
    with psycopg.connect(DSN("cw_dispatch")) as d, pytest.raises(psycopg.errors.InsufficientPrivilege):
        d.execute(f"UPDATE app.outbox SET {column} = %s WHERE draft_id = %s", (value, queued["draft"]))  # noqa: S608


def test_bookkeeping_is_set_by_the_database(queued, admin):
    """Even a role allowed to write the columns (the admin here) cannot backdate a claim through a move."""
    with psycopg.connect(DSN("cw_dispatch"), autocommit=True) as d:
        claim_as(d, queued["draft"])
    admin.execute(
        "UPDATE app.outbox SET status = 'failed', claimed_at = '2000-01-01', attempts = 0 WHERE draft_id = %s",
        (queued["draft"],),
    )
    admin.commit()
    row = admin.execute(
        "SELECT claimed_at, attempts FROM app.outbox WHERE draft_id = %s", (queued["draft"],)
    ).fetchone()
    assert row["attempts"] == 1 and row["claimed_at"].year > 2000


def test_sent_after_revocation_is_audited(queued, admin):
    with psycopg.connect(DSN("cw_dispatch"), autocommit=True) as d:
        claim_as(d, queued["draft"])
        uncleared(admin, queued["notes"])
        d.execute("UPDATE app.outbox SET status = 'sent' WHERE draft_id = %s", (queued["draft"],))
    actions = [r["action"] for r in admin.execute("SELECT action FROM app.audit WHERE run_id = %s", (queued["run"],))]
    assert "sent_after_revocation" in actions


class SlowSender(dispatch.FakeSender):
    """A sender that, while it is sending, lets something else happen: another dispatcher's pass."""

    def __init__(self, meanwhile):
        super().__init__()
        self.meanwhile = meanwhile

    def send(self, idempotency_key, case_id, body):
        self.meanwhile()
        super().send(idempotency_key, case_id, body)


def test_a_live_claim_is_never_held_by_another_dispatcher(queued, admin):
    """Clearance is withdrawn while A is sending; B's pass leaves A's live claim alone, and A's mark records the
    truth: the letter was sent, after its clearance was withdrawn."""
    other = []

    def revoke_then_dispatch():
        uncleared(admin, queued["notes"])
        other.append(dispatch.dispatch(DSN("cw_dispatch"), dispatch.FakeSender()))

    a = dispatch.dispatch(DSN("cw_dispatch"), SlowSender(revoke_then_dispatch))
    assert other[0].held == 0
    assert (a.sent, a.sent_after_hold) == (1, 0)
    assert status(admin, queued["draft"]) == "sent"
    rows = admin.execute("SELECT action, decision FROM app.audit WHERE run_id = %s", (queued["run"],)).fetchall()
    assert {"action": "sent_after_revocation", "decision": "no_longer_valid"} in rows
    assert not any(r["action"] == "letter_held" for r in rows)


def test_a_letter_held_after_its_claim_expired_is_recorded_as_sent(queued, admin, no_lease):
    """A's claim expires during a slow send and B holds the letter. The sender still accepted it from A, so A
    records it as sent after it was held."""
    other = []

    def revoke_then_dispatch():
        uncleared(admin, queued["notes"])
        other.append(dispatch.dispatch(DSN("cw_dispatch"), dispatch.FakeSender()))

    sender = SlowSender(revoke_then_dispatch)
    a = dispatch.dispatch(DSN("cw_dispatch"), sender)
    assert other[0].held == 1 and len(sender.delivered) == 1
    assert (a.sent, a.sent_after_hold) == (1, 1)
    assert status(admin, queued["draft"]) == "held"
    rows = admin.execute("SELECT action, decision FROM app.audit WHERE run_id = %s", (queued["run"],)).fetchall()
    assert {"action": "letter_held", "decision": "no_longer_valid"} in rows
    assert {"action": "sent_after_revocation", "decision": "sent_after_hold"} in rows


def test_a_claim_taken_over_is_marked_by_its_new_owner_only(queued, admin, no_lease):
    """A's claim expires during a slow send; B takes it over, sends with the same key and marks it. A's mark
    changes nothing and records nothing: the letter is sent, once."""
    other = []
    b_sender = dispatch.FakeSender()

    def dispatch_meanwhile():
        other.append(dispatch.dispatch(DSN("cw_dispatch"), b_sender))

    a_sender = SlowSender(dispatch_meanwhile)
    a = dispatch.dispatch(DSN("cw_dispatch"), a_sender)
    assert other[0].sent == 1 and (a.sent, a.sent_after_hold) == (1, 0)
    assert status(admin, queued["draft"]) == "sent"
    assert set(a_sender.delivered) == set(b_sender.delivered)  # the same idempotency key
    actions = [r["action"] for r in admin.execute("SELECT action FROM app.audit WHERE run_id = %s", (queued["run"],))]
    assert "sent_after_revocation" not in actions


def test_the_late_send_record_applies_only_to_a_held_letter(queued, admin):
    with psycopg.connect(DSN("cw_dispatch"), row_factory=dict_row, autocommit=True) as d:
        letter = d.execute("SELECT id FROM app.outbox WHERE draft_id = %s", (queued["draft"],)).fetchone()["id"]
        assert d.execute("SELECT app.record_sent_after_hold(%s) AS r", (letter,)).fetchone()["r"] is None
    with psycopg.connect(DSN("cw_app")) as app, pytest.raises(psycopg.errors.InsufficientPrivilege):
        app.execute("SELECT app.record_sent_after_hold(%s)", (letter,))


def test_a_letter_failed_by_another_dispatcher_after_a_takeover_is_recorded_as_sent(queued, admin, no_lease):
    """A's claim expires during a slow send; B takes it over and gives up on its own failing sender. A's send was
    accepted, so A records the letter as sent after it was marked failed."""

    class Down(dispatch.FakeSender):
        def send(self, idempotency_key, case_id, body):
            raise ConnectionError("provider down")

    other = []

    def dispatch_meanwhile():
        other.append(dispatch.dispatch(DSN("cw_dispatch"), Down(), max_attempts=2))

    a = dispatch.dispatch(DSN("cw_dispatch"), SlowSender(dispatch_meanwhile))
    assert other[0].failed == 1 and (a.sent, a.sent_after_hold) == (1, 1)
    assert status(admin, queued["draft"]) == "failed"
    rows = admin.execute("SELECT action, decision FROM app.audit WHERE run_id = %s", (queued["run"],)).fetchall()
    assert {"action": "sent_after_revocation", "decision": "sent_after_failure"} in rows


def test_a_late_send_is_recorded_once(queued, admin, no_lease):
    def revoke_then_dispatch():
        uncleared(admin, queued["notes"])
        dispatch.dispatch(DSN("cw_dispatch"), dispatch.FakeSender())

    dispatch.dispatch(DSN("cw_dispatch"), SlowSender(revoke_then_dispatch))
    with psycopg.connect(DSN("cw_dispatch"), row_factory=dict_row, autocommit=True) as d:
        letter = d.execute("SELECT id FROM app.outbox WHERE draft_id = %s", (queued["draft"],)).fetchone()["id"]
        assert d.execute("SELECT app.record_sent_after_hold(%s) AS r", (letter,)).fetchone()["r"] is None
    n = admin.execute(
        "SELECT count(*) FROM app.audit WHERE run_id = %s AND action = 'sent_after_revocation'", (queued["run"],)
    ).fetchone()["count"]
    assert n == 1
