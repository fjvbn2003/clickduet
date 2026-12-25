# Test rig: two clickduet nodes on one container host. Each node is two containers
# (server and Keeper) on its own network, plus a shared "link" network that stands
# in for the wire between two servers. Cutting the link is the partition. The nodes
# are started with the real `clickduet up`, so the scenarios exercise the same path
# an operator uses.
# shellcheck shell=bash
CT=${CLICKDUET_RUNTIME:-podman}
# no podman on this host (a Mac with Docker Desktop, for one) but docker is there: use it
if [ -z "${CLICKDUET_RUNTIME:-}" ] && ! command -v podman >/dev/null 2>&1 && command -v docker >/dev/null 2>&1; then CT=docker; fi
IMG=${CLICKDUET_IMAGE:-docker.io/clickhouse/clickhouse-server:26.8}
KA=${CLICKDUET_TEST_KPORT_A:-19181}     # 127.0.0.1 ports for Keeper's four-letter commands
KB=${CLICKDUET_TEST_KPORT_B:-29181}
LINK_SUBNET=10.97.0.0/24
IP_A=10.97.0.11;  IP_B=10.97.0.12       # servers on the link
KIP_A=10.97.0.21; KIP_B=10.97.0.22      # Keepers on the link
ROOT=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)
# A fresh name and a private child directory are allocated even if KEEP=1.
WORK=$(python3 "$ROOT/test/sandbox.py" new "$CT" "$$") || exit 2
RIG=${WORK##*/}
readonly RIG WORK
echo "Test run $RIG" >&2
finish_sandbox() {
  if [ "${KEEP:-0}" = 1 ]; then
    echo "Retained $RIG. After this shell exits, run make clean RUN=$RIG" >&2
  else
    python3 "$ROOT/test/sandbox.py" finish "$WORK" "$$"
  fi
}
sandbox_exit() {
  local result=$?
  finish_sandbox || result=1
  exit "$result"
}
trap sandbox_exit EXIT
trap 'exit 130' INT
trap 'exit 143' TERM

# Prove that load restores a missing tag without removing any of the
# developer's tags or requiring an empty image cache.
sandbox_image() {
  local tag="localhost/$RIG:offline"
  "$CT" tag "$IMG" "$tag" >/dev/null || return 1
  echo "$tag"
}
M="python3 $ROOT/bin/clickduet"
UP_EXTRA=${CLICKDUET_UP_EXTRA:-}
export CLICKDUET_RUNTIME=$CT CLICKDUET_IMAGE=$IMG

# ct_rm SECONDS NAME...: remove containers, giving each SECONDS to stop first.
# `podman rm` takes the grace period itself (-t); `docker rm` has no such option.
ct_rm() {
  local t=$1 c rc=0; shift
  for c in "$@"; do
    if [ "$CT" = docker ]; then $CT stop -t "$t" "$c" >/dev/null 2>&1; $CT rm -f -v "$c" >/dev/null 2>&1 || rc=1
    else $CT rm -f -t "$t" "$c" >/dev/null 2>&1 || rc=1; fi
  done
  return $rc
}

# now_ns: nanoseconds since the epoch. `date +%s%N` where date knows %N; a date that
# does not know it prints something that is not a number: then perl, then python3.
case "$(date +%s%N 2>/dev/null)" in
  ''|*[!0-9]*)
    if perl -MTime::HiRes -e 1 >/dev/null 2>&1; then
      now_ns() { perl -MTime::HiRes=gettimeofday -e '($s, $u) = gettimeofday; printf "%d%06d000\n", $s, $u'; }
    else
      now_ns() { python3 -c 'import time; print(int(time.time() * 1000000) * 1000)'; }
    fi ;;
  *) now_ns() { date +%s%N; } ;;
esac
ms() { echo $(( $(now_ns) / 1000000 )); }

