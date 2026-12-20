#!/usr/bin/env bash
# Runs verify_dlt_integration.sh in both modes and saves everything to
# dlt_checks.log at the repo root, so the result can be read afterwards.
#   1. normal mode  : the shadow allows, step 4 expects 200
#   2. refusal mode : the shadow refuses BoardUpdate, steps 4 and 5 expect 403
# The logger is always put back in normal mode at the end, even on Ctrl-C.
cd "$(dirname "$0")/.." || exit 1
LOG=dlt_checks.log
DC="docker compose -f docker-compose.yml -f docker-compose.ditto.yml"
restore() { $DC up -d s4t-audit-logger >/dev/null 2>&1; }
trap restore EXIT
{
  echo "=== run at $(date -u +%FT%TZ) ==="
  echo "=== 1. normal mode ==="
  ./scripts/verify_dlt_integration.sh
  echo "=== 2. refusal mode (DLT_SHADOW_DENY_ACTIONS=BoardUpdate) ==="
  DLT_SHADOW_DENY_ACTIONS=BoardUpdate $DC up -d s4t-audit-logger 2>&1 | grep -v '^WARN'
  sleep 5
  ./scripts/verify_dlt_integration.sh
  echo "=== logger restored to normal mode ==="
} 2>&1 | sed 's/\x1b\[[0-9;]*m//g' | tee "$LOG"
