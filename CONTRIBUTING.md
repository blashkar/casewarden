# Contributing

## How changes land

Nothing is pushed to `main` directly. Every change goes on a branch and through a pull request:

1. Branch from `main`, commit, push the branch, open a pull request.
2. CI must pass: `agent`, `web`, `e2e`, `secrets` and `audit`, and the CodeQL analyses `analyze (python)` and
   `analyze (javascript-typescript)`, on a branch up to date with `main`.
3. A maintainer reviews and approves. Pushing new commits dismisses earlier approvals, and every review thread
   must be resolved.
4. The maintainer merges, by squash, so `main` stays linear. Nobody else merges, and auto-merge is off.

`main` cannot be force-pushed or deleted. These rules are the ruleset in
[`.github/rulesets/protect-main.json`](.github/rulesets/protect-main.json). Repository admins may bypass the
approval only through a pull request, never by pushing directly. That is how a sole maintainer merges their own
pull request, since GitHub does not let an author approve their own pull request.

## Before you open a pull request

```sh
make check      # lint, types and tests for the agent service and the web app
make private    # no private data and no review ids in files
```

After changing an API route or a response model (`services/agent/src/casewarden/api_models.py`), run
`uv --directory services/agent run casewarden-openapi`: it rewrites the OpenAPI schema and the web app's types in
`apps/web/lib/api`, and `make check` fails until both are current.

## Security findings

CI fails when an image scan or `make audit` finds a vulnerability with a fixed version. Fix it in this order:

1. Update the dependency or the base image to the fixed version (Dependabot's security update may already do
   it). A Python release less than a week old is outside uv's cooldown: let it in with
   `exclude-newer-package = { <package> = false }` in `services/agent/pyproject.toml`, plus an entry for each
   release it needs that is also newer than a week (`uv lock` names any it cannot find), and remove the entries once
   those releases are a week old.
2. If the finding is in something the image does not need (a package manager, say), remove it from the image.
3. Only if neither is possible yet, or the finding cannot apply here, add an entry with the advisory id (any of its
   aliases matches), the reason and an expiry date at most three months away, which a test checks:
   `.trivyignore.yaml` (`statement`, `expired_at`) for an image, `security/dependency-ignores.yaml` (`package`,
   `reason`, `expires`) for a dependency. An expired entry fails the build again, so it is looked at again.

Findings with no fix yet are reported, not failed. A high or critical one still needs a decision: whether it is
reachable from untrusted input, and if not, why, recorded in SECURITY.md ("Known advisories without a fix") with a
date to look at it again.

Results in the README come from `casewarden-eval` runs; their reports and rows stay local (`evals/results` and
`evals/runs` are not committed).
Code, tests and documents describe the design as it is. Review issue ids and the story of how a change came
about go in the pull request and commit messages; `make private` fails on them.
Data in this repository is synthetic. Do not add real customer data, credentials, or details of your own machine.
