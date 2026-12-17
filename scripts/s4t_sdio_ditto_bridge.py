#!/usr/bin/env python3
"""
s4t_sdio_ditto_bridge.py

Lets Eclipse Ditto OBSERVE and REQUEST the setup of SDIO channels in the
federated scenario. It is the SDIO counterpart of s4t_ditto_bridge.py, with
the same convention: Ditto holds `properties` (what is) and
`desiredProperties` (what someone wants); this process makes the first
reflect the federation and acts on the second.

    SDIO federation                          Ditto (namespace `sdio`)
    ---------------                          -------------------------
    SuperBroker N     --observe-->           sdio:sb-<name>        feature `superbroker`
    channel (route)   --observe-->           sdio:ch-<id>          feature `channel`
    whole federation  --observe-->           sdio:federation       feature `overview`

    request a channel  <--desired--          sdio:federation       feature `requests`
    pause/resume/close <--desired--          sdio:ch-<id>          feature `channel`

OBSERVING. Every POLL seconds the federator's system state is read and each
twin is written ONLY IF it changed since the last write (a hash is kept per
twin), and with `if-equal: skip` as well, so an idle federation produces no
Ditto events. That matters: the audit logger records every twin event, and the
connection that feeds it listens to all namespaces.

REQUESTING. Two places, both under desiredProperties:

  1. sdio:federation / features/requests/desiredProperties/<request-id> =
         {"topic": "domain1.temperature", "dest_sb": "SB2",
          "dest_broker": "Broker1D2", "dest_topic": "domain2.temperature",
          "src_sb": "SB1",            (optional)
          "mode": "create"|"reshape"} (optional, default create)
     The bridge runs it, writes the outcome to
     features/requests/properties/<request-id> and clears the desired entry,
     so a request is executed once.

  2. sdio:ch-<id> / features/channel/desiredProperties/state =
         "active" | "paused" | "closed"
     The bridge pauses, resumes or closes the route when this differs from
     the observed state, writes the outcome to properties/last_command and
     clears the desired value.

Every change made on a twin's behalf is audited through s4t.audit.ingest with
source `ditto`. Ditto authenticates everyone as one shared subject, so the
operator behind a twin write is not known here; Horizon is the route that
records a named person.

DEPENDENCIES
    pip install aiohttp aio-pika
"""

import argparse
import asyncio
import hashlib
import json
import logging
import os
import re
import sys
import time
import uuid
from datetime import datetime, timezone

LOG = logging.getLogger("sdio-ditto-bridge")

SCHEMA_VERSION = "1.0"
CHANNEL_ACTIONS = {"paused": "pause", "active": "resume", "closed": "close"}
REQUEST_FIELDS = ("topic", "src_sb", "dest_sb", "dest_broker", "dest_topic")
KEEP_RESULTS = 20


def now_iso():
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"


def safe_id(text):
    """Ditto thing names allow letters, digits and - _ . only (plus the
    namespace colon); anything else becomes '-'."""
    return re.sub(r"[^A-Za-z0-9_.-]", "-", str(text))


# =========================================================================
# Pure mapping: federation state -> twins   (unit tested, no I/O)
# =========================================================================
def channel_twin(ch):
    """One channel -> (attributes, feature properties)."""
    live = ch.get("live") or {}
    attrs = {
        "kind": "sdio-channel",
        "channelId": ch["channel_id"],
        "origin": ch.get("origin"),
        "requestedBy": ch.get("requested_by"),
    }
    props = {
        "state": ch.get("state"),
        "detail": ch.get("detail"),
        "source": {"superbroker": ch.get("src_sb"), "topic": ch.get("topic")},
        "destination": {"superbroker": ch.get("dest_sb"), "broker": ch.get("dest_broker"),
                        "topic": ch.get("dest_topic")},
        "delivered": int(live.get("delivered") or 0),
        "queued": int(live.get("queued") or 0),
        "lastEvent": live.get("last_event") or None,
    }
    return attrs, props


