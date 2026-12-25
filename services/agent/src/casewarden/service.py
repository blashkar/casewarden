"""Starting and resuming runs. The API and the MCP server call this; nothing else touches the graphs.

Every call names the acting user, and every resume first loads the run under that user's permissions: a run the
user cannot see does not exist for them, and the thread id always comes from the database, never from the
caller. The user who resumes a run is the user its next segment acts as (I5).
"""

from __future__ import annotations

import contextvars
import hashlib
import logging
import secrets
import threading
import time
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import date
from typing import Any, Literal
from uuid import uuid4

import psycopg
from langchain_core.runnables import RunnableConfig
from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.types import Command
from opentelemetry import trace
from psycopg_pool import ConnectionPool

from .config import STEP_BUDGET_SECONDS
from .db import Database, RunLock, check_capacity
from .embed import Embedder
from .graphs.compiler import compile_workflow, load
from .graphs.nodes import Ctx, NodeError
from .models import Model
from .readiness import Readiness

WORKFLOWS = ("policy_qa", "policy_qa_agent", "complaint")
RunStatus = Literal["running", "waiting", "stopped", "needs_human", "done", "failed"]
Outcome = Literal["answered", "abstained", "queued", "needs_human"]
Pause = Literal["confirm_facts", "approve"]


def _display_text(title: str, text: str | None) -> str | None:
    """Chunks are stored with the document title in front of each paragraph, which helps retrieval; for reading,
    the paragraphs are shown as written."""
    if text is None:
        return None
    return "\n\n".join(p.removeprefix(f"{title}. ") for p in text.split("\n\n"))


# Statuses after which nothing moves the run again: finished, or handed to a person.
CLOSED = ("done", "needs_human", "failed")


def _checkpoint_id(snapshot: Any) -> str | None:
    return snapshot.config.get("configurable", {}).get("checkpoint_id") if snapshot.config else None


def _waiting_for(snapshot: Any) -> Pause | None:
    """The kind of pause a run is at ("confirm_facts" or "approve"), or None if it is not paused."""
    return next((i.value.get("kind") for t in snapshot.tasks for i in t.interrupts), None)


class NotFound(Exception):
    """The run does not exist, or the user may not see it. The two are deliberately the same."""


class WrongState(Exception):
    pass


class RunOpen(Exception):
    """The case already has an open complaint run; it is continued, not started again."""

    def __init__(self, run_id: str):
        super().__init__(f"open run {run_id}")
        self.run_id = run_id


class RunBusy(Exception):
    """Another request is running a step of this run; only one at a time."""


class AlreadyDecided(Exception):
    """This approver has already recorded a different decision on this draft. Nothing was written or resumed."""

    def __init__(self, decision: str):
        super().__init__(decision)
        self.decision = decision


class UnknownUser(Exception):
    """The token's subject is not a user the database knows."""


class QuestionsUnderWay(Exception):
    """The user already has as many questions being answered as one user may; raised before anything is written."""


class RateLimited(Exception):
    """The user has made their calls for this window; nothing was read or written but the count."""

    def __init__(self, retry_after: int):
        super().__init__(f"retry after {retry_after}s")
        self.retry_after = retry_after


@dataclass(frozen=True)
class RateLimit:
    """At most `calls` model-calling actions per user in each window of `window_seconds`, across processes."""

    calls: int
    window_seconds: int


@dataclass(frozen=True)
class SessionPolicy:
    """How long a browser session lives on the server (docs/adr/0014): ended after `idle_seconds` without use, and
    after `lifetime_seconds` whatever its use."""

    idle_seconds: int = 30 * 60
    lifetime_seconds: int = 8 * 60 * 60


def session_hash(session_id: str) -> bytes:
    """What is stored for a session id: its SHA-256. The id is 256 random bits, so the hash needs no salt."""
    return hashlib.sha256(session_id.encode()).digest()


class AtCapacity(Exception):
    """Every worker that runs steps in the background, or every question slot, is busy. Raised before anything is
    written."""


