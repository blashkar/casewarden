# ADR-0009: Time budgets for one request

## Context

A step of a run (a segment, from one pause to the next) can make several model calls: proposing the facts; then
retrieving, planning the letter, and planning it again if its citations fail; or up to six tool-calling steps for
the agent's answer. Each call may take up to its client timeout (120 seconds for the local model) and is retried
once. The web front end calls the agent service and waits for the step to finish. If the front end stops waiting
while the service is still working, the officer is told something false, and the run, which holds its run lock
until the step ends (ADR-0003), answers `run_busy` to anything they try.

## Decision

- **One budget per step, one setting.** `CW_STEP_BUDGET_SECONDS` (default 300) is how long one request may spend
  running a step. The service sets a deadline at the start of every segment, and `ModelCall` starts no attempt
  whose call timeout would run past it: the call fails as `out_of_time`, which each node already handles as a model
  failure (an abstention, an unproposed fact, or a letter handed to a person). So the model calls of a step end
  within its budget.
- **The front end waits longer than the budget.** It waits the same `CW_STEP_BUDGET_SECONDS`, read from its own
  environment, plus a 60-second margin for retrieval, the database and the network, which the budget does not
  bound. The two defaults are one number: `tests/test_guards.py` fails if the service's and the front end's
  differ, and a web unit test checks that the wait always exceeds the budget.
- **A wait that still runs out says so.** The front end reports `still_working`, not a refusal: the run page says
  the run is still working and to refresh, a reply that is still starting leads back to the case page and its
  open run, and a question asks to be asked again.
- Staff questions (`POST /questions`) stay synchronous under the same budget.

## Alternatives considered

- **Two independent timeouts, tuned by hand.** That is what drifted: a front-end wait shorter than one model call
  and its retry.
- **Cancelling the step when the front end gives up.** A step cannot be safely interrupted between a model call and
  the write that records it; it is left to finish, and its effects are keyed so a later retry does not repeat them.

## Consequences

- A step whose calls need more than the budget ends without them, and the run takes the model-failure path: a
  person picks it up, or the officer retries.
- The budget is a bound on waiting, not a quality setting: a slower model needs a larger budget, set once.
- Long model work is still tied to an HTTP request. Running steps in the background, with the request answering
  `202` and the page following the run's status, removes that tie; this record will be updated when it does.
- Tests: a call that could not end before the deadline is not started; a step with a budget shorter than one call
  makes no call and hands the letter to a person; the defaults agree; and the wait exceeds the budget.
