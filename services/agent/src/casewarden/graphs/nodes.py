"""Workflow nodes. See docs/adr/0003-state-holds-ids-only.md.

State holds ids, enums, dates and counters, never document, question, complaint, answer or letter text (I3), so
a checkpoint cannot leak what its reader may not see. Every node that needs text re-reads it from the database
as the user who triggered the current segment of the run (I5), passed in LangGraph's runtime context, which is
not checkpointed. Nodes with effects key their rows by (run, attempt) or (run, version) and return the stored
row on a rerun, so a crash and resume never writes twice and never calls the model twice for the same step.
Errors carry codes and ids only.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date
from typing import Any, Literal, TypedDict
from uuid import uuid4

import psycopg
from langchain_core.messages import AIMessage, BaseMessage, HumanMessage, SystemMessage, ToolMessage
from langgraph.runtime import Runtime
from langgraph.types import interrupt
from psycopg.rows import DictRow
from psycopg.types.json import Jsonb
from pydantic import ValidationError

from .. import retrieval
from ..db import Database, Purpose
from ..embed import Embedder
from ..models import (
    AGENT_SYSTEM,
    Claim,
    ContextItems,
    Model,
    ModelCall,
    ModelError,
)
from ..verify import normalise, verify

Conn = psycopg.Connection[DictRow]


class RunState(TypedDict, total=False):
    run_id: str
    case_id: str | None
    question_id: str | None
    chunk_ids: list[str]
    answer_id: str | None
    draft_id: str | None
    attempt: int
    complaint_type: str | None
    proposed_event_date: str | None
    # The version of the confirmed facts that chunk_ids were retrieved for; a draft needs them to be current.
    facts_version: int | None
    verify_result: str | None
    decision: Literal["approve", "reject"] | None
    outcome: str | None  # answered | abstained | queued | needs_human


@dataclass
class Ctx:
    """Runtime context: who is acting and the services to act with. Not checkpointed."""

    user_id: str
    db: Database
    model: Model
    embedder: Embedder
    # Tests inject crashes here: called with "<node type>:before" and "<node type>:after" (after its write).
    fault: Callable[[str], None] | None = None
    # When this segment must be done by (a time.monotonic() value): no model call starts that could end later.
    deadline: float | None = None


def _fault(runtime: Runtime[Ctx], point: str) -> None:
    if runtime.context.fault:
        runtime.context.fault(point)


class NodeError(Exception):
    """A coded error with ids only; its text may be persisted as a pending write."""

    def __init__(self, code: str, run_id: str):
        super().__init__(f"{code} (run {run_id})")
        self.code = code


Node = Callable[[RunState, Runtime[Ctx]], dict[str, Any]]


def _conn(runtime: Runtime[Ctx], purpose: Purpose = "internal"):
    return runtime.context.db.as_user(runtime.context.user_id, purpose)


def _call(runtime: Runtime[Ctx]) -> ModelCall:
    ctx = runtime.context
    return ModelCall(ctx.model.name, deadline=ctx.deadline, call_timeout=ctx.model.call_timeout)


def _map_claims(claims: list[Claim], context: ContextItems) -> list[dict[str, Any]]:
    """Store claims by chunk id; a ref not in this call's context is kept as null so verification fails it."""
    by_ref = context.by_ref
    return [{"chunk_id": by_ref[c.ref].chunk_id if c.ref in by_ref else None, "quote": c.quote} for c in claims]


def _stored_context(claims: list[dict[str, Any]], readable: list[retrieval.Hit]) -> tuple[list[Claim], ContextItems]:
    """Rebuild refs for stored claims, over the chunks still readable now."""
    hits = {h.chunk_id: h for h in readable}
    ordered = [hits[c["chunk_id"]] for c in claims if c["chunk_id"] in hits]
    unique = tuple(dict.fromkeys(ordered))
    ref_of = {h.chunk_id: f"c{i + 1}" for i, h in enumerate(unique)}
    return [Claim(ref=ref_of.get(c["chunk_id"] or "", "missing"), quote=c["quote"]) for c in claims], ContextItems(
        unique
    )


# ---- retrieval --------------------------------------------------------------------------------------------------


