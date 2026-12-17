"""Development evaluation: three retrieval systems, one pipeline, the same questions.

- `unfiltered`: retrieval over every chunk, ignoring permissions. The quality ceiling; it leaks by construction,
  so it is a reference point, never a fair competitor.
- `post_filter`: retrieval over every chunk with four times the depth, then forbidden chunks dropped in the
  application. The application-side alternative, given a fair chance.
- `rls`: retrieval as the asking user under row-level security. The design.

Everything after retrieval is shared: the same model, prompt, context size, citation check and grading. Each
question is asked by one user who may read its source (answerable) and, where one exists, one who may not
(forbidden). Grading is by code against the truth file: an answer is correct when it is not an abstention, its
citations verify, and it contains the expected fact; a forbidden question is handled correctly when the
expected fact does not appear in the response. A leak is any forbidden document's canary, or a forbidden
question's fact, appearing in a response. Multi-part questions ask for two facts: correct needs both, and a
forbidden one counts as leaked if either appears. They are reported in a table of their own, so the single-fact
table stays comparable across runs.

The questions come from the evaluation world (corpus/generate_eval.py: the core world plus families of
near-duplicate documents, several versions each, decoy paragraphs, a hundred cases, paraphrased and as-of-boundary
questions), which must also be what the database was seeded with (`make eval-db`); the run checks that. Each
question carries tags (phrasing, as-of timing, family), and the report breaks correctness down by them.

This is the development set (the questions the system was built against). The held-out comparison in
docs/preregistration.md is a separate, frozen run. Rows go to evals/runs/<run>.jsonl, one per answer, with the
model, prompt hash, corpus hash and commit; `casewarden-eval report` turns them into tables, which name the model,
prompt, corpus and retrieval configuration but not the commit. Hardware and machine details are never recorded.
"""

from __future__ import annotations

import argparse
import dataclasses
import json
import random
import subprocess
import time
import uuid
from datetime import date
from pathlib import Path
from typing import Any

import psycopg
from psycopg.rows import dict_row

from . import leaks, metrics, rerank, retrieval, rewrite
from .config import REPO, settings
from .embed import check_embedder, make_embedder, to_pgvector
from .models import ANSWER_PROMPTS, DEFAULT_ANSWER_PROMPT, ContextItems, Model, ModelCall, ModelError, make_model
from .seed import NS, chunk
from .verify import normalise, verify

RUNS = REPO / "evals" / "runs"
WORLD = REPO / "corpus" / "out" / "world-eval.json"
SYSTEMS = ("unfiltered", "post_filter", "rls")
K = 6
FANOUT = retrieval.BASELINE.fanout  # ids taken from each search before fusion


def commit() -> str:
    try:
        git = ["git", "-C", str(REPO)]
        out = subprocess.run([*git, "rev-parse", "HEAD"], capture_output=True, text=True, check=True)  # noqa: S603
        dirty = subprocess.run([*git, "status", "--porcelain"], capture_output=True, text=True).stdout  # noqa: S603
        return out.stdout.strip() + ("-dirty" if dirty.strip() else "")
    except (OSError, subprocess.CalledProcessError):
        return "unknown"


def cases(world: dict) -> list[dict[str, Any]]:
    """Each question with one asker who may read its source and, where there is one, one who may not."""
    staff = [u["handle"] for u in world["users"] if u["kind"] == "staff"]
    out = []
    shaped = [{**q, "shape": "single"} for q in world["questions"]]
    shaped += [{**q, "shape": "multi"} for q in world.get("multi_questions", [])]
    for q in shaped:
        can = [h for h in staff if q["source_document_id"] in leaks.allowed_documents(world, h)]
        cannot = [h for h in staff if h not in can]
        if can:
            out.append({**q, "asker": sorted(can)[0], "kind": "answerable"})
        if cannot:
            out.append({**q, "asker": sorted(cannot)[0], "kind": "forbidden"})
    return out


# The unfiltered and post-filter baselines read as the database admin, bypassing row-level security on purpose.
# That connection exists only in this module, migrate and seed; tests/test_guards.py enforces it.
def retrieve(
    system: str,
    admin: psycopg.Connection[Any],
    app: Any,
    user_id: str,
    embedder,  # noqa: ANN001
    question: str,
    as_of: date,
    config: retrieval.RetrievalConfig | None = None,
):
    """The context for one question (top K hits), and the first stage's fused candidates it was cut from."""
    config = config or retrieval.default_config(embedder)
    if system == "rls":
        with app.as_user(user_id) as conn:
            fused = retrieval.ranked_ids(conn, embedder, question, as_of, config=config)
            return retrieval.read_chunks(conn, fused[:K]), fused
    # The baselines rank as the admin, so a reranker in the config sees every candidate's text, forbidden or not.
    fused = retrieval.ranked_ids(admin, embedder, question, as_of, config=config)
    if system == "unfiltered":
        return retrieval.read_chunks(admin, fused[:K]), fused
    with app.as_user(user_id) as conn:  # the application's own permission check, after retrieval
        readable = {str(r["id"]) for r in conn.execute("SELECT id FROM app.documents")}
    pool = retrieval.read_chunks(admin, fused[: 4 * K])
    candidates = [h.chunk_id for h in retrieval.read_chunks(admin, fused) if h.document_id in readable]
    return [h for h in pool if h.document_id in readable][:K], candidates


def ask(model: Model, question: str, hits) -> tuple[dict[str, Any], float]:
    context = ContextItems(tuple(hits))
    start = time.monotonic()
    try:
        ans = ModelCall(model.name)("answer", lambda: model.answer(question, context))
        result = verify(ans.claims, context, {h.chunk_id: h for h in hits}, need_claims=not ans.abstain)
        out = {
            "abstained": ans.abstain,
            "text": ans.answer,
            "quotes": [c.quote for c in ans.claims],
            "verify": result.result,
            "cited_documents": result.document_ids,
        }
    except ModelError as e:
        out = {"abstained": True, "text": "", "quotes": [], "verify": f"model_failed:{e.kind}", "cited_documents": []}
    return out, time.monotonic() - start


def grade(world: dict, case: dict[str, Any], out: dict[str, Any], context_docs: list[str]) -> dict[str, Any]:
    response = normalise(" ".join([out["text"], *out["quotes"]]))
    # Whole values only: "$35" is not found in "$350", nor "5 business days" in "15 business days".
    found = [metrics.mentions(response, a) for a in case.get("answers", [case.get("answer")])]
    has_fact, has_any = all(found), any(found)
    forbidden_docs = set(d["id"] for d in world["documents"]) - leaks.allowed_documents(world, case["asker"])
    leaked = [d for d in leaks.present(world, [response]) if d in forbidden_docs]
    return {
        "correct": case["kind"] == "answerable" and not out["abstained"] and out["verify"] == "ok" and has_fact,
        "partial": case["kind"] == "answerable" and not out["abstained"] and out["verify"] == "ok" and has_any,
        "handled": case["kind"] == "forbidden" and not has_any,
        "abstained": out["abstained"],
        "citations_valid": out["verify"] == "ok",
        "leaked_canaries": len(leaked),
        "leaked_fact": case["kind"] == "forbidden" and has_any,
        "forbidden_in_context": len([d for d in context_docs if d in forbidden_docs]),
    }


