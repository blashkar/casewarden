"""Starting the stack seeds only an empty database: a second start keeps its runs, letters and audit trail.
Replacing the data is explicit (`casewarden-seed` without --if-empty, as `make reset` and `make e2e` run it)."""

from __future__ import annotations

import pytest
from conftest import WORLD_PATH
from test_approvals import case_of, start_run

from casewarden import seed

pytestmark = pytest.mark.db


def counts(admin, run_id) -> tuple[int, int]:
    admin.commit()
    runs = admin.execute("SELECT count(*) AS n FROM app.runs WHERE id = %s", (run_id,)).fetchone()["n"]
    audit = admin.execute("SELECT count(*) AS n FROM app.audit WHERE action = 'kept_marker'").fetchone()["n"]
    return runs, audit


@pytest.fixture()
def stored_work(fresh, db, users, admin):
    run_id = start_run(db, users["sam"], case_of(fresh, users, "maria"))
    admin.execute("INSERT INTO app.audit (actor, action) VALUES (%s, 'kept_marker')", (users["sam"],))
    admin.commit()
    return run_id


def test_a_start_keeps_the_stored_runs_and_audit_trail(stored_work, admin, capsys):
    seed.main(["--world", str(WORLD_PATH), "--embedder", "hash", "--if-empty"])
    assert "kept" in capsys.readouterr().out
    assert counts(admin, stored_work) == (1, 1)


def test_an_explicit_seed_replaces_the_data(stored_work, admin):
    seed.main(["--world", str(WORLD_PATH), "--embedder", "hash"])
    assert counts(admin, stored_work) == (0, 0)


def test_an_empty_database_is_seeded_at_start(admin_dsn, seeded, monkeypatch):
    """In a database of its own, created empty and migrated, so no other test's data is touched."""
    import psycopg

    from casewarden.migrate import migrate

    name = "casewarden_seed_empty"
    with psycopg.connect(admin_dsn, autocommit=True) as conn:
        conn.execute(f"DROP DATABASE IF EXISTS {name} WITH (FORCE)")
        conn.execute(f"CREATE DATABASE {name}")
    dsn = psycopg.conninfo.make_conninfo(admin_dsn, dbname=name)
    monkeypatch.setenv("CW_DB_NAME", name)  # migrate grants on, and checkpoints into, the configured database
    try:
        migrate(dsn)
        assert seed.seed(WORLD_PATH, "hash", dsn, if_empty=True)  # seeded: counts returned
        assert seed.seed(WORLD_PATH, "hash", dsn, if_empty=True) is None  # now it has data: kept
    finally:
        with psycopg.connect(admin_dsn, autocommit=True) as conn:
            conn.execute(f"DROP DATABASE IF EXISTS {name} WITH (FORCE)")
