"""Structural guards: things that must stay true as the code grows."""

from __future__ import annotations

import re
from pathlib import Path

import casewarden

SRC = Path(casewarden.__file__).parent
ADMIN_ALLOWED = {"migrate.py", "seed.py", "evals.py", "injection.py", "config.py"}
STUDIES = {"evals", "injection"}  # read as the admin; service code never imports them


def test_only_migrate_seed_and_evals_use_the_admin_connection():
    """The admin role bypasses RLS. Service code (API, MCP, graphs, dispatcher) must never reach for it."""
    users = {
        str(p.relative_to(SRC)) for p in SRC.rglob("*.py") if re.search(r"""dsn\(\s*["']postgres["']""", p.read_text())
    }
    assert users <= ADMIN_ALLOWED, users - ADMIN_ALLOWED


def test_service_code_does_not_import_the_study_modules():
    for p in SRC.rglob("*.py"):
        if p.stem not in STUDIES:
            imported = {
                name
                for pair in re.findall(r"from \.+(\w+) import|import casewarden\.(\w+)", p.read_text())
                for name in pair
                if name
            }
            assert not imported & STUDIES, (p.name, imported & STUDIES)


def test_ci_and_the_agent_image_use_the_same_uv():
    """CI tests with the uv the image builds with; the image's tag is updated by Dependabot, CI's pin by hand."""
    from casewarden.config import REPO

    ci = set(re.findall(r'version: "(\d+\.\d+\.\d+)"', (REPO / ".github" / "workflows" / "ci.yml").read_text()))
    image = re.search(r"astral-sh/uv:(\d+\.\d+\.\d+)@", (REPO / "deploy" / "agent.Dockerfile").read_text())
    assert image and ci == {image.group(1)}


def test_the_release_version_is_the_same_everywhere():
    """The agent package, the web package, the API's OpenAPI document and the latest CHANGELOG release agree."""
    import json
    import tomllib

    from casewarden.config import REPO

    agent = tomllib.loads((REPO / "services" / "agent" / "pyproject.toml").read_text())["project"]["version"]
    web = json.loads((REPO / "apps" / "web" / "package.json").read_text())["version"]
    api = re.search(r'FastAPI\([^)]*version="([^"]+)"', (SRC / "api.py").read_text())
    released = re.search(r"^## \[(\d+\.\d+\.\d+)\]", (REPO / "CHANGELOG.md").read_text(), re.M)
    assert api and released
    assert agent == web == api.group(1) == released.group(1)


def test_the_committed_api_schema_and_web_types_are_current():
    """apps/web/lib/api holds the API's OpenAPI schema and the web app's types generated from it. A route or response
    model change must regenerate both, with `casewarden-openapi`."""
    from casewarden.api import generated_api_files

    for path, text in generated_api_files().items():
        assert path.read_text() == text, f"{path.name} is out of date: run casewarden-openapi"


def test_the_web_waits_longer_than_a_step_may_run():
    """The step budget is one setting, CW_STEP_BUDGET_SECONDS: the service stops starting model calls at it and the
    web app waits it plus a margin. Their defaults must agree, and the margin must be positive."""
    from casewarden.config import REPO, STEP_BUDGET_SECONDS, settings

    agent_ts = (REPO / "apps" / "web" / "lib" / "agent.ts").read_text()
    web_default = re.search(r"export const STEP_BUDGET_SECONDS = (\d+);", agent_ts)
    margin = re.search(r"export const MARGIN_SECONDS = (\d+);", agent_ts)
    assert web_default and margin
    assert int(web_default.group(1)) == STEP_BUDGET_SECONDS and int(margin.group(1)) > 0
    assert 'setting("CW_STEP_BUDGET_SECONDS"' in agent_ts
    assert settings().step_budget > 0


def test_every_security_ignore_has_a_reason_and_an_expiry():
    """A finding is set aside only with a stated reason and a date when it is looked at again, never in bulk."""
    import datetime

    import yaml

    from casewarden.config import REPO

    image = yaml.safe_load((REPO / ".trivyignore.yaml").read_text()) or {}
    for entry in image.get("vulnerabilities") or []:
        assert entry.get("id") and str(entry.get("statement", "")).strip(), entry
        datetime.date.fromisoformat(str(entry["expired_at"]))
    deps = yaml.safe_load((REPO / "security" / "dependency-ignores.yaml").read_text()) or {}
    for entry in deps.get("ignores") or []:
        assert all(str(entry.get(f, "")).strip() for f in ("id", "package", "reason")), entry
        datetime.date.fromisoformat(str(entry["expires"]))
