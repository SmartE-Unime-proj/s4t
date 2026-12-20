"""Stand-in for the DLT gateway's policy check, in shadow mode.

IoTronic's oslo.policy calls an ``http:`` rule before every state-changing
board operation. Until the real DLT gateway exists, this endpoint answers that
call so the whole chain can be tested now:

    Keystone token -> IoTronic -> oslo.policy -> POST /authorization/keystone

It always answers ``True`` (shadow mode), logs what it received, and keeps the
last decisions in memory for the verification script. Switching to the real
gateway later means changing one URL in ``conf_conductor/policy.json``.

For testing the refusal path without the gateway, ``DLT_SHADOW_DENY_ACTIONS``
(comma separated IoTronic action names, for example ``PluginRemove``) makes
the endpoint answer ``False`` for those actions only. Empty by default.

It runs inside s4t-audit-logger on its own internal port (no new container),
started the same way as the dashboard: optional, and a failure here never
stops the audit service.
"""
import collections
import json
import logging
import os
import time
import urllib.parse

LOG = logging.getLogger("s4t.dlt_shadow")

# The fields the real gateway will need (requirements R5). Anything else in
# the oslo.policy payload is ignored.
TARGET_KEYS = ("board_uuid", "board_project", "iot_action")
CRED_KEYS = ("user_id", "project_id", "roles")


def _loads(value):
    """oslo.policy sends each field as a JSON string; tolerate a dict too."""
    if isinstance(value, (dict, list)):
        return value
    if not value:
        return {}
    try:
        return json.loads(value)
    except (TypeError, ValueError):
        return {}


def parse_policy_request(content_type, body):
    """Return (target, credentials, rule) from an oslo.policy HttpCheck call.

    Two formats exist, depending on ``[oslo_policy] remote_content_type``:
    form fields ``target``, ``credentials``, ``rule`` (each a JSON string), or
    one JSON object with the same three keys. Never raises.
    """
    if isinstance(body, (bytes, bytearray)):
        body = body.decode("utf-8", "replace")
    content_type = (content_type or "").split(";")[0].strip().lower()
    if content_type == "application/json":
        data = _loads(body)
        if not isinstance(data, dict):
            data = {}
    else:
        data = {k: v[0] for k, v in urllib.parse.parse_qs(body).items()}
    target = _loads(data.get("target"))
    creds = _loads(data.get("credentials"))
    rule = _loads(data.get("rule")) if data.get("rule") else None
    if not isinstance(target, dict):
        target = {}
    if not isinstance(creds, dict):
        creds = {}
    return target, creds, rule


def decide(target, creds, deny_actions=frozenset()):
    """Shadow decision: (allowed, reason).

    The real gateway will check a permit here. The shadow only reports what is
    missing, so the log shows whether the IoTronic patch sends what R5 needs.
    """
    missing = [k for k in TARGET_KEYS if not target.get(k)]
    missing += [k for k in CRED_KEYS if k not in creds]
    action = target.get("iot_action")
    if action and action in deny_actions:
        return False, f"denied by DLT_SHADOW_DENY_ACTIONS ({action})"
    if missing:
        return True, "shadow: allowed, missing " + ",".join(missing)
    return True, "shadow: allowed"


def summarise(target, creds, rule, allowed, reason):
    """One decision as a flat dict, for the log and GET /authorization/decisions."""
    return {
        "at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "allowed": allowed,
        "reason": reason,
        "rule": rule,
        "board_uuid": target.get("board_uuid"),
        "board_project": target.get("board_project"),
        "iot_action": target.get("iot_action"),
        "site_id": target.get("site_id"),
        "user_id": creds.get("user_id"),
        "project_id": creds.get("project_id"),
        "roles": creds.get("roles"),
    }


def make_policy_check_app(deny_actions=None, keep=200):
    from aiohttp import web

    if deny_actions is None:
        raw = os.environ.get("DLT_SHADOW_DENY_ACTIONS", "")
        deny_actions = frozenset(a.strip() for a in raw.split(",") if a.strip())
    recent = collections.deque(maxlen=keep)

    async def check(request):
        body = await request.read()
        target, creds, rule = parse_policy_request(request.content_type, body)
        allowed, reason = decide(target, creds, deny_actions)
        entry = summarise(target, creds, rule, allowed, reason)
        recent.append(entry)
        LOG.info("policy check %s action=%s board=%s user=%s (%s)",
                 "ALLOW" if allowed else "DENY", entry["iot_action"],
                 entry["board_uuid"], entry["user_id"], reason)
        # oslo.policy accepts only the exact text True.
        return web.Response(text="True" if allowed else "False",
                            content_type="text/plain")

    async def decisions(request):
        return web.json_response({"mode": "shadow",
                                  "deny_actions": sorted(deny_actions),
                                  "count": len(recent),
                                  "items": list(recent)})

    async def health(request):
        return web.json_response({"ok": True, "mode": "shadow"})

    app = web.Application(client_max_size=1024 * 1024)
    app.add_routes([
        web.post("/authorization/keystone", check),
        web.get("/authorization/decisions", decisions),
        web.get("/health", health),
    ])
    return app
