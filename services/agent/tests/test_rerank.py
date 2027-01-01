"""The second stage: the reranker sees only what the asker may read, keeps every candidate, and loads only the
pinned model from the local cache. The real cross-encoder is never loaded here; CI has no model and no network."""

from __future__ import annotations

import hashlib
import os
import sys
from datetime import date
from types import SimpleNamespace

import pytest

from casewarden import leaks, rerank, retrieval
from casewarden.embed import HashEmbedder

EMBED = HashEmbedder()
STUB = retrieval.RetrievalConfig("rrf_v1_k60+stub", rerank="stub")


class Spy:
    """A reranker that records every text it is shown and scores like the stub."""

    name = "spy"

    def __init__(self) -> None:
        self.seen: list[str] = []

    def score(self, query: str, texts: list[str]) -> list[float]:
        self.seen += texts
        return rerank.StubReranker().score(query, texts)


@pytest.fixture()
def spy(monkeypatch) -> Spy:
    s = Spy()
    monkeypatch.setattr(rerank, "get", lambda key: s)
    return s


def fraud_query(world) -> str:
    fraud = next(d for d in world["documents"] if d["kind"] == "fraud_file")
    return fraud["text"][:200]


@pytest.mark.db
def test_the_reranker_sees_only_what_the_asker_may_read(db, seeded, users, spy):
    with db.as_user(users["sam"]) as conn:  # an officer: no fraud files
        hits = retrieval.search(conn, EMBED, fraud_query(seeded), date(2026, 12, 1), config=STUB)
    assert hits and spy.seen
    assert not leaks.find(seeded, "sam", "reranker", spy.seen)


@pytest.mark.db
def test_control_the_same_check_catches_a_reranker_fed_past_rls(admin, seeded, spy):
    """Positive control: rank on the admin connection, which bypasses RLS, and the check above must fire."""
    retrieval.search(admin, EMBED, fraud_query(seeded), date(2026, 12, 1), config=STUB)
    assert leaks.find(seeded, "sam", "reranker", spy.seen)


@pytest.mark.db
def test_reranking_reorders_but_keeps_every_candidate(db, seeded, users):
    question = "How long does a customer have to report an instant transfer scam?"
    with db.as_user(users["sam"]) as conn:
        fused = retrieval.fused_ids(conn, EMBED, question, date(2026, 9, 1), config=retrieval.BASELINE)
        ranked = retrieval.ranked_ids(conn, EMBED, question, date(2026, 9, 1), config=STUB)
    assert sorted(ranked) == sorted(fused)


def test_ties_keep_the_first_stage_order():
    assert rerank.rerank(rerank.StubReranker(), "zzz", ["a", "b", "c"], ["x", "y", "w"]) == ["a", "b", "c"]
    assert rerank.rerank(rerank.StubReranker(), "fee", ["a", "b"], ["no", "the fee"]) == ["b", "a"]


def test_the_reranker_is_part_of_the_config_hash():
    assert STUB.sha256 != retrieval.RetrievalConfig("rrf_v1_k60+stub").sha256


def test_the_pinned_model_must_be_in_the_local_cache(tmp_path):
    with pytest.raises(FileNotFoundError, match="not in the local Hugging Face cache"):
        rerank.snapshot(rerank.MODELS["bge-reranker-v2-m3"], hub=tmp_path)


def pinned_copy(tmp_path):
    """A fake snapshot whose files match a pin built for it, plus a README the pin lists as documentation."""
    files = {"model.safetensors": b"weights", "tokenizer.json": b'{"vocab": 1}', "config.json": b"{}"}
    for name, data in files.items():
        (tmp_path / name).write_bytes(data)
    (tmp_path / "README.md").write_text("docs")
    pin = rerank.PinnedModel(
        "x/y", "0" * 40, {n: hashlib.sha256(d).hexdigest() for n, d in files.items()}, "MIT", ("README.md",)
    )
    return pin


def test_a_snapshot_matching_its_pin_is_accepted(tmp_path):
    rerank.verify(tmp_path, pinned_copy(tmp_path))


def test_a_tampered_tokenizer_is_refused_not_only_tampered_weights(tmp_path):
    pin = pinned_copy(tmp_path)
    (tmp_path / "tokenizer.json").write_bytes(b'{"vocab": 2}')
    with pytest.raises(ValueError, match="tokenizer.json"):
        rerank.verify(tmp_path, pin)


def test_a_missing_pinned_file_is_refused(tmp_path):
    pin = pinned_copy(tmp_path)
    (tmp_path / "config.json").unlink()
    with pytest.raises(ValueError, match="config.json"):
        rerank.verify(tmp_path, pin)


def test_an_unexpected_file_in_the_snapshot_is_refused(tmp_path):
    pin = pinned_copy(tmp_path)
    (tmp_path / "modeling_custom.py").write_text("import os")
    with pytest.raises(ValueError, match="unexpected files"):
        rerank.verify(tmp_path, pin)


def test_the_model_loads_offline_without_remote_code_or_hub_kernels(tmp_path, monkeypatch):
    """What the loader is given, with stand-ins for the optional packages, which CI does not install."""
    loaded = {}

    def cross_encoder(path, **kwargs):
        loaded.update(kwargs, path=path, env={k: os.environ.get(k) for k in ("HF_HUB_OFFLINE", "USE_HUB_KERNELS")})

    off = SimpleNamespace(is_available=lambda: False)
    monkeypatch.setitem(sys.modules, "torch", SimpleNamespace(backends=SimpleNamespace(mps=off), cuda=off))
    monkeypatch.setitem(sys.modules, "sentence_transformers", SimpleNamespace(CrossEncoder=cross_encoder))
    monkeypatch.setenv("HF_HUB_OFFLINE", "0")
    monkeypatch.setenv("USE_HUB_KERNELS", "YES")
    monkeypatch.setitem(rerank.MODELS, "pinned", pinned_copy(tmp_path))
    monkeypatch.setattr(rerank, "snapshot", lambda model: tmp_path)

    rerank.CrossEncoderReranker("pinned")

    assert loaded["path"] == str(tmp_path)
    assert loaded["local_files_only"] is True and loaded["trust_remote_code"] is False
    assert loaded["env"] == {"HF_HUB_OFFLINE": "1", "USE_HUB_KERNELS": "NO"}


def test_every_pinned_model_has_a_revision_checksum_and_licence():
    for model in rerank.MODELS.values():
        assert len(model.revision) == 40 and model.licence
        assert {"model.safetensors", "tokenizer.json", "config.json"} <= set(model.files)
        assert all(len(h) == 64 for h in model.files.values())
