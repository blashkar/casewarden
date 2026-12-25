"""Hybrid retrieval under row-level security.

Both searches run as the asking user in one transaction, so the database decides what is visible; nothing here
filters by permission. Policies are restricted to the version in force on `as_of`; case documents (call notes,
fraud files) are not dated that way and are always eligible. Vector search is exact by default. A configuration
with `index="hnsw"` walks the HNSW index instead; RLS filters rows after the index produces them, so it uses
pgvector's iterative scan, which keeps walking until the query has its k readable rows.
"""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import asdict, dataclass
from datetime import date
from typing import Any, Literal

import numpy as np
import psycopg
from psycopg.rows import DictRow

from . import rerank as reranking
from . import rewrite as rewriting
from .config import settings
from .embed import Embedder, to_pgvector

_WORD = re.compile(r"[A-Za-z0-9]+")
IN_FORCE = """(d.kind <> 'policy' OR (d.valid_from <= %(as_of)s AND (d.valid_to IS NULL OR d.valid_to > %(as_of)s)))
    AND (%(case_id)s::uuid IS NULL OR d.case_id IS NULL OR d.case_id = %(case_id)s::uuid)
    AND (%(kinds)s::text[] IS NULL OR d.kind = ANY(%(kinds)s::text[]))"""


@dataclass(frozen=True)
class Hit:
    chunk_id: str
    document_id: str
    title: str
    text: str


@dataclass(frozen=True)
class RetrievalConfig:
    """One named, versioned first-stage configuration. Eval rows record its name and hash, as they do the prompt's,
    so a result always says which pipeline produced it. Changing any field means a new name."""

    name: str
    fanout: int = 20  # ids taken from each search before fusion
    vector_weight: float = 1.0
    fulltext_weight: float = 1.0
    rrf_k: int = 60
    rerank: str | None = None  # a key of rerank.MODELS, or "stub"; None: no second stage
    rerank_top: int = 40  # first-stage candidates the reranker re-scores
    rewrite: str | None = None  # a key of rewrite.REWRITERS; None: the question is the only query
    index: Literal["exact", "hnsw"] = "exact"  # how vector search finds its neighbours
    ef_search: int = 40  # hnsw only: the candidate list size of the index walk
    iterative_scan: Literal["strict_order", "off"] = "strict_order"  # hnsw only; "off" is the unsafe control

    @property
    def sha256(self) -> str:
        fields = asdict(self)
        if fields["rewrite"] is None:  # left out when unset, so a config without a rewriter hashes as before it existed
            del fields["rewrite"]
        if self.index == "exact":  # likewise for the index settings, which exact search does not use
            for key in ("index", "ef_search", "iterative_scan"):
                del fields[key]
        if self.rewrite in rewriting.PROMPT_SHA256:
            fields["rewrite_prompt"] = rewriting.PROMPT_SHA256[self.rewrite]
        return hashlib.sha256(json.dumps(fields, sort_keys=True).encode()).hexdigest()[:16]


# The equal-weight baseline, and the configuration chosen on the development set for each embedder by
# `casewarden-eval retrieval` (highest nDCG@6 within the latency budget). The choice
# was made on development questions, so its advantage there is optimistic; the held-out run is the real test.
BASELINE = RetrievalConfig("rrf_v1_k60")
VECTOR_ONLY = RetrievalConfig("vector_only", fulltext_weight=0.0)
RETRIEVAL_CONFIGS = {
    c.name: c
    for c in (
        BASELINE,
        VECTOR_ONLY,
        RetrievalConfig("vector_only+bge-reranker-v2-m3", fulltext_weight=0.0, rerank="bge-reranker-v2-m3"),
        RetrievalConfig("vector_only+split-v1", fulltext_weight=0.0, rewrite="split-v1"),
        RetrievalConfig("vector_only+hnsw", fulltext_weight=0.0, index="hnsw"),
        RetrievalConfig(
            "vector_only+bge-reranker-v2-m3+split-v1",
            fulltext_weight=0.0,
            rerank="bge-reranker-v2-m3",
            rewrite="split-v1",
        ),
    )
}
# Keyed by (Embedder.name, exactly as embed.make_embedder builds it; the reranker setting, CW_RERANKER).
SHIPPED: dict[tuple[str, str | None], str] = {
    ("hash-v1", None): "rrf_v1_k60",
    ("ollama:nomic-embed-text", None): "vector_only+split-v1",
    ("ollama:nomic-embed-text", "bge-reranker-v2-m3"): "vector_only+bge-reranker-v2-m3+split-v1",
}


