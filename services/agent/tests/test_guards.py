"""Structural guards: things that must stay true as the code grows."""

from __future__ import annotations

import re
from pathlib import Path

import casewarden

SRC = Path(casewarden.__file__).parent
ADMIN_ALLOWED = {"migrate.py", "seed.py", "evals.py", "config.py"}


def test_only_migrate_seed_and_evals_use_the_admin_connection():
    """The admin role bypasses RLS. Service code (API, MCP, graphs, dispatcher) must never reach for it."""
    users = {
        str(p.relative_to(SRC)) for p in SRC.rglob("*.py") if re.search(r"""dsn\(\s*["']postgres["']""", p.read_text())
    }
    assert users <= ADMIN_ALLOWED, users - ADMIN_ALLOWED


def test_service_code_does_not_import_the_eval_module():
    for p in SRC.rglob("*.py"):
        if p.name != "evals.py":
            assert "evals" not in re.findall(r"from \.+(\w+) import|import casewarden\.(\w+)", p.read_text())


def test_ci_and_the_agent_image_use_the_same_uv():
    """CI tests with the uv the image builds with; the image's tag is updated by Dependabot, CI's pin by hand."""
    from casewarden.config import REPO

    ci = re.search(r'version: "(\d+\.\d+\.\d+)"', (REPO / ".github" / "workflows" / "ci.yml").read_text())
    image = re.search(r"astral-sh/uv:(\d+\.\d+\.\d+)@", (REPO / "deploy" / "agent.Dockerfile").read_text())
    assert ci and image and ci.group(1) == image.group(1)
