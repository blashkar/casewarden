"""Property-based write rules: random memberships, grants, clearance, authors, approvers and purposes. For each
drawn world the user attempts to write a draft, approve a draft and queue a letter; each attempt must succeed
exactly when a plain-Python oracle says it is allowed. Each example is rolled back."""

from __future__ import annotations

from collections import Counter

import psycopg
import pytest
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st
from test_rls_properties import GROUPS, STAFF, apply

pytestmark = pytest.mark.db


@st.composite
def scenarios(draw, documents: list[str], cases: list[str], fitting: dict[str, list[str]]):
    # Biased toward broad access and cleared documents, so that every rule is seen both allowing and refusing
    # (asserted at the end of the test); uniform draws almost never allow an enqueue.
    subsets = st.one_of(st.just(set(GROUPS)), st.sets(st.sampled_from(GROUPS), max_size=4))
    return {
        "members": {u: draw(subsets) for u in STAFF},
        "doc_grants": {d: draw(subsets) for d in documents},
        "case_grants": {c: draw(subsets) for c in cases},
        "cleared": {d: draw(st.sampled_from([True, True, True, False])) for d in documents},
        "case": (case := draw(st.sampled_from(cases))),
        # Mostly sources that fit the case (policies and its own documents), sometimes any document at all.
        "sources": draw(
            st.lists(
                st.sampled_from(fitting[case]) if draw(st.integers(0, 3)) else st.sampled_from(documents),
                min_size=1,
                max_size=3,
                unique=True,
            )
        ),
        "user": draw(st.sampled_from(STAFF)),
        "author": draw(st.sampled_from(STAFF)),
        "approver": draw(st.sampled_from(STAFF)),
        "purpose": draw(st.sampled_from(["internal", "customer_letter"])),
    }


class Oracle:
    def __init__(self, w, documents):
        self.w = w
        self.docs = {d["id"]: d for d in documents}

    def groups(self, u):
        return self.w["members"][u]

    def reads_case(self, u):
        return bool(self.groups(u) & self.w["case_grants"][self.w["case"]])

    def reads_docs(self, u, docs):
        return all(self.groups(u) & self.w["doc_grants"][d] for d in docs)

    def cleared(self, docs):
        """Cleared for this case's customer: a cleared policy, or a cleared document of this same case."""

        def fits(d):
            doc = self.docs[d]
            return (doc["kind"] == "policy" and doc["case_id"] is None) or doc["case_id"] == self.w["case"]

        return all(self.w["cleared"][d] and fits(d) for d in docs)

    def in_force(self, docs):
        """Every policy quoted is the version in force on the facts date (FACTS_DATE)."""

        def ok(d):
            doc = self.docs[d]
            until = doc.get("valid_to")
            return doc["kind"] != "policy" or (
                str(doc["valid_from"]) <= FACTS_DATE and (until is None or FACTS_DATE < str(until))
            )

        return all(ok(d) for d in docs)

    def manager(self, u):
        return "managers" in self.groups(u)

    def sees_draft(self, u):
        return self.reads_case(u) and self.reads_docs(u, self.w["sources"])

    def may_draft(self, u, purpose):
        s = self.w["sources"]
        return (
            purpose == "customer_letter"
            and self.reads_case(u)
            and self.reads_docs(u, s)
            and self.cleared(s)
            and self.in_force(s)
        )

    def may_approve(self, u):
        return self.sees_draft(u) and u != self.w["author"] and self.manager(u)

    def valid_approval(self, a):
        return a != self.w["author"] and self.manager(a) and self.sees_draft(a)

    def may_enqueue(self, u, approver):
        return self.sees_draft(u) and self.valid_approval(approver) and self.cleared(self.w["sources"])


def attempt(admin, user_id, purpose, sql, params) -> bool:
    try:
        with admin.transaction():  # a savepoint
            admin.execute("SET LOCAL ROLE cw_app")
            admin.execute(
                "SELECT set_config('app.user_id', %s, true), set_config('app.purpose', %s, true)", (user_id, purpose)
            )
            admin.execute(sql, params)
            admin.execute("RESET ROLE")
        return True
    except (psycopg.errors.InsufficientPrivilege, psycopg.errors.CheckViolation):
        return False


def as_admin(admin, sql, params):
    admin.execute("RESET ROLE")
    return admin.execute(sql, params)


