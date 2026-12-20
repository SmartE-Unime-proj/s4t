# SDIO on the SMART-E testbed (three VMs)

Placement from the project's component scheme:

| VM | Internal IP | Public IP (VPN) | SDIO role |
|---|---|---|---|
| VM0 | 10.198.0.2 | 34.154.35.219 | not used by SDIO (AAA, blockchain, databases) |
| VM2 | 10.198.0.4 | none | **federator** + **SuperBroker 1** (domain1) + Stack4Things 1 |
| VM1 | 10.198.0.3 | 34.154.28.36 | **SuperBroker 2** (domain2) + Stack4Things 2 |

Each of VM1 and VM2 runs the whole Stack4Things project (this folder) with an
SDIO overlay on top. The two SuperBrokers are the two federation domains; the
federator on VM2 is the registry they both talk to.

```
 VM2  10.198.0.4                                  VM1  10.198.0.3
 ┌──────────────────────────────┐                ┌──────────────────────────────┐
 │ sdio-federator  :7070  feddb │◄── register ───│ sdio-superbroker (SB2) :9101 │
 │ sdio-superbroker (SB1) :9101 │◄─── data ─────►│ sdio-broker  :9102 → Crossbar│
 │ sdio-broker  :9102 → Crossbar│                │ s4t-sdio-gateway (→ VM2)     │
 │ s4t-sdio-gateway             │                └──────────────────────────────┘
 └──────────────────────────────┘
```

Only the internal addresses are used between VMs. The SDIO ports are published
on the internal IP of each VM, never on the VPN-facing address.

## Ports that must be open between VM1 and VM2 (internal network, both ways)

| Port | What | Who calls whom |
|---|---|---|
| 7070 | federator | SuperBroker 2, gateway and Ditto bridge on VM1 → VM2 |
| 9101 | SuperBroker | the federator and the other SuperBroker → this one |
| 9102 | broker agent | the SuperBroker of the same VM |

## Files

| File | Use |
|---|---|
| `docker-compose.sdio-vm2.yml` + `.env.sdio-vm2.example` | VM2 (federator + SuperBroker 1) |
| `docker-compose.sdio-vm1.yml` + `.env.sdio-vm1.example` | VM1 (SuperBroker 2) |
| `docker-compose.sdio-ditto.yml` | Ditto bridge on VM2 (unchanged) |
| `docker-compose.sdio-ditto-vm1.yml` | Ditto bridge on VM1 (no local federator) |
| `scripts/sdio_build_check.sh` | builds the SDIO images without starting anything |

## 1. Copy the project to a VM (from your Mac, VPN connected)

Load the key once (`ssh-add h.ayadi`), then, from the project folder:

```bash
# VM1 (public address)
rsync -av -e "ssh -o ServerAliveInterval=30" \
  --exclude '.git' --exclude 'build.log' --exclude '*.tgz' --exclude '__pycache__' \
  --exclude 'scripts/venv' ./ h.ayadi@34.154.28.36:~/s4t/

# VM2 (through VM1)
rsync -av -e "ssh -o ServerAliveInterval=30 -J h.ayadi@34.154.28.36" \
  --exclude '.git' --exclude 'build.log' --exclude '*.tgz' --exclude '__pycache__' \
  --exclude 'scripts/venv' ./ h.ayadi@10.198.0.4:~/s4t/
```

The `.env` of the base stack is copied as well. It uses container names, so it
needs no IP changes, but it holds the same default passwords as your laptop:
change them on the shared VMs.

## 2. Check that the VM can build the images (no stack needed)

```bash
cd ~/s4t && ./scripts/sdio_build_check.sh
```

It pulls `mariadb:11` and builds the four SDIO images. A later
`docker compose up --build` reuses them from the cache.

## 3. Configure

On **VM2** generate the secrets once; the token must then be copied to VM1:

```bash
cd ~/s4t
cat .env.sdio-vm2.example >> .env
for v in SDIO_DB_ROOT_PASSWORD SDIO_FEDDB_PASSWORD SDIO_SBDB_PASSWORD SDIO_TOKEN; do
  sed -i "s|^$v=CHANGE_ME|$v=$(openssl rand -hex 16)|" .env
done
grep '^SDIO_TOKEN=' .env        # copy this line to VM1
```

On **VM1** append the template, generate the three database passwords, and put the
**same** token as VM2:

```bash
cd ~/s4t
cat .env.sdio-vm1.example >> .env
for v in SDIO_DB_ROOT_PASSWORD SDIO_FEDDB_PASSWORD SDIO_SBDB_PASSWORD; do
  sed -i "s|^$v=CHANGE_ME|$v=$(openssl rand -hex 16)|" .env
done
sed -i 's|^SDIO_TOKEN=CHANGE_ME|SDIO_TOKEN=<the value from VM2>|' .env
```

