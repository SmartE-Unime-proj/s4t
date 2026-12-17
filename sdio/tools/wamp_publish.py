"""Publish one message on the Crossbar of this VM from a SEPARATE WAMP session.

Why: the broker agent's own REST publish (/requestDataPublishing) is made by the
same session that listens for the domain's topics, and WAMP does not deliver a
session's own events back to it, so the agent never "sees" them. Anything that
publishes from another session (a Lightning-Rod, a script like this one) is seen.

Run inside the broker container:
    docker exec -i sdio-broker python - domain1.temperature 21.5 < wamp_publish.py
"""
import asyncio
import json
import os
import ssl
import sys

from autobahn.asyncio.component import Component
from autobahn.wamp.types import PublishOptions


async def main(topic, raw):
    try:
        value = json.loads(raw)
    except ValueError:
        value = raw
    host = os.environ.get("S4T_CROSSBAR_HOST", "crossbar")
    port = int(os.environ.get("S4T_CROSSBAR_PORT", "8181"))
    realm = os.environ.get("S4T_WAMP_REALM", "s4t")
    serializers = [s for s in os.environ.get("S4T_WAMP_SERIALIZERS", "cbor,json").split(",") if s]

    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    ctx.check_hostname = False
    ctx.verify_mode = ssl.CERT_NONE   # self-signed CA of the local ca_service

    loop = asyncio.get_running_loop()
    done = loop.create_future()
    comp = Component(
        transports=[{
            "type": "websocket",
            "url": "wss://%s:%d/" % (host, port),
            "endpoint": {"type": "tcp", "host": host, "port": port, "tls": ctx},
            "max_retries": 0,
            "serializers": serializers,
        }],
        realm=realm,
    )

    @comp.on_join
    async def joined(session, details):
        try:
            await session.publish(topic, value, options=PublishOptions(acknowledge=True))
            result = "published %r on %s" % (value, topic)
        except Exception as e:  # noqa: BLE001
            result = "publish refused: %s" % e
        if not done.done():
            done.set_result(result)
        session.leave()

    task = asyncio.ensure_future(comp.start(loop))
    waiter = asyncio.ensure_future(done)
    finished, _ = await asyncio.wait({task, waiter}, timeout=15,
                                     return_when=asyncio.FIRST_COMPLETED)
    if waiter in finished:
        print(waiter.result())
        code = 0 if waiter.result().startswith("published") else 1
    elif task in finished:
        print("could not reach the Crossbar: %s" % task.exception())
        code = 1
    else:
        print("timeout: no answer from the Crossbar in 15 s")
        code = 1
    task.cancel()
    return code


if __name__ == "__main__":
    if len(sys.argv) != 3:
        sys.exit("usage: python - <topic> <json-value> < wamp_publish.py")
    sys.exit(asyncio.run(main(sys.argv[1], sys.argv[2])))
