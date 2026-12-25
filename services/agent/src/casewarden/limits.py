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
    if not QUESTION_MIN <= len(text) <= QUESTION_MAX:
        raise InvalidInput(f"{field} must be {QUESTION_MIN} to {QUESTION_MAX} characters, not {len(text)}")
