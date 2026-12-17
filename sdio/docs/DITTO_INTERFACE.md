# Ditto interface for SDIO channels (federated scenario)

`s4t_sdio_ditto_bridge.py` mirrors the federation into Eclipse Ditto and lets a
twin client **observe** channels and **request** their setup. Same convention as
the device bridge: `properties` = what is, `desiredProperties` = what someone
wants; the bridge acts on the second and clears it.

Namespace `sdio`, policy `sdio:federation-operators` (subject `nginx:<DITTO_API_USER>`, created on first run).

## Twins

| Thing | Feature | Properties (observed, written by the bridge) |
|---|---|---|
| `sdio:federation` | `overview` | `superbrokersTotal`, `superbrokersUp`, `channelsActive`, `channelsPaused`, `channelsFailed`, `queued`, `domains[]` |
| `sdio:sb-<name>` | `superbroker` | `reachable`, `address`, `brokers[]`, `topics[]`, `routes`, `queued`, `error` |
| `sdio:ch-<id>` | `channel` | `state`, `detail`, `source{superbroker,topic}`, `destination{superbroker,broker,topic}`, `delivered`, `queued`, `lastEvent`, `lastCommand` |

Attributes: `kind` (`sdio-federation`, `sdio-superbroker`, `sdio-channel`), plus `name`/`domain` or `channelId`/`origin`/`requestedBy`.

Twins are written **only when their content changed** (and with `if-equal: skip`),
so an idle federation emits no Ditto events. Closed channels stay as twins with `state: closed`.

## Requesting

**Create a channel** — write an entry under `sdio:federation` / `requests`:

```bash
curl -u s4t:$DITTO_API_PASSWORD -X PATCH -H 'Content-Type: application/merge-patch+json' \
  http://localhost:8090/api/2/things/sdio:federation/features/requests/desiredProperties \
  -d '{"r1": {"topic":"domain1.temperature","dest_sb":"SB2",
              "dest_broker":"Broker1D2","dest_topic":"domain2.temperature"}}'
```

Optional `src_sb`; `"mode": "reshape"` moves the topic instead of adding a route.
The bridge runs it, writes `features/requests/properties/r1` =
`{status: ok|failed|rejected, channelId, detail, at}` and removes the desired
entry (a request runs once). The last 20 results are kept.

**Pause / resume / close** — set the channel's desired state:

```bash
curl -u s4t:$DITTO_API_PASSWORD -X PATCH -H 'Content-Type: application/merge-patch+json' \
  http://localhost:8090/api/2/things/sdio:ch-<id>/features/channel/desiredProperties \
  -d '{"state":"paused"}'          # active | paused | closed
```

**Observe** — `GET /api/2/things/sdio:ch-<id>`, or watch events on the Ditto
WebSocket / connections as for any twin.

## Who did it

Ditto authenticates all callers as one subject, so the bridge cannot know the
person behind a twin write. Changes made this way are audited with
`source: ditto`, `actor: twin/ditto` and no operator name; channels carry
`origin: ditto`. Changes from Horizon carry the Keystone user. Restrict who may
write `sdio:` twins through the policy if that distinction matters.

## Side effect to know about

The audit logger's Ditto connection listens on all namespaces
(`_/_/things/twin/events`), so it will also record `sdio:` twin events. They are
rare by design (write-on-change), but they will appear in the audit log.

## Configuration

`SDIO_DITTO_NAMESPACE` (default `sdio`), `SDIO_DITTO_POLL_SECONDS` (5),
`SDIO_DITTO_POLICY`, `SDIO_DITTO_SUBJECT`, plus `DITTO_URL/USER/PASS`,
`SDIO_FEDERATOR_URL`, `SDIO_TOKEN`.
