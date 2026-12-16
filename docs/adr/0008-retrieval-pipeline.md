# ADR-0008: A measured retrieval pipeline, with the permission boundary before every stage

Status: accepted

## Context

Retrieval decides what the answering model may say. Two pressures pull on it. Quality: near-duplicate policies,
dated versions, lookalike values and two-part questions make plain vector search miss. Permissions: every stage
added to improve quality (a reranker, a query rewriter) is one more component that reads text, and so one more
place where a forbidden document could be seen. Each stage also costs time. A stage should ship only if it is
measured, and only if it cannot widen what a user can see.

## Decision

1. **The boundary sits before every stage.** Every search, every reranker input and the answering model's
   context are read on the asker's connection, under row-level security (ADR-0001). The rewriter sees only the
   question, never a document or a result, and every query it writes is searched on that same connection. No
   stage filters by permission in application code.
2. **Configurations are named, hashed and chosen by measurement.** `retrieval.RetrievalConfig` names each
   pipeline, and its hash covers every field and the rewriter's prompt. Every evaluation row records the
   configuration it ran with. `retrieval.SHIPPED` names the configuration for each embedder and reranker: the
   one with the best nDCG@6 on the development questions, within 20 times the time of vector search, with
   near-ties going to the simpler one. A test fails if the README's table and `SHIPPED` disagree.
3. **What ships with `nomic-embed-text`:** vector search alone, plus `split-v1`, a rules-based splitter for
   two-part questions. The rankings for the question and each of its parts are interleaved, the question's own
   first. The cross-encoder reranker (`bge-reranker-v2-m3`, pinned by revision and checksum) is opt-in. With
   the hash embedder used in CI, hybrid search with reciprocal rank fusion ships.
4. **Vector search is exact.** The HNSW index is an opt-in configuration (`vector_only+hnsw`).

## Alternatives considered

- **Hybrid search (vector plus full-text, fused by RRF).** With `nomic-embed-text` it ranked worse (nDCG@6
  0.79 against 0.88) and cost 3.6 points of correct answers, so it ships only with the hash embedder, where it
  wins.
- **Fusing each sub-question's results by RRF instead of interleaving.** Across several queries, RRF favours a
  chunk that is middling in all of them over one that comes first for a single query. A two-part question's
  parts look exactly like that.
- **Model-written search queries (`model-v1`).** They ranked best (nDCG@6 0.95, recall@6 0.99), but cost a
  model call before every search, about sixty times the time of vector search. That is outside the budget, so
  they are not shipped.
- **The reranker by default.** It improved ranking (nDCG@6 0.88 to 0.92), but answers did not measurably
  improve, because the model already found the fact among six chunks. It also needs PyTorch and the model,
  which the images do not carry.
- **Post-filtering** (search everything, then drop forbidden chunks). In this evaluation it leaks no more than
  RLS. But forbidden text has already left the database, and every new stage would need the filter again
  (ADR-0001). It stays as a baseline.
- **An HNSW index.** RLS filters after the index walk. Without pgvector's iterative scan, every search came back
  short of k. With it, none did, but recall@6 was 0.95 and it saved no time at 2,824 chunks. Postgres already
  plans an exact search over the rows the user may read.

## Consequences

- A new stage can only rank what RLS has already let through. Two tests have positive controls: a spy records
  what the reranker is given, and a rewritten query copied from a forbidden document returns nothing from it.
- Results are optimistic. Every configuration was chosen on development questions, and the two-part questions
  use the phrasing `split-v1` recognises. The pre-registered held-out set varies that phrasing and reports
  results by phrasing.
- Changing a configuration means a new name and hash. An old evaluation row always says what produced it.
- A larger corpus may change the index decision. `casewarden-eval index` measures it again, and HNSW needs
  VACUUM to keep its iterative scan within budget.