def superbroker_twin(sb, detail):
    """One SuperBroker (+ its /state document, if it answered) -> twin parts."""
    detail = detail or {}
    attrs = {"kind": "sdio-superbroker", "name": sb["name"], "domain": sb.get("domain")}
    props = {
        "reachable": bool(sb.get("reachable")),
        "address": sb.get("ip"),
        "brokers": [b["name"] for b in detail.get("brokers", [])],
        "topics": sorted(t["topic"] for t in detail.get("topics", [])),
        "routes": len(detail.get("routes", [])),
        "queued": int((detail.get("pending") or {}).get("PENDING", 0)),
        "error": sb.get("error"),
    }
    return attrs, props


def overview_props(state):
    chans = state.get("channels", [])
    sbs = state.get("superbrokers", [])
    count = lambda *st: sum(1 for c in chans if c.get("state") in st)  # noqa: E731
    queued = sum(int((s.get("pending") or {}).get("PENDING", 0))
                 for s in state.get("superbroker_states", []))
    return {
        "superbrokersTotal": len(sbs),
        "superbrokersUp": sum(1 for s in sbs if s.get("reachable")),
        "channelsActive": count("active"),
        "channelsPaused": count("paused", "requested"),
        "channelsFailed": count("failed", "orphaned"),
        "queued": queued,
        "domains": sorted(s["domain"] for s in sbs if s.get("domain")),
    }


def fingerprint(obj):
    return hashlib.sha1(json.dumps(obj, sort_keys=True, default=str).encode()).hexdigest()


def clean_request(spec):
    """Validate one request entry from desiredProperties/requests.
    Returns (mode, body, error)."""
    if not isinstance(spec, dict):
        return None, None, "request must be an object"
    mode = spec.get("mode", "create")
    if mode not in ("create", "reshape"):
        return None, None, "mode must be create or reshape"
    body = {}
    for k in REQUEST_FIELDS:
        v = spec.get(k)
        if v is not None and not (isinstance(v, str) and len(v) <= 100):
            return None, None, "%s must be a string of at most 100 characters" % k
        if v:
            body[k] = v.strip()
    missing = [k for k in ("topic", "dest_sb", "dest_broker", "dest_topic") if not body.get(k)]
    if missing:
        return None, None, "missing: " + ", ".join(missing)
    return mode, body, None


def plan_channel_commands(desired_by_thing, channels_by_id, namespace):
    """Which channels need an action, given their desired state.

    desired_by_thing: {thingId: desired state string}
    Returns [(channel_id, action, desired)] and [(thingId, reason)] for values
    that are invalid or already satisfied (to be cleared).
    """
    todo, clear = [], []
    prefix = namespace + ":"
    for thing_id, want in desired_by_thing.items():
        if want not in CHANNEL_ACTIONS:
            clear.append((thing_id, "invalid desired state %r" % (want,)))
            continue
        cid = thing_id[len(prefix):] if thing_id.startswith(prefix) else thing_id
        ch = channels_by_id.get(cid)
        if ch is None:
            clear.append((thing_id, "unknown channel"))
        elif ch.get("state") == want:
            clear.append((thing_id, "already %s" % want))
        else:
            todo.append((cid, CHANNEL_ACTIONS[want], want))
    return todo, clear


