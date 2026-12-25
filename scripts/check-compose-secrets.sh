#!/bin/sh
# Least privilege per container: only `setup` may hold the admin or owner password, the API and MCP may not
# hold the dispatch or audit passwords either, the dispatcher holds only its own, and the web front end holds no
# database password at all. Agent tokens are signed by the web server alone: no other service holds the signing
# key, and the services that verify hold the public keys only (docs/adr/0013). The e2e profile's services are
# checked too.
set -eu
config=$(docker compose --profile e2e config --format json)
has() { printf '%s' "$config" | python3 -c "import json,sys; e=json.load(sys.stdin)['services']['$1'].get('environment') or {}; sys.exit(0 if '$2' in e else 1)"; }
services=$(printf '%s' "$config" | python3 -c "import json,sys; print(' '.join(json.load(sys.stdin)['services']))")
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
for svc in $services; do
  case "$svc" in
    web | web-agent-down) ;;
    *)
      for var in CW_AGENT_SIGNING_KEY CW_AGENT_SIGNING_KEY_FILE; do
        if has "$svc" "$var"; then echo "check-compose-secrets: only the web server may hold $var, not $svc" >&2; fail=1; fi
      done
      ;;
  esac
  if has "$svc" CW_TOKEN_SECRET; then echo "check-compose-secrets: $svc must not get a shared token secret" >&2; fail=1; fi
done
# The dispatcher holds the dispatch password and nothing else secret, and sends through the local demo only.
for var in POSTGRES_PASSWORD CW_OWNER_PASSWORD CW_APP_PASSWORD CW_CHECKPOINT_PASSWORD CW_AUDIT_PASSWORD \
  CW_AGENT_VERIFY_KEYS CW_AGENT_VERIFY_KEYS_FILE CW_WEB_SESSION_SECRET; do
  if has dispatcher "$var"; then echo "check-compose-secrets: dispatcher must not get $var" >&2; fail=1; fi
done
if ! has dispatcher CW_DISPATCH_PASSWORD; then echo "check-compose-secrets: dispatcher needs CW_DISPATCH_PASSWORD" >&2; fail=1; fi
sender=$(printf '%s' "$config" | python3 -c "import json,sys; print((json.load(sys.stdin)['services']['dispatcher'].get('environment') or {}).get('CW_SENDER', ''))")
if [ "$sender" != demo ]; then echo "check-compose-secrets: dispatcher must use the local demo sender" >&2; fail=1; fi
for svc in api mcp; do
  if ! has "$svc" CW_AGENT_VERIFY_KEYS; then echo "check-compose-secrets: $svc needs CW_AGENT_VERIFY_KEYS" >&2; fail=1; fi
done
[ "$fail" = 0 ] && echo "check-compose-secrets: ok"
exit "$fail"
