#!/bin/sh
# Fails when tracked files (or, with --staged, the staged changes) contain a review issue id (R4, R29e) or
# wording about how a design came about rather than what it is. Files describe the design as it is; review ids
# and the history of a change belong in pull requests and commit messages.
set -eu
ids='(^|[^A-Za-z0-9_/.-])R[0-9]{1,2}[a-z]?([^A-Za-z0-9_]|$)'
history='[Rr]eview found|[Aa]n earlier draft|[Aa] second review|was replaced|\(reopened\)|reopened\)|[Ff]ixes R[0-9]|[Ff]ound in review|[Ff]ound (by|during|after) (a |the )?review'
self=':(exclude)scripts/check-review-ids.sh'
test=':(exclude)scripts/check-review-ids-test.sh'
if [ "${1:-}" = "--staged" ]; then
  bad=$(git diff --cached -U0 --no-color -- . "$self" "$test" | grep '^+' | grep -v '^+++' | cut -c2- \
    | grep -E "$ids|$history" || true)
else
  bad=$(git grep -n -I -E "$ids|$history" -- . "$self" "$test" || true)
fi
if [ -n "$bad" ]; then
  echo "check-review-ids: review ids or review history found (keep them in the PR or commit message):" >&2
  printf '%s\n' "$bad" | cut -c1-200 >&2
  exit 1
fi
