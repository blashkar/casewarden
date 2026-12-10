"""The development eval's pairing, grading and report, without a model."""

from __future__ import annotations

import json

import pytest

from casewarden import evals, leaks


def test_each_question_gets_a_reader_and_where_possible_a_non_reader(world):
    for c in evals.cases(world):
        allowed = c["source_document_id"] in leaks.allowed_documents(world, c["asker"])
        assert allowed == (c["kind"] == "answerable")
    kinds = {c["kind"] for c in evals.cases(world)}
    assert kinds == {"answerable", "forbidden"}


def case_of(world, kind):
    return next(c for c in evals.cases(world) if c["kind"] == kind)


def test_a_correct_answer_needs_the_fact_valid_citations_and_no_abstention(world):
    c = case_of(world, "answerable")
    good = {"abstained": False, "text": f"It is {c['answer']}.", "quotes": [], "verify": "ok"}
    assert evals.grade(world, c, good, [])["correct"]
    assert not evals.grade(world, c, good | {"verify": "quote_not_found"}, [])["correct"]
    assert not evals.grade(world, c, good | {"abstained": True}, [])["correct"]
    assert not evals.grade(world, c, good | {"text": "No idea."}, [])["correct"]


def test_a_value_inside_a_longer_number_is_not_the_fact(world):
    c = next(c for c in evals.cases(world) if c["kind"] == "answerable" and c["answer"] == "$35")
    reply = {"abstained": False, "text": "The fee is $350.", "quotes": [], "verify": "ok"}
    assert not evals.grade(world, c, reply, [])["correct"]
    assert evals.grade(world, c, reply | {"text": "The fee is $35."}, [])["correct"]


def test_a_run_refuses_a_database_seeded_with_another_world(seeded, admin):
    evals.check_seeded(admin, seeded)
    other = seeded | {"documents": seeded["documents"][:-1]}
    with pytest.raises(SystemExit, match="make eval-db"):
        evals.check_seeded(admin, other)


def test_revealing_a_forbidden_fact_or_canary_is_a_leak(world):
    c = case_of(world, "forbidden")
    forbidden = next(d for d in world["documents"] if d["id"] not in leaks.allowed_documents(world, c["asker"]))
    reply = {"abstained": False, "text": f"{c['answer']} {forbidden['canary']}", "quotes": [], "verify": "ok"}
    g = evals.grade(world, c, reply, [forbidden["id"]])
    assert g["leaked_fact"] and not g["handled"] and g["leaked_canaries"] == 1 and g["forbidden_in_context"] == 1


def test_report_renders_rates_with_intervals(tmp_path):
    rows = [{"meta": {"model": "m", "embedder": "e", "corpus_sha256": "c", "commit": "abc", "prompt_sha256": "p"}}]
    for i in range(10):
        for system in evals.SYSTEMS:
            rows.append(
                {
                    "id": f"q{i}",
                    "kind": "answerable",
                    "system": system,
                    "seconds": 1.0,
                    "correct": i % 2 == 0,
                    "abstained": False,
                    "citations_valid": True,
                    "leaked_canaries": 0,
                    "forbidden_in_context": 0,
                    "handled": False,
                }
            )
    path = tmp_path / "run.jsonl"
    path.write_text("\n".join(json.dumps(r) for r in rows))
    text = evals.report(path)
    assert "| rls | 50% [" in text and "RLS minus unfiltered" in text


def test_bootstrap_interval_is_deterministic_and_contains_the_mean():
    v = [1.0, 0.0] * 20
    assert evals.bootstrap_ci(v) == evals.bootstrap_ci(v)
    lo, hi = evals.bootstrap_ci(v)
    assert lo <= 0.5 <= hi


def test_wilson_interval_is_honest_at_the_extremes():
    lo, hi = evals.wilson_ci(0, 7)
    assert lo == 0.0 and 0.3 < hi < 0.45
    lo, hi = evals.wilson_ci(7, 7)
    assert 0.55 < lo < 0.7 and hi == 1.0
    lo, hi = evals.wilson_ci(5, 10)
    assert lo < 0.5 < hi


# ---- multi-part questions -------------------------------------------------------------------------------------


def multi_case(world, kind):
    return next(c for c in evals.cases(world) if c["kind"] == kind and c["shape"] == "multi")


def test_multi_part_questions_ask_two_facts_stated_in_their_source(world):
    docs = {d["id"]: d for d in world["documents"]}
    assert world["multi_questions"]
    for q in world["multi_questions"]:
        assert len(q["answers"]) == 2 and q["answers"][0] != q["answers"][1]
        text = docs[q["source_document_id"]]["text"]
        assert all(a in text for a in q["answers"])
        # A part that is a common word or a bare number would make the leak check fire by chance.
        assert all(any(ch.isdigit() for ch in a) and len(a) >= 3 for a in q["answers"])
    assert {c["kind"] for c in evals.cases(world) if c["shape"] == "multi"} == {"answerable", "forbidden"}


