#!/usr/bin/env python3
"""
test_sdio.py - the SDIO integration's decisions, checked with no Docker,
no database, no Ditto and no Keystone.

1. Ditto mapping       channel_twin, superbroker_twin, overview_props, fingerprint
2. Ditto requests      clean_request, plan_channel_commands, safe_id
3. Gateway             sanitize_body, build_sdio_record (accepted by the audit logger)
4. Federation functions validateSrc / rewire routing, with the DB and HTTP faked
5. Federator           channel ids are stable and distinct
6. Wiring              compose files parse, every COPY'd script exists, SQL has the tables
7. SuperBroker         node --check

    python3 scripts/test_sdio.py
    python3 scripts/test_sdio.py -v
"""

import importlib.util
import json
import pathlib
import shutil
import subprocess
import sys

HERE = pathlib.Path(__file__).resolve().parent
ROOT = HERE.parent
FED = ROOT / "sdio" / "federator"
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(FED))


def load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


bridge = load("sdio_bridge", HERE / "s4t_sdio_ditto_bridge.py")
gateway = load("sdio_gateway", HERE / "s4t_sdio_gateway.py")
audit = load("audit_logger", HERE / "s4t_audit_logger.py")

PASSED = FAILED = 0
VERBOSE = "-v" in sys.argv


def check(name, cond, detail=""):
    global PASSED, FAILED
    if cond:
        PASSED += 1
        if VERBOSE:
            print("  ok   " + name)
    else:
        FAILED += 1
        print("  FAIL " + name + (" :: " + str(detail) if detail else ""))


CH = {"channel_id": "ch-aaaaaaaaaaaa", "topic": "domain1.t", "src_sb": "SB1", "dest_sb": "SB2",
      "dest_broker": "B2", "dest_topic": "domain2.t", "state": "active", "origin": "horizon",
      "requested_by": "alice", "detail": "Request completed",
      "live": {"active": True, "delivered": 5, "queued": 1, "last_event": "2026-01-01T00:00:00Z"}}

# ---- 1. mapping -----------------------------------------------------------
attrs, props = bridge.channel_twin(CH)
check("channel twin carries state and endpoints",
      props["state"] == "active" and props["source"] == {"superbroker": "SB1", "topic": "domain1.t"}
      and props["destination"]["broker"] == "B2" and props["delivered"] == 5 and props["queued"] == 1)
check("channel twin attributes name the kind", attrs["kind"] == "sdio-channel" and attrs["origin"] == "horizon")
a2, p2 = bridge.channel_twin(dict(CH, live=None))
check("channel without live data has zero counters", p2["delivered"] == 0 and p2["lastEvent"] is None)

sb = {"name": "SB1", "ip": "10.0.0.2", "domain": "domain1", "reachable": True}
a3, p3 = bridge.superbroker_twin(sb, {"brokers": [{"name": "B1"}], "topics": [{"topic": "b"}, {"topic": "a"}],
                                       "routes": [1, 2], "pending": {"PENDING": 3}})
check("superbroker twin lists sorted topics and queue", p3["topics"] == ["a", "b"] and p3["queued"] == 3
      and p3["routes"] == 2 and p3["brokers"] == ["B1"])
a4, p4 = bridge.superbroker_twin(dict(sb, reachable=False, error="timeout"), None)
check("unreachable superbroker still maps", p4["reachable"] is False and p4["error"] == "timeout" and p4["topics"] == [])

state = {"superbrokers": [sb, dict(sb, name="SB2", domain="domain2", reachable=False)],
         "channels": [CH, dict(CH, state="paused"), dict(CH, state="failed"), dict(CH, state="orphaned")],
         "superbroker_states": [{"name": "SB1", "pending": {"PENDING": 2}}, {"name": "SB2"}]}
ov = bridge.overview_props(state)
check("overview counts", ov["superbrokersTotal"] == 2 and ov["superbrokersUp"] == 1 and ov["channelsActive"] == 1
      and ov["channelsPaused"] == 1 and ov["channelsFailed"] == 2 and ov["queued"] == 2
      and ov["domains"] == ["domain1", "domain2"], ov)
check("fingerprint is order independent", bridge.fingerprint({"a": 1, "b": 2}) == bridge.fingerprint({"b": 2, "a": 1}))
check("fingerprint changes with content", bridge.fingerprint({"a": 1}) != bridge.fingerprint({"a": 2}))

