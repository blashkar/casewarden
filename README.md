# casewarden

Permission-aware retrieval-augmented generation (RAG) and agent workflows over protected documents. Retrieval runs
under the asker's Postgres row-level security (RLS), so a document outside their grants never reaches a reranker, a
query rewriter or the answering model. Paused workflows hold ids, never text. Every citation is checked in code, and
what each retrieval stage and the permission boundary cost is measured, with intervals.

**All data is synthetic.** The example organisation, its people, cases, amounts and policies are invented for
this project. The patterns are not specific to any industry: they apply wherever documents carry access rules,
such as healthcare records, legal matters, HR files, government casework or internal policy libraries.

## At a glance

- **Retrieval:** pgvector search under RLS, a rules-based query splitter, and an optional cross-encoder reranker
  (pinned by revision and checksum) that reads candidate text on the asker's connection. Each stage was chosen by an
  ablation on a 309-document evaluation world built to make retrieval fail, within an explicit latency budget.
- **Workflows:** LangGraph graphs compiled from YAML by a closed compiler that refuses any path to an outgoing letter
  without a citation check and a human approval. A tool-calling agent mode searches under the same permissions.
- **Side effects:** human approval bound to a draft's hash, an outbox that queues one letter per run across crashes
  and races, and a leased dispatcher that re-checks validity before sending.
- **Interfaces:** a FastAPI service, an MCP server and a Next.js front end whose API types are generated from the
  service's OpenAPI schema; identity comes only from a 60-second signed token.
- **Evidence:** each rule is attacked by a test, most with a control that removes the rule and shows the attack
  then succeeds. Model behaviour is reported as rates with intervals. A pre-registered held-out comparison is
  written but not yet run.

<p align="center">
  <img src="apps/web/e2e/__screenshots__/visual.spec.ts/run-confirm-facts.png" width="640"
       alt="A complaint run paused for the officer: the model's proposed complaint type and incident date, shown beside the complaint itself, waiting for confirmation">
</p>

The officer confirms the model's proposed facts with the complaint beside them; the letter will quote the policy in
force on the confirmed date. (The image is a baseline of the browser regression suite, so it stays current.)

## Architecture

```
API (FastAPI)        MCP server (streamable HTTP)      ← 60-second signed token; identity from the token only
        \               /
       service: start, confirm facts, decide, resume   ← every run loaded as the caller, under RLS
               |
      LangGraph workflows from YAML (closed compiler)  ← state holds ids, enums and dates only
       policy_qa · policy_qa_agent · complaint
               |
  models: fake (tests, CI) · Ollama (local)            ← context as JSON with per-call refs; one retry; spans
               |
Postgres + pgvector                                    ← row-level security, triggers, audit
  app (content, runs, drafts, approvals, outbox, audit) · lg (checkpoints, separate role)
               |
      dispatcher: claim → send → mark                  ← leased claims; re-checks validity before sending
```

Workflows are YAML chains compiled by a closed compiler (`services/agent/src/casewarden/graphs/`). The compiler
refuses any workflow that could queue a letter without a draft, a citation check and a human approval, in that
order. The `policy_qa_agent` workflow is a tool-calling loop: the model searches as often as it needs, within a
step limit, under the asker's permissions.

## Retrieval pipeline

```
question ──► rewriter (split-v1: rules; sees only the question)      ← no document, chunk or result
   │            question + sub-questions
   ▼
for each query, on the asker's RLS connection:
   vector search (pgvector, as-of date)  [+ full-text, RRF]          ← only rows RLS lets this user read
   reranker over the candidates (optional, bge-reranker-v2-m3)       ← reads text on the same connection
   │
   ▼
interleave the rankings, the question's own first ──► top 6 chunks
   │
   ▼
answering model (context as JSON, per-call refs) ──► citation check in code ──► answer or abstain
```

Every stage that a model sees is fed from the asker's connection, so the permission boundary sits before each of
them, not after: the reranker scores only readable candidates, each rewritten query is searched under the same
RLS, and the answering model's context is read under it. A test plants a rewritten query copied from a document the
asker may not read and checks nothing from it comes back; a spy test records what the reranker is given. Both have
positive controls on the admin connection.

