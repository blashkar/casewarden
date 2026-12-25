"""Browser sessions kept on the server (docs/adr/0014): logging out ends a session at once wherever its cookie was
copied; idle and too-old sessions end on the server; a new id at every sign-in; only a hash at rest."""

from __future__ import annotations

import hashlib

import psycopg
import pytest
from agent_keys import SIGNING, VERIFY
from fastapi.testclient import TestClient

from casewarden.api import create_app
from casewarden.checkpoints import postgres_checkpointer
from casewarden.config import settings
from casewarden.embed import HashEmbedder
from casewarden.models import FakeModel
from casewarden.service import Service
from casewarden.tokens import sign

pytestmark = pytest.mark.db


@pytest.fixture()
def admin_now(admin_dsn):
    """The admin, committing each statement at once, so a test's change is visible to the service and holds no lock."""
    from psycopg.rows import dict_row

    with psycopg.connect(admin_dsn, autocommit=True, row_factory=dict_row) as conn:
        yield conn


@pytest.fixture()
def client(db, fresh):
    service = Service(db, FakeModel(), HashEmbedder(), postgres_checkpointer(settings().dsn("cw_checkpoint")))
    return TestClient(create_app(service, VERIFY))


def auth(user_id: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {sign(user_id, SIGNING)}"}


def start(client, user_id: str) -> str:
    r = client.post("/sessions", headers=auth(user_id))
    assert r.status_code == 201
    return r.json()["session_id"]


def live(client, user_id: str, session_id: str) -> bool:
    r = client.post("/sessions/check", json={"session_id": session_id}, headers=auth(user_id))
    assert r.status_code in (204, 401), r.text
    return r.status_code == 204


def test_logging_out_ends_the_session_at_once_wherever_it_was_copied(client, users):
    sam = users["sam"]
    session = start(client, sam)
    copied = str(session)  # the same cookie, in another browser
    assert live(client, sam, session) and live(client, sam, copied)
    assert client.post("/sessions/end", json={"session_id": session}, headers=auth(sam)).status_code == 204
    assert not live(client, sam, copied)


def test_every_sign_in_gets_a_new_id_of_at_least_128_random_bits(client, users):
    first, second = start(client, users["sam"]), start(client, users["sam"])
    assert first != second and len(first) >= 43  # 32 bytes from the OS CSPRNG, base64url: 256 bits
    assert live(client, users["sam"], first) and live(client, users["sam"], second)


def test_a_session_works_only_for_the_user_it_was_issued_to(client, users):
    session = start(client, users["sam"])
    assert not live(client, users["priya"], session)
    assert live(client, users["sam"], session)


def test_an_id_the_server_never_issued_is_refused(client, users):
    assert not live(client, users["sam"], "A" * 43)


def test_an_idle_session_ends_on_the_server(client, users, admin_now):
    session = start(client, users["sam"])
    digest = hashlib.sha256(session.encode()).digest()
    admin_now.execute(
        "UPDATE app.web_sessions SET last_seen = now() - interval '31 minutes' WHERE id_hash = %s", (digest,)
    )
    assert not live(client, users["sam"], session)
    assert admin_now.execute("SELECT 1 FROM app.web_sessions WHERE id_hash = %s", (digest,)).fetchone() is None


def test_a_session_ends_at_its_absolute_lifetime_however_it_is_used(client, users, admin_now):
    session = start(client, users["sam"])
    digest = hashlib.sha256(session.encode()).digest()
    row = admin_now.execute(
        "SELECT expires_at - created_at AS lifetime FROM app.web_sessions WHERE id_hash = %s", (digest,)
    ).fetchone()
    assert row["lifetime"].total_seconds() == 8 * 3600
    admin_now.execute(  # eight hours later, used a moment ago
        "UPDATE app.web_sessions SET created_at = now() - interval '8 hours 1 second',"
        " expires_at = now() - interval '1 second', last_seen = now() WHERE id_hash = %s",
        (digest,),
    )
    assert not live(client, users["sam"], session)


def test_using_a_session_keeps_it_alive(client, users, admin_now):
    session = start(client, users["sam"])
    digest = hashlib.sha256(session.encode()).digest()
    admin_now.execute(
        "UPDATE app.web_sessions SET last_seen = now() - interval '29 minutes' WHERE id_hash = %s", (digest,)
    )
    assert live(client, users["sam"], session)
    seen = admin_now.execute("SELECT now() - last_seen AS ago FROM app.web_sessions WHERE id_hash = %s", (digest,))
    assert seen.fetchone()["ago"].total_seconds() < 60


def test_logging_out_everywhere_ends_only_that_users_sessions(client, users):
    sam = [start(client, users["sam"]) for _ in range(3)]
    priya = start(client, users["priya"])
    r = client.post("/sessions/end-all", headers=auth(users["sam"]))
    assert r.status_code == 200 and r.json() == {"ended": 3}
    assert not any(live(client, users["sam"], s) for s in sam)
    assert live(client, users["priya"], priya)


def test_only_a_hash_of_the_id_is_stored(client, users, admin_now):
    session = start(client, users["sam"])
    rows = admin_now.execute("SELECT * FROM app.web_sessions").fetchall()
    assert any(r["id_hash"] == hashlib.sha256(session.encode()).digest() for r in rows)
    dumped = repr(rows)
    assert session not in dumped and session.encode() not in b"".join(bytes(r["id_hash"]) for r in rows)


def test_the_app_role_reaches_sessions_only_through_its_functions(db, users):
    with db.as_user(users["sam"]) as conn, pytest.raises(psycopg.errors.InsufficientPrivilege):
        conn.execute("SELECT * FROM app.web_sessions")


@pytest.mark.parametrize("session_id", ["", "short", "x" * 65, "has spaces in it and is long enough to pass length"])
def test_a_malformed_session_id_is_refused_before_the_database(client, users, session_id):
    r = client.post("/sessions/check", json={"session_id": session_id}, headers=auth(users["sam"]))
    assert r.status_code == 422


def test_session_routes_need_a_token(client):
    assert client.post("/sessions").status_code == 401
    assert client.post("/sessions/check", json={"session_id": "A" * 43}).status_code == 401


@pytest.mark.parametrize("hours", [2, 12])
def test_a_new_session_reports_its_lifetime_for_the_cookie(db, fresh, users, hours):
    """The web server's cookie expires when the session does, whatever CW_SESSION_HOURS says, above or below 8."""
    from casewarden.service import SessionPolicy

    service = Service(
        db,
        FakeModel(),
        HashEmbedder(),
        postgres_checkpointer(settings().dsn("cw_checkpoint")),
        sessions=SessionPolicy(30 * 60, hours * 3600),
    )
    r = TestClient(create_app(service, VERIFY)).post("/sessions", headers=auth(users["sam"]))
    assert (r.status_code, r.json()["expires_in"]) == (201, hours * 3600)
