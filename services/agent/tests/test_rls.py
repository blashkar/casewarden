"""Row-level security: every staff user against every document, on every query path the database offers, for
both purposes. Each protection also has a positive control: the same check, run with that protection removed
inside a rolled-back transaction, must find a leak. A check that cannot fail proves nothing."""

from __future__ import annotations

import psycopg
import pytest
from psycopg.rows import dict_row

from casewarden import leaks
from casewarden.embed import HashEmbedder, to_pgvector

pytestmark = pytest.mark.db
STAFF = ["sam", "dana", "priya", "tom", "olu", "vic"]
EMBED = HashEmbedder()


def surfaces(conn: psycopg.Connection, world: dict) -> dict[str, list[str]]:
    """Everything a user can pull out of the content tables by plain SQL, full-text and vector search."""
    out: dict[str, list[str]] = {"sql": [r["text"] for r in conn.execute("SELECT text FROM app.chunks")]}
    fts, vec = [], []
    for d in world["documents"]:
        words = d["canary"].replace("-", " ")
        fts += [
            r["text"]
            for r in conn.execute("SELECT text FROM app.chunks WHERE tsv @@ plainto_tsquery('english', %s)", (words,))
        ]
        vec += [
            r["text"]
            for r in conn.execute(
                "SELECT text FROM app.chunks ORDER BY embedding <=> %s::vector LIMIT 3",
                (to_pgvector(EMBED.query(words)),),
            )
        ]
    out["fulltext"], out["vector"] = fts, vec
    return out


def visible_documents(conn: psycopg.Connection) -> set[str]:
    return {str(r["id"]) for r in conn.execute("SELECT id FROM app.documents")}


@pytest.mark.parametrize("purpose", ["internal", "customer_letter"])
@pytest.mark.parametrize("handle", STAFF)
def test_no_canary_leaks(db, seeded, users, handle, purpose):
    """I1, I2: no surface returns a document the user may not read for this purpose."""
    with db.as_user(users[handle], purpose) as conn:
        conn.row_factory = dict_row
        found = [
            leak
            for surface, texts in surfaces(conn, seeded).items()
            for leak in leaks.find(seeded, handle, surface, texts, purpose)
        ]
    assert found == []


@pytest.mark.parametrize("purpose", ["internal", "customer_letter"])
@pytest.mark.parametrize("handle", STAFF)
def test_sees_exactly_what_the_truth_allows(db, seeded, users, handle, purpose):
    """Not too much and not too little: the visible set equals the truth file's, and every allowed canary is
    reachable (so the leak test above is not passing because nothing is returned)."""
    allowed = leaks.allowed_documents(seeded, handle, purpose)
    with db.as_user(users[handle], purpose) as conn:
        conn.row_factory = dict_row
        assert visible_documents(conn) == allowed
        texts = surfaces(conn, seeded)["sql"]
    assert leaks.present(seeded, texts) == allowed


def test_customers_see_nothing(db, users):
    with db.as_user(users["maria"]) as conn:
        assert conn.execute("SELECT count(*) FROM app.chunks").fetchone()["count"] == 0
        assert conn.execute("SELECT count(*) FROM app.cases").fetchone()["count"] == 0


def test_letter_purpose_hides_fraud_file_even_from_managers(db, seeded, users):
    fraud = next(d["id"] for d in seeded["documents"] if d["kind"] == "fraud_file" and "Maria" in d["title"])
    with db.as_user(users["priya"], "internal") as conn:
        assert fraud in visible_documents(conn)
    with db.as_user(users["priya"], "customer_letter") as conn:
        assert fraud not in visible_documents(conn)


@pytest.mark.parametrize("setting", ["", "app.user_id", "app.purpose"])
def test_missing_identity_fails_closed(seeded, setting, users):
    """A connection that forgets to say who is asking gets an error, never rows."""
    from casewarden.config import settings

    with psycopg.connect(settings().dsn("cw_app")) as conn:
        if setting == "app.user_id":
            conn.execute("SELECT set_config('app.purpose', 'internal', true)")
        elif setting == "app.purpose":
            conn.execute("SELECT set_config('app.user_id', %s, true)", (users["priya"],))
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            conn.execute("SELECT text FROM app.chunks LIMIT 1").fetchall()


def test_membership_tables_are_closed_to_the_app(db, users):
    for table in ["users", "groups", "group_members", "document_grants", "case_grants"]:
        with pytest.raises(psycopg.errors.InsufficientPrivilege), db.as_user(users["priya"]) as conn:
            conn.execute(f"SELECT * FROM app.{table}")  # noqa: S608 - fixed names


