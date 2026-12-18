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
- Capacity is explicit: at most `CW_STEP_WORKERS` steps at once per service process, and `503` beyond that.
- A step whose model calls need more than the budget ends without them, and a person picks the run up or the
  officer retries; a slower model needs a larger budget, set once.
- Tests: an action answers `202` with its writes committed and the step finishes in the background; a second action
  during a step answers `run_busy`; a full service answers `503` and writes nothing; a step whose process dies leaves
  a retryable run; a complaint or question run whose first step never started is started by a retry, with one run for
  the case; a finished run is not retried; after an interrupted resume, the same decision queues the letter once, a
  different one is refused with nothing queued, and a handoff closes the run with nothing queued; a worker and the
  run lock are released when taking the lock fails or the executor refuses the step; a call that could not end before
  the deadline is not started; the budget defaults agree; the browser flows pass unchanged.