# ---- 2. requests ----------------------------------------------------------
good = {"topic": "domain1.t", "dest_sb": "SB2", "dest_broker": "B2", "dest_topic": "domain2.t"}
mode, body, err = bridge.clean_request(good)
check("valid request defaults to create", (mode, err) == ("create", None) and body["topic"] == "domain1.t")
check("reshape mode accepted", bridge.clean_request(dict(good, mode="reshape"))[0] == "reshape")
check("unknown mode refused", bridge.clean_request(dict(good, mode="delete"))[2] is not None)
check("missing field named", "dest_broker" in bridge.clean_request({k: v for k, v in good.items() if k != "dest_broker"})[2])
check("non-string field refused", bridge.clean_request(dict(good, topic=["x"]))[2] is not None)
check("oversized field refused", bridge.clean_request(dict(good, topic="x" * 101))[2] is not None)
check("non-object refused", bridge.clean_request("nope")[2] is not None)
check("unknown keys are dropped", "evil" not in bridge.clean_request(dict(good, evil="x"))[1])

chans = {"ch-1": {"state": "active"}, "ch-2": {"state": "paused"}}
todo, clear = bridge.plan_channel_commands(
    {"sdio:ch-1": "paused", "sdio:ch-2": "paused", "sdio:ch-3": "closed", "sdio:ch-1x": "bogus"}, chans, "sdio")
check("pause an active channel", ("ch-1", "pause", "paused") in todo)
check("already satisfied is cleared, not executed", ("sdio:ch-2", "already paused") in clear and len(todo) == 1)
check("unknown channel and bad value are cleared", {r for _, r in clear} >= {"unknown channel"}
      and any("invalid" in r for _, r in clear))
check("resume maps to active", bridge.plan_channel_commands({"sdio:ch-2": "active"}, chans, "sdio")[0]
      == [("ch-2", "resume", "active")])
check("safe_id strips unsafe characters", bridge.safe_id("SB 1/x") == "SB-1-x")

# ---- 3. gateway -----------------------------------------------------------
clean = gateway.sanitize_body({"topic": " t ", "dest_sb": 5, "evil": "x", "src_sb": True, "dest_topic": None},
                              ("topic", "src_sb", "dest_sb", "dest_topic"))
check("sanitize keeps strings/ints, trims, drops the rest",
      clean == {"topic": "t", "dest_sb": 5}, clean)
rec = gateway.build_sdio_record("alice", "proj", "create", "ch-aaaaaaaaaaaa", "{}", 200, "cid")
accepted = audit.record_from_operator_event(json.dumps(rec).encode())
check("audit logger accepts the gateway's record", accepted is not None and accepted["machine_action"] == "sdio.channel.create")
bad = gateway.build_sdio_record("alice", "proj", "close", "ch-x", "refused", 502, "cid")
check("a refused change is recorded as failure", bad["action"]["outcome"] == "failure")
rec2 = json.loads(json.dumps(rec)); rec2.pop("actor")
check("record shape is checked by the audit logger (negative control)",
      audit.record_from_operator_event(json.dumps(rec2).encode()) is None)

# ---- 4. federation functions with faked DB / HTTP ---------------------------
import sdio_common as C  # noqa: E402


class FakeCur:
    def __init__(self, table):
        self.table, self.q, self.a = table, None, None

    def execute(self, q, a=()):
        self.q, self.a = q, a

    def fetchall(self):
        return [r for r in self.table if self._match(r)]

    def fetchone(self):
        r = self.fetchall()
        return r[0] if r else None

    def _match(self, row):
        # rows are (ip, name, domain)
        if "WHERE domain" in self.q:
            return row[2] == self.a[0]
        return False


class FakeDb:
    def __init__(self, table): self.table = table
    def cursor(self): return FakeCur(self.table)
    def close(self): pass
    def commit(self): pass


TABLE = [("10.0.0.2", "SB1", "domain1"), ("10.0.0.4", "SB2", "domain2")]
C.fed_db = lambda: FakeDb(TABLE)
vs = load("fn_vs", FED / "functions" / "validateSrc.py")
vs.fed_db = C.fed_db
calls = []


def fake_call(fid, payload):
    calls.append((fid, payload))
    names = {v: k for k, v in C.FUNCTION_IDS.items()}
    n = names[fid]
    if n == "confirmSBDomain":
        return {"res": 0 if payload["SBDomain"] in ("domain1", "domain2") else -1}
    if n == "getSBIP":
        return {"res": 0, "SBIP": "10.0.0.2"}
    if n == "discoverSBTopic":
        return {"res": 0, "srcSBIP": "10.0.0.2", "Topic": "domain1." + payload["Topic"]}
    raise AssertionError(n)


vs.call_function = fake_call
r = json.loads(vs.main("SB1", "SB2", "domain1.t"))
check("validateSrc: qualified topic + named SB -> getSBIP", r == {"res": 0, "srcSBIP": "10.0.0.2", "Topic": "domain1.t"}, r)
r = json.loads(vs.main("", "SB2", "domain1.t"))
check("validateSrc: qualified topic, no SB name -> resolved by domain, no discovery",
      r["res"] == 0 and r["srcSBIP"] == "10.0.0.2" and r["Topic"] == "domain1.t"
      and not any(c[0] == C.FUNCTION_IDS["discoverSBTopic"] for c in calls[2:]), r)
