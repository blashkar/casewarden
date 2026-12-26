# Changelog

All notable changes to this project are recorded here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and versions follow
[Semantic Versioning](https://semver.org/spec/v2.0.0.html). Until 1.0.0, a minor version may change the API,
the database schema or a retrieval config's hash.

## [Unreleased]

### Added

- **The dispatcher runs in the stack.** `casewarden-dispatcher` is a long-running service with its own container,
  holding only the `cw_dispatch` password. It makes a pass every `CW_DISPATCH_INTERVAL_SECONDS` (default 5),
  finishes the pass under way before it stops, and is healthy while its passes reach the database. Its only sender
  is a local demo (`CW_SENDER=demo`, which it refuses to start without) that writes each letter to a file in the
  container, once per idempotency key and only complete, and delivers nothing; the service restarts after an
  unexpected error. Once a letter is approved, the run page's status follows it (`letter_status` on
  `GET /runs/{id}`) until it is sent, or says what to do when it was held or failed.
- **Injected-letter study** (`make injection`): instructions planted in call notes and complaints, against both
  workflows, with the fake and the local model, reported as rates in the threat model, and a regression test for
  each attack against a model that obeys it.
- `corpus/generate_heldout.py`, the generator for the pre-registered held-out question set.
- **Typed API contract:** every route declares a response model, and every error body is a `Problem`. The OpenAPI
  schema and the web app's types are generated from them (`casewarden-openapi`) into `apps/web/lib/api`, and a
  test fails when either is out of date.

### Changed

- The required checks for `main` in `.github/rulesets/protect-main.json` include `audit` and both CodeQL analyses,
  and a guard test keeps them equal to the CI and CodeQL jobs.
- **orjson is no longer installed.** LangGraph (1.3.4, checkpoint 4.4.1, Postgres checkpointer 3.3.0, SDK 0.4.17),
  LangSmith (0.18.0) and langchain-core (1.9.5) now use meteorjson 3.13.0, a temporary fork of orjson. orjson's
  advisories are not stated fixed in the fork, which has three of its own; all stay unreachable from casewarden, as
  a test pins (SECURITY.md). The checkpoint tables are unchanged, and runs paused before the upgrade resume after it.
- **Python dependency updates arrive through a rolling cooldown.** uv resolves releases at least a week old
  (`exclude-newer = "1 week"`) instead of before a fixed date, and Dependabot's uv updates wait the same seven days,
  so each one it proposes can be locked. Security updates are not delayed; a fixed release newer than a week, and
  any equally new release it needs, is let in by name with `exclude-newer-package` (SECURITY.md).
  `@playwright/test` moves only with the Playwright image pinned in the Makefile, and guard tests keep both pairs
  equal.
- **Tighter token and trace checks:** an agent token's audience must be exactly `agent` (a list that includes it is
  refused), and the attributes on a library span's links pass the same allowlist as the span's own.
- **Browser sessions are kept on the server:** the cookie refers to a session row the agent service keeps (a 256-bit
  id from the CSPRNG, stored only as its hash). Signing out ends it everywhere its cookie was copied; "End all my
  sessions" ends all of a user's; 30 minutes idle or 8 hours ends one on the server. A new id at every sign-in,
  which first ends any session the browser held. The web server still holds no database password (ADR-0014).
- **Agent tokens are Ed25519-signed:** the web server signs with a private key; the API and the MCP server verify
  with public keys only, accept EdDSA alone (HS256 and `none` refused), match the key id, and refuse to start
  holding a signing key. A verifier holds the current and, during a rotation, the previous key. `make up` makes a
  pair on first run; CI uses throwaway keys; the compose check enforces who holds which (ADR-0013). The shared
  `CW_TOKEN_SECRET` is gone; the session cookie keeps its own secret.
