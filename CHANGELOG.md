# Changelog

All notable changes to this project are recorded here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and versions follow
[Semantic Versioning](https://semver.org/spec/v2.0.0.html). Until 1.0.0, a minor version may change the API,
the database schema or a retrieval config's hash.

## [Unreleased]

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

[Unreleased]: https://github.com/blashkar/casewarden/compare/v0.1.0...HEAD
[0.1.0]: https://github.com/blashkar/casewarden/releases/tag/v0.1.0
