# ADR-0009: Steps run in the background, within a time budget

## Context

A step of a run (a segment, from one pause to the next) can make several model calls: proposing the facts; then
retrieving, planning the letter, and planning it again if its citations fail; or up to six tool-calling steps for
the agent's answer. Each call may take up to its client timeout (120 seconds for the local model) and is retried
once. Tied to the HTTP request that started it, such a step outlasts any reasonable wait: the front end gives up
while the service is still working, tells the officer something false, and the run, which holds its lock until
the step ends (ADR-0003), answers `run_busy` to anything they try.

## Decision

- **Actions answer `202` and the step runs in the background.** Starting a complaint, confirming facts, deciding
  and retrying each take the run's lock, check, and commit their own writes (the run, the facts, the approval) as
  the user, then answer `202` with the run `running` and `in_progress`. The step that follows runs on a bounded
  pool of worker threads (`CW_STEP_WORKERS`, default 4), as the same user (I5), and the lock passes to it: it is
  held from the request's checks to the end of the step, so a second action meanwhile answers `run_busy`. A
  validation failure is still answered at once, with nothing started.
- **A full pool writes nothing.** A worker is reserved before any write; when none is free the action answers `503`
  with `Retry-After` and a `Problem` (`at_capacity`), and the same request can be sent again.
- **The run page follows the run.** `GET /runs/{id}` reports `in_progress` (read from `pg_locks`, without taking
  the lock). While it is true, the page re-renders from the server after 1, 1, 2, 2 and 4 seconds, then every 8, and
  its status line, a polite live region, announces where the run stopped. Retry is offered only when no step is
  under way.
- **A restart loses no action.** A process that dies mid-step takes its lock with it: the run stays `running`, not
  in progress, and can be retried; steps with effects find their stored rows (ADR-0003). A run whose first step
  never started (no checkpoint yet, for a complaint or a question) is started by Retry from the same first input
  as a new run; a finished or closed run still cannot be retried. An action whose step never
  started is sent again: facts are rewritten, and a decision is recorded once per approver and draft. The run page
  then shows the decision already recorded with a single Continue, which resumes the run with it; a different
  decision is refused (`409 already_decided`, with the recorded one), writing and resuming nothing, so a control
  never does the opposite of what was clicked. A manager who no longer wants the letter hands the run to a person.
- **One budget per step.** `CW_STEP_BUDGET_SECONDS` (default 300) bounds the model calls of a step: each segment
  carries a deadline, and `ModelCall` starts no attempt whose call timeout would run past it; the call fails as
  `out_of_time`, which every node handles as a model failure (an abstention, an unproposed fact, or a letter handed
  to a person). Retrieval, embedding (each query has its own 30-second timeout) and the database are not counted
  against it; they usually take seconds, but up to six agent searches can take longer, so the budget is a bound on
  model time only.
- **Staff questions stay synchronous.** `POST /questions` answers within the request, under the same budget: a
  question has no pause to come back to, and the asker waits for the answer. The front end waits the budget plus a
  60-second margin for retrieval and the network, read from the same `CW_STEP_BUDGET_SECONDS`; the margin is
  typical, not a bound, so a wait that still runs out is reported as `still_working`, never as a refusal. A guard
  test keeps the service's and the front end's defaults equal.
- **Questions are bounded too.** A question holds its request thread, a run lock and, at times, a database
  connection until it is answered, so at most `CW_QUESTION_WORKERS` (default 4) are answered at once per process.
  A slot is taken after the rate limit is checked and before anything is written, without waiting; one more
  question answers `503 at_capacity` with `Retry-After`, recording nothing, and the MCP tool raises a tool error
  that begins `at_capacity`. The slot is freed on every path, a model error or a busy lock included. An MCP
  `search_policies` call takes a slot too, since it may wait on the embedding server holding a request thread.
