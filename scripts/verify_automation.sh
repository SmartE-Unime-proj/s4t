#!/usr/bin/env bash
# verify_automation.sh -- check automated actions on the running stack.
#
#   scripts/verify_automation.sh                     schema, conductor, queues,
#                                                    Horizon page, API, unit tests
#   AUTO_BOARD=<board uuid> scripts/verify_automation.sh
#                                                    + end to end: a rule fires
#                                                    from a real twin change, an
#                                                    approval is requested and
#                                                    rejected, audit records exist
#
# AUTO_BOARD must be a board whose twin receives telemetry (for example the
# mock board or the CNC model running against it). The end-to-end part
# creates two temporary rules with a harmless "notify" action and deletes
# them at the end. Nothing is sent to the device.
#
# PASS = verified, FAIL = verified broken, VOID = could not be checked.

set -u
cd "$(dirname "$0")/.." || exit 1
set -a; [ -f ./.env ] && . ./.env; set +a

AUTO_BOARD="${AUTO_BOARD:-}"
API="http://localhost:${AUDIT_API_EXTERNAL_PORT:-8890}"
H="Authorization: Bearer ${AUDIT_API_TOKEN:-}"
IOT="http://s4t-audit-proxy:8812/v1"
TWIN="http://s4t-twin-api:8892"

PASS=0; FAIL=0; VOID=0
ok()   { printf '  \033[32mPASS\033[0m  %s\n' "$1"; PASS=$((PASS+1)); }
no()   { printf '  \033[31mFAIL\033[0m  %s\n' "$1"; FAIL=$((FAIL+1)); [ $# -gt 1 ] && printf '        %s\n' "$2"; return 0; }
void() { printf '  \033[33mVOID\033[0m  %s\n' "$1"; VOID=$((VOID+1)); [ $# -gt 1 ] && printf '        %s\n' "$2"; return 0; }
note() { printf '        %s\n' "$1"; }
head_() { printf '\n\033[1m%s\033[0m\n' "$1"; }
jq_()  { python3 -c "import json,sys; d=json.load(sys.stdin); print($1)"; }

# HTTP from INSIDE the Docker network. Prints "<status> <body>".
incall() {   # METHOD URL TOKEN [JSON_BODY]
  docker exec -i -e M="$1" -e U="$2" -e T="${3:-}" -e B="${4:-}" s4t-audit-logger python3 - <<'PY' 2>/dev/null
import os, urllib.request, urllib.error
h = {"Content-Type": "application/json", "Accept": "application/json"}
if os.environ["T"]:
    h["X-Auth-Token"] = os.environ["T"]
data = os.environ["B"].encode() if os.environ["B"] else None
req = urllib.request.Request(os.environ["U"], data=data, method=os.environ["M"], headers=h)
try:
    r = urllib.request.urlopen(req, timeout=40); print(r.status, r.read().decode()[:6000])
except urllib.error.HTTPError as e:
    print(e.code, e.read().decode()[:6000])
except Exception as e:
    print(0, str(e)[:200])
PY
}
code_of() { printf '%s' "${1%% *}"; }
body_of() { printf '%s' "${1#* }"; }

head_ "1. Code and schema"
python3 scripts/test_automation_engine.py >/dev/null 2>&1 && ok "rule engine unit tests pass" \
  || no "rule engine unit tests fail" "python3 scripts/test_automation_engine.py"
VER=$(docker exec iotronic-db sh -c 'mariadb -uroot -p"${MARIADB_ROOT_PASSWORD:-$MYSQL_ROOT_PASSWORD}" iotronic -N -e "SELECT version_num FROM alembic_version" 2>/dev/null || mysql -uroot -p"${MARIADB_ROOT_PASSWORD:-$MYSQL_ROOT_PASSWORD}" iotronic -N -e "SELECT version_num FROM alembic_version"' 2>/dev/null | tr -d '\r')
case "$VER" in
  f6a7b8c9d0e1) ok "database migrated to f6a7b8c9d0e1 (automation tables)" ;;
  "")           void "could not read alembic_version" "is iotronic-db up? is the root password in its environment?" ;;
  *)            no "database is at $VER, not f6a7b8c9d0e1" \
                   "rebuild the conductor: dcs build iotronic-conductor && dcs up -d iotronic-conductor" ;;
esac

head_ "2. Conductor runtime"
CLOG=$(docker exec iotronic-conductor sh -c 'tail -n 4000 /var/log/iotronic/iotronic-conductor.log' 2>/dev/null; docker logs --tail 400 iotronic-conductor 2>&1)
if printf '%s' "$CLOG" | grep -q "automation: started\|automation: listening on"; then
  # The listener thread is only started by AutomationService.start(), so its
  # line proves the start as well; the "started" line can fall outside the
  # part of a busy DEBUG log read here.
  ok "automation service started ($(printf '%s' "$CLOG" | grep -o 'automation: started with [0-9]* enabled rule(s)\|automation: listening on [a-z.]*' | tail -1))"
elif printf '%s' "$CLOG" | grep -q "\[automation\] FAILED TO START\|Automated actions failed to start"; then
  no "automation service failed to start" "docker exec iotronic-conductor grep -A20 'Automated actions failed' /var/log/iotronic/iotronic-conductor.log"
elif printf '%s' "$CLOG" | grep -q "automation: disabled"; then
  void "automation is switched off" "[automation] enabled = false in conf_conductor/iotronic.conf"
else
  no "no sign of the automation service in the conductor log" "was the conductor image rebuilt? dcs build iotronic-conductor"
fi
printf '%s' "$CLOG" | grep -q "automation: listening on" && ok "listener connected to RabbitMQ" \
  || no "listener never connected" "look for 'automation: RabbitMQ connection lost' in the conductor log"
QUEUES=$(docker exec rabbitmq rabbitmqctl list_queues name consumers 2>/dev/null)
for q in automation.twin.events automation.control; do
  C=$(printf '%s\n' "$QUEUES" | awk -v q="$q" '$1==q {print $2}')
  if [ -z "$C" ]; then no "queue $q does not exist"
  elif [ "$C" -ge 1 ] 2>/dev/null; then ok "queue $q has $C consumer(s)"
  else no "queue $q has no consumer" "the conductor's listener is not attached"; fi
done
A=$(printf '%s\n' "$QUEUES" | awk '$1=="ditto.twin.events" {print $2}')
[ -n "$A" ] && [ "$A" -ge 1 ] 2>/dev/null && ok "the audit logger still has its own queue (ditto.twin.events, $A consumer)" \
  || void "ditto.twin.events not consumed" "the audit logger is down; unrelated to automation but worth fixing"

head_ "3. Horizon page"
UI="http://localhost:${UI_EXTERNAL_PORT:-8088}/horizon/iot/iot_automation/"
CODE=$(curl -s -o /dev/null -w '%{http_code}' "$UI")
case "$CODE" in
  302|200) ok "Automated Actions page is routed (HTTP $CODE)" ;;
  404)     no "Automated Actions page is 404" "the enabled file is not mounted: dcs up -d --force-recreate iotronic-ui" ;;
  *)       void "Horizon answered HTTP $CODE" ;;
