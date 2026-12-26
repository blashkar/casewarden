"""The agent service's HTTP API.

Identity comes only from a short-lived signed token (EdDSA with an Ed25519 key only the web server holds, audience
exactly `agent`, at most 60 seconds, subject = user id; docs/adr/0013) that the web app mints for its logged-in
user; no request field can name another user. Run ids are looked up
under the caller's permissions, so a run they cannot see is a 404, the same as one that does not exist. Errors
carry codes, never document text.
"""

from __future__ import annotations

import argparse
import json
from datetime import date, timedelta
from pathlib import Path
from typing import Annotated, Any, Literal, cast
from uuid import UUID

import psycopg
from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, Response
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from psycopg_pool import PoolTimeout
from pydantic import BaseModel, Field, field_validator

from . import api_models as out
from . import openapi_ts, retrieval, telemetry, tokens
from .checkpoints import postgres_checkpointer
from .config import REPO, settings
from .db import Database, pool_size
from .embed import check_embedder, make_embedder
from .limits import QUESTION_MAX, QUESTION_MIN, check_question
from .models import make_model
from .service import (
    AlreadyDecided,
    AtCapacity,
    NotFound,
    QuestionsUnderWay,
    RateLimit,
    RateLimited,
    RunBusy,
    RunOpen,
    RunStopped,
    RunView,
    Service,
    SessionPolicy,
    UnknownUser,
    WrongState,
)

# Routes whose responses carry document-derived text; each must write 'read' audit rows. A route added to the app
# fails tests/test_api.py::test_every_route_is_classified until it is listed here or in NO_CONTENT_ROUTES.
CONTENT_ROUTES = {("POST", "/questions"), ("GET", "/runs/{run_id}/draft"), ("GET", "/cases/{case_id}")}
NO_CONTENT_ROUTES = {
    ("GET", "/health"),
    ("GET", "/ready"),
    ("GET", "/me"),
    ("POST", "/sessions"),
    ("POST", "/sessions/check"),
    ("POST", "/sessions/end"),
    ("POST", "/sessions/end-all"),
    ("GET", "/cases"),
    ("POST", "/complaints"),
    ("GET", "/runs/{run_id}"),
    ("GET", "/runs/{run_id}/facts"),
    ("POST", "/runs/{run_id}/facts"),
    ("POST", "/runs/{run_id}/decision"),
    ("POST", "/runs/{run_id}/retry"),
    ("POST", "/runs/{run_id}/handoff"),
}
# ---- request and response bodies ------------------------------------------------------------------------------


def as_of_in_range(d: date) -> bool:
    """Policies are dated; a date far outside the library's range is a mistake, not a question."""
    return date(2000, 1, 1) <= d <= date.today() + timedelta(days=365)


class Question(BaseModel):
    question: str = Field(min_length=QUESTION_MIN, max_length=QUESTION_MAX)
    as_of: date
    mode: Literal["pipeline", "agent"] = "pipeline"

    @field_validator("question")
    @classmethod
    def acceptable_text(cls, v: str) -> str:
        check_question("question", v)  # the same rules as over MCP (casewarden.limits)
        return v

    @field_validator("as_of")
    @classmethod
    def sane_date(cls, v: date) -> date:
        if not as_of_in_range(v):
            raise ValueError("as_of must be between 2000-01-01 and one year from today")
        return v


class SessionRef(BaseModel):
    """A session id, in the body so it never appears in a URL or an access log."""

    session_id: str = Field(min_length=40, max_length=64, pattern=r"^[A-Za-z0-9_-]+$")


class StartComplaint(BaseModel):
    case_id: UUID


class Facts(BaseModel):
    complaint_type: Literal["transfer_scam", "account_fees", "card_disputes", "other"]
    event_date: date

    @field_validator("event_date")
    @classmethod
    def sane_date(cls, v: date) -> date:
        if not as_of_in_range(v):
            raise ValueError("event_date must be between 2000-01-01 and one year from today")
        return v