# =========================================================================
# I/O
# =========================================================================
class Bridge:
    def __init__(self, o):
        self.o = o
        self.session = None
        self.known = set()          # twins known to exist
        self.written = {}           # thingId -> fingerprint of last write
        self.result_order = []      # request ids, oldest first
        self.audit_channel = None
        self.cycles = self.writes = self.commands = self.errors = 0

    # ---- Ditto -----------------------------------------------------------
    def thing(self, name):
        return "%s:%s" % (self.o.namespace, name)

    async def ditto(self, method, path, body=None, headers=None, params=None):
        import aiohttp
        h = {"Accept": "application/json"}
        if body is not None:
            h["Content-Type"] = ("application/merge-patch+json" if method == "PATCH"
                                 else "application/json")
        h.update(headers or {})
        async with self.session.request(
                method, self.o.ditto_url + path, data=json.dumps(body) if body is not None else None,
                headers=h, params=params, auth=aiohttp.BasicAuth(self.o.ditto_user, self.o.ditto_pass),
                timeout=aiohttp.ClientTimeout(total=self.o.timeout)) as r:
            try:
                data = await r.json(content_type=None)
            except Exception:
                data = None
            return r.status, data

    async def ensure_policy(self):
        pid = self.o.policy_id
        status, _ = await self.ditto("GET", "/api/2/policies/" + pid)
        if status == 200:
            return
        subject = self.o.policy_subject
        grant = {"grant": ["READ", "WRITE"], "revoke": []}
        body = {"entries": {"owner": {
            "subjects": {subject: {"type": "sdio federation operators"}},
            "resources": {"thing:/": grant, "policy:/": grant,
                          "message:/": grant}}}}
        status, data = await self.ditto("PUT", "/api/2/policies/" + pid, body)
        if status not in (200, 201, 204):
            raise RuntimeError("cannot create policy %s: %s %s" % (pid, status, data))
        LOG.info("created policy %s for %s", pid, subject)

    async def ensure_thing(self, thing_id, attributes):
        if thing_id in self.known:
            return
        body = {"policyId": self.o.policy_id, "attributes": attributes}
        status, data = await self.ditto("PUT", "/api/2/things/" + thing_id, body,
                                        headers={"If-None-Match": "*"})
        if status in (200, 201, 204, 412):     # 412 = it already exists
            self.known.add(thing_id)
            if status in (200, 201, 204):
                LOG.info("created twin %s", thing_id)
            return
        raise RuntimeError("cannot create twin %s: %s %s" % (thing_id, status, data))

    async def observe(self, thing_id, attributes, feature, props):
        """Write one twin, only when it changed."""
        fp = fingerprint([attributes, props])
        if self.written.get(thing_id) == fp:
            return
        await self.ensure_thing(thing_id, attributes)
        patch = {"attributes": attributes, "features": {feature: {"properties": props}}}
        status, data = await self.ditto("PATCH", "/api/2/things/" + thing_id, patch,
                                        headers={"if-equal": "skip"})
        # 412 = "if-equal: skip" found the twin already identical: that is the
        # outcome we want, not a failure (it happens after every restart, when
        # the bridge has no memory of what it wrote).
        if status not in (200, 201, 204, 304, 412):
            raise RuntimeError("cannot update twin %s: %s %s" % (thing_id, status, data))
        self.written[thing_id] = fp
        self.writes += 1

    async def patch_path(self, path, value):
        status, data = await self.ditto("PATCH", "/api/2/things/" + path, value)
        if status not in (200, 201, 204, 304):
            LOG.warning("PATCH %s -> %s %s", path, status, data)
        return status

    # ---- federator -------------------------------------------------------
    async def fed(self, method, path, body=None):
        import aiohttp
        h = {"X-SDIO-Token": self.o.sdio_token} if self.o.sdio_token else {}
        try:
            async with self.session.request(
                    method, self.o.federator_url + path, json=body, headers=h,
                    timeout=aiohttp.ClientTimeout(total=self.o.timeout * 2)) as r:
                try:
                    return r.status, await r.json()
                except Exception:
                    return r.status, {"error": "non-JSON answer"}
        except Exception as exc:
            return 502, {"error": "federator unreachable", "detail": str(exc)}

    # ---- audit -----------------------------------------------------------
    async def audit(self, verb, target, detail, status):
        if self.audit_channel is None or self.audit_channel.is_closed:
            return
        import aio_pika
        rec = {
            "schema_version": SCHEMA_VERSION, "event_id": str(uuid.uuid4()),
            "timestamp": now_iso(), "operator_name": None,
            "machine_name": target,
            "machine_action": {"create": "sdio.channel.create", "reshape": "sdio.channel.reshape",
                               "pause": "sdio.channel.pause", "resume": "sdio.channel.resume",
                               "close": "sdio.channel.close"}.get(verb, "sdio." + verb),
            "actor": {"type": "twin", "id": None, "name": "ditto", "project": None},
            "machine": {"id": target, "name": target, "namespace": self.o.namespace},
            "action": {"verb": verb, "target": "/sdio/" + verb, "detail": detail[:300],
                       "outcome": "success" if 200 <= status < 400 else "failure",
                       "status_code": int(status)},
            "source": "ditto", "twin_revision": None, "correlation_id": str(uuid.uuid4()),
        }
        try:
            await self.audit_channel.default_exchange.publish(
                aio_pika.Message(body=json.dumps(rec, separators=(",", ":"), sort_keys=True).encode(),
                                 content_type="application/json",
                                 delivery_mode=aio_pika.DeliveryMode.PERSISTENT),
                routing_key=self.o.ingest_queue)
        except Exception as exc:
            LOG.error("audit record lost: %s", exc)

    async def connect_audit(self):
        import aio_pika
        import urllib.parse as up
        url = "amqp://%s:%s@%s:%d/%s" % (
            up.quote(self.o.amqp_user, safe=""), up.quote(self.o.amqp_pass, safe=""),
            self.o.amqp_host, self.o.amqp_port, up.quote(self.o.amqp_vhost, safe=""))
        while True:
            try:
                conn = await aio_pika.connect_robust(url)
                self.audit_channel = await conn.channel()
                await self.audit_channel.declare_queue(self.o.ingest_queue, durable=True)
                LOG.info("audit queue %s ready", self.o.ingest_queue)
                return
            except Exception as exc:
                LOG.warning("audit queue not reachable yet: %s", exc)
                await asyncio.sleep(5)

    # ---- one cycle -------------------------------------------------------
    async def observe_all(self, state):
        await self.observe(self.thing("federation"),
                           {"kind": "sdio-federation"}, "overview", overview_props(state))
        details = {s["name"]: s for s in state.get("superbroker_states", [])}
        for sb in state.get("superbrokers", []):
            attrs, props = superbroker_twin(sb, details.get(sb["name"]))
            await self.observe(self.thing("sb-" + safe_id(sb["name"])), attrs, "superbroker", props)
        for ch in state.get("channels", []):
            attrs, props = channel_twin(ch)
            await self.observe(self.thing(ch["channel_id"]), attrs, "channel", props)

    async def act_on_requests(self):
        fed = self.thing("federation")
        status, desired = await self.ditto(
            "GET", "/api/2/things/%s/features/requests/desiredProperties" % fed)
        if status != 200 or not isinstance(desired, dict):
            return
        for rid, spec in sorted(desired.items()):
            rid_safe = safe_id(rid)
            mode, body, err = clean_request(spec)
            if err:
                result = {"status": "rejected", "detail": err}
            else:
                body = dict(body, origin="ditto", requested_by="ditto:" + rid_safe)
                code, resp = await self.fed(
                    "POST", "/federation/rewire" if mode == "create" else "/federation/reshape", body)
                ok = code == 200 and (resp.get("ok", True) is not False)
                result = {"status": "ok" if ok else "failed", "channelId": resp.get("channel_id"),
                          "detail": str(resp.get("detail") or resp.get("result") or resp.get("error") or "")[:200]}
                await self.audit(mode, resp.get("channel_id") or body["topic"],
                                 json.dumps(body, sort_keys=True), code)
                self.commands += 1
                if ok:
                    self.written.pop(self.thing("federation"), None)   # summary changes next cycle
            result["at"] = now_iso()
            await self.patch_path("%s/features/requests/properties" % fed, {rid_safe: result})
            await self.patch_path("%s/features/requests/desiredProperties" % fed, {rid: None})
            self.result_order.append(rid_safe)
        # keep the result map small
        while len(self.result_order) > KEEP_RESULTS:
            old = self.result_order.pop(0)
            await self.patch_path("%s/features/requests/properties" % fed, {old: None})

    async def act_on_channels(self, state):
        status, data = await self.ditto(
            "GET", "/api/2/search/things",
            params={"namespaces": self.o.namespace,
                    "filter": "exists(features/channel/desiredProperties/state)",
                    "fields": "thingId,features/channel/desiredProperties"})
        if status != 200 or not isinstance(data, dict):
            return
        desired = {}
        for item in data.get("items", []):
            st = (((item.get("features") or {}).get("channel") or {}).get("desiredProperties") or {}).get("state")
            if st is not None:
                desired[item["thingId"]] = st
        channels = {c["channel_id"]: c for c in state.get("channels", [])}
        todo, clear = plan_channel_commands(desired, channels, self.o.namespace)
        for thing_id, reason in clear:
            LOG.info("clearing desired state of %s: %s", thing_id, reason)
            await self.patch_path(thing_id + "/features/channel/desiredProperties", {"state": None})
        for cid, action, want in todo:
            code, resp = await self.fed("POST", "/federation/channels/%s/%s" % (cid, action))
            self.commands += 1
            await self.audit(action, cid, "desired=%s" % want, code)
            thing_id = self.thing(cid)
            await self.patch_path(thing_id + "/features/channel/properties", {"lastCommand": {
                "desired": want, "status": "ok" if code == 200 else "failed",
                "detail": str(resp.get("detail") or resp.get("error") or "")[:200], "at": now_iso()}})
            await self.patch_path(thing_id + "/features/channel/desiredProperties", {"state": None})
            self.written.pop(thing_id, None)      # observed state changes: rewrite next cycle

    async def cycle(self):
        code, state = await self.fed("GET", "/federation/system-state")
        if code != 200:
            raise RuntimeError("federator answered %s: %s" % (code, state))
        await self.observe_all(state)
        await self.act_on_requests()
        await self.act_on_channels(state)
        self.cycles += 1

    async def run(self):
        import aiohttp
        from pathlib import Path
        self.session = aiohttp.ClientSession()
        asyncio.ensure_future(self.connect_audit())
        hb = Path(self.o.heartbeat_file)
        policy_ready = False
        LOG.info("starting: federator=%s ditto=%s namespace=%s poll=%ss",
                 self.o.federator_url, self.o.ditto_url, self.o.namespace, self.o.poll)
        while True:
            try:
                if not policy_ready:
                    await self.ensure_policy()
                    policy_ready = True
                await self.cycle()
                hb.touch()
            except Exception as exc:
                self.errors += 1
                LOG.warning("cycle failed: %s", exc)
            await asyncio.sleep(self.o.poll)