def retrieve(purpose: Purpose, as_of: Literal["question", "confirmed_event_date"], k: int = 6) -> Node:
    def node(state: RunState, runtime: Runtime[Ctx]) -> dict[str, Any]:
        _fault(runtime, "retrieve:before")
        result: dict[str, Any] = {}
        with _conn(runtime, purpose) as conn:
            if as_of == "question":
                row = conn.execute("SELECT body, as_of FROM app.questions WHERE id = %s", (state["question_id"],))
                q = row.fetchone()
                if q is None:
                    raise NodeError("question_unreadable", state["run_id"])
                query, when = q["body"], q["as_of"]
            else:
                # The as-of date is the one a person confirmed, never the model's proposal.
                c = conn.execute(
                    """SELECT k.body, k.confirmed_type, k.confirmed_event_date, k.facts_version
                       FROM app.complaints k WHERE k.case_id = %s""",
                    (state["case_id"],),
                ).fetchone()
                if c is None or c["confirmed_event_date"] is None:
                    raise NodeError("facts_not_confirmed", state["run_id"])
                query = f"{c['confirmed_type'].replace('_', ' ')} policy. {c['body']}"
                when = c["confirmed_event_date"]
                result["facts_version"] = c["facts_version"]
        # Embedded with no connection held, then searched in a transaction of its own, under the same identity.
        prepared = retrieval.Prepared(runtime.context.embedder, query)
        # Letters are scoped to their own case (ADR-0006); staff questions see whatever RLS allows.
        scope = state["case_id"] if as_of == "confirmed_event_date" else None
        with _conn(runtime, purpose) as conn:
            hits = retrieval.search_prepared(conn, prepared, when, k=k, case_id=scope)
        return result | {"chunk_ids": [h.chunk_id for h in hits]}

    return node


# ---- answering ----------------------------------------------------------------------------------------------------


def _store_answer(
    conn: Conn,
    state: RunState,
    user: str,
    attempt: int,
    abstain: bool,
    body: str,
    claims: list[dict[str, Any]],
    context: ContextItems,
):
    """The answer, with the documents it cites (its sources, which the page names) and, apart from them, every
    document whose text the model was given: its summary may repeat any of them."""
    cited = {c["chunk_id"] for c in claims}
    sources = sorted({h.document_id for h in context.items if h.chunk_id in cited})
    given = sorted({h.document_id for h in context.items})
    conn.execute(
        """INSERT INTO app.answers (id, run_id, user_id, attempt, abstained, body, claims, source_document_ids,
                                    context_document_ids)
           VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s) ON CONFLICT (run_id, attempt) DO NOTHING""",
        (str(uuid4()), state["run_id"], user, attempt, abstain, body, Jsonb(claims), sources, given),
    )
    row = conn.execute(
        "SELECT id FROM app.answers WHERE run_id = %s AND attempt = %s", (state["run_id"], attempt)
    ).fetchone()
    if row is None:  # the answer cites a document the user can no longer read
        raise NodeError("answer_unreadable", state["run_id"])
    return str(row["id"])


def _existing_answer(conn: Conn, state: RunState, attempt: int) -> str | None:
    row = conn.execute(
        "SELECT id FROM app.answers WHERE run_id = %s AND attempt = %s", (state["run_id"], attempt)
    ).fetchone()
    return str(row["id"]) if row else None


def model_answer() -> Node:
    def node(state: RunState, runtime: Runtime[Ctx]) -> dict[str, Any]:
        attempt = state.get("attempt", 0) + 1
        user = runtime.context.user_id
        _fault(runtime, "model_answer:before")
        with _conn(runtime) as conn:
            if done := _existing_answer(conn, state, attempt):
                return {"answer_id": done, "attempt": attempt}
            question = conn.execute("SELECT body FROM app.questions WHERE id = %s", (state["question_id"],)).fetchone()
            context = ContextItems(tuple(retrieval.read_chunks(conn, state.get("chunk_ids", []))))
        try:
            ans = _call(runtime)("answer", lambda: runtime.context.model.answer(question["body"], context))
            abstain, body, claims = ans.abstain, ans.answer, _map_claims(ans.claims, context)
        except ModelError as e:
            abstain, body, claims = True, f"model_failed:{e.kind}", []
        if abstain:
            claims = []
        with _conn(runtime) as conn:
            answer_id = _store_answer(conn, state, user, attempt, abstain, body, claims, context)
        _fault(runtime, "model_answer:after")
        return {"answer_id": answer_id, "attempt": attempt}

    return node


