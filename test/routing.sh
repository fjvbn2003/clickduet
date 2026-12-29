#!/bin/bash
# The configurations of docs/routing.md, run as they are shipped in examples/routing/.
#
#   test/routing.sh [haproxy] [systemd]      default: both
#
#   haproxy     two nodes, two `clickduet serve` and one HAProxy. Without HAProxy only
#               the answers of `serve` are checked, and the part counts as skipped.
#   systemd     systemd-analyze verify, and the unit in the systemd user session if there is one.
#
# Only addresses, ports, paths and the node name are replaced, and every
# replacement is printed. Exit status: 0 all parts ran, 1 a check failed,
# 77 nothing failed but a part was skipped (it says which and why).
set -u
cd "$(dirname "$0")/.." || exit 2
[ "$#" -gt 0 ] || set -- haproxy systemd
for part in "$@"; do
  case $part in haproxy|systemd) ;; *) echo "unknown part: $part" >&2; exit 2 ;; esac
done
EX=examples/routing
echo "== the examples and the documentation show the same text"
python3 -B test/test_routing_examples.py || exit 1

PATH="$PATH:/usr/sbin:/sbin"
. test/lib.sh
B="python3 -B $ROOT/test/balancer.py"
SKIPPED=
SERVE_A=
UNIT=
UNIT_DIR=${XDG_CONFIG_HOME:-$HOME/.config}/systemd/user
JOBS=
REJOIN_WAIT=${CLICKDUET_TEST_REJOIN_WAIT:-300}

