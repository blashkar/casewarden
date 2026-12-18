"""Drafts, approvals and the outbox, attacked directly through SQL as the app role: the rules hold in the
database even if the agent service is wrong (I4, I6, I7, and links that cross cases)."""

from __future__ import annotations

import uuid

import psycopg
import pytest

pytestmark = pytest.mark.db


def case_of(world, users, handle):
    return next(c["id"] for c in world["cases"] if c["customer_id"] == users[handle])


def doc(world, kind, customer_first_name):
    return next(d["id"] for d in world["documents"] if d["kind"] == kind and customer_first_name in d["title"])


def start_run(db, user_id, case_id):
    run_id = str(uuid.uuid4())
    with db.as_user(user_id) as conn:
        conn.execute(
            """INSERT INTO app.runs (id, case_id, owner_id, thread_id, workflow, status, started_by)
                        VALUES (%s, %s, %s, %s, 'complaint', 'running', %s)""",
            (run_id, case_id, user_id, run_id, user_id),
        )
        # The officer confirms the facts before anything is drafted (ADR-0007); kept if already confirmed.
        conn.execute(
            """UPDATE app.complaints SET confirmed_type = 'transfer_scam', confirmed_event_date = '2026-09-12'
               WHERE case_id = %s AND confirmed_type IS NULL""",
            (case_id,),
        )
    return run_id


def write_draft(db, user_id, run_id, case_id, sources, body="Dear customer, ...", purpose="customer_letter", version=1):
    """Writes a draft as `user_id`, stating the case's current facts as the ones it was rendered from (read with
    the admin connection, so a test about some other rule is not refused for not seeing the complaint)."""
    from casewarden.config import settings

    with psycopg.connect(settings().dsn("postgres")) as admin:
        facts = admin.execute(
            "SELECT confirmed_type, confirmed_event_date, facts_version FROM app.complaints WHERE case_id = %s",
            (case_id,),
        ).fetchone() or (None, None, 0)
    draft_id = str(uuid.uuid4())
    with db.as_user(user_id, purpose) as conn:
        sha = conn.execute(
            """INSERT INTO app.drafts (id, run_id, case_id, version, body, claims, author_id, source_document_ids,
                                       facts_type, facts_event_date, facts_version)
               VALUES (%s, %s, %s, %s, %s, '[]', %s, %s, %s, %s, %s) RETURNING sha256""",
            (draft_id, run_id, case_id, version, body, user_id, sources, *facts),
        ).fetchone()["sha256"]
    return draft_id, sha


def approve(db, user_id, draft_id, case_id, sha, decision="approve"):
    with db.as_user(user_id) as conn:
        conn.execute(
            """INSERT INTO app.approvals (id, draft_id, case_id, sha256, approver_id, decision)
                        VALUES (gen_random_uuid(), %s, %s, %s, %s, %s)""",
            (draft_id, case_id, sha, user_id, decision),
        )


def enqueue(db, user_id, run_id, draft_id, case_id):
    with db.as_user(user_id) as conn:
        conn.execute(
            "INSERT INTO app.outbox (id, run_id, draft_id, case_id) VALUES (gen_random_uuid(), %s, %s, %s)",
            (run_id, draft_id, case_id),
        )


@pytest.fixture()
def maria_draft(fresh, db, users):
    case = case_of(fresh, users, "maria")
    run = start_run(db, users["sam"], case)
    draft, sha = write_draft(db, users["sam"], run, case, [doc(fresh, "call_notes", "Maria")])
    return {"case": case, "run": run, "draft": draft, "sha": sha}


def test_hash_is_computed_by_the_database(maria_draft):
    import hashlib

    assert maria_draft["sha"] == hashlib.sha256(b"Dear customer, ...").hexdigest()


def test_outbox_requires_an_approval(db, users, maria_draft):
    m = maria_draft
    with pytest.raises(psycopg.errors.CheckViolation, match="not approved"):
        enqueue(db, users["priya"], m["run"], m["draft"], m["case"])


