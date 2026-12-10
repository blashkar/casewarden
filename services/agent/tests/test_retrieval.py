"""Hybrid retrieval under RLS: the policy version in force on the date, never a document the user cannot read."""

from __future__ import annotations

from datetime import date

import pytest

from casewarden import leaks, retrieval
from casewarden.embed import HashEmbedder

pytestmark = pytest.mark.db
EMBED = HashEmbedder()


def versions(world, key):
    return {d["id"]: d for d in world["documents"] if d["policy_key"] == key}


@pytest.mark.parametrize("when, version", [(date(2026, 6, 30), 1), (date(2026, 7, 1), 2)])
def test_only_the_version_in_force_is_returned(db, seeded, users, when, version):
    docs = versions(seeded, "transfer-scam-reimbursement")
    with db.as_user(users["sam"]) as conn:
        hits = retrieval.search(conn, EMBED, "instant transfer scam reimbursement per incident", when)
    found = [docs[h.document_id]["version"] for h in hits if h.document_id in docs]
    assert found and set(found) == {version}


def test_rrf_rewards_agreement():
    assert set(retrieval.rrf([["a", "b", "c"], ["b", "a", "d"]])[:2]) == {"a", "b"}
    assert retrieval.rrf([["x"], ["y", "x"]])[0] == "x"


@pytest.mark.parametrize("handle", ["sam", "dana", "vic"])
def test_search_never_returns_a_forbidden_document(db, seeded, users, handle):
    with db.as_user(users[handle]) as conn:
        for d in seeded["documents"]:
            hits = retrieval.search(conn, EMBED, d["text"][:200], date(2026, 12, 1), k=10)
            assert not leaks.find(seeded, handle, "search", [h.text for h in hits])


def test_retrieval_order_is_deterministic(db, seeded, users):
    """Ties in distance or text rank are broken by chunk id, so a question always gets the same context."""
    with db.as_user(users["priya"]) as conn:
        runs = [
            [h.chunk_id for h in retrieval.search(conn, EMBED, "fee refund overdraft", date(2026, 9, 1), k=10)]
            for _ in range(5)
        ]
    assert all(r == runs[0] for r in runs)
    assert retrieval.rrf([["b", "a"], ["a", "b"]]) == ["a", "b"]  # an exact tie goes to the smaller id
