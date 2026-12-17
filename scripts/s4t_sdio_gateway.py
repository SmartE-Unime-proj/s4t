#!/usr/bin/env python3
"""
s4t_sdio_gateway.py

The only door between the Horizon SDIO tab and the federation.

    Horizon (SDIO tab, server side)
        |  X-Auth-Token: the operator's own Keystone token
        v
    [ this ] --validate token--> Keystone
        |  --check role
        |  --> sdio-federator /federation/*
        +--operator record--> s4t.audit.ingest --> audit logger

Same shape and same rules as s4t_twin_api.py, whose token validator, role
helpers and audit-record conventions it reuses: the federator is never exposed
to the browser, its optional shared secret (SDIO_TOKEN) lives only here, and
every change an operator makes to a channel is recorded with their name.

ROUTES
    GET    /health
    GET    /sdio/overview                       any valid token (SDIO_READ_ROLES)
    GET    /sdio/superbrokers
    GET    /sdio/channels
    GET    /sdio/channels/<id>
    POST   /sdio/channels                       write role
           {topic, dest_sb, dest_broker, dest_topic, [src_sb]}
    POST   /sdio/channels/<id>/pause|resume|close   write role
    POST   /sdio/reshape                        write role
    POST   /sdio/load                           write role
           {sb, broker, current_load, max_load, status}
    POST   /sdio/process-pending                write role

FAILURE MODE
    Fail open, like the twin API: if the audit record cannot be queued the
    change stands and the loss is logged. SDIO_FAIL_CLOSED=1 refuses changes
    while the audit queue is unreachable.
"""

import argparse
import asyncio
import json
import logging
import os
import sys
import uuid

from s4t_twin_api import (TokenValidator, has_role, now_iso, parse_roles,
                          SCHEMA_VERSION)

LOG = logging.getLogger("sdio-gateway")

# machine_action recorded for each verb
ACTIONS = {
    "create": "sdio.channel.create",
    "pause": "sdio.channel.pause",
    "resume": "sdio.channel.resume",
    "close": "sdio.channel.close",
    "reshape": "sdio.channel.reshape",
    "load": "sdio.broker.load",
    "process-pending": "sdio.pending.process",
}


def build_sdio_record(user, project, verb, target, detail, status, correlation_id,
                      origin="horizon"):
    """One operator change -> one audit record, in the schema the audit logger
    already accepts. The 'machine' is the channel (or SuperBroker) acted on."""
    outcome = "success" if 200 <= int(status) < 400 else "failure"
    return {
        "schema_version": SCHEMA_VERSION,
        "event_id": str(uuid.uuid4()),
        "timestamp": now_iso(),
        "operator_name": user,
        "machine_name": target,
        "machine_action": ACTIONS.get(verb, "sdio." + verb),
        "actor": {"type": "human", "id": None, "name": user, "project": project},
        "machine": {"id": target, "name": target, "namespace": "sdio"},
        "action": {"verb": verb, "target": "/sdio/" + verb, "detail": detail,
                   "outcome": outcome, "status_code": int(status)},
        "source": origin,
        "twin_revision": None,
        "correlation_id": correlation_id,
    }


def sanitize_body(body, allowed):
    """Keep only known string/number fields; the federator validates the rest."""
    out = {}
    for k in allowed:
        v = (body or {}).get(k)
        if isinstance(v, (str, int)) and not isinstance(v, bool):
            out[k] = v.strip() if isinstance(v, str) else v
    return out