- **Checkpoint tables are created once:** the migration (`casewarden-migrate`, the stack's setup service) creates
  LangGraph's checkpoint tables as `cw_checkpoint`, under an advisory lock; the API and the MCP server only check
  they are there and current, and fail with a clear message if not. A start-up failure closes every pool opened.
- **Library spans leave content-free:** on the agent service, spans from the MCP SDK and any other library are
  exported with an allowlist of attributes, known values only where a client chooses them, and no exception
  events or status messages; the process-wide propagator is W3C trace context only, so no library reads baggage.
- **One trace per action:** the web server sends W3C trace context to the agent service, so one trace holds the
  server action, the API request, the step it starts in the background and its nodes and model calls. Incoming
  headers are untrusted (W3C only, no baggage, malformed ignored, sampling unaffected); FastAPI's own telemetry is
  off; the web server exports only content-free spans, and only to a configured OTLP endpoint (ADR-0012).
- **Known advisories without a fix:** orjson's unfixed advisories are assessed in SECURITY.md as unreachable from
  casewarden, with a test that fails if any request reaches orjson; LangSmith tracing is off in the image. The
  agent image no longer carries uv's download cache (smaller, and each finding is reported once). CI's unit tests
  use the same pgvector image as the stack, checked by a test. Ignore entries match an advisory by any alias, and
  their expiry may be at most three months ahead, also checked.
- **Supply chain in CI:** both images get an SBOM (SPDX, kept as an artifact) and a Trivy scan that fails on fixable
  high or critical findings; the locked Python and npm dependencies are audited (`make audit`); CI also runs weekly.
  Findings set aside need a reason and an expiry date. The images upgrade Debian packages at build time and leave
  out the package managers they do not use (pip in the agent image, npm and corepack in the web image).
- **Readiness:** `GET /ready` on the API and the MCP server answers `200` only when the database, the checkpointer
  and the stored vectors' embedder check out, and `503` with the failed check's code otherwise; `GET /health` stays
  liveness. Compose health checks use readiness, and the MCP server has one. Every connection pool, the
  checkpointer's included, replaces connections the server dropped (ADR-0011).
- **Per-user rate limits:** each user may make `CW_RATE_LIMIT` model-calling actions (questions, complaint steps,
  retries and MCP tools) per `CW_RATE_WINDOW_SECONDS` (default 30 per 60), across the API and the MCP server;
  beyond that the service answers `429` with `Retry-After`. Handing a run to a person is never limited (ADR-0010).
- **Steps run in the background:** starting a complaint, confirming facts, deciding and retrying answer `202` once
  their own writes are committed; the step runs on a bounded pool (`CW_STEP_WORKERS`) as the same user, holding the
  run's lock, and the run page follows `GET /runs/{id}` (`in_progress`) until the run pauses, stops or ends. A full
  pool answers `503` with `Retry-After` and writes nothing (ADR-0009). API clients should follow the run after
  these actions and handle `503 at_capacity`.
- **One time budget per step:** `CW_STEP_BUDGET_SECONDS` (default 300) bounds the model calls of a step, and the web
  front end waits that long plus a margin, so it waits out any step still within its budget; if a wait still runs
  out, the page says the run is still working, never that it was refused (ADR-0009).

### Fixed

- **Every MCP refusal reaches the client with its code.** A rate-limited call is a tool error beginning
  `rate_limited: retry after <n> seconds`, an `as_of` out of range is `invalid_input` naming the field and its limits,
  and a token for a user the service does not know is `unknown_user`, on both tools.

- **Handing a run to a person takes the run's lock** (migration 018), as an approval and a queued letter do, so at
  the database level they happen one after the other.
- **The session cookie lasts as long as the session.** `POST /sessions` reports `expires_in` (`CW_SESSION_HOURS`),
  and the web server's cookie expires then, instead of after a fixed eight hours.
- The ask form's as-of date defaults to today.
- The CI database is published on port 15432, below the range the runner uses for outgoing connections.
- The readiness test that cuts the app's database connections cuts only its own database's.
- **Starting the stack again keeps its data.** The one-shot setup migrates at every start but seeds only an empty
  database (`casewarden-seed --if-empty`), so runs, letters and the audit trail survive `make up`. Replacing the
  data is explicit: `make reset`, or `casewarden-seed` without the flag; `make e2e` still reseeds.
- **A case has one complaint.** Migration 017 adds a unique constraint on `complaints.case_id`, and refuses to apply,
  naming the case, if a database already holds two complaints for one; keep one, then migrate again. Confirming
  facts checks that it changed exactly that one complaint inside its transaction, so otherwise nothing changes and
  the run is not found.
- **MCP inputs have the API's limits.** A question, or a search query, is 3 to 2000 characters over both interfaces,
  at least 3 of them besides surrounding whitespace, with no NUL character and no lone surrogate, from one
  definition (`casewarden.limits`). The API answers `422` without echoing the text, and the ask form says what the
  limits are; an MCP call is refused with a tool error beginning `invalid_input`, before the rate-limit count, a
  question slot or any write. The MCP server sets the SDK's token resource check explicitly, since its verifier
  already checks the token's audience.
- **Slow questions no longer hold up other users.** Each process answers at most `CW_QUESTION_WORKERS` (default 4,
  and at least 2) questions at once, over the API and over MCP (searches included); one more answers `503
  at_capacity` with nothing recorded, and the ask form says so. One user may have at most `CW_QUESTIONS_PER_USER`
  under way (by default half the slots, at least 1), so another user still finds a slot; beyond it `429
  own_questions_under_way`. Every connection pool is sized for all questions and steps at once plus
  `CW_DB_SPARE_CONNECTIONS` (default 4), and the service refuses to start if a bound is out of range or a pool is too
  small, so status reads, handoffs and session checks stay fast under full load. Queries are embedded before a
  connection is taken. A request that still finds no connection answers `503 pool_exhausted`, never `500`, and the
  pages ask the user to reload to see what was saved (ADR-0009).
- **An answer's read audit covers every document the model was given.** The model's summary may repeat text from
  any document in its context, cited or not, so returning an answer (API or MCP) writes a `read` row for each of
  them. They are stored as `answers.context_document_ids` (migration 016), apart from the cited sources the page
  names, and an answer is readable only while its asker can read them all. An answer stored before this has no
  such list and is never returned. An abstention is returned without the model's text (`summary` is `null`) and
  reads nothing.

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

[Unreleased]: https://github.com/blashkar/casewarden/compare/v0.2.0...HEAD
[0.2.0]: https://github.com/blashkar/casewarden/compare/v0.1.0...v0.2.0
[0.1.0]: https://github.com/blashkar/casewarden/releases/tag/v0.1.0
