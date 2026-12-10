"""Named retrieval configurations: weighted fusion, the per-embedder choice the app ships, and the README claim
about it. No database."""

from __future__ import annotations

import pytest

from casewarden import evals, retrieval
from casewarden.config import REPO
from casewarden.embed import make_embedder


def test_weighted_rrf_lets_the_heavier_ranking_win_a_disagreement():
    a, b = ["x", "y"], ["y", "x"]
    assert retrieval.rrf([a, b], k=60) == ["x", "y"]  # an exact tie, broken by id
    assert retrieval.rrf([a, b], k=60, weights=[3.0, 1.0])[0] == "x"
    assert retrieval.rrf([a, b], k=60, weights=[1.0, 3.0])[0] == "y"
    with pytest.raises(ValueError):
        retrieval.rrf([a, b], weights=[1.0])


def test_a_config_hash_changes_with_any_field():
    base = retrieval.BASELINE
    assert base.sha256 == retrieval.RetrievalConfig("rrf_v1_k60").sha256
    for changed in (
        retrieval.RetrievalConfig(base.name, fanout=21),
        retrieval.RetrievalConfig(base.name, vector_weight=2.0),
        retrieval.RetrievalConfig(base.name, fulltext_weight=0.5),
        retrieval.RetrievalConfig(base.name, rrf_k=10),
    ):
        assert changed.sha256 != base.sha256


@pytest.mark.parametrize("spec", ["hash", "ollama:nomic-embed-text"])
def test_every_embedder_the_app_can_build_has_a_shipped_config_without_a_reranker(spec):
    embedder = make_embedder(spec)
    config = retrieval.shipped(embedder.name)
    assert retrieval.RETRIEVAL_CONFIGS[config.name] is config
    assert config.rerank is None  # the Docker stack has no reranker


def test_shipped_names_only_known_configs_and_refuses_an_unmeasured_combination():
    assert set(retrieval.SHIPPED.values()) <= set(retrieval.RETRIEVAL_CONFIGS)
    for (_, reranker), name in retrieval.SHIPPED.items():
        assert retrieval.RETRIEVAL_CONFIGS[name].rerank == reranker
    with pytest.raises(KeyError, match="no retrieval configuration"):
        retrieval.shipped("ollama:some-other-embedder")
    with pytest.raises(KeyError, match="no retrieval configuration"):
        retrieval.shipped("hash-v1", "bge-reranker-v2-m3")


def test_the_readme_names_the_configs_the_app_ships():
    """The README's shipped-configuration table is built from retrieval.SHIPPED, row for row, so changing the shipped
    choice without updating the README fails here, and so does a README row the app does not ship."""
    expected = [
        f"| `{embedder}` | " + (f"`{reranker}`" if reranker else "none") + f" | `{name}` |"
        for (embedder, reranker), name in sorted(retrieval.SHIPPED.items(), key=lambda kv: (kv[0][0], kv[0][1] or ""))
    ]
    readme = (REPO / "README.md").read_text()
    block = readme.partition("<!-- shipped: retrieval.SHIPPED -->\n")[2].split("\n\n")[0].splitlines()
    assert block[:2] == ["| Embedder | Reranker | Configuration |", "|---|---|---|"]
    assert block[2:] == expected
    budget = f"the best measured within {evals.LATENCY_BUDGET:g} times the time of vector search"
    assert budget in " ".join(readme.split())