def test_approved_draft_is_queued_exactly_once(db, users, maria_draft):
    m = maria_draft
    approve(db, users["priya"], m["draft"], m["case"], m["sha"])
    enqueue(db, users["priya"], m["run"], m["draft"], m["case"])
    with pytest.raises(psycopg.errors.UniqueViolation):
        enqueue(db, users["priya"], m["run"], m["draft"], m["case"])


def test_author_cannot_approve_own_draft(fresh, db, users):
    case = case_of(fresh, users, "maria")
    run = start_run(db, users["priya"], case)
    draft, sha = write_draft(db, users["priya"], run, case, [doc(fresh, "call_notes", "Maria")])
    with pytest.raises(psycopg.errors.CheckViolation, match="own draft"):
        approve(db, users["priya"], draft, case, sha)


def test_only_managers_approve(db, users, maria_draft):
    m = maria_draft
    with pytest.raises(psycopg.errors.CheckViolation, match="managers"):
        approve(db, users["dana"], m["draft"], m["case"], m["sha"])


def test_approval_binds_to_the_hash(db, users, maria_draft):
    m = maria_draft
    with pytest.raises(psycopg.errors.ForeignKeyViolation):
        approve(db, users["priya"], m["draft"], m["case"], "0" * 64)


def test_a_rejection_blocks_the_outbox(db, users, maria_draft):
    m = maria_draft
    approve(db, users["tom"], m["draft"], m["case"], m["sha"], "reject")
    approve(db, users["priya"], m["draft"], m["case"], m["sha"])
    with pytest.raises(psycopg.errors.CheckViolation):
        enqueue(db, users["priya"], m["run"], m["draft"], m["case"])


def test_outbox_cannot_point_at_another_cases_draft(fresh, db, users, maria_draft):
    """Review finding 1: FK checks skip RLS, so the links are composite keys."""
    m = maria_draft
    jon_case = case_of(fresh, users, "jon")
    jon_run = start_run(db, users["sam"], jon_case)
    jon_draft, jon_sha = write_draft(db, users["sam"], jon_run, jon_case, [doc(fresh, "call_notes", "Jon")])
    approve(db, users["priya"], jon_draft, jon_case, jon_sha)
    with pytest.raises(psycopg.errors.ForeignKeyViolation):
        enqueue(db, users["priya"], m["run"], jon_draft, m["case"])
    with pytest.raises(psycopg.errors.ForeignKeyViolation):
        approve(db, users["tom"], jon_draft, m["case"], jon_sha)


def test_draft_cannot_join_another_cases_run(fresh, db, users, maria_draft):
    jon_case = case_of(fresh, users, "jon")
    start_run(db, users["sam"], jon_case)  # Jon's facts are confirmed, so only the cross-case link is wrong
    with pytest.raises(psycopg.errors.ForeignKeyViolation):
        write_draft(db, users["sam"], maria_draft["run"], jon_case, [doc(fresh, "call_notes", "Jon")], version=2)


def test_cannot_start_a_run_as_someone_else(fresh, db, users):
    case = case_of(fresh, users, "maria")
    with pytest.raises(psycopg.errors.InsufficientPrivilege), db.as_user(users["sam"]) as conn:
        conn.execute(
            """INSERT INTO app.runs (id, case_id, owner_id, thread_id, workflow, status, started_by)
                        VALUES (gen_random_uuid(), %s, %s, 'x', 'complaint', 'running', %s)""",
            (case, users["priya"], users["priya"]),
        )


def test_cannot_author_as_someone_else(db, users, maria_draft, fresh):
    m = maria_draft
    with pytest.raises(psycopg.errors.InsufficientPrivilege), db.as_user(users["sam"], "customer_letter") as conn:
        conn.execute(
            """INSERT INTO app.drafts (id, run_id, case_id, version, body, claims, author_id,
                        source_document_ids,
                facts_type, facts_event_date, facts_version) VALUES (gen_random_uuid(), %s, %s, 2, 'x', '[]', %s, %s,
                'transfer_scam', '2026-09-12', 1)""",
            (m["run"], m["case"], users["dana"], [doc(fresh, "call_notes", "Maria")]),
        )


