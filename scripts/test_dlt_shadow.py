#!/usr/bin/env python3
"""
test_dlt_shadow.py - the shadow policy check, without IoTronic or a network.

WHAT IS WORTH TESTING HERE
--------------------------
The parsing. oslo.policy can send its http: check in two formats, and a parser
that misreads one of them would make every board change look like it came
from nobody about nothing. That would not fail loudly: the shadow says True
either way, so the mistake would only surface when the real gateway starts
refusing. Each case below is one way the payload can arrive.

The refusal path matters too: a denied action must answer exactly "False",
because oslo.policy treats only the exact text "True" as allowed.

    python3 scripts/test_dlt_shadow.py
    python3 scripts/test_dlt_shadow.py -v
"""

import importlib.util
import json
import pathlib
import sys
import urllib.parse

HERE = pathlib.Path(__file__).resolve().parent
spec = importlib.util.spec_from_file_location("s", HERE / "s4t_dlt_shadow.py")
s = importlib.util.module_from_spec(spec)
spec.loader.exec_module(s)

PASS = FAIL = 0
VERBOSE = "-v" in sys.argv

def check(label, got, want):
    global PASS, FAIL
    if got == want:
        PASS += 1
        if VERBOSE:
            print("  ok    %s" % label)
    else:
        FAIL += 1
        print("  FAIL  %s\n          got  %r\n          want %r" % (label, got, want))


TARGET = {"board_uuid": "65f0bbf4", "board_project": "3397fed0",
          "iot_action": "PluginInject", "owner": "a1b2", "project_id": "3397fed0"}
CREDS = {"user_id": "a1b2", "project_id": "3397fed0",
         "roles": ["manager_iot_project"], "is_admin": False}
RULE = "http://s4t-audit-logger:8893/authorization/keystone"

print("form-encoded payload (oslo.policy default)")
form = urllib.parse.urlencode({"target": json.dumps(TARGET),
                               "credentials": json.dumps(CREDS),
                               "rule": json.dumps(RULE)})
t, c, r = s.parse_policy_request("application/x-www-form-urlencoded", form.encode())
check("target board read",   t.get("board_uuid"), "65f0bbf4")
check("target action read",  t.get("iot_action"), "PluginInject")
check("credentials roles",   c.get("roles"), ["manager_iot_project"])
check("rule read",           r, RULE)

print("JSON payload (remote_content_type = application/json)")
body = json.dumps({"target": TARGET, "credentials": CREDS, "rule": RULE})
t, c, r = s.parse_policy_request("application/json; charset=utf-8", body)
check("target project read", t.get("board_project"), "3397fed0")
check("credentials user",    c.get("user_id"), "a1b2")

print("JSON payload with string-encoded fields")
body = json.dumps({"target": json.dumps(TARGET), "credentials": json.dumps(CREDS)})
t, c, r = s.parse_policy_request("application/json", body)
check("string target decoded", t.get("iot_action"), "PluginInject")
check("missing rule is None",  r, None)

print("degraded payloads never raise")
check("empty body",       s.parse_policy_request("", b""), ({}, {}, None))
check("not JSON",         s.parse_policy_request("application/json", b"{oops"), ({}, {}, None))
check("JSON list",        s.parse_policy_request("application/json", b"[1,2]"), ({}, {}, None))
check("garbage form",     s.parse_policy_request("", b"target=%%%"), ({}, {}, None))

print("decisions")
check("full payload allowed",
      s.decide(TARGET, CREDS), (True, "shadow: allowed"))
old = {"owner": "a1b2", "project_id": "3397fed0"}          # unpatched IoTronic
allowed, reason = s.decide(old, CREDS)
check("unpatched target still allowed in shadow", allowed, True)
check("unpatched target reported as missing fields",
      reason, "shadow: allowed, missing board_uuid,board_project,iot_action")
check("deny list refuses that action",
      s.decide(TARGET, CREDS, frozenset({"PluginInject"}))[0], False)
check("deny list leaves other actions alone",
      s.decide(dict(TARGET, iot_action="PluginStart"), CREDS,
               frozenset({"PluginInject"}))[0], True)

print("summary row")
row = s.summarise(TARGET, CREDS, RULE, True, "shadow: allowed")
check("summary keeps the board",  row["board_uuid"], "65f0bbf4")
check("summary keeps the roles",  row["roles"], ["manager_iot_project"])
check("summary drops the owner",  "owner" in row, False)

print("\n  %d passed, %d failed" % (PASS, FAIL))
sys.exit(1 if FAIL else 0)
