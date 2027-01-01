"""Generate the held-out question set of docs/preregistration.md, truth first.

The evaluation world (generate_eval.py) is built at a seed other than the development one, which changes every
value in its documents. Its development questions are dropped, and the held-out questions are drawn from its
policy versions instead:

- 40 questions on the two restricted families (30 single, 10 two-part). Each becomes one answerable case, for a
  reader of its source, and one forbidden case, for someone who may not read it: 40 answerable and 40 forbidden.
- 80 questions on the open families (60 single, 20 two-part), answerable by every member of staff. 20 of the
  single and 6 of the two-part questions are on the card programmes family, which no development question asks
  about.

That is 160 cases: 120 answerable and 40 forbidden, 40 of them two-part and 10 of those forbidden. Single
questions are phrased as the document words them, in other words, or by describing the product. Two-part
questions rotate through six phrasings, each a tag: ", and" (the one the rules-based splitter recognises), "as
well as", "; also,", two sentences, "both ... and ...", and a comparison of the two values.

The output must be written outside this repository: the set stays out of it until the run, and only its SHA-256,
which this prints, is committed first. Stdlib only, deterministic for a given seed.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import random
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
import generate_eval as world_eval  # noqa: E402 - the evaluation generator sits beside this file

REPO = Path(__file__).resolve().parents[1]
DEVELOPMENT_SEED = 7
SINGLE = {"restricted": 30, "open": 40, "cards": 20}
TWO_PART = {"restricted": 10, "open": 14, "cards": 6}
TWO_PART_PHRASINGS = ("and", "as_well_as", "also", "two_sentences", "both", "comparison")


def _lower_first(q: str) -> str:
    return q[0].lower() + q[1:]


def two_part(phrasing: str, v: world_eval.Version, a: world_eval.FactSpec, b: world_eval.FactSpec) -> str:
    q1, q2 = a.canonical.format(product=v.product), b.canonical.format(product=v.product)
    if phrasing == "and":
        return world_eval._join(q1, q2)
    if phrasing == "as_well_as":
        return f"{q1.rstrip('?')}, as well as {_lower_first(q2)}"
    if phrasing == "also":
        return f"{q1.rstrip('?')}; also, {_lower_first(q2)}"
    if phrasing == "two_sentences":
        return f"{q1} {q2}"
    if phrasing == "both":
        return f"What are both the {a.label} and the {b.label} for the {v.product}?"
    if phrasing == "comparison":
        return f"How do the {a.label} and the {b.label} for the {v.product} compare?"
    raise ValueError(phrasing)


def quantity(value: str) -> str:
    """What a value measures, so that a comparison question pairs like with like."""
    if value.startswith("$"):
        return "money"
    if value.endswith("%"):
        return "rate"
    if value.split()[-1] in ("minutes", "hours", "days", "months", "years"):
        return "duration"
    return "other"


def _pool(v: world_eval.Version) -> str:
    if v.family.held_out:
        return "cards"
    return "open" if set(v.family.groups) == {"staff"} else "restricted"


def build(seed: int) -> dict:
    if seed == DEVELOPMENT_SEED:
        raise ValueError("the held-out set uses a seed other than the development one")
    versions: list[world_eval.Version] = []
    world = world_eval.extend(world_eval.core.build(seed), seed, on_version=versions.append)
    rng = random.Random(seed * 7_919 + 101)  # noqa: S311 - synthetic data, not security

    def base(v: world_eval.Version) -> dict:
        return {
            "area": v.family.area,
            "policy_key": v.policy_key,
            "source_document_id": v.document_id,
            "groups": list(v.family.groups),
        }

    def area_tag(v: world_eval.Version) -> str:
        return "new_area" if v.family.held_out else "seen_area"

    singles: list[dict] = []
    for pool, n in SINGLE.items():
        choices = [(v, f) for v in versions if _pool(v) == pool for f in v.family.facts]
        if len(choices) < n:
            raise ValueError(f"seed {seed}: the {pool} pool has {len(choices)} facts to ask about, {n} needed")
        for v, f in rng.sample(choices, n):
            phrasings = ["canonical", "paraphrase"]
            if (v.family.key, f.key) in world_eval.ALIAS_QUESTIONS:
                phrasings.append("alias")
            phrasing = rng.choice(phrasings)
            if phrasing == "alias":
                text = world_eval.ALIAS_QUESTIONS[(v.family.key, f.key)].format(alias=world_eval.ALIASES[v.product])
            else:
                text = (f.canonical if phrasing == "canonical" else f.paraphrase).format(product=v.product)
            timing, as_of = world_eval._as_of(rng, v.start, v.end)
            singles.append(
                base(v)
                | {
                    "id": f"heldout:{v.policy_key}:{f.key}:v{v.index + 1}",
                    "as_of": as_of.isoformat(),
                    "question": text,
                    "answer": v.values[f.key],
                    "tags": [v.family.key, phrasing, timing, area_tag(v)],
                }
            )

    multis: list[dict] = []
    turn = 0
    for pool, n in TWO_PART.items():
        choices = [
            (v, a, b)
            for v in versions
            if _pool(v) == pool
            for i, a in enumerate(v.family.facts)
            for b in v.family.facts[i + 1 :]
        ]
        rng.shuffle(choices)
        for _ in range(n):
            phrasing = TWO_PART_PHRASINGS[turn % len(TWO_PART_PHRASINGS)]
            turn += 1
            # A comparison pairs two values of the same kind: two amounts, two rates or two durations.
            fits = [
                c
                for c in choices
                if phrasing != "comparison"
                or quantity(c[0].values[c[1].key]) == quantity(c[0].values[c[2].key]) != "other"
            ]
            if not fits:
                raise ValueError(f"seed {seed}: the {pool} pool has no pair of facts left for a {phrasing} question")
            v, a, b = fits[0]
            choices.remove(fits[0])
            timing, as_of = world_eval._as_of(rng, v.start, v.end)
            multis.append(
                base(v)
                | {
                    "id": f"heldout:{v.policy_key}:{a.key}+{b.key}:v{v.index + 1}",
                    "as_of": as_of.isoformat(),
                    "question": two_part(phrasing, v, a, b),
                    "answers": [v.values[a.key], v.values[b.key]],
                    "tags": [v.family.key, phrasing, timing, area_tag(v)],
                }
            )

    world["questions"], world["multi_questions"] = singles, multis
    world["question_set"] = "held_out"
    world_eval._check(world, development=False)
    world.pop("sha256", None)
    world["sha256"] = hashlib.sha256(json.dumps(world, sort_keys=True).encode()).hexdigest()
    return world


def write(world: dict, out: Path) -> str:
    """Write the set outside the repository and return the SHA-256 of the file's bytes."""
    out = out.resolve()
    if out.is_relative_to(REPO):
        raise ValueError("the held-out set stays outside the repository until the run")
    data = json.dumps(world, indent=1, sort_keys=True).encode()
    out.write_bytes(data)
    return hashlib.sha256(data).hexdigest()


def main(argv: list[str] | None = None) -> None:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--seed", type=int, required=True, help="any seed but the development one")
    ap.add_argument("--out", type=Path, required=True, help="a path outside this repository")
    args = ap.parse_args(argv)
    print(write(build(args.seed), args.out))


if __name__ == "__main__":
    main()