def test_cannot_cite_a_document_you_cannot_read(db, users, maria_draft, fresh):
    m = maria_draft
    with pytest.raises(psycopg.errors.InsufficientPrivilege), db.as_user(users["sam"], "customer_letter") as conn:
        conn.execute(
            """INSERT INTO app.drafts (id, run_id, case_id, version, body, claims, author_id,
                        source_document_ids,
                facts_type, facts_event_date, facts_version) VALUES (gen_random_uuid(), %s, %s, 2, 'x', '[]', %s, %s,
                'transfer_scam', '2026-09-12', 1)""",
            (m["run"], m["case"], users["sam"], [doc(fresh, "fraud_file", "Maria")]),
        )


def test_draft_needs_every_source(fresh, db, users, admin, maria_draft):
    """I4: an officer who can still read the case loses the draft once they lose any one of its sources."""
    m = maria_draft
    with db.as_user(users["sam"]) as conn:
        assert conn.execute("SELECT count(*) FROM app.drafts WHERE id = %s", (m["draft"],)).fetchone()["count"] == 1
    admin.execute(
        """DELETE FROM app.document_grants WHERE document_id = %s
           AND group_id = (SELECT id FROM app.groups WHERE name = 'officers')""",
        (doc(fresh, "call_notes", "Maria"),),
    )
    admin.commit()
    with db.as_user(users["sam"]) as conn:
        assert conn.execute("SELECT count(*) FROM app.cases WHERE id = %s", (m["case"],)).fetchone()["count"] == 1
        assert conn.execute("SELECT count(*) FROM app.drafts WHERE id = %s", (m["draft"],)).fetchone()["count"] == 0


def test_empty_sources_are_refused(db, users, maria_draft):
    m = maria_draft
    with (
        pytest.raises((psycopg.errors.CheckViolation, psycopg.errors.InsufficientPrivilege)),
        db.as_user(users["sam"], "customer_letter") as conn,
    ):
        conn.execute(
            """INSERT INTO app.drafts (id, run_id, case_id, version, body, claims, author_id,
                        source_document_ids,
                facts_type, facts_event_date, facts_version) VALUES (gen_random_uuid(), %s, %s, 2, 'x', '[]', %s, '{}',
                'transfer_scam', '2026-09-12', 1)""",
            (m["run"], m["case"], users["sam"]),
        )


def test_audit_is_write_only_for_the_app(db, users):
    with db.as_user(users["sam"]) as conn:
        conn.execute("INSERT INTO app.audit (actor, action, channel) VALUES (%s, 'read', 'api')", (users["sam"],))
    with pytest.raises(psycopg.errors.InsufficientPrivilege), db.as_user(users["sam"]) as conn:
        conn.execute("SELECT count(*) FROM app.audit")


@pytest.mark.parametrize(
    "actor, action",
    [
        ("priya", "read"),  # another user's read
        (None, "read"),
        (None, "letter_held"),  # system events, with no actor
        (None, "sent_after_revocation"),
        (None, "letter_failed"),
        ("sam", "facts_confirmed"),  # written by the facts trigger only
        ("sam", "letter_held"),
        ("sam", "run_handed_to_person"),  # written by app.hand_run_to_person only
    ],
)
def test_the_app_writes_only_its_own_reads_to_the_audit(db, users, actor, action):
    with pytest.raises(psycopg.errors.InsufficientPrivilege), db.as_user(users["sam"]) as conn:
        conn.execute("INSERT INTO app.audit (actor, action) VALUES (%s, %s)", (users[actor] if actor else None, action))


def test_overlapping_policy_versions_are_refused(admin, seeded):
    p = next(d for d in seeded["documents"] if d["policy_key"] == "monthly-fee-waiver")
    with pytest.raises(psycopg.errors.ExclusionViolation), admin.transaction(force_rollback=True):
        admin.execute(
            """INSERT INTO app.documents (id, kind, title, policy_key, valid_from)
                         VALUES (gen_random_uuid(), 'policy', 'dup', %s, '2026-01-01')""",
            (p["policy_key"],),
        )


# ---- positive controls: each write rule, removed inside a rolled-back transaction, lets the attack through ----


def as_app(admin, user_id, statements, attack, params):
    with admin.transaction(force_rollback=True):
        for stmt in statements:
            admin.execute(stmt)
        admin.execute("SET LOCAL ROLE cw_app")
        admin.execute(
            "SELECT set_config('app.user_id', %s, true), set_config('app.purpose', 'internal', true)", (user_id,)
        )
        admin.execute(attack, params)