skip_part() { SKIPPED="$SKIPPED $1"; shift; echo "  skipped: $*"; }
# tail_of FILE LABEL [LINES]: the end of a log, for the reader of the run
tail_of() { [ ! -s "$1" ] || tail -n "${3:-60}" "$1" | sed "s#$WORK#.work#g; s#$ROOT#CHECKOUT#g; s/^/  | $2: /"; }
free_port() { python3 -c 'import socket
s = socket.socket(); s.bind(("127.0.0.1", 0)); print(s.getsockname()[1])'; }

# end PID...: ask processes this script started to stop, and make sure
end() {
  local pid
  for pid in "$@"; do
    kill "$pid" 2>/dev/null
    for _ in $(seq 50); do kill -0 "$pid" 2>/dev/null || break; sleep 0.1; done
    kill -KILL "$pid" 2>/dev/null
    wait "$pid" 2>/dev/null
  done
  return 0
}
unit_remove() {
  [ -n "$UNIT" ] || return 0
  systemctl --user disable --now "$UNIT" >/dev/null 2>&1
  rm -f "${UNIT_DIR:?}/${UNIT:?}"
  systemctl --user reset-failed "$UNIT" >/dev/null 2>&1
  systemctl --user daemon-reload
  UNIT=
}
routing_exit() {
  local result=$?
  trap - INT TERM
  touch "$WORK/clients.log.stop" "$WORK/watch.log.stop"
  # shellcheck disable=SC2086
  end $JOBS
  unit_remove
  # A paused container cannot be stopped.
  $CT unpause "$RIG-a" "$RIG-a-keeper" >/dev/null 2>&1
  (exit "$result"); sandbox_exit
}
trap routing_exit EXIT

# Two addresses of this machine, because the example asks both servers on the same check port.
if [ "$(uname -s)" = Linux ]; then ADDR_A=127.0.0.11 ADDR_B=127.0.0.12; else ADDR_A=127.0.0.1 ADDR_B='[::1]'; fi
addr() { if [ "$1" = a ]; then echo "$ADDR_A"; else echo "$ADDR_B"; fi; }
# As in lib.sh, but each node also publishes its HTTP port, on its own address.
# shellcheck disable=SC2046
node_up() { local n=$1 port=$PA; shift; [ "$n" = a ] || port=$PB; $M up $(node_opts "$n") --publish "$(addr "$n"):$port:8123" "$@"; }
# serve_up a|b: `serve` with the intervals it is shipped with
serve_up() {
  $M serve --name "$RIG-$1" --conf "$WORK/conf-$1" --listen "$(addr "$1"):$HP" > "$WORK/serve-$1.log" 2>&1 &
  JOBS="$JOBS $!"
  [ "$1" = b ] || SERVE_A=$!
}
lost_probes() { grep -c '/lead: no (local_unavailable)' "$WORK/serve-a.log"; }
# lose_probe: kill one runtime command of `serve` on A at a time, until it was the probe of A itself and not that of its peer
lose_probe() {
  local kids before end=$((SECONDS + 60))
  before=$(lost_probes)
  while [ "$SECONDS" -lt "$end" ]; do
    # shellcheck disable=SC2207
    kids=($(pgrep -P "$SERVE_A"))
    if [ "${#kids[@]}" = 0 ]; then sleep 0.02; continue; fi
    # Nothing on the command line tells the two apart. Look again before the probe of A can end: with a longer pause
    # it fell into the pause every time in some runs, because both are asked every 2 s.
    kill -KILL "${kids[RANDOM % ${#kids[@]}]}" 2>/dev/null
    sleep 0.1
    [ "$(lost_probes)" = "$before" ] || { sleep 0.4; return 0; }    # the repeated probe has ended by then
  done
  return 1
}
# The wire of node A. Its published ports stay, because they belong to its own network.
cut_a() { $CT network disconnect "$RIG-link" "$RIG-a" && $CT network disconnect "$RIG-link" "$RIG-a-keeper"; }
heal_a() {
  $CT network connect --ip $IP_A "$RIG-link" "$RIG-a" || return 1
  $CT network connect --ip $KIP_A "$RIG-link" "$RIG-a-keeper" >/dev/null 2>&1   # a promote made a new one, which is on it already
  return 0
}
# promote_side a|b: the operator's two steps
promote_side() {
  local plan code
  plan=$(Mn "$1" promote --plan 2>&1) || { echo "$plan"; return 1; }
  code=$(echo "$plan" | sed -n 's/^Confirmation code: //p')
  Mn "$1" promote --confirm "$code" --peer-fenced "test-$RIG" --accept-data-loss 2>&1
}

# ---------------------------------------------------------------- HAProxy
# These use HAPROXY, HP (check port), PA and PB (ClickHouse), WP and RP (write and read port) of the part below.

# answers PATH a|b|none|both TEXT: what the two `serve` processes tell a balancer
answers() {
  local t
  t=$($B answers 60 "$1" "$2" "$ADDR_A:$HP" "$ADDR_B:$HP") && ok "$1 is 200 on $2: $3 (after $t ms)" || bad "$1 should be 200 on $2: $3: $t"
}
# all LEAD WRITE READ STALE TEXT
all() { answers /lead "$1" "$5"; answers /write "$2" "$5"; answers /read "$3" "$5"; answers /read-stale "$4" "$5"; }
# behind a|b TEXT: a promoted node takes reads, or it waits for a part that only the other one has. That ends with a
# `rejoin` there: the two servers have a Keeper each until then, and a replica without a session is never asked for a part.
behind() {
  local t
  for _ in $(seq 120); do
    t=$(curl -s -m 5 "http://$(addr "$1"):$HP/state" | python3 -c 'import json, sys
s = json.load(sys.stdin)["read"]
print("200" if s["ready"] else " ".join(s["reasons"]))' 2>/dev/null)
    case $t in
      200) ok "/read is 200 on $1: $2"; return ;;
      lag_exceeded) ok "/read is closed on $1 for lag_exceeded alone: $2"
        q "$1" -q "select type, new_part_name, num_tries, dateDiff('second', create_time, now()) from system.replication_queue where database = 'app' order by create_time limit 3 format TSV" |
          sed 's/^/  | waits for (type, part, attempts, seconds): /'
        return ;;
    esac
    sleep 0.5
  done
  bad "/read on $1: $2: ${t:-no answer}"
}
# kept|never PATH a|b SINCE TEXT
kept() { local t; t=$($B kept "$WORK/watch.log" "$3" "$1" "$2") && ok "$1 on $2 stays 200 $4 ($t)" || bad "$1 on $2 $4: $t"; }
never() { local t; t=$($B never "$WORK/watch.log" "$3" "$1" "$2") && ok "$1 on $2 is never 200 $4 ($t)" || bad "$1 on $2 $4: $t"; }
# own a|b: what ClickHouse itself answers there now
own() {
  local p t port=$PA; [ "$1" = a ] || port=$PB
  for p in /ping /replicas_status; do
    if t=$($B answer 5 $p 200 "$(addr "$1"):$port"); then ok "ClickHouse's own $p on $1 says 200 in this state"
    elif [ "${t#*answered 0,}" != "$t" ]; then note "the test host does not reach the port of $1: $p was not asked"
    else bad "ClickHouse's own $p on $1 changed, update docs/routing.md: $t"; fi
  done
  echo "  | system.replicas on $1 (tables, read-only tables, largest absolute_delay): $(q "$1" -q "select count(), sum(is_readonly), max(absolute_delay) from system.replicas format JSONCompactEachRow")"
}
reasons() {
  python3 -c 'import json, sys, urllib.request
s = json.loads(urllib.request.urlopen(sys.argv[2], timeout=5).read().decode())
print("  | /state on %s: %s" % (sys.argv[1], json.dumps({k: s[k] for k in ("nodes", "lag_seconds", "read_only_tables")}, sort_keys=True)))
print("  | " + "  ".join("%s: %s" % (k, " ".join(s[k]["reasons"]) or "yes") for k in ("lead", "write", "read", "read_stale")))' \
    "$1" "http://$(addr "$1"):$HP/state" || bad "/state on $1"
}
# sees_peer a|b: wait until the last question of its `serve` to the peer was answered
sees_peer() {
  for _ in $(seq 120); do
    curl -s -m 5 "http://$(addr "$1"):$HP/state" |
      python3 -c 'import json, sys; sys.exit(not json.load(sys.stdin)["nodes"]["peer"]["up"])' 2>/dev/null && return 0
    sleep 0.5
  done
  return 1
}
# ends TEXT write|read RESULT: how a new connection through HAProxy ends, for 3 s in a row
ends() {
  local t port=$WP
  [ -n "$HAPROXY" ] || return 0
  [ "$2" = write ] || port=$RP
  t=$($B until 60 "$2" "$3" "$port") && ok "HAProxy: $1 (after $t ms)" || bad "HAProxy: $1: $t"
}
# hold NAME: a session on the write port that stays open and writes twice a second
hold() {
  [ -n "$HAPROXY" ] || return 0
  $B hold "$WP" "$WORK/hold-$1.log" & JOBS="$JOBS $!"
  $B event "$WORK/hold-$1.log" 0 "write OK" 10 >/dev/null || bad "open a session: $(cat "$WORK/hold-$1.log")"
}
# closed TEXT NAME SINCE
closed() {
  local t
  [ -n "$HAPROXY" ] || return 0
  t=$($B event "$WORK/hold-$2.log" "$3" closed 30) && ok "HAProxy: $1 ($t ms after the event)" || bad "HAProxy: $1: $t"
}
part_logs() {
  local n
  [ -z "$HAPROXY" ] || tail_of "$WORK/haproxy.log" haproxy
  for n in a b; do tail_of "$WORK/serve-$n.log" "serve $n"; done
  echo "  | who answers 200 on /lead /write /read /read-stale, at each change:"
  tail -80 "$WORK/watch.log" | sed 's/^/  | /'
  [ ! -s "$WORK/clients.log" ] || awk '$3 != last { print; last = $3 }' "$WORK/clients.log" | tail -30 | sed 's/^/  | new inserts, start end result: /'
}
# signal_server a|b STOP|CONT: the server process itself. Process 1 is its watchdog, which ignores a STOP from inside.
signal_server() {
  # shellcheck disable=SC2016
  $CT exec "$RIG-$1" bash -c 'n=; for p in /proc/[0-9]*; do
    case $(tr "\0" " " 2>/dev/null < "$p/cmdline") in "/usr/bin/clickhouse server "*) kill -s "$0" "${p#/proc/}" && n=1;; esac
  done; [ -n "$n" ]' "$2"
}
clients_in() {
  if [ "$CT" = docker ]; then $CT top "$RIG-$1" -eo pid,args; else $CT top "$RIG-$1" args; fi 2>/dev/null | grep -c '[c]lickhouse client'
}
# cpu_ms a|b: CPU time the server container has used so far
cpu_ms() { $CT exec "$RIG-$1" cat /sys/fs/cgroup/cpu.stat 2>/dev/null | awk '$1 == "usage_usec" { print int($2 / 1000) }'; }
# cpu_use TEXT: what both used in the next 60 s
cpu_use() {
  local a b
  a=$(cpu_ms a); b=$(cpu_ms b); sleep 60
  echo "  CPU time in 60 s, $1: server A $(( $(cpu_ms a) - ${a:-0} )) ms, server B $(( $(cpu_ms b) - ${b:-0} )) ms"
}