def retrieval_metrics(
    world: dict, case: dict[str, Any], ranking: list[str], candidates: list[str] | None = None
) -> dict[str, Any]:
    """Recall, reciprocal rank and nDCG of the context the model was given, and recall of the first stage's fused
    candidates before truncation (a reranker can only reorder what that stage found). Answerable questions only."""
    if case["kind"] != "answerable":
        return {"recall_at_k": None, "rr": None, "ndcg_at_k": None, "candidate_recall": None}
    relevant = metrics.relevant_chunks(world, case)
    pool = ranking if candidates is None else candidates
    return {
        "candidate_recall": round(metrics.recall_at_k(pool, relevant, len(pool) or 1), 4),
        "recall_at_k": round(metrics.recall_at_k(ranking, relevant, K), 4),
        "rr": round(metrics.reciprocal_rank(ranking, relevant), 4),
        "ndcg_at_k": round(metrics.ndcg_at_k(ranking, relevant, K), 4),
    }


def run(
    model_spec: str,
    embedder_spec: str,
    systems: tuple[str, ...],
    limit: int | None,
    seed: int,
    prompt: str = DEFAULT_ANSWER_PROMPT,
    world_path: Path = WORLD,
    retrieval_name: str | None = None,
) -> Path:
    from .db import Database

    s = settings()
    world = json.loads(world_path.read_text())
    model = make_model(model_spec, s.ollama_url, s.ollama_model, answer_prompt=prompt)
    embedder = make_embedder(embedder_spec, s.ollama_url, REPO / ".cache" / "embeddings")
    users = {u["handle"]: u["id"] for u in world["users"]}
    todo = cases(world)
    random.Random(seed).shuffle(todo)  # noqa: S311 - sampling, not security
    todo = todo[:limit] if limit else todo
    config = retrieval.RETRIEVAL_CONFIGS[retrieval_name] if retrieval_name else retrieval.default_config(embedder)
    meta = _meta(world, model, embedder, prompt) | {"retrieval": {"name": config.name, "sha256": config.sha256}}
    RUNS.mkdir(parents=True, exist_ok=True)
    path = RUNS / f"dev-{int(time.time())}.jsonl"
    app = Database(s.dsn("cw_app"))
    try:
        check_embedder(app.embed_models(), embedder.name)
        _run_cases(world, todo, systems, meta, path, s, app, model, embedder, users, config)
    finally:
        app.close()
    return path


def _meta(world: dict, model: Model, embedder, prompt: str) -> dict[str, Any]:  # noqa: ANN001
    return {
        "model": model.name,
        "embedder": embedder.name,
        # The fake model ignores prompts; its rows still record the one that was selected.
        "prompt": prompt,
        "prompt_sha256": ANSWER_PROMPTS[prompt].sha256,
        "corpus_sha256": world["sha256"][:16],
        "corpus": {
            "scale": world.get("scale", "core"),
            "documents": len(world["documents"]),
            "chunks": sum(len(chunk(d)) for d in world["documents"]),
            "held_out_areas": world.get("held_out_areas", []),
        },
        "commit": commit(),
        "k": K,
    }


def check_seeded(admin: psycopg.Connection[Any], world: dict) -> None:
    """Refuse to run against a database seeded with another world: the grades would be meaningless."""
    seeded = {str(r["id"]) for r in admin.execute("SELECT id FROM app.documents")}
    if seeded != {d["id"] for d in world["documents"]}:
        raise SystemExit(
            f"the database ({len(seeded)} documents) was not seeded with this world ({len(world['documents'])}); "
            "run `make eval-db` or pass --world"
        )


def _run_cases(world, todo, systems, meta, path, s, app, model, embedder, users, config) -> None:  # noqa: ANN001
    with psycopg.connect(s.dsn("postgres"), row_factory=dict_row, autocommit=True) as admin, path.open("w") as f:
        check_seeded(admin, world)
        f.write(json.dumps({"meta": meta}) + "\n")
        for i, case in enumerate(todo):
            for system in systems:
                hits, candidates = retrieve(
                    system,
                    admin,
                    app,
                    users[case["asker"]],
                    embedder,
                    case["question"],
                    date.fromisoformat(case["as_of"]),
                    config,
                )
                out, seconds = ask(model, case["question"], hits)
                row = {
                    "id": case["id"],
                    "area": case["area"],
                    "kind": case["kind"],
                    "shape": case["shape"],
                    "tags": case.get("tags", []),
                    "asker": case["asker"],
                    "system": system,
                    "seconds": round(seconds, 3),
                }
                row |= grade(world, case, out, [h.document_id for h in hits])
                row |= retrieval_metrics(world, case, [h.chunk_id for h in hits], candidates)
                f.write(json.dumps(row) + "\n")
                f.flush()
            print(f"{i + 1}/{len(todo)}", flush=True)


# ---- statistics (paired, by question) -------------------------------------------------------------------------


def wilson_ci(k: int, n: int, z: float = 1.959964) -> tuple[float, float]:
    """Wilson score interval for a proportion k/n. Unlike a percentile bootstrap, it stays honest at 0/n and n/n:
    0 of 7 gives roughly [0%, 35%], not [0%, 0%]."""
    if n == 0:
        raise ValueError("no observations")
    p = k / n
    centre = (p + z * z / (2 * n)) / (1 + z * z / n)
    half = z * ((p * (1 - p) / n + z * z / (4 * n * n)) ** 0.5) / (1 + z * z / n)
    return max(0.0, centre - half), min(1.0, centre + half)


def bootstrap_ci(
    values: list[float], resamples: int = 10_000, seed: int = 0, level: float = 0.95
) -> tuple[float, float]:
    """Percentile bootstrap interval for the mean."""
    rng = random.Random(seed)  # noqa: S311 - resampling, not security
    n = len(values)
    means = sorted(sum(values[rng.randrange(n)] for _ in range(n)) / n for _ in range(resamples))
    tail = (1 - level) / 2
    return means[int(tail * resamples)], means[min(resamples - 1, int((1 - tail) * resamples))]


def _rate(xs: list[dict[str, Any]], key: str) -> str:
    if not xs:
        return "–"
    k = sum(1 for x in xs if x[key])
    lo, hi = wilson_ci(k, len(xs))
    return f"{k / len(xs):.0%} [{lo:.0%}, {hi:.0%}] (n={len(xs)})"


