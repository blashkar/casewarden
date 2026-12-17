"""A local HTTP stand-in for the subset of the Ollama API casewarden uses, for tests only.

It serves `GET /api/tags`, `POST /api/embed` and `POST /api/chat` (streamed as NDJSON, as the client asks), and
answers deterministically: embeddings are the hash embedder's vectors, so they share a space with a database
seeded with `hash`; structured outputs and tool calls come from the fake model's logic, applied to the request the
real client sent. It measures nothing about model quality. What it lets a test check is the client side: request
shapes, streaming, structured output and tool calls, timeouts, and how failures are mapped.

Model names choose a behaviour: `stub-chat` and `nomic-embed-text` work; `stub-malformed` answers with text that is not
the requested JSON; `stub-slow` waits longer than a short client timeout; any other name is not installed (404).
"""

from __future__ import annotations

import json
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

from langchain_core.messages import AIMessage, BaseMessage, HumanMessage, SystemMessage, ToolMessage

from casewarden.embed import HashEmbedder
from casewarden.models import FACTS_SYSTEM, LETTER_SYSTEM, ComplaintFacts, FakeModel
from casewarden.rewrite import REWRITE_SYSTEM

CHAT, MALFORMED, SLOW = "stub-chat", "stub-malformed", "stub-slow"
# The embedding model the shipped retrieval configuration is chosen for, so the service takes its real path.
EMBED = "nomic-embed-text"
INSTALLED = (CHAT, EMBED, MALFORMED, SLOW)
SLOW_SECONDS = 2.0


class _Items:
    """The fake model reads context through `as_list()`; the request carries the list itself."""

    def __init__(self, items: list[dict[str, str]]):
        self.items = items

    def as_list(self) -> list[dict[str, str]]:
        return self.items


def _structured(system: str, user: dict[str, Any]) -> dict[str, Any]:
    fake = FakeModel()
    if system == FACTS_SYSTEM:
        return fake.extract_facts(user["complaint"]).model_dump(mode="json")
    if system == LETTER_SYSTEM:
        facts = ComplaintFacts(complaint_type=user["complaint_type"], event_date=None)  # only the type is read
        return fake.plan_letter(facts, _Items(user["context"])).model_dump(mode="json")  # type: ignore[arg-type]
    if system == REWRITE_SYSTEM:
        return fake.rewrite(user["question"]).model_dump(mode="json")
    return fake._answer(user["question"], user["context"]).model_dump(mode="json")


def _agent(messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The fake agent's next tool calls, in the shape Ollama returns them."""
    lc: list[BaseMessage] = []
    for m in messages:
        if m["role"] == "user":
            lc.append(HumanMessage(m["content"]))
        elif m["role"] == "tool":
            lc.append(ToolMessage(m["content"], tool_call_id="stub"))
        elif m["role"] == "system":
            lc.append(SystemMessage(m["content"]))
        else:
            lc.append(AIMessage(m.get("content", "")))
    step = FakeModel().agent_step(lc)
    return [{"function": {"name": c["name"], "arguments": c["args"]}} for c in step.tool_calls]


@dataclass
class Stub:
    url: str
    requests: list[dict[str, Any]] = field(default_factory=list)

    def calls(self, path: str) -> list[dict[str, Any]]:
        return [r["body"] for r in self.requests if r["path"] == path]


def _handler(stub: Stub) -> type[BaseHTTPRequestHandler]:
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_: object) -> None:  # quiet
            pass

        def _json(self, status: int, body: dict[str, Any]) -> None:
            data = json.dumps(body).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def do_GET(self) -> None:  # noqa: N802 - the standard library's name
            stub.requests.append({"path": self.path, "body": None})
            if self.path == "/api/tags":
                models = [{"name": f"{m}:latest", "model": f"{m}:latest", "digest": f"sha256:{m}"} for m in INSTALLED]
                self._json(200, {"models": models})
            else:
                self._json(404, {"error": "not found"})

        def do_POST(self) -> None:  # noqa: N802
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            stub.requests.append({"path": self.path, "body": body})
            model = str(body.get("model", "")).removesuffix(":latest")
            if model not in INSTALLED:
                self._json(404, {"error": f"model '{model}' not found"})
            elif self.path == "/api/embed":
                vectors = HashEmbedder().documents(list(body["input"]))
                self._json(200, {"model": model, "embeddings": vectors.tolist()})
            elif self.path == "/api/chat":
                self._chat(model, body)
            else:
                self._json(404, {"error": "not found"})

        def _chat(self, model: str, body: dict[str, Any]) -> None:
            if model == SLOW:
                time.sleep(SLOW_SECONDS)
            messages = body["messages"]
            message: dict[str, Any] = {"role": "assistant", "content": ""}
            if body.get("tools"):
                message["tool_calls"] = _agent(messages)
            elif model == MALFORMED:
                message["content"] = "Sure! Here is the answer you asked for."
            else:
                system = next((m["content"] for m in messages if m["role"] == "system"), "")
                user = json.loads(next(m["content"] for m in messages if m["role"] == "user"))
                message["content"] = json.dumps(_structured(system, user))
            chunks = [
                {"model": model, "created_at": "2026-01-01T00:00:00Z", "message": message, "done": False},
                {
                    "model": model,
                    "created_at": "2026-01-01T00:00:00Z",
                    "message": {"role": "assistant", "content": ""},
                    "done": True,
                    "done_reason": "stop",
                    "prompt_eval_count": 1,
                    "eval_count": 1,
                },
            ]
            data = "".join(json.dumps(c) + "\n" for c in chunks).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/x-ndjson")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

    return Handler


@contextmanager
def running() -> Iterator[Stub]:
    """The stub on a free local port, for the length of the block."""
    stub = Stub(url="")
    server = ThreadingHTTPServer(("127.0.0.1", 0), _handler(stub))
    stub.url = f"http://127.0.0.1:{server.server_address[1]}"
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield stub
    finally:
        server.shutdown()
        server.server_close()