class Decision(BaseModel):
    decision: Literal["approve", "reject"]


def view(v: RunView) -> out.RunView:
    return out.RunView(
        run_id=v.run_id,
        status=v.status,
        outcome=v.outcome,
        waiting_for=v.waiting_for,
        verify_result=v.verify_result,
        stop_code=v.stop_code,
        in_progress=v.in_progress,
    )


# ---- app ----------------------------------------------------------------------------------------------------------


_bearer = HTTPBearer(auto_error=False)


def current_user(request: Request, creds: Annotated[HTTPAuthorizationCredentials | None, Depends(_bearer)]) -> str:
    if creds is None:
        raise HTTPException(401, "missing_token")
    try:
        return tokens.verify(creds.credentials, request.app.state.verify_keys)
    except tokens.TokenError as e:
        raise HTTPException(401, e.code) from e


User = Annotated[str, Depends(current_user)]


def create_app(service: Service, verify_keys: tokens.VerifyKeys) -> FastAPI:
    """The API. It verifies agent tokens with public keys only (docs/adr/0013): it cannot mint one."""
    errors: dict[int | str, dict[str, Any]] = {code: {"model": out.Problem} for code in (401, 403, 404, 409, 429, 503)}
    # FastAPI's own telemetry stays off: it would record raw paths and queries, read baggage and record exception
    # messages. The request span is telemetry.http_middleware's, with the route template and the caller's trace.
    app = FastAPI(
        title="casewarden agent service",
        version="0.3.0",
        responses=errors,
        telemetry={"tracing": False, "metrics": False, "logs": False, "operation_spans": False},
    )
    app.state.verify_keys = verify_keys
    app.middleware("http")(telemetry.http_middleware())

    @app.exception_handler(RequestValidationError)
    def invalid(_: Request, e: RequestValidationError) -> JSONResponse:
        # FastAPI's own body, without the submitted values (`input`, `ctx`): they can be long, are the user's text,
        # and may not even be encodable (a lone surrogate).
        detail = [{"type": err["type"], "loc": list(err["loc"]), "msg": err["msg"]} for err in e.errors()]
        return JSONResponse({"detail": detail}, 422)

    @app.exception_handler(NotFound)
    def not_found(_: Request, __: NotFound) -> JSONResponse:
        return JSONResponse({"detail": "not_found"}, 404)

    @app.exception_handler(WrongState)
    def wrong_state(_: Request, __: WrongState) -> JSONResponse:
        return JSONResponse({"detail": "wrong_state"}, 409)

    @app.exception_handler(RunOpen)
    def open_run(_: Request, e: RunOpen) -> JSONResponse:
        return JSONResponse({"detail": "run_open", "run_id": e.run_id}, 409)

    @app.exception_handler(UnknownUser)
    def unknown_user(_: Request, __: UnknownUser) -> JSONResponse:
        # A valid token for a user who is not (or no longer) in the database, as GET /me answers it.
        return JSONResponse({"detail": "unknown_user"}, 401)

    @app.exception_handler(RateLimited)
    def rate_limited(_: Request, e: RateLimited) -> JSONResponse:
        return JSONResponse({"detail": "rate_limited"}, 429, headers={"Retry-After": str(e.retry_after)})

    @app.exception_handler(AlreadyDecided)
    def already_decided(_: Request, e: AlreadyDecided) -> JSONResponse:
        return JSONResponse({"detail": "already_decided", "decision": e.decision}, 409)

    @app.exception_handler(AtCapacity)
    def at_capacity(_: Request, __: AtCapacity) -> JSONResponse:
        # Nothing was written; the same request can simply be sent again.
        return JSONResponse({"detail": "at_capacity"}, 503, headers={"Retry-After": "5"})

    @app.exception_handler(QuestionsUnderWay)
    def own_questions(_: Request, __: QuestionsUnderWay) -> JSONResponse:
        # The asker's own questions fill their share; nothing was written, and a slot frees as soon as one ends.
        return JSONResponse({"detail": "own_questions_under_way"}, 429, headers={"Retry-After": "5"})

    @app.exception_handler(PoolTimeout)
    def pool_exhausted(_: Request, __: PoolTimeout) -> JSONResponse:
        # Pools are sized for every question and step at once (docs/adr/0009), so this means they were not. Unlike
        # at_capacity, an earlier write of the same request may already have been committed: read before retrying.
        return JSONResponse({"detail": "pool_exhausted"}, 503, headers={"Retry-After": "5"})

    @app.exception_handler(RunBusy)
    def busy(_: Request, __: RunBusy) -> JSONResponse:
        return JSONResponse({"detail": "run_busy"}, 409)

    @app.exception_handler(RunStopped)
    def stopped(_: Request, e: RunStopped) -> JSONResponse:
        # A step raised an error; the run keeps its last checkpoint, is recorded as stopped and can be retried.
        return JSONResponse({"detail": "run_stopped", "code": e.code, "run_id": e.run_id}, 409)

    @app.exception_handler(psycopg.errors.InsufficientPrivilege)
    def forbidden(_: Request, __: Exception) -> JSONResponse:
        return JSONResponse({"detail": "forbidden"}, 403)

    @app.exception_handler(psycopg.errors.CheckViolation)
    def refused(_: Request, e: psycopg.errors.CheckViolation) -> JSONResponse:
        # The database's own messages name rules, never content (see 002_rls.sql).
        return JSONResponse({"detail": "refused", "rule": str(e.diag.message_primary or "")}, 409)

    # Liveness: the process answers. No database or model, so an outage elsewhere never gets it restarted.
    @app.get("/health")
    async def health() -> out.Health:  # async: it never waits for a worker thread
        return out.Health(status="ok", model=service.model.name)

    # Readiness: the process can do its work now (docs/adr/0011). 503 names the failed check by a short code.
    @app.get("/ready", response_model=out.Ready, responses={503: {"model": out.Problem}})
    async def ready() -> Any:
        failure = await service.readiness.failure()
        if failure is not None:
            return JSONResponse({"detail": "not_ready", "code": failure}, 503)
        return out.Ready(status="ready")

    @app.get("/me")
    def me(uid: User) -> out.Me:
        with service.db.as_user(uid) as conn:
            row = conn.execute("SELECT id, handle, display_name, groups FROM app.whoami()").fetchone()
        if row is None:
            raise HTTPException(401, "unknown_user")
        return out.Me(id=str(row["id"]), handle=row["handle"], name=row["display_name"], groups=row["groups"])

    @app.get("/cases")
    def cases(uid: User) -> list[out.CaseRow]:
        with service.db.as_user(uid) as conn:
            rows = conn.execute(
                """SELECT c.id, c.opened_on,
                          (SELECT r.id FROM app.runs r WHERE r.case_id = c.id
                           ORDER BY r.created_at DESC LIMIT 1) AS run_id
                   FROM app.cases c ORDER BY c.opened_on DESC"""
            ).fetchall()
        return [
            out.CaseRow(id=str(r["id"]), opened_on=r["opened_on"], run_id=r["run_id"] and str(r["run_id"]))
            for r in rows
        ]

    @app.post("/questions")
    def ask(body: Question, uid: User) -> out.QuestionView:
        wf: Literal["policy_qa", "policy_qa_agent"] = "policy_qa_agent" if body.mode == "agent" else "policy_qa"
        v = service.ask(uid, body.question, body.as_of, wf)
        # An answer whose citations did not verify is not shown; the run is handed to a person.
        answer = service.answer_text(uid, v.answer_id) if v.answer_id and v.verify_result == "ok" else None
        if answer is not None:
            with service.db.as_user(uid) as conn:
                retrieval.record_reads(conn, uid, "api", retrieval.answer_reads(answer))
        return out.QuestionView(**view(v).model_dump(), answer=_answer(service, uid, answer))

    # The actions that start a step answer 202: their own writes are committed, and the step runs in the background
    # until the run pauses, stops or ends. GET /runs/{run_id} follows it (in_progress) (docs/adr/0009).
    @app.post("/complaints", status_code=202)
    def start(body: StartComplaint, uid: User) -> out.RunView:
        return view(service.start_complaint(uid, str(body.case_id)))

    @app.get("/cases/{case_id}")
    def case_detail(case_id: UUID, uid: User) -> out.CaseDetail:
        detail = service.case_detail(uid, str(case_id))
        with service.db.as_user(uid) as conn:
            retrieval.record_reads(
                conn,
                uid,
                "api",
                {d["id"] for d in detail["documents"] if d["text"] is not None},
                complaint_of_case=detail["id"] if detail["complaint"] else None,
            )
        return out.CaseDetail.model_validate(detail)

    @app.get("/runs/{run_id}")
    def run_status(run_id: UUID, uid: User) -> out.RunStatusView:
        v = service.status(uid, str(run_id))
        return out.RunStatusView(
            **view(v).model_dump(), case_id=v.case_id, your_decision=v.your_decision, letter_status=v.letter_status
        )

    @app.get("/runs/{run_id}/facts")
    def proposed(run_id: UUID, uid: User) -> out.ProposedFacts:
        return out.ProposedFacts.model_validate(service.proposed_facts(uid, str(run_id)))

    @app.post("/runs/{run_id}/facts", status_code=202)
    def confirm(run_id: UUID, body: Facts, uid: User) -> out.RunView:
        return view(service.confirm_facts(uid, str(run_id), body.complaint_type, body.event_date))

    @app.get("/runs/{run_id}/draft")
    def draft(run_id: UUID, uid: User) -> out.Draft:
        d = service.draft_text(uid, str(run_id))
        if d is None:
            raise NotFound(str(run_id))
        with service.db.as_user(uid) as conn:
            retrieval.record_reads(conn, uid, "api", {str(x) for x in d["source_document_ids"]})
        return out.Draft(draft_id=str(d["id"]), version=d["version"], body=d["body"], sha256=d["sha256"])

    @app.post("/runs/{run_id}/decision", status_code=202)
    def decide(run_id: UUID, body: Decision, uid: User) -> out.RunView:
        return view(service.decide(uid, str(run_id), body.decision))

    @app.post("/runs/{run_id}/retry", status_code=202)
    def retry(run_id: UUID, uid: User) -> out.RunView:
        return view(service.recover(uid, str(run_id)))

    @app.post("/runs/{run_id}/handoff")
    def handoff(run_id: UUID, uid: User) -> out.RunView:
        return view(service.hand_to_person(uid, str(run_id)))

    # Browser sessions (docs/adr/0014), for the web server, which signs the token for the user signing in or using
    # one. Each acts for the token's user only; a session id comes in the body, never in a URL.
    @app.post("/sessions", status_code=201)
    def start_session(uid: User) -> out.SessionStarted:
        return out.SessionStarted(session_id=service.start_session(uid), expires_in=service.sessions.lifetime_seconds)

    @app.post("/sessions/check", status_code=204, responses={401: {"model": out.Problem}})
    def check_session(body: SessionRef, uid: User) -> Response:
        if not service.touch_session(uid, body.session_id):
            raise HTTPException(401, "session_ended")
        return Response(status_code=204)

    @app.post("/sessions/end", status_code=204)
    def end_session(body: SessionRef, uid: User) -> Response:
        service.end_session(uid, body.session_id)
        return Response(status_code=204)

    @app.post("/sessions/end-all")
    def end_all_sessions(uid: User) -> out.SessionsEnded:
        return out.SessionsEnded(ended=service.end_all_sessions(uid))

    return app


