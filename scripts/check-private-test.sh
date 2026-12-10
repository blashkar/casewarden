#!/bin/sh
# Tests for check-private.sh: run it on staged files in a throwaway repo.
set -eu
here=$(cd "$(dirname "$0")" && pwd)
tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT
cd "$tmp" && git init -q && mkdir scripts && cp "$here/check-private.sh" scripts/
fail=0
expect() {  # expect pass|fail "content"
  printf '%s\n' "$2" > case.txt && git add case.txt
  if scripts/check-private.sh --staged >/dev/null 2>&1; then got=pass; else got=fail; fi
  git rm -q --cached case.txt
  if [ "$got" != "$1" ]; then echo "FAIL: expected $1 for: $2"; fail=1; fi
}
expect pass '@pytest.fixture(scope="session")'
expect pass 'bot@users.noreply.github.com and x@example.com'
expect fail 'a: x@example.com b: jane@corp.io'
expect fail 'jane.doe@gmail.com'
expect fail '_jane@corp.io'
expect fail 'cd /Users/someone/project'
expect fail 'cd /home/someone/project'
expect pass 'Copyright (c) 2026'
[ "$fail" = 0 ] && echo "check-private: all cases pass"
exit "$fail"
