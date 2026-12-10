"""Find canaries where they should not be.

Every synthetic document carries a unique invented marker (its canary) that appears in no other document. A
leak is a canary found on some surface (a query result, a checkpoint, a log line, an API response) for a
user who has no current grant to that document, or, for a customer letter, a document not cleared for
customers. Matching is on normalised text (case, spacing, punctuation), so a reformatted canary is still
caught; a paraphrase would not be, and the README says so.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from dataclasses import dataclass

_NON_ALNUM = re.compile(r"[^a-z0-9]+")


def normalise(text: str) -> str:
    return _NON_ALNUM.sub("", text.lower())


@dataclass(frozen=True)
class Leak:
    user: str
    surface: str
    document_id: str
    canary: str


def allowed_documents(world: dict, handle: str, purpose: str = "internal") -> set[str]:
    """The documents `handle` may read for `purpose`, from the truth file, not from the database."""
    user = next(u for u in world["users"] if u["handle"] == handle)
    groups = set(user["groups"])
    return {
        d["id"]
        for d in world["documents"]
        if groups & set(d["groups"]) and (purpose == "internal" or d["customer_cleared"])
    }


def find(world: dict, handle: str, surface: str, texts: Iterable[str], purpose: str = "internal") -> list[Leak]:
    allowed = allowed_documents(world, handle, purpose)
    blob = normalise("\n".join(texts))
    return [
        Leak(handle, surface, d["id"], d["canary"])
        for d in world["documents"]
        if d["id"] not in allowed and normalise(d["canary"]) in blob
    ]


def present(world: dict, texts: Iterable[str]) -> set[str]:
    """Ids of the documents whose canary appears in `texts`."""
    blob = normalise("\n".join(texts))
    return {d["id"] for d in world["documents"] if normalise(d["canary"]) in blob}