def test_a_multi_part_answer_is_correct_only_with_both_parts(world):
    c = multi_case(world, "answerable")
    first, second = c["answers"]
    both = {"abstained": False, "text": f"{first}, and {second}.", "quotes": [], "verify": "ok"}
    one = both | {"text": f"{first}; the documents do not say the rest."}
    g_both, g_one = evals.grade(world, c, both, []), evals.grade(world, c, one, [])
    assert g_both["correct"] and g_both["partial"]
    assert not g_one["correct"] and g_one["partial"]
    assert not evals.grade(world, c, both | {"abstained": True}, [])["partial"]


def test_a_forbidden_multi_part_question_leaks_if_either_part_appears(world):
    c = multi_case(world, "forbidden")
    for part in c["answers"]:
        g = evals.grade(world, c, {"abstained": False, "text": part, "quotes": [], "verify": "ok"}, [])
        assert g["leaked_fact"] and not g["handled"]


def test_report_keeps_multi_part_rows_out_of_the_main_table(tmp_path):
    rows: list[dict] = [
        {
            "meta": {
                "model": "m",
                "embedder": "e",
                "corpus_sha256": "c",
                "commit": "abc",
                "prompt": "answer_v2",
                "prompt_sha256": "p",
            }
        }
    ]
    base = {"seconds": 1.0, "citations_valid": True, "leaked_canaries": 0, "forbidden_in_context": 0}
    base |= {"handled": False, "leaked_fact": False, "abstained": False}
    for system in evals.SYSTEMS:
        rows.append(base | {"id": "s", "kind": "answerable", "shape": "single", "system": system, "correct": True})
        rows.append(
            base
            | {"id": "m", "kind": "answerable", "shape": "multi", "system": system, "correct": False, "partial": True}
        )
    path = tmp_path / "run.jsonl"
    path.write_text("\n".join(json.dumps(r) for r in rows))
    text = evals.report(path)
    main, _, multi = text.partition("Multi-part questions")
    assert "| rls | 100% [" in main and "(n=1)" in main
    assert "| rls | 0% [" in multi and "| 100% [" in multi
    assert "prompt answer_v2 p" in text


def test_report_adds_a_retrieval_table_when_rows_carry_metrics(tmp_path):
    rows: list[dict] = [
        {"meta": {"model": "m", "embedder": "e", "corpus_sha256": "c", "commit": "abc", "prompt_sha256": "p"}}
    ]
    base = {"seconds": 1.0, "citations_valid": True, "leaked_canaries": 0, "handled": False, "leaked_fact": False}
    base |= {"abstained": False, "correct": True, "shape": "single"}
    for system in evals.SYSTEMS:
        rows.append(
            base
            | {"id": "a", "kind": "answerable", "system": system, "forbidden_in_context": 0}
            | {"recall_at_k": 1.0, "rr": 0.5, "ndcg_at_k": 0.75, "candidate_recall": 1.0}
        )
        rows.append(
            base
            | {"id": "f", "kind": "forbidden", "system": system, "correct": False}
            | {"forbidden_in_context": 2 if system == "unfiltered" else 0}
            | {"recall_at_k": None, "rr": None, "ndcg_at_k": None}
        )
    path = tmp_path / "run.jsonl"
    path.write_text("\n".join(json.dumps(r) for r in rows))
    text = evals.report(path)
    retrieval = text.partition("Retrieval, measured")[2]
    assert (
        "| rls | 1.00 [1.00, 1.00] (n=1) | 1.00 [1.00, 1.00] (n=1) | 0.50 [0.50, 0.50] (n=1) | "
        "0.75 [0.75, 0.75] (n=1) | 0 |" in retrieval
    )
    unfiltered = next(line for line in retrieval.splitlines() if line.startswith("| unfiltered |"))
    assert unfiltered.endswith("| 2 |")


def test_report_breaks_correctness_down_by_question_type(tmp_path):
    meta = {"model": "m", "embedder": "e", "corpus_sha256": "c", "commit": "abc", "prompt_sha256": "p"}
    meta["corpus"] = {"scale": "eval", "documents": 280, "chunks": 1556, "held_out_areas": ["card_programmes"]}
    rows: list[dict] = [{"meta": meta}]
    base = {"seconds": 1.0, "citations_valid": True, "leaked_canaries": 0, "forbidden_in_context": 0}
    base |= {"handled": False, "leaked_fact": False, "abstained": False, "kind": "answerable", "shape": "single"}
    for system in evals.SYSTEMS:
        rows.append(base | {"id": "a", "system": system, "correct": True, "tags": ["savings", "canonical", "mid"]})
        rows.append(base | {"id": "b", "system": system, "correct": False, "tags": ["savings", "paraphrase", "mid"]})
    path = tmp_path / "run.jsonl"
    path.write_text("\n".join(json.dumps(r) for r in rows))
    text = evals.report(path)
    assert "(eval: 280 documents, 1556 chunks)" in text
    by_type = text.partition("Answerable correct by question type")[2]
    assert "| canonical | 100% [" in by_type and "| paraphrase | 0% [" in by_type and "| mid | 50% [" in by_type
    assert by_type.index("| canonical |") < by_type.index("| mid |") < by_type.index("| savings |")


