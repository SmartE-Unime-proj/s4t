"""
SDIO federator service.

Two layers in one process:

1. The FaaS-compatible endpoint the SuperBrokers and the functions already
   speak:  POST /v1/executions/  {"function_id": ..., "input": "<json>"}
   (same contract as the original mock_federator.py; the function files are
   loaded from ./functions and registered under the ids in sdio_common).

2. A /federation/* management API used by the Horizon tab (through the
   s4t_sdio_gateway) and by the Ditto bridge. It is the only place that knows
   about "channels": a channel is one forwarding route
       <source SB>/<topic>  ->  <destination SB>/<broker>/<topic>
   and has a stable id, an origin (api | horizon | ditto) and a lifecycle
   (requested | active | paused | failed | closed).

If SDIO_TOKEN is set, every /federation/* call must carry it in X-SDIO-Token.
"""

import concurrent.futures as cf
import hashlib
import importlib.util
import json
import os
import traceback

from flask import Flask, jsonify, request

import sdio_common as C

HERE = os.path.dirname(os.path.abspath(__file__))
app = Flask(__name__)

_FN_CACHE = {}


def load_function(name):
    if name not in _FN_CACHE:
        path = os.path.join(HERE, C.FUNCTION_FILES[name])
        spec = importlib.util.spec_from_file_location("fn_" + name, path)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        _FN_CACHE[name] = mod.main
    return _FN_CACHE[name]


ID_TO_NAME = {v: k for k, v in C.FUNCTION_IDS.items()}


def run_function(name, **kwargs):
    """Call a federator function in-process and decode its JSON output."""
    out = load_function(name)(**kwargs)
    try:
        return json.loads(out)
    except (TypeError, ValueError):
        return out


# --------------------------------------------------------- FaaS endpoint ----
@app.route("/v1/executions/", methods=["POST"])
def execute():
    body = request.get_json(silent=True) or {}
    name = ID_TO_NAME.get(body.get("function_id"))
    if not name:
        return jsonify({"error": "Unknown function_id: %s" % body.get("function_id")}), 404
    try:
        kwargs = json.loads(body.get("input") or "{}")
        output = load_function(name)(**kwargs)
        return jsonify({"result": json.dumps({"output": output})})
    except Exception as e:  # noqa: BLE001 - mirror the platform: 500 + message
        traceback.print_exc()
        return jsonify({"error": str(e)}), 500


@app.route("/health")
def health():
    try:
        db = C.fed_db()
        db.close()
        return jsonify({"res": 0, "db": "up"})
    except Exception as e:  # noqa: BLE001
        return jsonify({"res": -1, "db": str(e)}), 503


# --------------------------------------------------------------- helpers ----
def guard():
    tok = C.env("SDIO_TOKEN")
    if tok and request.headers.get("X-SDIO-Token") != tok:
        return jsonify({"error": "unauthorized"}), 401
    return None


def rows(sql, args=()):
    db = C.fed_db()
    try:
        cur = db.cursor()
        cur.execute(sql, args)
        cols = [d[0] for d in cur.description]
        return [dict(zip(cols, r)) for r in cur.fetchall()]
    finally:
        db.close()


def execute_sql(sql, args=()):
    db = C.fed_db()
    try:
        cur = db.cursor()
        cur.execute(sql, args)
        db.commit()
    finally:
        db.close()


def jsonable(o):
    return json.loads(json.dumps(o, default=str))


def channel_id(src_sb, topic, dest_sb, dest_broker, dest_topic):
    raw = "|".join([src_sb or "", topic, dest_sb, dest_broker, dest_topic])
    return "ch-" + hashlib.sha1(raw.encode()).hexdigest()[:12]


def sb_by_name(name):
    r = rows("SELECT name, ip, domain FROM superbrokers WHERE name = %s", (name,))
    return r[0] if r else None


def sb_by_domain(domain):
    r = rows("SELECT name, ip, domain FROM superbrokers WHERE domain = %s", (domain,))
    return r[0] if r else None


def sb_by_ip(ip):
    r = rows("SELECT name, ip, domain FROM superbrokers WHERE ip = %s", (ip,))
    return r[0] if r else None


def headers_for_sb():
    tok = C.env("SDIO_TOKEN")
    return {"X-SDIO-Token": tok} if tok else {}


