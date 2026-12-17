"""Confirmed facts are attributable and audited, and a letter goes out only while the case's facts are still
the ones it was written from (ADR-0007)."""

from __future__ import annotations

import psycopg
import pytest
from test_approvals import approve, case_of, doc, enqueue, start_run, write_draft

from casewarden import dispatch
from casewarden.config import settings

pytestmark = pytest.mark.db


@pytest.fixture()
def maria(fresh, db, users):
    case = case_of(fresh, users, "maria")
    run = start_run(db, users["sam"], case)  # sam confirms transfer_scam, 2026-09-12
    draft, sha = write_draft(db, users["sam"], run, case, [doc(fresh, "call_notes", "Maria")])
    return {"case": case, "run": run, "draft": draft, "sha": sha}


def change_facts(db, user_id, case, kind="account_fees", when="2026-07-02"):
    with db.as_user(user_id) as conn:
        conn.execute(
            "UPDATE app.complaints SET confirmed_type = %s, confirmed_event_date = %s WHERE case_id = %s",
            (kind, when, case),
        )


def test_confirmation_records_who_and_when(maria, admin, users):
    row = admin.execute("SELECT confirmed_by, confirmed_at FROM app.complaints WHERE case_id = %s", (maria["case"],))
    row = row.fetchone()
    assert str(row["confirmed_by"]) == users["sam"] and row["confirmed_at"] is not None


@pytest.mark.parametrize("column, value", [("confirmed_by", None), ("confirmed_at", "2000-01-01")])
def test_who_and_when_cannot_be_written_by_the_caller(maria, db, users, column, value):
    with pytest.raises(psycopg.errors.InsufficientPrivilege), db.as_user(users["dana"]) as conn:
        conn.execute(f"UPDATE app.complaints SET {column} = %s WHERE case_id = %s", (value, maria["case"]))  # noqa: S608


def test_a_change_is_audited_with_old_and_new_values(maria, db, users, admin):
    change_facts(db, users["dana"], maria["case"])
    rows = admin.execute(
        "SELECT actor, decision FROM app.audit WHERE action = 'facts_confirmed' AND case_id = %s ORDER BY id",
        (maria["case"],),
    ).fetchall()
    assert str(rows[-1]["actor"]) == users["dana"]
    assert rows[-1]["decision"] == "transfer_scam 2026-09-12 -> account_fees 2026-07-02"
    row = admin.execute("SELECT confirmed_by FROM app.complaints WHERE case_id = %s", (maria["case"],)).fetchone()
    assert str(row["confirmed_by"]) == users["dana"]


def test_no_draft_before_the_facts_are_confirmed(fresh, db, users):
    jon = case_of(fresh, users, "jon")
    run_id = "00000000-0000-0000-0000-00000000a001"
    with db.as_user(users["sam"]) as conn:
        conn.execute(
            """INSERT INTO app.runs (id, case_id, owner_id, thread_id, workflow, status, started_by)
               VALUES (%s, %s, %s, %s, 'complaint', 'running', %s)""",
            (run_id, jon, users["sam"], run_id, users["sam"]),
        )
    with pytest.raises(psycopg.errors.CheckViolation, match="not confirmed"):
        write_draft(db, users["sam"], run_id, jon, [doc(fresh, "call_notes", "Jon")])


def test_facts_changed_after_the_draft_block_the_enqueue(maria, db, users):
    change_facts(db, users["dana"], maria["case"])
    approve(db, users["priya"], maria["draft"], maria["case"], maria["sha"])
    with pytest.raises(psycopg.errors.CheckViolation, match="no longer valid"):
        enqueue(db, users["priya"], maria["run"], maria["draft"], maria["case"])


def test_facts_changed_after_approval_block_the_enqueue(maria, db, users):
    approve(db, users["priya"], maria["draft"], maria["case"], maria["sha"])
    change_facts(db, users["dana"], maria["case"])
    with pytest.raises(psycopg.errors.CheckViolation, match="no longer valid"):
        enqueue(db, users["priya"], maria["run"], maria["draft"], maria["case"])


