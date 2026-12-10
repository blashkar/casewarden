"""The evaluation world (corpus/generate_eval.py): what makes it hard, and the checks that keep its truth file
honest. Built in memory; no database or model."""

from __future__ import annotations

import copy
import importlib.util
import sys
from collections import Counter

import pytest

from casewarden import evals, leaks, metrics
from casewarden.config import REPO
from casewarden.seed import chunk


@pytest.fixture(scope="module")
def gen():
    spec = importlib.util.spec_from_file_location("corpus_generate_eval", REPO / "corpus" / "generate_eval.py")
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module  # dataclasses look their module up here
    spec.loader.exec_module(module)
    return module


@pytest.fixture(scope="module")
def eval_world(gen) -> dict:
    return gen.build(7)


def test_it_is_deterministic_and_seed_dependent(gen, eval_world):
    assert gen.build(7)["sha256"] == eval_world["sha256"]
    assert gen.build(8)["sha256"] != eval_world["sha256"]


def test_it_contains_the_core_world_unchanged(gen, eval_world):
    core = gen.core.build(7)
    docs = {d["id"]: d for d in eval_world["documents"]}
    assert all(docs[d["id"]] == d for d in core["documents"])
    assert {q["id"] for q in core["questions"]} <= {q["id"] for q in eval_world["questions"]}


def test_it_is_much_larger_than_the_core_world(gen, eval_world):
    s = gen.stats(eval_world)
    assert s["documents"] >= 250 and s["chunks"] >= 1000 and s["cases"] >= 100
    assert len(evals.cases(eval_world)) >= 200
    assert s["chunks"] == sum(len(chunk(d)) for d in eval_world["documents"])


def test_each_family_has_near_duplicate_products_with_contiguous_versions(gen, eval_world):
    for fam in gen.FAMILIES:
        assert len(fam.products) >= 3
        docs = [d for d in eval_world["documents"] if d["area"] == fam.area and d["kind"] == "policy"]
        by_product: dict[str, list[dict]] = {}
        for d in docs:
            by_product.setdefault(d["policy_key"], []).append(d)
        assert len(by_product) == len(fam.products)
        for versions in by_product.values():
            versions.sort(key=lambda d: d["valid_from"])
            assert 3 <= len(versions) <= 5
            assert all(a["valid_to"] == b["valid_from"] for a, b in zip(versions, versions[1:], strict=False))
            assert versions[-1]["valid_to"] is None


def test_documents_carry_decoys_and_change_history(eval_world):
    later = [d for d in eval_world["documents"] if ":" in (d["policy_key"] or "") and d["version"] > 1]
    assert later and all("Changes in this version:" in d["text"] for d in later)
    assert all("Related documents:" in d["text"] and "Customers often ask about" in d["text"] for d in later)


def test_the_held_out_family_has_documents_but_no_development_questions(eval_world):
    held_out = set(eval_world["held_out_areas"])
    assert held_out == {"card_programmes"}
    assert any(d["area"] in held_out for d in eval_world["documents"])
    assert not [q for q in eval_world["questions"] + eval_world["multi_questions"] if q["area"] in held_out]


def test_questions_cover_paraphrases_version_boundaries_and_forbidden_two_part(eval_world):
    tags = Counter(t for q in eval_world["questions"] + eval_world["multi_questions"] for t in q["tags"])
    assert tags["paraphrase"] >= 30 and tags["first_day"] >= 15 and tags["last_day"] >= 15
    shapes = Counter((c["shape"], c["kind"]) for c in evals.cases(eval_world))
    assert shapes[("single", "forbidden")] >= 30 and shapes[("multi", "forbidden")] >= 10


def test_every_new_value_is_in_its_source_and_in_no_other_product(eval_world):
    docs = {d["id"]: d for d in eval_world["documents"]}
    for q in eval_world["questions"] + eval_world["multi_questions"]:
        if "core" in q["tags"]:
            continue
        for value in q.get("answers", [q.get("answer")]):
            assert metrics.mentions(docs[q["source_document_id"]]["text"], value)
            assert not [
                d for d in docs.values() if d["policy_key"] != q["policy_key"] and metrics.mentions(d["text"], value)
            ]


def test_the_check_catches_a_value_planted_in_another_product(gen, eval_world):
    """Positive control for the check above: copy one answer into another product's document."""
    world = copy.deepcopy(eval_world)
    q = next(q for q in world["questions"] if "core" not in q["tags"])
    other = next(d for d in world["documents"] if d["kind"] == "policy" and d["policy_key"] != q["policy_key"])
    other["text"] += f"\n\nA note mentioning {q['answer']}."
    with pytest.raises(AssertionError, match="outside its product"):
        gen._check(world)


def test_the_check_catches_an_as_of_date_outside_the_source_version(gen, eval_world):
    world = copy.deepcopy(eval_world)
    q = next(q for q in world["questions"] if "core" not in q["tags"])
    q["as_of"] = "2023-01-01"
    with pytest.raises(AssertionError, match="as-of date"):
        gen._check(world)


def test_restricted_families_produce_forbidden_questions_for_staff_outside_them(eval_world):
    forbidden = [c for c in evals.cases(eval_world) if c["kind"] == "forbidden"]
    assert {c["area"] for c in forbidden} >= {"internal_procedures", "fraud_controls"}
    for c in forbidden:
        assert c["source_document_id"] not in leaks.allowed_documents(eval_world, c["asker"])


@pytest.mark.parametrize(
    ("text", "value", "found"),
    [
        ("the fee is $350 a year", "$35", False),
        ("the fee is $35.", "$35", True),
        ("within 15 business days", "5 business days", False),
        ("within 5 business days", "5 business days", True),
        ("up to $1,000, per claim", "$1,000", True),
        ("up to $1,000.50", "$1,000", False),
        ("held for 4 hours", "4 hours", True),
        ("held for 24 hours", "4 hours", False),
        ("Two goodwill refunds", "two", True),
        ("twenty refunds", "two", False),
        ("before 3:50 pm", "3", False),
        ("after 3 transfers", "3", True),
        ("a fee of $1,350", "350", False),
    ],
)
def test_values_match_whole_in_grading_and_in_the_generator(gen, text, value, found):
    assert metrics.mentions(text, value) is found
    assert gen.mentions(text, value) is found


def test_the_check_catches_a_core_value_in_an_added_document(gen, eval_world):
    world = copy.deepcopy(eval_world)
    added = next(d for d in world["documents"] if ":" in (d["policy_key"] or ""))
    added["text"] += "\n\nFlag the account after 3 transfers."
    with pytest.raises(AssertionError, match="added to the core world"):
        gen._check(world)
