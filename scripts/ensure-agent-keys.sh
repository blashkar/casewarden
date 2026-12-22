#!/bin/sh
# The local stack's agent-token keys (docs/adr/0013): on first run, when .env has no signing key yet, make a key
# pair with casewarden-agent-keys and write both settings to .env. Never replaces a key that is already there.
set -eu
# Set in the environment (CI's throwaway pair, or an operator's), they take precedence over .env: nothing to make.
if [ -n "${CW_AGENT_SIGNING_KEY:-}" ] && [ -n "${CW_AGENT_VERIFY_KEYS:-}" ]; then exit 0; fi
[ -f .env ] || { echo "ensure-agent-keys: copy .env.example to .env first" >&2; exit 1; }
value() { sed -n "s/^$1=//p" .env | tail -1; }
signing=$(value CW_AGENT_SIGNING_KEY)
verify=$(value CW_AGENT_VERIFY_KEYS)
if [ -n "$signing" ] && [ -n "$verify" ]; then exit 0; fi
if [ -n "$signing" ] || [ -n "$verify" ]; then
  echo "ensure-agent-keys: .env has only one of CW_AGENT_SIGNING_KEY and CW_AGENT_VERIFY_KEYS; fix it by hand" >&2
  exit 1
fi
keys=$(uv --directory services/agent run --quiet casewarden-agent-keys)
tmp=$(mktemp)
grep -v -e '^CW_AGENT_SIGNING_KEY=' -e '^CW_AGENT_VERIFY_KEYS=' .env > "$tmp" || true
printf '%s\n' "$keys" >> "$tmp"
cat "$tmp" > .env && rm -f "$tmp"
echo "ensure-agent-keys: wrote a new agent-token key pair to .env"
