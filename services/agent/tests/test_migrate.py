"""Migrations are rewritten in place before v0.1 (ADR-0005); a changed applied file must stop migrate loudly."""

from __future__ import annotations

import shutil

import pytest

from casewarden.migrate import MIGRATIONS, MigrationChanged, apply

pytestmark = pytest.mark.db


def test_unchanged_migrations_apply_nothing(admin, seeded):
    with admin.transaction(force_rollback=True):
        assert apply(admin) == []


def test_a_changed_applied_migration_stops_migrate(admin, seeded, tmp_path):
    for f in MIGRATIONS.glob("*.sql"):
        shutil.copy(f, tmp_path / f.name)
    (tmp_path / "001_schema.sql").write_text((tmp_path / "001_schema.sql").read_text() + "\n-- edited\n")
    with pytest.raises(MigrationChanged, match="001_schema.sql changed"), admin.transaction(force_rollback=True):
        apply(admin, tmp_path)


def test_a_new_migration_may_replace_a_definer_function_and_cw_acl_still_owns_them_all(admin, seeded, tmp_path):
    for f in MIGRATIONS.glob("*.sql"):
        shutil.copy(f, tmp_path / f.name)
    (tmp_path / "999_replace.sql").write_text(
        """CREATE OR REPLACE FUNCTION app.is_manager(who uuid) RETURNS boolean
           LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
               SELECT EXISTS (SELECT 1 FROM app.group_members gm JOIN app.groups g ON g.id = gm.group_id
                              WHERE gm.user_id = who AND g.name = 'managers')
           $$;"""
    )
    with admin.transaction(force_rollback=True):
        assert apply(admin, tmp_path) == ["999_replace.sql"]
        owners = admin.execute(
            """SELECT DISTINCT pg_get_userbyid(p.proowner) AS owner FROM pg_proc p
               JOIN pg_namespace n ON n.oid = p.pronamespace WHERE n.nspname = 'app' AND p.prosecdef"""
        ).fetchall()
        assert [r["owner"] for r in owners] == ["cw_acl"]
