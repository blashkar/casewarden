"""Vector search through the HNSW index under row-level security. RLS filters rows after the index produces them,
so a user who may read little can get fewer than k results from a plain index walk; the iterative scan keeps
walking until it has k readable rows. The control turns the iterative scan off and shows the shortfall.

The iterative scan works within a budget (`hnsw.max_scan_tuples`, and memory as a multiple of `work_mem`), and
index entries of deleted or updated rows use it up until VACUUM removes them. Each test here starts from a
vacuumed table, the state autovacuum keeps a live database in; the last test shows what churn does without it."""

from __future__ import annotations

from dataclasses import replace
from datetime import date

import psycopg
import pytest

from casewarden import retrieval
from casewarden.embed import HashEmbedder, to_pgvector

pytestmark = pytest.mark.db
EMBED = HashEmbedder()
WHEN = date(2026, 12, 1)
K = 20
EXACT = retrieval.RetrievalConfig("exact", fulltext_weight=0.0)
HNSW = retrieval.RETRIEVAL_CONFIGS["vector_only+hnsw"]


def vacuum(admin_dsn: str) -> None:
    with psycopg.connect(admin_dsn, autocommit=True) as conn:
        conn.execute("VACUUM app.chunks")


@pytest.fixture(autouse=True)
def vacuumed(seeded, admin_dsn):
    vacuum(admin_dsn)


def compare(conn, questions, config):
    """Per question: whether the index walk came back short of exact search, and its recall against exact search,
    counting a tie at the k-th distance as found (the hash embedder gives many equal distances)."""
    out = []
    for q in questions:
        exact = retrieval.vector_ids(conn, EMBED, q, WHEN, K, config=EXACT)
        walked = retrieval.vector_ids(conn, EMBED, q, WHEN, K, config=config)
        dist = {
            str(r["id"]): r["d"]
            for r in conn.execute(
                "SELECT id, embedding <=> %s::vector AS d FROM app.chunks WHERE id = ANY(%s::uuid[])",
                (to_pgvector(EMBED.query(q)), exact + walked),
            )
        }
        kth = max(dist[i] for i in exact)
        out.append((len(walked) < len(exact), sum(dist[i] <= kth + 1e-9 for i in walked) / len(exact)))
    return out


def test_the_hnsw_configuration_walks_the_index(db, users):
    with db.as_user(users["sam"]) as conn, retrieval._index_scan(conn, HNSW):
        plan = "\n".join(
            r["QUERY PLAN"]
            for r in conn.execute(
                "EXPLAIN " + retrieval.vector_sql("hnsw"),
                {"as_of": WHEN, "q": to_pgvector(EMBED.query("cap")), "limit": K, "case_id": None, "kinds": None},
            )
        )
    assert "chunks_embedding_hnsw" in plan


@pytest.mark.parametrize("handle", ["sam", "priya"])  # an officer who reads little, a manager who reads more
def test_with_the_iterative_scan_every_user_gets_k_results_matching_exact_search(db, seeded, users, handle):
    with db.as_user(users[handle]) as conn:
        results = compare(conn, [q["question"] for q in seeded["questions"]], HNSW)
    assert not any(short for short, _ in results)
    assert sum(recall for _, recall in results) / len(results) >= 0.99


def test_control_without_the_iterative_scan_a_user_who_reads_little_gets_fewer_than_k(db, seeded, users):
    plain = replace(HNSW, name="hnsw_no_iterative", iterative_scan="off")
    questions = [q["question"] for q in seeded["questions"]]
    with db.as_user(users["sam"]) as conn:
        assert any(short for short, _ in compare(conn, questions, plain))


def test_the_index_settings_last_for_one_query_only(db, users):
    with db.as_user(users["sam"]) as conn:
        retrieval.vector_ids(conn, EMBED, "cap", WHEN, K, config=HNSW)
        row = conn.execute(
            "SELECT current_setting('enable_seqscan') AS seq, current_setting('enable_sort') AS sort"
        ).fetchone()
    assert row == {"seq": "on", "sort": "on"}


def test_exact_configurations_hash_as_before_the_index_settings_existed():
    # Evaluation rows record these hashes; adding the index settings must not change what they name.
    pinned = {
        "rrf_v1_k60": "49d8e29b93440c06",
        "vector_only": "06d51f71198f15d9",
        "vector_only+bge-reranker-v2-m3": "92ad9b7abaf6d93c",
        "vector_only+split-v1": "aba526bd3744a951",
        "vector_only+bge-reranker-v2-m3+split-v1": "03bc75cc85871aef",
    }
    assert {name: retrieval.RETRIEVAL_CONFIGS[name].sha256 for name in pinned} == pinned
    assert replace(HNSW, ef_search=80).sha256 != HNSW.sha256


def test_churn_without_vacuum_exhausts_the_iterative_scan(db, seeded, users, admin_dsn):
    """Deleting and re-inserting every chunk leaves a dead index entry per row each time. Before VACUUM, the walk
    spends its budget on them and an officer gets fewer than k results again, even with the iterative scan; VACUUM
    restores it."""
    questions = [q["question"] for q in seeded["questions"]]
    columns = "id, document_id, ord, text, embedding, embed_model"
    # Autovacuum could clean the table during the churn and remove the very dead entries this test needs, so it is
    # off for this table while the test runs, and on again afterwards however the test ends.
    with psycopg.connect(admin_dsn, autocommit=True) as admin:
        admin.execute("ALTER TABLE app.chunks SET (autovacuum_enabled = false)")
    try:
        with psycopg.connect(admin_dsn, autocommit=True) as admin:
            admin.execute(f"CREATE TEMP TABLE kept AS SELECT {columns} FROM app.chunks")  # noqa: S608 - constant
            for _ in range(150):  # what re-seeding does: delete every chunk and insert it again
                with admin.transaction():
                    admin.execute("DELETE FROM app.chunks")
                    admin.execute(f"INSERT INTO app.chunks ({columns}) SELECT {columns} FROM kept")  # noqa: S608
        with db.as_user(users["sam"]) as conn:
            assert any(short for short, _ in compare(conn, questions, HNSW))
    finally:
        with psycopg.connect(admin_dsn, autocommit=True) as admin:
            admin.execute("ALTER TABLE app.chunks RESET (autovacuum_enabled)")
        vacuum(admin_dsn)
    with db.as_user(users["sam"]) as conn:
        assert not any(short for short, _ in compare(conn, questions, HNSW))


def test_the_index_study_reports_shortfall_and_recall_against_exact_search(seeded):
    from casewarden import evals
    from casewarden.config import REPO

    text = evals.index_study(REPO / "corpus" / "out" / "world.json", "hash")
    rows = {line.split(" | ")[0].strip("| "): line for line in text.splitlines() if line.startswith("| vector_only")}
    assert "Planner's own choice for exact-ordered search: not the HNSW index." in text
    assert "| 0% [" in rows["vector_only+hnsw"]  # the iterative scan never comes back short
    assert "| 0% [" not in rows["vector_only+hnsw, no iterative scan"]