part_haproxy() {
  local t0 t out before=$FAIL cfg=$WORK/haproxy.cfg password
  HAPROXY=$(command -v haproxy || true)
  HP=$(free_port); WP=$(free_port); RP=$(free_port); PA=$(free_port); PB=$(free_port)
  echo "== haproxy: the write and the read port through every state of a pair"
  if [ -n "$HAPROXY" ]; then
    $HAPROXY -v | head -1 | sed 's/^/  | /'
    out=$($HAPROXY -c -f $EX/haproxy.cfg 2>&1) && ok "haproxy -c accepts the file as shipped" || bad "haproxy -c on the shipped file"
    [ -z "$out" ] || echo "$out" | sed 's/^/  | /'
  else
    echo "  haproxy is not installed here. Only the answers it would act on are checked."
  fi
  out=$($B fill $EX/haproxy.cfg "$cfg" "192.0.2.11:8123=>$ADDR_A:$PA*3" "192.0.2.12:8123=>$ADDR_B:$PB*3" \
    "check port 8124 =>check port $HP *3" "bind 127.0.0.1:8123=>bind 127.0.0.1:$WP*1" "bind 127.0.0.1:8133=>bind 127.0.0.1:$RP*1") ||
    { bad "fill in the example: $out"; return 1; }
  diff $EX/haproxy.cfg "$cfg" | sed -n 's/^> */  | replaced: /p'
  rig_up || { bad "could not build the pair"; return 1; }
  password=$(python3 -c 'import secrets; print(secrets.token_hex(16))')
  export CLICKDUET_TEST_LOGIN="routing:$password"
  { echo "CREATE DATABASE app ON CLUSTER duet;"
    echo "CREATE TABLE app.routing ON CLUSTER duet (id UInt64, v String) ENGINE = ReplicatedMergeTree ORDER BY id;"
    echo "CREATE USER routing ON CLUSTER duet IDENTIFIED BY '$password';"
    echo "GRANT ON CLUSTER duet SELECT, INSERT ON app.* TO routing;"
    echo "GRANT ON CLUSTER duet SELECT ON system.macros TO routing;"     # the client asks which node it reached
  } | qin a >/dev/null || { bad "tables and user"; return 1; }
  sleep 20
  cpu_use "without serve"
  serve_up a; serve_up b
  $B watch "$WORK/watch.log" "$ADDR_A:$HP" "$ADDR_B:$HP" & JOBS="$JOBS $!"
  all a both both both "a healthy pair, A leads"
  reasons b
  cpu_use "with serve on both"
  if [ -n "$HAPROXY" ]; then
    out=$($HAPROXY -c -f "$cfg" 2>&1) && ok "haproxy -c accepts the file with the addresses of this test" || bad "haproxy -c: $out"
    # -db: stay in the foreground, so that the log and the process belong to this script
    $HAPROXY -db -f "$cfg" > "$WORK/haproxy.log" 2>&1 & JOBS="$JOBS $!"
    ends "started, new inserts go to A" write a
    ends "started, new reads go to either node" read any
    [ "$FAIL" = "$before" ] || { part_logs; return 1; }
    $B clients "$WP" "$WORK/clients.log" & JOBS="$JOBS $!"
  fi

  echo "  -- tables are created and dropped all the time"
  t0=$(ms)
  for _ in $(seq 40); do
    echo "CREATE TABLE app.brief ON CLUSTER duet (id UInt64) ENGINE = ReplicatedMergeTree ORDER BY id; DROP TABLE app.brief ON CLUSTER duet SYNC;"
  done | qin a >/dev/null || bad "create and drop"
  kept /lead a "$t0" "while 40 tables are created and dropped"
  kept /read b "$t0" "while 40 tables are created and dropped"

  echo "  -- the client of a probe on the lead A is killed, 5 times"
  t0=$(ms)
  for _ in 1 2 3 4 5; do lose_probe && ok "serve lost a probe of A" || bad "no probe of A was lost"; sleep 3; done
  kept /lead a "$t0" "apart from the repeated probe"
  t=$(q a -q "system flush logs query_log" && q a -q "select count() from system.query_log where query like '%duet_epoch%' or query like '%blocked%' and query not like '%query_log%'")
  echo "  probes in system.query_log of A: $t"

  echo "  -- the server of the follow B is stopped"
  t0=$(ms); $CT stop -t 20 "$RIG-b" >/dev/null || bad "stop B"
  all a a a a "B is stopped"
  ends "new reads go to A" read a
  $CT start "$RIG-b" >/dev/null || bad "start B"
  all a both both both "B is back"
  kept /lead a "$t0" "through the stop of B"

  echo "  -- the server process of the follow B hangs"
  t0=$(ms); signal_server b STOP || bad "stop the server process of B"
  all a a a a "B hangs"
  sleep 15
  # Each side has at most one probe under way. A client that waits for the server's own time limit would pile up.
  t="$(clients_in a) in A, $(clients_in b) in B"
  [ "$(clients_in a)" -le 2 ] && [ "$(clients_in b)" -le 2 ] && ok "clients in the containers after 15 s: $t" || bad "clients pile up: $t"
  signal_server b CONT || bad "continue the server process of B"
  all a both both both "B continues"
  kept /lead a "$t0" "through the hang of B"

  echo "  -- both containers of the lead A are frozen"
  hold frozen
  t0=$(ms); $CT pause "$RIG-a" "$RIG-a-keeper" >/dev/null || bad "pause A"
  all none none none b "A is frozen, B has nobody to ask"
  reasons b
  ends "new inserts find no server" write closed
  ends "new reads fall back to B" read b
  closed "the session that was open to A is closed" frozen "$t0"
  own b
  $CT unpause "$RIG-a" "$RIG-a-keeper" >/dev/null || bad "unpause A"
  all a both both both "A continues"
  ends "new inserts go to A" write a
  kept /read-stale b "$t0" "through the loss of the lead"

  echo "  -- the lead A is killed, then B is promoted by hand"
  hold killed
  t0=$(ms); kill_node a || bad "kill A"
  all none none none b "A is killed"
  ends "new inserts find no server" write closed
  ends "new reads fall back to B" read b
  waitq b "select sum(is_readonly) = count() from system.replicas" 1 90 >/dev/null || bad "B did not become read-only"
  sleep 3
  reasons b
  own b
  t=$(ms); out=$(promote_side b) || bad "promote B: $out"
  echo "  plan and promote took $(( $(ms) - t )) ms"
  answers /lead b "B is promoted"; answers /write b "B is promoted"; answers /read-stale b "B is promoted"
  behind b "B is promoted"
  ends "new inserts go to B" write b
  if [ -n "$HAPROXY" ]; then
    t=$($B moved "$WORK/clients.log" "$t0" a b) && ok "HAProxy: kill and promote, counted from the kill: $t" || bad "HAProxy: kill and promote: $t"
  fi
  kept /read-stale b "$t0" "through kill and promote"

  echo "  -- the superseded lead A comes back. up refuses to start its Keeper, its server answers"
  t0=$(ms); Ma up > "$WORK/return.out" 2>&1; [ $? = 1 ] && waitq a "select 1" 1 60 >/dev/null && ok "up exits 1 and the server of A runs" || { bad "return of A"; tail_of "$WORK/return.out" up; }
  sleep 10
  reasons a
  own a
  for t in /lead /write /read /read-stale; do never "$t" a "$t0" "while A is superseded"; done
  kept /lead b "$t0" "after the return of A"

  echo "  -- A rejoins"
  t0=$(ms); out=$(Ma rejoin --yes --wait "$REJOIN_WAIT" 2>&1) || bad "rejoin A: $out"
  echo "  rejoin took $(( $(ms) - t0 )) ms"
  all b both both both "A follows B"
  kept /lead b "$t0" "through the rejoin of A"
  ends "new reads go to either node" read any

  echo "  -- the link is cut. B still leads, A cannot know what it misses"
  t0=$(ms); cut_a || bad "cut the link"
  all b b b both "the link is cut"
  sleep 30
  reasons a
  own a
  ends "new reads go to B only, not to the copy that falls behind" read b
  kept /lead b "$t0" "through the cut"

  echo "  -- A is promoted although B still runs: two leads that cannot see each other"
  hold split
  out=$(promote_side a) || bad "promote A: $out"
  answers /lead both "both say they lead"
  ends "refuses new inserts" write closed
  t=$(ms); sleep 10
  if [ -n "$HAPROXY" ]; then
    out=$($B accepted "$WORK/clients.log" "$t") && ok "HAProxy: 10 s of new inserts: $out" || bad "HAProxy: 10 s of new inserts: $out"
    # The refusal is for new connections. No server is marked down, so nothing closes this one.
    t=$(tail -1 "$WORK/hold-split.log" | cut -d' ' -f2-)
    [ "$t" = "write OK" ] && ok "HAProxy: the documented limit, a session opened to B before the promotion still writes there" || bad "the session opened before the promotion: $t"
  fi

  echo "  -- the link is back. The node with the higher epoch stays open"
  t0=$(ms); heal_a || bad "restore the link"
  answers /lead a "B is superseded"; answers /write a "B is superseded"; answers /read-stale a "B is superseded"
  behind a "B is superseded"
  reasons b
  own b
  closed "the session that was open to B is closed" split "$t0"
  t0=$(ms); cut_a || bad "cut the link again"
  sleep 15
  never /lead b "$t0" "after it lost sight of A again"
  heal_a || bad "restore the link again"
  # `rejoin` asks the lead once and stops without an answer. A link that was just restored can take longer than that.
  sees_peer b || bad "B does not reach A again"
  out=$(Mb rejoin --yes --wait "$REJOIN_WAIT" 2>&1) || bad "rejoin B: $out"
  echo "$out" | grep 'Keeper joined' | sed 's/^ */  | /'
  all a both both both "back to normal, A leads"
  ends "back to normal, new inserts go to A" write a
  ends "back to normal, new reads go to either node" read any
  touch "$WORK/clients.log.stop"
  check "verify says IDENTICAL" Ma verify --wait 60
  part_logs
  touch "$WORK/watch.log.stop"
  # shellcheck disable=SC2086
  end $JOBS
  JOBS=
  rig_down
  [ -n "$HAPROXY" ] || skip_part haproxy "HAProxy itself did not run, because it is not installed. The checks above are about the nodes and serve only."
}