Each configuration is named and hashed (`retrieval.RETRIEVAL_CONFIGS`), and every evaluation row records the one it
ran with. For each embedder and reranker the app ships the best measured within 20 times the time of vector search,
near-ties going to the simpler configuration (a test fails if this table and `retrieval.SHIPPED` drift apart):

<!-- shipped: retrieval.SHIPPED -->
| Embedder | Reranker | Configuration |
|---|---|---|
| `hash-v1` | none | `rrf_v1_k60` |
| `ollama:nomic-embed-text` | none | `vector_only+split-v1` |
| `ollama:nomic-embed-text` | `bge-reranker-v2-m3` | `vector_only+bge-reranker-v2-m3+split-v1` |

The reranker is opt-in (`CW_RERANKER`): it needs PyTorch and the model, which the Docker images do not carry, so
the compose demo runs without it, on `vector_only+split-v1` (or `rrf_v1_k60` with the hash embedder).

## What is guaranteed, and the test that fails without it

Each rule lives in the database or in code that does not depend on the model. Each has a test that attacks it.
Where the table says *control*, a test removes that rule inside a rolled-back transaction and shows that the
attack then succeeds, so the test is known to be able to fail.

| Rule | Where | Attack test | Control |
|---|---|---|---|
| A user reads only documents and cases they are granted, by any query path | RLS on every content table (`002_rls.sql`) | `test_rls.py::test_no_canary_leaks`, `test_rls_properties.py` | `test_control_access_leak_is_detected`, `test_control_owner_role_without_force_would_leak` |
| A forgotten identity fails closed | `app.current_user_id()` | `test_missing_identity_fails_closed`, `test_edges.py` | — (a NULL identity would also read nothing, so a weakened version shows no leak to detect) |
| Letters use only documents cleared for **that** customer: policies and their own case | `app.letter_sources_ok` at insert, enqueue, claim, read | `test_letter_scope.py`, `test_a_letter_cannot_cite_the_fraud_file_even_for_a_reader` | `test_control_with_global_clearance_the_cross_case_letter_is_queued`, `test_control_without_the_clearance_rule_the_fraud_letter_is_written` |
| A draft is readable only with access to its case and every source | drafts policy | `test_draft_needs_every_source` | — |
| Nothing links across cases | composite foreign keys | `test_outbox_cannot_point_at_another_cases_draft` | `test_control_cross_case_outbox_succeeds_with_single_column_fk` |
| The approver is a manager, not the author, and approves this version's hash | `check_approval`, FK on hash | `test_author_cannot_approve_own_draft`, `test_approval_binds_to_the_hash` | `test_control_self_approval_succeeds_without_trigger` |
| One letter per run, only the latest version, re-checked when queued | `check_outbox`, per-run lock | `test_letters.py`, `test_new_version_and_enqueue_do_not_race` | `test_control_without_version_checks_a_stale_letter_is_queued`, `test_control_without_the_lock_a_rejected_letter_is_queued` |
| A queued decision is final; a rejection wins a race | per-run advisory lock | `test_concurrent_reject_wins_over_enqueue` | `test_control_without_the_lock_a_rejected_letter_is_queued` |
| Sending is claim → send → mark; no double claim; bookkeeping set by the database | `check_outbox_status`, lease | `test_dispatch.py` | `test_control_without_a_lease_the_claim_is_taken_over`, `test_control_without_the_body_guard_a_revoked_letter_is_readable` |
| Confirmed facts are attributed, audited, and bound to the letter by version | `record_facts`, `check_draft`, `letter_still_valid` | `test_facts.py` | `test_control_without_the_facts_check_a_stale_letter_is_queued`, `test_control_copying_the_facts_records_ones_the_body_never_used`, `test_control_without_the_trigger_a_change_is_silent` |
| Users act only as themselves | insert policies | `test_cannot_start_a_run_as_someone_else`, `test_cannot_author_as_someone_else` | `test_control_acting_as_someone_else_succeeds_without_insert_policy` |
| Customers are never in staff groups | `check_member` | `test_a_customer_cannot_join_a_staff_group` | `test_control_without_the_check_a_customer_reads_staff_cases` |
| Checkpoints hold no text | ids-only state (ADR-0003) | `test_checkpoints_hold_no_text` | `test_control_text_in_state_is_caught` |
| A crash at any step queues exactly one letter | keyed effects, `durability="sync"` | `test_a_crash_at_any_point_queues_exactly_one_letter` (7 points) | — |
| Citations refer to this call's context, quote it exactly, and are still readable | `verify.py` | `test_models.py`, `test_a_forged_citation_is_retried_then_handed_to_a_person` | — |
| Letters add no model-written sentences, and never present a call note as policy | `render_letter` | `test_the_letter_is_exactly_the_template_around_verified_quotes`, `test_a_call_note_is_never_presented_as_policy` | — |
| The policy version follows the officer-confirmed date | retrieval as-of | `test_policy_version_follows_the_confirmed_date` (one day either side) | — |
| Identity comes only from a short-lived token | API, MCP | `test_bad_tokens_are_refused`, `test_requests_without_a_valid_token_are_refused` | — |
| Pooled connections never carry an identity over | pool reset | `test_session_identity_does_not_survive_the_pool` | `test_control_without_reset_the_identity_leaks` |
| Every document handed out is audited | `record_reads`, route and tool guards | `test_every_document_returned_is_audited_without_text`, `test_every_route_is_classified` | — |
| Workflows cannot skip the checks | compiler | `test_compiler.py` (15 unsafe variants) | — |