# median of the numbers given as arguments (integer; the lower middle for an even count)
median() { printf '%s\n' "$@" | sort -n | awk '{ a[NR] = $1 } END { if (NR) print a[int((NR + 1) / 2)] }'; }

rig_down() {
  ct_rm 5 ${RIG}-a ${RIG}-b ${RIG}-a-keeper ${RIG}-b-keeper
  $CT volume rm ${RIG}-a-data ${RIG}-b-data ${RIG}-b-reseed ${RIG}-a-keeper-data ${RIG}-b-keeper-data >/dev/null 2>&1
  $CT network rm ${RIG}-link ${RIG}-lan-a ${RIG}-lan-b >/dev/null 2>&1
  rm -rf "$WORK/conf-a" "$WORK/conf-b"
  return 0
}

link_arg() { # podman and docker spell "this network, this address" differently
  if [ "$CT" = docker ]; then echo "--network=name=${RIG}-link,ip=$1"; else echo "--network=${RIG}-link:ip=$1"; fi
}

node_opts() { # the options that describe node a|b on the rig
  local n=$1 id kport ip kip peer pip pkip lan
  lan="${RIG}-lan-$n"
  # Only the inter-node wire is disconnected. Keep the loopback Keeper
  # probe on the node's own LAN when Docker recomputes the default route.
  if [ "$CT" = docker ] && [ "$GATEWAY_PRIORITY" = 1 ]; then lan="name=$lan,gw-priority=1"; fi
  if [ "$n" = a ]; then id=1 kport=$KA ip=$IP_A kip=$KIP_A peer=b pip=$IP_B pkip=$KIP_B
  else id=2 kport=$KB ip=$IP_B kip=$KIP_B peer=a pip=$IP_A pkip=$KIP_A; fi
  # The peer's names are fixed addresses (--add-host), as they would be between two real servers:
  # a peer that is down then fails to connect; it does not fail to resolve.
  echo "--name ${RIG}-$n --node-id $id --advertise ${RIG}-$n --advertise-keeper ${RIG}-$n-keeper --peer ${RIG}-$peer --peer-keeper ${RIG}-$peer-keeper" \
       "--secret-file $WORK/secret --conf $WORK/conf-$n --network $lan --publish 127.0.0.1::9000 --keeper-port $kport --raft-bind none" \
       "--run-arg=--add-host=${RIG}-$peer:$pip --run-arg=--add-host=${RIG}-$peer-keeper:$pkip" \
       "--server-run-arg=$(link_arg "$ip") --keeper-run-arg=$(link_arg "$kip") --low-memory $UP_EXTRA"
}
# shellcheck disable=SC2046
node_up() { local n=$1; shift; $M up $(node_opts "$n") "$@"; }   # the real `clickduet up`
Ma() { local c=$1; shift; $M "$c" --name ${RIG}-a --conf "$WORK/conf-a" "$@"; }
Mb() { local c=$1; shift; $M "$c" --name ${RIG}-b --conf "$WORK/conf-b" "$@"; }
Mn() { local n=$1 c=$2; shift 2; $M "$c" --name "${RIG}-$n" --conf "$WORK/conf-$n" "$@"; }

# q NODE [client options]: SQL as the local admin, through the client inside the server container.
# async_insert is switched off so that an INSERT answers when the row is written, not when a buffer is flushed.
# No stdin is handed to the client: with stdin open, an INSERT waits for rows on it even when the
# statement already carries its VALUES, and never returns when nobody closes that stdin.
q() { local n=$1; shift; $CT exec "${RIG}-$n" clickhouse-client --config-file /etc/clickduet/client.xml --async_insert 0 "$@" </dev/null; }
# qin: the same, reading the query or the rows from stdin
qin() { local n=$1; shift; $CT exec -i "${RIG}-$n" clickhouse-client --config-file /etc/clickduet/client.xml --async_insert 0 "$@"; }
# qd: like q with the server's defaults untouched (async_insert = 1 in 26.8)
qd() { local n=$1; shift; $CT exec "${RIG}-$n" clickhouse-client --config-file /etc/clickduet/client.xml "$@" </dev/null; }
# err1: the line of an error output that carries the server's code and text
err1() { grep -m1 -E 'Code: [0-9]+' | sed 's/^Received exception from server[^:]*: *//' | cut -c1-"${1:-420}"; }

