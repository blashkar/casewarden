"""A case has one complaint (017_one_complaint_per_case.sql), and confirming facts changes exactly that one or
nothing at all."""

from __future__ import annotations

import uuid
from datetime import date

import psycopg
import pytest

from casewarden.checkpoints import postgres_checkpointer
from casewarden.config import settings
from casewarden.embed import HashEmbedder
from casewarden.models import FakeModel
from casewarden.service import NotFound, Service

pytestmark = pytest.mark.db
SECOND = "INSERT INTO app.complaints (id, case_id, body, received_on) VALUES (%s, %s, 'a second complaint', %s)"


def maria_case(fresh, users) -> str:
    return next(c for c in fresh["cases"] if c["customer_id"] == users["maria"])["id"]


def test_the_database_refuses_a_second_complaint_for_a_case(fresh, users, admin):
    with pytest.raises(psycopg.errors.UniqueViolation, match="complaints_one_per_case"):
        admin.execute(SECOND, (uuid.uuid4(), maria_case(fresh, users), date(2026, 9, 21)))
    admin.rollback()


def test_confirming_facts_changes_nothing_unless_it_changes_exactly_one_complaint(db, fresh, users, admin):
    """With the constraint lifted for this test, a case is given two complaints: the update reaches both, so it is
    refused and rolled back, and neither complaint changes."""
    case = maria_case(fresh, users)
    service = Service(db, FakeModel(), HashEmbedder(), postgres_checkpointer(settings().dsn("cw_checkpoint")))
    run_id = service.start_complaint(users["sam"], case).run_id
    admin.execute("ALTER TABLE app.complaints DROP CONSTRAINT complaints_one_per_case")
    admin.execute(SECOND, (uuid.uuid4(), case, date(2026, 9, 21)))
    admin.commit()
    try:
        before = admin.execute(
            "SELECT id, confirmed_type, facts_version FROM app.complaints WHERE case_id = %s ORDER BY id", (case,)
        ).fetchall()
        with pytest.raises(NotFound):
            service.confirm_facts(users["sam"], run_id, "account_fees", date(2026, 9, 1))
        admin.commit()
        after = admin.execute(
            "SELECT id, confirmed_type, facts_version FROM app.complaints WHERE case_id = %s ORDER BY id", (case,)
        ).fetchall()
        assert len(before) == 2 and after == before
    finally:
        admin.rollback()
        admin.execute("DELETE FROM app.complaints WHERE body = 'a second complaint'")
        admin.execute("ALTER TABLE app.complaints ADD CONSTRAINT complaints_one_per_case UNIQUE (case_id)")
        admin.commit()


def forced(conn) -> bool:
    return conn.execute("SELECT relforcerowsecurity FROM pg_class WHERE oid = 'app.complaints'::regclass").fetchone()[0]


def test_migrating_a_database_with_two_complaints_for_a_case_names_the_case(admin_dsn, seeded, monkeypatch, tmp_path):
    """In a database of its own, migrated up to 016 and seeded, a case is given a second complaint; 017 then refuses
    with the case's id, and once the duplicate is gone it applies. Row-level security is forced on complaints
    throughout."""
    import shutil

    from conftest import WORLD_PATH

    from casewarden.migrate import MIGRATIONS, apply, create_roles
    from casewarden.seed import seed

    name = "casewarden_duplicate_complaints"
    with psycopg.connect(admin_dsn, autocommit=True) as conn:
        conn.execute(f"DROP DATABASE IF EXISTS {name} WITH (FORCE)")
        conn.execute(f"CREATE DATABASE {name}")
    monkeypatch.setenv("CW_DB_NAME", name)
    dsn = psycopg.conninfo.make_conninfo(admin_dsn, dbname=name)
    # Up to 016, then up to 017: later migrations never enter this test.
    before_017, through_017 = tmp_path / "before", tmp_path / "through"
    before_017.mkdir()
    through_017.mkdir()
    for path in sorted(MIGRATIONS.glob("*.sql")):
        if path.name < "017":
            shutil.copy(path, before_017)
        if path.name < "018":
            shutil.copy(path, through_017)
    try:
        with psycopg.connect(dsn) as conn:
            with conn.transaction():
                create_roles(conn)
                apply(conn, before_017)
        seed(WORLD_PATH, "hash", dsn)
        with psycopg.connect(dsn) as conn:
            case = conn.execute("SELECT case_id FROM app.complaints LIMIT 1").fetchone()[0]
            conn.execute(SECOND, (uuid.uuid4(), case, date(2026, 9, 21)))
            conn.commit()
            with pytest.raises(psycopg.errors.RaiseException, match=f"case {case} has more than one complaint"):
                with conn.transaction():
                    apply(conn, through_017)
            assert forced(conn)
            conn.execute("DELETE FROM app.complaints WHERE body = 'a second complaint'")
            conn.commit()
            with conn.transaction():
                assert apply(conn, through_017) == ["017_one_complaint_per_case.sql"]
            assert forced(conn)
            assert conn.execute("SELECT 1 FROM pg_constraint WHERE conname = 'complaints_one_per_case'").fetchone()
    finally:
        with psycopg.connect(admin_dsn, autocommit=True) as conn:
            conn.execute(f"DROP DATABASE IF EXISTS {name} WITH (FORCE)")