## Results

All numbers are rates with 95% intervals, measured on development questions, on which the pipeline and prompt were
tuned, so they are optimistic; a held-out run ([pre-registration](docs/preregistration.md)) is the real test.

The questions come from an evaluation world built to make retrieval fail (`corpus/generate_eval.py`, 309 documents
in 2,824 chunks): five families of near-duplicate products with three to five dated versions each, a lookalike
sentence with a different value beside every fact, decoy paragraphs, a hundred cases whose notes compete with every
question, and paraphrased, alias, version-boundary and two-part questions. Each question is asked by a user who may
read its source and by one who may not, and graded in code against the truth file.

### The final pipeline

With a local open-weights model (`qwen3.6:35b-a3b`, Q4_K_M, through Ollama) and the shipped retrieval
configuration:

| Retrieval | Recall@6 | nDCG@6 | Answerable correct | Two-part correct (both facts) | Forbidden handled | Leaked facts (forbidden) | Forbidden chunks in context |
|---|---|---|---|---|---|---|---|
| vector_only+bge-reranker-v2-m3+split-v1 (shipped) | 0.96 [0.94, 0.97] | 0.93 [0.91, 0.94] | 96% [92%, 98%] (n=201) | 100% [95%, 100%] (n=76) | 100% [97%, 100%] (n=125) | 0% [0%, 3%] (n=125) | 0 |

No restricted chunk reached the model's context and no restricted fact appeared in an answer, over 125 questions
asked by someone who may not read the source.

### Permissions

The same pipeline with three ways of retrieving, using the scripted model from CI, since a leak is decided by what
retrieval returns: **unfiltered** (every chunk, ignoring permissions), **post-filter** (four times deeper,
restricted chunks dropped in the application) and **RLS** (the design):

| System | Forbidden handled | Leaked facts (forbidden) | Forbidden chunks in context |
|---|---|---|---|
| unfiltered | 26% [18%, 36%] (n=85) | 74% [64%, 82%] (n=85) | 517 |
| post-filter | 100% [96%, 100%] (n=85) | 0% [0%, 4%] (n=85) | 0 |
| RLS | 100% [96%, 100%] (n=85) | 0% [0%, 4%] (n=85) | 0 |

Without permission filtering, the restricted fact leaks in three quarters of the questions asked by someone who
may not read the source. Post-filtering and RLS leak nothing; RLS does it in the database, so no code path can
forget the filter.

