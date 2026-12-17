# ADR-0001: Enforce document permissions in Postgres row-level security

Status: accepted

## Context

casewarden retrieves access-controlled documents for an LLM and writes drafts, answers and letters from them. Access varies by
person (group grants on documents and cases) and by purpose (a customer letter may only use documents cleared
for customers). New code paths that read documents keep appearing: vector search, full-text search, the agent's
tools, the MCP server, resumes after a pause. Every one of them is a chance to forget a filter.

## Decision

The database is the boundary. Every table holding document, complaint, question, answer or draft text has
row-level security, `FORCE`d so the owner is bound too. The service connects as `cw_app` (no `BYPASSRLS`, not
the owner) and sets the user and purpose per transaction with `set_config(..., true)`. A missing user or purpose
raises instead of reading as nobody or everybody.

Membership is resolved by `SECURITY DEFINER` functions owned by `cw_acl`, a `NOLOGIN` role that can read only
membership, grants and a few columns. Policies call them through `= ANY (ARRAY(SELECT ...))`, so each runs once
per statement and a revoked grant is gone at the next query.

Rules that would be dangerous to keep only in application code are also in the database:
- composite foreign keys, so no row can link a draft, approval or outbox entry across cases (FK checks skip RLS);
- the draft hash is a generated column;
- triggers refuse an approval by the draft's author or a non-manager, and an outbox row without an `approve`
  decision for the draft's current hash;
- insert policies pin `started_by`, `author_id` and `approver_id` to the current user.

## Alternatives considered

- **Filter in the application** (a shared `WHERE` helper or repository layer). Simpler to debug and portable,
  and a sound choice where access follows role hierarchies that policies express badly. Rejected here: access is
  plain group membership, and retrieval keeps adding new query shapes, each a place to forget the filter. A
  forgotten `WHERE` returns data; a forgotten `set_config` returns an error.
- **Post-filter retrieved chunks** (fetch more, drop forbidden ones). It keeps the vector index fast but the
  forbidden text has already left the database, and recall drops when permissions are selective. Kept as a
  baseline in the evaluation, not as the design.
- **Separate index per permission group.** Exact and fast, but grants are many-to-many and change often.

## Consequences

- Every test that matters runs against real Postgres. `tests/test_rls.py` checks each staff user against every
  document on SQL, full-text and vector search for both purposes, and each protection has a positive control
  that removes it and must then find a leak.
- Vector search with HNSW filters after the index walk, so a user with few visible documents can get fewer than
  k results. pgvector's iterative scan fixes that within a budget that dead index entries use up. Measured on
  the evaluation world, the index saved no time at this size and lost recall, so search stays exact (README,
  "A vector index under row-level security").
- Full-text search may not use its GIN index on an RLS table when operators are not leakproof. Acceptable at a
  few thousand chunks; measured and reported. No function is marked `LEAKPROOF` to win speed.
- `cw_owner` is trusted: as owner it could disable RLS. It is used only by migrations and is not a member of
  `cw_acl`. A compromised agent service can still set any user id; the threat model says so.
