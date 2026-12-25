"""Handing a run to a person takes the run's lock (018_handoff_takes_the_run_lock.sql), the one an approval and a
queued letter take, so at the database level they never interleave."""

from __future__ import annotations

import psycopg
import pytest
from test_approvals import case_of, start_run

pytestmark = pytest.mark.db
RUN_LOCK = "SELECT pg_advisory_xact_lock(hashtextextended('run:' || %s::text, 0))"  # app.lock_run's key


def test_a_handoff_waits_for_the_runs_lock(fresh, db, users, admin, admin_dsn):
    run_id = start_run(db, users["sam"], case_of(fresh, users, "maria"))
    with psycopg.connect(admin_dsn) as holder:
        holder.execute(RUN_LOCK, (run_id,))  # as an approval or an enqueue of this run, mid-transaction
        with pytest.raises(psycopg.errors.LockNotAvailable):
            with db.as_user(users["sam"]) as conn:
                conn.execute("SET LOCAL lock_timeout = '300ms'")
                conn.execute("SELECT app.hand_run_to_person(%s)", (run_id,))
        holder.rollback()
    with db.as_user(users["sam"]) as conn:  # once the lock is free, it goes through
        assert conn.execute("SELECT app.hand_run_to_person(%s) AS moved", (run_id,)).fetchone()["moved"]
    admin.commit()
    assert admin.execute("SELECT status FROM app.runs WHERE id = %s", (run_id,)).fetchone()["status"] == "needs_human"


def test_a_closed_run_is_not_handed_over_again(fresh, db, users):
    run_id = start_run(db, users["sam"], case_of(fresh, users, "maria"))
    with db.as_user(users["sam"]) as conn:
        assert conn.execute("SELECT app.hand_run_to_person(%s) AS moved", (run_id,)).fetchone()["moved"]
        assert conn.execute("SELECT app.hand_run_to_person(%s) AS moved", (run_id,)).fetchone()["moved"] is None
