# ADR-0004: A small, closed workflow compiler with safety rules checked at compile time

Status: accepted

## Context

Workflows are described in YAML so that a second workflow does not mean copying the first. The rule that matters
most (a letter is queued only after a citation check and a human approval, I8) must not depend on a prompt or on
whoever writes the next workflow remembering it.

## Decision

`graphs/compiler.py` compiles a chain of nodes from a closed set of types into a LangGraph `StateGraph`. It refuses
unknown types and fields, reserved names, duplicated or missing nodes, retries that point forward or at a
non-model node, and any workflow where `enqueue_letter` is not last or is not preceded by `model_cited`, then
`verify_citations`, then a human `approve`. It also refuses a `model_cited` node without a `retrieve` node as of
the confirmed date before it, since a draft whose facts changed goes back to that retrieval. Routing is fixed by
node type: no model output chooses the next step.
Three workflows ship: `complaint`, `policy_qa` and `policy_qa_agent`.

## Alternatives considered

- **Hand-written graphs in Python.** Fine for one workflow; the second one copies the first, and the safety rule
  lives in review comments rather than in code that refuses a bad graph.
- **A general YAML-to-LangGraph library.** Several exist. Each would still need the I8 check added, and a general
  graph language (arbitrary edges, conditions) makes "every path to the letter passes the checks" a graph search
  instead of a list check. Not evaluated in depth; revisit if workflows need branches.

## Consequences

- `tests/test_compiler.py` builds fifteen unsafe variants of the complaint workflow and expects each to be
  refused.
- Workflows are linear chains with fixed retry and hand-off rules. Branching would need a new design.
