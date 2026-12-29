#!/bin/bash
# s00: Keeper-only probes. They answer the questions the design of clickduet rests on,
# with two bare Keeper containers and no ClickHouse server:
#
#   p1  a voter and a learner (can_become_leader = false): what do they report, and can
#       a client write through the learner?
#   p2  the voter dies: what does the learner still answer?
#   p3  can the learner be restarted as the only voter by changing its config alone?
#   p4  can it with --force-recovery? How long until it accepts writes? Does it keep the data?
#   p5  the old voter comes back with its old data and its old config.
#       same:    the promoted Keeper still listens on the old Raft port
#       newport: the promoted Keeper moved to another Raft port
#   p6  can the promoted Keeper list the absent old voter as its learner in advance, and
#       does an emptied old voter then join without a step on the promoted side?
#
# Usage: test/probes/keeper-learner.sh [same|newport ...]   (default: both)
#        test/probes/keeper-learner.sh compare             (voter vs learner on B)
# The probe REPORTS what Keeper does. The checks marked ok/FAIL say whether Keeper still
# behaves the way clickduet 0.1.0 assumes; "same" is expected to end with a dead Keeper.
set -u
cd "$(dirname "$0")/../.." || exit 1
if [[ $# = 1 && $1 = compare ]]; then
  bash test/probes/keeper-learner.sh compare voter && bash test/probes/keeper-learner.sh compare learner
  exit $?
fi
if [[ $# = 2 && $1 = compare && ( $2 = voter || $2 = learner ) ]]; then
  export CLICKDUET_IMAGE=docker.io/clickhouse/clickhouse-server@sha256:3ae7c5fd68795510bed0e6dc38d6aeb7d54e60cea1732b16fc3ad787ab5036d6
else
  for choice in "$@"; do
    [[ $choice = same || $choice = newport ]] || { echo "unknown probe" >&2; exit 2; }
  done
fi
. test/lib.sh

D="$WORK/probe"
P1=${CLICKDUET_PROBE_PORT_1:-19281}; P2=${CLICKDUET_PROBE_PORT_2:-19282}
# Each Keeper keeps one address for the whole probe, as two real servers do. Without a fixed
# address the emptied old voter of p6 never joined on the Podman runner (0 of 80 znodes after 71 s;
# on the Docker runner it had them all after 8 s): p6 creates it again under the same name, and
# Podman 4.9.3 gave the new container the next free address while Docker 28.0.4 and 29.7.2 gave the
# old one back (p6 prints what the runtime does with an address that is not fixed).
PROBE_SUBNET=10.97.1.0/24
kip() { echo "10.97.1.1$1"; }
# Both know the other one by a fixed entry in /etc/hosts, like the nodes of test/lib.sh. The name
# service of the Podman network is not part of what this probe asks.

clean() { ct_rm 3 ${RIG}-p-k1 ${RIG}-p-k2 ${RIG}-p-addr; $CT volume rm ${RIG}-p-k1-data ${RIG}-p-k2-data >/dev/null 2>&1; $CT network rm ${RIG}-p-net >/dev/null 2>&1; rm -rf "$D"; }
srv() { # srv ID ROLE PORT -> one <server> line; Keeper N lives on host ${RIG}-p-kN
  if [ "$2" = learner ]; then echo "<server><id>$1</id><hostname>${RIG}-p-k$1</hostname><port>$3</port><can_become_leader>false</can_become_leader></server>"
  else echo "<server><id>$1</id><hostname>${RIG}-p-k$1</hostname><port>$3</port></server>"; fi
}
kcfg() { # kcfg ID "<server lines>"
  mkdir -p "$D/conf-k$1"
  cat > "$D/conf-k$1/keeper.xml" <<XML
<clickhouse>
  <logger><level>information</level><console>true</console></logger>
  <listen_host>0.0.0.0</listen_host>
  <keeper_server>
    <tcp_port>9181</tcp_port>
    <server_id>$1</server_id>
    <log_storage_path>/duet/keeper/log</log_storage_path>
    <snapshot_storage_path>/duet/keeper/snapshots</snapshot_storage_path>
    <coordination_settings>
      <operation_timeout_ms>10000</operation_timeout_ms>
      <session_timeout_ms>30000</session_timeout_ms>
      <raft_logs_level>information</raft_logs_level>
      <!-- as clickduet sets it: with the default of 20 the promoted Keeper stops offering the old voter its place -->
      <configuration_change_tries_count>100000</configuration_change_tries_count>
    </coordination_settings>
    <raft_configuration>
      $2
    </raft_configuration>
  </keeper_server>
</clickhouse>
XML
}
port_of() { [ "$1" = 1 ] && echo "$P1" || echo "$P2"; }
krun() { local id=$1 mount_opts=ro; shift
  if [ "$CT" = podman ] && [ -e /sys/fs/selinux/enforce ]; then mount_opts=ro,Z; fi
  $CT run -d --tmpfs=/var/lib/clickhouse:ro --name "${RIG}-p-k$id" --hostname "${RIG}-p-k$id" --network ${RIG}-p-net --ip "$(kip "$id")" --add-host="${RIG}-p-k$((3 - id)):$(kip $((3 - id)))" -p "127.0.0.1:$(port_of "$id"):9181" --entrypoint /usr/bin/clickhouse \
    -v "${RIG}-p-k$id-data:/duet/keeper" -v "$D/conf-k$id:/etc/clickduet-keeper:$mount_opts" "$IMG" \
    keeper --config-file=/etc/clickduet-keeper/keeper.xml "$@" >/dev/null
}
kstop() { $CT stop -t 30 "${RIG}-p-k$1" >/dev/null 2>&1; $CT rm -f "${RIG}-p-k$1" >/dev/null 2>&1; }
kc() { local id=$1; shift; $CT exec "${RIG}-p-k$id" clickhouse keeper-client -h 127.0.0.1 -p 9181 --operation-timeout 5 -q "$*" 2>&1 </dev/null; }
# flw ID COMMAND: a four-letter command over the port published on 127.0.0.1 (no shell and no nc in the container)
flw() { python3 -c '
import socket, sys
try:
    s = socket.create_connection(("127.0.0.1", int(sys.argv[1])), timeout=3); s.settimeout(3); s.sendall(sys.argv[2].encode())
    out = b""
    while True:
        b = s.recv(65536)
        if not b: break
        out += b
    sys.stdout.write(out.decode("utf-8", "replace"))
except Exception as e:
    sys.stdout.write("(no answer: %s)\n" % e)' "$(port_of "$1")" "$2"; }
state() { flw "$1" mntr | awk '$1 == "zk_server_state" { print $2 }'; }
members() { kc "$1" "get /keeper/config" | grep '^server' | tr '\n' ' ' | sed 's/ $//'; }
addr() { $CT inspect --format '{{range .NetworkSettings.Networks}}{{.IPAddress}} {{end}}' "$1" 2>/dev/null | sed 's/ $//'; }
# what the runtime does with the address of a container that is removed and created again (no fixed address)
readdr() { local a b
  $CT run -d --tmpfs=/var/lib/clickhouse:ro --name ${RIG}-p-addr --network ${RIG}-p-net --entrypoint sleep "$IMG" 60 >/dev/null 2>&1 || { echo "(could not start a container)"; return; }
  a=$(addr ${RIG}-p-addr); ct_rm 0 ${RIG}-p-addr
  $CT run -d --tmpfs=/var/lib/clickhouse:ro --name ${RIG}-p-addr --network ${RIG}-p-net --entrypoint sleep "$IMG" 60 >/dev/null 2>&1 || { echo "(could not start a container)"; return; }
  b=$(addr ${RIG}-p-addr); ct_rm 0 ${RIG}-p-addr
  echo "$a, then $b"
}
alive() { [ "$($CT inspect --format '{{.State.Status}}' "${RIG}-p-k$1" 2>/dev/null)" = running ]; }
nkids() { kc "$1" "ls /probe" | tr ' ' '\n' | grep -c '^n[0-9]'; }
put() { local id=$1 a=$2 b=$3 i; for i in $(seq "$a" "$b"); do kc "$id" "create /probe/n$i \"v$i\"" >/dev/null; done; }
# writable ID SECONDS -> ms until a write through this Keeper is read back
writable() { local t0 v; t0=$(ms)
  while :; do
    v=$(ms); kc "$1" "set /probe/beat \"$v\"" >/dev/null 2>&1 && [ "$(kc "$1" "get /probe/beat" 2>/dev/null | tail -1)" = "$v" ] && { echo $(( $(ms) - t0 )); return 0; }
    [ $(( $(ms) - t0 )) -gt $(( $2 * 1000 )) ] && return 1
    sleep 0.1
  done
}
line() { echo "  k$1: container $($CT inspect --format '{{.State.Status}}, exit {{.State.ExitCode}}' "${RIG}-p-k$1" 2>&1); ruok [$(flw "$1" ruok)]; zk_server_state [$(state "$1")]; members [$(members "$1" | cut -c1-150)]; $(flw "$1" lgif | grep -E '^(last_log_idx|last_committed_log_idx)' | tr '\n\t' ' =')"; }

pair() { # a fresh voter (1) and learner (2) with 40 znodes written through the voter
  clean; mkdir -p "$D"; $CT network create --subnet "$PROBE_SUBNET" ${RIG}-p-net >/dev/null
  local both; both="$(srv 1 voter 9234) $(srv 2 learner 9234)"
  kcfg 1 "$both"; kcfg 2 "$both"
  krun 1; krun 2
  local i=0; until kc 1 'create /probe "x"' | grep -q 'exists'; do sleep 0.2; i=$((i+1)); [ $i -gt 300 ] && return 1; done
  kc 1 'create /probe/beat "0"' >/dev/null; put 1 1 40
  i=0; until [ "$(nkids 2)" = 40 ]; do sleep 0.2; i=$((i+1)); [ $i -gt 100 ] && return 1; done
}

p1_to_p4() { echo "== p1 a voter and a learner"
  local t0 t out ts="" want
  t0=$(ms); pair || { bad "the pair did not come up"; return 1; }
  echo "  pair up and 40 znodes on both after $(( $(ms) - t0 )) ms"
  line 1; line 2
  [ "$(members 1 | grep -c 'learner')" = 1 ] && ok "/keeper/config lists server 1 as participant and server 2 as learner" || bad "membership: $(members 1)"
  echo "  mntr zk_server_state: voter says [$(state 1)], learner says [$(state 2)]"
  kc 2 'create /probe/n1001 "via-learner"' >/dev/null; [ "$(kc 1 'get /probe/n1001' | tail -1)" = via-learner ] && ok "a write sent to the learner is forwarded and visible on the voter" || bad "write through the learner"
  echo "== p2 the voter is killed"
  want=$(nkids 2); $CT kill ${RIG}-p-k1 >/dev/null; sleep 12
  echo "  12 s later, learner: ruok [$(flw 2 ruok)], zk_server_state [$(state 2)]"
  t0=$(ms); out=$(kc 2 'get /probe/n1'); echo "  a client session on the learner: the client program gave up after $(( $(ms) - t0 )) ms: $(echo "$out" | grep -m1 -iE 'reject|refus|timeout|loss|exception' | cut -c1-200)"
  echo "         $(echo "$out" | grep -m1 'handshake' | cut -c1-200)"
  echo "$out" | grep -q '^v1$' && bad "the learner still served a read without its leader" || ok "the learner alone answers four-letter commands and serves no session"
  echo "== p3 restart the learner as the only server in raft_configuration, WITHOUT --force-recovery"
  t0=$(ms); kstop 2; echo "  stopping the learner that has no leader (SIGTERM, up to 30 s of grace) took $(( $(ms) - t0 )) ms"
  kcfg 2 "$(srv 2 voter 9234)"; krun 2
  if t=$(writable 2 25); then note "writable after $t ms: Keeper now accepts a config change alone; the design assumed it does not"; else ok "not writable within 25 s: a config change alone does not make the learner a voter"; fi
  echo "  $(line 2 | cut -c1-260)"
  echo "== p4 the same config WITH --force-recovery (3 runs from the same state)"
  local i
  for i in 1 2 3; do
    kstop 2; [ $i = 1 ] || { pair || { bad "pair for run $i"; return 1; }; want=$(nkids 2); $CT kill ${RIG}-p-k1 >/dev/null; kstop 2; }
    kcfg 2 "$(srv 2 voter 9234)"; t0=$(ms); krun 2 --force-recovery
    if t=$(writable 2 60); then t=$(( $(ms) - t0 )); ts="$ts $t"; echo "  run $i: writable $t ms after the container was started; znodes kept: $(nkids 2) of $want"; else bad "run $i: not writable after 60 s"; return 1; fi
  done
  echo "  3 runs (ms):$ts   median $(median $ts)"
  [ "$(nkids 2)" = 40 ] && [ "$(members 2 | grep -c participant)" = 1 ] && ok "force recovery turns the learner into the only voter and keeps its data" || bad "after recovery: $(members 2), $(nkids 2) znodes"
  kstop 2; t0=$(ms); krun 2
  t=$(writable 2 60) && ok "restarted without the flag it is still the only voter (writable $(( $(ms) - t0 )) ms after the start)" || bad "normal restart after recovery"
}

p5_p6() { # p5_p6 same|newport
  local how=$1 port=9234 t0 t n i
  [ "$how" = newport ] && port=9235
  echo "== p5 ($how) the old voter returns; the promoted Keeper listens on Raft port $port"
  pair || { bad "the pair did not come up"; return 1; }
  $CT kill ${RIG}-p-k1 >/dev/null; kstop 2
  kcfg 2 "$(srv 2 voter $port)"; krun 2 --force-recovery; writable 2 60 >/dev/null || { bad "recovery"; return 1; }
  kstop 2; krun 2; writable 2 60 >/dev/null
  put 2 41 60; n=$(nkids 2)
  echo "  promoted Keeper: $n znodes (40 before the kill, 20 after)"
  if [ "$how" = newport ]; then
    echo "== p6 the promoted Keeper's config now also lists the absent old voter as learner (edited while it runs)"
    kcfg 2 "$(srv 2 voter $port) $(srv 1 learner $port)"; sleep 12
    echo "  members: [$(members 2)]"
    t0=$(ms); put 2 61 80; echo "  20 writes with the learner listed but absent: $(( $(ms) - t0 )) ms (20 client starts)"
    [ "$(nkids 2)" = 80 ] && ok "an absent pre-registered learner does not block writes" || bad "writes with an absent learner"
    n=80
  fi
  $CT start ${RIG}-p-k1 >/dev/null; sleep 20
  echo "  20 s after the old voter (old data, old config, Raft port 9234) was started:"
  line 1; line 2
  if alive 2; then
    [ "$(nkids 2)" = "$n" ] && ok "$how: the promoted Keeper still runs and has its $n znodes" || bad "$how: promoted Keeper has $(nkids 2) znodes, wanted $n"
    echo "  old voter's log: $($CT logs --since 25s ${RIG}-p-k1 2>&1 | grep -iE 'failed to connect|refused' | awk '{ $1 = ""; $2 = ""; $3 = ""; $4 = ""; $5 = ""; print }' | sort | uniq -c | sort -rn | head -1 | cut -c1-200)"
  else
    if [ "$how" = same ]; then ok "same: reproduced: the promoted Keeper exited ($($CT inspect --format 'exit code {{.State.ExitCode}}' ${RIG}-p-k2)) when the old voter came back"
    else bad "newport: the promoted Keeper stopped"; fi
    $CT logs ${RIG}-p-k2 2>&1 | grep -E 'rollback|LOGICAL_ERROR|unknown peer' | head -4 | cut -c1-260 | sed 's/^/    k2: /'
    $CT logs --since 25s ${RIG}-p-k1 2>&1 | grep -E 'unknown peer|BECOME' | head -2 | cut -c1-200 | sed 's/^/    k1: /'
    return 0
  fi
  kc 1 'create /probe/n901 "stale"' >/dev/null; echo "  the old voter still serves its own stale copy: a write on it was $([ "$(kc 1 'get /probe/n901' | tail -1)" = stale ] && echo accepted || echo refused); it has $(nkids 1) znodes"
  [ "$how" = newport ] || return 0
  echo "-- p6 the old voter is emptied and started as learner 1 on port $port; nothing is done on the promoted Keeper"
  echo "  without a fixed address a container removed and created again on this network got: $(readdr)"
  ct_rm 3 ${RIG}-p-k1; $CT volume rm ${RIG}-p-k1-data >/dev/null
  kcfg 1 "$(srv 2 voter $port) $(srv 1 learner $port)"
  t0=$(ms); krun 1
  i=0; until [ "$(nkids 1 2>/dev/null)" = 80 ]; do sleep 0.5; i=$((i+1)); [ $i -gt 120 ] && break; done
  t=$(( $(ms) - t0 ))
  if [ "$(nkids 1)" = 80 ]; then ok "the emptied old voter had all 80 znodes $t ms after it was started"
  else bad "old voter has $(nkids 1) of 80 znodes after $t ms"
    $CT logs ${RIG}-p-k2 2>&1 | grep -E "server 1|peer \(1\)|peer 1|${RIG}-p-k1|not accepted" | tail -6 | cut -c1-260 | sed 's/^/    k2: /'
    $CT logs ${RIG}-p-k1 2>&1 | tail -6 | cut -c1-260 | sed 's/^/    k1: /'
  fi
  echo "  addresses: k1 $(addr ${RIG}-p-k1), k2 $(addr ${RIG}-p-k2)"
  line 1; line 2
  echo "  promoted Keeper mntr: $(flw 2 mntr | grep -E 'zk_followers|zk_synced' | tr '\n\t' ' =')"
}

if [[ ${1:-} = compare ]]; then
  . test/probes/votes.sh
  "$CT" image inspect "$IMG" >/dev/null 2>&1 || "$CT" pull "$IMG" >/dev/null || exit 1
  echo "Keeper $2, $("$CT" --version), $IMG"
  "$CT" run --rm --entrypoint /usr/bin/clickhouse "$IMG" keeper --version || exit 1
  compare_votes "$2" || { echo "Could not confirm the $2 outcome" >&2; exit 1; }
  exit 0
fi

echo "# clickduet Keeper probes (s00)"
echo "# started:  $(date -u +%Y-%m-%dT%H:%M:%SZ)"
echo "# tool:     $($M --version)"
echo "# runtime:  $CT $($CT version --format '{{.Client.Version}}' 2>/dev/null)"
echo "# host:     $(uname -s) $(uname -r) $(uname -m); bash $BASH_VERSION"
echo "# image:    $IMG, id $($CT image inspect --format '{{.Id}}' "$IMG" 2>/dev/null)"
echo "# keeper:   $($CT run --rm --entrypoint /usr/bin/clickhouse "$IMG" keeper --version 2>/dev/null | head -1)"
T0=$(ms)
p1_to_p4
[ $# -gt 0 ] || set -- same newport
for how in "$@"; do p5_p6 "$how"; done
clean
echo "== $PASS ok, $FAIL failed, $(( ($(ms) - T0) / 1000 )) s wall time"
[ "$FAIL" = 0 ]