# waitq NODE SQL EXPECTED [SECONDS] -> prints elapsed ms, fails on timeout. Each try starts a client.
waitq() {
  local n=$1 sql=$2 want=$3 limit=${4:-60} t0
  t0=$(ms)
  while :; do
    [ "$(q "$n" -q "$sql" 2>/dev/null)" = "$want" ] && { echo $(( $(ms) - t0 )); return 0; }
    [ $(( $(ms) - t0 )) -ge $(( limit * 1000 )) ] && return 1
    sleep 0.05
  done
}

# synced [SECONDS]: both replicas have nothing left in their replication queues, twice in a row
queues() { printf '%s/%s' "$(q a -q 'select sum(queue_size) + sum(is_readonly) from system.replicas' 2>/dev/null)" "$(q b -q 'select sum(queue_size) + sum(is_readonly) from system.replicas' 2>/dev/null)"; }
synced() { local n=0; for _ in $(seq $(( ${1:-60} * 4 ))); do if [ "$(queues)" = 0/0 ]; then n=$((n+1)); [ $n -ge 2 ] && return 0; else n=0; fi; sleep 0.25; done; return 1; }

wait_healthy() { for _ in $(seq 90); do Ma status >/dev/null 2>&1 && Mb status >/dev/null 2>&1 && return 0; sleep 1; done; echo "not healthy:" >&2; Ma status >&2; Mb status >&2; return 1; }

# net_create ARGS: a network that stands for one piece of wire.
# Podman forwards between its networks unless they are created isolated; Docker never does. Without
# the option a node that has left the link still reaches the other node through the gateway of its
# own network, and the cut is no cut (seen on Podman 4.9.3: `status` on the cut-off follow showed
# the peer's role and epoch).
net_create() {
  if [ "$CT" = docker ]; then $CT network create "$@" >/dev/null; else $CT network create --opt isolate=true "$@" >/dev/null; fi
}

GATEWAY_PRIORITY=0

rig_up() {
  rig_down; mkdir -p "$WORK"
  if [ "$CT" = docker ]; then
    # gw-priority was added in Engine API 1.48.
    if $CT version --format '{{.Server.APIVersion}}' | awk -F. '$1>1 || ($1==1 && $2>=48) { ok=1 } END { exit !ok }'; then
      GATEWAY_PRIORITY=1
    fi
    net_create --internal --subnet $LINK_SUBNET ${RIG}-link || return 1
  else
    net_create --subnet $LINK_SUBNET ${RIG}-link || return 1
  fi
  net_create ${RIG}-lan-a || return 1
  net_create ${RIG}-lan-b || return 1
  # A shared link has static peer addresses. Each server also needs its own
  # Keeper by container name, even after the link is cut.
  if [ "$CT" = podman ]; then
    local lan enabled
    for lan in "$RIG-lan-a" "$RIG-lan-b"; do
      if ! enabled=$("$CT" network inspect --format '{{.DNSEnabled}}' "$lan") || [ "$enabled" != true ]; then
        echo "Cannot confirm container DNS on $lan. Check podman info and the local DNS plugin before retrying." >&2
        return 1
      fi
    done
  fi
  [ -s "$WORK/secret" ] || (umask 077; $M secret > "$WORK/secret")
  node_up a --role lead >/dev/null || return 1
  node_up b --role follow >/dev/null || return 1
  wait_healthy
}

# The wire between the two servers. Both containers of node B leave the link.
linkcut() { $CT network disconnect ${RIG}-link ${RIG}-b; $CT network disconnect ${RIG}-link ${RIG}-b-keeper; }
linkheal() { $CT network connect --ip $IP_B ${RIG}-link ${RIG}-b; $CT network connect --ip $KIP_B ${RIG}-link ${RIG}-b-keeper; }