def shipped(embedder_name: str, reranker: str | None = None) -> RetrievalConfig:
    """The configuration the app, API and MCP server use with this embedder and reranker. A combination with no
    measured choice is an error, not a silent fallback: measure it with `casewarden-eval retrieval` and add it."""
    if (embedder_name, reranker) not in SHIPPED:
        raise KeyError(
            f"no retrieval configuration chosen for embedder {embedder_name!r} with reranker {reranker!r}; "
            "see retrieval.SHIPPED"
        )
    return RETRIEVAL_CONFIGS[SHIPPED[(embedder_name, reranker)]]


def default_config(embedder: Embedder) -> RetrievalConfig:
    return shipped(embedder.name, settings().reranker)


def rrf(rankings: list[list[str]], k: int = 60, weights: list[float] | None = None) -> list[str]:
    """Reciprocal rank fusion of several rankings of the same items, optionally weighted per ranking."""
    score: dict[str, float] = {}
    for ranking, weight in zip(rankings, weights or [1.0] * len(rankings), strict=True):
        for rank, item in enumerate(ranking):
            score[item] = score.get(item, 0.0) + weight / (k + rank + 1)
    # Ties are broken by id, so the same rankings always fuse to the same order.
    return sorted(score, key=lambda i: (-score[i], i))


def _or_query(text: str) -> str:
    """A tsquery matching any of the words (plainto_tsquery would require all of them)."""
    words = {w.lower() for w in _WORD.findall(text) if len(w) > 1}
    return " | ".join(sorted(words))


def vector_ids(
    conn: psycopg.Connection[DictRow],
    embedder: Embedder,
    query: str,
    as_of: date,
    limit: int,
    case_id: str | None = None,
    kinds: list[str] | None = None,
    config: RetrievalConfig | None = None,
) -> list[str]:
    params = {
        "as_of": as_of,
        "q": to_pgvector(embedder.query(query)),
        "limit": limit,
        "case_id": case_id,
        "kinds": kinds,
    }
    if config is None or config.index == "exact":
        rows = conn.execute(vector_sql("exact"), params).fetchall()
    else:
        with _index_scan(conn, config):
            rows = conn.execute(vector_sql("hnsw"), params).fetchall()
    return [str(r["id"]) for r in rows]


def vector_sql(index: Literal["exact", "hnsw"]) -> str:
    """Exact search breaks ties by id, so it always returns the same order. The index walk orders by distance
    alone: a second sort key would stop Postgres from using the index for the order."""
    tiebreak = ", c.id" if index == "exact" else ""
    return f"""SELECT c.id FROM app.chunks c JOIN app.documents d ON d.id = c.document_id
               WHERE {IN_FORCE} ORDER BY c.embedding <=> %(q)s::vector{tiebreak} LIMIT %(limit)s"""  # noqa: S608


@contextmanager
def _index_scan(conn: psycopg.Connection[DictRow], config: RetrievalConfig) -> Iterator[None]:
    """For one query: walk the HNSW index with the config's settings. They are set inside a savepoint that is then
    rolled back, which restores the transaction's own settings and undoes nothing else (the query only reads).
    Sequential scans and sorts are turned off so the HNSW index is what produces the order, and its recall is what
    gets measured. Left to itself, the planner turns the RLS predicate into a lookup of the readable documents'
    chunks and sorts them by distance: an exact search over what the user may read, the better plan for a user
    who may read little."""
    conn.execute("SAVEPOINT cw_index_scan")
    try:
        for name, value in (
            ("hnsw.ef_search", str(config.ef_search)),
            ("hnsw.iterative_scan", config.iterative_scan),
            ("enable_seqscan", "off"),
            ("enable_sort", "off"),
        ):
            conn.execute("SELECT set_config(%s, %s, true)", (name, value))
        yield
    finally:
        conn.execute("ROLLBACK TO SAVEPOINT cw_index_scan")
        conn.execute("RELEASE SAVEPOINT cw_index_scan")


