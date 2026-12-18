# ADR-0011: Liveness and readiness

## Context

A container platform, and the local compose stack, need two answers from each service: is the process alive (or
should it be restarted), and can it do its work now (or should traffic wait). One `/health` that touched the
database would get a healthy process restarted during a database outage; one that did not would send users to a
service that cannot read a case.

## Decision

- **`GET /health` is liveness.** It answers while the process runs, with no database or model call, so nothing
  outside the process gets it restarted.
- **`GET /ready` is readiness**, on the API and on the MCP server. It answers `200 {"status": "ready"}` only when
  three checks pass, each within two seconds:
  - `database`: a query as the app role on its connection pool (the stored embedding models);
  - `checkpointer`: a query on the checkpointer's connection pool;
  - `embedder_mismatch`: the stored vectors were made by the configured embedder (ADR-0008).
  Otherwise it answers `503 {"detail": "not_ready", "code": <check>}`: a code, never a connection string, host or
  error text.
- **The model server is not checked.** A model that is down fails the requests that need it, each on its own path
  (an abstention, or a run a person picks up), while reading cases and runs, and handing a run to a person, still
  work. Failing readiness would take those away as well.
- **Bounded without a token.** A result is reused for two seconds and only one check runs at a time, so calling it
  often cannot flood the database or take the query pool.
- **Recovery without a restart.** Every pool, the checkpointer's included, checks a connection before handing it
  out and replaces one the server dropped, so after a database restart the service is ready again on its own,
  once its pools have reconnected (a few seconds, during which it reads as not ready).
- **Compose:** the API's and the MCP server's health checks use `/ready`, and the web front end starts once the
  API is ready.

## Alternatives considered

- **One endpoint for both.** See the context: it either restarts healthy processes or hides real outages.
- **Checking the model server too.** It would make a model outage stop everything, including the handoff that lets a
  person take over.

## Consequences

- A database outage shows as not ready, not as restarts, and the service returns to ready by itself.
- `/ready` and `/health` are the only routes that need no token; neither returns document text.
- Tests: a ready service answers `200`; a failed database or checkpointer check, or vectors from another embedder,
  answer `503` with the code while `/health` stays `200`; a database that is back makes the service ready again;
  connections ended in the database are replaced and the service is ready again within seconds; a result is reused
  within its two seconds; the MCP server has both routes without a token.