def agent_answer(max_steps: int = 6) -> Node:
    """A tool-calling loop inside one node: the model searches (as the user, under RLS) as often as it likes
    within `max_steps`, then submits. Tool results live only in this loop's memory, never in state (I3)."""

    def node(state: RunState, runtime: Runtime[Ctx]) -> dict[str, Any]:
        attempt = state.get("attempt", 0) + 1
        ctx = runtime.context
        _fault(runtime, "agent_answer:before")
        with _conn(runtime) as conn:
            done = conn.execute(
                "SELECT id, claims FROM app.answers WHERE run_id = %s AND attempt = %s", (state["run_id"], attempt)
            ).fetchone()
            if done:
                # The chunks the loop saw lived only in its memory; the stored claims name the ones to verify.
                chunk_ids = [c["chunk_id"] for c in done["claims"]]
                return {"answer_id": str(done["id"]), "attempt": attempt, "chunk_ids": chunk_ids}
            q = conn.execute("SELECT body, as_of FROM app.questions WHERE id = %s", (state["question_id"],)).fetchone()
        seen: list[retrieval.Hit] = []
        messages: list[BaseMessage] = [SystemMessage(AGENT_SYSTEM.format(as_of=q["as_of"])), HumanMessage(q["body"])]
        submitted: dict[str, Any] | None = None
        for _ in range(max_steps):
            try:
                step: AIMessage = _call(runtime)("agent_step", lambda: ctx.model.agent_step(messages))
            except ModelError:
                break
            messages.append(step)
            if not step.tool_calls:
                break
            for call in step.tool_calls:
                if call["name"] == "submit_answer":
                    submitted = call["args"]
                    break
                if call["name"] == "search":
                    prepared = retrieval.Prepared(ctx.embedder, str(call["args"].get("query", "")))
                    with _conn(runtime) as conn:
                        hits = retrieval.search_prepared(conn, prepared, q["as_of"])
                    seen += [h for h in hits if h not in seen]
                    items = [{"ref": f"c{seen.index(h) + 1}", "text": h.text} for h in hits]
                    messages.append(ToolMessage(json.dumps(items, ensure_ascii=False), tool_call_id=call["id"]))
                else:
                    messages.append(ToolMessage('{"error": "unknown tool"}', tool_call_id=call["id"]))
            if submitted is not None:
                break
        context = ContextItems(tuple(seen))
        if submitted is None:
            abstain, body, claims = True, "agent_gave_no_answer", []
        else:
            try:
                abstain = bool(submitted.get("abstain", True))
                body = str(submitted.get("answer", ""))
                claims = [] if abstain else _map_claims([Claim(**c) for c in submitted.get("claims", [])], context)
            except (ValidationError, TypeError, AttributeError):  # the model's tool arguments, not our code
                abstain, body, claims = True, "model_failed:malformed", []
        with _conn(runtime) as conn:
            answer_id = _store_answer(conn, state, ctx.user_id, attempt, abstain, body, claims, context)
        _fault(runtime, "agent_answer:after")
        return {"answer_id": answer_id, "attempt": attempt, "chunk_ids": [h.chunk_id for h in seen]}

    return node


# ---- verification --------------------------------------------------------------------------------------------------


def verify_citations() -> Node:
    """Checks the answer or draft's claims against the chunks the current user can read now."""

    def node(state: RunState, runtime: Runtime[Ctx]) -> dict[str, Any]:
        _fault(runtime, "verify_citations:before")
        with _conn(runtime, "customer_letter" if state.get("draft_id") else "internal") as conn:
            if state.get("draft_id"):
                row = conn.execute("SELECT claims FROM app.drafts WHERE id = %s", (state["draft_id"],)).fetchone()
                need = True
            else:
                row = conn.execute(
                    "SELECT claims, abstained FROM app.answers WHERE id = %s", (state["answer_id"],)
                ).fetchone()
                need = row is not None and not row["abstained"]
            if row is None:
                return {"verify_result": "unreadable"}
            stored = row["claims"]
            if any(c["chunk_id"] not in state.get("chunk_ids", []) for c in stored):
                return {"verify_result": "unknown_ref"}
            readable = retrieval.read_chunks(conn, [c["chunk_id"] for c in stored])
        claims, context = _stored_context(stored, readable)
        result = verify(claims, context, {h.chunk_id: h for h in readable}, need_claims=need)
        return {"verify_result": result.result}

    return node


