# ADR-0010: Per-user rate limits, counted in the database

## Context

Every question, every complaint step and every MCP tool call reaches a model or an embedder, which is the
expensive and slow part of the service. One user, by mistake or by script, could take the whole model for
everyone. The API and the MCP server are separate processes, so a count kept in one process's memory would give
each its own budget.

## Decision

- **Who is counted:** the user named by the verified token, through the session identity the database already
  uses (`app.current_user_id()`), never an address or a header the client sets.
- **What is counted:** each action that calls a model: a question (`POST /questions` and the MCP
  `ask_policy_question`), starting a complaint, confirming facts, deciding, retrying, and an MCP policy search.
  Handing a run to a person is never counted: it is how a person stops a letter.
- **Where:** `app.take_call(per_window, window_seconds)`, a definer function over `app.rate_counts`, counts one
  call for the session's user in the current fixed window with one upsert, so concurrent calls at the limit let
  exactly the limit through, and answers how many seconds remain when the call is over the limit. The count is
  shared by every process serving the user. The caller chooses only the limit (`CW_RATE_LIMIT` calls per
  `CW_RATE_WINDOW_SECONDS`, default 30 per 60 seconds), never the user.
- **Known users only:** the same first check refuses a valid token whose subject is not a user the database knows,
  with `401 unknown_user` (as `GET /me` answers it), whether or not a limit is configured.
- **When:** first, after authentication and before reading the run, checking anything, reserving a worker or
  taking a run lock. A refused action writes nothing but the count.
- **The answer:** `429` with `{"detail": "rate_limited"}` and `Retry-After`, the seconds until the window ends. The
  web front end says to wait a minute and try again.

## Alternatives considered

- **A count in each process's memory.** Simple, but the API and the MCP server would each give a user the full
  budget, and a restart would reset it.
- **A limit at a reverse proxy, by address.** It stops floods before they reach the service, but users behind one
  address share a budget, and the proxy does not know which user a token names. It complements this, for traffic
  without a valid token.
- **A sliding window or token bucket.** Smoother at window edges, at the cost of more state per user; a fixed
  window is enough to stop one user from taking the model.

## Consequences

- One database round trip per model-calling action, on a row per user and window.
- At a window's edge a user can make up to twice the limit in a short span; acceptable for this purpose.
- Requests without a valid token are refused before any count, but are not themselves limited here; a deployment
  limits them in front of the service.
- The browser suite runs with a limit it cannot reach (`CW_RATE_LIMIT` in CI and `make e2e`).
- Tests: concurrent calls at the limit let exactly the limit through; a limited action answers `429` with
  `Retry-After` and writes no run and holds no worker; the budget is shared across two services and separate per
  user; `Retry-After` is the end of the window, measured from the start of a window by the database's clock; a token
  for an unknown user is refused on every limited route and by MCP tools, with or without a limit; each model-calling
  action counts and a handoff does not; MCP tools share the budget.
