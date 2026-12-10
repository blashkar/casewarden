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
