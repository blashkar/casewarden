#!/bin/sh
# Least privilege per container: only `setup` may hold the admin or owner password, the API and MCP may not
# hold the dispatch or audit passwords either, and the web front end holds no database password at all.
set -eu
config=$(docker compose config --format json)
has() { printf '%s' "$config" | python3 -c "import json,sys; e=json.load(sys.stdin)['services']['$1'].get('environment') or {}; sys.exit(0 if '$2' in e else 1)"; }
fail=0
for svc in api mcp web; do
  for var in POSTGRES_PASSWORD CW_OWNER_PASSWORD CW_DISPATCH_PASSWORD CW_AUDIT_PASSWORD; do
    if has "$svc" "$var"; then echo "check-compose-secrets: $svc must not get $var" >&2; fail=1; fi
  done
done
for var in CW_APP_PASSWORD CW_CHECKPOINT_PASSWORD; do
  if has web "$var"; then echo "check-compose-secrets: web must not get $var" >&2; fail=1; fi
done
for var in CW_WEB_SESSION_SECRET; do
  for svc in api mcp; do
    if has "$svc" "$var"; then echo "check-compose-secrets: $svc must not get $var" >&2; fail=1; fi
  done
done
[ "$fail" = 0 ] && echo "check-compose-secrets: ok"
exit "$fail"