# ---------------------------------------------------------------- systemd

# verify_unit FILE: 0 if systemd-analyze has nothing to say about this unit. The output is left in VERIFY_OUT.
verify_unit() {
  local rc=0 only=''
  # Without this option the exit status is 0 whatever it finds. Older versions do not have it.
  systemd-analyze --help 2>/dev/null | grep -q recursive-errors && only=--recursive-errors=no
  # It wants a runtime directory even where there is no user session.
  # shellcheck disable=SC2086
  VERIFY_OUT=$(XDG_RUNTIME_DIR=${XDG_RUNTIME_DIR:-$WORK/runtime} systemd-analyze --user $only verify "$1" 2>&1) || rc=$?
  [ "$rc" = 0 ] && ! echo "$VERIFY_OUT" | grep -q "$(basename "$1" .service)"
}
main_pid() { systemctl --user show -p MainPID "$UNIT" | cut -d= -f2; }

part_systemd() {
  local t t0 out pid new before=$FAIL
  echo "== systemd: the user unit"
  command -v systemd-analyze >/dev/null 2>&1 || { skip_part systemd "systemd is not installed here"; return 0; }
  systemctl --version | head -1 | sed 's/^/  | /'
  (umask 077; mkdir -p "$WORK/runtime")
  verify_unit "$EX/clickduet-serve.service" && ok "systemd-analyze verify accepts the unit as shipped" || bad "systemd-analyze verify: $VERIFY_OUT"
  # The same check has to notice a unit that cannot start, or it says nothing.
  sed 's#/usr/bin/python3#/nonexistent/python3#' $EX/clickduet-serve.service > "$WORK/clickduet-broken.service"
  verify_unit "$WORK/clickduet-broken.service" && bad "systemd-analyze verify did not notice a missing program" || ok "it refuses a copy that starts a missing program"
  if ! out=$(systemctl --user show-environment 2>&1); then
    echo "  skipped: starting the unit needs a systemd user session (loginctl enable-linger, XDG_RUNTIME_DIR). It said: $(echo "$out" | head -1)"
    return 0
  fi
  HP=$(free_port)
  mkdir -p "$UNIT_DIR" || { bad "create the unit directory"; return 1; }
  UNIT=$RIG-serve.service
  out=$($B fill $EX/clickduet-serve.service "$UNIT_DIR/$UNIT" "%h/clickduet/bin/clickduet serve=>$ROOT/bin/clickduet serve --name $RIG-a --conf $WORK/conf-a*1" "192.0.2.11:8124=>$ADDR_A:$HP*1") ||
    { bad "fill in the example: $out"; return 1; }
  out=$(systemctl --user daemon-reload 2>&1 && systemctl --user enable --now "$UNIT" 2>&1) && ok "daemon-reload and enable --now" || bad "enable --now: $out"
  t=$($B answer 40 /lead 503 "$ADDR_A:$HP") && ok "without a node /lead is 503, $t ms after the start" || bad "without a node: $t"
  pid=$(main_pid); new=$pid
  t0=$(ms); systemctl --user kill --signal=SIGKILL "$UNIT"
  for _ in $(seq 100); do
    new=$(main_pid)
    [ "${new:-0}" -gt 1 ] && [ "$new" != "$pid" ] && break
    sleep 0.1
  done
  t=$($B answer 40 /lead 503 "$ADDR_A:$HP") && [ "$new" != "$pid" ] && ok "killed with SIGKILL: systemd started it again and it answers, $(( $(ms) - t0 )) ms after the kill" || bad "after SIGKILL (process $pid, then ${new:-none}): $t"
  systemctl --user stop "$UNIT"
  out=$(systemctl --user show -p ActiveState -p Result "$UNIT" | sort | tr '\n' ' ')
  [ "$out" = "ActiveState=inactive Result=success " ] && ok "stop: inactive, no failure recorded" || bad "after stop: $out"
  [ "$FAIL" = "$before" ] || journalctl --user --no-pager -o cat -n 40 -u "$UNIT" 2>&1 | sed "s#$ROOT#CHECKOUT#g; s/^/  | journal: /"
  unit_remove
}

run_header "clickduet routing"
T_RUN=$(ms)
for part in "$@"; do
  "part_$part" || [ "$FAIL" -gt 0 ] || bad "$part ended early"
done
echo "== result: $PASS ok, $FAIL failed, parts skipped:${SKIPPED:- none} ($(( ($(ms) - T_RUN) / 1000 )) s)"
[ "$FAIL" = 0 ] || exit 1
[ -z "$SKIPPED" ] || exit 77
