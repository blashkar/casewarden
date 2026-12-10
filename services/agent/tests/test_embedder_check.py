"""A process refuses to search vectors made by a different embedding model, instead of returning chunks ranked at
random and answers that degrade without an error."""

from __future__ import annotations

import pytest

from casewarden import evals
from casewarden.config import REPO
from casewarden.embed import EmbedderMismatch, check_embedder


def test_a_matching_or_empty_database_passes():
    check_embedder({"hash-v1"}, "hash-v1")
    check_embedder(set(), "hash-v1")


def test_a_database_embedded_by_another_model_is_refused_with_both_names():
    with pytest.raises(EmbedderMismatch, match=r"embedded with hash-v1.*configured for ollama:nomic-embed-text"):
        check_embedder({"hash-v1"}, "ollama:nomic-embed-text")
    with pytest.raises(EmbedderMismatch):  # a half-reseeded database is a mismatch too
        check_embedder({"hash-v1", "ollama:nomic-embed-text"}, "ollama:nomic-embed-text")


@pytest.mark.db
def test_the_app_role_reads_the_model_names_without_a_user(db, admin):
    # Names only: one text column, the model name; no chunk text, ids or documents, so no identity is needed.
    assert db.embed_models() == {"hash-v1"}
    columns = admin.execute(
        "SELECT pg_get_function_result(p.oid) AS r FROM pg_proc p JOIN pg_namespace n ON n.oid = p.pronamespace "
        "WHERE n.nspname = 'app' AND p.proname = 'embed_models'"
    ).fetchone()
    assert columns["r"] == "SETOF text"


@pytest.mark.db
def test_the_service_refuses_to_start_against_another_embedders_vectors(seeded, monkeypatch):
    from casewarden import api

    monkeypatch.setenv("CW_EMBEDDER", "ollama:nomic-embed-text")
    with pytest.raises(EmbedderMismatch, match="re-seed with this embedder"):
        api.build_service()


@pytest.mark.db
def test_an_eval_run_with_another_embedder_stops_before_any_question(seeded, monkeypatch, tmp_path):
    monkeypatch.setattr(evals, "RUNS", tmp_path)
    with pytest.raises(EmbedderMismatch):
        # Refused before the first query, so no embedding server is contacted.
        evals.run("fake", "ollama:nomic-embed-text", ("rls",), 1, 0, world_path=REPO / "corpus" / "out" / "world.json")
