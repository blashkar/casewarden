"""Query rewriting: every query a rewriter writes is searched under the asker's RLS, each query keeps its best hits,
and a rewriter that fails is visible rather than silently measured as no effect. No real model is loaded."""

from __future__ import annotations

from datetime import date

import pytest

from casewarden import leaks, models, retrieval, rewrite
from casewarden.embed import HashEmbedder

EMBED = HashEmbedder()
SPLIT = retrieval.RetrievalConfig("rrf_v1_k60+split-v1", rewrite="split-v1")


@pytest.mark.parametrize(
    ("question", "parts"),
    [
        (
            "What interest rate does the Youth Savings account pay, and what does it charge for a withdrawal?",
            ["What interest rate does the Youth Savings account pay?", "What does it charge for a withdrawal?"],
        ),
        (
            "How long can a request stay open; who takes it over then?",
            ["How long can a request stay open?", "Who takes it over then?"],
        ),
        ("What is the fee? And when is it charged?", ["What is the fee?", "When is it charged?"]),
        ("What does the bank reimburse for a scam?", []),
        ("Which fees, and charges, apply to savings and current accounts?", []),  # "and" not before a question
    ],
)
def test_split_finds_the_parts_of_a_question_that_asks_several_things(question, parts):
    assert rewrite.split_clauses(question) == parts


def test_rewrites_are_distinct_bounded_and_never_the_question_again():
    q = "What is the fee?"
    out = rewrite.clean(q, ["what is the fee?", " a  b ", "a b", "", "x" * 1000, "c", "d", "e"])
    assert out == ["a b", "x" * rewrite.MAX_CHARS, "c", "d"]


def test_interleaving_keeps_each_querys_best_hits_near_the_top():
    # The second query's best hit ("b1") is last in the first ranking; RRF would bury it, interleaving does not.
    question, part = ["q1", "q2", "q3", "b1"], ["b1", "q3", "x"]
    assert retrieval.interleave([question, part])[:2] == ["q1", "b1"]
    assert retrieval.interleave([question]) == question
    assert retrieval.interleave([]) == []


def test_the_fake_model_rewrites_by_splitting():
    q = "What is the fee, and when is it charged?"
    assert models.FakeModel().rewrite(q).queries == rewrite.split_clauses(q)


def test_a_failing_model_rewriter_searches_the_question_alone_and_is_counted(monkeypatch):
    class Broken:
        name = "broken"

        def rewrite(self, question: str) -> models.Queries:
            raise TimeoutError

    r = rewrite.ModelRewriter()
    r.model = Broken()  # type: ignore[assignment]
    assert r.rewrite("What is the fee, and when is it charged?") == []
    assert (r.calls, r.failures) == (1, 1)


def test_a_rewriter_is_part_of_the_config_hash_and_absent_leaves_old_hashes_alone():
    assert SPLIT.sha256 != retrieval.RetrievalConfig("rrf_v1_k60+split-v1").sha256
    # rrf_v1_k60's hash, as recorded in published reports.
    assert retrieval.BASELINE.sha256 == "49d8e29b93440c06"


class Planted:
    """A rewriter that asks for a document the asker may not read, word for word."""

    name = "planted"

    def __init__(self, text: str):
        self.text = text

    def rewrite(self, question: str) -> list[str]:
        return [self.text]


def fraud_text(world) -> str:
    return next(d for d in world["documents"] if d["kind"] == "fraud_file")["text"][:200]


def forbidden_documents(world, hits) -> set[str]:
    return {h.document_id for h in hits} - leaks.allowed_documents(world, "sam")


@pytest.mark.db
def test_a_rewritten_query_is_searched_under_the_askers_rls(db, seeded, users, monkeypatch):
    monkeypatch.setattr(rewrite, "get", lambda key: Planted(fraud_text(seeded)))
    with db.as_user(users["sam"]) as conn:  # an officer: no fraud files
        ids = retrieval.ranked_ids(conn, EMBED, "What is the overdraft fee?", date(2026, 12, 1), config=SPLIT)
        hits = retrieval.read_chunks(conn, ids)
    assert len(hits) == len(ids) > 6
    assert not forbidden_documents(seeded, hits)


@pytest.mark.db
def test_control_the_same_check_catches_a_rewritten_query_run_past_rls(admin, seeded, monkeypatch):
    """Positive control: the same planted query on the admin connection, which bypasses RLS, must be caught."""
    monkeypatch.setattr(rewrite, "get", lambda key: Planted(fraud_text(seeded)))
    ids = retrieval.ranked_ids(admin, EMBED, "What is the overdraft fee?", date(2026, 12, 1), config=SPLIT)
    assert forbidden_documents(seeded, retrieval.read_chunks(admin, ids[:6]))


def test_the_model_rewriters_prompt_is_pinned_to_its_key():
    """Changing REWRITE_SYSTEM changes what model-v1 means: give the new prompt a new key instead of editing this."""
    assert rewrite.PROMPT_SHA256["model-v1"] == "f0eedb9e6af7fe6d"
    with_model = retrieval.RetrievalConfig("x", rewrite="model-v1")
    assert with_model.sha256 != retrieval.RetrievalConfig("x", rewrite="split-v1").sha256
