# SDIO in Stack4Things

SDIO (Serverless Pub/Sub federation) lets brokers in different administrative
domains exchange topics through a **federator** and per-domain **SuperBrokers**.
This directory is that system, repackaged to run beside Stack4Things as a Docker
Compose overlay, with a Horizon tab and a Ditto interface on top.

```
 Horizon "SDIO Federation" tab ──► s4t-sdio-gateway ──┐   (Keystone token, roles, audit)
 Ditto twins (namespace sdio) ◄──► s4t-sdio-ditto-bridge ─┤
                                                         ▼
                     sdio-federator  (/v1/executions/  +  /federation/*)
                       │  feddb                  │ HTTP
                       ▼                         ▼
                   sdio-db  ◄────────  sdio-superbroker  ──►  sdio-broker ── WAMP ──► Crossbar (realm s4t)
                  (feddb, sbdb)         (domain1)               (sidecar agent)
```

## Run it

```bash
cat .env.sdio.example >> .env          # then replace every CHANGE_ME

# SDIO + Horizon tab
docker compose -f docker-compose.yml -f docker-compose.sdio.yml up -d --build
docker exec iotronic-ui apachectl -k graceful      # picks up the new panel

# a second domain on the same host, so there is something to federate with
docker compose -f docker-compose.yml -f docker-compose.sdio.yml \
               --profile sdio-second-domain up -d --build

# plus the Ditto interface
docker compose -f docker-compose.yml -f docker-compose.ditto.yml \
               -f docker-compose.sdio.yml -f docker-compose.sdio-ditto.yml up -d --build
```

Open Horizon → IoT → **SDIO Federation**. The federator is also on
`127.0.0.1:7070` (`/health`, `/federation/system-state`).

## What is where

| Path | What |
|---|---|
| `federator/federator.py` | FaaS-compatible `/v1/executions/` (same contract as the old `mock_federator.py`) plus the `/federation/*` management API and the channel lifecycle |
| `federator/functions/` | the seven original functions, plus `rewire` — parameterised SQL, env-driven, no hard-coded IPs |
| `superbroker/controllerSB.js` | the SuperBroker; same REST contract, plus `/health`, `/state`, `/brokerLoad`, `/setRouteActive` |
| `broker/broker_agent.py` | sidecar that gives the **stock** S4T Crossbar the SDIO behaviour |
| `broker/legacy-crossbar/` | the original patched-Crossbar integration, kept for reference (`broker.py.patch` vs Crossbar 19.7.1) |
| `db/` | schema for `feddb`, `sbdb`, `sbdb2` |
| `../scripts/s4t_sdio_gateway.py` | Horizon-facing API: Keystone auth, roles, audit |
| `../scripts/s4t_sdio_ditto_bridge.py` | Ditto ↔ federation bridge |
| `../panels/iot_sdio/` | the Horizon panel |
| `../scripts/test_sdio.py` | tests (no Docker needed) |

## Concepts

* **Channel** = one forwarding route `<source SB>/<topic> → <dest SB>/<broker>/<topic>`.
  Id `ch-<12 hex>` = hash of its five parts, so asking twice gives the same channel.
  State: `requested | active | paused | failed | closed`, shown as `orphaned`
  when the SuperBroker no longer knows a route the federator expects (e.g. the
  broker re-registered, which wipes its routes, as in the original).
* A topic is **discoverable** once something publishes to `<domain>.<name>` on a
  broker. The agent subscribes to the prefix `<domain>.` and announces new
  topics to its SuperBroker. (The original did this inside a patched router.)
* Data crosses as a JSON string of the WAMP positional arguments.
* Destination topics must start with the destination's domain and must not
  already exist (unchanged rule from `validateDest`).

## `/federation/*` (federator)

| Call | |
|---|---|
| `GET /federation/superbrokers`, `/channels`, `/channels/<id>`, `/system-state` | observe |
| `POST /federation/rewire` `{topic, dest_sb, dest_broker, dest_topic, [src_sb]}` | create a channel |
| `POST /federation/channels/<id>/pause\|resume\|close` | lifecycle |
| `POST /federation/reshape` (same body) | move a topic: old routes paused, new one active |
| `POST /federation/load` `{sb, broker, current_load, max_load, status}` | mark a destination loaded: the SuperBroker queues instead of delivering |
| `POST /federation/process-pending` `{[sb]}` | deliver queued data |

If `SDIO_TOKEN` is set, send it as `X-SDIO-Token` (the gateway and bridge do).

## What changed from the original SDIO code (and why)

* **No hard-coded addresses** (`127.10.0.x`, `10.8.0.x`, `tun0`, ports 7070/9101/9102/3310/3311): all environment.
  The original `rewire.py` even pointed at a different federator IP than the other functions.
* **SQL injection**: every query was built by string concatenation from request fields; all are parameterised now.
* **Tables the code used but nothing created** (`destination_load`, `pending_deliveries`, `rewire_requests.active`) are created on start.
* `requests` (federator) was never written; the new `channels` table is the source of truth and also feeds `requests`.
* `validateSrc` with a qualified topic and no source SB name used to search for `<domain>.<domain>.<topic>`; it now resolves the SB by domain.
* `discoverSBTopic` aborted on the first unreachable SuperBroker; it skips it. Unbound-variable crashes in `getSBDomain`/`validateDest` error paths are gone.
* `receiveRewireData` with no load information queued forever; it now delivers through the destination SuperBroker (`/receiveRewireDataFromSB`) and only queues when the destination is overloaded or unreachable.
* `forwarding_history` records the real source broker instead of `UNKNOWN_SOURCE_BROKER`.
* Passwords come from `.env`; the Crossbar `anonymous` role is **unchanged** (it is what S4T already uses) — see below.

## Limits you should know

* **Verified here**: the federator, both SuperBrokers, the functions and the Ditto bridge ran end to end against a real MariaDB, fake brokers and a fake Ditto
  (create with discovery, forward, queue on overload, drain, pause, resume, reshape, close, request/pause via desiredProperties, no Ditto writes when idle).
  `scripts/test_sdio.py` has 44 checks.
* **Not verified here** (no Docker daemon in the build environment): the images,
  the compose overlay at runtime, the broker agent against a real Crossbar, the Horizon panel inside Horizon, and the bridge against real Ditto. Expect small
  fixes on first `up`. The prefix subscription `<domain>.` and the CBOR/TLS settings of the agent are the first things to check (`docker logs sdio-broker`).
* Inside the compose network the federator and SuperBrokers are unauthenticated unless `SDIO_TOKEN` is set. Set it for anything beyond a lab.
* A broker that only **publishes** to a topic nobody subscribed to is still seen (the agent's prefix subscription makes the router deliver it); a topic outside `<domain>.` is invisible to SDIO by design.
* One federation per stack: `sdio-second-domain` is a single-host demo, not a deployment pattern.
