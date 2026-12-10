#!/bin/sh
# Tests for check-review-ids.sh: run it on staged files in a throwaway repo.
set -eu
here=$(cd "$(dirname "$0")" && pwd)
tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT
cd "$tmp" && git init -q && mkdir scripts && cp "$here/check-review-ids.sh" scripts/
fail=0
expect() {  # expect pass|fail "content"
  printf '%s\n' "$2" > case.txt && git add case.txt
  if scripts/check-review-ids.sh --staged >/dev/null 2>&1; then got=pass; else got=fail; fi
  git rm -q --cached case.txt
  if [ "$got" != "$1" ]; then echo "FAIL: expected $1 for: $2"; fail=1; fi
}
expect fail '# R4: the as-of date is the confirmed one'
expect fail 'An ablation table (R29e).'
expect fail 'Review found the confirmation unprotected.'
expect fail '"""Fixes R1: two dispatchers."""'
expect fail 'An earlier draft named card disputes.'
expect fail 'Letter rules found in review: one letter per run.'
expect fail 'the cross-case links found during review'
expect pass 'A rule that lives in review comments is not enforced.'
expect pass 'The as-of date is the one a person confirmed.'
expect pass 'ADR-0002 and answer_v4 at nDCG@6, k=60, uv run --group rerank'
expect pass 'https://example.com/R2/path and file.R3'
expect pass 'The run is never reopened.'
[ "$fail" = 0 ] && echo "check-review-ids: all cases pass"
exit "$fail"
