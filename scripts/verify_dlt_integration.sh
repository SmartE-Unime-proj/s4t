#!/usr/bin/env bash
# verify_dlt_integration.sh - the S4T side of the DLT integration, end to end.
#
# Same rules as verify_audit_logger.sh: a check passes only when something was
# put in at one end and found at the other, and a check that could not gather
# evidence says VOID rather than PASS.
#
# Today it runs against the SHADOW policy check inside s4t-audit-logger. When
# the real DLT gateway exists, point the "dlt" URL in conf_conductor/policy.json
# at it and run this again unchanged.
#
# What it touches, so it is safe to run on the production instance:
#   * Step 0 only READS RabbitMQ policies, unless APPLY_POLICIES=1, which adds
#     two length limits (s4t.audit and notifications.*). Nothing is deleted.
#   * Step 4 PATCHes one board with its own current name (a no-op update) so
#     that IoTronic runs the iot:board:update policy check.
#   * Step 5 only runs when the logger was started with
#     DLT_SHADOW_DENY_ACTIONS=BoardUpdate, and expects that PATCH to be refused.
#   * Step 6 creates and deletes a Keystone user named s4t-dlt-probe, only when
#     Keystone notifications are switched on.
#
# Usage:
#   ./scripts/verify_dlt_integration.sh
#   BOARD=<uuid> APPLY_POLICIES=1 ./scripts/verify_dlt_integration.sh
#
# Switching the shadow check on (no restart needed for policy.json, oslo.policy
# re-reads it when it changes; iotronic.conf changes need a conductor restart):
#   cp conf_conductor/policy.dlt-shadow.json conf_conductor/policy.json
# Switching it off again:
#   echo '{}' > conf_conductor/policy.json

set -u
cd "$(dirname "$0")/.." || exit 1
set -a; . ./.env; set +a

BOARD="${BOARD:-}"
APPLY_POLICIES="${APPLY_POLICIES:-0}"
SHADOW="http://localhost:${DLT_SHADOW_PORT:-8893}"
IOT="http://s4t-audit-proxy:8812/v1"

