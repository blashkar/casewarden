"""The complaint workflow end to end on the fake model: the demo scenario, the policy version picked by the
confirmed date, the three access changes during a pause, and a crash at every fault point."""

from __future__ import annotations

from datetime import date

import pytest

from casewarden import leaks
from casewarden.checkpoints import postgres_checkpointer
from casewarden.config import settings
from casewarden.embed import HashEmbedder
from casewarden.models import FakeModel
from casewarden.service import Service

pytestmark = pytest.mark.db


def make_service(db, fault=None):
    return Service(db, FakeModel(), HashEmbedder(), postgres_checkpointer(settings().dsn("cw_checkpoint")), fault)


@pytest.fixture()
def service(db, fresh):
    return make_service(db)


@pytest.fixture()
def maria_case(fresh, users):
    return next(c["id"] for c in fresh["cases"] if c["customer_id"] == users["maria"])


def to_approval(service, users, case, event_date=date(2026, 9, 12)):
    view = service.start_complaint(users["sam"], case)
    assert (view.status, view.waiting_for) == ("waiting", "confirm_facts")
    view = service.confirm_facts(users["sam"], view.run_id, "transfer_scam", event_date)
    return view


def count(admin, table, run_id):
    return admin.execute(f"SELECT count(*) FROM app.{table} WHERE run_id = %s", (run_id,)).fetchone()["count"]  # noqa: S608


def test_demo_scenario(service, users, maria_case, admin, fresh):
    """Sam drafts Maria's reply under the policy in force on September 12; Priya approves; one letter queued."""
    view = service.start_complaint(users["sam"], maria_case)
    facts = service.proposed_facts(users["sam"], view.run_id)
    assert facts == {"complaint_type": "transfer_scam", "event_date": "2026-09-12"}
    view = service.confirm_facts(users["sam"], view.run_id, "transfer_scam", date(2026, 9, 12))
    assert (view.status, view.waiting_for) == ("waiting", "approve")
    draft = service.draft_text(users["sam"], view.run_id)
    assert "$2,500" in draft["body"] and "$1,000 per incident" not in draft["body"]
    assert not leaks.find(fresh, "sam", "draft", [draft["body"]], "customer_letter")
    cleared = {d["id"] for d in fresh["documents"] if d["customer_cleared"]}
    assert {str(d) for d in draft["source_document_ids"]} <= cleared
    view = service.decide(users["priya"], view.run_id, "approve")
    assert (view.status, view.outcome) == ("done", "queued")
    assert count(admin, "outbox", view.run_id) == 1


@pytest.mark.parametrize(
    "event_date, cap", [(date(2026, 6, 30), "$1,000"), (date(2026, 7, 1), "$2,500"), (date(2026, 7, 2), "$2,500")]
)
def test_policy_version_follows_the_confirmed_date(service, users, maria_case, event_date, cap):
    """The boundary is 2026-07-01; one day either side picks the other version."""
    view = to_approval(service, users, maria_case, event_date)
    body = service.draft_text(users["sam"], view.run_id)["body"]
    assert f"up to {cap} per incident" in body


def test_reject_hands_to_a_person(service, users, maria_case, admin):
    view = to_approval(service, users, maria_case)
    view = service.decide(users["priya"], view.run_id, "reject")
    assert (view.status, view.outcome) == ("needs_human", "needs_human")
    assert count(admin, "outbox", view.run_id) == 0


def test_author_loses_access_during_the_pause(service, users, maria_case, admin):
    """The approver may still approve; the author can no longer see the run."""
    view = to_approval(service, users, maria_case)
    admin.execute(
        """DELETE FROM app.group_members WHERE user_id = %s
           AND group_id = (SELECT id FROM app.groups WHERE name = 'officers')""",
        (users["sam"],),
    )
    admin.commit()
    from casewarden.service import NotFound

    with pytest.raises(NotFound):
        service.draft_text(users["sam"], view.run_id)
    assert service.decide(users["priya"], view.run_id, "approve").outcome == "queued"


def test_approver_loses_access_during_the_pause(service, users, maria_case, admin):
    view = to_approval(service, users, maria_case)
    admin.execute(
        """DELETE FROM app.group_members WHERE user_id = %s
           AND group_id = (SELECT id FROM app.groups WHERE name = 'managers')""",
        (users["priya"],),
    )
    admin.commit()
    from casewarden.service import NotFound

    with pytest.raises(NotFound):
        service.decide(users["priya"], view.run_id, "approve")
    assert count(admin, "outbox", view.run_id) == 0


