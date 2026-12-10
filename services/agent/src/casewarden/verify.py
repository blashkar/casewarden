"""Citation checks. Deterministic; no model.

A claim is valid when (1) its ref was given in this call's context, (2) the chunk behind it is still readable
by the current user (re-read under RLS by the caller and passed in as `readable`), and (3) its quote occurs in
that chunk's text after normalising Unicode (NFKC), case, typographic quotes and dashes, and whitespace. A quote
proves the words exist in the source, not that the statement built on them follows from it; that limit is in
the threat model.
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass
from typing import Literal

from .models import Claim, ContextItems
from .retrieval import Hit

MIN_QUOTE = 12  # characters, after normalising; shorter quotes ("the policy") support nothing
_SPACE = re.compile(r"\s+")
_TRANSLATE = str.maketrans({"‘": "'", "’": "'", "“": '"', "”": '"', "–": "-", "—": "-", " ": " "})

Result = Literal["ok", "no_claims", "unknown_ref", "unreadable", "quote_not_found", "quote_too_short"]


def normalise(text: str) -> str:
    text = unicodedata.normalize("NFKC", text).translate(_TRANSLATE).casefold()
    return _SPACE.sub(" ", text).strip()


@dataclass(frozen=True)
class Verified:
    result: Result
    hits: tuple[Hit, ...] = ()  # the chunk behind each claim, in order, when result is ok
    quotes: tuple[str, ...] = ()

    @property
    def ok(self) -> bool:
        return self.result == "ok"

    @property
    def document_ids(self) -> list[str]:
        return sorted({h.document_id for h in self.hits})


def verify(claims: list[Claim], context: ContextItems, readable: dict[str, Hit], need_claims: bool = True) -> Verified:
    if not claims:
        return Verified("no_claims" if need_claims else "ok")
    by_ref = context.by_ref
    hits, quotes = [], []
    for claim in claims:
        hit = by_ref.get(claim.ref)
        if hit is None:
            return Verified("unknown_ref")
        current = readable.get(hit.chunk_id)
        if current is None:
            return Verified("unreadable")
        quote = normalise(claim.quote)
        if len(quote) < MIN_QUOTE:
            return Verified("quote_too_short")
        if quote not in normalise(current.text):
            return Verified("quote_not_found")
        hits.append(current)
        quotes.append(claim.quote.strip())
    return Verified("ok", tuple(hits), tuple(quotes))
