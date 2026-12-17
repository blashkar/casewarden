# Contributing

## How changes land

Nothing is pushed to `main` directly. Every change goes on a branch and through a pull request:

1. Branch from `main`, commit, push the branch, open a pull request.
2. CI must pass: `agent`, `web`, `e2e` and `secrets`, on a branch up to date with `main`.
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

Results in the README come from `casewarden-eval` runs; their reports and rows stay local (`evals/results` and
`evals/runs` are not committed).
Code, tests and documents describe the design as it is. Review issue ids and the story of how a change came
about go in the pull request and commit messages; `make private` fails on them.
Data in this repository is synthetic. Do not add real customer data, credentials, or details of your own machine.