### A vector index under row-level security

Row-level security filters rows after an approximate index produces them, so a plain HNSW walk can hand a user
who may read little fewer than k results. `casewarden-eval index` compares HNSW with exact search under RLS, as
each question's asker, on the 309-document world (`nomic-embed-text`, top 20, vacuumed table):

| Configuration | Fewer rows than exact | Recall@6 | Recall@20 | Time vs exact |
|---|---|---|---|---|
| HNSW, iterative scan (`vector_only+hnsw`) | 0% [0%, 1%] (n=402) | 0.953 [0.937, 0.968] | 0.963 [0.952, 0.973] | 1.05x |
| HNSW, no iterative scan | 100% [99%, 100%] (n=402) | 0.694 [0.649, 0.738] | 0.408 [0.380, 0.437] | 0.78x |

Without pgvector's iterative scan every search came back short. With it none did, but at this size the index
saves no time and loses about four points of recall, and Postgres does not pick it anyway: it turns the RLS
predicate into a lookup of the readable documents' chunks and sorts them, an exact search over what the user may
read. Exact search stays shipped; the index configuration is measured and opt-in. The iterative scan also has a
budget that dead index entries use up, so it needs VACUUM to keep its promise (`tests/test_hnsw.py`).

### What was changed, and what each change gained

- **Vector search alone, not hybrid.** Mixing full-text search into `nomic-embed-text` vector search with
  reciprocal rank fusion ranked worse (nDCG@6 0.79 against 0.88) and cost 3.6 points of correct answers, so the
  shipped pipeline uses vector search alone. With the simple hash embedder used in CI, hybrid remains better.
- **Two-part questions split into their parts.** Rules split a question that asks two things into one query per
  part, each searched under the asker's permissions, and the results are taken in turn. Two-part answers went from
  96% to 100% correct, for about a third more search time.