def _answer(service: Service, uid: str, row: dict[str, Any] | None) -> out.Answer | None:
    if row is None:
        return None
    sources: list[out.Source] = []
    if row["claims"]:
        with service.db.as_user(uid) as conn:
            titles = {
                str(r["id"]): r["title"]
                for r in conn.execute(
                    "SELECT id, title FROM app.documents WHERE id = ANY(%s::uuid[])", (row["source_document_ids"],)
                )
            }
        sources = [out.Source(document_id=k, title=v) for k, v in titles.items()]
    return out.Answer(
        abstained=row["abstained"],
        quotes=[c["quote"] for c in row["claims"]],
        sources=sources,
        summary=None if row["abstained"] else row["body"],  # an abstention returns no model text
        summary_verified=False,
    )


API_TYPES = REPO / "apps" / "web" / "lib" / "api"


def generated_api_files() -> dict[Path, str]:
    """The API's OpenAPI schema and the web app's TypeScript types generated from it, as committed. Built in-process
    from the routes and their models, with no service, database or server behind them."""
    unused = tokens.VerifyKeys.from_jwks({"keys": [tokens.SigningKey.generate().public_jwk()]})  # schema only
    schema = create_app(cast(Service, None), unused).openapi()
    return {
        API_TYPES / "openapi.json": json.dumps(schema, indent=2, sort_keys=True) + "\n",
        API_TYPES / "schema.ts": openapi_ts.typescript(schema),
    }


