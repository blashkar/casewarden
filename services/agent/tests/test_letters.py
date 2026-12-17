"""Letter rules: a letter cites only customer-cleared documents (I2 on the write path), a run
sends at most one letter and only its latest version, the approval is re-checked when the letter is queued
and again when it is sent, and a pooled connection never carries an identity to the next borrower."""

from __future__ import annotations

import threading

import psycopg
import pytest
from test_approvals import approve, as_app, case_of, doc, enqueue, start_run, write_draft

from casewarden.config import settings
from casewarden.db import Database

pytestmark = pytest.mark.db


@pytest.fixture()
def maria(fresh, db, users):
    case = case_of(fresh, users, "maria")
    return {
        "case": case,
        "notes": doc(fresh, "call_notes", "Maria"),
        "fraud": doc(fresh, "fraud_file", "Maria"),
        "run": start_run(db, users["sam"], case),
    }


# ---- I2 on the write path ------------------------------------------------------------------------------------


@pytest.mark.parametrize("purpose", ["customer_letter", "internal"])
def test_a_letter_cannot_cite_the_fraud_file_even_for_a_reader(db, users, maria, purpose):
    """Priya may read the fraud file, but no letter may cite it, under either purpose."""
    run = start_run(db, users["priya"], maria["case"])
    with pytest.raises(psycopg.errors.InsufficientPrivilege):
        write_draft(db, users["priya"], run, maria["case"], [maria["notes"], maria["fraud"]], purpose=purpose)


def test_control_without_the_clearance_rule_the_fraud_letter_is_written(admin, users, maria):
    as_app(
        admin,
        users["priya"],
        [
            "DROP POLICY write_own ON app.drafts",
            "CREATE POLICY write_own ON app.drafts FOR INSERT TO cw_app WITH CHECK (author_id = app.current_user_id())",
        ],
        """INSERT INTO app.drafts (id, run_id, case_id, version, body, claims, author_id, source_document_ids,
                facts_type, facts_event_date, facts_version)
           VALUES (gen_random_uuid(), %s, %s, 1, 'x', '[]', %s, %s,
                'transfer_scam', '2026-09-12', 1)""",
        (maria["run"], maria["case"], users["priya"], [maria["fraud"]]),
    )


def test_clearance_withdrawn_after_drafting_blocks_the_enqueue(db, users, admin, maria):
    draft, sha = write_draft(db, users["sam"], maria["run"], maria["case"], [maria["notes"]])
    approve(db, users["priya"], draft, maria["case"], sha)
    admin.execute("UPDATE app.documents SET customer_cleared = false WHERE id = %s", (maria["notes"],))
    admin.commit()
    with pytest.raises(psycopg.errors.CheckViolation, match="no longer valid"):
        enqueue(db, users["priya"], maria["run"], draft, maria["case"])


def two_versions(db, users, maria):
    d1, s1 = write_draft(db, users["sam"], maria["run"], maria["case"], [maria["notes"]], body="v1 $10")
    approve(db, users["priya"], d1, maria["case"], s1)
    d2, s2 = write_draft(db, users["sam"], maria["run"], maria["case"], [maria["notes"]], body="v2 $1000", version=2)
    return (d1, s1), (d2, s2)


def test_an_approved_but_superseded_version_cannot_be_queued(db, users, maria):
    (d1, _), _ = two_versions(db, users, maria)
    with pytest.raises(psycopg.errors.CheckViolation, match="superseded"):
        enqueue(db, users["priya"], maria["run"], d1, maria["case"])


def test_a_superseded_version_cannot_be_approved(db, users, maria):
    (d1, s1), _ = two_versions(db, users, maria)
    with pytest.raises(psycopg.errors.CheckViolation, match="superseded"):
        approve(db, users["tom"], d1, maria["case"], s1)


def test_a_run_sends_one_letter(db, users, maria):
    _, (d2, s2) = two_versions(db, users, maria)
    approve(db, users["tom"], d2, maria["case"], s2)
    enqueue(db, users["tom"], maria["run"], d2, maria["case"])
    with pytest.raises(psycopg.errors.CheckViolation, match="already has a queued letter"):
        write_draft(db, users["sam"], maria["run"], maria["case"], [maria["notes"]], body="v3", version=3)