# kill_node simulates power loss. Only a learner may use a bare runtime restart.
KILLED_SERVER='' KILLED_KEEPER=''
kill_node() {
  local server keeper
  KILLED_SERVER='' KILLED_KEEPER=''
  server=$($CT inspect -f '{{.Id}}' "$RIG-$1") || return 1
  keeper=$($CT inspect -f '{{.Id}}' "$RIG-$1-keeper") || return 1
  [[ $server =~ ^[a-f0-9]{64}$ && $keeper =~ ^[a-f0-9]{64}$ && $server != "$keeper" ]] || return 1
  $CT kill "$server" "$keeper" >/dev/null 2>&1 || return 1
  if [ "$1" = a ]; then KILLED_SERVER=$server; KILLED_KEEPER=$keeper; fi
}

# A successful signal can precede the runtime's exit event. Wait only on
# those exact two containers. Missing or replaced members are not proof.
stopped_a() {
  local names server keeper i
  if [ "${1:-}" = removed ]; then
    names=$($CT ps -a --format '{{.Names}}') || return 1
    echo "$names" | grep -Fxq "$RIG-b" || return 1
    echo "$names" | grep -Fxq "$RIG-b-keeper" || return 1
    if echo "$names" | grep -Eq "^$RIG-a(-keeper)?$"; then return 1; fi
    return 0
  fi
  [ -n "$KILLED_SERVER" ] && [ -n "$KILLED_KEEPER" ] || return 1
  for ((i=0; i<60; i++)); do
    server=$($CT inspect -f '{{.Id}}|{{.State.Status}}' "$RIG-a") || return 1
    keeper=$($CT inspect -f '{{.Id}}|{{.State.Status}}' "$RIG-a-keeper") || return 1
    [ "${server%|*}" = "$KILLED_SERVER" ] && [ "${keeper%|*}" = "$KILLED_KEEPER" ] || return 1
    case "${server#*|}-${keeper#*|}" in
      exited-exited|stopped-exited|exited-stopped|stopped-stopped) return 0;;
    esac
    sleep 0.2
  done
  return 1
}
start_follow() { $CT start "${RIG}-b-keeper" "${RIG}-b" >/dev/null 2>&1; }
# A failed runtime command can mean many things. Also check the container
# exists, stays stopped, and its voter never serves writes after `up`.
blocked_voter() {
  local keeper="${RIG}-a-keeper" status
  if $CT start "$keeper" >"$WORK/direct.out" 2>&1; then return 1; fi
  status=$($CT inspect --format '{{.State.Status}}' "$keeper") || return 1
  [ "$status" = exited ] || [ "$status" = stopped ]
}

# keeper_says NODE: what that node's Keeper logged about taking the other node in
keeper_says() { $CT logs "${RIG}-$1-keeper" 2>&1 | grep -E 'Update was not accepted|not accepted by Raft' | tail -"${2:-3}" | cut -c1-230 | sed 's/^/         /'; }

# lead/follow as the nodes' own state files say
role_of() { sed -n 's/.*"role": "\([a-z]*\)".*/\1/p' "$WORK/conf-$1/state.json"; }
epoch_of() { sed -n 's/.*"epoch": \([0-9]*\).*/\1/p' "$WORK/conf-$1/state.json"; }

# show SQL -> "A=[..] B=[..]"
show() { printf 'A=[%s] B=[%s]' "$(q a -q "$1" 2>&1 | tr '\n\t' ' /' | sed 's/ $//' | cut -c1-200)" "$(q b -q "$1" 2>&1 | tr '\n\t' ' /' | sed 's/ $//' | cut -c1-200)"; }