def sb_call(ip, method, path, body=None):
    import requests
    r = requests.request(method, "http://%s:%d%s" % (ip, C.sb_port(), path),
                         json=body, headers=headers_for_sb(), timeout=C.sb_timeout())
    try:
        return r.status_code, r.json()
    except ValueError:
        return r.status_code, {"raw": r.text}


def probe_sb(sb):
    """Fetch one SuperBroker's /state; never raises."""
    out = {"name": sb["name"], "ip": sb["ip"], "domain": sb["domain"], "reachable": False}
    try:
        code, body = sb_call(sb["ip"], "GET", "/state")
        if code == 200:
            out.update(body)
            out["reachable"] = True
        else:
            out["error"] = "HTTP %s" % code
    except Exception as e:  # noqa: BLE001
        out["error"] = str(e)
    return out


def all_sb_states():
    sbs = rows("SELECT name, ip, domain, status FROM superbrokers ORDER BY name")
    if not sbs:
        return []
    with cf.ThreadPoolExecutor(max_workers=min(8, len(sbs))) as ex:
        return list(ex.map(probe_sb, sbs))


def live_route(states, src_ip, topic, dest_ip, dest_broker):
    for s in states:
        if s["ip"] != src_ip:
            continue
        for r in s.get("routes", []):
            if r["Topic"] == topic and r["destSBIP"] == dest_ip and r["destBrokerName"] == dest_broker:
                return r
    return None


def enrich_channels(states):
    """Join stored channels with what the source SuperBroker reports."""
    chans = rows("SELECT * FROM channels ORDER BY created_at DESC")
    sb_ip = {s["name"]: s["ip"] for s in states}
    out = []
    for c in chans:
        c = jsonable(c)
        src_ip = sb_ip.get(c.get("src_sb"))
        dst_ip = sb_ip.get(c.get("dest_sb"))
        live = live_route(states, src_ip, c["topic"], dst_ip, c["dest_broker"]) if src_ip and dst_ip else None
        c["live"] = None
        if live:
            c["live"] = {"active": bool(live["active"]), "delivered": live.get("delivered", 0),
                         "queued": live.get("queued", 0), "last_event": str(live.get("last_event") or "")}
            if c["state"] in ("requested", "active", "paused"):
                c["state"] = "active" if live["active"] else "paused"
        elif c["state"] in ("active", "paused") and src_ip:
            c["state"] = "orphaned"  # the SuperBroker lost the route (e.g. broker re-registered)
        out.append(c)
    return out


def upsert_channel(cid, topic, src_sb, dest_sb, dest_broker, dest_topic, requested_by, origin, state, detail):
    execute_sql(
        """INSERT INTO channels (channel_id, topic, src_sb, dest_sb, dest_broker, dest_topic, requested_by, origin, state, detail)
           VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)
           ON DUPLICATE KEY UPDATE state = VALUES(state), detail = VALUES(detail),
             requested_by = VALUES(requested_by), origin = VALUES(origin)""",
        (cid, topic, src_sb, dest_sb, dest_broker, dest_topic, requested_by, origin, state, detail))
    execute_sql(
        """INSERT IGNORE INTO requests (Topic, SourceDomain, DestDomain, DestBroker, DestTopic)
           VALUES (%s, %s, %s, %s, %s)""",
        (topic, topic.split(".")[0], dest_topic.split(".")[0], dest_broker, dest_topic))


def get_channel(cid):
    r = rows("SELECT * FROM channels WHERE channel_id = %s", (cid,))
    return r[0] if r else None


def set_state(cid, state, detail=None):
    execute_sql("UPDATE channels SET state = %s, detail = COALESCE(%s, detail) WHERE channel_id = %s",
                (state, detail, cid))


OK_PREFIX = "Request completed"


# ------------------------------------------------------- /federation API ----
@app.route("/federation/superbrokers")
def fed_superbrokers():
    g = guard()
    if g:
        return g
    states = all_sb_states()
    return jsonify([{k: s.get(k) for k in ("name", "ip", "domain", "reachable", "error", "status")}
                    | {"brokers": len(s.get("brokers", [])), "topics": len(s.get("topics", [])),
                       "routes": len(s.get("routes", []))} for s in states])


@app.route("/federation/channels")
def fed_channels():
    g = guard()
    if g:
        return g
    return jsonify(enrich_channels(all_sb_states()))


