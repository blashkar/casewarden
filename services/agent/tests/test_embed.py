"""The Ollama embedder, with the network replaced: request-time calls get a short timeout, and cached document
vectors are keyed by the installed model's digest, so a re-pulled model is never served stale vectors."""

from __future__ import annotations

import json

import httpx
import numpy as np

from casewarden.embed import DIM, OllamaEmbedder


class FakeOllama:
    def __init__(self, digest: str):
        self.digest = digest
        self.embed_calls = 0
        self.timeouts: list[float | None] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/tags":
            return httpx.Response(200, json={"models": [{"name": "nomic-embed-text:latest", "digest": self.digest}]})
        self.embed_calls += 1
        self.timeouts.append(request.extensions["timeout"]["read"])
        n = len(json.loads(request.content)["input"])
        return httpx.Response(200, json={"embeddings": np.ones((n, DIM)).tolist()})


def embedder(fake: FakeOllama, cache=None) -> OllamaEmbedder:
    return OllamaEmbedder("nomic-embed-text", "http://ollama.test", cache, transport=httpx.MockTransport(fake))


def test_a_query_inside_a_request_gets_a_short_timeout_and_the_corpus_a_long_one():
    fake = FakeOllama("sha256:a")
    e = embedder(fake)
    e.query("what is the cap?")
    e.documents(["a paragraph"])
    assert fake.timeouts == [OllamaEmbedder.QUERY_TIMEOUT, OllamaEmbedder.DOCUMENTS_TIMEOUT]


def test_cached_vectors_are_reused_only_for_the_same_model_digest(tmp_path):
    first = FakeOllama("sha256:a")
    embedder(first, tmp_path).documents(["a paragraph"])
    embedder(first, tmp_path).documents(["a paragraph"])
    assert first.embed_calls == 1  # the second call is served from the cache

    repulled = FakeOllama("sha256:b")  # same tag, different weights
    embedder(repulled, tmp_path).documents(["a paragraph"])
    assert repulled.embed_calls == 1