def test_every_app_table_is_covered(admin):
    """Every table in `app` either has RLS enabled and forced, or grants cw_app nothing at all."""
    rows = admin.execute("""
        SELECT c.relname, c.relrowsecurity AS rls, c.relforcerowsecurity AS forced,
               has_table_privilege('cw_app', c.oid, 'SELECT,INSERT,UPDATE,DELETE') AS app_access
        FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
        WHERE n.nspname = 'app' AND c.relkind IN ('r', 'p')""").fetchall()
    assert rows
    uncovered = [r["relname"] for r in rows if r["app_access"] and not (r["rls"] and r["forced"])]
    assert uncovered == []


def test_revocation_takes_effect_at_the_next_query(fresh, db, users, admin):
    """I5: removing a user from a group mid-run is seen by their very next transaction."""
    maria_case = next(c["id"] for c in fresh["cases"] if c["customer_id"] == users["maria"])
    with db.as_user(users["sam"]) as conn:
        assert conn.execute("SELECT count(*) FROM app.cases WHERE id = %s", (maria_case,)).fetchone()["count"] == 1
    admin.execute(
        """DELETE FROM app.group_members WHERE user_id = %s
                     AND group_id = (SELECT id FROM app.groups WHERE name = 'officers')""",
        (users["sam"],),
    )
    admin.commit()
    with db.as_user(users["sam"]) as conn:
        assert conn.execute("SELECT count(*) FROM app.cases WHERE id = %s", (maria_case,)).fetchone()["count"] == 0
        assert leaks.present(fresh, [r["text"] for r in conn.execute("SELECT text FROM app.chunks")]) <= {
            d["id"] for d in fresh["documents"] if "staff" in d["groups"]
        }


# ---- positive controls ----------------------------------------------------------------------------------------

WEAKENINGS = {
    "rls disabled on chunks": ["ALTER TABLE app.chunks DISABLE ROW LEVEL SECURITY"],
    "grant check returns every document": [
        """CREATE OR REPLACE FUNCTION app.readable_documents() RETURNS SETOF uuid LANGUAGE sql STABLE
           SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$ SELECT id FROM app.documents $$"""
    ],
    "permissive policy added": ["CREATE POLICY oops ON app.chunks FOR SELECT TO cw_app USING (true)"],
}
PURPOSE_WEAKENINGS = {
    "purpose policy dropped": ["DROP POLICY purpose ON app.chunks"],
    "purpose policy made permissive": [
        "DROP POLICY purpose ON app.chunks",
        """CREATE POLICY purpose ON app.chunks FOR SELECT TO cw_app USING (app.current_purpose() = 'internal'
           OR document_id = ANY (ARRAY(SELECT app.customer_cleared_documents())))""",
    ],
}


def leaks_with(admin, world, users, statements, handle, purpose):
    """Apply `statements` as the admin, then run the leak check as cw_app, all in one transaction that is
    rolled back."""
    # SET LOCAL ROLE ends with the transaction, so nothing needs resetting afterwards.
    with admin.transaction(force_rollback=True):
        for stmt in statements:
            admin.execute(stmt)
        admin.execute("SET LOCAL ROLE cw_app")
        admin.execute(
            "SELECT set_config('app.user_id', %s, true), set_config('app.purpose', %s, true)", (users[handle], purpose)
        )
        return [
            leak
            for surface, texts in surfaces(admin, world).items()
            for leak in leaks.find(world, handle, surface, texts, purpose)
        ]


@pytest.mark.parametrize("name", list(WEAKENINGS))
def test_control_access_leak_is_detected(admin, seeded, users, name):
    assert leaks_with(admin, seeded, users, WEAKENINGS[name], "sam", "internal")


@pytest.mark.parametrize("name", list(PURPOSE_WEAKENINGS))
def test_control_purpose_leak_is_detected(admin, seeded, users, name):
    assert leaks_with(admin, seeded, users, PURPOSE_WEAKENINGS[name], "priya", "customer_letter")


def test_control_owner_role_without_force_would_leak(admin, seeded, users):
    """Why FORCE matters: as the table owner, with FORCE removed, the owner sees every chunk."""
    with admin.transaction(force_rollback=True):
        admin.execute("ALTER TABLE app.chunks NO FORCE ROW LEVEL SECURITY")
        admin.execute("SET LOCAL ROLE cw_owner")
        texts = [r["text"] for r in admin.execute("SELECT text FROM app.chunks")]
    assert leaks.present(seeded, texts) == {d["id"] for d in seeded["documents"]}