The template files are named `.env.sdio-vmN.example`; `cat ... >> .env` must
run only once per VM (a second time adds duplicate lines).

## 4. Start (VM2 first, then VM1)

```bash
# VM2
docker compose -f docker-compose.yml -f docker-compose.ditto.yml \
  -f docker-compose.sdio-vm2.yml -f docker-compose.sdio-ditto.yml up -d --build
docker exec iotronic-ui apachectl -k graceful

# VM1
docker compose -f docker-compose.yml -f docker-compose.ditto.yml \
  -f docker-compose.sdio-vm1.yml -f docker-compose.sdio-ditto-vm1.yml up -d --build
docker exec iotronic-ui apachectl -k graceful
```

If the stack was already running without the Ditto layer, drop the two Ditto
files from the command (SDIO and the Horizon tab work without them).

Start order does not really matter: a SuperBroker retries registering with the
federator every 5 seconds until it answers.

## 5. Verify

On VM2:

```bash
set -a; . ./.env; set +a
curl -s http://$SDIO_BIND_IP:7070/health; echo
curl -s -H "X-SDIO-Token: $SDIO_TOKEN" http://$SDIO_BIND_IP:7070/federation/superbrokers | python3 -m json.tool
```

Both SB1 and SB2 should appear (SB2 with `10.198.0.3`, `reachable: true`).

On VM1:

```bash
curl -s http://10.198.0.4:7070/health; echo           # reaches the federator
docker logs --tail 5 sdio-superbroker                  # "registered with federator"
```

Check that a container can reach the VM's own published ports (the SuperBroker
talks to its broker through the advertised IP):

```bash
docker exec sdio-superbroker node -e "require('net').connect(9102,process.env.SB_ADVERTISE_IP).on('connect',()=>{console.log('open');process.exit(0)}).on('error',e=>{console.log('closed',e.code);process.exit(1)})"
```

## 6. First cross-VM channel

Make a topic appear on the VM2 side. Publish from a SEPARATE WAMP session
(`sdio/tools/wamp_publish.py`): the broker agent's own REST publish is made by
the same session that listens to the domain's topics, and WAMP does not send a
session its own events, so the agent would never see it. Copy the script to VM2
(`scp -J <user>@<vm1-public-ip> sdio/tools/wamp_publish.py <user>@10.198.0.4:~/s4t/sdio/`),
then on VM2:

```bash
cd ~/s4t && set -a; . ./.env; set +a
docker exec -i sdio-broker python - domain1.temperature 21.5 < sdio/tools/wamp_publish.py
```

(`published ... on domain1.temperature` means Crossbar acknowledged it. An
autobahn "set_result" traceback printed while the script exits is harmless.)

Then, in Horizon on either VM, SDIO Federation tab: create a channel from
`domain1.temperature` (SB1) to SB2 / `Broker1D2` / `domain2.temperature`.
If the channel was created before the topic was announced it shows `failed`
("No Available Broker with topic"): publish once, then create it again (same
request, same channel id). Publish again and check "delivered" on the channel,
or from VM2:

```bash
curl -s http://10.198.0.4:9102/health      # broker 1: relayed counter
curl -s http://10.198.0.3:9102/health      # broker 2: published counter
```

## What this setup does not protect

* `SDIO_TOKEN` guards the management calls (the federator's `/federation/*`, and
  the SuperBroker's pause/resume/load/reshape/pending endpoints). The data path
  endpoints and `/v1/executions/` stay open to anyone who can reach the port.
  That is why the ports are bound to the internal address and why the firewall
  between VMs matters.
* Traffic between the VMs is plain HTTP. It stays on the testbed's internal
  network; use TLS or a tunnel if that stops being true.
* Both Horizon tabs (VM1 and VM2) show the same federation, because both
  gateways talk to the one federator.

## Troubleshooting

| Symptom | Likely cause |
|---|---|
| `required variable ... is missing` on `up` | the `.env.sdio-vmN.example` block was not appended, or a value is empty |
| SuperBroker 2 never appears on VM2 | VM1 cannot reach `10.198.0.4:7070`; check the firewall between the VMs |
| SB appears with `reachable: false` | the federator cannot reach `SB_ADVERTISE_IP:9101`; check `SDIO_BIND_IP` and the firewall |
| `docker exec ... closed` in step 5 | the container cannot reach its own host's published port. The broker only talks to its own SuperBroker, so add `SDIO_BROKER_ADVERTISE=sdio-broker` to `.env` and recreate the broker; if the SuperBroker address is the one that fails, tell me |
| 401 from `/federation/...` | the token differs between the VMs |