def build_parser():
    e = os.environ.get
    p = argparse.ArgumentParser(description="Ditto <-> SDIO federation bridge.")
    p.add_argument("--federator-url", default=e("SDIO_FEDERATOR_URL", "http://sdio-federator:7070"))
    p.add_argument("--sdio-token", default=e("SDIO_TOKEN", ""))
    p.add_argument("--ditto-url", default=e("DITTO_URL", "http://ditto-nginx:80"))
    p.add_argument("--ditto-user", default=e("DITTO_USER", "s4t"))
    p.add_argument("--ditto-pass", default=e("DITTO_PASS", ""))
    p.add_argument("--namespace", default=e("SDIO_DITTO_NAMESPACE", "sdio"))
    p.add_argument("--policy-id", default=e("SDIO_DITTO_POLICY", None))
    p.add_argument("--policy-subject", default=e("SDIO_DITTO_SUBJECT", None))
    p.add_argument("--poll", type=float, default=float(e("SDIO_DITTO_POLL_SECONDS", 5)))
    p.add_argument("--timeout", type=float, default=float(e("SDIO_DITTO_TIMEOUT", 6)))
    p.add_argument("--amqp-host", default=e("S4T_AMQP_HOST", "rabbitmq"))
    p.add_argument("--amqp-port", type=int, default=int(e("S4T_AMQP_PORT", 5672)))
    p.add_argument("--amqp-user", default=e("S4T_AMQP_USER", "openstack"))
    p.add_argument("--amqp-pass", default=e("S4T_AMQP_PASS", "unime"))
    p.add_argument("--amqp-vhost", default=e("S4T_AMQP_VHOST", "/"))
    p.add_argument("--ingest-queue", default=e("AUDIT_OPERATOR_QUEUE", "s4t.audit.ingest"))
    p.add_argument("--heartbeat-file", default=e("HEARTBEAT_FILE", "/tmp/sdio-ditto-alive"))
    p.add_argument("-v", "--verbose", action="store_true")
    return p


def main(argv=None):
    o = build_parser().parse_args(argv)
    o.federator_url = o.federator_url.rstrip("/")
    o.ditto_url = o.ditto_url.rstrip("/")
    o.policy_id = o.policy_id or "%s:federation-operators" % o.namespace
    o.policy_subject = o.policy_subject or "nginx:%s" % o.ditto_user
    logging.basicConfig(level=logging.DEBUG if o.verbose else logging.INFO,
                        format="%(asctime)s %(levelname)-7s %(message)s", datefmt="%H:%M:%S")
    if not o.ditto_pass:
        LOG.error("DITTO_PASS is not set")
        return 2
    try:
        asyncio.run(Bridge(o).run())
    except KeyboardInterrupt:
        LOG.info("stopped")
    return 0


if __name__ == "__main__":
    sys.exit(main())