class RunStopped(Exception):
    """A step of the run raised an error. The run is recorded as stopped with `code`, and can be retried."""

    def __init__(self, run_id: str, code: str):
        super().__init__(f"{code} (run {run_id})")
        self.run_id, self.code = run_id, code


def _stop_code(e: Exception) -> str:
    """A short code for an error raised by a step: never its message, which may name more than ids."""
    if isinstance(e, NodeError):
        return e.code
    if isinstance(e, psycopg.errors.InsufficientPrivilege):
        return "forbidden"
    if isinstance(e, psycopg.errors.CheckViolation):
        return "refused"
    return "step_failed"


@dataclass
class RunView:
    run_id: str
    status: RunStatus
    outcome: Outcome | None
    waiting_for: Pause | None
    answer_id: str | None = None
    draft_id: str | None = None
    verify_result: str | None = None
    case_id: str | None = None
    stop_code: str | None = None
    in_progress: bool = False
    # At the approval pause: the decision the caller already recorded on the draft, if any. The run had not
    # continued with it, so the caller can send it again.
    your_decision: Literal["approve", "reject"] | None = None
    # The run's letter once approved and queued: where the dispatcher has got with it.
    letter_status: Literal["queued", "sending", "sent", "held", "failed"] | None = None


log = logging.getLogger("casewarden.service")


class _Step:
    """What an action holds from its first check to the end of the step it starts: a background worker, if the step
    will use one, and the run lock once taken. Released exactly once, on any path, by its last owner: the request,
    or the background job once the executor has accepted it."""

    def __init__(self, slot: threading.BoundedSemaphore | None):
        self.slot = slot
        self.lock: RunLock | None = None
        self.handed_off = False
        self._released = False
        self._guard = threading.Lock()

    def release(self) -> None:
        with self._guard:
            if self._released:
                return
            self._released = True
        try:
            if self.lock is not None:
                self.lock.release()
        finally:
            if self.slot is not None:
                self.slot.release()