PASS=0; FAIL=0; VOID=0
ok()   { printf '  \033[32mPASS\033[0m  %s\n' "$1"; PASS=$((PASS+1)); }
no()   { printf '  \033[31mFAIL\033[0m  %s\n' "$1"; FAIL=$((FAIL+1)); [ $# -gt 1 ] && printf '        %s\n' "$2"; return 0; }
void() { printf '  \033[33mVOID\033[0m  %s\n' "$1"; VOID=$((VOID+1)); [ $# -gt 1 ] && printf '        %s\n' "$2"; return 0; }
note() { printf '        %s\n' "$1"; }
head_() { printf '\n\033[1m%s\033[0m\n' "$1"; }
jq_()  { python3 -c "import json,sys; d=json.load(sys.stdin); print($1)"; }

# An HTTP call from INSIDE the Docker network (from s4t-audit-logger, where the
# shadow listens on localhost). Prints "<status> <body>".
incall() {   # METHOD URL TOKEN [JSON_BODY]
  docker exec -i -e M="$1" -e U="$2" -e T="${3:-}" -e B="${4:-}" s4t-audit-logger python3 - <<'PY' 2>/dev/null
import os, urllib.request, urllib.error
h = {"Content-Type": "application/json"}
if os.environ["T"]:
    h["X-Auth-Token"] = os.environ["T"]
data = os.environ["B"].encode() if os.environ["B"] else None
req = urllib.request.Request(os.environ["U"], data=data, method=os.environ["M"], headers=h)
try:
    r = urllib.request.urlopen(req, timeout=40); print(r.status, r.read().decode()[:8000])
except urllib.error.HTTPError as e:
    print(e.code, e.read().decode()[:8000])
except Exception as e:
    print(0, str(e)[:200])
PY
}
code_of() { printf '%s' "${1%% *}"; }
body_of() { printf '%s' "${1#* }"; }

head_ "0. Broker limits (s4t.audit and notifications.* must not grow without bound)"
POL=$(docker exec rabbitmq rabbitmqctl -q list_policies 2>/dev/null)
if [ "$APPLY_POLICIES" = "1" ]; then
  echo "$POL" | grep -q 's4t-audit-limit' || docker exec rabbitmq rabbitmqctl set_policy \
    s4t-audit-limit '^s4t\.audit$' '{"max-length":100000}' --apply-to queues >/dev/null
  echo "$POL" | grep -q 's4t-notify-limit' || docker exec rabbitmq rabbitmqctl set_policy \
    s4t-notify-limit '^notifications\.' '{"max-length":100000}' --apply-to queues >/dev/null
  POL=$(docker exec rabbitmq rabbitmqctl -q list_policies 2>/dev/null)
fi
for P in s4t-audit-limit s4t-notify-limit; do
  echo "$POL" | grep -q "$P" && ok "policy $P is set" \
    || no "policy $P is missing" "run again with APPLY_POLICIES=1 (adds a limit, deletes nothing)"
done

head_ "1. The shadow policy check answers"
python3 scripts/test_dlt_shadow.py >/dev/null 2>&1 && ok "shadow unit tests pass" \
  || no "shadow unit tests fail" "python3 scripts/test_dlt_shadow.py"
R=$(incall GET "$SHADOW/health")
[ "$(code_of "$R")" = "200" ] && ok "listening in s4t-audit-logger on ${SHADOW##*:}" \
  || no "no answer on ${SHADOW##*:} ($(code_of "$R"))" \
        "rebuild the image and recreate the logger: dcs build s4t-audit-logger && dcs up -d s4t-audit-logger"
R=$(docker exec iotronic-conductor python3 -c "
import urllib.request
print(urllib.request.urlopen('http://s4t-audit-logger:${DLT_SHADOW_PORT:-8893}/health', timeout=5).status)" 2>/dev/null)
[ "$R" = "200" ] && ok "reachable from iotronic-conductor" \
  || no "iotronic-conductor cannot reach the shadow" "both must be on the s4t network"

head_ "2. IoTronic sends the board and the action to the policy check"
R=$(docker exec iotronic-conductor python3 -c "
import iotronic, os
p = os.path.join(os.path.dirname(iotronic.__file__), 'api/controllers/v1/board.py')
print(open(p).read().count('_board_target('))" 2>/dev/null)
[ "${R:-0}" -ge 9 ] 2>/dev/null && ok "patched board.py is installed (${R} uses of _board_target)" \
  || no "the installed board.py is not patched (found ${R:-nothing})" \
        "rebuild the conductor image: docker compose build iotronic-conductor && docker compose up -d iotronic-conductor"

head_ "3. The DLT rule is switched on"
if grep -q 'rule:dlt' conf_conductor/policy.json 2>/dev/null; then
  ok "conf_conductor/policy.json uses rule:dlt"
  ACTIVE=1
else
  void "policy.json does not use rule:dlt, so IoTronic never calls the check" \
       "cp conf_conductor/policy.dlt-shadow.json conf_conductor/policy.json"
  ACTIVE=0
fi

ADMIN_TOKEN=$(docker exec keystone sh -c 'openstack token issue -f value -c id' 2>/dev/null | tr -d '\r\n')
[ -n "$ADMIN_TOKEN" ] || void "no admin token" "the openstack CLI lives in the keystone container"

# Board calls go through the audit proxy when it runs (so they are recorded),
# otherwise straight to the conductor. Either way oslo.policy runs in the conductor.
if [ "$(docker inspect -f '{{.State.Running}}' s4t-audit-proxy 2>/dev/null)" != "true" ]; then
  IOT="http://iotronic-conductor:8812/v1"
  note "s4t-audit-proxy is not running; calling iotronic-conductor directly"
fi
WHY=""
if [ -z "$BOARD" ] && [ -n "$ADMIN_TOKEN" ]; then
  for _ in $(seq 1 12); do        # up to 60 s: the conductor API starts slowly after a restart
    R=$(incall GET "$IOT/boards" "$ADMIN_TOKEN")
    [ "$(code_of "$R")" = "0" ] || break
    sleep 5
  done
  if [ "$(code_of "$R")" != "200" ]; then
    WHY="listing boards at $IOT gave $(code_of "$R"): $(body_of "$R" | head -c 200)"
  else
    BOARD=$(body_of "$R" | jq_ "(d.get('boards') or [{}])[0].get('uuid','')" 2>/dev/null)
    [ -n "$BOARD" ] || WHY="IoTronic has no boards: ./scripts/lr_sim.sh up, or set BOARD=<uuid>"
  fi
fi
[ -n "$ADMIN_TOKEN" ] || WHY="no admin token from the keystone container"
[ "$ACTIVE" = "1" ] || WHY="step 3 is off"

DENY=$(docker exec s4t-audit-logger printenv DLT_SHADOW_DENY_ACTIONS 2>/dev/null)
case ",$DENY," in *,BoardUpdate,*) DENYING=1 ;; *) DENYING=0 ;; esac

head_ "4. A board change reaches the check with board, project and action"
if [ "$ACTIVE" = "1" ] && [ -n "$BOARD" ] && [ -n "$ADMIN_TOKEN" ]; then
  NAME=$(body_of "$(incall GET "$IOT/boards/$BOARD" "$ADMIN_TOKEN")" | jq_ "d.get('name','')" 2>/dev/null)
  R=$(incall PATCH "$IOT/boards/$BOARD" "$ADMIN_TOKEN" "{\"name\": \"$NAME\"}")
  WANT=200; [ "$DENYING" = "1" ] && WANT=403
  if [ "$(code_of "$R")" = "$WANT" ]; then
    ok "no-op update of board $NAME answered $WANT as expected"
  else
    no "board update gave $(code_of "$R"), expected $WANT" "$(body_of "$R" | head -c 300)"
  fi
  LAST=$(body_of "$(incall GET "$SHADOW/authorization/decisions")" | jq_ "
[i for i in d['items'] if i.get('board_uuid')=='$BOARD' and i.get('iot_action')=='BoardUpdate'][-1:]" 2>/dev/null)
  case "$LAST" in
    *"'reason': 'shadow: allowed'"*|*"'reason': 'denied by DLT_SHADOW_DENY_ACTIONS (BoardUpdate)'"*)
      case "$LAST" in
        *"'board_project': None"*|*"'user_id': None"*) no "decision logged but board_project or user_id is empty" "$LAST" ;;
        *) ok "decision logged with board, project, action, user and roles" ;;
      esac ;;
    *missing*) no "the check was called but fields are missing" "$LAST" ;;
    "[]"|"")   no "no BoardUpdate decision for $BOARD" "is policy.json really active? docker logs --tail 30 iotronic-conductor" ;;
    *)         no "unexpected decision" "$LAST" ;;
  esac