def fulltext_ids(
    conn: psycopg.Connection[DictRow],
    query: str,
    as_of: date,
    limit: int,
    case_id: str | None = None,
    kinds: list[str] | None = None,
) -> list[str]:
    tsq = _or_query(query)
    if not tsq:
        return []
    rows = conn.execute(
        f"""SELECT c.id FROM app.chunks c JOIN app.documents d ON d.id = c.document_id,
                   to_tsquery('english', %(tsq)s) q
            WHERE c.tsv @@ q AND {IN_FORCE}
            ORDER BY ts_rank_cd(c.tsv, q) DESC, c.id LIMIT %(limit)s""",  # noqa: S608 - constant
        {"as_of": as_of, "tsq": tsq, "limit": limit, "case_id": case_id, "kinds": kinds},
    ).fetchall()
    return [str(r["id"]) for r in rows]


def record_reads(
    conn: psycopg.Connection[DictRow],
    user_id: str,
    channel: str,
    document_ids: set[str],
    complaint_of_case: str | None = None,
) -> None:
    """One audit row per document whose text is handed to a person or client, and one for a complaint's text:
    who, which document or case, through which channel, and when. Never the text."""
    if channel not in ("api", "mcp"):
        raise ValueError("unknown channel")
    if complaint_of_case:
        conn.execute(
            "INSERT INTO app.audit (actor, action, case_id, decision, channel) "
            "VALUES (%s, 'read', %s, 'complaint', %s)",
            (user_id, complaint_of_case, channel),
        )
    for doc in sorted(document_ids):
        conn.execute(
            "INSERT INTO app.audit (actor, action, document_id, channel) VALUES (%s, 'read', %s, %s)",
            (user_id, doc, channel),
        )


def answer_reads(answer: dict[str, Any]) -> set[str]:
    """The documents whose text returning `answer` hands out: none for an abstention, which is returned without the
    model's text; otherwise every document the model was given, cited or not, since its summary may repeat any."""
    if answer["abstained"]:
        return set()
    if answer["context_document_ids"] is None:  # never readable (016_answer_context_documents.sql); kept closed
        raise ValueError("an answer without its context documents cannot be audited")
    return {str(d) for d in (*answer["source_document_ids"], *answer["context_document_ids"])}


def read_chunks(conn: psycopg.Connection[DictRow], chunk_ids: list[str]) -> list[Hit]:
    """Fetch chunk text by id, as the current user. Ids the user can no longer read simply do not come back."""
    if not chunk_ids:
        return []
    rows = conn.execute(
        """SELECT c.id, c.document_id, d.title, c.text FROM app.chunks c JOIN app.documents d ON d.id = c.document_id
           WHERE c.id = ANY(%s::uuid[])""",
        (chunk_ids,),
    ).fetchall()
    by_id = {str(r["id"]): Hit(str(r["id"]), str(r["document_id"]), r["title"], r["text"]) for r in rows}
    return [by_id[i] for i in chunk_ids if i in by_id]


def search(
    conn: psycopg.Connection[DictRow],
    embedder: Embedder,
    query: str,
    as_of: date,
    k: int = 6,
    case_id: str | None = None,
    kinds: list[str] | None = None,
    config: RetrievalConfig | None = None,
) -> list[Hit]:
    """With `case_id`, case documents of other cases are left out: a letter to one customer is drafted from
    policies and that customer's own case only (ADR-0006). RLS still decides what is visible at all. Without a
    `config`, the one shipped for this embedder is used."""
    config = config or default_config(embedder)
    return read_chunks(conn, ranked_ids(conn, embedder, query, as_of, case_id=case_id, kinds=kinds, config=config)[:k])


class Prepared:
    """A query made ready for search before any connection is taken: rewritten, if the config rewrites, and each
    query embedded. Rewriting and embedding may call a model server, and a pooled connection held open meanwhile is
    one no other request can use. It stands in for the embedder during the search, answering only these queries."""

    def __init__(self, embedder: Embedder, query: str, config: RetrievalConfig | None = None):
        self.name = embedder.name
        self.config = config or default_config(embedder)
        self.queries = [query, *(rewriting.get(self.config.rewrite).rewrite(query) if self.config.rewrite else [])]
        self._vectors = {q: embedder.query(q) for q in self.queries}

    def query(self, text: str) -> np.ndarray:
        return self._vectors[text]  # a KeyError, never a model call, for a query that was not prepared

    def documents(self, texts: list[str]) -> np.ndarray:
        raise TypeError("a prepared query embeds no documents")