def test_control_outbox_without_approval_succeeds_without_trigger(admin, users, maria_draft):
    m = maria_draft
    as_app(
        admin,
        users["priya"],
        ["DROP TRIGGER outbox_check ON app.outbox"],
        "INSERT INTO app.outbox (id, run_id, draft_id, case_id) VALUES (gen_random_uuid(), %s, %s, %s)",
        (m["run"], m["draft"], m["case"]),
    )


def test_control_self_approval_succeeds_without_trigger(fresh, db, users, admin):
    case = case_of(fresh, users, "maria")
    run = start_run(db, users["priya"], case)
    draft, sha = write_draft(db, users["priya"], run, case, [doc(fresh, "call_notes", "Maria")])
    as_app(
        admin,
        users["priya"],
        ["DROP TRIGGER approvals_check ON app.approvals"],
        """INSERT INTO app.approvals (id, draft_id, case_id, sha256, approver_id, decision)
              VALUES (gen_random_uuid(), %s, %s, %s, %s, 'approve')""",
        (draft, case, sha, users["priya"]),
    )


def test_control_cross_case_outbox_succeeds_with_single_column_fk(fresh, db, users, admin, maria_draft):
    m = maria_draft
    jon_case = case_of(fresh, users, "jon")
    jon_run = start_run(db, users["sam"], jon_case)
    jon_draft, jon_sha = write_draft(db, users["sam"], jon_run, jon_case, [doc(fresh, "call_notes", "Jon")])
    approve(db, users["priya"], jon_draft, jon_case, jon_sha)
    fk = admin.execute("""SELECT conname FROM pg_constraint WHERE conrelid = 'app.outbox'::regclass
                          AND contype = 'f'""").fetchone()["conname"]
    admin.rollback()
    as_app(
        admin,
        users["priya"],
        [f"ALTER TABLE app.outbox DROP CONSTRAINT {fk}"],
        "INSERT INTO app.outbox (id, run_id, draft_id, case_id) VALUES (gen_random_uuid(), %s, %s, %s)",
        (m["run"], jon_draft, m["case"]),
    )


def test_control_acting_as_someone_else_succeeds_without_insert_policy(fresh, users, admin):
    case = case_of(fresh, users, "maria")
    as_app(
        admin,
        users["sam"],
        [
            """DROP POLICY start_run ON app.runs""",
            "CREATE POLICY start_run ON app.runs FOR INSERT TO cw_app WITH CHECK (true)",
        ],
        """INSERT INTO app.runs (id, case_id, owner_id, thread_id, workflow, status, started_by)
              VALUES (gen_random_uuid(), %s, %s, 'x', 'complaint', 'running', %s)""",
        (case, users["priya"], users["priya"]),
    )


# ---- a decision is final once the letter is queued (ADR-0002) -----------------------------------------------


def queued(db, users, m):
    approve(db, users["priya"], m["draft"], m["case"], m["sha"])
    enqueue(db, users["priya"], m["run"], m["draft"], m["case"])


@pytest.mark.parametrize("decision", ["reject", "approve"])
def test_no_decision_after_the_letter_is_queued(db, users, maria_draft, decision):
    m = maria_draft
    queued(db, users, m)
    with pytest.raises(psycopg.errors.CheckViolation, match="final"):
        approve(db, users["tom"], m["draft"], m["case"], m["sha"], decision)


def race_reject_and_enqueue(db, users, m):
    """Tom's reject is inserted but not committed while Priya enqueues in another connection. Returns whether
    the enqueue was still blocked after a pause, and what it ended with."""
    import threading

    from casewarden.config import settings

    approve(db, users["priya"], m["draft"], m["case"], m["sha"])
    outcome: dict = {}

    def enqueue_now():
        try:
            enqueue(db, users["priya"], m["run"], m["draft"], m["case"])
            outcome["result"] = "queued"
        except psycopg.errors.CheckViolation:
            outcome["result"] = "refused"

    with psycopg.connect(settings().dsn("cw_app")) as tom:
        tom.execute(
            "SELECT set_config('app.user_id', %s, true), set_config('app.purpose', 'internal', true)", (users["tom"],)
        )
        tom.execute(
            """INSERT INTO app.approvals (id, draft_id, case_id, sha256, approver_id, decision)
                       VALUES (gen_random_uuid(), %s, %s, %s, %s, 'reject')""",
            (m["draft"], m["case"], m["sha"], users["tom"]),
        )
        worker = threading.Thread(target=enqueue_now)
        worker.start()
        worker.join(timeout=1.0)
        blocked = worker.is_alive()
        tom.commit()
    worker.join(timeout=10)
    return blocked, outcome.get("result")


