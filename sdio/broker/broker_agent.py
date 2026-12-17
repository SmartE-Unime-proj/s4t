"""
SDIO broker agent (sidecar for the Stack4Things Crossbar).

The original SDIO broker was a patched Crossbar 19.7.1 whose router loaded
`externalCommunication.py` in-process (see legacy-crossbar/). The S4T stack
runs stock Crossbar, so the same behaviour lives here as an ordinary WAMP
client next to it:

  * registers this broker with its SuperBroker and learns the domain;
  * subscribes (prefix match) to `<domain>.` on the S4T realm. Every topic it
    sees is announced to the SuperBroker (/registerBrokerTopic), which is what
    makes a topic discoverable by the federation; a patched router did this in
    its publish hook;
  * REST for the SuperBroker, same contract as before, on BROKER_PORT:
      POST /requestDataForwardingN  {"Topic"}          start relaying a topic
      POST /requestDataPublishing   {"Topic","data"}   publish data locally
  * relays events of routed topics to the SuperBroker (/receiveRewireData).

Payloads cross the federation as a JSON string of the WAMP positional args.
Configuration is entirely environmental (no tun0 lookup).
"""

import asyncio
import json
import logging
import os
import ssl

import aiohttp
from aiohttp import web

LOG = logging.getLogger("sdio-broker")


def env(k, d=None):
    v = os.environ.get(k)
    return d if v in (None, "") else v


class Agent:
    def __init__(self):
        self.name = env("BROKER_NAME", "Broker1D1")
        self.sb_url = env("SB_URL", "http://sdio-superbroker:9101").rstrip("/")
        self.advertise_ip = env("BROKER_ADVERTISE_IP", "127.0.0.1")
        self.port = int(env("BROKER_PORT", "9102"))
        self.cb_host = env("S4T_CROSSBAR_HOST", "crossbar")
        self.cb_port = int(env("S4T_CROSSBAR_PORT", "8181"))
        self.realm = env("S4T_WAMP_REALM", "s4t")
        self.serializers = [s for s in env("S4T_WAMP_SERIALIZERS", "cbor,json").split(",") if s]
        self.token = env("SDIO_TOKEN", "")
        self.domain = None
        self.session = None
        self.known_topics = set()   # announced to the SuperBroker
        self.routed = set()         # topics a route was requested for
        self.relayed = 0
        self.published = 0
        self.http = None

    # ---------------------------------------------------------- SuperBroker
    def _headers(self):
        return {"X-SDIO-Token": self.token} if self.token else {}

    async def register(self):
        """Register with the SuperBroker, retrying until it is up."""
        while True:
            try:
                async with self.http.post(
                        self.sb_url + "/registerBroker",
                        params={"BrokerName": self.name, "IPBroker": self.advertise_ip}) as r:
                    body = await r.json()
                    if r.status == 200 and body.get("domain"):
                        self.domain = body["domain"]
                        LOG.info("registered with %s, domain=%s", self.sb_url, self.domain)
                        return
                    LOG.warning("registerBroker -> %s %s", r.status, body)
            except Exception as e:  # noqa: BLE001
                LOG.warning("SuperBroker not reachable yet: %s", e)
            await asyncio.sleep(3)

    async def announce_topic(self, topic):
        if topic in self.known_topics:
            return
        self.known_topics.add(topic)
        try:
            async with self.http.post(self.sb_url + "/registerBrokerTopic",
                                      params={"BrokerName": self.name, "Topic": topic}) as r:
                if r.status != 200:
                    self.known_topics.discard(topic)
        except Exception as e:  # noqa: BLE001
            self.known_topics.discard(topic)
            LOG.warning("could not announce %s: %s", topic, e)

    async def relay(self, topic, args):
        try:
            async with self.http.post(self.sb_url + "/receiveRewireData",
                                      json={"Topic": topic, "data": json.dumps(args, default=str)}) as r:
                await r.read()
            self.relayed += 1
        except Exception as e:  # noqa: BLE001
            LOG.warning("relay of %s failed: %s", topic, e)

    # ----------------------------------------------------------------- WAMP
    async def on_event(self, *args, details=None, **kwargs):
        topic = getattr(details, "topic", None)
        if not topic:
            return
        await self.announce_topic(topic)
        if topic in self.routed:
            await self.relay(topic, list(args))

    def build_component(self):
        from autobahn.asyncio.component import Component
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        ctx.check_hostname = False
        ctx.verify_mode = ssl.CERT_NONE   # self-signed CA of the local ca_service, as everywhere in this stack
        comp = Component(
            transports=[{
                "type": "websocket",
                "url": "wss://%s:%d/" % (self.cb_host, self.cb_port),
                "endpoint": {"type": "tcp", "host": self.cb_host, "port": self.cb_port, "tls": ctx},
                "max_retries": -1,
                "serializers": self.serializers,
            }],
            realm=self.realm,
        )

        @comp.on_join
        async def joined(session, details):
            from autobahn.wamp.types import SubscribeOptions
            self.session = session
            await session.subscribe(self.on_event, self.domain + ".",
                                    options=SubscribeOptions(match="prefix", details=True))
            LOG.info("WAMP joined realm %s, watching '%s.'", self.realm, self.domain)

        @comp.on_leave
        async def left(session, details):
            self.session = None

        return comp

    # ----------------------------------------------------------------- REST
    async def h_forward(self, request):
        topic = (await request.json()).get("Topic")
        if not topic:
            return web.json_response({"error": "Topic required"}, status=400)
        self.routed.add(topic)
        return web.json_response({"res": 0})

    async def h_publish(self, request):
        body = await request.json()
        topic, data = body.get("Topic"), body.get("data")
        if not topic or self.session is None:
            return web.json_response({"error": "no WAMP session" if topic else "Topic required"}, status=503)
        try:
            payload = json.loads(data) if isinstance(data, str) else data
        except ValueError:
            payload = data
        args = payload if isinstance(payload, list) else [payload]
        self.session.publish(topic, *args)
        self.published += 1
        return web.json_response({"res": 0})

    async def h_health(self, _request):
        return web.json_response({
            "name": self.name, "domain": self.domain, "wamp": self.session is not None,
            "topics": sorted(self.known_topics), "routed": sorted(self.routed),
            "relayed": self.relayed, "published": self.published})

    async def run(self):
        self.http = aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=5))
        app = web.Application()
        app.add_routes([web.post("/requestDataForwardingN", self.h_forward),
                        web.post("/requestDataPublishing", self.h_publish),
                        web.get("/health", self.h_health)])
        runner = web.AppRunner(app)
        await runner.setup()
        await web.TCPSite(runner, "0.0.0.0", self.port).start()
        LOG.info("agent REST on :%d", self.port)
        await self.register()
        # Component.start(loop) keeps the loop ours (shared with aiohttp);
        # max_retries=-1 makes it reconnect forever.
        comp = self.build_component()
        await comp.start(asyncio.get_running_loop())


def main():
    logging.basicConfig(level=env("LOG_LEVEL", "INFO"),
                        format="%(asctime)s %(levelname)s %(name)s %(message)s")
    asyncio.run(Agent().run())


if __name__ == "__main__":
    main()
