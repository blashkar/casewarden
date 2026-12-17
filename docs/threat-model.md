# Threat model

casewarden answers staff questions and drafts outgoing letters from access-controlled documents with an LLM. This
page names what it protects, from whom, how, and what it does not protect. All data in the repository is
synthetic, and the example setting (a complaints team at an imaginary financial-services company) is
illustrative; the same model applies to protected documents in any organisation.

## Assets

- **Document text**: policies, call notes, fraud files. Access varies by group and by purpose.
- **Customer letters**: they leave the organisation, so their content and sources matter more than anything
  internal.
- **Decisions**: who confirmed a complaint's facts, who approved a letter, which letter was sent.
- **The audit trail**: who read which document, through which channel.

## Actors

| Actor | Can | Trusted for |
|---|---|---|
| Staff user (officer, manager, fraud analyst) | Use the API or MCP with a token for themselves | Nothing beyond their grants |
| Customer | Receive letters | Nothing; no login |
| The model | Read the context it is given; propose facts, answers and letter quotes | Nothing: every output is checked |
| Text inside documents and complaints | Contain anything, including instructions | Nothing: it is data |
| MCP client (often another agent) | Call tools with a user's token | Nothing beyond that user's grants |
| Agent service | Set the acting user for each transaction | **Trusted** (see "Not protected") |
| Dispatcher | Move letters through the outbox; read claimed, still-valid letters | Sending, nothing else |
| Database owner (migrations) | Change schema and policies | **Trusted** |

## Invariants

The rules the design exists to keep. Code comments, migrations and tests cite them by these ids.

| Id | Invariant | Enforced by |
|---|---|---|
| I1 | No query path returns a document or case the user has no grant for. | Forced row-level security on every content table (`002_rls.sql`) |
| I2 | A customer letter cites only documents cleared for that customer: cleared policies and that customer's own cleared case documents. | The `customer_letter` purpose and `app.letter_sources_ok`, at insert, enqueue, claim and read |
| I3 | Workflow state holds ids, enums, dates and counters, never text. | Ids-only state ([ADR-0003](adr/0003-state-holds-ids-only.md)); every node re-reads text as the acting user |
| I4 | A draft is readable only by someone who can read its case and every one of its sources. | The drafts policy and `app.can_read_all` |
| I5 | A run acts as the user who resumed it, with that user's grants as they are now. | The service loads every run under the caller's RLS; identity is set per transaction |
| I6 | A letter is approved by a manager who is not its author, at the draft's current hash, while able to read the case and every source. | `check_approval`, a foreign key on the hash, a per-run lock |
| I7 | A run queues at most one letter, only its latest approved version, and a queued decision is final. | `check_outbox`, a unique draft in the outbox, a per-run lock ([ADR-0002](adr/0002-approval-is-final-once-queued.md)) |
| I8 | No workflow can queue a letter without a draft, a citation check and a human approval, in that order. | The closed workflow compiler ([ADR-0004](adr/0004-workflow-compiler.md)) |

## Boundaries and how each threat is handled