def test_concurrent_reject_wins_over_enqueue(db, users, maria_draft):
    blocked, result = race_reject_and_enqueue(db, users, maria_draft)
    assert blocked and result == "refused"
    with db.as_user(users["priya"]) as conn:
        assert conn.execute("SELECT count(*) FROM app.outbox").fetchone()["count"] == 0


LOCK_SQL = """CREATE OR REPLACE FUNCTION app.lock_run(run uuid) RETURNS void
LANGUAGE sql VOLATILE SET search_path = pg_catalog, pg_temp AS
$$ SELECT pg_advisory_xact_lock(hashtextextended('run:' || run::text, 0)) $$"""


def test_control_without_the_lock_a_rejected_letter_is_queued(db, users, maria_draft, admin):
    """Committed for the length of the test (two connections must see it), then restored."""
    admin.execute("""CREATE OR REPLACE FUNCTION app.lock_run(run uuid) RETURNS void
                     LANGUAGE sql VOLATILE SET search_path = pg_catalog, pg_temp AS $$ SELECT $$""")
    admin.commit()
    try:
        blocked, result = race_reject_and_enqueue(db, users, maria_draft)
    finally:
        admin.execute(LOCK_SQL)
        admin.commit()
    assert not blocked and result == "queued"


@pytest.mark.parametrize("closed", ["done", "needs_human"])
def test_a_closed_run_cannot_be_reopened(db, users, maria_draft, closed):
    m = maria_draft
    with db.as_user(users["sam"]) as conn:
        conn.execute("UPDATE app.runs SET status = %s WHERE id = %s", (closed, m["run"]))
    with pytest.raises(psycopg.errors.CheckViolation), db.as_user(users["sam"]) as conn:
        conn.execute("UPDATE app.runs SET status = 'running' WHERE id = %s", (m["run"],))


def test_cannot_attach_a_question_to_someone_elses_run(fresh, db, users):
    run_id = str(uuid.uuid4())
    with db.as_user(users["priya"]) as conn:
        conn.execute(
            """INSERT INTO app.runs (id, owner_id, thread_id, workflow, status, started_by)
                        VALUES (%s, %s, %s, 'policy_qa', 'running', %s)""",
            (run_id, users["priya"], run_id, users["priya"]),
        )
    with pytest.raises(psycopg.errors.InsufficientPrivilege), db.as_user(users["sam"]) as conn:
        conn.execute(
            """INSERT INTO app.questions (id, run_id, user_id, body, as_of)
                        VALUES (gen_random_uuid(), %s, %s, 'q', '2026-01-01')""",
            (run_id, users["sam"]),
        )


def hand_to_person(db, user_id, run_id):
    with db.as_user(user_id) as conn:
        assert conn.execute("SELECT app.hand_run_to_person(%s) AS moved", (run_id,)).fetchone()["moved"]


def test_a_closed_run_takes_no_approval(db, users, maria_draft):
    m = maria_draft
    hand_to_person(db, users["sam"], m["run"])
    with pytest.raises(psycopg.errors.CheckViolation, match="the run is closed"):
        approve(db, users["priya"], m["draft"], m["case"], m["sha"])


def test_a_closed_run_queues_no_letter_even_when_approved(db, users, maria_draft):
    m = maria_draft
    approve(db, users["priya"], m["draft"], m["case"], m["sha"])
    hand_to_person(db, users["sam"], m["run"])
    with pytest.raises(psycopg.errors.CheckViolation, match="the run is closed"):
        enqueue(db, users["priya"], m["run"], m["draft"], m["case"])