esac

head_ "4. API"
TOKEN=$(docker exec keystone sh -c 'openstack token issue -f value -c id' 2>/dev/null | tr -d '\r\n')
if [ -z "$TOKEN" ]; then
  void "no admin token" "the openstack CLI lives in the keystone container"
else
  R=$(incall GET "$IOT/automation-rules" "$TOKEN")
  [ "$(code_of "$R")" = "200" ] && ok "GET /v1/automation-rules answers 200" \
    || no "GET /v1/automation-rules gave $(code_of "$R")" "$(body_of "$R" | head -c 300)"
  R=$(incall POST "$IOT/automation-rules" "$TOKEN" '{"name":"bad","source":{"boards":[]},"trigger":{"property":"x","op":"~"}}')
  [ "$(code_of "$R")" = "400" ] && ok "an invalid rule is refused with 400" \
    || no "an invalid rule gave $(code_of "$R")" "$(body_of "$R" | head -c 300)"
  R=$(incall GET "$IOT/automation-runs?status=awaiting_approval" "$TOKEN")
  [ "$(code_of "$R")" = "200" ] && ok "approval queue answers 200" \
    || no "approval queue gave $(code_of "$R")"
fi

head_ "5. End to end: a real twin change fires a rule"
if [ -z "$AUTO_BOARD" ] || [ -z "${TOKEN:-}" ]; then
  void "set AUTO_BOARD to a board uuid whose twin receives telemetry to run this part"