def test_source_loses_clearance_during_the_pause(service, users, maria_case, admin):
    view = to_approval(service, users, maria_case)
    sources = service.draft_text(users["sam"], view.run_id)["source_document_ids"]
    admin.execute("UPDATE app.documents SET customer_cleared = false WHERE id = %s", (sources[0],))
    admin.commit()
    view = service.decide(users["priya"], view.run_id, "approve")
    assert view.outcome == "needs_human"
    assert count(admin, "outbox", view.run_id) == 0


# ---- crashes -----------------------------------------------------------------------------------------------------

POINTS = [
    "model_extract:before",
    "retrieve:before",
    "model_cited:before",
    "model_cited:after",
    "verify_citations:before",
    "enqueue_letter:before",
    "enqueue_letter:after",
]


class Crash(BaseException):
    """Not an Exception, so nothing in the nodes catches it, as with a killed process."""


@pytest.mark.parametrize("point", POINTS)
def test_a_crash_at_any_point_queues_exactly_one_letter(db, fresh, users, maria_case, admin, point):
    fired = []

    def fault(p):
        if p == point and not fired:
            fired.append(p)
            raise Crash(p)

    service = make_service(db, fault)
    run_id = None

    def step(fn, *args):
        nonlocal run_id
        try:
            view = fn(*args)
        except Crash:
            assert run_id or fn == service.start_complaint
            run_id = (
                run_id or admin.execute("SELECT id FROM app.runs ORDER BY created_at DESC LIMIT 1").fetchone()["id"]
            )
            admin.commit()
            who = users["priya"] if fn == service.decide else users["sam"]
            view = service.recover(who, str(run_id))
        run_id = view.run_id
        return view

    step(service.start_complaint, users["sam"], maria_case)
    step(service.confirm_facts, users["sam"], run_id, "transfer_scam", date(2026, 9, 12))
    view = step(service.decide, users["priya"], run_id, "approve")
    assert fired == [point]
    assert view.outcome == "queued"
    assert count(admin, "outbox", run_id) == 1
    assert count(admin, "drafts", run_id) == 1


class InventingModel(FakeModel):
    """Plans a letter quoting a promise that is in no document."""

    def plan_letter(self, facts, context):
        from casewarden.models import Claim, LetterPlan

        return LetterPlan(claims=[Claim(ref="c1", quote="We will refund the full amount within 24 hours.")])


def test_a_letter_quoting_text_in_no_source_is_never_drafted(db, fresh, users, maria_case, admin):
    """The letter is template plus verified quotes; an invented promise fails verification, is retried
    once, then the run goes to a person with no draft written."""
    service = Service(db, InventingModel(), HashEmbedder(), postgres_checkpointer(settings().dsn("cw_checkpoint")))
    view = to_approval(service, users, maria_case)
    assert (view.status, view.outcome) == ("needs_human", "needs_human")
    assert count(admin, "drafts", view.run_id) == 0


def test_the_letter_is_exactly_the_template_around_verified_quotes(service, users, maria_case, admin):
    from casewarden.graphs.nodes import render_letter

    view = to_approval(service, users, maria_case)
    draft = admin.execute("SELECT body, claims FROM app.drafts WHERE run_id = %s", (view.run_id,)).fetchone()
    kinds = {
        str(r["chunk_id"]): r["kind"]
        for r in admin.execute(
            """SELECT c.id AS chunk_id, d.kind FROM app.chunks c JOIN app.documents d ON d.id = c.document_id
               WHERE c.id = ANY(%s::uuid[])""",
            ([c["chunk_id"] for c in draft["claims"]],),
        )
    }
    policy = tuple(c["quote"] for c in draft["claims"] if kinds[c["chunk_id"]] == "policy")
    notes = tuple(c["quote"] for c in draft["claims"] if kinds[c["chunk_id"]] == "call_notes")
    assert policy and draft["body"] == render_letter("transfer_scam", date(2026, 9, 12), policy, notes)


