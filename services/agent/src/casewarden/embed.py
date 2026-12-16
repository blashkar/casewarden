"""Text embeddings.

- `hash`: a deterministic bag-of-words hashing embedder. No model, no network; used by tests and CI. It ranks
  by shared words, which is enough to test plumbing and permissions, not quality.
- `ollama:<model>` (e.g. `ollama:nomic-embed-text`): a local model through Ollama. Document vectors are cached
  on disk by model and text, so the corpus is embedded once.
"""

from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path
from typing import Protocol

import httpx
import numpy as np

DIM = 768
_WORD = re.compile(r"[a-z0-9$]+(?:[.,][0-9]+)*")


class Embedder(Protocol):
    name: str

    def documents(self, texts: list[str]) -> np.ndarray: ...
    def query(self, text: str) -> np.ndarray: ...


def _normalise(m: np.ndarray) -> np.ndarray:
    norms = np.linalg.norm(m, axis=-1, keepdims=True)
    return m / np.where(norms == 0, 1, norms)


class HashEmbedder:
    name = "hash-v1"

    def _one(self, text: str) -> np.ndarray:
        v = np.zeros(DIM)
        for word in _WORD.findall(text.lower()):
            h = int.from_bytes(hashlib.blake2b(word.encode(), digest_size=8).digest(), "big")
            v[h % DIM] += 1.0 if (h >> 32) & 1 else -1.0
        return v

    def documents(self, texts: list[str]) -> np.ndarray:
        return _normalise(np.array([self._one(t) for t in texts]))

    def query(self, text: str) -> np.ndarray:
        return _normalise(self._one(text))


class OllamaEmbedder:
    # The prefixes nomic-embed-text was trained with.
    PREFIXES = {"nomic": ("search_query: ", "search_document: ")}
    # Embedding the corpus is a batch job; embedding one question happens inside a user's request.
    DOCUMENTS_TIMEOUT = 600.0
    QUERY_TIMEOUT = 30.0

    def __init__(self, model: str, url: str, cache: Path | None = None, transport: httpx.BaseTransport | None = None):
        self.model = model
        self.name = f"ollama:{model}"
        self.url = url.rstrip("/")
        self.cache = cache
        self.transport = transport  # tests replace the network here
        self.query_prefix, self.doc_prefix = next((p for k, p in self.PREFIXES.items() if k in model), ("", ""))
        if cache:
            cache.mkdir(parents=True, exist_ok=True)

    def _client(self, timeout: float) -> httpx.Client:
        return httpx.Client(timeout=timeout, transport=self.transport)

    def _embed(self, texts: list[str], timeout: float) -> np.ndarray:
        if not texts:
            return np.empty((0, DIM))
        out: list[list[float]] = []
        with self._client(timeout) as client:
            for i in range(0, len(texts), 32):
                r = client.post(f"{self.url}/api/embed", json={"model": self.model, "input": texts[i : i + 32]})
                r.raise_for_status()
                out.extend(r.json()["embeddings"])
        m = np.array(out)
        if m.shape[1] != DIM:
            raise ValueError(f"{self.model} gives {m.shape[1]} dimensions; the schema expects {DIM}")
        return _normalise(m)

    def digest(self) -> str:
        """The installed model's content digest. A tag such as `nomic-embed-text` can be re-pulled as different
        weights under the same name, so cached vectors are keyed by the digest, not the name alone."""
        with self._client(30.0) as client:
            r = client.get(f"{self.url}/api/tags")
            r.raise_for_status()
            models = r.json()["models"]
        wanted = {self.model, f"{self.model}:latest"}
        for m in models:
            if m["name"] in wanted or m.get("model") in wanted:
                return str(m["digest"])
        raise ValueError(f"{self.model} is not installed in Ollama; run `ollama pull {self.model}`")

    def documents(self, texts: list[str]) -> np.ndarray:
        path = None
        if self.cache:
            key = json.dumps([self.name, self.digest(), self.doc_prefix, texts])
            path = self.cache / f"{hashlib.sha256(key.encode()).hexdigest()[:32]}.npy"
            if path.exists():
                return np.load(path)
        vectors = self._embed([self.doc_prefix + t for t in texts], self.DOCUMENTS_TIMEOUT)
        if path:
            np.save(path, vectors)
        return vectors

    def query(self, text: str) -> np.ndarray:
        return self._embed([self.query_prefix + text], self.QUERY_TIMEOUT)[0]


def make_embedder(spec: str, ollama_url: str = "http://localhost:11434", cache: Path | None = None) -> Embedder:
    if spec == "hash":
        return HashEmbedder()
    if spec.startswith("ollama:"):
        return OllamaEmbedder(spec.removeprefix("ollama:"), ollama_url, cache)
    raise ValueError(f"unknown embedder {spec!r}; use hash or ollama:<model>")


def to_pgvector(v: np.ndarray) -> str:
    return "[" + ",".join(f"{x:.6f}" for x in v) + "]"


class EmbedderMismatch(RuntimeError):
    """The database's vectors were made by another embedding model than the one this process searches with."""


def check_embedder(stored: set[str], embedder_name: str) -> None:
    """Refuse to search vectors made by a different model: the query would be compared with vectors in another
    space, rank chunks at random, and degrade every answer without an error. An empty database passes."""
    other = stored - {embedder_name}
    if other:
        raise EmbedderMismatch(
            f"the database's chunks were embedded with {', '.join(sorted(stored))}, but this process is configured "
            f"for {embedder_name}; set CW_EMBEDDER to match, or re-seed with this embedder (make reset, or "
            "make eval-db EVAL_EMBEDDER=... for an evaluation database)"
        )
