#!/usr/bin/env bash
# Builds the SDIO images and pulls the database image WITHOUT starting
# anything, to prove that a VM can do it (registry access, disk, Docker).
# Needs only Docker; the Stack4Things stack does not have to be there.
# Later `docker compose ... up --build` reuses these images from the cache.
set -euo pipefail
cd "$(dirname "$0")/.."
echo "== disk";  df -h / | tail -1
echo "== pull mariadb:11";            docker pull -q mariadb:11
echo "== build sdio-superbroker";     docker build -q -t s4t/sdio-superbroker:local sdio/superbroker
echo "== build sdio-broker";          docker build -q -t s4t/sdio-broker:local sdio/broker
echo "== build sdio-federator";       docker build -q -t s4t/sdio-federator:local sdio/federator
echo "== build ditto-tools (gateway, bridge)"
docker build -q -t s4t/ditto-tools:local -f docker/ditto-tools/Dockerfile .
echo "== images"; docker images --format '{{.Repository}}:{{.Tag}}  {{.Size}}' | grep -E 's4t/|mariadb'
echo "OK: this VM can build and run the SDIO images."