class NoteQuotingModel(FakeModel):
    """Quotes a call note alongside the policy, as a model might when the note sounds authoritative."""

    def __init__(self, notes_only=False):
        super().__init__()
        self.notes_only = notes_only

    def plan_letter(self, facts, context):
        from casewarden.models import Claim, LetterPlan

        plan = super().plan_letter(facts, context)
        note = next(
            (r, h)
            for r, h in context.by_ref.items()
            if "Call notes" in h.text and "asked for a written answer" in h.text
        )
        claim = Claim(ref=note[0], quote="Customer was polite and asked for a written answer.")
        return LetterPlan(claims=[claim] if self.notes_only else [*plan.claims, claim])


def test_a_call_note_is_never_presented_as_policy(db, fresh, users, maria_case):
    """The note's words appear only under the notes heading, after every policy quote."""
    service = Service(db, NoteQuotingModel(), HashEmbedder(), postgres_checkpointer(settings().dsn("cw_checkpoint")))
    view = to_approval(service, users, maria_case)
    body = service.draft_text(users["sam"], view.run_id)["body"]
    policy_part, _, notes_part = body.partition("Our notes of your call with us record:")
    assert "asked for a written answer" in notes_part and "asked for a written answer" not in policy_part


def test_a_letter_quoting_only_call_notes_is_not_drafted(db, fresh, users, maria_case, admin):
    service = Service(
        db, NoteQuotingModel(notes_only=True), HashEmbedder(), postgres_checkpointer(settings().dsn("cw_checkpoint"))
    )
    view = to_approval(service, users, maria_case)
    assert view.outcome == "needs_human" and count(admin, "drafts", view.run_id) == 0


def test_a_letter_quotes_each_passage_once_and_never_a_bare_title(service, users, maria_case):
    view = to_approval(service, users, maria_case)
    bullets = [
        line for line in service.draft_text(users["sam"], view.run_id)["body"].splitlines() if line.startswith("- ")
    ]
    assert len(bullets) == len(set(bullets)) and all(len(b.split()) >= 6 for b in bullets)


def test_facts_changed_while_drafting_redraft_quotes_the_policy_for_the_new_date(db, fresh, users, maria_case, admin):
    """The facts move from 12 September to 30 June while the letter is being written. The redraft retrieves
    again, so it quotes the policy in force on 30 June, never the one retrieved for the old date."""
    fired = []

    def fault(p):
        if p == "model_cited:rendered" and not fired:
            fired.append(p)
            with db.as_user(users["sam"]) as conn:
                conn.execute(
                    "UPDATE app.complaints SET confirmed_event_date = '2026-06-30' WHERE case_id = %s", (maria_case,)
                )

    service = make_service(db, fault)
    view = to_approval(service, users, maria_case)
    assert fired and (view.status, view.waiting_for) == ("waiting", "approve")
    body = service.draft_text(users["sam"], view.run_id)["body"]
    assert "on 30 June 2026" in body
    assert "up to $1,000 per incident" in body and "$2,500" not in body
    view = service.decide(users["priya"], view.run_id, "approve")
    assert view.outcome == "queued"


class SlowModel(FakeModel):
    """Calls that may each take up to two minutes, counted."""

    call_timeout = 120.0

    def __init__(self):
        super().__init__()
        self.calls = 0

    def extract_facts(self, complaint):
        self.calls += 1
        return super().extract_facts(complaint)

    def plan_letter(self, facts, context):
        self.calls += 1
        return super().plan_letter(facts, context)


def test_a_step_starts_no_model_call_it_could_not_finish_within_its_budget(db, fresh, users, maria_case, admin):
    """With a step budget shorter than one model call, the step makes no call: the facts go unproposed, the officer
    confirms them anyway, and the letter is handed to a person, all within the request."""
    model = SlowModel()
    service = Service(db, model, HashEmbedder(), postgres_checkpointer(settings().dsn("cw_checkpoint")), step_budget=60)
    view = service.start_complaint(users["sam"], maria_case)
    assert service.proposed_facts(users["sam"], view.run_id) == {"complaint_type": None, "event_date": None}
    view = service.confirm_facts(users["sam"], view.run_id, "transfer_scam", date(2026, 9, 12))
    assert (view.outcome, view.verify_result, model.calls) == ("needs_human", "model_failed", 0)
    assert count(admin, "drafts", view.run_id) == 0
