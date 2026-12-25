"""meteorjson, a fork of orjson 3.13.0, is in the image only as a dependency of libraries (LangSmith, the LangGraph
SDK and store) whose meteorjson code paths casewarden does not use; SECURITY.md records why the advisories against
it therefore do not apply. These tests show it: every meteorjson entry point is recorded, wherever it is bound, and
every flow casewarden serves leaves the record empty. A positive control turns LangSmith tracing on, the path
SECURITY.md names as the one that would reach it, and the same flows then leave calls in the record."""

from __future__ import annotations

import sys
import threading
from collections.abc import Callable, Iterator
from typing import Any

import pytest
from agent_keys import VERIFY
from fastapi.testclient import TestClient
from test_api import auth
from test_api import test_the_complaint_flow_over_http as complaint_flow
from test_mcp import call_as

from casewarden.api import create_app
from casewarden.checkpoints import postgres_checkpointer
from casewarden.config import settings
from casewarden.embed import HashEmbedder
from casewarden.mcp_server import build
from casewarden.models import FakeModel
from casewarden.service import Service

pytestmark = pytest.mark.db
Call = tuple[str, str]  # entry point, thread


@pytest.fixture()
def meteorjson_calls(monkeypatch) -> list[Call]:
    """Every call of a meteorjson function, by name and thread, through its module and any name bound to one
    elsewhere (the libraries import it as `orjson`). The real function still runs, so a library goes on exactly as
    it would; a call it swallows is recorded all the same."""
    import meteorjson

    calls: list[Call] = []

    def recorded(name: str, fn: Callable[..., Any]) -> Callable[..., Any]:
        def call(*args: Any, **kwargs: Any) -> Any:
            calls.append((name, threading.current_thread().name))
            return fn(*args, **kwargs)

        return call

    # By identity, whatever a module calls it; classes (its errors, Fragment) are not entry points.
    wrappers = {
        id(v): recorded(name, v) for name, v in vars(meteorjson).items() if callable(v) and not isinstance(v, type)
    }
    for module in list(sys.modules.values()):
        for name, value in list(getattr(module, "__dict__", {}).items()):
            if id(value) in wrappers:
                monkeypatch.setattr(module, name, wrappers[id(value)])
    return calls


def reset_langsmith() -> None:
    """Forget LangSmith's cached environment lookups, settings and client, so the next run reads tracing afresh."""
    for name, module in list(sys.modules.items()):
        if name.startswith(("langsmith", "langchain_core.tracers")):
            for value in list(getattr(module, "__dict__", {}).values()):
                if callable(getattr(value, "cache_clear", None)):
                    value.cache_clear()
    import langsmith.run_trees as rt

    client, rt._CLIENT = rt._CLIENT, None
    if client is not None:
        flushed = threading.Thread(target=client.flush, daemon=True)  # bounded: the endpoint refuses
        flushed.start()
        flushed.join(30)


@pytest.fixture()
def langsmith_tracing() -> Iterator[None]:
    """LangSmith tracing on, against a local endpoint that refuses connections, for one test only."""
    with pytest.MonkeyPatch.context() as mp:
        for key, value in {
            "LANGSMITH_TRACING": "true",
            "LANGCHAIN_TRACING_V2": "true",
            "LANGSMITH_ENDPOINT": "http://127.0.0.1:9",
            "LANGSMITH_API_KEY": "test-key-not-a-secret",
        }.items():
            mp.setenv(key, value)
        reset_langsmith()
        yield
        reset_langsmith()  # flushes what tracing queued, while its settings still hold
    reset_langsmith()  # and again once they are gone, so no later test traces


def drive_every_flow(db, users, admin, seeded) -> None:
    """The complaint flow and a pipeline and an agent question over the API, and both MCP tools."""
    service = Service(db, FakeModel(), HashEmbedder(), postgres_checkpointer(settings().dsn("cw_checkpoint")))
    client = TestClient(create_app(service, VERIFY))
    complaint_flow(client, users, admin)
    q = seeded["questions"][0]
    for mode in ("pipeline", "agent"):
        body = {"question": q["question"], "as_of": q["as_of"], "mode": mode}
        assert client.post("/questions", json=body, headers=auth(users["sam"])).status_code == 200
    server = build(service, VERIFY)
    call_as(server, users["sam"], "search_policies", {"query": "overdraft fee", "as_of": "2026-05-01"})
    call_as(server, users["sam"], "ask_policy_question", {"question": q["question"], "as_of": q["as_of"]})


def test_no_flow_reaches_meteorjson(meteorjson_calls, db, fresh, users, admin, seeded):
    reset_langsmith()  # as configured: tracing off
    drive_every_flow(db, users, admin, seeded)
    assert meteorjson_calls == []


def test_control_with_tracing_on_the_same_flows_reach_meteorjson(
    langsmith_tracing, meteorjson_calls, db, fresh, users, admin, seeded
):
    drive_every_flow(db, users, admin, seeded)
    reset_langsmith()  # waits for LangSmith's background work before the record is read
    assert meteorjson_calls, "the guard saw no call with tracing on, so it could not show their absence"


def test_orjson_is_not_installed():
    """Every library that needs this JSON codec uses meteorjson; a dependency that requires orjson fails here."""
    import importlib.util

    assert importlib.util.find_spec("orjson") is None


@pytest.fixture()
def a_module_binding_meteorjson_under_another_name(monkeypatch):
    """Bound before the guard is set up, as a library binds it when it is imported."""
    import types

    import meteorjson

    module = types.ModuleType("casewarden_test_alias")
    module._encode = meteorjson.dumps  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, module.__name__, module)
    return module


def test_the_guard_records_a_function_bound_under_another_name(
    a_module_binding_meteorjson_under_another_name, meteorjson_calls
):
    assert a_module_binding_meteorjson_under_another_name._encode({"a": 1}) == b'{"a":1}'  # the real function ran
    assert meteorjson_calls == [("dumps", threading.current_thread().name)]
