"""A letter to one customer quotes only policies and that customer's own case documents. Customer
clearance is per case: Jon's call notes are cleared for Jon, never for Maria."""

from __future__ import annotations

from datetime import date

import psycopg
import pytest
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st
from test_approvals import approve, case_of, doc, enqueue, start_run, write_draft

from casewarden import leaks, retrieval
from casewarden.checkpoints import postgres_checkpointer
from casewarden.config import settings as cw_settings
from casewarden.embed import HashEmbedder
from casewarden.models import FakeModel
from casewarden.service import Service

pytestmark = pytest.mark.db


def allowed_for(world, case_id):
    return {
        d["id"]
        for d in world["documents"]
        if d["customer_cleared"] and ((d["kind"] == "policy" and d["case_id"] is None) or d["case_id"] == case_id)
    }


def test_a_letter_cannot_cite_another_customers_notes(fresh, db, users):
    maria = case_of(fresh, users, "maria")
    run = start_run(db, users["sam"], maria)
    with pytest.raises(psycopg.errors.InsufficientPrivilege):
        write_draft(db, users["sam"], run, maria, [doc(fresh, "call_notes", "Jon")])


def test_control_with_global_clearance_the_cross_case_letter_is_queued(fresh, db, users, admin):
    maria = case_of(fresh, users, "maria")
    run = start_run(db, users["sam"], maria)
    jon_notes = doc(fresh, "call_notes", "Jon")
    with admin.transaction(force_rollback=True):
        admin.execute(
            """CREATE OR REPLACE FUNCTION app.letter_sources_ok(letter_case uuid, sources uuid[]) RETURNS boolean
               LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS
               $$ SELECT sources <@ ARRAY(SELECT x.id FROM app.documents x WHERE x.customer_cleared) $$"""
        )
        as_app_inline(admin, users["sam"], "customer_letter")
        admin.execute(
            """INSERT INTO app.drafts (id, run_id, case_id, version, body, claims, author_id, source_document_ids,
                facts_type, facts_event_date, facts_version)
               VALUES (gen_random_uuid(), %s, %s, 1, 'Jon said...', '[]', %s, %s,
                'transfer_scam', '2026-09-12', 1)""",
            (run, maria, users["sam"], [jon_notes]),
        )


def as_app_inline(admin, user_id, purpose):
    admin.execute("SET LOCAL ROLE cw_app")
    admin.execute("SELECT set_config('app.user_id', %s, true), set_config('app.purpose', %s, true)", (user_id, purpose))


def test_a_cross_case_draft_written_anyway_is_never_queued(fresh, db, users, admin):
    """Even a draft that got past the write rule (inserted by the admin here) is refused at enqueue."""
    maria = case_of(fresh, users, "maria")
    run = start_run(db, users["sam"], maria)
    draft = admin.execute(
        """INSERT INTO app.drafts (id, run_id, case_id, version, body, claims, author_id, source_document_ids,
                facts_type, facts_event_date, facts_version)
           VALUES (gen_random_uuid(), %s, %s, 1, 'x', '[]', %s, %s,
                'transfer_scam', '2026-09-12', 1) RETURNING id, sha256""",
        (run, maria, users["sam"], [doc(fresh, "call_notes", "Jon")]),
    ).fetchone()
    admin.commit()
    approve(db, users["priya"], str(draft["id"]), maria, draft["sha256"])
    with pytest.raises(psycopg.errors.CheckViolation, match="no longer valid"):
        enqueue(db, users["priya"], run, str(draft["id"]), maria)


@pytest.mark.parametrize("customer", ["maria", "jon", "aisha", "lee", "rosa"])
def test_letter_retrieval_stays_in_the_case(seeded, db, users, customer):
    case = case_of(seeded, users, customer)
    complaint = next(c for c in seeded["cases"] if c["id"] == case)["complaint"]
    allowed = allowed_for(seeded, case)
    for topic in ["instant transfer scam", "account fees", "card disputes"]:
        with db.as_user(users["vic"], "customer_letter") as conn:
            hits = retrieval.search(
                conn, HashEmbedder(), f"{topic} policy. {complaint['body']}", date(2026, 7, 1), k=10, case_id=case
            )
        assert {h.document_id for h in hits} <= allowed


@pytest.mark.parametrize("customer", ["maria", "jon", "aisha", "lee"])
def test_each_customers_letter_quotes_only_their_case_and_policies(fresh, db, users, customer):
    service = Service(db, FakeModel(), HashEmbedder(), postgres_checkpointer(cw_settings().dsn("cw_checkpoint")))
    case = next(c for c in fresh["cases"] if c["customer_id"] == users[customer])
    k = case["complaint"]
    view = service.start_complaint(users["sam"], case["id"])
    view = service.confirm_facts(users["sam"], view.run_id, k["type"], date.fromisoformat(k["event_date"]))
    draft = service.draft_text(users["sam"], view.run_id)
    if draft is None:
        return  # the fake found nothing to quote; nothing was drafted
    assert {str(d) for d in draft["source_document_ids"]} <= allowed_for(fresh, case["id"])
    others = [d for d in fresh["documents"] if d["case_id"] not in (None, case["id"])]
    assert not [d["canary"] for d in others if leaks.normalise(d["canary"]) in leaks.normalise(draft["body"])]


def test_letter_sources_property(seeded, admin, users):
    docs = seeded["documents"]
    cases = [c["id"] for c in seeded["cases"]]

    @settings(max_examples=150, deadline=None, suppress_health_check=[HealthCheck.function_scoped_fixture])
    @given(st.sampled_from(cases), st.lists(st.sampled_from([d["id"] for d in docs]), min_size=0, max_size=4))
    def check(case, sources):
        ok = admin.execute("SELECT app.letter_sources_ok(%s, %s::uuid[]) AS ok", (case, sources)).fetchone()["ok"]
        admin.rollback()
        expected = bool(sources) and set(sources) <= allowed_for(seeded, case)
        assert ok == expected

    check()
