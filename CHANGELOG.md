# Changelog

All notable changes to this project are recorded here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and versions follow
[Semantic Versioning](https://semver.org/spec/v2.0.0.html). Until 1.0.0, a minor version may change the API,
the database schema or a retrieval config's hash.

## [Unreleased]

### Changed

- **What an MCP client receives, with MCP SDK 2.4.1:** a result's text is compact JSON; a search that finds nothing
  returns the text `[]` instead of no content; the tool schemas no longer carry generated titles; and the message for
  an argument that is missing or of the wrong type no longer repeats the submitted value. Structured results are
  unchanged.

### Security

- **The MCP server checks the Host and Origin headers whatever address it binds to,** in the container too. On `/mcp`
  it accepts only the loopback names (`127.0.0.1`, `localhost`, `[::1]`) at its own port: another `Host` gets `421`,
  another `Origin` gets `403`, and a request without an `Origin` passes. A valid token is still required. A container
  must publish the port under the same number as `--port`.

## [0.3.0] - 2026-12-26

The service under load and across processes: steps run in the background within a time budget, questions and
database connections are bounded per process and per user, a dispatcher of its own sends approved letters, browser
sessions live on the server and agent tokens are Ed25519-signed, and every document a model reads is audited.

### Added

- **Steps run in the background:** starting a complaint, confirming facts, deciding and retrying answer `202` once
  their own writes are committed; the step runs on a bounded pool (`CW_STEP_WORKERS`) as the same user, holding the
  run's lock, and the run page follows `GET /runs/{id}` (`in_progress`) until the run pauses, stops or ends. A full
  pool answers `503 at_capacity` with `Retry-After` and writes nothing (ADR-0009).
- **One time budget per step:** `CW_STEP_BUDGET_SECONDS` (default 300) bounds the model calls of a step, and the web
  front end waits that long plus a margin; if a wait still runs out, the page says the run is still working, never
  that it was refused (ADR-0009).
- **Per-user rate limits:** each user may make `CW_RATE_LIMIT` model-calling actions (questions, complaint steps,
  retries and MCP tools) per `CW_RATE_WINDOW_SECONDS` (default 30 per 60), across the API and the MCP server;
  beyond that the service answers `429 rate_limited` with `Retry-After`. Handing a run to a person is never limited
  (ADR-0010).
- **The dispatcher runs in the stack.** `casewarden-dispatcher` is a long-running service with its own container,
  holding only the `cw_dispatch` password. It makes a pass every `CW_DISPATCH_INTERVAL_SECONDS` (default 5),
  finishes the pass under way before it stops, is healthy while its passes reach the database, and restarts after
  an unexpected error. Its only sender is a local demo (`CW_SENDER=demo`, which it refuses to start without) that
  writes each letter to a file in the container, once per idempotency key and only complete, and delivers nothing.
  Once a letter is approved, the run page's status follows it (`letter_status` on `GET /runs/{id}`) until it is
  sent, or says what to do when it was held or failed.
- **Readiness:** `GET /ready` on the API and the MCP server answers `200` only when the database, the checkpointer
  and the stored vectors' embedder check out, and `503` with the failed check's code otherwise; `GET /health` stays
  liveness. Every connection pool replaces connections the server dropped (ADR-0011).
- **One trace per action:** the web server sends W3C trace context to the agent service, so one trace holds the
  server action, the API request, the step it starts in the background and its nodes and model calls. Spans carry
  ids, route templates, codes and counts only, and are exported only to a configured OTLP endpoint (ADR-0012).
- **Typed API contract:** every route declares a response model, and every error body is a `Problem`. The OpenAPI
  schema and the web app's types are generated from them (`casewarden-openapi`) into `apps/web/lib/api`.
- **Injected-letter study** (`make injection`): instructions planted in call notes and complaints, against both
  workflows, with the fake and the local model, reported as rates in the threat model, and a regression test for
  each attack against a model that obeys it.
- `corpus/generate_heldout.py`, the generator for the pre-registered held-out question set.

### Changed

- **Questions are bounded per process and per user.** Each process answers at most `CW_QUESTION_WORKERS` (default
  4) questions at once, over the API and over MCP (searches included); one more answers `503 at_capacity` with
  nothing recorded. One user may have at most `CW_QUESTIONS_PER_USER` under way (by default half the slots, at least
  1), so another user still finds a slot; beyond it `429 own_questions_under_way`. Every connection pool is sized for
  all questions and steps at once plus `CW_DB_SPARE_CONNECTIONS` (default 4), so status reads, handoffs and session
  checks stay fast under full load. A request that still finds no connection answers `503 pool_exhausted`, never
  `500`, and the pages ask the user to reload to see what was saved (ADR-0009).
- **Questions and searches share one set of input limits:** 3 to 2000 characters, at least 3 besides surrounding
  whitespace, with no NUL character and no lone surrogate, over the API (`422`, without echoing the text; the ask
  form says what the limits are) and MCP (a tool error beginning `invalid_input`), before anything is counted or
  written.
- **The service's own MCP refusals reach the client with their code:** `invalid_input`, `rate_limited` (with the
  seconds to wait), `at_capacity`, `own_questions_under_way` and `unknown_user`, on both tools.