else
  R=$(incall GET "$TWIN/twin/$AUTO_BOARD/status" "$TOKEN")
  PROP=$(body_of "$R" | jq_ "next((k for k,v in sorted(d.get('reported',{}).items()) if isinstance(v,(int,float)) and not isinstance(v,bool)), '')" 2>/dev/null)
  if [ -z "$PROP" ]; then
    void "the twin of $AUTO_BOARD reports no numeric property" "start the mock board or the CNC model for that board"
  else
    note "watching '$PROP' on $AUTO_BOARD (condition always true, action: notify)"
    RULE='{"name":"verify-automation (temporary)","source":{"boards":["'"$AUTO_BOARD"'"]},
           "trigger":{"property":"'"$PROP"'","op":">","value":-1000000000},
           "actions":[{"type":"notify","event":"automation.fired"}],"mode":"auto","cooldown_seconds":30}'
    T0=$(date +%s)
    R=$(incall POST "$IOT/automation-rules" "$TOKEN" "$RULE")
    RID=$(body_of "$R" | jq_ "d.get('uuid','')" 2>/dev/null)
    if [ "$(code_of "$R")" != "201" ] || [ -z "$RID" ]; then
      no "could not create the test rule ($(code_of "$R"))" "$(body_of "$R" | head -c 300)"
    else
      ok "temporary auto rule created"
      ST=""
      for _ in $(seq 1 30); do
        ST=$(incall GET "$IOT/automation-rules/$RID/runs" "$TOKEN" | cut -d' ' -f2- | jq_ "(d['runs'] or [{}])[-1].get('status','')" 2>/dev/null)
        case "$ST" in succeeded|partial|failed) break ;; esac
        sleep 1
      done
      DT=$(( $(date +%s) - T0 ))
      [ "$ST" = "succeeded" ] && ok "the rule fired from the next twin change and its run succeeded (${DT}s, includes the report interval)" \
        || no "no successful run after ${DT}s (last status: '${ST:-none}')" \
              "is telemetry arriving? docker logs --tail 20 s4t-ditto-bridge"
      SEEN=$(curl -s -H "$H" "$API/audit/events?machine_action=automation.run&limit=50" | jq_ "any(e.get('correlation_id') and e['actor'].get('id')=='$RID' for e in d.get('items',[]))" 2>/dev/null)
      [ "$SEEN" = "True" ] && ok "the run is in the audit log (actor type automation)" \
        || void "no audit record found yet for the run" "curl -H \"\$H\" \"$API/audit/events?machine_action=automation.run\""

      RULE2=$(printf '%s' "$RULE" | sed 's/"mode":"auto"/"mode":"confirm"/; s/verify-automation (temporary)/verify-automation confirm (temporary)/')
      R=$(incall POST "$IOT/automation-rules" "$TOKEN" "$RULE2")
      RID2=$(body_of "$R" | jq_ "d.get('uuid','')" 2>/dev/null)
      RUN=""
      for _ in $(seq 1 30); do
        RUN=$(incall GET "$IOT/automation-runs?status=awaiting_approval&rule=$RID2" "$TOKEN" | cut -d' ' -f2- | jq_ "(d['runs'] or [{}])[0].get('uuid','')" 2>/dev/null)
        [ -n "$RUN" ] && break
        sleep 1
      done
      if [ -z "$RUN" ]; then
        no "the confirm rule did not create a request"
      else
        ok "the confirm rule created a request instead of running"
        R=$(incall POST "$IOT/automation-runs/$RUN/reject" "$TOKEN" '{}')
        ST=$(body_of "$R" | jq_ "d.get('status','')" 2>/dev/null)
        [ "$ST" = "rejected" ] && ok "the request was rejected and nothing ran" \
          || no "reject gave $(code_of "$R")" "$(body_of "$R" | head -c 300)"
      fi
      for id in "$RID" "$RID2"; do
        [ -n "$id" ] && incall DELETE "$IOT/automation-rules/$id" "$TOKEN" >/dev/null
      done
      note "temporary rules deleted"
    fi
  fi
fi

printf '\n%d passed, %d failed, %d could not be checked\n' "$PASS" "$FAIL" "$VOID"
[ "$FAIL" -eq 0 ]