- **One user cannot take every slot.** At most `CW_QUESTIONS_PER_USER` of one user's questions and searches are
  under way at once per process: unset, half of `CW_QUESTION_WORKERS` rounded down and at least 1 (2 for the
  default 4); set, it must be below `CW_QUESTION_WORKERS`; one more answers `429
  own_questions_under_way` with `Retry-After`, or a tool error beginning with that code, recording nothing. It is
  checked before the shared slots, so a refused question takes none. Another user still finds a slot.
- **Every bound is checked at start-up.** The deployed services refuse to start, naming the setting and why, if
  `CW_QUESTION_WORKERS` is below 2 (one user's share has to leave a slot for someone else), if
  `CW_QUESTIONS_PER_USER`, `CW_DB_SPARE_CONNECTIONS` or (on the API) `CW_STEP_WORKERS` is below 1 (0 would mean no
  bound at all), or if the per-user share is not below the total.
- **Pools are sized from the bounds.** Every question and step holds at most one connection of each pool (the
  database, the run locks, the checkpoints) at a time, so each pool has `CW_QUESTION_WORKERS + CW_STEP_WORKERS +
  CW_DB_SPARE_CONNECTIONS` (default 4) connections, and the service refuses to start, naming the settings and the
  numbers, if any pool has no room beyond the questions and steps. The spare connections keep the requests that
  must stay fast while every question and step is under way (another user's status read, a handoff, a session
  check, and with it every page) from waiting behind them. A query is rewritten and embedded before a connection is
  taken, so a slow embedding server holds no connection. A request that still finds no connection within 10 seconds
  answers `503 pool_exhausted`: unlike `at_capacity`, an earlier write of that request may have been committed, so
  a client reads before it retries, and the web pages ask the user to reload rather than say nothing changed.
- **The bounds are per process.** The API and the MCP server are separate processes, each with its own question
  slots; the MCP server runs no background steps. With the defaults, at most 8 questions and 4 steps are under way
  at once, and the two processes open at most 36 + 24 = 60 connections to Postgres between them, within its default
  of 100.

## Alternatives considered

- **Holding the request for the whole step.** It ties long model work to an HTTP timeout and to the client staying
  connected.
- **Server-sent events instead of polling.** They save a few requests per step at the cost of a long-lived
  connection through every proxy; polling with backoff is enough at a step's timescale.
- **A separate job queue (a table and a worker process).** It survives restarts by itself, but the run's checkpoint
  and lock already give a restarted run a safe retry, so a queue adds a component without adding safety here.
- **Cancelling a step when its client goes away.** A step cannot be safely interrupted between a model call and the
  write that records it; it is left to finish, and its effects are keyed so a retry does not repeat them.

## Consequences

- Clients start an action and follow the run; the web front end does both, and API clients poll `GET /runs/{id}`.
- Capacity is explicit: at most `CW_STEP_WORKERS` steps and `CW_QUESTION_WORKERS` questions at once per service
  process, and `503` beyond that. Raising either raises the connections each pool may open.
- A step whose model calls need more than the budget ends without them, and a person picks the run up or the
  officer retries; a slower model needs a larger budget, set once.
- Tests: an action answers `202` with its writes committed and the step finishes in the background; a second action
  during a step answers `run_busy`; a full service answers `503` and writes nothing; a step whose process dies leaves
  a retryable run; a complaint or question run whose first step never started is started by a retry, with one run for
  the case; a finished run is not retried; after an interrupted resume, the same decision queues the letter once, a
  different one is refused with nothing queued, and a handoff closes the run with nothing queued; a worker and the
  run lock are released when taking the lock fails or the executor refuses the step; a call that could not end before
  the deadline is not started; the budget defaults agree; the browser flows pass unchanged. With every question slot
  and worker held by a slow model, more questions are refused at once with nothing recorded, and another user's
  status read, handoff and session check still answer within two seconds; a user at their share is refused with
  nothing recorded while another user's question is answered; MCP searches share the slots and the share; a bound
  below its minimum, or a share as large as the total, fails at start-up by name; an unset share is half the slots;
  a failed question frees its slot; no query is embedded while a connection is held; an MCP question at capacity is
  a tool error; a pool too small for the bounds fails at start-up; a request that finds no connection answers `503
  pool_exhausted`.
