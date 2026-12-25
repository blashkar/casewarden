"""The dispatcher as a process: passes until it is stopped, as cw_dispatch alone, through the local demo sender,
which delivers nothing; a health signal while passes reach the database; and the letter's status on the run."""

from __future__ import annotations

import os
import threading
import time
from uuid import uuid4

import pytest
from test_dispatch import DSN, queued, status  # noqa: F401 - queued is a fixture

from casewarden import dispatch
from casewarden.checkpoints import postgres_checkpointer
from casewarden.config import settings
from casewarden.embed import HashEmbedder
from casewarden.models import FakeModel
from casewarden.service import Service


def test_the_demo_sender_writes_each_letter_once_per_key_and_says_it_was_not_delivered(tmp_path):
    sender = dispatch.LocalDemoSender(tmp_path / "outbox")
    key, case = str(uuid4()), str(uuid4())
    sender.send(key, case, "Dear Ms. Chen, ...")
    sender.send(key, case, "a resend with the same key")
    (letter,) = (tmp_path / "outbox").iterdir()
    assert letter.name == f"{key}.txt"
    text = letter.read_text()
    assert text.startswith("LOCAL DEMO - NOT DELIVERED") and text.endswith("Dear Ms. Chen, ...")


def test_a_letter_whose_write_fails_part_way_is_not_taken_as_sent(tmp_path, monkeypatch):
    """A disk that fills during the write leaves no file under the key, so the next send writes the whole letter."""
    import errno

    outbox, real_fsync, failed = tmp_path / "outbox", os.fsync, []

    def full_disk_once(fd):
        if not failed:
            failed.append(fd)
            raise OSError(errno.ENOSPC, "No space left on device")
        real_fsync(fd)

    sender, key, case = dispatch.LocalDemoSender(outbox), str(uuid4()), str(uuid4())
    monkeypatch.setattr(dispatch.os, "fsync", full_disk_once)
    with pytest.raises(OSError):
        sender.send(key, case, "Dear Ms. Chen, ...")
    assert list(outbox.iterdir()) == []  # neither the key's file nor the partial write is left
    sender.send(key, case, "Dear Ms. Chen, ...")
    assert [f.name for f in outbox.iterdir()] == [f"{key}.txt"]
    assert (outbox / f"{key}.txt").read_text().endswith("Dear Ms. Chen, ...")


def test_the_demo_sender_refuses_a_key_that_is_not_an_id(tmp_path):
    with pytest.raises(ValueError):
        dispatch.LocalDemoSender(tmp_path).send("../escape", str(uuid4()), "body")


@pytest.mark.db
def test_a_running_dispatcher_sends_a_queued_letter_and_signals_health(queued, admin, tmp_path):  # noqa: F811
    sender, heartbeat, stop = dispatch.LocalDemoSender(tmp_path / "outbox"), tmp_path / "alive", threading.Event()
    worker = threading.Thread(target=dispatch.run, args=(DSN("cw_dispatch"), sender, 0.05, stop, heartbeat))
    worker.start()
    try:
        deadline = time.monotonic() + 10
        while status(admin, queued["draft"]) != "sent":
            assert time.monotonic() < deadline
            admin.commit()
            time.sleep(0.05)
    finally:
        stop.set()
        worker.join(10)
    assert not worker.is_alive()
    assert len(list((tmp_path / "outbox").iterdir())) == 1
    assert dispatch.healthy(heartbeat, 0.05)


@pytest.mark.db
def test_a_stop_during_a_send_lets_that_letter_be_marked_before_the_process_ends(queued, admin, tmp_path):  # noqa: F811
    stop = threading.Event()

    class StoppedWhileSending(dispatch.LocalDemoSender):
        def send(self, *args):
            stop.set()  # as SIGTERM arriving mid-send
            super().send(*args)

    dispatch.run(DSN("cw_dispatch"), StoppedWhileSending(tmp_path), 60, stop)  # returns at once after the pass
    admin.commit()
    assert status(admin, queued["draft"]) == "sent"


def test_a_pass_that_cannot_reach_the_database_is_retried_and_signals_no_health(tmp_path):
    heartbeat, stop = tmp_path / "alive", threading.Event()
    unreachable = "host=127.0.0.1 port=1 dbname=x user=cw_dispatch password=x connect_timeout=1"
    dispatch.run(unreachable, dispatch.FakeSender(), 0, stop, heartbeat, passes=2)
    assert not heartbeat.exists() and not dispatch.healthy(heartbeat, 5)


def test_health_is_a_recent_pass(tmp_path):
    heartbeat = tmp_path / "alive"
    assert not dispatch.healthy(heartbeat, 5)  # never reached the database
    heartbeat.touch()
    assert dispatch.healthy(heartbeat, 5)
    old = time.time() - 60
    os.utime(heartbeat, (old, old))
    assert not dispatch.healthy(heartbeat, 5)  # 60 s without a pass, at a 5 s interval


@pytest.mark.parametrize("sender", ["", "smtp"])
def test_the_dispatcher_refuses_to_start_without_the_demo_sender_named(monkeypatch, sender):
    monkeypatch.setenv("CW_SENDER", sender)
    monkeypatch.setattr(dispatch, "run", lambda *a, **k: pytest.fail("started"))
    with pytest.raises(SystemExit, match="CW_SENDER must be 'demo'"):
        dispatch.main([])


def test_the_health_check_exits_by_the_heartbeat(monkeypatch, tmp_path):
    heartbeat = tmp_path / "alive"
    monkeypatch.setenv("CW_DISPATCH_HEARTBEAT", str(heartbeat))
    with pytest.raises(SystemExit) as e:
        dispatch.main(["--check"])
    assert e.value.code == 1
    heartbeat.touch()
    with pytest.raises(SystemExit) as e:
        dispatch.main(["--check"])
    assert e.value.code == 0


@pytest.mark.db
def test_the_run_reports_where_its_letter_is(queued, db, users, admin, tmp_path):  # noqa: F811
    service = Service(db, FakeModel(), HashEmbedder(), postgres_checkpointer(settings().dsn("cw_checkpoint")))
    assert service.status(users["priya"], queued["run"]).letter_status == "queued"
    dispatch.run(DSN("cw_dispatch"), dispatch.LocalDemoSender(tmp_path), 0, threading.Event(), passes=1)
    assert service.status(users["priya"], queued["run"]).letter_status == "sent"