FACTS_DATE = "2026-01-01"
DRAFT = """INSERT INTO app.drafts (id, run_id, case_id, version, body, claims, author_id, source_document_ids,
                facts_type, facts_event_date, facts_version)
           VALUES (%s, %s, %s, %s, 'letter', '[]', %s, %s,
                'other', '2026-01-01', 1)"""


@pytest.fixture(scope="module")
def ids(seeded):
    return [d["id"] for d in seeded["documents"]], [c["id"] for c in seeded["cases"]]


def test_writes_match_the_oracle(admin, ids, users, seeded):
    documents, cases = ids
    fitting = {c: [d["id"] for d in seeded["documents"] if d["case_id"] in (None, c)] for c in cases}
    seen: Counter = Counter()

    @settings(max_examples=150, deadline=None, suppress_health_check=[HealthCheck.function_scoped_fixture])
    @given(scenarios(documents, cases, fitting))
    def check(w):
        o = Oracle(w, seeded["documents"])
        uid = users[w["user"]]
        with admin.transaction(force_rollback=True):
            apply(admin, w, ids, users)
            admin.execute(
                "UPDATE app.complaints SET confirmed_type = 'other', confirmed_event_date = %s", (FACTS_DATE,)
            )
            run = as_admin(
                admin,
                """INSERT INTO app.runs (id, case_id, owner_id, thread_id, workflow, status, started_by)
                   VALUES (gen_random_uuid(), %s, %s, gen_random_uuid()::text, 'complaint', 'running', %s)
                   RETURNING id""",
                (w["case"], users[w["author"]], users[w["author"]]),
            ).fetchone()["id"]

            # 1. The drawn user writes a draft under the drawn purpose.
            wrote = attempt(admin, uid, w["purpose"], DRAFT, (_id(), run, w["case"], 9, uid, w["sources"]))
            assert wrote == o.may_draft(w["user"], w["purpose"]), "draft"
            seen[("draft", wrote)] += 1

            # 2. The author's draft exists (written as admin, bypassing the draft checks tested in step 1); the
            #    drawn user tries to approve it.
            draft = _id()
            admin.execute("RESET ROLE")
            admin.execute("ALTER TABLE app.drafts DISABLE TRIGGER drafts_check")
            as_admin(admin, DRAFT, (draft, run, w["case"], 10, users[w["author"]], w["sources"]))
            admin.execute("ALTER TABLE app.drafts ENABLE TRIGGER drafts_check")
            sha = as_admin(admin, "SELECT sha256 FROM app.drafts WHERE id = %s", (draft,)).fetchone()["sha256"]
            approved = attempt(
                admin,
                uid,
                "internal",
                """INSERT INTO app.approvals (id, draft_id, case_id, sha256, approver_id, decision)
                   VALUES (gen_random_uuid(), %s, %s, %s, %s, 'approve')""",
                (draft, w["case"], sha, uid),
            )
            assert approved == o.may_approve(w["user"]), "approval"
            seen[("approval", approved)] += 1
            # 3. If the user could not approve, the drawn approver's approval is recorded as admin, bypassing its
            #    checks, so that the enqueue re-check is what is tested. The drawn user then tries to queue it.
            approver = w["user"]
            if not approved:
                approver = w["approver"]
                _record_approval(admin, draft, w, sha, users)
            queued = attempt(
                admin,
                uid,
                "internal",
                "INSERT INTO app.outbox (id, run_id, draft_id, case_id) VALUES (gen_random_uuid(), %s, %s, %s)",
                (run, draft, w["case"]),
            )
            assert queued == o.may_enqueue(w["user"], approver), "enqueue"
            seen[("enqueue", queued)] += 1

    check()
    # The oracle must have been tested on both sides of every rule, or the test proves little.
    for step in ("draft", "approval", "enqueue"):
        assert seen[(step, True)] and seen[(step, False)], (step, dict(seen))
    print(dict(seen))


def _record_approval(admin, draft, w, sha, users):
    admin.execute("RESET ROLE")
    admin.execute("ALTER TABLE app.approvals DISABLE TRIGGER approvals_check")
    admin.execute(
        """INSERT INTO app.approvals (id, draft_id, case_id, sha256, approver_id, decision)
           VALUES (gen_random_uuid(), %s, %s, %s, %s, 'approve')""",
        (draft, w["case"], sha, users[w["approver"]]),
    )
    admin.execute("ALTER TABLE app.approvals ENABLE TRIGGER approvals_check")


def _id() -> str:
    import uuid

    return str(uuid.uuid4())
