#!/bin/sh
# Fails when tracked files (or, with --staged, the staged changes) contain a home-directory path
# or an email address other than example or noreply ones. The repo is public; machine and personal
# details stay out of it.
set -eu
home='(/Users/[A-Za-z0-9._-]+|/home/[a-z][a-z0-9._-]*|C:\\Users\\)'
# The local part must start with a letter or digit, so decorators (@pytest.fixture) and the diff's leading
# '+' are not taken for addresses.
email='[A-Za-z0-9][A-Za-z0-9._%+-]*@[A-Za-z0-9.-]+\.[A-Za-z]{2,}'
allowed='@(example\.(com|org|net|test)|users\.noreply\.github\.com|anthropic\.com|casewarden\.test)'
if [ "${1:-}" = "--staged" ]; then
  text=$(git diff --cached -U0 --no-color -- . ':(exclude)scripts/check-private.sh' ':(exclude)scripts/check-private-test.sh' | grep '^+' | cut -c2- || true)
else
  text=$(git grep -n -I -E "$home|$email" -- . ':(exclude)scripts/check-private.sh' ':(exclude)scripts/check-private-test.sh' || true)
fi
bad=$(printf '%s\n' "$text" | grep -E "$home|$email" || true)
# Each address on a line is checked on its own: a line passes only if every address on it is allowed.
bad=$(printf '%s\n' "$bad" | while IFS= read -r line; do
  [ -z "$line" ] && continue
  if printf '%s' "$line" | grep -q -E "$home"; then printf '%s\n' "$line"; continue; fi
  rest=$(printf '%s' "$line" | grep -o -E "$email" | grep -v -E "$allowed" || true)
  if [ -n "$rest" ]; then printf '%s\n' "$line"; fi
done)
if [ -n "$bad" ]; then
  echo "check-private: home paths or personal emails found:" >&2
  printf '%s\n' "$bad" | cut -c1-200 >&2
  exit 1
fi