class Service:
    def __init__(
        self,
        db: Database,
        model: Model,
        embedder: Embedder,
        checkpointer: BaseCheckpointSaver,
        fault: Callable[[str], None] | None = None,
        step_budget: float = STEP_BUDGET_SECONDS,
        step_workers: int = 0,
        question_workers: int = 0,
        questions_per_user: int = 0,
        rate_limit: RateLimit | None = None,
        sessions: SessionPolicy = SessionPolicy(),
    ):
        """With `step_workers`, the steps that follow an action (starting a complaint, confirming facts, deciding,
        retrying) run in the background on at most that many threads, and the action returns as soon as its own
        writes are committed. Without, they run in the caller's thread, as in tests. With `question_workers`, at most
        that many questions are answered at once, and one more is refused before it writes anything (a question runs
        in its request, so it holds a request thread as well). With `questions_per_user`, one user's questions under
        way are bounded too, below `question_workers`, so one user cannot take every slot. Each pool must have room
        for every question and step at once and more besides, or this raises ValueError naming the settings."""
        self.db, self.model, self.embedder, self.fault = db, model, embedder, fault
        self.readiness = Readiness(db, checkpointer, embedder.name)
        self.step_budget = step_budget
        self.rate_limit = rate_limit
        self.sessions = sessions
        self._pool = ThreadPoolExecutor(step_workers, thread_name_prefix="casewarden-step") if step_workers else None
        self._slots = threading.BoundedSemaphore(step_workers) if step_workers else None
        self._questions = threading.BoundedSemaphore(question_workers) if question_workers else None
        if questions_per_user and question_workers and questions_per_user >= question_workers:
            raise ValueError(
                f"CW_QUESTIONS_PER_USER={questions_per_user} must be below CW_QUESTION_WORKERS={question_workers}, "
                "so that one user cannot take every question slot"
            )
        self._per_user = questions_per_user
        self._asking: dict[str, int] = {}  # questions under way in this process, by user
        self._asking_lock = threading.Lock()
        if question_workers or step_workers:
            pools = {"database": db.pool.max_size, "run lock": db.locks.max_size}
            if isinstance(pool := getattr(checkpointer, "conn", None), ConnectionPool):
                pools["checkpoint"] = pool.max_size
            check_capacity(question_workers, step_workers, pools)
        self.graphs: dict[str, Any] = {
            w: compile_workflow(load(w)).compile(checkpointer=checkpointer) for w in WORKFLOWS
        }

    def _ctx(self, user_id: str) -> Ctx:
        """The context for one segment, whose model calls must all end within the step budget from now."""
        return Ctx(
            user_id=str(user_id),
            db=self.db,
            model=self.model,
            embedder=self.embedder,
            fault=self.fault,
            deadline=time.monotonic() + self.step_budget,
        )

    def _run(self, user_id: str, run_id: str) -> dict[str, Any]:
        with self.db.as_user(user_id) as conn:
            row = conn.execute(
                "SELECT id, thread_id, workflow, status, stop_code, case_id FROM app.runs WHERE id = %s", (run_id,)
            )
            run = row.fetchone()
        if run is None:
            raise NotFound(run_id)
        return run

    def _expect_pause(self, run: dict[str, Any], kind: Literal["confirm_facts", "approve"]) -> None:
        """Refuse an action meant for another pause before anything is written: facts posted while a draft waits
        for approval would otherwise change the confirmed facts and then fail inside the approval step. The
        checkpoint, not the status column, says where the run is paused; a closed run accepts nothing."""
        if run["status"] in CLOSED or _waiting_for(self._snapshot(run)) != kind:
            raise WrongState(str(run["id"]))

    # ---- browser sessions (docs/adr/0014) -----------------------------------------------------------------------

    def start_session(self, user_id: str) -> str:
        """A new session for `user_id` (the token's subject): a fresh 256-bit id from the operating system's CSPRNG,
        of which only the hash is stored. Issued only here, at sign-in; a client never supplies one."""
        session_id = secrets.token_urlsafe(32)
        with self.db.as_user(user_id) as conn:
            if conn.execute("SELECT 1 FROM app.whoami()").fetchone() is None:
                raise UnknownUser(str(user_id))
            conn.execute(
                "SELECT app.start_web_session(%s, %s)", (session_hash(session_id), self.sessions.lifetime_seconds)
            )
        return session_id

    def touch_session(self, user_id: str, session_id: str) -> bool:
        """Whether `session_id` is a live session of `user_id`; using it resets its idle time."""
        with self.db.as_user(user_id) as conn:
            row = conn.execute(
                "SELECT app.touch_web_session(%s, %s) AS live", (session_hash(session_id), self.sessions.idle_seconds)
            ).fetchone()
        return bool(row and row["live"])

    def end_session(self, user_id: str, session_id: str) -> None:
        with self.db.as_user(user_id) as conn:
            conn.execute("SELECT app.end_web_session(%s)", (session_hash(session_id),))

    def end_all_sessions(self, user_id: str) -> int:
        with self.db.as_user(user_id) as conn:
            row = conn.execute("SELECT app.end_all_web_sessions() AS ended").fetchone()
        return int(row["ended"]) if row else 0

    def take_call(self, user_id: str) -> None:
        """Admit one model-calling action for `user_id`: UnknownUser if the token names no user the database knows,
        then RateLimited if their calls for this window are used up. Checked after authentication and before
        anything else, so a refused action reads and writes nothing but the count, and holds no worker or lock. The
        count is kept in the database, so every process serving the user shares it."""
        with self.db.as_user(user_id) as conn:
            if conn.execute("SELECT 1 FROM app.whoami()").fetchone() is None:
                raise UnknownUser(str(user_id))
            if self.rate_limit is None:
                return
            row = conn.execute(
                "SELECT app.take_call(%s, %s) AS wait", (self.rate_limit.calls, self.rate_limit.window_seconds)
            ).fetchone()
        if row and row["wait"]:
            raise RateLimited(int(row["wait"]))

    def _reserve(self) -> threading.BoundedSemaphore | None:
        """A background worker for the step an action will start, or AtCapacity before anything is written."""
        if self._slots is None:
            return None
        if not self._slots.acquire(blocking=False):
            raise AtCapacity()
        return self._slots

    @contextmanager
    def question_slot(self, user_id: str) -> Iterator[None]:
        """A slot for one more of `user_id`'s questions, without waiting: QuestionsUnderWay if they already have as
        many under way as one user may, AtCapacity if every slot is taken. Freed on every path."""
        with self._asking_lock:
            if self._per_user and self._asking.get(user_id, 0) >= self._per_user:
                raise QuestionsUnderWay()
            if self._questions is not None and not self._questions.acquire(blocking=False):
                raise AtCapacity()
            self._asking[user_id] = self._asking.get(user_id, 0) + 1
        try:
            yield
        finally:
            with self._asking_lock:
                left = self._asking.pop(user_id) - 1
                if left:
                    self._asking[user_id] = left
            if self._questions is not None:
                self._questions.release()

    @contextmanager
    def _owning(self, background: bool) -> Iterator[_Step]:
        """What an action will hold, starting with a worker if its step will run in the background (AtCapacity
        before anything is written). Released when the block ends, on any path, unless a background job took it."""
        step = _Step(self._reserve() if background else None)
        try:
            yield step
        finally:
            if not step.handed_off:
                step.release()

    def _lock(self, step: _Step, run_id: str) -> None:
        """Only one request moves a run at a time: from its checks, through what it writes, to the end of the
        segment it starts, in the background or not. Another request for the same run meanwhile gets RunBusy."""
        lock = self.db.try_lock_run(run_id)
        if lock is None:
            raise RunBusy(str(run_id))
        step.lock = lock

    @contextmanager
    def _step(self, run_id: str, background: bool = False) -> Iterator[_Step]:
        with self._owning(background) as step:
            self._lock(step, run_id)
            yield step

    @contextmanager
    def _locked(self, user_id: str, run_id: str, background: bool = False) -> Iterator[tuple[_Step, dict[str, Any]]]:
        """An existing run, held for one action. It is read under the caller's permissions before the lock, so a run
        they may not see is not found rather than busy, and read again once the lock is held: every check, and the
        step, see the run as it is now, never as it was before another action (a handoff, say) committed."""
        self._run(user_id, run_id)
        with self._step(run_id, background) as step:
            yield step, self._run(user_id, run_id)

    def _go(self, user_id: str, run: dict[str, Any], payload: Any, step: _Step) -> RunView:
        """Run the run's next segment as `user_id`: in the background if this service has workers, keeping the run
        lock until it ends, and returning at once with the run running; otherwise here, returning where it ended."""
        if self._pool is None:
            return self._invoke(user_id, run, payload)
        context = contextvars.copy_context()  # the request's trace context, so the step's spans join its trace
        self._pool.submit(context.run, self._background, user_id, run, payload, step)
        step.handed_off = True  # only once accepted: until then the request still releases what it holds
        return RunView(str(run["id"]), "running", None, None, in_progress=True)

    def _background(self, user_id: str, run: dict[str, Any], payload: Any, step: _Step) -> None:
        try:
            self._invoke(user_id, run, payload)
        except Exception as e:  # recorded on the run (stopped, with its code); logged by type and run id only
            log.warning("step of run %s ended with %s", run["id"], type(e).__name__)
        finally:
            step.release()

    def _snapshot(self, run: dict[str, Any]) -> Any:
        return self.graphs[run["workflow"]].get_state({"configurable": {"thread_id": run["thread_id"]}})

    def _set_status(self, user_id: str, run_id: str, status: str, stop_code: str | None = None) -> None:
        with self.db.as_user(user_id) as conn:
            conn.execute(
                """UPDATE app.runs SET status = %s, stop_code = %s
                   WHERE id = %s AND (status, stop_code) IS DISTINCT FROM (%s, %s)""",
                (status, stop_code, run_id, status, stop_code),
            )

    def _invoke(self, user_id: str, run: dict[str, Any], payload: Any) -> RunView:
        graph = self.graphs[run["workflow"]]
        config: RunnableConfig = {"configurable": {"thread_id": run["thread_id"]}}
        # Running while the segment runs; if the process ends mid-step, the run stays running and can be retried.
        self._set_status(user_id, run["id"], "running")
        try:
            graph.invoke(payload, config, context=self._ctx(user_id), durability="sync")
        except Exception as e:
            # A run paused for a person is waiting, whatever happened in the segment: never record it stopped. The
            # error is still traced, by its code only, so a resume that did not advance is visible.
            code = _stop_code(e)
            if _waiting_for(graph.get_state(config)) is None:
                self._set_status(user_id, run["id"], "stopped", code)
                raise RunStopped(str(run["id"]), code) from e
            trace.get_current_span().add_event("casewarden.segment_error", {"casewarden.stop_code": code})
        snapshot = graph.get_state(config)
        values = snapshot.values
        waiting = _waiting_for(snapshot)
        status: RunStatus
        if waiting:
            status, outcome = "waiting", None
        else:
            outcome = values.get("outcome")
            if outcome is None and run["workflow"].startswith("policy_qa"):
                outcome = (
                    self._answer_outcome(user_id, values) if values.get("verify_result") == "ok" else "needs_human"
                )
            status = "needs_human" if outcome == "needs_human" else "done"
        self._set_status(user_id, run["id"], status)
        return RunView(
            str(run["id"]),
            status,
            outcome,
            waiting,
            values.get("answer_id"),
            values.get("draft_id"),
            values.get("verify_result"),
        )

    def _answer_outcome(self, user_id: str, values: dict[str, Any]) -> str:
        with self.db.as_user(user_id) as conn:
            row = conn.execute("SELECT abstained FROM app.answers WHERE id = %s", (values.get("answer_id"),)).fetchone()
        if row is None:
            return "needs_human"
        return "abstained" if row["abstained"] else "answered"

    def case_detail(self, user_id: str, case_id: str) -> dict[str, Any]:
        """A case as the caller may see it: customer name, complaint, confirmed facts and who confirmed them, the
        case documents they may read (with the text of call notes), and the case's runs."""
        with self.db.as_user(user_id) as conn:
            case = conn.execute(
                "SELECT id, opened_on, app.case_customer_name(id) AS customer FROM app.cases WHERE id = %s", (case_id,)
            ).fetchone()
            if case is None:
                raise NotFound(case_id)
            k = conn.execute(
                """SELECT body, received_on, confirmed_type, confirmed_event_date, confirmed_at,
                          app.staff_name(confirmed_by) AS confirmed_by
                   FROM app.complaints WHERE case_id = %s""",
                (case_id,),
            ).fetchone()
            docs = conn.execute(
                """SELECT d.id, d.kind, d.title, d.customer_cleared,
                          CASE WHEN d.kind = 'call_notes'
                               THEN (SELECT string_agg(c.text, E'\n\n' ORDER BY c.ord) FROM app.chunks c
                                     WHERE c.document_id = d.id) END AS text
                   FROM app.documents d WHERE d.case_id = %s ORDER BY d.kind, d.title""",
                (case_id,),
            ).fetchall()
            runs = conn.execute(
                "SELECT id, status, created_at FROM app.runs WHERE case_id = %s ORDER BY created_at DESC", (case_id,)
            ).fetchall()
        return {
            "id": str(case["id"]),
            "opened_on": case["opened_on"].isoformat(),
            "customer": case["customer"],
            "complaint": None
            if k is None
            else {
                "body": k["body"],
                "received_on": k["received_on"].isoformat(),
                "confirmed_type": k["confirmed_type"],
                "confirmed_event_date": k["confirmed_event_date"] and k["confirmed_event_date"].isoformat(),
                "confirmed_by": k["confirmed_by"],
                "confirmed_at": k["confirmed_at"] and k["confirmed_at"].isoformat(),
            },
            "documents": [
                {
                    "id": str(d["id"]),
                    "kind": d["kind"],
                    "title": d["title"],
                    "customer_cleared": d["customer_cleared"],
                    "text": _display_text(d["title"], d["text"]),
                }
                for d in docs
            ],
            "runs": [
                {"id": str(r["id"]), "status": r["status"], "created_at": r["created_at"].isoformat()} for r in runs
            ],
        }

    def status(self, user_id: str, run_id: str) -> RunView:
        """The run's state as the caller may see it; reads no document text."""
        run, snapshot, in_progress = self._settled(user_id, run_id)
        v = snapshot.values
        waiting_for = None if run["status"] in CLOSED or in_progress else _waiting_for(snapshot)
        # A step under way holds the run's lock: the run is running whatever its checkpoint says. Otherwise a run is
        # waiting exactly while its checkpoint is paused for a person; a run recorded as waiting that is not paused
        # stopped between its pause and its next one. A closed run stays closed.
        status: RunStatus
        if run["status"] in CLOSED:
            status = run["status"]
        elif in_progress:
            status = "running"
        elif waiting_for is not None:
            status = "waiting"
        elif run["status"] == "waiting":
            status = "stopped"
        else:
            status = run["status"]
        view = RunView(str(run["id"]), status, v.get("outcome"), waiting_for, None, None, v.get("verify_result"))
        view.case_id = str(run["case_id"]) if run["case_id"] else None
        view.stop_code = run["stop_code"] if status == "stopped" else None
        view.in_progress = in_progress
        if run["workflow"] == "complaint":
            with self.db.as_user(user_id) as conn:
                letter = conn.execute("SELECT status FROM app.outbox WHERE run_id = %s", (run_id,)).fetchone()
            view.letter_status = letter["status"] if letter else None
        if waiting_for == "approve":
            with self.db.as_user(user_id) as conn:
                row = conn.execute(
                    """SELECT a.decision FROM app.approvals a
                       JOIN app.drafts d ON d.id = a.draft_id AND d.sha256 = a.sha256
                       WHERE d.run_id = %s AND a.approver_id = %s ORDER BY d.version DESC LIMIT 1""",
                    (run_id, user_id),
                ).fetchone()
            view.your_decision = row["decision"] if row else None
        return view

    def _settled(self, user_id: str, run_id: str) -> tuple[dict[str, Any], Any, bool]:
        """The run, its checkpoint, and whether a step is under way, read so that they agree. The lock is read before
        and after the run and its checkpoint, so a step that starts or ends meanwhile reads as in progress. When
        neither read finds a step, the checkpoint is read once more: an unchanged checkpoint means no step ran in
        between, so what was read is where the run rests; a changed one is read again."""
        for _ in range(3):
            before = self.db.run_in_progress(run_id)
            run = self._run(user_id, run_id)
            snapshot = self._snapshot(run)
            if before or self.db.run_in_progress(run_id):
                return run, snapshot, True
            if _checkpoint_id(self._snapshot(run)) == _checkpoint_id(snapshot):
                return run, snapshot, False
        return run, snapshot, True  # still moving: report it in progress, and the page asks again

    def recover(self, user_id: str, run_id: str) -> RunView:
        """Retry a run's current step from its last checkpoint, as `user_id`: a run that stopped on an error, or
        whose process ended mid-step. Steps with effects find their stored rows, so nothing is written twice."""
        self.take_call(user_id)
        with self._locked(user_id, run_id, background=True) as (step, run):
            if run["status"] in CLOSED:
                raise WrongState(str(run["id"]))
            snapshot = self._snapshot(run)
            if snapshot.created_at is None:  # no checkpoint: its first step never started, so start it now
                return self._go(user_id, run, self._first_step(user_id, run), step)
            if _waiting_for(snapshot) or not snapshot.next:  # paused for a person, or finished
                raise WrongState(str(run["id"]))
            return self._go(user_id, run, None, step)

    def _first_step(self, user_id: str, run: dict[str, Any]) -> dict[str, Any]:
        """What starts a run's graph: the same for a new run and for one whose first step never started."""
        if run["workflow"] == "complaint":
            return {"run_id": str(run["id"]), "case_id": str(run["case_id"]), "attempt": 0}
        with self.db.as_user(user_id) as conn:
            question = conn.execute("SELECT id FROM app.questions WHERE run_id = %s", (run["id"],)).fetchone()
        if question is None:
            raise NotFound(str(run["id"]))
        return {"run_id": str(run["id"]), "question_id": str(question["id"]), "attempt": 0}

    def hand_to_person(self, user_id: str, run_id: str) -> RunView:
        """Close an open run as `needs_human`, as `user_id`: a run whose step keeps failing, or a draft an
        officer abandons. The database moves it and audits who did. Not while a step of the run is running."""
        with self._locked(user_id, run_id) as (_, run):
            with self.db.as_user(user_id) as conn:
                row = conn.execute("SELECT app.hand_run_to_person(%s) AS moved", (run_id,)).fetchone()
            if not (row and row["moved"]):  # already closed
                raise WrongState(str(run["id"]))
        return self.status(user_id, run_id)

    # ---- policy questions -----------------------------------------------------------------------------------

    def ask(
        self, user_id: str, question: str, as_of: date, workflow: Literal["policy_qa", "policy_qa_agent"] = "policy_qa"
    ) -> RunView:
        self.take_call(user_id)
        with self.question_slot(user_id):  # before anything is written: a full service records nothing
            run_id, question_id = str(uuid4()), str(uuid4())
            with self.db.as_user(user_id) as conn:
                conn.execute(
                    """INSERT INTO app.runs (id, owner_id, thread_id, workflow, status, started_by)
                       VALUES (%s, %s, %s, %s, 'running', %s)""",
                    (run_id, user_id, str(uuid4()), workflow, user_id),
                )
                conn.execute(
                    "INSERT INTO app.questions (id, run_id, user_id, body, as_of) VALUES (%s, %s, %s, %s, %s)",
                    (question_id, run_id, user_id, question, as_of),
                )
            run = self._run(user_id, run_id)
            with self._step(run_id):  # a question is answered within the request, never in the background
                return self._invoke(user_id, run, self._first_step(user_id, run))

    def answer_text(self, user_id: str, answer_id: str) -> dict[str, Any] | None:
        """The stored answer, as its asker may read it. Callers that return it audit `answer_reads(row)`."""
        with self.db.as_user(user_id) as conn:
            return conn.execute(
                """SELECT abstained, body, claims, source_document_ids, context_document_ids
                   FROM app.answers WHERE id = %s""",
                (answer_id,),
            ).fetchone()

    # ---- complaints -----------------------------------------------------------------------------------------

    def start_complaint(self, user_id: str, case_id: str) -> RunView:
        """Start the case's complaint run. A case has one open run at a time; while it has one, this raises
        RunOpen with that run's id."""
        self.take_call(user_id)
        run_id = str(uuid4())
        # A worker, then the new run's lock, before the run is written: a full service writes nothing, and the run is
        # never visible without its lock held.
        with self._step(run_id, background=True) as step:
            try:
                with self.db.as_user(user_id) as conn:
                    conn.execute(
                        """INSERT INTO app.runs (id, case_id, owner_id, thread_id, workflow, status, started_by)
                           VALUES (%s, %s, %s, %s, 'complaint', 'running', %s)""",
                        (run_id, case_id, user_id, str(uuid4()), user_id),
                    )
            except psycopg.errors.UniqueViolation:
                with self.db.as_user(user_id) as conn:
                    open_run = conn.execute(
                        """SELECT id FROM app.runs WHERE case_id = %s AND workflow = 'complaint'
                           AND status IN ('running', 'waiting', 'stopped')""",
                        (case_id,),
                    ).fetchone()
                if open_run is None:  # finished in the meantime: the caller may start again
                    raise WrongState(str(case_id)) from None
                raise RunOpen(str(open_run["id"])) from None
            run = self._run(user_id, run_id)
            return self._go(user_id, run, self._first_step(user_id, run), step)

    def context_chunk_ids(self, user_id: str, run_id: str) -> list[str]:
        """The ids of the chunks the run's last retrieval found (ids only, never text)."""
        return list(self._snapshot(self._run(user_id, run_id)).values.get("chunk_ids", []))

    def proposed_facts(self, user_id: str, run_id: str) -> dict[str, Any]:
        run = self._run(user_id, run_id)
        values = self.graphs[run["workflow"]].get_state({"configurable": {"thread_id": run["thread_id"]}}).values
        return {"complaint_type": values.get("complaint_type"), "event_date": values.get("proposed_event_date")}

    def confirm_facts(self, user_id: str, run_id: str, complaint_type: str, event_date: date) -> RunView:
        """Write the confirmed facts as the officer, then resume the run. The facts are committed before the run
        resumes: if a later step fails, the run is stopped there with the facts confirmed, and a retry continues
        from that step. Unless exactly the case's one complaint was changed, nothing is: the count is checked
        inside the transaction, which then rolls back."""
        self.take_call(user_id)
        with self._locked(user_id, run_id, background=True) as (step, run):
            self._expect_pause(run, "confirm_facts")
            with self.db.as_user(user_id) as conn:
                n = conn.execute(
                    "UPDATE app.complaints SET confirmed_type = %s, confirmed_event_date = %s WHERE case_id = %s",
                    (complaint_type, event_date, run["case_id"]),
                ).rowcount
                if n != 1:
                    raise NotFound(run_id)
            return self._go(user_id, run, Command(resume={"kind": "confirm_facts"}), step)

    def decide(self, user_id: str, run_id: str, decision: Literal["approve", "reject"]) -> RunView:
        """Records the decision as the approver (the database checks role, author, hash and access), then
        resumes the run as them. A decision is recorded once: sending the same one again (after the service stopped
        before the run resumed) resumes the run with it, and a different one is refused with AlreadyDecided, with
        nothing written or resumed. To stop a letter that is approved but not yet queued, hand the run to a
        person."""
        self.take_call(user_id)
        with self._locked(user_id, run_id, background=True) as (step, run):
            self._expect_pause(run, "approve")
            with self.db.as_user(user_id) as conn:
                draft = conn.execute(
                    "SELECT id, sha256 FROM app.drafts WHERE run_id = %s ORDER BY version DESC LIMIT 1", (run_id,)
                ).fetchone()
                if draft is None:
                    raise NotFound(run_id)
                conn.execute(
                    """INSERT INTO app.approvals (id, draft_id, case_id, sha256, approver_id, decision)
                       VALUES (%s, %s, %s, %s, %s, %s) ON CONFLICT (draft_id, approver_id) DO NOTHING""",
                    (str(uuid4()), draft["id"], run["case_id"], draft["sha256"], user_id, decision),
                )
                recorded = conn.execute(
                    "SELECT decision FROM app.approvals WHERE draft_id = %s AND approver_id = %s",
                    (draft["id"], user_id),
                ).fetchone()
                if recorded is None or recorded["decision"] != decision:
                    raise AlreadyDecided(recorded["decision"] if recorded else "unknown")
            return self._go(user_id, run, Command(resume={"kind": "approve"}), step)

    def draft_text(self, user_id: str, run_id: str) -> dict[str, Any] | None:
        self._run(user_id, run_id)
        with self.db.as_user(user_id) as conn:
            return conn.execute(
                """SELECT id, version, body, sha256, source_document_ids FROM app.drafts WHERE run_id = %s
                   ORDER BY version DESC LIMIT 1""",
                (run_id,),
            ).fetchone()
