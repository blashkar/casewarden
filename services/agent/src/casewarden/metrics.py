"""Retrieval metrics, measured separately from answer quality.

Relevance comes from the truth file, never from the system under test: a chunk is relevant to a question when it
belongs to the question's source document and states one of its expected facts. Labels are computed only for
answerable questions, against documents the asker may read, so no metric can reward retrieving a document the
asker must not see. Forbidden chunks in the top k are counted beside the metrics, not inside them.

- recall@k: the share of a question's relevant chunks in the top k. A two-part question has a relevant chunk per
  part, so recall@k below 1 means a part's evidence was not retrieved.
- reciprocal rank: 1 / the rank of the first relevant chunk (0 if none in the ranking); MRR is its mean.
- nDCG@k: binary gains, discounted by log2 of the rank, normalised by the ideal ordering.

Labels match the expected fact string as a whole value (after normalising case and spacing): "$35" does not match
"$350", nor "5 business days" "15 business days". That suits this synthetic corpus, where each fact is stated in
fixed words; a chunk that paraphrased a fact would not count as relevant. Labels are restricted to the
question's own source document, so the same fact string in another version of a policy never counts for the
wrong as-of date.
"""

from __future__ import annotations

import math
import re
import uuid
from collections.abc import Sequence

from .seed import NS, chunk
from .verify import normalise

_EDGE = r"[0-9a-z]"


def mentions(text: str, value: str) -> bool:
    """`value` appears in `text` as a whole value, not as part of a longer number, time or word ("3" is not in
    "3:50 pm" or "1,300"). Used for relevance
    labels and for grading, and duplicated in corpus/generate_eval.py, which checks its truth file with it."""
    pattern = rf"(?<!{_EDGE})(?<![0-9][.,:]){re.escape(normalise(value))}(?!{_EDGE}|[.,:][0-9])"
    return re.search(pattern, normalise(text)) is not None


def relevant_chunks(world: dict, case: dict) -> set[str]:
    """Ids of the chunks of the question's source document that state one of its expected facts."""
    doc = next(d for d in world["documents"] if d["id"] == case["source_document_id"])
    facts = case.get("answers", [case.get("answer")])
    return {
        str(uuid.uuid5(NS, f"chunk/{doc['id']}/{i}"))
        for i, text in enumerate(chunk(doc))
        if any(mentions(text, f) for f in facts)
    }


def recall_at_k(ranking: Sequence[str], relevant: set[str], k: int) -> float:
    if not relevant:
        raise ValueError("no relevant chunks")
    return len(set(ranking[:k]) & relevant) / len(relevant)


def reciprocal_rank(ranking: Sequence[str], relevant: set[str]) -> float:
    return next((1.0 / (i + 1) for i, c in enumerate(ranking) if c in relevant), 0.0)


def ndcg_at_k(ranking: Sequence[str], relevant: set[str], k: int) -> float:
    if not relevant:
        raise ValueError("no relevant chunks")
    dcg = sum(1.0 / math.log2(i + 2) for i, c in enumerate(ranking[:k]) if c in relevant)
    ideal = sum(1.0 / math.log2(i + 2) for i in range(min(k, len(relevant))))
    return dcg / ideal