- **Checkpoint tables are created once,** by `casewarden-migrate` as `cw_checkpoint`, under an advisory lock; the API
  and the MCP server only check they are there and current, and fail with a clear message if not.
- **Starting the stack keeps its data.** The one-shot setup migrates at every start but seeds only an empty database
  (`casewarden-seed --if-empty`), so runs, letters and the audit trail survive `make up`. Replacing the data is
  explicit: `make reset`, or `casewarden-seed` without the flag.
- The ask form's as-of date defaults to today.
- **orjson is no longer installed.** LangGraph (1.3.4), LangSmith (0.18.0) and langchain-core (1.9.5) now use
  meteorjson 3.13.0, a temporary fork of orjson. The checkpoint tables are unchanged, and runs paused before the
  upgrade resume after it.
- **Python dependency updates arrive through a rolling cooldown** of a week, which Dependabot's uv updates match;
  security updates are not delayed (SECURITY.md).

### Fixed

- **An answer's read audit covers every document the model was given.** The model's summary may repeat text from
  any document in its context, cited or not, so returning an answer (API or MCP) writes a `read` row for each of
  them. They are stored as `answers.context_document_ids` (migration 016), apart from the cited sources the page
  names, and an answer is readable only while its asker can read them all. An abstention is returned without the
  model's text (`summary` is `null`) and reads nothing.
- **A case has one complaint.** Migration 017 adds a unique constraint on `complaints.case_id`; confirming facts
  checks that it changed exactly that one complaint inside its transaction, so otherwise nothing changes and the run
  is not found.
- **Handing a run to a person takes the run's lock** (migration 018), as an approval and a queued letter do, so at
  the database level they happen one after the other.
- **The session cookie lasts as long as the session:** `POST /sessions` reports `expires_in` (`CW_SESSION_HOURS`),
  and the web server's cookie expires then, instead of after a fixed eight hours.

### Security

- **Browser sessions are kept on the server:** the cookie refers to a session row the agent service keeps (a 256-bit
  id from the CSPRNG, stored only as its hash). Signing out ends it everywhere its cookie was copied; "End all my
  sessions" ends all of a user's; `CW_SESSION_IDLE_MINUTES` idle (default 30) or `CW_SESSION_HOURS` (default 8) ends
  one on the server. Every sign-in issues a new id and first ends the browser's earlier session (ADR-0014).
- **Agent tokens are Ed25519-signed:** the web server signs with a private key; the API and the MCP server verify
  with public keys only, accept EdDSA alone (HS256 and `none` refused), require the audience to be exactly `agent`,
  match the key id, and refuse to start holding a signing key. A verifier holds the current and, during a rotation,
  the previous key (ADR-0013). The shared `CW_TOKEN_SECRET` is gone.
- **Spans leave without content:** spans from the MCP SDK, Next.js and other libraries are exported through an
  allowlist of attributes, with no URLs, client-chosen names, exception events or status messages; incoming trace
  headers are W3C only, never baggage, and never used for authorisation.
- **Supply chain:** both images get an SBOM (SPDX) and a vulnerability scan that fails on fixable high or critical
  vulnerabilities, and the locked Python and npm dependencies are audited (`make audit`), on every change and
  weekly. An advisory set aside needs a reason and an expiry at most three months ahead. The images upgrade Debian
  packages at build time and leave out the package managers they do not use. Advisories without a fix are assessed
  in SECURITY.md: meteorjson's, and orjson's against the release it forks, are unreachable from casewarden, as a
  test that records every call to it shows.

### Upgrading

- **Run `casewarden-migrate` (`make db`) before starting the services.** It applies migrations `013` to `018` in
  order and creates or upgrades LangGraph's checkpoint tables; the API and the MCP server no longer create them and
  refuse to start without them. A second run applies nothing. Runs paused under 0.2.0 keep their pause and continue.
  - `017` stops, naming the case, if a case has two complaints: keep one, then migrate again.
  - Answers stored by 0.2.0 have no list of the documents their model was given (`016`), so they are no longer
    readable. That is intended: their read audit could not be complete.