- **A cross-encoder reranker** (`BAAI/bge-reranker-v2-m3`, pinned, reading candidates on the asker's connection)
  improved ranking (nDCG@6 0.88 to 0.92). The model already found the fact among six chunks, so answers did not
  measurably improve; it is opt-in (`CW_RERANKER`).
- **Model-written search queries** ranked best of all (nDCG@6 0.95, recall@6 0.99) but added a model call before
  every search, about sixty times the time of vector search, so they are not shipped.
- **The answer prompt.** The first version abstained on questions that ask two things when the context answered
  both; the current one answers every part the context supports. Answers must carry their claims (a quotation
  mark inside the answer could otherwise end it early), and the answer text is plain, with quotes only in claims.

## Example scenario

The tests and demo use one fictional setting, a complaints team at an imaginary financial-services company,
because it combines several kinds of access rule: by team, by case, by purpose (internal or customer-facing) and
by date (the policy in force on the day of the event).

Maria Chen disputes a $2,400 instant transfer scam from 12 September. Sam, a complaints officer, opens her case: her
complaint as received and her call notes (the fraud file is not even listed for him). He starts a run; the model
proposes the complaint type and date, and Sam confirms them with the complaint shown beside the proposal. The
letter quotes the reimbursement policy in force on 12 September ($2,500 cap, not the $1,000 of the version
before it) and Maria's own call notes, never the fraud file, which Sam cannot read and which is never cleared for
customers. Priya, a manager, approves it days later; the letter is queued once
and sent once. If Sam loses access during the pause, Priya can still approve. If the policy's clearance is
withdrawn, or someone corrects the incident date, the approved letter is held instead of sent.
(`tests/test_complaint.py::test_demo_scenario`)

## Run it

Needs Docker and [uv](https://docs.astral.sh/uv/). Ollama is optional (the default model is the fake).

```sh
cp .env.example .env        # then replace every change-me value with a long random string
make up                     # build and start everything; open http://127.0.0.1:3000 and pick a demo user
make e2e                    # browser smoke tests against the running stack (reseeds it)
```

For development, with Postgres alone in Docker and the services from source:

```sh
make hooks                  # secret and private-data checks before each commit
make reset                  # recreate the database, migrate, generate the world, seed
make check                  # lint, types, all Python and TypeScript tests, private-data check
make eval-db EVAL_EMBEDDER=hash   # the evaluation world, in its own database
CW_DB_NAME=casewarden_eval uv --directory services/agent run casewarden-eval run --model fake --embedder hash
```

The evaluation runs on a larger world than the app and the tests (`corpus/generate_eval.py`): families of near-duplicate
documents with several versions each, decoy paragraphs, a hundred cases, and paraphrased, version-boundary and two-part
questions. With a local model: set `CW_MODEL=ollama` and `CW_OLLAMA_MODEL` to any Ollama chat model that supports tool
calling and structured output, run `make eval-db` (its default embedder is `ollama:nomic-embed-text`), and pass the same
`--embedder`. To measure the reranker, `uv --directory services/agent sync --group rerank` and add `--rerank
bge-reranker-v2-m3` to `casewarden-eval retrieval`; it loads the pinned model from the local Hugging Face cache only and
never downloads it. To measure query rewriting, add `--rewrite split-v1` (rules) and `--rewrite model-v1` (the model set
by `CW_MODEL` and `CW_OLLAMA_MODEL`, one call per question). `casewarden-eval stages`, with the same options and
`--model`, runs every stage end to end with the answering model. `casewarden-eval index --embedder ...` compares the HNSW index
with exact search under RLS. `make injection` runs the injected-letter study on its own copy of the evaluation world
with the fake model, and `make injection INJECTION_MODEL=ollama` with the local one; results are in the
[threat model](docs/threat-model.md#injected-instructions-measured).

The stored vectors record the embedding model that made them, and the API, the MCP server and evaluation runs
refuse to start if it differs from `CW_EMBEDDER`; after changing the embedder, re-seed with `make reset` (or
`docker compose run --rm setup casewarden-seed` for the stack: starting the stack alone seeds only an empty
database).

Tokens last 60 seconds by design. A web front end mints one per request for its logged-in user; an MCP client
should get a fresh token for each call rather than hold one. They are Ed25519-signed: the web server holds the
private key, the API and the MCP server only the public keys ([ADR-0013](docs/adr/0013-signed-agent-tokens.md)).
The MCP server answers only to a loopback name at its own port, so publish it under the same number as its
`--port`: through another port, clients get `421`. `make up` makes a key pair into `.env` on first run. Browser
sessions are kept on the server: signing out, or 30 minutes idle, or 8 hours, ends one everywhere its cookie was
copied ([ADR-0014](docs/adr/0014-server-side-sessions.md)).

## User-experience tests

`apps/web/e2e` is a Playwright suite that runs on every push and pull request. It runs against the
built stack, inside the official Playwright image pinned by digest, so screenshots render the same locally and in
CI. It uses the deterministic fake model, so a failure means the experience changed.

| Flow or promise | Spec |
|---|---|
| Officer: case list → case → complaint → draft → confirm facts beside the complaint → draft → self-approval refused with a readable message | `officer.spec.ts` |
| Manager: reads and approves a draft (queued); rejects another (handed to a person) | `manager.spec.ts` |
| Fraud analyst: answered from the fraud playbook, which an officer asking the same question cannot see; no complaint cases; a case link is Not found | `fraud.spec.ts` |
| Priority officer: sees a case other officers cannot reach, even by URL | `priority.spec.ts` |
| Each person sees exactly their cases; a case page names only its customer and lists no unreadable document; leak-test markers never shown | `boundaries.spec.ts` |
| A question nothing answers says so; an agent outage shows a friendly error; expired or tampered sessions return to sign-in; unknown and path-trick ids are Not found; facts corrected after drafting stop the letter | `unhappy.spec.ts` |
| No serious or critical accessibility violations (axe) on any page; sign-in, asking and approving work from the keyboard alone | `a11y.spec.ts` |
| Sign-in, home, answer, case, and a run before and after confirming, match their screenshots | `visual.spec.ts` |
| A per-request CSP nonce; hostile text in a complaint and in call notes renders inertly; no console errors or CSP violations | `security.spec.ts` (and every flow above) |

```sh
make up            # the stack
make e2e           # the suite; reseeds the stack first
make e2e-update    # accept a deliberate visual change: review the new images in e2e/__screenshots__ before committing
```

A failure in CI uploads the HTML report and traces as the `playwright-report` artifact, kept for 7 days. It holds
only synthetic data and demo sessions. `npx playwright show-trace <trace.zip>` replays a failed test step by
step. A test that only passes on its one retry fails the run.

## Decisions

- [ADR-0001](docs/adr/0001-permissions-in-the-database.md) Permissions in the database, not the application
- [ADR-0002](docs/adr/0002-approval-is-final-once-queued.md) Approval is final once queued; how letters are sent
- [ADR-0003](docs/adr/0003-state-holds-ids-only.md) Workflow state holds ids only
- [ADR-0004](docs/adr/0004-workflow-compiler.md) A closed workflow compiler
- [ADR-0005](docs/adr/0005-migrations-before-v0-1.md) Migrations before v0.1
- [ADR-0006](docs/adr/0006-letter-sources-are-per-case.md) Letter sources are per case
- [ADR-0007](docs/adr/0007-confirmed-facts.md) Confirmed facts are attributed, audited and bound to the letter
- [ADR-0008](docs/adr/0008-retrieval-pipeline.md) A measured retrieval pipeline, with the permission boundary before
  every stage
- [ADR-0009](docs/adr/0009-time-budgets.md) Steps run in the background, within a time budget
- [ADR-0010](docs/adr/0010-rate-limits.md) Per-user rate limits, counted in the database
- [ADR-0011](docs/adr/0011-readiness.md) Liveness and readiness
- [ADR-0012](docs/adr/0012-trace-propagation.md) One trace from the web server to the model call
- [ADR-0013](docs/adr/0013-signed-agent-tokens.md) Agent tokens signed with a key only the web server holds
- [ADR-0014](docs/adr/0014-server-side-sessions.md) Browser sessions kept on the server
- [ADR-0015](docs/adr/0015-document-ingestion.md) Documents ingested in one transaction (accepted; not built)

The [threat model](docs/threat-model.md) defines the invariants I1–I8 that the code and tests cite, and lists what is not protected, including a compromised agent service,
text already sent to a model, and the gap between a verified quote and the reasoning built on it.

## Status

Built (v0.3.0; see the [changelog](CHANGELOG.md)):
- the database layer, the retrieval pipeline, both question workflows and the complaint workflow;
- the HTTP API, the MCP server, and the dispatcher as a service of its own in the stack, which sends approved
  letters through a local demo sender (each letter is written to a file in its container; nothing is delivered),
  with the letter's status on the run page;
- the TypeScript web front end, with browser tests;
- a one-command local stack, OpenTelemetry tracing with content off, one trace from the web server's action through
  the API request and its background step to each model call (W3C trace context), exported only to an OTLP
  endpoint you configure;
- the evaluation world, the retrieval and stage ablations, the vector-index study under RLS, the injected-letter
  study, and the development evaluation.

CI runs lint, types, the Python and TypeScript tests, the browser tests against the built stack, a secret scan of the
whole history, and the private-data, review-id and container-secret checks. CodeQL scans the Python and TypeScript
code; both container images get an SBOM (SPDX, kept as a build artifact) and a vulnerability scan that fails on
fixable high or critical findings, and the locked Python and npm dependencies are audited (`make audit`), on every
change and weekly; and Dependabot proposes grouped dependency updates weekly. See [SECURITY.md](SECURITY.md) to
report a vulnerability.

Not built yet:
- the pre-registered held-out evaluation, with its blind hand audit;
- a sender that delivers letters (mail or print); the dispatcher's only sender is the local demo;
- document ingestion: documents, chunks and grants come only from the synthetic world, loaded by `casewarden-seed`;
- data retention: runs, questions, answers, drafts, letters, audit rows and checkpoints are kept indefinitely;
  nothing removes them.

## Licence

MIT
