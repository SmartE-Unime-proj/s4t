#!/usr/bin/env bash
# explore_vm0.sh - READ-ONLY snapshot of a Stack4Things host, for planning the
# DLT rollout. Changes nothing: no restarts, no writes, no queue reads.
# Prints variable NAMES from .env and containers, never their values.
#
# Run from your Mac (output lands next to this repo):
#   ssh <vm0> 'bash -s' < scripts/explore_vm0.sh > vm0_report.txt 2>&1
# If docker needs sudo there without a password prompt:
#   ssh <vm0> 'DOCKER="sudo docker" bash -s' < scripts/explore_vm0.sh > vm0_report.txt 2>&1
D="${DOCKER:-docker}"
h() { printf '\n===== %s =====\n' "$1"; }

h "host";        hostname; uptime; df -h / | tail -1; free -h | head -2
h "docker";      $D version --format '{{.Server.Version}}' 2>&1 | head -1
h "containers";  $D ps -a --format '{{.Names}}\t{{.Image}}\t{{.Status}}\t{{.Ports}}' 2>&1 | sort
h "compose projects and folders"
$D ps -a --format '{{.Label "com.docker.compose.project"}}\t{{.Label "com.docker.compose.project.working_dir"}}' 2>/dev/null | sort -u
h "networks";    $D network ls --format '{{.Name}}' 2>&1
for n in $($D network ls --format '{{.Name}}' | grep -i s4t); do
  echo "$n subnet: $($D network inspect "$n" -f '{{range .IPAM.Config}}{{.Subnet}} {{end}}')"
  echo "$n members: $($D network inspect "$n" -f '{{range .Containers}}{{.Name}} {{end}}')"
done
h "volumes";     $D volume ls --format '{{.Name}}' 2>&1 | sort

DIR=$($D inspect iotronic-conductor -f '{{index .Config.Labels "com.docker.compose.project.working_dir"}}' 2>/dev/null)
h "S4T repo at ${DIR:-<not found>}"
if [ -n "$DIR" ] && [ -d "$DIR" ]; then
  cd "$DIR"
  git rev-parse --abbrev-ref HEAD 2>&1; git log --oneline -5 2>&1; git status --short 2>&1 | head -20
  echo "--- .env keys (names only)"; grep -oE '^[A-Z_][A-Z0-9_]*' .env 2>/dev/null | sort | tr '\n' ' '; echo
  echo "--- KEYSTONE_NOTIFICATIONS: $(grep -c '^KEYSTONE_NOTIFICATIONS=on' .env 2>/dev/null) line(s) set to on"
  echo "--- conf_conductor/policy.json:"; cat conf_conductor/policy.json 2>&1
  echo "--- [oslo_policy] in iotronic.conf:"; sed -n '/^\[oslo_policy\]/,/^\[/p' conf_conductor/iotronic.conf 2>&1 | head -8
  echo "--- our new files present:"; ls scripts/s4t_dlt_shadow.py scripts/verify_dlt_integration.sh conf_conductor/policy.dlt-shadow.json 2>&1
fi

h "IoTronic patch installed in the running conductor"
$D exec iotronic-conductor python3 -c "
import iotronic, os
p = os.path.join(os.path.dirname(iotronic.__file__), 'api/controllers/v1/board.py')
s = open(p).read(); print('_board_target uses:', s.count('_board_target('), ' dict(cdict)) uses:', s.count('dict(cdict))'))" 2>&1

h "Keystone notifications"
$D exec keystone sh -c 'ls /etc/keystone/keystone.conf.d/ 2>&1; keystone-manage --version 2>/dev/null' 2>&1

h "RabbitMQ queues (name, messages, consumers, durable, auto_delete, arguments)"
$D exec rabbitmq rabbitmqctl -q list_queues name messages consumers durable auto_delete arguments 2>&1
h "RabbitMQ policies";  $D exec rabbitmq rabbitmqctl -q list_policies 2>&1
h "RabbitMQ consumers (queue, channel pid, ack, prefetch)"
$D exec rabbitmq rabbitmqctl -q list_consumers queue_name channel_pid ack_required prefetch_count 2>&1
h "RabbitMQ connections (user, peer host)"
$D exec rabbitmq rabbitmqctl -q list_connections user peer_host 2>&1 | sort | uniq -c
h "exchange bindings for keystone"
$D exec rabbitmq rabbitmqctl -q list_bindings source_name destination_name routing_key 2>&1 | grep -i keystone

h "DLT gateway"
$D inspect dlt-gateway -f 'image={{.Config.Image}} started={{.State.StartedAt}} restarts={{.RestartCount}} health={{if .State.Health}}{{.State.Health.Status}}{{end}}' 2>&1
echo "--- env names (no values):"
$D inspect dlt-gateway -f '{{range .Config.Env}}{{println .}}{{end}}' 2>/dev/null | cut -d= -f1 | sort | tr '\n' ' '; echo
echo "--- DLT_ENFORCE / DLT_PRODUCTION values:"
$D inspect dlt-gateway -f '{{range .Config.Env}}{{println .}}{{end}}' 2>/dev/null | grep -E '^(DLT_ENFORCE|DLT_PRODUCTION)='
echo "--- networks:"; $D inspect dlt-gateway -f '{{range $k,$v := .NetworkSettings.Networks}}{{$k}} {{end}}' 2>&1
echo "--- last 40 log lines (tokens masked):"
$D logs --tail 40 dlt-gateway 2>&1 | sed -E 's/(token|password|secret|key)([^ ]*[=:] *)[^ ,"]+/\1\2<masked>/Ig'

h "s4t-audit-logger"
$D inspect s4t-audit-logger -f 'started={{.State.StartedAt}} restarts={{.RestartCount}} health={{if .State.Health}}{{.State.Health.Status}}{{end}}' 2>&1
$D logs --tail 15 s4t-audit-logger 2>&1 | grep -iE 'error|precondition|consuming|shadow|listening' | tail -8
echo; echo "===== done ====="