def test_facts_changed_after_queueing_hold_the_letter(maria, db, users, admin):
    approve(db, users["priya"], maria["draft"], maria["case"], maria["sha"])
    enqueue(db, users["priya"], maria["run"], maria["draft"], maria["case"])
    change_facts(db, users["dana"], maria["case"])
    sender = dispatch.FakeSender()
    report = dispatch.dispatch(settings().dsn("cw_dispatch"), sender)
    assert (report.held, sender.calls) == (1, 0)


def test_control_without_the_facts_check_a_stale_letter_is_queued(maria, db, users, admin):
    approve(db, users["priya"], maria["draft"], maria["case"], maria["sha"])
    change_facts(db, users["dana"], maria["case"])
    with admin.transaction(force_rollback=True):
        admin.execute(
            """CREATE OR REPLACE FUNCTION app.letter_still_valid(draft uuid) RETURNS boolean LANGUAGE sql STABLE
               SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
               SELECT app.letter_sources_ok(d.case_id, d.source_document_ids) FROM app.drafts d WHERE d.id = draft $$"""
        )
        admin.execute("SET LOCAL ROLE cw_app")
        admin.execute(
            "SELECT set_config('app.user_id', %s, true), set_config('app.purpose', 'internal', true)",
            (users["priya"],),
        )
        admin.execute(
            "INSERT INTO app.outbox (id, run_id, draft_id, case_id) VALUES (gen_random_uuid(), %s, %s, %s)",
            (maria["run"], maria["draft"], maria["case"]),
        )


def test_control_without_the_trigger_a_change_is_silent(maria, db, users, admin):
    with admin.transaction(force_rollback=True):
        admin.execute("DROP TRIGGER complaints_facts ON app.complaints")
        before = admin.execute("SELECT count(*) FROM app.audit WHERE action = 'facts_confirmed'").fetchone()["count"]
        admin.execute("UPDATE app.complaints SET confirmed_type = 'other' WHERE case_id = %s", (maria["case"],))
        after = admin.execute("SELECT count(*) FROM app.audit WHERE action = 'facts_confirmed'").fetchone()["count"]
    assert before == after


def test_the_draft_records_the_facts_it_was_rendered_from(maria, admin):
    row = admin.execute(
        "SELECT facts_type, facts_event_date, facts_version FROM app.drafts WHERE id = %s", (maria["draft"],)
    ).fetchone()
    assert (row["facts_type"], str(row["facts_event_date"]), row["facts_version"]) == (
        "transfer_scam",
        "2026-09-12",
        1,
    )


@pytest.mark.parametrize(
    "stated", [("other", "2026-09-12", 1), ("transfer_scam", "2001-01-01", 1), ("transfer_scam", "2026-09-12", 0)]
)
def test_stale_or_wrong_stated_facts_are_refused(fresh, db, users, maria, stated):
    with pytest.raises(psycopg.errors.CheckViolation, match="facts changed while drafting"):
        with db.as_user(users["sam"], "customer_letter") as conn:
            conn.execute(
                """INSERT INTO app.drafts (id, run_id, case_id, version, body, claims, author_id,
                                           source_document_ids, facts_type, facts_event_date, facts_version)
                   VALUES (gen_random_uuid(), %s, %s, 2, 'x', '[]', %s, %s, %s, %s, %s)""",
                (maria["run"], maria["case"], users["sam"], [doc(fresh, "call_notes", "Maria")], *stated),
            )


def test_a_change_and_its_revert_still_void_the_letter(maria, db, users):
    """A -> B -> A: the values match again, but the version does not, so the old approval does not come back."""
    approve(db, users["priya"], maria["draft"], maria["case"], maria["sha"])
    change_facts(db, users["dana"], maria["case"])
    change_facts(db, users["dana"], maria["case"], "transfer_scam", "2026-09-12")
    with pytest.raises(psycopg.errors.CheckViolation, match="no longer valid"):
        enqueue(db, users["priya"], maria["run"], maria["draft"], maria["case"])


