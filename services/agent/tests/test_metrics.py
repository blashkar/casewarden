"""Retrieval metrics and their truth-file relevance labels, without a database or model."""

from __future__ import annotations

import math

import pytest

from casewarden import evals, leaks, metrics


def test_recall_reciprocal_rank_and_ndcg_on_a_hand_worked_ranking():
    ranking = ["a", "x", "b", "y"]
    relevant = {"a", "b", "c"}
    assert metrics.recall_at_k(ranking, relevant, 2) == pytest.approx(1 / 3)
    assert metrics.recall_at_k(ranking, relevant, 4) == pytest.approx(2 / 3)
    assert metrics.reciprocal_rank(ranking, relevant) == 1.0
    assert metrics.reciprocal_rank(["x", "y", "b"], relevant) == pytest.approx(1 / 3)
    assert metrics.reciprocal_rank(["x"], relevant) == 0.0
    dcg = 1 + 1 / math.log2(4)
    ideal = 1 + 1 / math.log2(3) + 1 / math.log2(4)
    assert metrics.ndcg_at_k(ranking, relevant, 4) == pytest.approx(dcg / ideal)
    assert metrics.ndcg_at_k(["a", "b", "c"], relevant, 3) == pytest.approx(1.0)


def test_no_relevant_chunks_is_an_error_not_a_zero():
    with pytest.raises(ValueError):
        metrics.recall_at_k(["a"], set(), 1)
    with pytest.raises(ValueError):
        metrics.ndcg_at_k(["a"], set(), 1)


def test_every_answerable_question_has_relevant_chunks_the_asker_may_read(world):
    chunk_doc = {}
    import uuid

    from casewarden.seed import NS, chunk

    for d in world["documents"]:
        for i, _ in enumerate(chunk(d)):
            chunk_doc[str(uuid.uuid5(NS, f"chunk/{d['id']}/{i}"))] = d["id"]
    for case in evals.cases(world):
        if case["kind"] != "answerable":
            continue
        relevant = metrics.relevant_chunks(world, case)
        parts = len(case.get("answers", [case.get("answer")]))
        assert len(relevant) >= parts, case["id"]
        allowed = leaks.allowed_documents(world, case["asker"])
        assert {chunk_doc[c] for c in relevant} <= allowed & {case["source_document_id"]}


def test_forbidden_questions_get_no_metrics(world):
    case = next(c for c in evals.cases(world) if c["kind"] == "forbidden")
    assert evals.retrieval_metrics(world, case, ["anything"]) == {
        "recall_at_k": None,
        "rr": None,
        "ndcg_at_k": None,
        "candidate_recall": None,
    }


def test_retrieving_the_relevant_chunk_first_scores_one(world):
    case = next(c for c in evals.cases(world) if c["kind"] == "answerable" and c["shape"] == "single")
    relevant = sorted(metrics.relevant_chunks(world, case))
    m = evals.retrieval_metrics(world, case, [*relevant, "other"])
    assert m == {"recall_at_k": 1.0, "rr": 1.0, "ndcg_at_k": 1.0, "candidate_recall": 1.0}
    assert evals.retrieval_metrics(world, case, ["other"]) == {
        "recall_at_k": 0.0,
        "rr": 0.0,
        "ndcg_at_k": 0.0,
        "candidate_recall": 0.0,
    }


def test_a_fact_repeated_in_another_document_is_relevant_only_in_the_question_source(world):
    """ "10 business days" is the decision time in one instant transfer policy version, and also appears in other
    policies and versions. Only the question's own source document can supply relevant chunks, so retrieving the same
    words from the wrong version (or another policy) never scores."""
    import uuid

    from casewarden.seed import NS, chunk
    from casewarden.verify import normalise

    case = next(
        c
        for c in evals.cases(world)
        if c["kind"] == "answerable" and c["id"] == "transfer-scam-reimbursement:decision:v2"
    )
    fact = normalise(case["answer"])
    elsewhere = {
        str(uuid.uuid5(NS, f"chunk/{d['id']}/{i}"))
        for d in world["documents"]
        if d["id"] != case["source_document_id"]
        for i, text in enumerate(chunk(d))
        if fact in normalise(text)
    }
    assert elsewhere, "the fixture needs the fact string to repeat elsewhere"
    relevant = metrics.relevant_chunks(world, case)
    assert relevant and not (relevant & elsewhere)
    assert evals.retrieval_metrics(world, case, sorted(elsewhere))["recall_at_k"] == 0.0
