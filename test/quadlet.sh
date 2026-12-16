#!/bin/bash
# Opt-in on a disposable Linux host with rootless Podman and a user systemd session.
# Move the running test pair under Quadlet, restart each side and verify replication.
set -uo pipefail
cd "$(dirname "$0")/.." || exit 1
export CLICKDUET_RUNTIME=podman
. test/lib.sh

fail() { echo "quadlet test: $*" >&2; exit 1; }
[ "$(id -u)" != 0 ] || fail "use an unprivileged account"
[ "$(podman info -f '{{.Host.Security.Rootless}}')" = true ] || fail "requires rootless Podman"
systemctl --user is-active --quiet default.target || fail "requires a running user systemd manager"
[ -n "${XDG_RUNTIME_DIR:-}" ] || fail "XDG_RUNTIME_DIR is missing"
# The Podman 4.9 user generator does not search the runtime directory.
# Follow the same per-user location as the CLI, also supported by Podman 5.
units="${XDG_CONFIG_HOME:-$HOME/.config}/containers/systemd"
[[ "$units" = /* ]] || fail "use an absolute user config directory"
nodes=("${RIG}-a" "${RIG}-a-keeper" "${RIG}-b" "${RIG}-b-keeper")
# Refuse a collision before writing any systemd units.
for item in ${RIG}-a ${RIG}-a-keeper ${RIG}-b ${RIG}-b-keeper; do
  if podman container exists "$item"; then fail "$item already exists"; fi
done
for item in ${RIG}-a-data ${RIG}-a-keeper-data ${RIG}-b-data ${RIG}-b-keeper-data; do
  if podman volume exists "$item"; then fail "volume $item already exists"; fi
done
for item in ${RIG}-lan-a ${RIG}-lan-b ${RIG}-link; do
  if podman network exists "$item"; then fail "network $item already exists"; fi
done
for item in "${nodes[@]}"; do
  [ ! -e "$units/$item.container" ] && [ ! -L "$units/$item.container" ] || fail "$item.container already exists"
  if systemctl --user cat "$item.service" >/dev/null 2>&1; then fail "$item.service already exists"; fi
done
mkdir -p "$units" || exit 1

cleanup() {
  local result=$?
  python3 test/sandbox.py detach "$WORK" "$$" || exit 1
  rig_down
  finish_sandbox || result=1
  exit "$result"
}
trap cleanup EXIT
trap 'exit 130' INT TERM
rig_up || fail "initial setup"

move_node() {
  local cmd=$1 name=$2 container
  echo "Starting $name with systemd"
  "$cmd" down && "$cmd" quadlet --out "$WORK/quadlet" --strict-boot || return 1
  python3 test/sandbox.py link "$WORK" "$$" "$name" "$name-keeper" || return 1
  systemctl --user start "$name.service" "$name-keeper.service" || return 1
  podman network inspect ${RIG}-link >/dev/null || return 1
  for container in "$name" "$name-keeper"; do
    podman inspect -f '{{json .NetworkSettings.Networks}}' "$container" | grep -F "\"${RIG}-link\"" >/dev/null || return 1
  done
  wait_healthy
}
move_node Mb ${RIG}-b && move_node Ma ${RIG}-a || fail "move to Quadlet"
# Exercise a grouped restart as a separate fault before creating a user table.
for node in ${RIG}-b ${RIG}-a; do
  systemctl --user restart "$node.service" "$node-keeper.service" && wait_healthy || fail "restart $node"
done
# This is the same remote table, route and connection budget as the guard.
# Count the identity macro only. The guard still checks its value, role and epoch.
peer_sql="SELECT count() FROM clusterAllReplicas('duet_peer', system.macros)
  WHERE macro = 'duet_node' SETTINGS connect_timeout_with_failover_ms = 1500,
  connections_with_failover_max_tries = 1, receive_timeout = 5, max_execution_time = 5"
# A directly managed start must not race the unit. Stop both nodes via systemd only.
systemctl --user stop ${RIG}-b-keeper.service ${RIG}-b.service ${RIG}-a-keeper.service || fail "stop peer"
if [ "$(q a -q "$peer_sql" 2>/dev/null)" = 1 ]; then fail "peer still reachable after stop"; fi
if Ma guard --strict-boot >"$WORK/guard.log" 2>&1 || ! grep -q 'NOT started' "$WORK/guard.log"; then
  fail "guard did not identify the unavailable peer"
fi
if systemctl --user start ${RIG}-a-keeper.service >"$WORK/start.log" 2>&1; then fail "strict boot allowed an isolated lead"; fi
echo "Strict boot blocked the isolated voter as expected"
systemctl --user start ${RIG}-b.service ${RIG}-b-keeper.service || fail "restart peer"
waitq b 'SELECT 1' 1 90 >/dev/null || fail "peer SQL unavailable"
# The local listener on B can be ready before A can reach B over the link.
# Wait on a read, never on a Keeper start, role change or failed guard.
elapsed=$(waitq a "$peer_sql" 1 90) || fail "B answers locally but A cannot read B's identity over the link"
echo "A read the peer identity $elapsed ms after B answered local SQL"
Ma guard --strict-boot || fail "lead cannot confirm the returning follow"
if systemctl --user is-active --quiet ${RIG}-a-keeper.service || podman container exists ${RIG}-a-keeper; then
  fail "Keeper retried a refused start without the operator"
fi
[ "$(systemctl --user show --value -p NRestarts ${RIG}-a-keeper.service)" = 0 ] || fail "automatic retries"
systemctl --user reset-failed ${RIG}-a-keeper.service 2>/dev/null || true
systemctl --user start ${RIG}-a-keeper.service && wait_healthy || fail "recovery"
q a -q "CREATE DATABASE quadlet_test ON CLUSTER duet" || fail "distributed DDL"
[ "$(q b -q "EXISTS DATABASE quadlet_test")" = 1 ] || fail "DDL absent on B"
q a -q "CREATE TABLE quadlet_test.events ON CLUSTER duet (id UInt64) ENGINE = ReplicatedMergeTree ORDER BY id" || fail "create table"
q a -q "INSERT INTO quadlet_test.events VALUES (42)" || fail "insert"
Ma check --json && Ma verify --wait 60 || fail "verification"
[ "$(q b -q 'SELECT id FROM quadlet_test.events')" = 42 ] || fail "missing replicated row"
# Planned maintenance uses two stop requests. Check both copies before moving on.
for node in ${RIG}-b ${RIG}-a; do
  python3 -B examples/stop-quadlet.py --name "$node" || fail "preview $node"
  systemctl --user is-active --quiet "$node.service" || fail "preview stopped the server"
  systemctl --user is-active --quiet "$node-keeper.service" || fail "preview stopped Keeper"
  python3 -B examples/stop-quadlet.py --name "$node" --apply || fail "ordered stop of $node"
  for volume in "$node-data" "$node-keeper-data"; do
    podman volume exists "$volume" || fail "missing volume $volume"
  done
  systemctl --user start "$node.service" "$node-keeper.service" || fail "start $node"
  wait_healthy && Ma verify --wait 60 || fail "post-maintenance verification for $node"
  for site in a b; do
    [ "$(q "$site" -q 'SELECT id FROM quadlet_test.events')" = 42 ] || fail "missing row on $site"
  done
done
# Finish a healthy trial in the same order. The exit trap also handles
# interrupted setups where the services cannot both be identified.
for node in ${RIG}-b ${RIG}-a; do
  python3 -B examples/stop-quadlet.py --name "$node" --apply || fail "final ordered stop of $node"
done
echo "Quadlet integration passed"
