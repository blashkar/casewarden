"""The workflow compiler refuses workflows that could skip a check (I8), and compiles the shipped ones."""

from __future__ import annotations

import copy

import pytest

from casewarden.graphs.compiler import WorkflowError, compile_workflow, load, validate


@pytest.mark.parametrize("name", ["complaint", "policy_qa", "policy_qa_agent"])
def test_shipped_workflows_compile(name):
    compile_workflow(load(name)).compile()


def complaint():
    return copy.deepcopy(load("complaint"))


def without(wf, node):
    wf["nodes"].pop(node)
    wf["chain"].remove(node)
    return wf


@pytest.mark.parametrize(
    "mutate, message",
    [
        (lambda w: without(w, "verify"), "verify_citations"),
        (lambda w: without(w, "approve"), "human approve"),
        (
            lambda w: without(w, "draft") | {"nodes": {**w["nodes"], "verify": {"type": "verify_citations"}}},
            "model_cited",
        ),
        (lambda w: w["chain"].insert(0, w["chain"].pop()), "last node"),
        (
            lambda w: w.update(chain=[c for c in w["chain"] if c != "verify"][:5] + ["verify"] + ["enqueue"]),
            "then a human",
        ),
        (lambda w: w["nodes"].update(extra={"type": "shell"}) or w["chain"].insert(1, "extra"), "unknown node type"),
        (lambda w: w["nodes"]["retrieve"].update(purpose="everything"), "unknown purpose"),
        (lambda w: w["nodes"]["retrieve"].update(as_of="model_guess"), "as_of"),
        (lambda w: w["nodes"]["approve"].update(skip_if="model says ok"), "unknown fields"),
        (lambda w: w["nodes"]["verify"].update(retry_to="enqueue"), "earlier node"),
        (lambda w: w["nodes"]["verify"].update(retry_to="retrieve"), "model node"),
        (lambda w: without(w, "retrieve"), "model_cited needs a retrieve"),
        (lambda w: w["nodes"]["retrieve"].update(as_of="question"), "model_cited needs a retrieve"),
        (lambda w: w["chain"].append("classify"), "twice"),
        (lambda w: w["chain"].remove("classify"), "exactly once"),
        (lambda w: w.update(goto="enqueue"), "exactly name, nodes and chain"),
        (
            lambda w: w["nodes"].update(needs_human={"type": "model_answer"}) or w["chain"].insert(0, "needs_human"),
            "reserved",
        ),
    ],
)
def test_unsafe_workflows_are_refused(mutate, message):
    wf = complaint()
    result = mutate(wf)
    wf = result if isinstance(result, dict) and "chain" in result else wf
    with pytest.raises(WorkflowError, match=message):
        validate(wf)