else
  void "skipped" "${WHY:-needs step 3 on, an admin token, and a board (set BOARD=<uuid>)}"
fi

head_ "5. A refusal from the check becomes 403"
case "$DENYING" in
  1)
    if [ "$ACTIVE" = "1" ] && [ -n "$BOARD" ] && [ -n "$ADMIN_TOKEN" ]; then
      R=$(incall PATCH "$IOT/boards/$BOARD" "$ADMIN_TOKEN" "{\"name\": \"$NAME\"}")
      [ "$(code_of "$R")" = "403" ] && ok "refused with 403, the board was not touched" \
        || no "expected 403, got $(code_of "$R")" "$(body_of "$R" | head -c 300)"
    else
      void "skipped" "needs steps 3 and 4"
    fi ;;
  *) void "not tested" "recreate the logger with DLT_SHADOW_DENY_ACTIONS=BoardUpdate, run, then set it back to empty" ;;
esac

head_ "6. Keystone publishes identity events"
if docker exec keystone test -f /etc/keystone/keystone.conf.d/50-s4t-notifications.conf 2>/dev/null; then
  count() { docker exec rabbitmq rabbitmqctl -q list_queues name messages 2>/dev/null \
            | awk '$1=="notifications.info"{print $2}'; }
  N0=$(count); N0=${N0:-0}
  docker exec keystone sh -c 'openstack user create --password "$(head -c 12 /dev/urandom | od -An -tx1 | tr -d " \n")" s4t-dlt-probe >/dev/null && openstack user delete s4t-dlt-probe' 2>/dev/null
  sleep 3
  N1=$(count); N1=${N1:-0}
  [ "$N1" -gt "$N0" ] 2>/dev/null && ok "user create and delete produced $((N1-N0)) events on notifications.info" \
    || no "no new messages on notifications.info ($N0 -> $N1)" "docker logs --tail 30 keystone"
  note "these stay queued until the DLT gateway consumes them; the s4t-notify-limit policy caps them"
else
  void "Keystone notifications are off" "set KEYSTONE_NOTIFICATIONS=on in .env, then: docker compose up -d keystone"
fi

head_ "Result"
printf '  %d passed, %d failed, %d proved nothing\n\n' "$PASS" "$FAIL" "$VOID"
[ "$FAIL" -eq 0 ] || exit 1
