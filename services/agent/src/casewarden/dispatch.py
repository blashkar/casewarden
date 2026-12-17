"""The letter dispatcher: claim, then send, then mark (ADR-0002, "dispatch").

1. Hold: letters no longer valid (a source lost clearance, or the case's facts changed) move to `held`, audited.
   Only queued letters and expired claims: a live claim belongs to the dispatcher that holds it.
2. Claim: queued letters, and `sending` claims older than the lease (`app.claim_lease()`), move to `sending`
   in one statement (`FOR UPDATE SKIP LOCKED`). The database refuses to take over a live claim, and refuses
   any claim while a source is not cleared.
3. Read the body. The dispatcher role can read a draft only while it is claimed and every source is cleared,
   so a clearance withdrawn after the claim leaves nothing to send: the letter is held instead.
4. Send with the outbox id as idempotency key, then mark `sent`, only if the claim is still this dispatcher's. A
   crash between send and mark leaves the claim to go stale; the retry sends again with the same key and the
   sender delivers it once. If the claim expired during a slow send and another dispatcher then held the letter,
   or marked it failed, it went out all the same, and is recorded once as sent after that.

Delivery is at least once to the sender and exactly once to the customer only if the sender honours the key.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Protocol

import psycopg
from psycopg.rows import DictRow, dict_row


class Sender(Protocol):
    def send(self, idempotency_key: str, case_id: str, body: str) -> None: ...


@dataclass
class FakeSender:
    """Records deliveries, deduplicated by idempotency key, as a real mail or print provider would."""

    delivered: dict[str, str] = field(default_factory=dict)
    calls: int = 0

    def send(self, idempotency_key: str, case_id: str, body: str) -> None:
        self.calls += 1
        self.delivered.setdefault(idempotency_key, body)


@dataclass
class Report:
    held: int = 0
    sent: int = 0  # accepted by the sender in this pass
    failed: int = 0
    sent_after_hold: int = 0  # of those, held or failed by another dispatcher while this one was sending


def hold_uncleared(conn: psycopg.Connection[DictRow]) -> int:
    return conn.execute(
        """UPDATE app.outbox SET status = 'held'
           WHERE id IN (SELECT id FROM app.outbox
                        WHERE (status = 'queued'
                               OR (status = 'sending' AND claimed_at < now() - app.claim_lease()))
                          AND NOT app.letter_still_valid(draft_id)
                        FOR UPDATE SKIP LOCKED)"""
    ).rowcount


def claim(conn: psycopg.Connection[DictRow], limit: int) -> list[dict]:
    return conn.execute(
        """UPDATE app.outbox SET status = 'sending'
           WHERE id IN (SELECT id FROM app.outbox
                        WHERE (status = 'queued'
                               OR (status = 'sending' AND claimed_at < now() - app.claim_lease()))
                          AND app.letter_still_valid(draft_id)
                        ORDER BY created_at LIMIT %s FOR UPDATE SKIP LOCKED)
           RETURNING id, draft_id, case_id, attempts, claimed_at""",
        (limit,),
    ).fetchall()


def move_own(conn: psycopg.Connection[DictRow], letter: dict, to: str) -> bool:
    """Move a letter this dispatcher claimed, only while the claim is still its own."""
    return bool(
        conn.execute(
            "UPDATE app.outbox SET status = %s WHERE id = %s AND status = 'sending' AND claimed_at = %s",
            (to, letter["id"], letter["claimed_at"]),
        ).rowcount
    )


def dispatch(dsn: str, sender: Sender, limit: int = 20, max_attempts: int = 5) -> Report:
    report = Report()
    with psycopg.connect(dsn, row_factory=dict_row) as conn:
        with conn.transaction():
            report.held += hold_uncleared(conn)
            claimed = claim(conn, limit)
        for letter in claimed:
            with conn.transaction():
                row = conn.execute("SELECT body FROM app.drafts WHERE id = %s", (letter["draft_id"],)).fetchone()
                if row is None:  # clearance withdrawn since the claim
                    report.held += move_own(conn, letter, "held")
                    continue
            try:
                sender.send(str(letter["id"]), str(letter["case_id"]), row["body"])
            except Exception:
                with conn.transaction():
                    if letter["attempts"] >= max_attempts:
                        report.failed += move_own(conn, letter, "failed")
                continue  # otherwise the claim goes stale and is retried with the same key
            report.sent += 1
            with conn.transaction():
                # Not ours any more: taken over (its new owner resends with the same key and marks it), or held or
                # failed by another dispatcher, in which case the letter is recorded as sent all the same.
                if not move_own(conn, letter, "sent"):
                    late = conn.execute("SELECT app.record_sent_after_hold(%s) AS recorded", (letter["id"],)).fetchone()
                    report.sent_after_hold += bool(late and late["recorded"])
    return report