def write_api_files(argv: list[str] | None = None) -> None:
    argparse.ArgumentParser(description="Write the API's OpenAPI schema and the web app's types").parse_args(argv)
    for path, text in generated_api_files().items():
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
        print(path.relative_to(REPO))


def build_service(steps: bool = True) -> Service:
    """The service as deployed; without `steps`, for a process that only answers questions (the MCP server), with no
    background workers. Each pool has room for every question and step at once, plus spare connections for everything
    else. A failure at start-up (the embedder, the checkpoint tables, anything) closes every pool opened so far, so
    the process exits at once instead of waiting on their worker threads."""
    s = settings()
    s.check_bounds(steps)
    step_workers = s.step_workers if steps else 0
    size = pool_size(s.question_workers, step_workers, s.spare_connections)
    db = Database(s.dsn("cw_app"), max_size=size)
    checkpointer = None
    try:
        embedder = make_embedder(s.embedder, s.ollama_url, REPO / ".cache" / "embeddings")
        check_embedder(db.embed_models(), embedder.name)  # fail at startup, not with quietly poor answers
        checkpointer = postgres_checkpointer(s.dsn("cw_checkpoint"), size)  # checks the migration's tables are there
        return Service(
            db,
            make_model(s.model, s.ollama_url, s.ollama_model),
            embedder,
            checkpointer,
            step_budget=s.step_budget,
            step_workers=step_workers,
            question_workers=s.question_workers,
            questions_per_user=s.questions_per_user,
            rate_limit=RateLimit(s.rate_limit, s.rate_window_seconds),
            sessions=SessionPolicy(s.session_idle_minutes * 60, s.session_hours * 3600),
        )
    except BaseException:
        if checkpointer is not None:
            checkpointer.conn.close()  # type: ignore[union-attr]
            postgres_checkpointer.cache_clear()
        db.close()
        raise


def main(argv: list[str] | None = None) -> None:
    import uvicorn

    ap = argparse.ArgumentParser(description="Run the agent service (binds to localhost)")
    ap.add_argument("--port", type=int, default=8100)
    # 127.0.0.1 by default; inside a container 0.0.0.0, with compose publishing the port on the host's loopback only.
    ap.add_argument("--host", default="127.0.0.1")
    args = ap.parse_args(argv)
    telemetry.setup("casewarden-api")
    uvicorn.run(create_app(build_service(), settings().agent_verify_keys), host=args.host, port=args.port)


if __name__ == "__main__":
    main()
