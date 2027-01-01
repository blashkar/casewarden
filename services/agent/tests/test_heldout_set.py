"""The held-out set's generator (corpus/generate_heldout.py) builds exactly the set docs/preregistration.md
describes. Built in memory at a test seed; the run's own seed is chosen when the pre-registration is frozen."""

from __future__ import annotations

import importlib.util
import sys
from collections import Counter

import pytest

from casewarden import evals, rewrite
from casewarden.config import REPO

TEST_SEED = 4242


@pytest.fixture(scope="module")
def gen():
    spec = importlib.util.spec_from_file_location("corpus_generate_heldout", REPO / "corpus" / "generate_heldout.py")
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module  # dataclasses look their module up here
    spec.loader.exec_module(module)
    return module


@pytest.fixture(scope="module")
def held_out(gen) -> dict:
    return gen.build(TEST_SEED)


def test_it_is_deterministic_and_refuses_the_development_seed(gen, held_out):
    assert gen.build(TEST_SEED)["sha256"] == held_out["sha256"]
    with pytest.raises(ValueError, match="other than the development"):
        gen.build(gen.DEVELOPMENT_SEED)


def test_it_holds_only_held_out_questions(held_out):
    ids = [q["id"] for q in held_out["questions"] + held_out["multi_questions"]]
    assert held_out["question_set"] == "held_out" and all(i.startswith("heldout:") for i in ids)
    assert (len(held_out["questions"]), len(held_out["multi_questions"])) == (90, 30)


def test_it_makes_120_answerable_and_40_forbidden_cases(held_out):
    cases = evals.cases(held_out)
    kinds = Counter(c["kind"] for c in cases)
    assert kinds == {"answerable": 120, "forbidden": 40}
    multi = [c for c in cases if c["shape"] == "multi"]
    assert len(multi) >= 30 and sum(c["kind"] == "forbidden" for c in multi) >= 10


def test_it_covers_the_family_no_development_question_asks_about(held_out):
    new = [q for q in held_out["questions"] + held_out["multi_questions"] if "new_area" in q["tags"]]
    assert {q["area"] for q in new} == set(held_out["held_out_areas"])
    assert len(new) == 26


def test_two_part_questions_vary_their_phrasing(gen, held_out):
    phrasings = set(gen.TWO_PART_PHRASINGS)
    by_phrasing = Counter(next(t for t in q["tags"] if t in phrasings) for q in held_out["multi_questions"])
    assert by_phrasing == {p: 5 for p in gen.TWO_PART_PHRASINGS}
    # The rules-based splitter splits the development joiner and two sentences, and leaves the other four whole,
    # as the pre-registration says; results are reported by phrasing.
    for q in held_out["multi_questions"]:
        split = len(rewrite.split_clauses(q["question"])) == 2
        assert split == bool({"and", "two_sentences"} & set(q["tags"])), q["id"]


def test_a_comparison_pairs_values_of_the_same_kind(gen, held_out):
    for q in held_out["multi_questions"]:
        if "comparison" in q["tags"]:
            first, second = (gen.quantity(a) for a in q["answers"])
            assert first == second != "other", q["id"]


def test_every_expected_value_is_in_its_source_and_nowhere_else(gen, held_out):
    gen.world_eval._check(held_out, development=False)  # raises on any value outside its product or version


def test_the_set_is_written_only_outside_the_repository(gen, held_out, tmp_path):
    with pytest.raises(ValueError, match="outside the repository"):
        gen.write(held_out, REPO / "corpus" / "out" / "held-out.json")
    digest = gen.write(held_out, tmp_path / "held-out.json")
    assert len(digest) == 64


@pytest.mark.parametrize(("counts", "message"), [("SINGLE", "facts to ask about"), ("TWO_PART", "no pair of facts")])
def test_a_pool_too_small_for_the_set_is_refused_by_name(gen, monkeypatch, counts, message):
    """A seed whose world cannot fill a pool is refused with the seed and the pool named, not an index error."""
    monkeypatch.setitem(getattr(gen, counts), "cards", 10_000)
    with pytest.raises(ValueError, match=rf"seed {TEST_SEED}: the cards pool .*{message}"):
        gen.build(TEST_SEED)
