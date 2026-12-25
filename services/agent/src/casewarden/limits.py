"""Input limits shared by every interface, so a question or a search the API refuses is refused over MCP too.

The API applies them through its request models (422); the MCP tools check them first, before the rate-limit count,
a question slot or any write, and refuse with a tool error that begins `invalid_input`."""

from __future__ import annotations

# A question, and a search query, in characters: long enough for any real question, short enough that one request
# cannot fill the questions table or an embedding call.
QUESTION_MIN = 3
QUESTION_MAX = 2000


class InvalidInput(ValueError):
    """An input outside its limits; the message names the field and the limits, never the value."""


def check_question(field: str, text: str) -> None:
    """3 to 2000 characters, at least 3 of them once surrounding whitespace is removed, with no NUL (Postgres
    stores none) and no lone surrogate (not text: it cannot be encoded, stored or echoed)."""
    if not QUESTION_MIN <= len(text) <= QUESTION_MAX:
        raise InvalidInput(f"{field} must be {QUESTION_MIN} to {QUESTION_MAX} characters, not {len(text)}")
    if len(text.strip()) < QUESTION_MIN:
        raise InvalidInput(f"{field} must have at least {QUESTION_MIN} characters besides surrounding whitespace")
    if "\x00" in text:
        raise InvalidInput(f"{field} must not contain a NUL character")
    if any(0xD800 <= ord(c) <= 0xDFFF for c in text):
        raise InvalidInput(f"{field} must not contain a lone surrogate")
