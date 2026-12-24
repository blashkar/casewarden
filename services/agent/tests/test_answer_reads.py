"""An answer's text is returned with a `read` audit row for every document the model was given, not only those it
cites: its summary may repeat any of them. An abstention is returned without the model's text, and so reads none."""

from __future__ import annotations

import pytest
from agent_keys import VERIFY
from fastapi.testclient import TestClient
from test_api import auth
from test_mcp import call_as, reads

from casewarden.api import create_app
from casewarden.checkpoints import postgres_checkpointer
from casewarden.config import settings
from casewarden.embed import HashEmbedder
from casewarden.mcp_server import build
from casewarden.models import Answer, Claim, FakeModel
from casewarden.service import Service

pytestmark = pytest.mark.db
QUESTION = {"question": "What is the overdraft fee and how are card disputes handled?", "as_of": "2026-05-01"}


class Repeating(FakeModel):
    """Cites the first context item and writes the last one's text, from another document, as its summary; or,
    with `abstain`, gives that text as the reason it abstains."""

    def __init__(self, abstain: bool = False):
        super().__init__()
        self.abstain = abstain

    def _answer(self, question, items):
        first, last = items[0], items[-1]
        if self.abstain:
            return Answer(abstain=True, answer=last["text"], claims=[])
        return Answer(abstain=False, answer=last["text"], claims=[Claim(ref=first["ref"], quote=first["text"])])


def service_with(db, model) -> Service:
    return Service(db, model, HashEmbedder(), postgres_checkpointer(settings().dsn("cw_checkpoint")))


def stored(admin, run_id) -> dict:
    admin.commit()
    return admin.execute(
        "SELECT body, source_document_ids, context_document_ids FROM app.answers WHERE run_id = %s", (run_id,)
    ).fetchone()


def document_of(admin, text: str) -> str:
    return str(admin.execute("SELECT document_id FROM app.chunks WHERE text = %s", (text,)).fetchone()["document_id"])


def clear_reads(admin) -> None:
    admin.execute("DELETE FROM app.audit WHERE action = 'read'")
    admin.commit()


@pytest.mark.parametrize("mode", ["pipeline", "agent"])
def test_every_document_the_model_was_given_is_audited_when_its_answer_is_returned(db, fresh, users, admin, mode):
    clear_reads(admin)
    client = TestClient(create_app(service_with(db, Repeating()), VERIFY))
    r = client.post("/questions", json=QUESTION | {"mode": mode}, headers=auth(users["sam"]))
    assert r.status_code == 200 and r.json()["answer"] is not None
    answer = stored(admin, r.json()["run_id"])
    cited = {str(d) for d in answer["source_document_ids"]}
    given = {str(d) for d in answer["context_document_ids"]}
    repeated = document_of(admin, answer["body"])
    # The summary repeats a document it does not cite; the page names only the cited ones.
    assert repeated in given - cited
    assert {s["document_id"] for s in r.json()["answer"]["sources"]} == cited
    assert {str(row["document_id"]) for row in reads(admin, users["sam"], "api")} == given | cited


@pytest.mark.parametrize("mode", ["pipeline", "agent"])
def test_an_abstention_returns_no_model_text_and_reads_nothing(db, fresh, users, admin, mode):
    clear_reads(admin)
    client = TestClient(create_app(service_with(db, Repeating(abstain=True)), VERIFY))
    r = client.post("/questions", json=QUESTION | {"mode": mode}, headers=auth(users["sam"]))
    answer = r.json()["answer"]
    assert r.status_code == 200 and answer["abstained"] is True
    assert (answer["summary"], answer["quotes"], answer["sources"]) == (None, [], [])
    assert stored(admin, r.json()["run_id"])["context_document_ids"]  # it was given documents, and returns none
    assert reads(admin, users["sam"], "api") == []


def test_an_mcp_answer_audits_every_document_the_model_was_given(db, fresh, users, admin):
    clear_reads(admin)
    server = build(service_with(db, Repeating()), VERIFY)
    result = call_as(server, users["sam"], "ask_policy_question", QUESTION)
    assert "summary" in str(result)
    answer = admin.execute(
        """SELECT a.source_document_ids, a.context_document_ids FROM app.answers a JOIN app.runs r ON r.id = a.run_id
           WHERE r.owner_id = %s ORDER BY r.created_at DESC LIMIT 1""",
        (users["sam"],),
    ).fetchone()
    given = {str(d) for d in (*answer["source_document_ids"], *answer["context_document_ids"])}
    assert len(given) > len(answer["source_document_ids"])
    assert {str(row["document_id"]) for row in reads(admin, users["sam"], "mcp")} == given


def test_an_mcp_abstention_returns_no_model_text_and_reads_nothing(db, fresh, users, admin):
    clear_reads(admin)
    server = build(service_with(db, Repeating(abstain=True)), VERIFY)
    result = call_as(server, users["sam"], "ask_policy_question", QUESTION)
    assert "'summary': None" in str(result) or '"summary":null' in str(result).replace(" ", "")
    assert reads(admin, users["sam"], "mcp") == []


def test_an_answer_is_unreadable_once_its_asker_loses_a_document_it_was_given(db, fresh, users, admin):
    """As with its cited sources: the summary may hold the text of any document the model was given."""
    client = TestClient(create_app(service_with(db, Repeating()), VERIFY))
    r = client.post("/questions", json=QUESTION, headers=auth(users["sam"]))
    answer = stored(admin, r.json()["run_id"])
    uncited = sorted({str(d) for d in answer["context_document_ids"]} - {str(d) for d in answer["source_document_ids"]})
    assert uncited
    service = service_with(db, FakeModel())
    answer_id = str(
        admin.execute("SELECT id FROM app.answers WHERE run_id = %s", (r.json()["run_id"],)).fetchone()["id"]
    )
    assert service.answer_text(users["sam"], answer_id) is not None
    admin.execute("DELETE FROM app.document_grants WHERE document_id = %s", (uncited[0],))
    admin.commit()
    assert service.answer_text(users["sam"], answer_id) is None
