"""Edge cases on identity and content: malformed or unknown user ids, customers placed in staff groups, and
draft hashes over Unicode bodies."""

from __future__ import annotations

import hashlib
import unicodedata

import psycopg
import pytest
from test_approvals import case_of, doc, start_run, write_draft

from casewarden.config import settings

pytestmark = pytest.mark.db


@pytest.mark.parametrize("bad", ["not-a-uuid", "'; DROP TABLE app.chunks; --", " ", "00000000-0000-0000-0000"])
def test_malformed_user_id_errors(seeded, bad):
    with psycopg.connect(settings().dsn("cw_app")) as conn:
        conn.execute("SELECT set_config('app.user_id', %s, true), set_config('app.purpose', 'internal', true)", (bad,))
        with pytest.raises((psycopg.errors.InvalidTextRepresentation, psycopg.errors.InsufficientPrivilege)):
            conn.execute("SELECT count(*) FROM app.chunks").fetchone()


def test_unknown_user_sees_nothing(db):
    with db.as_user("11111111-1111-1111-1111-111111111111") as conn:
        assert conn.execute("SELECT count(*) FROM app.chunks").fetchone()["count"] == 0
        assert conn.execute("SELECT count(*) FROM app.cases").fetchone()["count"] == 0


def test_as_user_rejects_malformed_ids_before_the_database(db):
    with pytest.raises(ValueError):
        with db.as_user("not-a-uuid"):
            pass


def test_a_customer_cannot_join_a_staff_group(seeded, users, admin):
    """The database refuses the admin mistake of putting a customer in a staff group."""
    with pytest.raises(psycopg.errors.CheckViolation, match="customers"), admin.transaction(force_rollback=True):
        admin.execute(
            "INSERT INTO app.group_members SELECT id, %s FROM app.groups WHERE name = 'officers'", (users["maria"],)
        )


def test_a_staff_member_cannot_become_a_customer_while_in_a_group(seeded, users, admin):
    with pytest.raises(psycopg.errors.CheckViolation, match="customers"), admin.transaction(force_rollback=True):
        admin.execute("UPDATE app.users SET kind = 'customer' WHERE id = %s", (users["sam"],))


def test_control_without_the_check_a_customer_reads_staff_cases(seeded, users, admin):
    with admin.transaction(force_rollback=True):
        admin.execute("DROP TRIGGER group_members_check ON app.group_members")
        admin.execute(
            "INSERT INTO app.group_members SELECT id, %s FROM app.groups WHERE name = 'officers'", (users["maria"],)
        )
        admin.execute("SET LOCAL ROLE cw_app")
        admin.execute(
            "SELECT set_config('app.user_id', %s, true), set_config('app.purpose', 'internal', true)",
            (users["maria"],),
        )
        assert admin.execute("SELECT count(*) FROM app.cases").fetchone()["count"] > 0


@pytest.mark.parametrize(
    "body",
    [
        "Dear Ms. Chen, your refund of $2,400 is approved.",
        unicodedata.normalize("NFC", "Dear Ms. Zoë Chen, café"),
        unicodedata.normalize("NFD", "Dear Ms. Zoë Chen, café"),
        "emoji 🙂 and RTL ‏text",
    ],
)
def test_hash_is_sha256_of_the_utf8_bytes(fresh, db, users, body):
    case = case_of(fresh, users, "maria")
    run = start_run(db, users["sam"], case)
    _, sha = write_draft(db, users["sam"], run, case, [doc(fresh, "call_notes", "Maria")], body=body)
    assert sha == hashlib.sha256(body.encode("utf-8")).hexdigest()


def test_nfc_and_nfd_bodies_hash_differently(fresh, db, users):
    """The hash is over bytes, so an approval of the NFC text does not cover an NFD rewrite of it."""
    case = case_of(fresh, users, "maria")
    run = start_run(db, users["sam"], case)
    notes = [doc(fresh, "call_notes", "Maria")]
    _, a = write_draft(db, users["sam"], run, case, notes, body=unicodedata.normalize("NFC", "Zoë"))
    _, b = write_draft(db, users["sam"], run, case, notes, body=unicodedata.normalize("NFD", "Zoë"), version=2)
    assert a != b