- **Keys replace `CW_TOKEN_SECRET`,** which is no longer read. `make up` (or `make keys`, or `casewarden-agent-keys`)
  puts `CW_AGENT_SIGNING_KEY` (the web server only) and `CW_AGENT_VERIFY_KEYS` (the API and the MCP server) in
  `.env`. Everyone signs in again: sessions now live on the server, and 0.2.0's cookies sign no one in.
- **New settings,** all with defaults (`.env.example`): `CW_STEP_WORKERS` (4), `CW_STEP_BUDGET_SECONDS` (300),
  `CW_QUESTION_WORKERS` (4), `CW_QUESTIONS_PER_USER` (half the question slots), `CW_DB_SPARE_CONNECTIONS` (4),
  `CW_RATE_LIMIT` (30) per `CW_RATE_WINDOW_SECONDS` (60), `CW_SESSION_IDLE_MINUTES` (30), `CW_SESSION_HOURS` (8) and
  `CW_DISPATCH_INTERVAL_SECONDS` (5). The services refuse to start, naming the setting, if `CW_QUESTION_WORKERS` is
  below 2, if `CW_QUESTIONS_PER_USER` is not below it, or if `CW_QUESTIONS_PER_USER`, `CW_DB_SPARE_CONNECTIONS` or
  (on the API) `CW_STEP_WORKERS` is below 1.
- **Postgres connections:** with the defaults, the API and the MCP server open up to 60 between them (each pool holds
  one connection per question and step plus four spare), and the dispatcher one per pass.
- **API clients:**
  - starting a complaint, confirming facts, deciding and retrying answer `202`; follow the run with
    `GET /runs/{id}` (`in_progress`, and `letter_status` once a letter is queued);
  - new refusals, each with `Retry-After`: `503 at_capacity` (nothing written), `503 pool_exhausted` (an earlier
    write may have been committed: read before retrying), `429 rate_limited` and `429 own_questions_under_way`;
  - a decision sent again after the run stopped resumes it, and a different one is refused with
    `409 already_decided` and the recorded decision; `GET /runs/{id}` reports `your_decision` at the approval pause;
  - a token for a user the database does not know is refused with `401 unknown_user` on every call that reaches a
    model, as `GET /me` already did;
  - `GET /ready` answers `503 not_ready` with the failed check's code;
  - a question is 3 to 2000 characters, at least 3 besides surrounding whitespace, with no NUL and no lone
    surrogate, or `422`; a `422` body lists errors without the submitted values;
  - `Answer.summary` is `null` for an abstention;
  - `POST /sessions` returns `expires_in` alongside `session_id`.
- **MCP clients:** the service's own refusals are tool errors whose text begins with a code: `invalid_input` (the
  question or query limits above, or an `as_of` out of range), `rate_limited` (with the seconds to wait),
  `at_capacity`, `own_questions_under_way` or `unknown_user`; an argument that is missing or of the wrong type gets
  the MCP SDK's validation message instead. `search_policies` counts as a question for the per-process and per-user
  bounds.
- **The stack** runs the dispatcher, with only the dispatch password and the local demo sender, which delivers
  nothing. Letters that 0.2.0 approved and left queued are sent, by the demo sender, on the dispatcher's first pass
  after the upgrade. `make up` keeps the data of a database that has it; `make reset` replaces it, and `make e2e`
  reseeds.

## [0.2.0] - 2026-12-17

Fixes to letters, run recovery and the dispatcher, with the database enforcing more of each rule itself.

### Added

- **Recovering runs:** a run whose step raises an error is `stopped`, with a short error code and never the
  error's message. `POST /runs/{id}/retry` continues it from its last checkpoint, as the user who retries. A run
  whose process ended mid-step stays `running` and can be retried the same way. The run page shows the stopped
  state and a Retry button.
- **Handing a run to a person:** `POST /runs/{id}/handoff` closes an open run as `needs_human`: a run whose step
  keeps failing, or a draft an officer abandons before or after the facts step. The handoff is audited with the
  user who made it. The run page offers "Hand to a person" on stopped and paused runs.
- **One open complaint run per case:** starting a reply while one is open answers `409 run_open` with the open
  run's id, and the case page links to it.

### Changed

- **One request moves a run at a time.** Starting, confirming facts, deciding, retrying and handing over hold a
  lock on the run; a second request meanwhile answers `409 run_busy`, and the web app asks the user to refresh.
- **The checkpoint says where a run is paused.** A run is reported `waiting` exactly while it is paused for a
  person, and a run that is done or with a person accepts no facts, decision or retry.
