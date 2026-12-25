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
