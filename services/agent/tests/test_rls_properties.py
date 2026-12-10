"""Property-based RLS: random memberships, document grants, case grants, clearance flags and purposes, checked
against a plain-Python oracle on documents, chunks and cases (writes, including drafts, are in
test_write_properties.py). Hand-picked users cover the designed
world; this covers combinations nobody picked. Each example runs in a transaction that is rolled back."""

from __future__ import annotations

import pytest
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

pytestmark = pytest.mark.db

GROUPS = ["staff", "officers", "managers", "fraud_team", "priority_complaints"]
STAFF = ["sam", "dana", "priya", "tom", "olu", "vic"]


@st.composite
def worlds(draw, documents: list[str], cases: list[str]):
    subsets = st.sets(st.sampled_from(GROUPS), max_size=3)
    return {
        "members": {u: draw(subsets) for u in STAFF},
        "doc_grants": {d: draw(subsets) for d in documents},
        "case_grants": {c: draw(subsets) for c in cases},
        "cleared": {d: draw(st.booleans()) for d in documents},
        "user": draw(st.sampled_from(STAFF)),
        "purpose": draw(st.sampled_from(["internal", "customer_letter"])),
    }


def apply(admin, w, ids, users):
    admin.execute("DELETE FROM app.group_members")
    admin.execute("DELETE FROM app.document_grants")
    admin.execute("DELETE FROM app.case_grants")
    group = {r["name"]: r["id"] for r in admin.execute("SELECT id, name FROM app.groups")}
    for u, gs in w["members"].items():
        for g in gs:
            admin.execute("INSERT INTO app.group_members VALUES (%s, %s)", (group[g], users[u]))
    for d, gs in w["doc_grants"].items():
        for g in gs:
            admin.execute("INSERT INTO app.document_grants VALUES (%s, %s)", (d, group[g]))
        admin.execute("UPDATE app.documents SET customer_cleared = %s WHERE id = %s", (w["cleared"][d], d))
    for c, gs in w["case_grants"].items():
        for g in gs:
            admin.execute("INSERT INTO app.case_grants VALUES (%s, %s)", (c, group[g]))


def oracle(w):
    mine = w["members"][w["user"]]
    docs = {d for d, gs in w["doc_grants"].items() if mine & gs and (w["purpose"] == "internal" or w["cleared"][d])}
    cases = {c for c, gs in w["case_grants"].items() if mine & gs}
    return docs, cases


@pytest.fixture(scope="module")
def ids(seeded):
    return [d["id"] for d in seeded["documents"]], [c["id"] for c in seeded["cases"]]


def test_visibility_matches_the_oracle(admin, ids, users, seeded):
    documents, cases = ids

    @settings(max_examples=150, deadline=None, suppress_health_check=[HealthCheck.function_scoped_fixture])
    @given(worlds(documents, cases))
    def check(w):
        with admin.transaction(force_rollback=True):
            apply(admin, w, ids, users)
            admin.execute("SET LOCAL ROLE cw_app")
            admin.execute(
                "SELECT set_config('app.user_id', %s, true), set_config('app.purpose', %s, true)",
                (users[w["user"]], w["purpose"]),
            )
            want_docs, want_cases = oracle(w)
            got_docs = {str(r["id"]) for r in admin.execute("SELECT id FROM app.documents")}
            got_chunk_docs = {str(r["document_id"]) for r in admin.execute("SELECT document_id FROM app.chunks")}
            got_cases = {str(r["id"]) for r in admin.execute("SELECT id FROM app.cases")}
            assert got_docs == want_docs
            assert got_chunk_docs == want_docs
            assert got_cases == want_cases

    check()
