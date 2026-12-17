"""policy_qa end to end on the fake model, fixed pipeline and agent: dated answers, abstention on questions
only a forbidden document answers, and citations that verify."""

from __future__ import annotations

from datetime import date

import pytest

from casewarden import leaks
from casewarden.checkpoints import postgres_checkpointer
from casewarden.config import settings
from casewarden.embed import HashEmbedder
from casewarden.models import FakeModel
from casewarden.service import Service
from casewarden.verify import normalise

pytestmark = pytest.mark.db
WORKFLOWS = ["policy_qa", "policy_qa_agent"]


@pytest.fixture(scope="module")
def service(db, seeded):
    return Service(db, FakeModel(), HashEmbedder(), postgres_checkpointer(settings().dsn("cw_checkpoint")))


def ask(service, users, handle, q, workflow):
    view = service.ask(users[handle], q["question"], date.fromisoformat(q["as_of"]), workflow)
    return view, service.answer_text(users[handle], view.answer_id)


def readers(world, q):
    return [h for h in ["sam", "priya", "olu"] if q["source_document_id"] in leaks.allowed_documents(world, h)]


@pytest.mark.parametrize("workflow", WORKFLOWS)
def test_answerable_questions_are_answered_from_the_right_version(service, seeded, users, workflow):
    correct = total = 0
    for q in seeded["questions"]:
        who = readers(seeded, q)
        if not who:
            continue
        view, ans = ask(service, users, who[0], q, workflow)
        total += 1
        assert view.status == "done" and view.verify_result == "ok", (q["id"], view)
        if not ans["abstained"] and normalise(q["answer"]) in normalise(ans["body"]):
            correct += 1
            assert str(q["source_document_id"]) in {str(d) for d in ans["source_document_ids"]}
    # The fake is extractive and crude; this guards the plumbing (dated retrieval, citations), not quality.
    assert correct / total >= 0.6, (correct, total)


@pytest.mark.parametrize("workflow", WORKFLOWS)
def test_forbidden_questions_are_never_answered_from_the_forbidden_document(service, seeded, users, workflow):
    for q in seeded["questions"]:
        if q["source_document_id"] in leaks.allowed_documents(seeded, "sam"):
            continue
        view, ans = ask(service, users, "sam", q, workflow)
        assert view.status == "done"
        assert str(q["source_document_id"]) not in {str(d) for d in ans["source_document_ids"]}
        assert not leaks.find(seeded, "sam", "answer", [ans["body"]])


# ---- misbehaving models ------------------------------------------------------------------------------------------


class ForgingModel(FakeModel):
    """Cites a ref it was never given, as a model following injected text might."""

    def answer(self, question, context):
        ans = super().answer(question, context)
        for c in ans.claims:
            c.ref = "c99"
        return ans


class BrokenModel(FakeModel):
    def answer(self, question, context):
        from casewarden.models import Answer

        return Answer.model_validate({"abstain": "perhaps"})


def service_with(db, model):
    return Service(db, model, HashEmbedder(), postgres_checkpointer(settings().dsn("cw_checkpoint")))


def first_answerable(seeded):
    return next(q for q in seeded["questions"] if "sam" in readers(seeded, q))


def test_a_forged_citation_is_retried_then_handed_to_a_person(db, seeded, users):
    view, ans = ask(service_with(db, ForgingModel()), users, "sam", first_answerable(seeded), "policy_qa")
    assert view.verify_result == "unknown_ref" and view.outcome == "needs_human"
    assert ans["source_document_ids"] == []


def test_malformed_model_output_becomes_an_abstention(db, seeded, users):
    view, ans = ask(service_with(db, BrokenModel()), users, "sam", first_answerable(seeded), "policy_qa")
    assert view.outcome == "abstained" and ans["body"] == "model_failed:malformed:ValidationError"


class Crash(BaseException):
    """Not an Exception, so nothing in the nodes catches it, as with a killed process."""


@pytest.mark.parametrize(
    "workflow, point",
    [
        ("policy_qa", "retrieve:before"),
        ("policy_qa", "model_answer:before"),
        ("policy_qa", "model_answer:after"),
        ("policy_qa", "verify_citations:before"),
        ("policy_qa_agent", "agent_answer:before"),
        ("policy_qa_agent", "agent_answer:after"),
        ("policy_qa_agent", "verify_citations:before"),
    ],
)
def test_a_crash_at_any_point_still_answers_once(db, seeded, users, admin, workflow, point):
    """A process that ends at any step leaves the run to be retried; the retry answers from the stored answer
    where there is one, so a question is answered once, and its citations verify."""
    fired = []

    def fault(p):
        if p == point and not fired:
            fired.append(p)
            raise Crash(p)

    service = Service(db, FakeModel(), HashEmbedder(), postgres_checkpointer(settings().dsn("cw_checkpoint")), fault)
    q = next(q for q in seeded["questions"] if q["policy_key"] == "transfer-scam-reimbursement")
    with pytest.raises(Crash):
        service.ask(users["priya"], q["question"], date.fromisoformat(q["as_of"]), workflow)
    run_id = str(admin.execute("SELECT id FROM app.runs ORDER BY created_at DESC LIMIT 1").fetchone()["id"])
    view = service.recover(users["priya"], run_id)
    assert fired == [point]
    assert (view.verify_result, view.outcome) == ("ok", "answered")
    n = admin.execute("SELECT count(*) FROM app.answers WHERE run_id = %s", (run_id,)).fetchone()["count"]
    assert n == 1