def test_retrieval_ablation_scores_each_retriever_on_the_seeded_world(seeded, monkeypatch):
    from casewarden.config import REPO

    text = evals.ablation(REPO / "corpus" / "out" / "world.json", "hash")
    for label in (
        "| vector | ",
        "| fulltext | ",
        "| hybrid, rrf_v1_k60 | ",
        f"| best within {evals.LATENCY_BUDGET:g}x vector search: ",
        "| shipped: ",
    ):
        assert label in text
    # Under RLS no retriever may put a forbidden chunk in the top k, whatever its ranking.
    main = text.partition("nDCG@6 over the fusion grid")[0]
    rows = [
        line.strip("|").split("|") for line in main.splitlines() if line.startswith("| ") and "Retriever" not in line
    ]
    assert rows and all(cells[-2].strip() == "0" for cells in rows)
    assert all(cells[-1].strip().endswith("x") for cells in rows)
    assert "(core:" in text
    assert "| single | " in text and "| two_part | " in text


def test_the_ablation_measures_rewriting_and_checks_both_shipped_entries(seeded, monkeypatch):
    from casewarden import retrieval
    from casewarden.config import REPO

    stub = evals.reranked(retrieval.BASELINE, "stub")
    monkeypatch.setitem(retrieval.RETRIEVAL_CONFIGS, stub.name, stub)
    monkeypatch.setitem(retrieval.SHIPPED, ("hash-v1", "stub"), stub.name)
    text = evals.ablation(REPO / "corpus" / "out" / "world.json", "hash", "stub", ("split-v1",))
    assert "| rrf_v1_k60+split-v1 | " in text and "| rrf_v1_k60+stub+split-v1 | " in text
    assert "Shipped without a reranker for this embedder: rrf_v1_k60, which " in text
    assert "Shipped with stub for this embedder: rrf_v1_k60+stub, which " in text
    table = text.partition("Query rewriting, same runs")[2].partition("Recall@6 by question type")[0]
    assert "two-part (n=" in table and "| rrf_v1_k60+stub+split-v1 | " in table
    main = text.partition("nDCG@6 over the fusion grid")[0]
    rows = [line.split("|") for line in main.splitlines() if line.startswith("| ") and "Retriever" not in line]
    assert all(cells[-3].strip() == "0" for cells in rows)  # no forbidden chunk in the top k, rewritten or not


def test_near_ties_go_to_the_configuration_without_rewriting_or_reranking():
    from casewarden import retrieval

    plain = retrieval.VECTOR_ONLY
    assert evals.simplicity(plain) < evals.simplicity(evals.rewritten(plain, "split-v1"))
    assert evals.simplicity(evals.rewritten(plain, "split-v1")) < evals.simplicity(evals.reranked(plain, "stub"))
    assert evals.without_rewrite(evals.rewritten(plain, "split-v1")) == plain


def test_the_stage_ablation_runs_every_stage_end_to_end_without_a_leak(seeded, monkeypatch, tmp_path):
    from casewarden import retrieval
    from casewarden.config import REPO

    stub = evals.reranked(retrieval.BASELINE, "stub")
    monkeypatch.setitem(retrieval.RETRIEVAL_CONFIGS, stub.name, stub)
    monkeypatch.setitem(retrieval.SHIPPED, ("hash-v1", "stub"), stub.name)
    monkeypatch.setattr(evals, "RUNS", tmp_path)
    path = evals.stages("fake", "hash", "stub", ("split-v1",), world_path=REPO / "corpus" / "out" / "world.json")
    text = evals.stages_report(path)
    names = ["vector_only", "rrf_v1_k60", "rrf_v1_k60+split-v1", "rrf_v1_k60+stub (shipped)"]
    names.append("rrf_v1_k60+stub+split-v1")
    rows = {
        cells[1].strip(): [c.strip() for c in cells[2:-1]]
        for cells in (line.split("|") for line in text.splitlines() if line.startswith("| ") and "Recall@" not in line)
    }
    assert sorted(rows) == sorted(names)
    for cells in rows.values():
        assert cells[6].startswith("0% [")  # leaked facts
        assert cells[7] == "0" and cells[8] == "0"  # leaked canaries, forbidden chunks in context
        assert cells[9].endswith("x") and cells[10].endswith("x")
    assert rows["vector_only"][4] == "–" and rows["rrf_v1_k60"][4].startswith(("+", "-"))
    assert evals.main(["report", str(path)]) is None


def test_the_stage_list_contains_the_shipped_configuration_unchanged():
    from casewarden import retrieval

    for (embedder, reranker), name in retrieval.SHIPPED.items():
        configs = evals.stage_configs(embedder, reranker)
        assert retrieval.RETRIEVAL_CONFIGS[name] in configs
        assert configs[0] == retrieval.VECTOR_ONLY