PASS=0; FAIL=0
ok() { PASS=$((PASS+1)); echo "  ok    $*"; }
bad() { FAIL=$((FAIL+1)); echo "  FAIL  $*"; }
note() { echo "  ..    $*"; }
# check TEXT COMMAND...: the command has to succeed. If it fails, the end of its output is shown.
check() {
  local d=$1; shift
  if "$@" > "$WORK/check.out" 2>&1; then ok "$d"; else bad "$d"; tail -n 8 "$WORK/check.out" | sed 's/^/  | /'; fi
}

# An early return or a scenario with no checks must not silently pass.
run_scenario() {
  local before_pass=$PASS before_fail=$FAIL scenario_rc=0
  "$1" || scenario_rc=$?
  [ "$FAIL" = "$before_fail" ] || return 0
  if [ "$scenario_rc" != 0 ]; then
    bad "$1 returned $scenario_rc before completing"
  elif [ "$PASS" = "$before_pass" ]; then
    bad "$1 produced no checks"
  fi
}

# Count distinct acknowledged IDs, independently of duplicate stored rows.
# Refuse an empty trial, duplicate or malformed input, or a failed SQL read.
have() {
  local ids count expected
  expected=$(awk '!/^[1-9][0-9]*$/ || seen[$0]++ { invalid=1 }
                  END { if (invalid || !NR) exit 1; print NR }' "$2") || return 1
  ids=$(paste -sd, "$2") || return 1
  count=$(echo "select uniqExact(id) from app.w where id in ($ids)" | qin "$1") || return 1
  [[ $count =~ ^(0|[1-9][0-9]*)$ ]] && [ "$count" -le "$expected" ] || return 1
  echo "$count"
}

# A client or runtime failure alone says nothing about quorum. A timed-out
# insert can leave a row on A. Report the observed count, even when zero.
quorum_readback() {
  local count
  [ "$1" != 0 ] || return 1
  case "$2" in
    *"Code: 319."*"(UNKNOWN_STATUS_OF_INSERT)"*|*"(TOO_FEW_LIVE_REPLICAS)"*) ;;
    *) return 1 ;;
  esac
  count=$(q a -q 'select count() from app.t where id = 2') || return 1
  case "$count" in 0|1) echo "$count";; *) return 1;; esac
}

# run_header TITLE: what the run was made with
run_header() {
  local dig
  echo "# $1"
  echo "# started:  $(date -u +%Y-%m-%dT%H:%M:%SZ)"
  echo "# tool:     $($M --version)"
  echo "# runtime:  $CT, client $($CT version --format '{{.Client.Version}}' 2>/dev/null), server $($CT version --format '{{.Server.Version}}' 2>/dev/null || echo n/a)"
  echo "# host:     $(uname -s) $(uname -r) $(uname -m)$(command -v sw_vers >/dev/null 2>&1 && echo ", macOS $(sw_vers -productVersion)"); bash $BASH_VERSION; python $(python3 -c 'import platform; print(platform.python_version())')"
  echo "# engine:   $($CT info --format '{{.OperatingSystem}}, kernel {{.KernelVersion}}, {{.Architecture}}, {{.NCPU}} CPUs, {{.MemTotal}} B' 2>/dev/null || echo n/a)"
  dig=$($CT image inspect --format '{{if .RepoDigests}}{{index .RepoDigests 0}}{{else}}(no registry digest: the image was loaded from a file){{end}}' "$IMG" 2>/dev/null)
  echo "# image:    $IMG"
  echo "#           id $($CT image inspect --format '{{.Id}}' "$IMG" 2>/dev/null), $($CT image inspect --format '{{.Os}}/{{.Architecture}}, {{.Size}} B' "$IMG" 2>/dev/null)"
  echo "#           digest $dig"
  echo "# server:   ClickHouse $($CT run --rm --entrypoint /usr/bin/clickhouse "$IMG" local -q 'select version()' 2>/dev/null)"
  echo "# other containers running on this engine when the run started: $($CT ps -q | wc -l | tr -d ' ')"
}