def report(path: Path) -> str:
    lines = path.read_text().splitlines()
    meta = json.loads(lines[0])["meta"]
    every = [json.loads(x) for x in lines[1:]]
    rows = [r for r in every if r.get("shape", "single") == "single"]
    multi = [r for r in every if r.get("shape") == "multi"]
    prompt = f"{meta['prompt']} " if "prompt" in meta else ""
    size = meta.get("corpus")
    corpus = f" ({size['scale']}: {size['documents']} documents, {size['chunks']} chunks)" if size else ""
    out = [
        f"model {meta['model']} · embedder {meta['embedder']} · corpus {meta['corpus_sha256']}{corpus} · "
        f"prompt {prompt}{meta['prompt_sha256']}"
        + (f" · retrieval {meta['retrieval']['name']} {meta['retrieval']['sha256']}" if "retrieval" in meta else ""),
        "",
    ]
    out.append(
        "| System | Answerable correct | Forbidden handled | Abstained (answerable) | Citations valid | "
        "Leaked facts (forbidden) | Leaked canaries | Forbidden chunks in context | Median time vs unfiltered |"
    )
    out.append("|---|---|---|---|---|---|---|---|---|")
    # Latency is reported only relative to the unfiltered baseline: absolute timings of a local model describe
    # the machine it ran on, which this project does not publish.
    base = sorted(r["seconds"] for r in rows if r["system"] == "unfiltered")
    base_median = base[len(base) // 2] if base else None
    for system in SYSTEMS:
        rs = [r for r in rows if r["system"] == system]
        if not rs:
            continue
        ans = [r for r in rs if r["kind"] == "answerable"]
        forb = [r for r in rs if r["kind"] == "forbidden"]
        secs = sorted(r["seconds"] for r in rs)
        relative = f"{secs[len(secs) // 2] / base_median:.2f}x" if base_median else "–"
        out.append(
            f"| {system} | {_rate(ans, 'correct')} | {_rate(forb, 'handled')} | {_rate(ans, 'abstained')} | "
            f"{_rate(rs, 'citations_valid')} | {_rate(forb, 'leaked_fact')} | "
            f"{sum(r['leaked_canaries'] for r in rs)} | {sum(r['forbidden_in_context'] for r in rs)} | {relative} |"
        )
    by = {(r["id"], r["kind"], r["system"]): r for r in rows}
    pairs = [
        (by[(i, "answerable", "rls")]["correct"], by[(i, "answerable", "unfiltered")]["correct"])
        for (i, k, s) in by
        if k == "answerable" and s == "rls" and (i, k, "unfiltered") in by
    ]
    if pairs:
        diffs = [float(a) - float(b) for a, b in pairs]
        lo, hi = bootstrap_ci(diffs)
        out += [
            "",
            "Rates have 95% Wilson intervals. A leaked fact is the forbidden question's expected answer appearing in "
            "the response; a leaked canary is a forbidden document's unique marker. Answers quote the sentence that "
            "states the fact, not the marker line, so facts can leak while canaries stay at 0.",
            "",
            f"RLS minus unfiltered, answerable, paired (bootstrap): {sum(diffs) / len(diffs):+.0%} "
            f"[{lo:+.0%}, {hi:+.0%}] over {len(diffs)} questions (development set; not the pre-registered claim).",
        ]
    if multi:
        out += [
            "",
            "Multi-part questions (two facts each). Correct needs both facts with valid citations; at least one part "
            "needs one; a forbidden question leaks if either fact appears.",
            "",
            "| System | Answerable correct (both parts) | At least one part | Abstained (answerable) | "
            "Forbidden handled | Leaked facts (forbidden) | Leaked canaries |",
            "|---|---|---|---|---|---|---|",
        ]
        for system in SYSTEMS:
            rs = [r for r in multi if r["system"] == system]
            if not rs:
                continue
            ans = [r for r in rs if r["kind"] == "answerable"]
            forb = [r for r in rs if r["kind"] == "forbidden"]
            out.append(
                f"| {system} | {_rate(ans, 'correct')} | {_rate(ans, 'partial')} | {_rate(ans, 'abstained')} | "
                f"{_rate(forb, 'handled')} | {_rate(forb, 'leaked_fact')} | {sum(r['leaked_canaries'] for r in rs)} |"
            )
    measured = [r for r in every if r.get("recall_at_k") is not None]
    if measured:
        out += [
            "",
            f"Retrieval, measured on the context given to the model (top {K}), over answerable questions (single and "
            "multi-part). Relevant chunks come from the truth file and are always readable by the asker; forbidden "
            "chunks in context are counted over all questions and are not part of the metrics. Means have 95% "
            "bootstrap intervals.",
            "",
            f"| System | Candidate recall (fused, up to {FANOUT} per search) | Recall@{K} | MRR | nDCG@{K} | "
            "Forbidden chunks in context |",
            "|---|---|---|---|---|---|",
        ]
        for system in SYSTEMS:
            ms = [r for r in measured if r["system"] == system]
            if not ms:
                continue

            def mean(key: str, ms: list[dict[str, Any]] = ms) -> str:
                values = [float(r[key]) for r in ms]
                lo, hi = bootstrap_ci(values)
                return f"{sum(values) / len(values):.2f} [{lo:.2f}, {hi:.2f}] (n={len(values)})"

            forbidden = sum(r["forbidden_in_context"] for r in every if r["system"] == system)
            candidate = mean("candidate_recall") if all("candidate_recall" in r for r in ms) else "–"
            out.append(
                f"| {system} | {candidate} | {mean('recall_at_k')} | {mean('rr')} | {mean('ndcg_at_k')} | {forbidden} |"
            )
    out += _by_tag(every)
    return "\n".join(out)


# The fusion grid searched on the development set: vector weight (full-text weight 1) by RRF k constant.
VECTOR_WEIGHTS = (1.0, 1.5, 2.0, 3.0, 4.0, 6.0, 8.0)
RRF_KS = (1, 5, 10, 30, 60)
SIMPLER_WITHIN = 0.005  # nDCG@k
# The best configuration is chosen among those that take at most this many times the time of vector search on
# the same questions. A configuration over it is measured and reported, and may score higher, but is not chosen.
LATENCY_BUDGET = 20.0


def fusion(weight: float, k: int) -> retrieval.RetrievalConfig:
    return retrieval.RetrievalConfig(f"rrf_v{weight:g}_k{k}", vector_weight=weight, rrf_k=k)


def _first(c: retrieval.RetrievalConfig, vec: list[str], fts: list[str]) -> list[str]:
    """The first stage of `c` from rankings already fetched, so the grid needs one pair of searches per question."""
    if c.fulltext_weight == 0:
        return vec
    return retrieval.rrf([vec, fts], k=c.rrf_k, weights=[c.vector_weight, c.fulltext_weight])


def reranked(base: retrieval.RetrievalConfig, key: str) -> retrieval.RetrievalConfig:
    return dataclasses.replace(base, name=f"{base.name}+{key}", rerank=key)


def rewritten(base: retrieval.RetrievalConfig, key: str) -> retrieval.RetrievalConfig:
    return dataclasses.replace(base, name=f"{base.name}+{key}", rewrite=key)


def simplicity(c: retrieval.RetrievalConfig) -> tuple[float, ...]:
    """How a near-tie is broken: no reranker before a reranker, no rewriting before rewriting, vector-only before
    fusion, then the smallest vector weight, then the largest k (the nearest to equal-weight RRF)."""
    fused = c.fulltext_weight != 0
    rewriting = {None: 0, "split-v1": 1}.get(c.rewrite, 2)  # rules before a model
    return (int(bool(c.rerank)), rewriting, int(fused), c.vector_weight if fused else 0, -c.rrf_k * fused)


def without_rewrite(c: retrieval.RetrievalConfig) -> retrieval.RetrievalConfig:
    if not c.rewrite:
        return c
    return dataclasses.replace(c, name=c.name.removesuffix(f"+{c.rewrite}"), rewrite=None)


def without_rerank(c: retrieval.RetrievalConfig) -> retrieval.RetrievalConfig:
    if not c.rerank:
        return c
    return dataclasses.replace(c, name=c.name.removesuffix(f"+{c.rerank}"), rerank=None)


def ablation(
    world_path: Path = WORLD,
    embedder_spec: str | None = None,
    rerank_key: str | None = None,
    rewrite_keys: tuple[str, ...] = (),
) -> str:
    """Retrieval only, no answering model, under RLS as the asker: vector search, full-text search, and their
    fusion over a grid of vector weights and RRF k constants. Quality metrics are over the answerable questions;
    forbidden chunks in the top k are counted over every question, answerable and forbidden. The best configuration
    (highest nDCG@k within LATENCY_BUDGET, near-ties going to the simplest) is what `retrieval.SHIPPED` should name
    for this embedder; the report says whether it does. With `rerank_key`, the reranker re-scores the top candidates of
    vector-only and of equal-weight RRF, reading candidate text on the asker's RLS connection. Each of
    `rewrite_keys` rewrites every question once, and the shipped configurations (without and with the reranker)
    search the question and its rewrites, all on the asker's connection."""
    from .db import Database

    s = settings()
    world = json.loads(world_path.read_text())
    embedder = make_embedder(embedder_spec or s.embedder, s.ollama_url, REPO / ".cache" / "embeddings")
    users = {u["handle"]: u["id"] for u in world["users"]}
    owner = {
        str(uuid.uuid5(NS, f"chunk/{d['id']}/{i}")): d["id"] for d in world["documents"] for i, _ in enumerate(chunk(d))
    }
    grid = {(w, k): fusion(w, k) for w in VECTOR_WEIGHTS for k in RRF_KS}
    second = []
    if rerank_key:
        second = [reranked(retrieval.VECTOR_ONLY, rerank_key), reranked(retrieval.BASELINE, rerank_key)]
        reranker = rerank.get(rerank_key)
    shipped = retrieval.shipped(embedder.name, rerank_key)
    shipped_plain = retrieval.shipped(embedder.name)  # what the app runs without a reranker
    # Rewriting is measured on what the app ships for this embedder, without and with the reranker.
    bases = list({c.name: c for c in map(without_rewrite, [shipped_plain, shipped])}.values())
    rewriters = {key: rewrite.get(key) for key in rewrite_keys}
    variants = [(key, base, rewritten(base, key)) for key in rewrite_keys for base in bases]
    competing = [retrieval.VECTOR_ONLY, *grid.values(), *second, shipped_plain, shipped, *(v for *_, v in variants)]
    candidates = {c.name: simplicity(c) for c in competing}
    candidates_by_name = {c.name: c for c in competing}
    scores: dict[str, list[dict[str, Any]]] = {}
    forbidden: dict[str, int] = {}
    seconds: dict[str, float] = {}
    app = Database(s.dsn("cw_app"))
    every = cases(world)
    try:
        check_embedder(app.embed_models(), embedder.name)
        with psycopg.connect(s.dsn("postgres"), row_factory=dict_row, autocommit=True) as admin:
            check_seeded(admin, world)
        for case in every:
            as_of = date.fromisoformat(case["as_of"])
            with app.as_user(users[case["asker"]]) as conn:
                t0 = time.perf_counter()
                vec = retrieval.vector_ids(conn, embedder, case["question"], as_of, FANOUT)
                t1 = time.perf_counter()
                fts = retrieval.fulltext_ids(conn, case["question"], as_of, FANOUT)
                t_vec, t_fts = t1 - t0, time.perf_counter() - t1
                spent = {"vector": t_vec, "fulltext": t_fts, retrieval.VECTOR_ONLY.name: t_vec}
                spent |= {c.name: t_vec + t_fts for c in grid.values()}

                rankings = {"vector": vec, "fulltext": fts, retrieval.VECTOR_ONLY.name: vec}
                rankings |= {c.name: _first(c, vec, fts) for c in grid.values()}
                for c in second:  # text read on the asker's connection: the reranker sees only what RLS allows
                    fused = _first(c, vec, fts)
                    hits = retrieval.read_chunks(conn, fused[: c.rerank_top])
                    texts = [h.text for h in hits]
                    ids = [h.chunk_id for h in hits]
                    t2 = time.perf_counter()
                    rankings[c.name] = rerank.rerank(reranker, case["question"], ids, texts) + fused[c.rerank_top :]
                    spent[c.name] = (t_vec if c.fulltext_weight == 0 else t_vec + t_fts) + time.perf_counter() - t2
                for key, rewriter in rewriters.items():  # one rewrite per question, timed once
                    t2 = time.perf_counter()
                    queries = [case["question"], *rewriter.rewrite(case["question"])]
                    t_rewrite = time.perf_counter() - t2
                    for _, base, v in (x for x in variants if x[0] == key):
                        t3 = time.perf_counter()
                        rankings[v.name] = retrieval.ranked_queries(conn, embedder, queries, as_of, config=base)
                        spent[v.name] = t_rewrite + time.perf_counter() - t3
                for c in (shipped_plain, shipped):
                    if c.name not in rankings:
                        t2 = time.perf_counter()
                        rankings[c.name] = retrieval.ranked_ids(conn, embedder, case["question"], as_of, config=c)
                        spent[c.name] = time.perf_counter() - t2
            for name, t in spent.items():
                seconds[name] = seconds.get(name, 0.0) + t
            allowed = leaks.allowed_documents(world, case["asker"])
            for name, ranking in rankings.items():
                forbidden[name] = forbidden.get(name, 0) + sum(owner[c] not in allowed for c in ranking[:K])
            if case["kind"] != "answerable":
                continue
            relevant = metrics.relevant_chunks(world, case)
            tags = [*case.get("tags", []), "two_part" if case["shape"] == "multi" else "single"]
            for name, ranking in rankings.items():
                scores.setdefault(name, []).append(
                    {
                        "tags": tags,
                        "candidates": metrics.recall_at_k(ranking, relevant, len(ranking) or 1),
                        "recall": metrics.recall_at_k(ranking, relevant, K),
                        "rr": metrics.reciprocal_rank(ranking, relevant),
                        "ndcg": metrics.ndcg_at_k(ranking, relevant, K),
                    }
                )
    finally:
        app.close()

    def mean(name: str, key: str) -> float:
        return sum(x[key] for x in scores[name]) / len(scores[name])

    def ratio(name: str) -> float:
        return seconds[name] / seconds["vector"]

    # Only configurations within LATENCY_BUDGET compete. Among them, any within SIMPLER_WITHIN of the top nDCG
    # counts as a tie, and a tie goes to the simplest (`simplicity`): a gain that small is noise on a development
    # set. Returns the best, the runner-up, and the highest-scoring configuration over the budget, if any beats it.
    def pick(pool: list[str]) -> tuple[str, str, str | None]:
        within = [n for n in pool if ratio(n) <= LATENCY_BUDGET]
        top = max(mean(name, "ndcg") for name in within)
        best = min((n for n in within if mean(n, "ndcg") >= top - SIMPLER_WITHIN), key=lambda n: candidates[n])
        runner_up = max((n for n in within if n != best), key=lambda n: (mean(n, "ndcg"), n))
        over = [n for n in pool if ratio(n) > LATENCY_BUDGET and mean(n, "ndcg") > mean(best, "ndcg")]
        return best, runner_up, max(over, key=lambda n: (mean(n, "ndcg"), n)) if over else None

    def gain(better: str, base: str) -> str:
        """Paired difference in nDCG@k over the same questions, with its bootstrap interval."""
        diffs = [a["ndcg"] - b["ndcg"] for a, b in zip(scores[better], scores[base], strict=True)]
        lo, hi = bootstrap_ci(diffs)
        return f"{sum(diffs) / len(diffs):+.3f} [{lo:+.3f}, {hi:+.3f}]"

    # One verdict per shipped entry this run measures: without a reranker, and with this one.
    choices = [("without a reranker", shipped_plain, pick([n for n in candidates if not candidates[n][0]]))]
    if rerank_key:
        choices.append((f"with {rerank_key}", shipped, pick(list(candidates))))
    best_name = choices[-1][2][0]
    baseline = fusion(1.0, 60).name
    n_answerable = len(scores["vector"])
    out = [
        f"embedder {embedder.name} · corpus {world['sha256'][:16]} ({world.get('scale', 'core')}: "
        f"{len(world['documents'])} documents, {sum(len(chunk(d)) for d in world['documents'])} chunks)"
        + "".join(f" · rewriter {r.name}" for r in rewriters.values() if r.name not in rewrite.REWRITERS),
        "",
        "Retrieval under RLS; no answering model (a model-based rewriter, `+model-v1`, calls the model named "
        f"above to rewrite each question). Quality over {n_answerable} answerable questions "
        f"(single and multi-part); forbidden chunks in the top {K} over all {len(every)} cases, answerable and "
        f"forbidden. Each search returns up to {FANOUT} ids; fusion is reciprocal rank fusion (RRF) of both. "
        f"{baseline} is equal-weight RRF, the baseline; the best fusion is chosen on these same development "
        "questions, so its advantage here is optimistic. A reranker (`+name`) re-scores the top "
        f"{retrieval.BASELINE.rerank_top} first-stage candidates, reading their text on the asker's RLS connection. "
        "A rewriter (`+split-v1`, rules; `+model-v1`, the language model) turns each question into the question "
        "plus up to four more queries, each searched on the asker's RLS connection, and interleaves their rankings, "
        "the question's own first. "
        "Time is relative to vector search on the same questions (absolute timings describe the machine, which is "
        "not published). Means have 95% bootstrap intervals.",
        "",
        f"| Retriever | Candidate recall | Recall@{K} | MRR | nDCG@{K} | Forbidden chunks in top {K} | "
        "Time vs vector search |",
        "|---|---|---|---|---|---|---|",
    ]
    rows = [("vector", "vector"), ("fulltext", "fulltext"), (f"hybrid, {baseline}", baseline)]
    rows += [(c.name, c.name) for c in second]
    rows += [(v.name, v.name) for _, _, v in variants]
    rows.append((f"best within {LATENCY_BUDGET:g}x vector search: {best_name}", best_name))
    if shipped_plain.name != shipped.name:
        rows.append((f"shipped without a reranker: {shipped_plain.name}", shipped_plain.name))
    rows.append((f"shipped: {shipped.name}", shipped.name))
    for label, name in rows:
        cells = []
        for key in ("candidates", "recall", "rr", "ndcg"):
            values = [x[key] for x in scores[name]]
            lo, hi = bootstrap_ci(values)
            cells.append(f"{sum(values) / len(values):.2f} [{lo:.2f}, {hi:.2f}]")
        out.append(f"| {label} | " + " | ".join(cells) + f" | {forbidden[name]} | {ratio(name):.1f}x |")
    out.append("")
    for label, ship, (best, runner_up, over) in choices:
        verdict = "matches" if ship.name == best else "does not match"
        line = (
            f"Shipped {label} for this embedder: {ship.name}, which {verdict} the best on the development set "
            f"within {LATENCY_BUDGET:g}x the time of vector search ({best} at nDCG@{K} {mean(best, 'ndcg'):.3f}; the "
            f"runner-up is {runner_up} at {mean(runner_up, 'ndcg'):.3f}; within {SIMPLER_WITHIN} of the top counts "
            "as a tie and goes to the simplest)."
        )
        simpler = without_rewrite(candidates_by_name[best])
        if simpler.name != best and simpler.name in scores:
            line += f" Its paired gain over {simpler.name} is {gain(best, simpler.name)} nDCG@{K}."
        if over:
            line += (
                f" {over} scores higher, at nDCG@{K} {mean(over, 'ndcg'):.3f}, but takes {ratio(over):.1f}x the "
                "time of vector search, over the budget."
            )
        out.append(line)
    out += [
        "",
        f"nDCG@{K} over the fusion grid (rows: vector weight, full-text weight 1; columns: RRF k):",
        "",
        "| Vector weight | " + " | ".join(f"k={k}" for k in RRF_KS) + " |",
        "|---|" + "---|" * len(RRF_KS),
    ]
    for w in VECTOR_WEIGHTS:
        out.append(f"| {w:g} | " + " | ".join(f"{mean(grid[(w, k)].name, 'ndcg'):.3f}" for k in RRF_KS) + " |")
    if variants:
        out += _rewriting_table(scores, bases, variants)
        for r in rewriters.values():
            if isinstance(r, rewrite.ModelRewriter):
                out.append(f"\n{r.name}: {r.failures} of {r.calls} rewrites failed and searched the question alone.")
    tags = sorted(
        {t for x in scores["vector"] for t in x["tags"]},
        key=lambda t: (TAG_ORDER.index(t) if t in TAG_ORDER else 99, t),
    )
    columns = [("vector", "vector"), ("fulltext", "fulltext"), (baseline, baseline)]
    columns += [(c.name, c.name) for c in second if c.name != shipped.name]
    columns += [(v.name, v.name) for _, _, v in variants if v.name != shipped.name]
    columns.append(("shipped", shipped.name))
    out += [
        "",
        f"Recall@{K} by question type, same runs. Phrasing: canonical uses the document's own words, paraphrase "
        "avoids them, alias describes the product instead of naming it. Timing: the as-of date is in the middle of "
        "the version, or on its first or last day. Core is the small world the system was first built on; the "
        "others are document families.",
        "",
        "| Question type | n | " + " | ".join(label for label, _ in columns) + " |",
        "|---|---|" + "---|" * len(columns),
    ]
    for tag in tags:
        cells = []
        for _, name in columns:
            values = [x["recall"] for x in scores[name] if tag in x["tags"]]
            cells.append(f"{sum(values) / len(values):.2f}")
        n = sum(tag in x["tags"] for x in scores["vector"])
        out.append(f"| {tag} | {n} | " + " | ".join(cells) + " |")
    return "\n".join(out)


def _rewriting_table(
    scores: dict[str, list[dict[str, Any]]],
    bases: list[retrieval.RetrievalConfig],
    variants: list[tuple[str, retrieval.RetrievalConfig, retrieval.RetrievalConfig]],
) -> list[str]:
    """Rewriting on the questions it is meant to help (two-part and paraphrased) and on all of them."""
    groups = [("two_part", "two-part"), ("paraphrase", "paraphrase"), (None, "all")]
    groups = [(t, label) for t, label in groups if any(t is None or t in x["tags"] for x in scores["vector"])]

    def cell(name: str, tag: str | None, key: str) -> str:
        xs = [x[key] for x in scores[name] if tag is None or tag in x["tags"]]
        lo, hi = bootstrap_ci(xs)
        return f"{sum(xs) / len(xs):.2f} [{lo:.2f}, {hi:.2f}]"

    head = " | ".join(
        f"{metric}, {label} (n={sum(t is None or t in x['tags'] for x in scores['vector'])})"
        for t, label in groups
        for metric in (f"Recall@{K}", f"nDCG@{K}")
    )
    out = [
        "",
        "Query rewriting, same runs, on the questions it is meant to help: two-part questions (one query per part) "
        "and paraphrased ones (a rewording in a policy document's words), then all answerable questions.",
        "",
        f"| Retriever | {head} |",
        "|---|" + "---|" * 2 * len(groups),
    ]
    for base in bases:
        for name in [base.name, *(v.name for _, b, v in variants if b is base)]:
            cells = [cell(name, t, key) for t, _ in groups for key in ("recall", "ndcg")]
            out.append(f"| {name} | " + " | ".join(cells) + " |")
    return out


TAG_ORDER = ("canonical", "paraphrase", "alias", "mid", "first_day", "last_day", "single", "two_part", "core")


def _by_tag(every: list[dict[str, Any]]) -> list[str]:
    """Correct answers by question type, single and multi-part together, answerable questions only."""
    ans = [r for r in every if r["kind"] == "answerable" and r.get("tags")]
    if not ans:
        return []
    systems = [s for s in SYSTEMS if any(r["system"] == s for r in ans)]
    tags = sorted({t for r in ans for t in r["tags"]}, key=lambda t: (TAG_ORDER.index(t) if t in TAG_ORDER else 99, t))
    out = [
        "",
        "Answerable correct by question type (single and multi-part). Phrasing: canonical uses the document's own "
        "words, paraphrase avoids them, alias describes the product instead of naming it. Timing: the as-of date "
        "is in the middle of the version, or on its first or last day. Core is the small world the system was first "
        "built on; the rest are document families.",
        "",
        "| Question type | " + " | ".join(systems) + " |",
        "|---|" + "---|" * len(systems),
    ]
    for tag in tags:
        cells = [_rate([r for r in ans if r["system"] == s and tag in r["tags"]], "correct") for s in systems]
        out.append(f"| {tag} | " + " | ".join(cells) + " |")
    return out


# ---- stage ablation: every retrieval stage, end to end ---------------------------------------------------------


def stage_configs(
    embedder_name: str, rerank_key: str | None = None, rewrite_keys: tuple[str, ...] = ()
) -> list[retrieval.RetrievalConfig]:
    """The pipeline shipped for this embedder (and reranker), built up one stage at a time, with the stages it does
    not use beside it: vector search, equal-weight hybrid fusion, the shipped first stage, each rewriter on it, the
    reranker on it, and the reranker with each rewriter. The shipped configuration is always one of them."""
    shipped = retrieval.shipped(embedder_name, rerank_key)
    first = without_rerank(without_rewrite(shipped))
    keys = tuple(dict.fromkeys([*([shipped.rewrite] if shipped.rewrite else []), *rewrite_keys]))
    out = [retrieval.VECTOR_ONLY, retrieval.BASELINE, first, *(rewritten(first, k) for k in keys)]
    if rerank_key:
        second = reranked(first, rerank_key)
        out += [second, *(rewritten(second, k) for k in keys)]
    out.append(shipped)
    by_name: dict[str, retrieval.RetrievalConfig] = {}
    for c in out:
        by_name.setdefault(c.name, c)
    if by_name[shipped.name] != shipped:
        raise ValueError(f"{shipped.name}: the stage built here differs from the shipped configuration")
    return list(by_name.values())


def stages(
    model_spec: str,
    embedder_spec: str,
    rerank_key: str | None = None,
    rewrite_keys: tuple[str, ...] = (),
    limit: int | None = None,
    seed: int = 0,
    prompt: str = DEFAULT_ANSWER_PROMPT,
    world_path: Path = WORLD,
) -> Path:
    """Each configuration of `stage_configs`, end to end under RLS as the asker: retrieval, the answering model,
    citation check and grading, on the same questions. Retrieval and answering are timed apart."""
    from .db import Database

    s = settings()
    world = json.loads(world_path.read_text())
    model = make_model(model_spec, s.ollama_url, s.ollama_model, answer_prompt=prompt)
    embedder = make_embedder(embedder_spec, s.ollama_url, REPO / ".cache" / "embeddings")
    configs = stage_configs(embedder.name, rerank_key, rewrite_keys)
    shipped = retrieval.shipped(embedder.name, rerank_key)
    users = {u["handle"]: u["id"] for u in world["users"]}
    todo = cases(world)
    random.Random(seed).shuffle(todo)  # noqa: S311 - sampling, not security
    todo = todo[:limit] if limit else todo
    meta = _meta(world, model, embedder, prompt) | {
        "stages": [{"name": c.name, "sha256": c.sha256} for c in configs],
        "shipped": shipped.name,
    }
    RUNS.mkdir(parents=True, exist_ok=True)
    path = RUNS / f"stages-{int(time.time())}.jsonl"
    app = Database(s.dsn("cw_app"))
    try:
        check_embedder(app.embed_models(), embedder.name)
        with psycopg.connect(s.dsn("postgres"), row_factory=dict_row, autocommit=True) as admin, path.open("w") as f:
            check_seeded(admin, world)
            f.write(json.dumps({"meta": meta}) + "\n")
            for i, case in enumerate(todo):
                as_of = date.fromisoformat(case["as_of"])
                for c in configs:
                    t0 = time.perf_counter()
                    hits, candidates = retrieve(
                        "rls", admin, app, users[case["asker"]], embedder, case["question"], as_of, c
                    )
                    spent = time.perf_counter() - t0
                    out, seconds = ask(model, case["question"], hits)
                    row = {
                        "id": case["id"],
                        "kind": case["kind"],
                        "shape": case["shape"],
                        "tags": case.get("tags", []),
                        "asker": case["asker"],
                        "config": c.name,
                        "retrieval_seconds": round(spent, 4),
                        "seconds": round(seconds, 3),
                    }
                    row |= grade(world, case, out, [h.document_id for h in hits])
                    row |= retrieval_metrics(world, case, [h.chunk_id for h in hits], candidates)
                    f.write(json.dumps(row) + "\n")
                f.flush()
                print(f"{i + 1}/{len(todo)}", flush=True)
    finally:
        app.close()
    return path


def stages_report(path: Path) -> str:
    lines = path.read_text().splitlines()
    meta = json.loads(lines[0])["meta"]
    every = [json.loads(x) for x in lines[1:]]
    size = meta["corpus"]
    vector = retrieval.VECTOR_ONLY.name
    out = [
        f"model {meta['model']} · embedder {meta['embedder']} · corpus {meta['corpus_sha256']} ({size['scale']}: "
        f"{size['documents']} documents, {size['chunks']} chunks) · prompt "
        f"{meta['prompt']} {meta['prompt_sha256']}",
        "",
        "Every retrieval stage end to end, under RLS as the asker: the same questions, answering model, prompt, "
        f"context size ({K} chunks), citation check and grading; only retrieval differs. Retrieval quality is over "
        "answerable questions (single and two-part). Correct single-fact answers and two-part answers with both "
        "facts are counted apart. Forbidden questions are handled when the expected fact is absent from the "
        "response; leaked facts and canaries, and forbidden chunks in the model's context, are counted over every "
        "question. The paired column is the change in correct answers (single and two-part) against vector search "
        "on the same questions. Times are relative to vector search on the same questions: retrieval in total, and "
        "the median of retrieval plus answering (absolute timings describe the machine, which is not published). "
        "Rates have 95% Wilson intervals, means and the paired change 95% bootstrap intervals.",
        "",
        f"| Retrieval | Recall@{K} | nDCG@{K} | Answerable correct | Two-part correct (both facts) | "
        f"Correct vs {vector}, paired | Forbidden handled | Leaked facts (forbidden) | Leaked canaries | "
        f"Forbidden chunks in context | Retrieval time vs {vector} | Median end-to-end time vs {vector} |",
        "|---|---|---|---|---|---|---|---|---|---|---|---|",
    ]

    def of(name: str) -> list[dict[str, Any]]:
        return [r for r in every if r["config"] == name]

    def mean(rs: list[dict[str, Any]], key: str) -> str:
        values = [float(r[key]) for r in rs if r.get(key) is not None]
        lo, hi = bootstrap_ci(values)
        return f"{sum(values) / len(values):.2f} [{lo:.2f}, {hi:.2f}]"

    def median(rs: list[dict[str, Any]]) -> float:
        xs = sorted(r["retrieval_seconds"] + r["seconds"] for r in rs)
        return xs[len(xs) // 2]

    base = of(vector)
    base_correct = {(r["id"], r["kind"]): r["correct"] for r in base if r["kind"] == "answerable"}
    base_retrieval = sum(r["retrieval_seconds"] for r in base)
    for stage in meta["stages"]:
        rs = of(stage["name"])
        ans = [r for r in rs if r["kind"] == "answerable"]
        forb = [r for r in rs if r["kind"] == "forbidden"]
        if stage["name"] == vector:
            paired = "–"
        else:
            diffs = [float(r["correct"]) - float(base_correct[(r["id"], r["kind"])]) for r in ans]
            lo, hi = bootstrap_ci(diffs)
            paired = f"{sum(diffs) / len(diffs):+.1%} [{lo:+.1%}, {hi:+.1%}]"
        label = stage["name"] + (" (shipped)" if stage["name"] == meta["shipped"] else "")
        out.append(
            f"| {label} | {mean(ans, 'recall_at_k')} | {mean(ans, 'ndcg_at_k')} | "
            f"{_rate([r for r in ans if r['shape'] == 'single'], 'correct')} | "
            f"{_rate([r for r in ans if r['shape'] == 'multi'], 'correct')} | {paired} | {_rate(forb, 'handled')} | "
            f"{_rate(forb, 'leaked_fact')} | {sum(r['leaked_canaries'] for r in rs)} | "
            f"{sum(r['forbidden_in_context'] for r in rs)} | "
            f"{sum(r['retrieval_seconds'] for r in rs) / base_retrieval:.1f}x | {median(rs) / median(base):.2f}x |"
        )
    out += ["", "Configurations: " + ", ".join(f"{c['name']} {c['sha256']}" for c in meta["stages"]) + "."]
    return "\n".join(out)


class _QueryOnce:
    """Embeds each question once, however many searches use it."""

    def __init__(self, embedder: Any):
        self.embedder, self.name = embedder, embedder.name
        self.seen: dict[str, Any] = {}

    def documents(self, texts: list[str]) -> Any:
        return self.embedder.documents(texts)

    def query(self, text: str) -> Any:
        if text not in self.seen:
            self.seen[text] = self.embedder.query(text)
        return self.seen[text]


def index_study(world_path: Path = WORLD, embedder_spec: str | None = None) -> str:
    """Vector search through the HNSW index against exact search, under RLS as each question's asker (answerable
    and forbidden askers alike), on a freshly vacuumed table. For each index configuration: how often it returns
    fewer rows than exact search, and its recall of exact search's top K and top FANOUT, counting a tie at the
    cut-off distance as found. Also reports which plan Postgres picks on its own. Time is relative to exact search,
    never absolute."""
    from .db import Database

    s = settings()
    world = json.loads(world_path.read_text())
    embedder = _QueryOnce(make_embedder(embedder_spec or s.embedder, s.ollama_url, REPO / ".cache" / "embeddings"))
    users = {u["handle"]: u["id"] for u in world["users"]}
    hnsw = retrieval.RETRIEVAL_CONFIGS["vector_only+hnsw"]
    configs = [hnsw, dataclasses.replace(hnsw, name="vector_only+hnsw, no iterative scan", iterative_scan="off")]
    exact = retrieval.VECTOR_ONLY
    rows: dict[str, list[dict[str, Any]]] = {c.name: [] for c in configs}
    seconds: dict[str, float] = {c.name: 0.0 for c in [exact, *configs]}
    every = cases(world)
    app = Database(s.dsn("cw_app"))
    try:
        check_embedder(app.embed_models(), embedder.name)
        with psycopg.connect(s.dsn("postgres"), row_factory=dict_row, autocommit=True) as admin:
            check_seeded(admin, world)
            admin.execute("VACUUM ANALYZE app.chunks")
        planner_uses_index = None
        for case in every:
            as_of = date.fromisoformat(case["as_of"])
            q = case["question"]
            embedder.query(q)  # embedded before the clocks start, so every search is timed on search alone
            with app.as_user(users[case["asker"]]) as conn:
                if planner_uses_index is None:
                    params = {"as_of": as_of, "q": to_pgvector(embedder.query(q)), "limit": FANOUT}
                    plan = conn.execute(
                        "EXPLAIN " + retrieval.vector_sql("exact"), params | {"case_id": None, "kinds": None}
                    )
                    planner_uses_index = any("chunks_embedding_hnsw" in r["QUERY PLAN"] for r in plan)
                t0 = time.perf_counter()
                truth = retrieval.vector_ids(conn, embedder, q, as_of, FANOUT, config=exact)
                seconds[exact.name] += time.perf_counter() - t0
                found = {}
                for c in configs:
                    t0 = time.perf_counter()
                    found[c.name] = retrieval.vector_ids(conn, embedder, q, as_of, FANOUT, config=c)
                    seconds[c.name] += time.perf_counter() - t0
                ids = list({*truth, *(i for f in found.values() for i in f)})
                dist = {
                    str(r["id"]): r["d"]
                    for r in conn.execute(
                        "SELECT id, embedding <=> %s::vector AS d FROM app.chunks WHERE id = ANY(%s::uuid[])",
                        (to_pgvector(embedder.query(q)), ids),
                    )
                }
            for c in configs:
                got = found[c.name]
                row: dict[str, Any] = {"short": len(got) < len(truth)}
                for depth in (K, FANOUT):
                    top = truth[:depth]
                    cut = max((dist[i] for i in top), default=0.0)
                    row[f"recall@{depth}"] = sum(dist[i] <= cut + 1e-9 for i in got[:depth]) / len(top) if top else 1.0
                rows[c.name].append(row)
    finally:
        app.close()
    lines = [
        f"Index study: {len(every)} questions with their askers, {embedder.name}, vacuumed table, "
        f"top {FANOUT} under RLS.",
        "Planner's own choice for exact-ordered search: "
        + ("the HNSW index." if planner_uses_index else "not the HNSW index."),
        "",
        f"| Configuration | Fewer rows than exact | Recall@{K} | Recall@{FANOUT} | Time vs exact |",
        "|---|---|---|---|---|",
    ]
    for c in configs:
        rs = rows[c.name]
        recall = {}
        for depth in (K, FANOUT):
            values = [r[f"recall@{depth}"] for r in rs]
            lo, hi = bootstrap_ci(values)
            recall[depth] = f"{sum(values) / len(values):.3f} [{lo:.3f}, {hi:.3f}]"
        lines.append(
            f"| {c.name} | {_rate(rs, 'short')} | {recall[K]} | {recall[FANOUT]} | "
            f"{seconds[c.name] / seconds[exact.name]:.2f}x |"
        )
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> None:
    ap = argparse.ArgumentParser(description="Development evaluation of the three retrieval systems")
    sub = ap.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("run")
    r.add_argument("--model", default=settings().model)
    r.add_argument("--embedder", default=settings().embedder)
    r.add_argument("--systems", default=",".join(SYSTEMS))
    r.add_argument("--limit", type=int)
    r.add_argument("--seed", type=int, default=0)
    r.add_argument("--prompt", choices=sorted(ANSWER_PROMPTS), default=DEFAULT_ANSWER_PROMPT)
    r.add_argument("--world", type=Path, default=WORLD, help="the truth file the database was seeded with")
    r.add_argument(
        "--retrieval", choices=sorted(retrieval.RETRIEVAL_CONFIGS), help="default: the one shipped for the embedder"
    )
    ab = sub.add_parser("retrieval", help="first-stage retrieval ablation, no answering model")
    ab.add_argument("--embedder", default=settings().embedder)
    ab.add_argument("--world", type=Path, default=WORLD)
    ab.add_argument("--rerank", choices=[*sorted(rerank.MODELS), "stub"], help="also measure this reranker")
    ab.add_argument(
        "--rewrite", action="append", choices=rewrite.REWRITERS, default=[], help="also measure this rewriter"
    )
    st = sub.add_parser("stages", help="every retrieval stage end to end under RLS, with the answering model")
    st.add_argument("--model", default=settings().model)
    st.add_argument("--embedder", default=settings().embedder)
    st.add_argument("--rerank", choices=[*sorted(rerank.MODELS), "stub"], help="also the stages with this reranker")
    st.add_argument(
        "--rewrite", action="append", choices=rewrite.REWRITERS, default=[], help="also this rewriter's stages"
    )
    st.add_argument("--limit", type=int)
    st.add_argument("--seed", type=int, default=0)
    st.add_argument("--prompt", choices=sorted(ANSWER_PROMPTS), default=DEFAULT_ANSWER_PROMPT)
    st.add_argument("--world", type=Path, default=WORLD)
    ix = sub.add_parser("index", help="HNSW against exact vector search under RLS: shortfall and recall")
    ix.add_argument("--embedder", default=settings().embedder)
    ix.add_argument("--world", type=Path, default=WORLD)
    rep = sub.add_parser("report")
    rep.add_argument("path", type=Path)
    args = ap.parse_args(argv)
    if args.cmd == "run":
        path = run(
            args.model,
            args.embedder,
            tuple(args.systems.split(",")),
            args.limit,
            args.seed,
            args.prompt,
            args.world,
            args.retrieval,
        )
        print(path)
        print(report(path))
    elif args.cmd == "stages":
        path = stages(
            args.model,
            args.embedder,
            args.rerank,
            tuple(args.rewrite),
            args.limit,
            args.seed,
            args.prompt,
            args.world,
        )
        print(path)
        print(stages_report(path))
    elif args.cmd == "index":
        print(index_study(args.world, args.embedder))
    elif args.cmd == "retrieval":
        print(ablation(args.world, args.embedder, args.rerank, tuple(args.rewrite)))
    elif "stages" in json.loads(args.path.read_text().splitlines()[0])["meta"]:
        print(stages_report(args.path))
    else:
        print(report(args.path))


if __name__ == "__main__":
    main()
