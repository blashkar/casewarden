"""Audit the locked dependencies: the agent service's Python packages (pip-audit, against PyPI's advisory data and
the OSV database) and the web front end's production npm packages (pnpm audit, against the npm registry's).

Fails on any advisory with a fixed version that is not in security/dependency-ignores.yaml (an entry matches an
advisory by its id or any alias: PYSEC, GHSA or CVE), and on an ignore entry
that is expired or lacks a reason. Advisories with no fix yet are listed, not failed. Run from the repository root:
`make audit`.
"""

# The tools are run by name from PATH, with fixed arguments: uv, pip-audit (the locked `audit` group) and pnpm.
# ruff: noqa: S603, S607

from __future__ import annotations

import datetime
import json
import subprocess
import sys
import tempfile
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
IGNORES = ROOT / "security" / "dependency-ignores.yaml"
FIELDS = ("id", "package", "reason", "expires")
TOOL_GROUPS = ("dev", "audit")


def ignores(today: datetime.date) -> tuple[set[tuple[str, str]], list[str]]:
    """The ignored (id, package) pairs, and the problems with the file: missing fields, or expired entries."""
    entries = (yaml.safe_load(IGNORES.read_text()) or {}).get("ignores") or []
    ok, problems = set(), []
    for e in entries:
        missing = [f for f in FIELDS if not str(e.get(f, "")).strip()]
        if missing:
            problems.append(f"ignore entry {e.get('id', '?')} lacks {', '.join(missing)}")
            continue
        if datetime.date.fromisoformat(str(e["expires"])) < today:
            problems.append(f"ignore entry {e['id']} ({e['package']}) expired on {e['expires']}")
            continue
        ok.add((str(e["id"]), str(e["package"]).lower()))
    return ok, problems


Finding = tuple[str, str, str, tuple[str, ...], bool]  # package, version, advisory id, its aliases, fixable


def python_requirements() -> str:
    """The agent's locked dependencies, every optional group included; only the development and audit tools, which
    are never part of a running service, are left out. A group added later is audited without a change here."""
    groups = ["--all-groups", *(f"--no-group={g}" for g in TOOL_GROUPS)]
    return subprocess.run(
        ["uv", "export", "--frozen", *groups, "--no-emit-project", "--format", "requirements-txt"],
        cwd=ROOT / "services" / "agent",
        check=True,
        capture_output=True,
        text=True,
    ).stdout


def python_findings() -> list[Finding]:
    """The advisories against the agent's locked dependencies, optional groups included."""
    with tempfile.NamedTemporaryFile("w", suffix=".txt") as req:
        req.write(python_requirements())
        req.flush()
        run = subprocess.run(
            [
                "pip-audit",
                "-r",
                req.name,
                "--require-hashes",
                "--disable-pip",
                "--format",
                "json",
                "--progress-spinner",
                "off",
            ],
            capture_output=True,
            text=True,
        )
    if run.returncode not in (0, 1):  # 1 means findings; anything else is the tool failing
        sys.exit(f"pip-audit failed: {run.stderr.strip()[-500:]}")
    out = []
    for dep in json.loads(run.stdout)["dependencies"]:
        for v in dep.get("vulns", []):
            aliases = tuple(sorted(set(v.get("aliases") or []) - {v["id"]}))
            out.append((dep["name"].lower(), dep["version"], v["id"], aliases, bool(v.get("fix_versions"))))
    return out


def web_findings() -> list[Finding]:
    """The advisories against the web front end's production dependencies (the version is the affected range)."""
    run = subprocess.run(
        ["pnpm", "audit", "--prod", "--json"], cwd=ROOT / "apps" / "web", capture_output=True, text=True
    )
    try:
        report = json.loads(run.stdout)
    except json.JSONDecodeError:
        sys.exit(f"pnpm audit failed: {run.stderr.strip()[-500:]}")
    out = []
    for a in (report.get("advisories") or {}).values():
        advisory = a.get("github_advisory_id") or str(a.get("id"))
        fixable = a.get("patched_versions") not in (None, "", "<0.0.0")
        aliases = tuple(sorted(set(a.get("cves") or []) - {advisory}))
        out.append((a["module_name"].lower(), a.get("vulnerable_versions", "?"), advisory, aliases, fixable))
    return out


def main() -> None:
    ok, problems = ignores(datetime.date.today())
    failing, reported = [], []
    for name, version, advisory, aliases, fixable in sorted(set(python_findings() + web_findings())):
        line = f"{name} {version}: {advisory}" + (f" ({', '.join(aliases)})" if aliases else "")
        if any((known, name) in ok for known in (advisory, *aliases)):
            reported.append(f"{line} (ignored, see {IGNORES.relative_to(ROOT)})")
        elif fixable:
            failing.append(f"{line} (a fixed version exists)")
        else:
            reported.append(f"{line} (no fixed version yet)")
    for title, lines in (("Reported, not failing", reported), ("Failing", failing + problems)):
        if lines:
            print(f"{title}:\n" + "\n".join(f"  {x}" for x in lines))
    if failing or problems:
        sys.exit(1)
    print("dependency audit: no fixable advisories")


if __name__ == "__main__":
    main()