@app.route("/federation/channels/<cid>")
def fed_channel(cid):
    g = guard()
    if g:
        return g
    for c in enrich_channels(all_sb_states()):
        if c["channel_id"] == cid:
            return jsonify(c)
    return jsonify({"error": "unknown channel"}), 404


@app.route("/federation/system-state")
@app.route("/system-state")
def system_state():
    """Everything in one document: federation DB, every SuperBroker's state, channels."""
    g = guard()
    if g:
        return g
    states = all_sb_states()
    return jsonify(jsonable({
        "superbrokers": [{"name": s["name"], "ip": s["ip"], "domain": s["domain"],
                          "reachable": s["reachable"], "error": s.get("error")} for s in states],
        "channels": enrich_channels(states),
        "federator_requests": rows("SELECT Topic, SourceDomain, DestDomain, DestBroker, DestTopic FROM requests"),
        "superbroker_states": states,
    }))


def _need(body, *keys):
    missing = [k for k in keys if not body.get(k)]
    return ("missing: " + ", ".join(missing)) if missing else None


@app.route("/federation/rewire", methods=["POST"])
def fed_rewire():
    """Request a new channel. Body: topic, dest_sb, dest_broker, dest_topic, [src_sb], [requested_by], [origin]."""
    g = guard()
    if g:
        return g
    b = request.get_json(silent=True) or {}
    err = _need(b, "topic", "dest_sb", "dest_broker", "dest_topic")
    if err:
        return jsonify({"error": err}), 400
    topic, src_name = b["topic"], b.get("src_sb") or ""
    dest_sb, dest_broker, dest_topic = b["dest_sb"], b["dest_broker"], b["dest_topic"]
    who, origin = b.get("requested_by") or "", b.get("origin") or "api"

    dest = run_function("validateDest", destSBName=dest_sb, destBrokerName=dest_broker, destTopic=dest_topic)
    if dest.get("res") != 0 or not (dest.get("destSBIP") and dest.get("destBrokerName") and dest.get("destTopic")):
        why = ("destination SuperBroker not registered" if dest.get("res") != 0 else
               "destination broker not found" if not dest.get("destBrokerName") else
               "destination topic must start with the destination domain and must not exist yet")
        return jsonify({"error": "destination invalid", "detail": why}), 422
    src = run_function("validateSrc", srcSBName=src_name, destSBName=dest_sb, Topic=topic)
    if src.get("res") != 0:
        return jsonify({"error": "source invalid",
                        "detail": "topic not found on any SuperBroker (give a full <domain>.<topic> and the source SB, or a topic that exists)"}), 422
    fq_topic = src["Topic"]
    src_sb = sb_by_ip(src["srcSBIP"])
    src_sb_name = src_sb["name"] if src_sb else src_name
    cid = channel_id(src_sb_name, fq_topic, dest_sb, dest_broker, dest_topic)

    res = run_function("rewire", topic=fq_topic, srcSBName=src_sb_name, destSBName=dest_sb,
                       destBrokerName=dest_broker, destTopic=dest_topic)
    ok = isinstance(res, str) and res.startswith(OK_PREFIX)
    upsert_channel(cid, fq_topic, src_sb_name, dest_sb, dest_broker, dest_topic, who, origin,
                   "active" if ok else "failed", str(res)[:250])
    return jsonify({"channel_id": cid, "ok": ok, "result": res, "topic": fq_topic, "src_sb": src_sb_name}), (200 if ok else 502)


def _route_args(ch):
    src = sb_by_name(ch["src_sb"])
    dst = sb_by_name(ch["dest_sb"])
    if not src or not dst:
        return None
    return src, {"Topic": ch["topic"], "DestSBIP": dst["ip"], "DestBrokerName": ch["dest_broker"]}


@app.route("/federation/channels/<cid>/<action>", methods=["POST"])
def fed_channel_action(cid, action):
    """pause | resume | close (close removes the route from the SuperBroker)."""
    g = guard()
    if g:
        return g
    if action not in ("pause", "resume", "close"):
        return jsonify({"error": "unknown action"}), 404
    ch = get_channel(cid)
    if not ch:
        return jsonify({"error": "unknown channel"}), 404
    ra = _route_args(ch)
    if not ra:
        return jsonify({"error": "source or destination SuperBroker no longer registered"}), 409
    src, body = ra
    body = dict(body, active=(action == "resume"), remove=(action == "close"))
    try:
        code, resp = sb_call(src["ip"], "POST", "/setRouteActive", body)
    except Exception as e:  # noqa: BLE001
        return jsonify({"error": "source SuperBroker unreachable", "detail": str(e)}), 502
    if code != 200:
        return jsonify({"error": "SuperBroker refused", "detail": resp}), 502
    set_state(cid, {"pause": "paused", "resume": "active", "close": "closed"}[action])
    return jsonify({"channel_id": cid, "state": get_channel(cid)["state"]})