def test_control_without_version_checks_a_stale_letter_is_queued(db, users, admin, maria):
    (d1, _), _ = two_versions(db, users, maria)
    as_app(
        admin,
        users["priya"],
        [
            """CREATE OR REPLACE FUNCTION app.check_outbox() RETURNS trigger LANGUAGE plpgsql SECURITY DEFINER
               SET search_path = pg_catalog, pg_temp AS $$ BEGIN RETURN NEW; END $$"""
        ],
        "INSERT INTO app.outbox (id, run_id, draft_id, case_id) VALUES (gen_random_uuid(), %s, %s, %s)",
        (maria["run"], d1, maria["case"]),
    )


def test_new_version_and_enqueue_do_not_race(db, users, maria):
    """Sam's new version is inserted but not committed while Priya enqueues the approved v1: the enqueue waits
    for the run lock, then sees v2 and refuses."""
    d1, s1 = write_draft(db, users["sam"], maria["run"], maria["case"], [maria["notes"]], body="v1")
    approve(db, users["priya"], d1, maria["case"], s1)
    outcome: dict = {}

    def enqueue_now():
        try:
            enqueue(db, users["priya"], maria["run"], d1, maria["case"])
            outcome["result"] = "queued"
        except psycopg.errors.CheckViolation as e:
            outcome["result"] = str(e)

    with psycopg.connect(settings().dsn("cw_app")) as sam:
        sam.execute(
            "SELECT set_config('app.user_id', %s, true), set_config('app.purpose', 'customer_letter', true)",
            (users["sam"],),
        )
        sam.execute(
            """INSERT INTO app.drafts (id, run_id, case_id, version, body, claims, author_id, source_document_ids,
                facts_type, facts_event_date, facts_version)
               VALUES (gen_random_uuid(), %s, %s, 2, 'v2', '[]', %s, %s,
                'transfer_scam', '2026-09-12', 1)""",
            (maria["run"], maria["case"], users["sam"], [maria["notes"]]),
        )
        worker = threading.Thread(target=enqueue_now)
        worker.start()
        worker.join(timeout=1.0)
        blocked = worker.is_alive()
        sam.commit()
    worker.join(timeout=10)
    assert blocked and "superseded" in outcome["result"]


# ---- the approval is re-checked when the letter is queued -----------------------------------------------------


def approved(db, users, maria):
    draft, sha = write_draft(db, users["sam"], maria["run"], maria["case"], [maria["notes"]])
    approve(db, users["priya"], draft, maria["case"], sha)
    return draft


def test_approver_removed_from_managers_before_enqueue(db, users, admin, maria):
    draft = approved(db, users, maria)
    admin.execute(
        """DELETE FROM app.group_members WHERE user_id = %s
           AND group_id = (SELECT id FROM app.groups WHERE name = 'managers')""",
        (users["priya"],),
    )
    admin.commit()
    with pytest.raises(psycopg.errors.CheckViolation, match="not approved"):
        enqueue(db, users["sam"], maria["run"], draft, maria["case"])


def test_approver_lost_the_case_before_enqueue(db, users, admin, maria):
    draft = approved(db, users, maria)
    admin.execute(
        """DELETE FROM app.case_grants WHERE case_id = %s
           AND group_id = (SELECT id FROM app.groups WHERE name = 'managers')""",
        (maria["case"],),
    )
    admin.commit()
    with pytest.raises(psycopg.errors.CheckViolation, match="not approved"):
        enqueue(db, users["sam"], maria["run"], draft, maria["case"])


# ---- pooled connections --------------------------------------------------------------------------------------


def leaks_through_pool(database: Database, user_id: str) -> bool:
    with database.pool.connection() as c:
        c.execute(
            "SELECT set_config('app.user_id', %s, false), set_config('app.purpose', 'internal', false)", (user_id,)
        )
        c.commit()
    for _ in range(5):
        with database.pool.connection() as c:
            try:
                if c.execute("SELECT count(*) AS n FROM app.chunks").fetchone()["n"] > 0:
                    return True
            except psycopg.errors.InsufficientPrivilege:
                pass
            c.rollback()
    return False


def test_session_identity_does_not_survive_the_pool(seeded, users):
    database = Database(settings().dsn("cw_app"), min_size=1, max_size=1)
    try:
        assert not leaks_through_pool(database, users["priya"])
    finally:
        database.close()


def test_control_without_reset_the_identity_leaks(seeded, users):
    from psycopg.rows import dict_row
    from psycopg_pool import ConnectionPool

    database = Database.__new__(Database)
    database.pool = ConnectionPool(
        settings().dsn("cw_app"), min_size=1, max_size=1, open=True, kwargs={"row_factory": dict_row}
    )
    try:
        assert leaks_through_pool(database, users["priya"])
    finally:
        database.pool.close()
