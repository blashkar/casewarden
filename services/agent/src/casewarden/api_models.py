"""The agent service's response bodies. They are the API's contract: the OpenAPI schema is built from them, and the
web app's types are generated from that schema (apps/web/lib/api), so a change here shows up as a type change there.
No field carries text the route does not already return."""

from __future__ import annotations

from datetime import date, datetime
from typing import Literal

from pydantic import BaseModel

from .models import ComplaintType
from .service import Outcome, Pause, RunStatus


class Problem(BaseModel):
    """Every error body: a code in `detail`, and for some codes the run, the step's stop code, the database rule
    that refused the request, or the decision already recorded. Never document text."""

    detail: str
    code: str | None = None
    run_id: str | None = None
    rule: str | None = None
    decision: str | None = None


class Health(BaseModel):
    status: Literal["ok"]
    model: str


class Ready(BaseModel):
    status: Literal["ready"]


class SessionStarted(BaseModel):
    session_id: str
    # The session's absolute lifetime (CW_SESSION_HOURS), so the web server's cookie expires no earlier or later.
    expires_in: int


class SessionsEnded(BaseModel):
    ended: int


class Me(BaseModel):
    id: str
    handle: str
    name: str
    groups: list[str]


class CaseRow(BaseModel):
    id: str
    opened_on: date
    run_id: str | None


class RunView(BaseModel):
    run_id: str
    status: RunStatus
    outcome: Outcome | None
    waiting_for: Pause | None
    verify_result: str | None
    stop_code: str | None
    # A step of the run is under way (it holds the run's lock): poll again until it is not.
    in_progress: bool


class RunStatusView(RunView):
    case_id: str | None
    # At the approval pause: the decision the caller already recorded on the draft, which the run had not continued
    # with. The page offers to continue with it rather than a new choice.
    your_decision: Literal["approve", "reject"] | None
    # Once the letter is approved and queued: queued, sending (claimed by the dispatcher), sent (accepted by the
    # sender), held (no longer valid to send) or failed.
    letter_status: Literal["queued", "sending", "sent", "held", "failed"] | None


class Source(BaseModel):
    document_id: str
    title: str


class Answer(BaseModel):
    """The verified quotes are the answer. The model's own wording is the summary, always marked unverified: quote
    checks prove the words exist in the source, not that the summary follows from them. An abstention has no quotes
    and no summary. `sources` names the documents the quotes come from."""

    abstained: bool
    quotes: list[str]
    sources: list[Source]
    summary: str | None
    summary_verified: Literal[False]


class QuestionView(RunView):
    answer: Answer | None


class ProposedFacts(BaseModel):
    complaint_type: ComplaintType | None
    event_date: date | None


class Draft(BaseModel):
    draft_id: str
    version: int
    body: str
    sha256: str


class Complaint(BaseModel):
    body: str
    received_on: date
    confirmed_type: ComplaintType | None
    confirmed_event_date: date | None
    confirmed_by: str | None
    confirmed_at: datetime | None


class CaseDocument(BaseModel):
    id: str
    kind: Literal["policy", "call_notes", "fraud_file", "letter_template"]
    title: str
    customer_cleared: bool
    text: str | None


class CaseRun(BaseModel):
    id: str
    status: RunStatus
    created_at: datetime


class CaseDetail(BaseModel):
    id: str
    opened_on: date
    customer: str | None
    complaint: Complaint | None
    documents: list[CaseDocument]
    runs: list[CaseRun]