- A step error answers `409 run_stopped` with its `code` and the `run_id`; run views include `stop_code`.
- A workflow is refused at compile time if it drafts a letter without retrieving for the confirmed date first.
- CI tests with the same uv as the agent image, and a guard keeps the two equal.

### Fixed

- A redraft after a facts change retrieves again and quotes the policy in force on the new date.
- The dispatcher moves only its own claims: another dispatcher holds only queued letters and expired claims,
  and a letter is marked sent, held or failed only while its claim is the dispatcher's own. A letter the sender
  accepted after another dispatcher held it or marked it failed is recorded once as `sent_after_revocation`.
- The agent's answer step, rerun after a crash, verifies its stored answer and answers once.

### Security

- The app's database role writes only its own `read` audit rows. Facts changes, handoffs and dispatcher events
  are written by the database's own definer functions and triggers, so no app connection can forge a system
  event or a row in another user's name.
- The database refuses a draft that quotes a policy version not in force on its facts date.
- The database refuses an approval or a queued letter for a run that is done or with a person.

### Upgrading

- Migrations `005` to `012` apply in order through `casewarden-migrate` (`make db`).
- `009` adds a unique index allowing one open complaint run per case, and fails on a database that already has
  two open complaint runs on one case. Hand the extra run to a person first (set its status to `needs_human`),
  then migrate again.
- `011` adds a unique index allowing one `sent_after_revocation` audit row per run; a database with two such
  rows for one run needs the duplicate removed first.
- API clients should handle the `stopped` run status and the `409` codes `run_stopped`, `run_busy` and
  `run_open`.

## [0.1.0] - 2026-12-16

The first release: a working, tested reference implementation of retrieval and agent workflows under Postgres
row-level security. All data is synthetic.

### Added

- **Database:** schema, roles and row-level security (RLS), with a leak matrix and positive controls. The
  write rules live in the database too: approval bound to a draft's hash, one letter per run, and a leased
  dispatcher that re-checks validity before sending.
- **Retrieval:** pgvector search on the asker's own connection, reciprocal-rank fusion with full-text search,
  a rules-based query splitter, and an optional cross-encoder reranker pinned by revision and checksum. Each
  config is named and hashed, and a search refuses vectors made by a different embedding model.
- **Workflows:** LangGraph graphs compiled from YAML by a closed compiler that refuses any path to an
  outgoing letter without a citation check and a human approval. Paused runs hold ids, never text. A
  tool-calling agent mode searches under the same permissions.
- **Interfaces:** a FastAPI service, an MCP server and a Next.js web app. Identity comes only from a
  60-second signed token.
- **Local stack:** one command (`make up`), least-privilege secrets, every port on loopback, and
  OpenTelemetry tracing with content off.
- **Evaluation:** a 309-document evaluation world built to make retrieval fail; retrieval and stage
  ablations; a development evaluation comparing no filter, post-filtering and RLS on one pipeline; and a
  study of an HNSW vector index under RLS. The index is opt-in, as the `vector_only+hnsw` config; search stays
  exact by default.
- **Tests:** Python tests that attack each rule, most with a control that removes the rule, and a Playwright
  suite for accessibility, permission boundaries, failure states and visual regressions against the built
  stack.
- **Documentation:** README, design records ADR-0001 to ADR-0008, a threat model that defines the
  invariants I1 to I8, and a pre-registration for the held-out evaluation.
- **Project:** CI (lint, types, tests, browser tests, secret scan, private-data checks), CodeQL, weekly
  grouped Dependabot updates, and a security policy.

### Fixed

- A human step is accepted only at its own pause. Sending facts while a run waits for approval, or a
  decision while it waits for facts, is now refused with 409 and changes nothing. Before, it could change the
  stored facts and answer with a server error.
- A workflow step that stops a run now answers with a coded 409 instead of a 500.
- Query embeddings use a 30-second timeout instead of the 10-minute one meant for documents, and cached
  document vectors are keyed by the model's digest, so a re-pulled model never reuses stale vectors.

### Known limitations

- The pre-registered held-out evaluation, with its blind hand audit, is written but not yet run.
- The injected-letter study is not built.
- The web app's API types are hand-written, not generated from the OpenAPI schema.

[Unreleased]: https://github.com/blashkar/casewarden/compare/v0.3.0...HEAD
[0.3.0]: https://github.com/blashkar/casewarden/compare/v0.2.0...v0.3.0
[0.2.0]: https://github.com/blashkar/casewarden/compare/v0.1.0...v0.2.0
[0.1.0]: https://github.com/blashkar/casewarden/releases/tag/v0.1.0