@app.route("/federation/reshape", methods=["POST"])
def fed_reshape():
    """Atomically move a source topic to a new destination (old routes of the topic are deactivated)."""
    g = guard()
    if g:
        return g
    b = request.get_json(silent=True) or {}
    err = _need(b, "topic", "dest_sb", "dest_broker", "dest_topic")
    if err:
        return jsonify({"error": err}), 400
    dest = run_function("validateDest", destSBName=b["dest_sb"], destBrokerName=b["dest_broker"], destTopic=b["dest_topic"])
    if dest.get("res") != 0 or not (dest.get("destBrokerName") and dest.get("destTopic")):
        return jsonify({"error": "destination invalid"}), 422
    src = run_function("validateSrc", srcSBName=b.get("src_sb") or "", destSBName=b["dest_sb"], Topic=b["topic"])
    if src.get("res") != 0:
        return jsonify({"error": "source invalid"}), 422
    src_sb = sb_by_ip(src["srcSBIP"])
    try:
        code, resp = sb_call(src["srcSBIP"], "POST", "/reshapeFlow", {
            "Topic": src["Topic"], "DestSBIP": dest["destSBIP"],
            "DestBrokerName": dest["destBrokerName"], "DestTopic": dest["destTopic"]})
    except Exception as e:  # noqa: BLE001
        return jsonify({"error": "source SuperBroker unreachable", "detail": str(e)}), 502
    ok = code == 200 and str(resp.get("res", "")).startswith("Flow reshaped")
    if ok:
        execute_sql("UPDATE channels SET state = 'paused', detail = 'replaced by reshape' WHERE topic = %s AND state IN ('active','requested')",
                    (src["Topic"],))
        cid = channel_id(src_sb["name"] if src_sb else "", src["Topic"], b["dest_sb"], b["dest_broker"], b["dest_topic"])
        upsert_channel(cid, src["Topic"], src_sb["name"] if src_sb else "", b["dest_sb"], b["dest_broker"],
                       b["dest_topic"], b.get("requested_by") or "", b.get("origin") or "api", "active", "reshaped")
        return jsonify({"ok": True, "channel_id": cid})
    return jsonify({"ok": False, "result": resp}), 502


@app.route("/federation/load", methods=["POST"])
def fed_load():
    """Set a destination broker's load so the SuperBroker queues instead of delivering. Body: sb, broker, current_load, max_load, status."""
    g = guard()
    if g:
        return g
    b = request.get_json(silent=True) or {}
    err = _need(b, "sb", "broker")
    if err:
        return jsonify({"error": err}), 400
    sb = sb_by_name(b["sb"])
    if not sb:
        return jsonify({"error": "unknown SuperBroker"}), 404
    try:
        code, resp = sb_call(sb["ip"], "POST", "/brokerLoad", {
            "BrokerName": b["broker"], "current_load": int(b.get("current_load", 0)),
            "max_load": int(b.get("max_load", 100)), "status": b.get("status", "ACTIVE")})
    except Exception as e:  # noqa: BLE001
        return jsonify({"error": "SuperBroker unreachable", "detail": str(e)}), 502
    return jsonify(resp), (200 if code == 200 else 502)


@app.route("/federation/process-pending", methods=["POST"])
def fed_process_pending():
    g = guard()
    if g:
        return g
    b = request.get_json(silent=True) or {}
    targets = [sb_by_name(b["sb"])] if b.get("sb") else rows("SELECT name, ip, domain FROM superbrokers")
    out = {}
    for sb in filter(None, targets):
        try:
            _, out[sb["name"]] = sb_call(sb["ip"], "POST", "/processPendingDeliveries", {})
        except Exception as e:  # noqa: BLE001
            out[sb["name"]] = {"error": str(e)}
    return jsonify(out)


if __name__ == "__main__":
    app.run(host=C.env("FEDERATOR_HOST", "0.0.0.0"), port=int(C.env("FEDERATOR_PORT", "7070")), threaded=True)
