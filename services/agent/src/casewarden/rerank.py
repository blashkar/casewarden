"""Second-stage reranking: a cross-encoder re-scores the first stage's top candidates against the question.

The permission boundary comes first. A reranker is only ever given chunks already read under the asker's
row-level security (retrieval.search reads them on the asker's connection), so it cannot see, score or reveal a
document the asker may not read; tests/test_rerank.py checks this with a spy and a control.

The model is pinned: name, revision and the SHA-256 of every file it loads (weights, tokenizer, config). It loads
offline from the local Hugging Face cache and never downloads; missing, different or unexpected files are an error,
and remote code is never trusted, compute kernels from the Hub included. It needs the optional `rerank` dependency
group (`uv sync --group rerank`), which the Docker images and CI do not install: they use `StubReranker`, a
deterministic word-overlap scorer that exercises the same code path.
"""

from __future__ import annotations

import hashlib
import os
import re
from dataclasses import dataclass
from functools import cache
from pathlib import Path
from typing import Protocol

_WORD = re.compile(r"[a-z0-9]+")


class Reranker(Protocol):
    name: str

    def score(self, query: str, texts: list[str]) -> list[float]: ...


class StubReranker:
    """Deterministic: the share of the question's words that appear in the text. For CI and tests."""

    name = "stub-overlap-v1"

    def score(self, query: str, texts: list[str]) -> list[float]:
        words = set(_WORD.findall(query.lower()))
        return [len(words & set(_WORD.findall(t.lower()))) / (len(words) or 1) for t in texts]


@dataclass(frozen=True)
class PinnedModel:
    repo: str
    revision: str
    files: dict[str, str]  # every file the model loads, with its SHA-256
    licence: str
    docs: tuple[str, ...] = ()  # files that may be in the snapshot but are never loaded (glob patterns)


# Public SHA-256 checksums of the model's files, from the pinned revision. The secret scanner reads a name that
# contains "token" followed by a long hex string as a credential, so those lines carry `gitleaks:allow`.
_BGE_RERANKER_V2_M3_FILES = {
    "config.json": "13dcd6c31d9fec9d1d8e158702072f62d7fa7d312a64b9fe057bec9a08cfe41a",
    "model.safetensors": "d9e3e081faff1eefb84019509b2f5558fd74c1a05a2c7db22f74174fcedb5286",
    "sentencepiece.bpe.model": "cfc8146abe2a0488e9e2a0c56de7952f7c11ab059eca145a0a727afce0db2865",
    "special_tokens_map.json": "8c785abebea9ae3257b61681b4e6fd8365ceafde980c21970d001e834cf10835",  # gitleaks:allow
    "tokenizer_config.json": "7e4c1cc848840aeccdd763458c18dd525eb0f795c992e00ebe9c28554e7db2d4",  # gitleaks:allow
    "tokenizer.json": "69564b696052886ed0ac63fa393e928384e0f8caada38c1f4864a9bfbf379c15",  # gitleaks:allow
}
MODELS = {
    "bge-reranker-v2-m3": PinnedModel(
        "BAAI/bge-reranker-v2-m3",
        "953dc6f6f85a1b2dbfca4c34a2796e7dde08d41e",
        _BGE_RERANKER_V2_M3_FILES,
        "Apache-2.0",
        ("README.md", ".gitattributes", "assets/*.png"),
    ),
}
MISSING = (
    "the reranker needs the optional 'rerank' dependency group: `uv --directory services/agent sync --group rerank`"
)


def snapshot(model: PinnedModel, hub: Path | None = None) -> Path:
    """The pinned snapshot in the local Hugging Face cache; an error if it is not there."""
    hub = hub or Path(os.environ.get("HF_HUB_CACHE") or Path.home() / ".cache" / "huggingface" / "hub")
    path = hub / f"models--{model.repo.replace('/', '--')}" / "snapshots" / model.revision
    if not (path / "model.safetensors").is_file():
        raise FileNotFoundError(f"{model.repo} at revision {model.revision} is not in the local Hugging Face cache")
    return path


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as f:
        for block in iter(lambda: f.read(1 << 24), b""):
            digest.update(block)
    return digest.hexdigest()


def verify(path: Path, model: PinnedModel) -> None:
    """Every pinned file is present with its pinned SHA-256, and the snapshot holds nothing else but the listed
    documentation: a tokenizer or config file changes behaviour as much as the weights do, and an unexpected file
    (custom code, say) is refused rather than ignored."""
    for name, expected in model.files.items():
        if not (path / name).is_file() or _sha256(path / name) != expected:
            raise ValueError(f"{model.repo}: {name} is missing or does not match its pinned SHA-256")
    present = {str(f.relative_to(path)) for f in path.rglob("*") if f.is_file()}
    extra = {f for f in present - set(model.files) if not any(Path(f).match(d) for d in model.docs)}
    if extra:
        raise ValueError(f"{model.repo}: unexpected files in the snapshot: {sorted(extra)}")


class CrossEncoderReranker:
    def __init__(self, key: str):
        model = MODELS[key]
        path = snapshot(model)
        verify(path, model)
        os.environ["HF_HUB_OFFLINE"] = "1"  # never reach the network, even for a config file
        os.environ["USE_HUB_KERNELS"] = "NO"  # transformers would otherwise swap in compiled layers from the Hub
        try:
            import torch
            from sentence_transformers import CrossEncoder
        except ImportError:
            raise SystemExit(MISSING) from None
        device = "mps" if torch.backends.mps.is_available() else "cuda" if torch.cuda.is_available() else "cpu"
        self.model = CrossEncoder(str(path), device=device, trust_remote_code=False, local_files_only=True)
        self.name = f"{key}@{model.revision[:12]}"

    def score(self, query: str, texts: list[str]) -> list[float]:
        if not texts:
            return []
        return [float(s) for s in self.model.predict([(query, t) for t in texts], batch_size=16)]


@cache
def get(key: str) -> Reranker:
    """One loaded reranker per process."""
    if key == "stub":
        return StubReranker()
    return CrossEncoderReranker(key)


def rerank(reranker: Reranker, query: str, ids: list[str], texts: list[str]) -> list[str]:
    """The ids in descending score order; ties keep the first stage's order."""
    scores = reranker.score(query, texts)
    order = sorted(range(len(ids)), key=lambda i: (-scores[i], i))
    return [ids[i] for i in order]
