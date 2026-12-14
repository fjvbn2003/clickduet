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
nodes=(cd-a cd-a-keeper cd-b cd-b-keeper)
# Guard the shared rig's reserved names, including the helpers its rig_down removes.
for item in cd-a cd-a-keeper cd-b cd-b-keeper; do
  if podman container exists "$item"; then fail "$item already exists"; fi
done
for item in cd-a-data cd-a-keeper-data cd-b-data cd-b-keeper-data; do
  if podman volume exists "$item"; then fail "volume $item already exists"; fi
done
for item in cd-lan-a cd-lan-b cd-link; do
  if podman network exists "$item"; then fail "network $item already exists"; fi
done
for item in "${nodes[@]}"; do
  [ ! -e "$units/$item.container" ] && [ ! -L "$units/$item.container" ] || fail "$item.container already exists"
  if systemctl --user cat "$item.service" >/dev/null 2>&1; then fail "$item.service already exists"; fi
done
WORK=$(mktemp -d) || exit 1
export CLICKDUET_TEST_DIR=$WORK
mkdir -p "$units" || exit 1

cleanup() {
  local item
  for item in "${nodes[@]}"; do
    systemctl --user stop "$item.service" >/dev/null 2>&1
    rm -f "$units/$item.container"
  done
  systemctl --user daemon-reload
  rig_down
  rm -rf "${WORK:?}"
}
trap cleanup EXIT
trap 'exit 130' INT TERM
rig_up || fail "initial setup"

move_node() {
  local cmd=$1 name=$2 container
  echo "Starting $name with systemd"
  "$cmd" down && "$cmd" quadlet --out "$units" --strict-boot || return 1
  systemctl --user daemon-reload || return 1
  systemctl --user start "$name.service" "$name-keeper.service" || return 1
  podman network inspect cd-link >/dev/null || return 1
  for container in "$name" "$name-keeper"; do
    podman inspect -f '{{json .NetworkSettings.Networks}}' "$container" | grep '"cd-link"' >/dev/null || return 1
  done
  wait_healthy
}
move_node Mb cd-b && move_node Ma cd-a || fail "move to Quadlet"
for node in cd-b cd-a; do
  systemctl --user restart "$node.service" "$node-keeper.service" && wait_healthy || fail "restart $node"
done
# A directly managed start must not race the unit. Stop both nodes via systemd only.
systemctl --user stop cd-b-keeper.service cd-b.service cd-a-keeper.service || fail "stop peer"
if Ma guard --strict-boot >"$WORK/guard.log" 2>&1 || ! grep -q 'NOT started' "$WORK/guard.log"; then
  fail "guard did not identify the unavailable peer"
fi
if systemctl --user start cd-a-keeper.service >"$WORK/start.log" 2>&1; then fail "strict boot allowed an isolated lead"; fi
echo "Strict boot blocked the isolated voter as expected"
systemctl --user stop cd-a-keeper.service
systemctl --user reset-failed cd-a-keeper.service 2>/dev/null || true
systemctl --user start cd-b.service cd-b-keeper.service cd-a-keeper.service && wait_healthy || fail "recovery"
q a -q "CREATE DATABASE quadlet_test ON CLUSTER duet" || fail "distributed DDL"
[ "$(q b -q "EXISTS DATABASE quadlet_test")" = 1 ] || fail "DDL absent on B"
q a -q "CREATE TABLE quadlet_test.events ON CLUSTER duet (id UInt64) ENGINE = ReplicatedMergeTree ORDER BY id" || fail "create table"
q a -q "INSERT INTO quadlet_test.events VALUES (42)" || fail "insert"
Ma check --json && Ma verify --wait 60 || fail "verification"
[ "$(q b -q 'SELECT id FROM quadlet_test.events')" = 42 ] || fail "missing replicated row"
echo "Quadlet integration passed"