| Threat | Mitigation | Evidence |
|---|---|---|
| A user reads a document they have no grant for, by any query | Row-level security, forced, on every content table; membership via narrow definer functions; missing identity raises | `test_no_canary_leaks`, `test_sees_exactly_what_the_truth_allows`, property tests, positive controls |
| A letter quotes a document not cleared for that customer (a fraud file; another customer's notes) | Letter purpose admits only cleared documents; `letter_sources_ok` requires policy or own case, at insert, enqueue, claim and read | `test_a_letter_cannot_cite_the_fraud_file_even_for_a_reader`, `test_a_letter_cannot_cite_another_customers_notes` + controls |
| A paused run leaks text to whoever resumes it, or keeps text after a revocation | State holds ids only; text is re-read as the current user | `test_checkpoints_hold_no_text` + control |
| An approval is self-granted, stale, or overtaken by a rejection or a newer version | Triggers check author, role, hash, latest version, and the approver's current access, under a per-run lock | `test_approvals.py`, `test_letters.py`, two-connection race tests + controls |
| A letter is sent twice, or after its basis changed | One letter per run; claim-then-send state machine with leases; validity re-checked at claim and read | `test_dispatch.py`, `test_facts.py` |
| The model invents a citation or a promise | Context refs exist only per call; quotes must occur in the cited chunk; letters are a fixed template around verified policy quotes | `test_models.py`, `test_a_letter_quoting_text_in_no_source_is_never_drafted` |
| Injected text in a complaint or document steers the model | Untrusted text is passed as JSON values; routing never depends on model output; skipping approval or reading another case is blocked by code, not by the prompt | `test_hostile_text_stays_inside_its_json_string`, compiler tests |
| A wrong incident date selects the wrong policy | The officer confirms the facts with the complaint itself on screen beside the model's proposal; retrieval uses the confirmed date; facts are attributed, audited and bound to the letter by version | `test_policy_version_follows_the_confirmed_date`, `test_facts.py`, the e2e complaint flow |
| A client claims to be someone else | Identity only from a 60-second signed token; no request field names a user or thread | `test_bad_tokens_are_refused`, `test_there_is_no_way_to_pass_a_thread_id_or_user`, MCP tests |
| Text leaves the service unrecorded | A `read` audit row per document returned, with channel; guard tests force every new route and tool to be classified | `test_every_route_is_classified`, `test_every_tool_is_classified` |
| The app forges an audit event: a system event (a letter held, failed or sent late) or a row in another user's name | The app role may insert only `read` rows with itself as actor; facts changes and dispatcher events are written by definer triggers and functions | `test_the_app_writes_only_its_own_reads_to_the_audit` |
| A pooled connection carries one user's identity to the next | Identity set per transaction; pool resets session state | `test_session_identity_does_not_survive_the_pool` + control |
| Secrets or personal data reach the public repo | gitleaks and a private-data check in the commit hook and CI | `scripts/check-private-test.sh` |

## Not protected

- **A compromised agent service** can set any user id; the database trusts the service to state who is asking.
  Moving the token check into the database (or a sidecar) would close this and is not done.
- **Text already sent to a model** cannot be recalled after a revocation. With a hosted model, it has left the
  building; casewarden defaults to a local model.
- **Quotes prove words, not reasoning.** A verified quote shows the words exist in the source, not that the
  answer's summary follows from them. Staff answers therefore return the quotes as the answer and mark the
  model's summary `summary_verified: false`; letters contain no model-written sentences at all.
- **Paraphrased leaks** are not caught by the canary tests, which match normalised text.
- **Timing and query plans** can reveal that rows exist that the user cannot see.
- **The names of the embedding models** are readable by the app role without a user identity
  (`app.embed_models()`), so a service can refuse to start when its embedder differs from the stored vectors'. The
  function returns model names only, never document text or ids.
- **The window between the dispatcher reading a letter and the sender accepting it** cannot be closed by the
  database; it is one call long.
- **Read auditing** happens where text leaves the service (each route and tool). A guard test makes every new
  route or tool declare itself, but an endpoint that misdeclares would not be caught by the database.
- **The owner role** can disable RLS. It is used only by migrations.
- **The evaluation's baselines read as the database admin**, bypassing RLS on purpose so that the unfiltered and
  post-filter systems can be measured. That connection exists only in `evals.py`, `migrate.py` and `seed.py`;
  `tests/test_guards.py` fails if any other module uses it, or if service code imports the eval module.
- **The token key is shared.** Tokens are HS256, so the web front end, which mints them, holds the same secret the
  agent service verifies with. Compromising the front end means impersonating any user. Asymmetric signing (EdDSA
  or RS256) would let the agent service verify without being able to mint; with HS256, the plan is to rotate the
  secret on any suspected exposure, which invalidates every token within 60 seconds.
- **The local stack's session cookie is not Secure.** It serves plain http on loopback, so it sets
  `CW_INSECURE_COOKIE=1`. Any production build without that flag marks the cookie Secure whatever the request
  headers say, and an https request is always Secure, so a proxy that drops `x-forwarded-proto` cannot silently
  downgrade it.
- **Browser sessions are stateless** (a signed cookie, 8 hours). Logging out deletes the cookie but cannot revoke a
  copy of it; a deployment would keep a server-side session list or shorten the lifetime. The demo login, which
  lets anyone pick a synthetic user, is refused in production builds.
- **Container secrets are split, not vaulted.** In the compose stack only the one-shot setup container gets the
  database admin and owner passwords; the API and MCP get only the app and checkpointer passwords and the token
  secret; the web front end gets no database password (`scripts/check-compose-secrets.sh`, run in CI). They are
  plain environment variables, not a secrets manager.
- **No rate limiting or denial-of-service protection** on the API, the MCP server or model calls. Everything binds
  to localhost today; a deployment would need limits per user and per client in front of the service.
- **Delivery is at least once.** The dispatcher may hand the same letter to the sender twice (a crash between
  sending and marking it sent). Exactly-once delivery to the customer depends on the sender honouring the
  idempotency key, the outbox id; the fake sender in the tests does.
- **Short tokens and long MCP sessions**: a 60-second token suits a web request. An MCP client is expected to get a
  fresh token from the web app for each call rather than hold a long-lived one; the token lifetime is not raised
  to suit long sessions.