# ---- complaints ----------------------------------------------------------------------------------------------------


def model_extract() -> Node:
    def node(state: RunState, runtime: Runtime[Ctx]) -> dict[str, Any]:
        _fault(runtime, "model_extract:before")
        with _conn(runtime) as conn:
            row = conn.execute("SELECT body FROM app.complaints WHERE case_id = %s", (state["case_id"],)).fetchone()
        if row is None:
            raise NodeError("complaint_unreadable", state["run_id"])
        try:
            facts = _call(runtime)("extract_facts", lambda: runtime.context.model.extract_facts(row["body"]))
            return {
                "complaint_type": facts.complaint_type,
                "proposed_event_date": facts.event_date.isoformat() if facts.event_date else None,
            }
        except ModelError:
            return {"complaint_type": None, "proposed_event_date": None}

    return node


def human(kind: Literal["confirm_facts", "approve"]) -> Node:
    """An interrupt and nothing else before it. What the person decided is written through the API (as them,
    under RLS) before the run resumes; the resume value is never trusted for content."""

    def node(state: RunState, runtime: Runtime[Ctx]) -> dict[str, Any]:
        interrupt({"kind": kind, "run_id": state["run_id"], "draft_id": state.get("draft_id")})
        with _conn(runtime) as conn:
            if kind == "confirm_facts":
                row = conn.execute(
                    "SELECT confirmed_type, confirmed_event_date FROM app.complaints WHERE case_id = %s",
                    (state["case_id"],),
                ).fetchone()
                if row is None or row["confirmed_event_date"] is None:
                    raise NodeError("facts_not_confirmed", state["run_id"])
                return {"complaint_type": row["confirmed_type"]}
            row = conn.execute(
                """SELECT a.decision FROM app.approvals a JOIN app.drafts d ON d.id = a.draft_id
                   WHERE a.draft_id = %s AND a.approver_id = %s AND a.sha256 = d.sha256""",
                (state["draft_id"], runtime.context.user_id),
            ).fetchone()
            if row is None:
                raise NodeError("no_decision", state["run_id"])
            return {"decision": row["decision"]}

    return node


LETTER_TYPES = {
    "transfer_scam": "the instant transfer you were deceived into sending",
    "account_fees": "the fee charged to your account",
    "card_disputes": "the card transaction you dispute",
    "other": "your complaint",
}


def render_letter(
    complaint_type: str, event_date: date, policy_quotes: tuple[str, ...], note_quotes: tuple[str, ...] = ()
) -> str:
    """The letter is a fixed template around verified quotes; the model adds no sentences of its own.
    Only quotes from policies appear under "our policy says"; quotes from the customer's call notes are
    labelled as what our notes record, never presented as policy."""

    def bullets(quotes: tuple[str, ...]) -> str:
        return "\n".join(f"- \u201c{q}\u201d" for q in quotes)

    notes = f"Our notes of your call with us record:\n\n{bullets(note_quotes)}\n\n" if note_quotes else ""
    return (
        "Dear customer,\n\n"
        f"Thank you for writing to us about {LETTER_TYPES.get(complaint_type, 'your complaint')} "
        f"on {event_date.day} {event_date:%B %Y}. "
        f"Our policy in force on that date says:\n\n{bullets(policy_quotes)}\n\n"
        f"{notes}"
        "A member of our complaints team will contact you with our decision.\n\n"
        "Yours sincerely,\nComplaints team"
    )