# ---- the race between rendering and inserting ------------------------------------------------------------


def run_with_change_while_drafting(db, users, case, check_draft_sql=None, admin=None):
    """Sam's draft node renders the letter from 2026-06-30; before it inserts, Dana corrects the date."""
    from datetime import date

    from casewarden.checkpoints import postgres_checkpointer
    from casewarden.embed import HashEmbedder
    from casewarden.models import FakeModel
    from casewarden.service import Service

    fired = []

    def fault(point):
        if point == "model_cited:rendered" and not fired:
            fired.append(point)
            change_facts(db, users["dana"], case, "transfer_scam", "2026-07-02")

    service = Service(db, FakeModel(), HashEmbedder(), postgres_checkpointer(settings().dsn("cw_checkpoint")), fault)
    view = service.start_complaint(users["sam"], case)
    view = service.confirm_facts(users["sam"], view.run_id, "transfer_scam", date(2026, 6, 30))
    assert fired
    return service, view


def test_a_change_while_drafting_makes_the_node_redraft_from_the_new_facts(fresh, db, users, admin):
    case = case_of(fresh, users, "maria")
    service, view = run_with_change_while_drafting(db, users, case)
    assert view.waiting_for == "approve"
    draft = service.draft_text(users["sam"], view.run_id)
    assert "on 2 July 2026" in draft["body"] and "30 June 2026" not in draft["body"]
    row = admin.execute(
        "SELECT count(*) AS n, max(facts_event_date)::text AS d FROM app.drafts WHERE run_id = %s", (view.run_id,)
    ).fetchone()
    assert (row["n"], row["d"]) == (1, "2026-07-02")


def test_control_copying_the_facts_records_ones_the_body_never_used(fresh, db, users, admin):
    """Control: a trigger that copies the current facts at insert. The body says 06-30 and the snapshot 07-02."""
    original = admin.execute("SELECT pg_get_functiondef('app.check_draft'::regproc) AS d").fetchone()["d"]
    admin.execute(
        """CREATE OR REPLACE FUNCTION app.check_draft() RETURNS trigger LANGUAGE plpgsql SECURITY DEFINER
           SET search_path = pg_catalog, pg_temp AS $$
           DECLARE k record;
           BEGIN
               SELECT c.confirmed_type, c.confirmed_event_date, c.facts_version INTO k
               FROM app.complaints c WHERE c.case_id = NEW.case_id;
               NEW.facts_type := k.confirmed_type;
               NEW.facts_event_date := k.confirmed_event_date;
               NEW.facts_version := k.facts_version;
               RETURN NEW;
           END $$"""
    )
    admin.commit()
    try:
        case = case_of(fresh, users, "maria")
        service, view = run_with_change_while_drafting(db, users, case)
        draft = service.draft_text(users["sam"], view.run_id)
        snapshot = admin.execute(
            "SELECT facts_event_date::text AS d FROM app.drafts WHERE run_id = %s", (view.run_id,)
        ).fetchone()["d"]
        assert "on 30 June 2026" in draft["body"] and snapshot == "2026-07-02"
    finally:
        admin.execute(original)
        admin.commit()


def policy(fresh, title_part, valid_from):
    return next(
        d["id"]
        for d in fresh["documents"]
        if d["kind"] == "policy" and title_part in d["title"] and str(d["valid_from"]) == valid_from
    )


def test_a_draft_may_not_quote_a_policy_version_not_in_force_on_its_facts_date(fresh, db, users):
    """The facts say 12 September; the version that ended on 30 June is refused, the one in force is accepted."""
    case = case_of(fresh, users, "maria")
    run = start_run(db, users["sam"], case)
    old, current = policy(fresh, "Scam", "2025-01-01"), policy(fresh, "Scam", "2026-07-01")
    with pytest.raises(psycopg.errors.CheckViolation, match="not in force"):
        write_draft(db, users["sam"], run, case, [old])
    write_draft(db, users["sam"], run, case, [current])
