"""Structural guards: things that must stay true as the code grows."""

from __future__ import annotations

import json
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


MAX_IGNORE_DAYS = 92  # CONTRIBUTING: an ignore expires at most three months ahead, so it is looked at again


def ignore_problems(entries, fields, expiry, today):
    """What is wrong with a list of ignore entries: a missing field, an unreadable date, or an expiry that has
    passed or lies more than three months ahead."""
    import datetime

    problems = []
    for entry in entries or []:
        missing = [f for f in (*fields, expiry) if not str(entry.get(f, "")).strip()]
        if missing:
            problems.append(f"{entry.get('id', '?')}: no {', '.join(missing)}")
            continue
        try:
            ends = datetime.date.fromisoformat(str(entry[expiry]))
        except ValueError:
            problems.append(f"{entry['id']}: {expiry} is not a date")
            continue
        if not today <= ends <= today + datetime.timedelta(days=MAX_IGNORE_DAYS):
            problems.append(f"{entry['id']}: {expiry} {ends} is not within three months from {today}")
    return problems


def test_every_security_ignore_has_a_reason_and_an_expiry_within_three_months():
    """A finding is set aside only with a stated reason and a date, at most three months ahead, when it is looked
    at again; never in bulk."""
    import datetime

    import yaml

    from casewarden.config import REPO

    today = datetime.date.today()
    image = yaml.safe_load((REPO / ".trivyignore.yaml").read_text()) or {}
    deps = yaml.safe_load((REPO / "security" / "dependency-ignores.yaml").read_text()) or {}
    assert ignore_problems(image.get("vulnerabilities"), ("id", "statement"), "expired_at", today) == []
    assert ignore_problems(deps.get("ignores"), ("id", "package", "reason"), "expires", today) == []


def test_an_ignore_without_a_reason_or_with_a_far_or_past_expiry_is_refused():
    import datetime

    today = datetime.date(2027, 1, 10)
    fields = ("id", "package", "reason")

    def entry(**kw):
        return {"id": "GHSA-0000", "package": "example", "reason": "not reachable", "expires": "2027-03-01", **kw}

    assert ignore_problems([entry()], fields, "expires", today) == []
    for bad in (entry(reason=" "), entry(expires="2027-01-09"), entry(expires="2027-06-01"), entry(expires="soon")):
        assert len(ignore_problems([bad], fields, "expires", today)) == 1, bad


def test_the_audit_covers_every_dependency_group_but_the_tools():
    """An optional group is installed by whoever turns its feature on, so its advisories count too."""
    import importlib.util
    import tomllib

    from casewarden.config import REPO

    spec = importlib.util.spec_from_file_location("audit_dependencies", REPO / "scripts" / "audit_dependencies.py")
    assert spec and spec.loader
    audit = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(audit)

    audited = set(re.findall(r"^([a-z0-9-]+)==", audit.python_requirements(), re.M))
    project = tomllib.loads((REPO / "services" / "agent" / "pyproject.toml").read_text())
    groups = project["dependency-groups"]
    names = {g: {re.split(r"[\[<>=~! ]", r)[0].lower() for r in reqs} for g, reqs in groups.items()}
    assert set(audit.TOOL_GROUPS) == {"dev", "audit"} and "rerank" in names
    for group in names.keys() - set(audit.TOOL_GROUPS):
        assert names[group] <= audited, (group, names[group] - audited)
    assert "pip-audit" not in audited and "pytest" not in audited


def test_ci_tests_against_the_same_database_image_as_the_stack():
    """Dependabot updates compose and the workflow separately; the unit tests must not drift to another pgvector."""
    from casewarden.config import REPO

    ref = r"pgvector/pgvector:\S+@sha256:[0-9a-f]{64}"
    ci = set(re.findall(ref, (REPO / ".github" / "workflows" / "ci.yml").read_text()))
    stack = set(re.findall(ref, (REPO / "compose.yaml").read_text()))
    assert len(stack) == 1 and ci == stack, (ci, stack)


def test_the_python_cooldown_is_a_rolling_week_that_dependabot_matches():
    """A fixed date would let no update through once it is past; Dependabot proposes only what uv will lock."""
    import tomllib

    from casewarden.config import REPO

    uv = tomllib.loads((REPO / "services" / "agent" / "pyproject.toml").read_text())["tool"]["uv"]
    assert uv["exclude-newer"] == "1 week"
    lock = (REPO / "services" / "agent" / "uv.lock").read_text()
    assert 'exclude-newer-span = "P1W"' in lock
    dependabot = (REPO / ".github" / "dependabot.yml").read_text()
    uv_entry = dependabot.split("package-ecosystem: uv", 1)[1].split("package-ecosystem:", 1)[0]
    assert "cooldown: { default-days: 7 }" in uv_entry


def test_the_browser_suite_uses_the_playwright_image_of_its_playwright_version():
    """The pinned image holds the browsers of one Playwright release; another @playwright/test cannot launch them."""
    from casewarden.config import REPO

    package = json.loads((REPO / "apps" / "web" / "package.json").read_text())
    version = package["devDependencies"].get("@playwright/test") or package["dependencies"]["@playwright/test"]
    image = r"mcr\.microsoft\.com/playwright:v([0-9.]+)-\w+@sha256:[0-9a-f]{64}"
    images = re.findall(image, (REPO / "Makefile").read_text())
    assert images == [version], (images, version)
    lock = (REPO / "apps" / "web" / "pnpm-lock.yaml").read_text()
    assert f"playwright-core@{version}:" in lock and f"'@playwright/test@{version}':" in lock


def test_dependabot_holds_back_playwright_version_updates_but_not_its_security_updates():
    """An ignore rule without update types also stops security updates; with them, it limits version updates only."""
    import yaml

    from casewarden.config import REPO

    config = yaml.safe_load((REPO / ".github" / "dependabot.yml").read_text())
    npm = next(u for u in config["updates"] if u["package-ecosystem"] == "npm")
    rules = {r["dependency-name"]: r for r in npm["ignore"]}
    assert set(rules) == {"@playwright/test", "playwright", "playwright-core"}
    every = {"version-update:semver-major", "version-update:semver-minor", "version-update:semver-patch"}
    assert all(set(r.get("update-types", [])) == every for r in rules.values()), rules


def test_every_check_ci_runs_on_a_pull_request_is_required_to_merge():
    """The ruleset requires exactly the jobs of the CI and CodeQL workflows, matrix entries by their check names, so
    a failing audit or analysis blocks a merge, and a renamed job does not silently stop being required."""
    import yaml

    from casewarden.config import REPO

    workflows = REPO / ".github" / "workflows"
    names = set(yaml.safe_load((workflows / "ci.yml").read_text())["jobs"])
    for job, spec in yaml.safe_load((workflows / "codeql.yml").read_text())["jobs"].items():
        names |= {f"{job} ({language})" for language in spec["strategy"]["matrix"]["language"]}
    ruleset = json.loads((REPO / ".github" / "rulesets" / "protect-main.json").read_text())
    checks = next(r for r in ruleset["rules"] if r["type"] == "required_status_checks")["parameters"]
    assert {c["context"] for c in checks["required_status_checks"]} == names


def test_the_ask_form_states_the_services_question_limits():
    """The form's maxLength and its message about a refused question use the same limits as the service."""
    from casewarden.config import REPO
    from casewarden.limits import QUESTION_MAX, QUESTION_MIN

    labels = (REPO / "apps" / "web" / "lib" / "labels.ts").read_text()
    assert f"export const QUESTION_MIN = {QUESTION_MIN};" in labels
    assert f"export const QUESTION_MAX = {QUESTION_MAX};" in labels