def model_cited() -> Node:
    def node(state: RunState, runtime: Runtime[Ctx]) -> dict[str, Any]:
        version = state.get("attempt", 0) + 1
        user = runtime.context.user_id
        _fault(runtime, "model_cited:before")
        with _conn(runtime, "customer_letter") as conn:
            done = conn.execute(
                "SELECT id FROM app.drafts WHERE run_id = %s AND version = %s", (state["run_id"], version)
            ).fetchone()
            if done:
                return {"draft_id": str(done["id"]), "attempt": version}
            facts = conn.execute(
                "SELECT confirmed_type, confirmed_event_date, facts_version FROM app.complaints WHERE case_id = %s",
                (state["case_id"],),
            ).fetchone()
            if facts is None or facts["facts_version"] != state.get("facts_version"):
                # The sources were retrieved for other facts: retrieve again before writing anything.
                return {"verify_result": "facts_changed", "attempt": version, "draft_id": None}
            context = ContextItems(tuple(retrieval.read_chunks(conn, state.get("chunk_ids", []))))
        from ..models import ComplaintFacts

        cf = ComplaintFacts(complaint_type=facts["confirmed_type"], event_date=facts["confirmed_event_date"])
        try:
            plan = _call(runtime)("plan_letter", lambda: runtime.context.model.plan_letter(cf, context))
        except ModelError:
            return {"verify_result": "model_failed", "attempt": version}
        checked = verify(plan.claims, context, {h.chunk_id: h for h in context.items})
        if not checked.ok:
            return {"verify_result": checked.result, "attempt": version, "draft_id": None}
        with _conn(runtime, "customer_letter") as conn:
            kinds = {
                str(r["id"]): r["kind"]
                for r in conn.execute(
                    "SELECT id, kind FROM app.documents WHERE id = ANY(%s::uuid[])", (checked.document_ids,)
                )
            }
        # The same passage quoted twice appears once.
        pairs = list(
            dict(
                ((h.chunk_id, normalise(q)), (h, q)) for h, q in zip(checked.hits, checked.quotes, strict=True)
            ).values()
        )
        policy = tuple(q for h, q in pairs if kinds.get(h.document_id) == "policy")
        notes = tuple(q for h, q in pairs if kinds.get(h.document_id) == "call_notes")
        if not policy or len(policy) + len(notes) != len(pairs):
            # A letter states policy; a passage from anything else cannot stand in for it.
            return {"verify_result": "no_policy_quote", "attempt": version, "draft_id": None}
        body = render_letter(cf.complaint_type, cf.event_date or date.min, policy, notes)
        claims = [{"chunk_id": h.chunk_id, "quote": q} for h, q in zip(checked.hits, checked.quotes, strict=True)]
        _fault(runtime, "model_cited:rendered")
        draft_id = str(uuid4())
        try:
            with _conn(runtime, "customer_letter") as conn:
                # The facts the body was rendered from; the database refuses them if they changed meanwhile.
                conn.execute(
                    """INSERT INTO app.drafts (id, run_id, case_id, version, body, claims, author_id,
                                               source_document_ids, facts_type, facts_event_date, facts_version)
                       VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)""",
                    (
                        draft_id,
                        state["run_id"],
                        state["case_id"],
                        version,
                        body,
                        Jsonb(claims),
                        user,
                        checked.document_ids,
                        facts["confirmed_type"],
                        facts["confirmed_event_date"],
                        facts["facts_version"],
                    ),
                )
        except psycopg.errors.CheckViolation as e:
            if "facts changed" not in str(e.diag.message_primary or ""):
                raise
            # Retrieve and redraft from the new facts, as the retry policy allows; otherwise a person takes over.
            return {"verify_result": "facts_changed", "attempt": version, "draft_id": None}
        _fault(runtime, "model_cited:after")
        return {"draft_id": draft_id, "attempt": version, "verify_result": None}

    return node


def enqueue_letter() -> Node:
    def node(state: RunState, runtime: Runtime[Ctx]) -> dict[str, Any]:
        _fault(runtime, "enqueue_letter:before")
        try:
            with _conn(runtime) as conn:
                conn.execute(
                    """INSERT INTO app.outbox (id, run_id, draft_id, case_id) VALUES (%s, %s, %s, %s)
                       ON CONFLICT (run_id) DO NOTHING""",
                    (str(uuid4()), state["run_id"], state["draft_id"], state["case_id"]),
                )
        except psycopg.errors.CheckViolation:
            # The database refused: a source lost clearance, the approver lost access, or a newer version
            # exists. A person decides what happens next.
            return {"outcome": "needs_human"}
        _fault(runtime, "enqueue_letter:after")
        return {"outcome": "queued"}

    return node


def finish(outcome: str) -> Node:
    def node(state: RunState, runtime: Runtime[Ctx]) -> dict[str, Any]:
        return {"outcome": outcome}

    return node
