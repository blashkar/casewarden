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

`casewarden-dispatcher` runs passes until it is stopped, as the cw_dispatch role alone. The only sender is the local
demo (`CW_SENDER=demo`), which delivers nothing: it writes each letter to a file in the container, once per key.
"""

from __future__ import annotations

import argparse
import logging
import os
import signal
import tempfile
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Protocol
from uuid import UUID

import psycopg
from psycopg.conninfo import make_conninfo
from psycopg.rows import DictRow, dict_row

from .db import CLIENT_LIMITS

log = logging.getLogger("casewarden.dispatch")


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


class LocalDemoSender:
    """LOCAL DEMO ONLY: delivers nothing to anyone. Writes each letter to `<directory>/<idempotency key>.txt`, once
    per key, as a provider that honours the key would deliver it once; a resend with the same key changes nothing.
    The key's file appears only complete: the letter is written under a temporary name in the same directory and
    then linked into place, which never replaces an existing file, so a write that fails part way is sent again."""

    name = "local-demo"

    def __init__(self, directory: Path):
        self.directory = directory
        directory.mkdir(parents=True, exist_ok=True)

    def send(self, idempotency_key: str, case_id: str, body: str) -> None:
        path = self.directory / f"{UUID(idempotency_key)}.txt"  # a UUID, so never a path of its own
        if path.exists():
            return  # sent before with this key
        text = f"LOCAL DEMO - NOT DELIVERED\ncase {UUID(case_id)}\n\n{body}"
        fd, tmp = tempfile.mkstemp(dir=self.directory, prefix=".sending-", suffix=".tmp")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                f.write(text)
                f.flush()
                os.fsync(f.fileno())
            try:
                os.link(tmp, path)  # atomic, and fails rather than replace a file another send completed
            except FileExistsError:
                pass  # sent meanwhile with this key
        finally:
            os.unlink(tmp)


@dataclass
class Report:
    held: int = 0
    sent: int = 0  # accepted by the sender in this pass
    failed: int = 0
    sent_late: int = 0  # of those, held or failed by another dispatcher while this one was sending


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
                    late = conn.execute("SELECT app.record_late_send(%s) AS recorded", (letter["id"],)).fetchone()
                    report.sent_late += bool(late and late["recorded"])
    return report


def run(
    dsn: str,
    sender: Sender,
    interval: float,
    stop: threading.Event,
    heartbeat: Path | None = None,
    passes: int | None = None,
) -> None:
    """Dispatch passes, `interval` seconds apart, until `stop` is set (or after `passes`). A pass under way when it
    is set finishes first, so no letter is left between send and mark by a shutdown. After each pass that reached
    the database, `heartbeat` is touched; a pass that did not is logged with its error class and tried again."""
    done = 0
    while not stop.is_set() and (passes is None or done < passes):
        done += 1
        try:
            report = dispatch(make_conninfo(dsn, **CLIENT_LIMITS), sender)
        except psycopg.Error as e:
            log.warning("dispatch pass failed: %s", type(e).__name__)  # the class only: messages may name data
        else:
            if report.held or report.sent or report.failed:
                log.info("dispatched: %d sent, %d held, %d failed", report.sent, report.held, report.failed)
            if heartbeat is not None:
                heartbeat.touch()
        stop.wait(interval)


def healthy(heartbeat: Path, interval: float, now: float | None = None) -> bool:
    """Whether a pass reached the database recently: within three intervals and some slack."""
    try:
        age = (time.time() if now is None else now) - heartbeat.stat().st_mtime
    except FileNotFoundError:
        return False
    return age < 3 * interval + 10


def main(argv: list[str] | None = None) -> None:
    from .config import settings

    ap = argparse.ArgumentParser(description="Run the letter dispatcher until stopped")
    ap.add_argument("--check", action="store_true", help="exit 0 if a recent pass reached the database, else 1")
    args = ap.parse_args(argv)
    s = settings()
    if args.check:
        raise SystemExit(0 if healthy(Path(s.dispatch_heartbeat), s.dispatch_interval) else 1)
    if s.sender != "demo":
        raise SystemExit(
            f"CW_SENDER must be 'demo', not {s.sender!r}: the only sender is the local demo, which delivers nothing"
        )
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    stop = threading.Event()
    for sig in (signal.SIGTERM, signal.SIGINT):
        signal.signal(sig, lambda *_: stop.set())
    sender = LocalDemoSender(Path(s.demo_outbox))
    log.warning("sender: %s (LOCAL DEMO: letters are written to files in the container, never delivered)", sender.name)
    run(s.dsn("cw_dispatch"), sender, s.dispatch_interval, stop, Path(s.dispatch_heartbeat))
    log.info("stopped")