def search_prepared(
    conn: psycopg.Connection[DictRow],
    prepared: Prepared,
    as_of: date,
    k: int = 6,
    case_id: str | None = None,
    kinds: list[str] | None = None,
) -> list[Hit]:
    """`search` for a query prepared beforehand: on `conn`, only the database work."""
    c = prepared.config
    ranked = ranked_queries(conn, prepared, prepared.queries, as_of, case_id=case_id, kinds=kinds, config=c)
    return read_chunks(conn, ranked[:k])


def ranked_ids(
    conn: psycopg.Connection[DictRow],
    embedder: Embedder,
    query: str,
    as_of: date,
    case_id: str | None = None,
    kinds: list[str] | None = None,
    config: RetrievalConfig | None = None,
) -> list[str]:
    """The whole pipeline for one question: rewriting, if the config has a rewriter, then each query through both
    stages, with the per-query rankings fused."""
    c = config or default_config(embedder)
    queries = [query, *(rewriting.get(c.rewrite).rewrite(query) if c.rewrite else [])]
    return ranked_queries(conn, embedder, queries, as_of, case_id=case_id, kinds=kinds, config=c)


def interleave(rankings: list[list[str]]) -> list[str]:
    """Round robin: each ranking's first item, then each one's second, and so on, skipping repeats. Every query
    keeps its best hits near the top. RRF would not: over several queries it favours an item that is middling in
    all of them over one that is first for a single query, which is what a question's parts look like."""
    out: dict[str, None] = {}
    for rank in range(max(map(len, rankings), default=0)):
        for ranking in rankings:
            if rank < len(ranking):
                out.setdefault(ranking[rank], None)
    return list(out)


def ranked_queries(
    conn: psycopg.Connection[DictRow],
    embedder: Embedder,
    queries: list[str],
    as_of: date,
    case_id: str | None = None,
    kinds: list[str] | None = None,
    config: RetrievalConfig | None = None,
) -> list[str]:
    """Each query (the question first, then its rewrites) through both stages on the same connection, so every
    one runs under the asker's RLS; the rankings are interleaved, the question's own first."""
    c = config or default_config(embedder)
    return interleave([_ranked_one(conn, embedder, q, as_of, case_id, kinds, c) for q in queries])


def _ranked_one(
    conn: psycopg.Connection[DictRow],
    embedder: Embedder,
    query: str,
    as_of: date,
    case_id: str | None,
    kinds: list[str] | None,
    c: RetrievalConfig,
) -> list[str]:
    """Both stages for one query: the fused first stage, then, if the config has one, the reranker over its top
    candidates, scored against this query. The reranker reads candidate text on `conn`, so under RLS it sees only
    what the asker may read."""
    fused = fused_ids(conn, embedder, query, as_of, case_id=case_id, kinds=kinds, config=c)
    if not c.rerank:
        return fused
    hits = read_chunks(conn, fused[: c.rerank_top])
    order = reranking.rerank(reranking.get(c.rerank), query, [h.chunk_id for h in hits], [h.text for h in hits])
    reranked = set(order)
    return order + [i for i in fused[c.rerank_top :] if i not in reranked]


def fused_ids(
    conn: psycopg.Connection[DictRow],
    embedder: Embedder,
    query: str,
    as_of: date,
    case_id: str | None = None,
    kinds: list[str] | None = None,
    config: RetrievalConfig | None = None,
) -> list[str]:
    """The first stage: up to `fanout` ids from each search, fused by (weighted) RRF, before truncation to the
    context."""
    c = config or default_config(embedder)
    vector = vector_ids(conn, embedder, query, as_of, c.fanout, case_id, kinds, c)
    if c.fulltext_weight == 0:
        return vector
    return rrf(
        [vector, fulltext_ids(conn, query, as_of, c.fanout, case_id, kinds)],
        k=c.rrf_k,
        weights=[c.vector_weight, c.fulltext_weight],
    )
