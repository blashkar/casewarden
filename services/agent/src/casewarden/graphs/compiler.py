"""Workflow YAML to a LangGraph StateGraph. See docs/adr/0004-workflow-compiler.md.

A workflow is a chain of nodes from a closed set of types. The compiler refuses unknown types and fields,
unknown or unused nodes, and any workflow where a letter could be queued without passing citation checks and a
human approval first (I8). Routing is fixed by the node types: no model output picks the next step.

    name: complaint
    nodes:
      classify: {type: model_extract}
      confirm_facts: {type: human, kind: confirm_facts}
      retrieve: {type: retrieve, purpose: customer_letter, as_of: confirmed_event_date}
      draft: {type: model_cited}
      verify: {type: verify_citations, retries: 1, retry_to: draft}
      approve: {type: human, kind: approve}
      enqueue: {type: enqueue_letter}
    chain: [classify, confirm_facts, retrieve, draft, verify, approve, enqueue]

Edges: each node goes to the next in `chain`. A `verify_citations` node that fails goes back to `retry_to` while
attempts remain, then to `needs_human`. A `model_cited` node whose own check fails does the same, except when the
confirmed facts changed: then it goes back to the `retrieve` node before it, so the redraft quotes sources found
for the new facts. An `approve` that rejects goes to `needs_human`. The last node ends the run.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import yaml
from langgraph.graph import END, START, StateGraph

from ..telemetry import traced_node
from . import nodes as n

NODE_TYPES: dict[str, tuple[set[str], set[str]]] = {
    # type: (required fields, optional fields)
    "retrieve": ({"purpose", "as_of"}, {"k"}),
    "model_answer": (set(), set()),
    "agent_answer": (set(), {"max_steps"}),
    "verify_citations": (set(), {"retries", "retry_to"}),
    "model_extract": (set(), set()),
    "human": ({"kind"}, set()),
    "model_cited": (set(), set()),
    "enqueue_letter": (set(), set()),
}


class WorkflowError(ValueError):
    pass


def _build(name: str, spec: dict[str, Any]) -> n.Node:
    t = spec["type"]
    if t == "retrieve":
        if spec["purpose"] not in ("internal", "customer_letter"):
            raise WorkflowError(f"{name}: unknown purpose")
        if spec["as_of"] not in ("question", "confirmed_event_date"):
            raise WorkflowError(f"{name}: as_of must be question or confirmed_event_date")
        return n.retrieve(spec["purpose"], spec["as_of"], int(spec.get("k", 6)))
    if t == "model_answer":
        return n.model_answer()
    if t == "agent_answer":
        return n.agent_answer(int(spec.get("max_steps", 6)))
    if t == "verify_citations":
        return n.verify_citations()
    if t == "model_extract":
        return n.model_extract()
    if t == "human":
        if spec["kind"] not in ("confirm_facts", "approve"):
            raise WorkflowError(f"{name}: human kind must be confirm_facts or approve")
        return n.human(spec["kind"])
    if t == "model_cited":
        return n.model_cited()
    return n.enqueue_letter()


def validate(wf: dict[str, Any]) -> None:
    if set(wf) - {"name", "nodes", "chain"} or not {"name", "nodes", "chain"} <= set(wf):
        raise WorkflowError("a workflow has exactly name, nodes and chain")
    nodes, chain = wf["nodes"], wf["chain"]
    if not isinstance(nodes, dict) or not isinstance(chain, list) or not chain:
        raise WorkflowError("nodes is a mapping and chain a non-empty list")
    for name, spec in nodes.items():
        if name in ("needs_human", START, END):
            raise WorkflowError(f"{name}: reserved name")
        t = spec.get("type")
        if t not in NODE_TYPES:
            raise WorkflowError(f"{name}: unknown node type {t!r}")
        required, optional = NODE_TYPES[t]
        fields = set(spec) - {"type"}
        if missing := required - fields:
            raise WorkflowError(f"{name}: missing {sorted(missing)}")
        if extra := fields - required - optional:
            raise WorkflowError(f"{name}: unknown fields {sorted(extra)}")
        if t == "retrieve" and spec["purpose"] not in ("internal", "customer_letter"):
            raise WorkflowError(f"{name}: unknown purpose")
        if t == "retrieve" and spec["as_of"] not in ("question", "confirmed_event_date"):
            raise WorkflowError(f"{name}: as_of must be question or confirmed_event_date")
        if t == "human" and spec["kind"] not in ("confirm_facts", "approve"):
            raise WorkflowError(f"{name}: human kind must be confirm_facts or approve")
    if len(set(chain)) != len(chain):
        raise WorkflowError("a node appears twice in the chain")
    if set(chain) != set(nodes):
        raise WorkflowError("every node is in the chain exactly once, and the chain names only defined nodes")
    for name in chain:
        spec = nodes[name]
        if spec["type"] == "verify_citations" and "retry_to" in spec:
            target = spec["retry_to"]
            if target not in chain or chain.index(target) >= chain.index(name):
                raise WorkflowError(f"{name}: retry_to must name an earlier node")
            if nodes[target]["type"] not in ("model_answer", "agent_answer", "model_cited"):
                raise WorkflowError(f"{name}: retry_to must name a model node")
    # I8: a letter is queued only after a citation check and a human approval, in that order, and only once.
    types = [nodes[x]["type"] for x in chain]
    if "enqueue_letter" in types:
        at = types.index("enqueue_letter")
        if at != len(types) - 1:
            raise WorkflowError("enqueue_letter must be the last node")
        before = chain[:at]
        verifies = [i for i, x in enumerate(before) if nodes[x]["type"] == "verify_citations"]
        approvals = [i for i, x in enumerate(before) if nodes[x]["type"] == "human" and nodes[x]["kind"] == "approve"]
        if not verifies or not approvals or max(verifies) > max(approvals):
            raise WorkflowError("enqueue_letter needs a verify_citations node, then a human approve node, before it")
        drafts = [i for i, x in enumerate(before) if nodes[x]["type"] == "model_cited"]
        if not drafts or max(drafts) > min(verifies):
            raise WorkflowError("a letter workflow drafts with model_cited before verifying")
    # A draft whose facts changed goes back to retrieval (see _after_failed_draft), so one must come before it.
    for i, name in enumerate(chain):
        if nodes[name]["type"] == "model_cited" and not any(
            nodes[x]["type"] == "retrieve" and nodes[x]["as_of"] == "confirmed_event_date" for x in chain[:i]
        ):
            raise WorkflowError(f"{name}: model_cited needs a retrieve as_of confirmed_event_date before it")


def compile_workflow(wf: dict[str, Any]) -> Any:
    validate(wf)
    nodes, chain = wf["nodes"], wf["chain"]
    g: Any = StateGraph(n.RunState, context_schema=n.Ctx)  # LangGraph's generics do not model context types
    for name in chain:
        g.add_node(name, traced_node(name, nodes[name]["type"], _build(name, nodes[name])))
    g.add_node("needs_human", n.finish("needs_human"))
    g.add_edge("needs_human", END)
    g.add_edge(START, chain[0])
    last = chain[-1]
    for i, name in enumerate(chain):
        spec = nodes[name]
        nxt = chain[i + 1] if i + 1 < len(chain) else END
        if spec["type"] == "verify_citations":
            retries, target = int(spec.get("retries", 0)), spec.get("retry_to")

            def route(state: n.RunState, nxt: str = nxt, retries: int = retries, target: str | None = target) -> str:
                if state.get("verify_result") == "ok":
                    return nxt
                if target and state.get("attempt", 0) <= retries:
                    return target
                return "needs_human"

            g.add_conditional_edges(name, route)
        elif spec["type"] == "model_cited":

            def route_draft(state: n.RunState, nxt: str = nxt) -> str:
                return nxt if state.get("draft_id") else _after_failed_draft(state, wf)

            g.add_conditional_edges(name, route_draft)
        elif spec["type"] == "human" and spec["kind"] == "approve":

            def route_decision(state: n.RunState, nxt: str = nxt) -> str:
                return nxt if state.get("decision") == "approve" else "needs_human"

            g.add_conditional_edges(name, route_decision)
        elif name == last:
            g.add_edge(name, END)
        else:
            g.add_edge(name, nxt)
    return g


def _after_failed_draft(state: n.RunState, wf: dict[str, Any]) -> str:
    """A draft whose own check failed is retried as the verify node's retry policy allows. If the facts changed,
    the retry starts at the retrieve node before the draft, since its sources were found for the old facts."""
    for spec in wf["nodes"].values():
        if spec["type"] == "verify_citations" and spec.get("retry_to"):
            if state.get("attempt", 0) <= int(spec.get("retries", 0)):
                target = str(spec["retry_to"])
                if state.get("verify_result") == "facts_changed":
                    chain = wf["chain"]
                    # validate() guarantees a retrieve node before every model_cited node.
                    return [x for x in chain[: chain.index(target)] if wf["nodes"][x]["type"] == "retrieve"][-1]
                return target
    return "needs_human"


WORKFLOWS = Path(__file__).resolve().parent / "workflows"


def load(name: str) -> dict[str, Any]:
    data = yaml.safe_load((WORKFLOWS / f"{name}.yaml").read_text())
    if not isinstance(data, dict):
        raise WorkflowError("a workflow file holds one mapping")
    return data