class Gateway:
    def __init__(self, opts):
        self.o = opts
        self.validator = TokenValidator(opts.keystone_url, opts.token_cache_ttl)
        self.write_roles = parse_roles(opts.write_roles)
        self.read_roles = parse_roles(opts.read_roles)
        self.session = None
        self.channel = None
        self.changes = self.records = self.record_failures = 0

    # ---- plumbing ------------------------------------------------------
    def fed_headers(self):
        return {"X-SDIO-Token": self.o.sdio_token} if self.o.sdio_token else {}

    async def fed(self, method, path, body=None):
        """(status, json). Never raises: a dead federator is a 502."""
        import aiohttp
        try:
            async with self.session.request(
                    method, self.o.federator_url + path, json=body,
                    headers=self.fed_headers(),
                    timeout=aiohttp.ClientTimeout(total=self.o.timeout)) as r:
                try:
                    return r.status, await r.json()
                except Exception:
                    return r.status, {"error": "federator returned a non-JSON body"}
        except Exception as exc:
            LOG.warning("federator unreachable: %s", exc)
            return 502, {"error": "federator unreachable", "detail": str(exc)}

    async def who(self, request, need_write):
        from aiohttp import web
        ident = await self.validator.validate(
            self.session, request.headers.get("X-Auth-Token"))
        if not ident:
            return None, web.json_response(
                {"error": "a valid Keystone token is required"}, status=401)
        needed = self.write_roles if need_write else self.read_roles
        if needed and not has_role(ident["roles"], needed):
            return None, web.json_response(
                {"error": "role required: one of %s" % ", ".join(sorted(needed))},
                status=403)
        return ident, None

    def audit_ready(self):
        return self.channel is not None and not self.channel.is_closed

    async def record(self, rec):
        import aio_pika
        if not self.audit_ready():
            self.record_failures += 1
            LOG.error("audit queue unavailable, NOT recorded: %s %s by %s",
                      rec["machine_action"], rec["machine_name"], rec["operator_name"])
            return False
        try:
            await self.channel.default_exchange.publish(
                aio_pika.Message(
                    body=json.dumps(rec, separators=(",", ":"), sort_keys=True).encode(),
                    content_type="application/json",
                    delivery_mode=aio_pika.DeliveryMode.PERSISTENT),
                routing_key=self.o.ingest_queue)
            self.records += 1
            return True
        except Exception as exc:
            self.record_failures += 1
            LOG.error("FAILED to record %s: %s", rec["machine_action"], exc)
            return False

    async def change(self, request, verb, method, path, body, target):
        """Run one state-changing call: auth, forward, audit."""
        from aiohttp import web
        ident, err = await self.who(request, need_write=True)
        if err:
            return err
        if self.o.fail_closed and not self.audit_ready():
            return web.json_response(
                {"error": "audit queue unavailable; change refused"}, status=503)
        status, payload = await self.fed(method, path, body)
        self.changes += 1
        # A new channel only has its id once the federator answered.
        tgt = (payload.get("channel_id") if isinstance(payload, dict) else None) or target
        detail = json.dumps({k: v for k, v in (body or {}).items()}, sort_keys=True)
        if status >= 400 and isinstance(payload, dict):
            detail += " -> " + str(payload.get("detail") or payload.get("error") or "")[:160]
        await self.record(build_sdio_record(
            ident["user"], ident["project"], verb, tgt, detail, status,
            str(uuid.uuid4())))
        return web.json_response(payload, status=status)

    async def read(self, request, path):
        from aiohttp import web
        _, err = await self.who(request, need_write=False)
        if err:
            return err
        status, payload = await self.fed("GET", path)
        return web.json_response(payload, status=status)

    # ---- routes --------------------------------------------------------
    async def health(self, _request):
        from aiohttp import web
        return web.json_response({
            "ok": True, "audit_queue": self.audit_ready(), "changes": self.changes,
            "records": self.records, "record_failures": self.record_failures})

    async def overview(self, request):
        return await self.read(request, "/federation/system-state")

    async def superbrokers(self, request):
        return await self.read(request, "/federation/superbrokers")

    async def channels(self, request):
        return await self.read(request, "/federation/channels")

    async def channel_detail(self, request):
        return await self.read(request, "/federation/channels/" + request.match_info["id"])

    async def create_channel(self, request):
        body = sanitize_body(await _json(request),
                             ("topic", "src_sb", "dest_sb", "dest_broker", "dest_topic"))
        body["origin"] = "horizon"
        return await self.change(request, "create", "POST", "/federation/rewire",
                                 dict(body, requested_by=await self._name(request)),
                                 body.get("topic") or "channel")

    async def channel_action(self, request):
        cid, action = request.match_info["id"], request.match_info["action"]
        if action not in ("pause", "resume", "close"):
            from aiohttp import web
            return web.json_response({"error": "unknown action"}, status=404)
        return await self.change(request, action, "POST",
                                 "/federation/channels/%s/%s" % (cid, action), None, cid)

    async def reshape(self, request):
        body = sanitize_body(await _json(request),
                             ("topic", "src_sb", "dest_sb", "dest_broker", "dest_topic"))
        body["origin"] = "horizon"
        return await self.change(request, "reshape", "POST", "/federation/reshape",
                                 dict(body, requested_by=await self._name(request)),
                                 body.get("topic") or "channel")

    async def load(self, request):
        body = sanitize_body(await _json(request),
                             ("sb", "broker", "current_load", "max_load", "status"))
        return await self.change(request, "load", "POST", "/federation/load", body,
                                 "%s/%s" % (body.get("sb"), body.get("broker")))

    async def process_pending(self, request):
        body = sanitize_body(await _json(request), ("sb",))
        return await self.change(request, "process-pending", "POST",
                                 "/federation/process-pending", body,
                                 body.get("sb") or "all")

    async def _name(self, request):
        ident = await self.validator.validate(
            self.session, request.headers.get("X-Auth-Token"))
        return (ident or {}).get("user", "")

    # ---- lifecycle -----------------------------------------------------
    async def connect_amqp(self):
        import aio_pika
        import urllib.parse as up
        url = "amqp://%s:%s@%s:%d/%s" % (
            up.quote(self.o.amqp_user, safe=""), up.quote(self.o.amqp_pass, safe=""),
            self.o.amqp_host, self.o.amqp_port, up.quote(self.o.amqp_vhost, safe=""))
        while True:
            try:
                conn = await aio_pika.connect_robust(url)
                self.channel = await conn.channel()
                await self.channel.declare_queue(self.o.ingest_queue, durable=True)
                LOG.info("audit queue %s ready", self.o.ingest_queue)
                return
            except Exception as exc:
                LOG.warning("audit queue not reachable yet: %s", exc)
                await asyncio.sleep(5)

    async def run(self):
        import aiohttp
        from aiohttp import web
        self.session = aiohttp.ClientSession()
        app = web.Application(client_max_size=64 * 1024)
        app.add_routes([
            web.get("/health", self.health),
            web.get("/sdio/overview", self.overview),
            web.get("/sdio/superbrokers", self.superbrokers),
            web.get("/sdio/channels", self.channels),
            web.get("/sdio/channels/{id}", self.channel_detail),
            web.post("/sdio/channels", self.create_channel),
            web.post("/sdio/channels/{id}/{action}", self.channel_action),
            web.post("/sdio/reshape", self.reshape),
            web.post("/sdio/load", self.load),
            web.post("/sdio/process-pending", self.process_pending),
        ])
        runner = web.AppRunner(app)
        await runner.setup()
        await web.TCPSite(runner, "0.0.0.0", self.o.port).start()
        LOG.info("listening on :%d federator=%s write_roles=%s",
                 self.o.port, self.o.federator_url, sorted(self.write_roles))
        if not self.write_roles:
            LOG.warning("SDIO_WRITE_ROLES is empty: every change will be refused")
        asyncio.ensure_future(self.connect_amqp())
        await asyncio.Event().wait()