r = json.loads(vs.main("", "SB2", "temperature"))
check("validateSrc: bare topic -> discovery", r["Topic"] == "domain1.temperature", r)
check("validateSrc: empty topic refused", json.loads(vs.main("SB1", "SB2", ""))["res"] == -1)

rw = load("fn_rw", FED / "functions" / "rewire.py")
posted = []
rw.sb_post = lambda ip, path, body=None, params=None: posted.append((ip, path, body)) or {"res": "Request completed"}


def fake_call2(fid, payload):
    n = {v: k for k, v in C.FUNCTION_IDS.items()}[fid]
    if n == "validateDest":
        return {"res": 0, "destSBIP": "10.0.0.4", "destBrokerName": payload["destBrokerName"], "destTopic": payload["destTopic"]}
    if n == "validateSrc":
        return {"res": 0, "srcSBIP": "10.0.0.2", "Topic": payload["Topic"]}


rw.call_function = fake_call2
out = rw.main("domain1.t", "SB1", "SB2", "B2", "domain2.t")
check("rewire posts the route to the SOURCE SuperBroker",
      out == "Request completed" and posted == [("10.0.0.2", "/requestDataForwarding", {
          "Topic": "domain1.t", "DestSBIP": "10.0.0.4", "DestBrokerName": "B2", "DestTopic": "domain2.t"})], (out, posted))
rw.call_function = lambda fid, p: ({"res": 0, "destSBIP": "x", "destBrokerName": "", "destTopic": ""}
                                   if fid == C.FUNCTION_IDS["validateDest"] else {"res": 0})
check("rewire refuses an incomplete destination", rw.main("t", "SB1", "SB2", "B2", "d") == "Destination invalid")

check("rewire has a stable function id", C.FUNCTION_IDS["rewire"] == "364f1ade-0a5b-5ceb-b348-8804ee4403ab")
check("every function id has a file", set(C.FUNCTION_IDS) == set(C.FUNCTION_FILES)
      and all((FED / p).exists() for p in C.FUNCTION_FILES.values()))

# ---- 5. federator ids -------------------------------------------------------
import types  # noqa: E402
try:
    fed = load("fed_mod", FED / "federator.py")
    a = fed.channel_id("SB1", "t", "SB2", "B", "d")
    check("channel id is stable", a == fed.channel_id("SB1", "t", "SB2", "B", "d") and a.startswith("ch-") and len(a) == 15)
    check("channel id differs per route", a != fed.channel_id("SB1", "t", "SB2", "B", "d2"))
except ImportError as exc:
    print("  skip federator import (%s)" % exc)

# ---- 6. wiring ----------------------------------------------------------------
try:
    import yaml
    for f in ("docker-compose.sdio.yml", "docker-compose.sdio-ditto.yml"):
        d = yaml.safe_load((ROOT / f).read_text())
        check(f + " parses and has services", bool(d.get("services")))
    sd = yaml.safe_load((ROOT / "docker-compose.sdio.yml").read_text())["services"]
    check("overlay defines the five core services", {"sdio-db", "sdio-federator", "sdio-superbroker", "sdio-broker",
                                                     "s4t-sdio-gateway"} <= set(sd))
    check("second domain is opt-in", sd["sdio-superbroker-2"].get("profiles") == ["sdio-second-domain"])
    mounts = " ".join(sd["iotronic-ui"]["volumes"])
    check("Horizon mounts exist", "iot_sdio" in mounts and (ROOT / "panels" / "_6007_iot_sdio_panel.py").exists()
          and (ROOT / "panels" / "iot_sdio" / "views.py").exists())
except ImportError:
    print("  skip compose parse (no PyYAML)")
df = (ROOT / "docker" / "ditto-tools" / "Dockerfile").read_text()
for s in ("s4t_sdio_gateway.py", "s4t_sdio_ditto_bridge.py"):
    check("Dockerfile copies " + s, "COPY scripts/" + s in df and (HERE / s).exists())
sql = (ROOT / "sdio" / "db" / "init-sdio.sql").read_text()
check("init SQL creates the federation tables", all(t in sql for t in ("superbrokers", "requests", "channels", "sbdb2")))

# ---- 7. node --------------------------------------------------------------------
if shutil.which("node"):
    p = subprocess.run(["node", "--check", str(ROOT / "sdio" / "superbroker" / "controllerSB.js")],
                       capture_output=True, text=True)
    check("controllerSB.js parses", p.returncode == 0, p.stderr)
else:
    print("  skip node check (node not installed)")

print("%d passed, %d failed" % (PASSED, FAILED))
sys.exit(1 if FAILED else 0)