async def _json(request):
    try:
        data = await request.json()
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def build_parser():
    e = os.environ.get
    p = argparse.ArgumentParser(description="SDIO gateway for Horizon.")
    p.add_argument("--port", type=int, default=int(e("SDIO_GATEWAY_PORT", 8893)))
    p.add_argument("--keystone-url", default=e("OS_AUTH_URL", "http://keystone:5000"))
    p.add_argument("--token-cache-ttl", type=float, default=float(e("TOKEN_CACHE_TTL", 60)))
    p.add_argument("--write-roles", default=e("SDIO_WRITE_ROLES", "admin"))
    p.add_argument("--read-roles", default=e("SDIO_READ_ROLES", ""))
    p.add_argument("--federator-url", default=e("SDIO_FEDERATOR_URL", "http://sdio-federator:7070"))
    p.add_argument("--sdio-token", default=e("SDIO_TOKEN", ""))
    p.add_argument("--timeout", type=float, default=float(e("SDIO_TIMEOUT", 12)))
    p.add_argument("--fail-closed", action="store_true", default=e("SDIO_FAIL_CLOSED", "") == "1")
    p.add_argument("--amqp-host", default=e("S4T_AMQP_HOST", "rabbitmq"))
    p.add_argument("--amqp-port", type=int, default=int(e("S4T_AMQP_PORT", 5672)))
    p.add_argument("--amqp-user", default=e("S4T_AMQP_USER", "openstack"))
    p.add_argument("--amqp-pass", default=e("S4T_AMQP_PASS", "unime"))
    p.add_argument("--amqp-vhost", default=e("S4T_AMQP_VHOST", "/"))
    p.add_argument("--ingest-queue", default=e("AUDIT_OPERATOR_QUEUE", "s4t.audit.ingest"))
    p.add_argument("-v", "--verbose", action="store_true")
    return p


def main(argv=None):
    opts = build_parser().parse_args(argv)
    opts.federator_url = opts.federator_url.rstrip("/")
    logging.basicConfig(level=logging.DEBUG if opts.verbose else logging.INFO,
                        format="%(asctime)s %(levelname)-7s %(message)s", datefmt="%H:%M:%S")
    try:
        asyncio.run(Gateway(opts).run())
    except KeyboardInterrupt:
        LOG.info("stopped")
    return 0


if __name__ == "__main__":
    sys.exit(main())
