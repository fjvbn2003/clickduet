#!/bin/bash
# Failure scenarios for clickduet. Every number printed here was measured by this run.
# Usage: test/scenarios.sh [s01 s04 ...]   (default: all)
# The numbering follows the design notes; s00 (Keeper probes) lives in test/probes/,
# s02 (two voting Keepers) and s18 (Quadlet under systemd) are not measured.
# s20 was added after the first run on a slower host: a rejoin that came later than
# about 80 s after the promote never finished.
set -u
cd "$(dirname "$0")/.." || exit 1
# Check the whole selection before creating a sandbox or contacting the runtime.
scenarios=(s01 s21 s13 s03 s04 s05 s06 s10 s11 s12 s14 s15 s22 s20 s23 s24 s16 s17 s19)
[ "$#" -gt 0 ] || set -- "${scenarios[@]}"
for requested in "$@"; do
  found=0
  for available in "${scenarios[@]}"; do
    if [ "$requested" = "$available" ]; then found=1; break; fi
  done
  [ "$found" = 1 ] || { echo "unknown scenario: $requested" >&2; exit 2; }
done
. test/lib.sh
# `rejoin` waits 900 s by itself. On the rig the lead's Keeper is minutes old and offers the place
# every few seconds, so a rejoin that has not finished after this long has failed.
REJOIN_WAIT=${CLICKDUET_TEST_REJOIN_WAIT:-300}

# qf: like q, and an INSERT gives up at the first Keeper error instead of retrying (the server default is 20 retries)
qf() { local n=$1; shift; $CT exec "${RIG}-$n" clickhouse-client --config-file /etc/clickduet/client.xml --async_insert 0 --insert_keeper_max_retries 0 "$@" </dev/null; }

schema() {
  q a -q "create database if not exists app on cluster duet" >/dev/null 2>&1
  q a -q "create table if not exists app.t on cluster duet (id UInt64, v String) engine = ReplicatedMergeTree order by id" >/dev/null 2>&1
  q a -q "create table if not exists app.w on cluster duet (id UInt64, src String) engine = ReplicatedMergeTree order by id" >/dev/null 2>&1
  synced 30
}
fresh() { rig_up || { bad "the rig did not come up"; return 1; }; schema; }

# writer NODE BASE COUNT ACKFILE: one INSERT per row; an id is recorded only after its INSERT returned 0
writer() { local n=$1 base=$2 cnt=$3 f=$4 i; for i in $(seq 1 "$cnt"); do qf "$n" -q "insert into app.w values ($((base+i)), '$n')" >/dev/null 2>&1 && echo $((base+i)) >> "$f"; done; }
# block NODE TABLE FIRST COUNT TAG: one INSERT that carries its rows (TSV on stdin). The same call sends the same block.
block() { seq "$3" $(( $3 + $4 - 1 )) | awk -v t="$5" '{ print $1 "\t" t }' | qin "$1" -q "insert into $2 format TSV"; }
lines() { [ -f "$1" ] && wc -l < "$1" | tr -d ' ' || echo 0; }
running() { [ "$($CT inspect --format '{{.State.Status}}' "$1" 2>/dev/null)" = running ]; }
canary_ms() { Mn "$1" status | sed -n 's/^a write here reaches the peer *\([0-9]*\) ms.*/\1/p'; }
# accepts NODE ID [SECONDS]: wait until the node takes a write -> ms
accepts() { local t0; t0=$(ms); while :; do qf "$1" -q "insert into app.w values ($2, 'stale')" >/dev/null 2>&1 && { echo $(( $(ms) - t0 )); return 0; }; [ $(( $(ms) - t0 )) -ge $(( ${3:-60} * 1000 )) ] && return 1; sleep 0.2; done; }

s01() { echo "== s01 normal replication"
  local t i a b x
  fresh || return
  [ "$(q b -q "select count() from system.tables where database = 'app'")" = 2 ] && ok "CREATE ... ON CLUSTER on the lead made the tables on the follow" || bad "ON CLUSTER DDL"
  x=; for i in 1 2 3 4 5; do t=$(ms); q a -q 'select 1' >/dev/null; x="$x $(( $(ms) - t ))"; done
  echo "  one query through a new client in the container costs (ms):$x   median $(median $x)"
  q a -q "insert into app.t values (1, 'from-lead')"; t=$(waitq b "select v from app.t where id = 1" from-lead) && ok "INSERT on the lead is on the follow (seen after $t ms, one client start included)" || bad "lead -> follow"
  q b -q "insert into app.t values (2, 'from-follow')"; t=$(waitq a "select v from app.t where id = 2" from-follow) && ok "INSERT on the follow is on the lead (seen after $t ms)" || bad "follow -> lead"
  q a -q "insert into app.t select number + 10, 'bulk' from numbers(1000000)"; t=$(waitq b "select count() from app.t" 1000002 120) && ok "1000000 rows in one INSERT on the lead: all on the follow $t ms after the INSERT returned" || bad "bulk insert"
  q a -q "alter table app.t add column n UInt32 default 7"; t=$(waitq b "select count() from system.columns where database = 'app' and table = 't' and name = 'n'" 1) && ok "ALTER ADD COLUMN on the lead reached the follow ($t ms)" || bad "ALTER"
  q b -q "alter table app.t delete where id = 1"; t=$(waitq a "select count() from app.t where id = 1" 0) && ok "mutation (ALTER DELETE) started on the follow was applied on the lead ($t ms)" || bad "ALTER DELETE"
  q b -q "alter table app.t update v = 'upd' where id = 2"; t=$(waitq a "select v from app.t where id = 2" upd) && ok "mutation (ALTER UPDATE) started on the follow was applied on the lead ($t ms)" || bad "ALTER UPDATE"
  a=; for i in 1 2 3 4 5; do a="$a $(canary_ms a)"; done
  b=; for i in 1 2 3 4 5; do b="$b $(canary_ms b)"; done
  echo "  status canary, one INSERT with insert_quorum = 2, time the server took (ms): from the lead:$a (median $(median $a))   from the follow:$b (median $(median $b))"
  q a -q "create table app.solo (id UInt64) engine = ReplicatedMergeTree order by id"
  Ma verify >/dev/null 2>&1; [ $? = 1 ] && ok "a table created on one node only (no ON CLUSTER): verify says it exists only there (exit 1)" || bad "verify with a one-sided table"
  q b -q "create table app.solo (id UInt64) engine = ReplicatedMergeTree order by id"; q a -q "insert into app.solo values (1)"
  t=$(waitq b "select count() from app.solo" 1) && ok "the same CREATE on the other node joins the same replica path; rows replicate ($t ms)" || bad "one-sided table joined"
  check "status says HEALTHY on the lead" Ma status
  check "status says HEALTHY on the follow" Mb status
  local report probe_rc anchor
  anchor=$(q a -q 'select count() from clickduet.canary')
  report=$(Ma check --json); probe_rc=$?
  if [ "$probe_rc" = 0 ] && echo "$report" | python3 -c '
import json, sys
r = json.load(sys.stdin)
sys.exit(0 if r["healthy"] and all(r["nodes"].values()) and not r["reasons"]
         and r["metrics"]["lag_seconds"] >= 0 else 1)'; then
    ok "read-only check reports both nodes and lag_seconds"
  else bad "check --json: $report (rc=$probe_rc)"; fi
  report=$(Mb check --prometheus); probe_rc=$?
  [ "$probe_rc" = 0 ] && echo "$report" | grep -Fxq 'duet_healthy{tool="clickduet"} 1' && ok "healthy Prometheus sample" || bad "check --prometheus: $report"
  [ -n "$anchor" ] && [ "$anchor" = "$(q a -q 'select count() from clickduet.canary')" ] && ok "check did not write a canary" || bad "check changed the canary"
  check "verify says IDENTICAL" Ma verify --wait 30
  check "verify covers the requested database" Ma verify --database app
  report=$(Ma verify --database app --database app_typo --json); probe_rc=$?
  if [ "$probe_rc" = 2 ] && echo "$report" | python3 -c '
import json, sys
sys.exit(json.load(sys.stdin) != {"identical": False, "error": "cannot_compare"})'; then
    ok "one valid database cannot hide a second misspelled name"
  else bad "partial selection: $report (rc=$probe_rc)"; fi
  echo "  $(Ma verify)"
  echo "  memory after s01: $($CT stats --no-stream --format '{{.Name}} {{.MemUsage}}' ${RIG}-a ${RIG}-a-keeper ${RIG}-b ${RIG}-b-keeper | sed 's: / [^ ]*::' | tr '\n' ' ')"
}

s21() { echo "== s21 verification of empty tables"
  local report rc
  rig_up || { bad "the rig did not come up"; return; }
  Ma verify >/dev/null 2>&1; rc=$?
  [ "$rc" = 2 ] && ok "a fresh pair has no user replication to compare" || bad "empty inventory rc=$rc"
  q a -q "CREATE DATABASE mirror ON CLUSTER duet" >/dev/null &&
    q a -q "CREATE TABLE mirror.local ON CLUSTER duet(id UInt64) ENGINE=MergeTree ORDER BY id" >/dev/null ||
    { bad "local table fixture"; return; }
  Ma verify --database mirror >/dev/null 2>&1; rc=$?
  [ "$rc" = 2 ] && ok "a local table is outside replication" || bad "non-replicated selection rc=$rc"
  q a -q "CREATE TABLE mirror.orders ON CLUSTER duet(id UInt64) ENGINE=ReplicatedMergeTree ORDER BY id" >/dev/null &&
    synced 30 || { bad "empty table fixture"; return; }
  check "one empty replicated table is covered" Ma verify --database mirror --require-table mirror.orders --wait 30
  Ma verify --database mirror --require-table mirror.orders --require-table mirror.audit >/dev/null 2>&1; rc=$?
  [ "$rc" = 2 ] && ok "require-table notices a table absent from both hosts" || bad "absent table rc=$rc"
  q a -q "CREATE TABLE mirror.drift(id UInt64, v String) ENGINE=ReplicatedMergeTree('/test/a','one') ORDER BY id" &&
    q b -q "CREATE TABLE mirror.drift(id UInt64, v UInt32) ENGINE=ReplicatedMergeTree('/test/b','two') ORDER BY id" ||
    { bad "incompatible table fixture"; return; }
  report=$(Ma verify --database mirror --json); rc=$?
  if [ "$rc" = 1 ] && echo "$report" | python3 -c '
import json, sys
r = json.load(sys.stdin)
item, = r["structure"]
sys.exit(not (r["identical"] is False and r["tables"] == 2 and r["rows"] == 0
              and (item["database"], item["table"]) == ("mirror", "drift")
              and {"columns", "keeper_path", "replica_count"} == set(item["reasons"])))'; then
    ok "zero rows on both sides cannot hide a different column type or Keeper group"
  else bad "empty table mismatch: $report (rc=$rc)"; fi
}

s13() { echo "== s13 insert deduplication"
  local c i
  fresh || return
  echo "  server defaults read from system.settings: $(qd a -q "select groupArray(concat(name, ' = ', value)) from system.settings where name in ('deduplicate_insert', 'deduplicate_insert_select', 'async_insert')")"
  block a app.t 1 1000 d; block a app.t 1 1000 d
  [ "$(q a -q 'select count() from app.t')" = 1000 ] && ok "the same 1000-row block sent twice to one replica is stored once" || bad "dedup on one replica: $(q a -q 'select count() from app.t')"
  synced 30; block b app.t 1 1000 d; synced 30
  [ "$(show 'select count() from app.t')" = "A=[1000] B=[1000]" ] && ok "the same block sent to the other replica is stored once" || bad "dedup across replicas: $(show 'select count() from app.t')"
  q a -q "insert into app.t select number + 10000, 's' from numbers(100)"; q a -q "insert into app.t select number + 10000, 's' from numbers(100)"
  c=$(q a -q "select count() from app.t where id between 10000 and 10099")
  echo "  INSERT ... SELECT (no ORDER BY) sent twice: $c rows where 100 were selected (deduplicate_insert_select = enable_when_possible: only a stable SELECT is deduplicated)"
  q a -q "insert into app.t select number + 20000, 's' from numbers(100) order by all"; q a -q "insert into app.t select number + 20000, 's' from numbers(100) order by all"
  c=$(q a -q "select count() from app.t where id between 20000 and 20099")
  echo "  INSERT ... SELECT ... ORDER BY ALL sent twice: $c rows where 100 were selected"
  if q a -q "create table app.d on cluster duet (id UInt64, v String) engine = ReplicatedMergeTree order by id settings replicated_deduplication_window = 5, cleanup_delay_period = 1, cleanup_delay_period_random_add = 0, max_cleanup_delay_period = 1" >/dev/null 2>&1; then
    block a app.d 1 10 w; block a app.d 1 10 w
    c=$(q a -q "select count() from app.d where id <= 10")
    for i in 1 2 3 4 5 6 7 8; do block a app.d $((i * 100)) 10 w; done
    sleep 8
    block a app.d 1 10 w
    [ "$c" = 10 ] && [ "$(q a -q "select count() from app.d where id <= 10")" = 20 ] && ok "inside the window a resent block is dropped; resent after 8 other blocks (window set to 5 here; default 10000 blocks or 3600 s) it is stored again" \
      || note "small window: $c rows after the immediate resend (10 expected), $(q a -q "select count() from app.d where id <= 10") after the late resend (20 would mean stored again)"
  else
    bad "could not create the table with a small deduplication window"
  fi
  qd a -q "insert into app.t values (500000, 'async')"; qd a -q "insert into app.t values (500000, 'async')"; sleep 1
  c=$(q a -q "select count() from app.t where id = 500000")
  echo "  with every default (async_insert = 1): the same one-row INSERT ... VALUES sent twice is stored $c time(s)"
  q a -q "insert into app.t values (500001, 'sync')"; q a -q "insert into app.t values (500001, 'sync')"
  c=$(q a -q "select count() from app.t where id = 500001")
  [ "$c" = 1 ] && ok "with async_insert = 0 the same one-row INSERT sent twice is stored once" || bad "sync one-row dedup: $c"
  check "verify says IDENTICAL" Ma verify --wait 30
}

s03() { echo "== s03 the follow is killed while the lead takes INSERTs"
  local f="$WORK/acks" pid t0 n rc t
  fresh || return
  : > "$f"; writer a 3000000 80 "$f" & pid=$!
  sleep 2; kill_node b; wait $pid
  n=$(lines "$f")
  [ "$n" = 80 ] && ok "the lead accepted all 80 INSERTs (the follow was killed after about 2 s)" || bad "the lead accepted $n of 80 INSERTs"
  Ma status >/dev/null 2>&1; [ $? = 1 ] && ok "status on the lead says DEGRADED" || bad "status with the follow down"
  echo "  $(Ma status | grep -E '^(Keeper here|peer)' | tr -s ' ' | tr '\n' ';')"
  start_follow; t0=$(ms)
  synced 120; rc=$?; t=$(( $(ms) - t0 ))
  [ $rc = 0 ] && ok "the follow had caught up $t ms after its containers were started again" || bad "the follow did not catch up"
  if [ "$t" -gt 20000 ]; then   # say where the time went
    echo "  that is slow. The follow's server about its Keeper since the start:"
    $CT logs --tail 400 ${RIG}-b 2>&1 | grep -iE 'keeper|zookeeper' | grep -iE 'error|cannot|timeout|refused|resolve|expired|initializ' | tail -5 | cut -c1-230 | sed 's/^/         /'
    echo "  the lead's Keeper about its learner:"
    $CT logs --tail 400 ${RIG}-a-keeper 2>&1 | grep -iE 'peer 2|server 2|reconnect|refused|unreachable|timed out|no route' | tail -5 | cut -c1-230 | sed 's/^/         /'
  fi
  [ "$(have b "$f")" = "$n" ] && ok "all $n acknowledged rows are on the follow" || bad "rows on the follow: $(have b "$f") of $n"
  check "verify says IDENTICAL" Ma verify --wait 30
}

s04() { echo "== s04 the lead is killed: what the follow does"
  local i n t0 out tf tro msg fails="" ros=""
  fresh || return
  q a -q "insert into app.w select number + 1, 'pre' from numbers(100)"; synced 30
  for i in 1 2 3 4 5; do
    wait_healthy || { bad "pair not healthy before run $i"; return; }
    kill_node a; t0=$(ms); n=0
    while :; do n=$((n+1)); out=$(qf b -q "insert into app.w values ($((4000000 + i * 1000 + n)), 'b')" 2>&1) || break; [ $(( $(ms) - t0 )) -gt 60000 ] && break; done
    tf=$(( $(ms) - t0 )); msg=$(echo "$out" | err1)
    waitq b "select sum(is_readonly) = count() from system.replicas" 1 90 >/dev/null; tro=$(( $(ms) - t0 ))
    echo "  run $i: an INSERT on the follow returned an error $tf ms after the kill ($((n-1)) INSERTs were accepted before it); all replicated tables read-only $tro ms after the kill"
    echo "         $msg"
    fails="$fails $tf"; ros="$ros $tro"
    if [ $i = 5 ]; then
      out=$(qf b -q "insert into app.w values (4999990, 'b')" 2>&1); echo "  INSERT while read-only (insert_keeper_max_retries = 0): $(echo "$out" | err1)"
      [ "$(q b -q 'select count() from app.w')" = 100 ] && ok "SELECT still answers on the read-only follow (100 rows)" || bad "SELECT on the read-only follow"
      echo "$out" | grep -q TABLE_IS_READ_ONLY && ok "the error is TABLE_IS_READ_ONLY (code 242)" || bad "unexpected error text"
      # the same INSERT with the server's own defaults: how long does a client wait?
      ( t0=$(ms); out=$(q b -q "insert into app.w values (4999991, 'b')" 2>&1); echo "$(( $(ms) - t0 )) ms: $(echo "$out" | err1)" > "$WORK/slow1" ) &
      ( t0=$(ms); out=$(qd b -q "insert into app.w values (4999992, 'b')" 2>&1); echo "$(( $(ms) - t0 )) ms: $(echo "$out" | err1)" > "$WORK/slow2" ) &
      wait
      echo "  the same INSERT with default insert_keeper_max_retries (20), async_insert = 0: returned after $(cat "$WORK/slow1")"
      echo "  the same INSERT with every default (async_insert = 1): returned after $(cat "$WORK/slow2")"
    fi
    blocked_voter || { bad "runtime could start the voter without inspection"; return; }
    Ma up >/dev/null && qf a -q "insert into app.t values ($((5000000 + i)), 'ready')" &&
      ok "guarded startup permits an immediate INSERT" || { bad "lead restart"; return; }
  done
  echo "  5 runs: error returned to the INSERT after (ms):$fails   median $(median $fails)"
  echo "  5 runs: all tables read-only after (ms):$ros   median $(median $ros)"
  wait_healthy && ok "after the lead's containers were started again (no promote) the pair is healthy" || bad "pair not healthy after the lead returned"
  check "verify says IDENTICAL" Ma verify --wait 60
}

s05() { echo "== s05 the link is cut"
  local i n t0 t0s tro tw ts ros="" tws="" f="$WORK/acks" out
  fresh || return
  for i in 1 2 3; do
    wait_healthy || { bad "pair not healthy before run $i"; return; }
    : > "$f"; linkcut; t0=$(ms)
    writer a $((5000000 + i * 1000)) 20 "$f"
    n=$(lines "$f")
    waitq b "select sum(is_readonly) = count() from system.replicas" 1 90 >/dev/null; tro=$(( $(ms) - t0 ))
    out=$(qf b -q "insert into app.w values ($((5900000 + i)), 'b')" 2>&1)
    [ "$n" = 20 ] && echo "$out" | grep -q TABLE_IS_READ_ONLY && ok "run $i: the lead accepted 20 of 20 INSERTs while cut off; the follow was read-only $tro ms after the cut" \
      || bad "run $i: lead accepted $n of 20; follow said: $(echo "$out" | err1 160)"
    if [ $i = 1 ]; then
      Ma status >/dev/null 2>&1; [ $? = 1 ] && ok "status on the lead says DEGRADED during the cut" || bad "status on the lead during the cut"
      t0s=$(ms); Mb status >/dev/null 2>&1; [ $? = 1 ] && ok "status on the follow says DEGRADED during the cut (the command took $(( $(ms) - t0s )) ms)" || bad "status on the follow during the cut"
      echo "  follow: $(Mb status | grep -E '^(Keeper here|peer|replicated)' | tr -s ' ' | cut -c1-150 | tr '\n' ';')"
      Mb verify >/dev/null 2>&1; [ $? = 2 ] && ok "verify cannot compare while the peer is unreachable (exit 2)" || bad "verify during the cut"
    fi
    [ $(( $(ms) - t0 )) -lt 15000 ] && sleep $(( (15000 - ($(ms) - t0)) / 1000 + 1 ))
    linkheal; t0=$(ms)
    tw=$(waitq b "select sum(is_readonly) from system.replicas" 0 120); synced 120; ts=$(( $(ms) - t0 ))
    [ "$(have b "$f")" = 20 ] && ok "run $i: link back: the follow writable again after $tw ms, caught up (20 rows) after $ts ms" || bad "run $i: follow has $(have b "$f") of 20 after the link came back"
    ros="$ros $tro"; tws="$tws $tw"
  done
  echo "  3 runs: follow read-only after the cut (ms):$ros   median $(median $ros)"
  echo "  3 runs: follow writable again after the link came back (ms):$tws   median $(median $tws)"
  check "verify says IDENTICAL" Ma verify --wait 30
}

# For this isolated test rig only. Check the two processes through the
# runtime, independently of the broken database connection.
recover_b() {
  local plan code
  stopped_a "$@" || { echo "cannot confirm both A processes stopped"; return 1; }
  plan=$(Mb promote --plan) || return 1
  code=$(echo "$plan" | sed -n 's/^Confirmation code: //p')
  stopped_a "$@" || { echo "A changed during review"; return 1; }
  [ -n "$code" ] && Mb promote --confirm "$code" --peer-fenced "test-$RIG" --accept-data-loss
}

PROMOTE_MS=; KEEPER_S=; REJOIN_MS=
failover() { # s06 to s09 in one pass
  local got killed=1 rep=$1 f="$WORK/acks" pids="" p n m out rc t0 tp tk stuck det c dup t
  fresh || return
  block a app.t 1 1000 x; synced 30
  rm -f "$f" "$f".?; for p in 1 2 3 4; do : > "$f.$p"; writer a $((6000000 + rep * 100000 + p * 10000)) 5000 "$f.$p" & pids="$pids $!"; done
  sleep 5; kill_node a || killed=0
  kill $pids 2>/dev/null; wait $pids 2>/dev/null
  [ "$killed" = 1 ] || { bad "run $rep: failed to stop A"; return 1; }
  for p in 1 2 3 4; do
    [ -s "$f.$p" ] || { bad "run $rep: no acknowledgements from writer $p"; return 1; }
  done
  cat "$f".? > "$f" || { bad "run $rep: cannot collect acknowledgements"; return 1; }
  n=$(lines "$f")
  waitq b "select sum(is_readonly) = count() from system.replicas" 1 90 >/dev/null
  t0=$(ms); out=$(recover_b 2>&1); rc=$?; tp=$(( $(ms) - t0 ))
  tk=$(echo "$out" | sed -n 's/.*Keeper recovered in \([0-9.]*\) s.*/\1/p')
  [ $rc = 0 ] && ok "run $rep s06: promote on the follow: exit 0 after $tp ms (Keeper force-recovered in $tk s)" || { bad "run $rep: promote failed: $(echo "$out" | tail -3 | tr '\n' ' ')"; return; }
  PROMOTE_MS="$PROMOTE_MS $tp"; KEEPER_S="$KEEPER_S $tk"
  got=$(have b "$f") || { bad "run $rep: could not verify acknowledged writes"; return 1; }
  m=$(( n - got )); stuck=$(echo "$out" | sed -n 's/^\([0-9]*\) part(s) are recorded.*/\1/p')
  echo "  run $rep s06: 4 clients sent single-row INSERTs to the lead for 5 s; $n were acknowledged before the kill. On the promoted node $m of them are missing; ${stuck:-0} part(s) are recorded in Keeper but were never fetched"
  qf b -q "insert into app.w values ($((6900000 + rep)), 'new-lead')" && ok "run $rep s06: the promoted node accepts INSERTs" || bad "run $rep: promoted node refuses INSERTs"
  block b app.t 1 1000 x
  [ "$(q b -q 'select count() from app.t')" = 1000 ] && ok "run $rep s07: a block the old lead had stored, sent again to the promoted node, is still deduplicated" || bad "run $rep s07: dedup lost, $(q b -q 'select count() from app.t') rows"
  blocked_voter || { bad "run $rep s08: stale voter could restart"; return; }
  out=$(Ma up 2>&1); rc=$?
  if [ "$rc" = 1 ] && ! running ${RIG}-a-keeper && running ${RIG}-b-keeper &&
    waitq a "select sum(is_readonly) = count() from system.replicas" 1 60 >/dev/null &&
    ! qf a -q "insert into app.w values ($((6950000 + rep)), 'stale')" >/dev/null 2>&1; then
    ok "run $rep s08: runtime and guarded restart refused, old lead cannot insert"
  else bad "run $rep s08: old lead is unsafe: $out"; return; fi
  t0=$(ms); out=$(Ma rejoin --yes --wait "$REJOIN_WAIT" 2>&1); rc=$?; t=$(( $(ms) - t0 )); REJOIN_MS="$REJOIN_MS $t"
  [ $rc = 0 ] && ok "run $rep s08: rejoin on the old lead: exit 0 after $t ms" || { bad "run $rep s08: rejoin exit $rc: $(echo "$out" | tail -4 | tr '\n' ' ' | cut -c1-300)"; keeper_says b; }
  echo "$out" | grep -E 'Keeper joined|force_restore' | sed 's/^ */         /'
  det=$(q a -q "select count() from system.detached_parts where database = 'app'")
  got=$(have b "$f") || { bad "run $rep: could not verify acknowledged writes"; return 1; }
  m=$(( n - got ))
  echo "  run $rep s08: after the rejoin $m of the $n acknowledged rows are missing on the promoted node; the old lead set $det part(s) aside"
  Ma verify --wait 60 >/dev/null 2>&1 && ok "run $rep s08: verify says IDENTICAL after the rejoin" || bad "run $rep s08: verify after rejoin: $(Ma verify | tail -2 | tr '\n' ' ')"
  [ "$(role_of a)/$(role_of b)" = follow/lead ] && ok "run $rep s08: roles are now follow (old lead) and lead" || bad "roles: $(role_of a)/$(role_of b)"
  if [ "$det" != 0 ]; then
    Ma salvage > "$WORK/salvage.out" 2>&1; grep ' row(s) in ' "$WORK/salvage.out" | sed 's/^ */         /'
    Ma salvage --apply >/dev/null 2>&1 && ok "run $rep s09: salvage --apply: exit 0" || bad "run $rep s09: salvage --apply failed: $(Ma salvage --apply 2>&1 | tail -2 | tr '\n' ' ' | cut -c1-300)"
    synced 60
    Ma salvage >/dev/null 2>&1 && ok "run $rep s09: a second salvage finds nothing left to insert" || bad "run $rep s09: salvage still reports missing rows"
  fi
  got=$(have b "$f") || { bad "run $rep: could not verify acknowledged writes"; return 1; }
  m=$(( n - got )); dup=$(q b -q "select count() - uniqExact(id) from app.w"); c=$(q b -q "select count() from app.w where id = $((6950000 + rep))")
  [ "$m" = 0 ] && [ "$dup" = 0 ] && [ "$c" = 0 ] && ok "run $rep s09: all $n acknowledged rows on B, no duplicate ids, no write from the stale lead" \
    || bad "run $rep s09: $m acknowledged rows missing, $dup duplicate ids, stale row $c time(s) (wanted 0)"
  check "run $rep: verify says IDENTICAL" Ma verify --wait 60
  check "run $rep: status says HEALTHY" Mb status
}
s06() { echo "== s06-s09 the lead is killed under load; promote; old lead returns; rejoin; salvage (3 runs)"
  PROMOTE_MS=; KEEPER_S=; REJOIN_MS=
  failover 1; failover 2; failover 3
  echo "  3 runs: promote, command start to exit 0 (ms):$PROMOTE_MS   median $(median $PROMOTE_MS)"
  echo "  3 runs: of which Keeper force recovery (s):$KEEPER_S"
  echo "  3 runs: rejoin, command start to exit (ms):$REJOIN_MS   median $(median $REJOIN_MS)"
}

splitbrain() { # splitbrain merge|nomerge
  local how=$1 out rc det c dup
  fresh || return
  q a -q "insert into app.w select number + 1, 'pre' from numbers(50)"; synced 30
  # extra.n: rows that differ but hold a NULL. extra.ev: a partition an administrator took out before the split.
  q a -q "create database extra on cluster duet" >/dev/null &&
    q a -q "create table extra.n on cluster duet (id UInt64, note Nullable(String)) engine = ReplicatedMergeTree order by id" >/dev/null &&
    q a -q "create table extra.ev on cluster duet (day Date, id UInt64) engine = ReplicatedMergeTree partition by toYYYYMM(day) order by id" >/dev/null &&
    q a -q "insert into extra.n values (1, 'both')" && q a -q "insert into extra.ev values ('2025-01-01', 1), ('2026-01-01', 2)" &&
    synced 30 && q a -q "alter table extra.ev detach partition 202501" && waitq b "select count() from extra.ev" 1 30 >/dev/null ||
    { bad "fixture: extra tables"; return 1; }
  linkcut
  q a -q "insert into app.w select number + 1001, 'a' from numbers(50)"; q a -q "insert into extra.n values (2, NULL)"
  [ "$how" = merge ] && q a -q "optimize table app.w final"
  waitq b "select sum(is_readonly) = count() from system.replicas" 1 90 >/dev/null
  out=$(Mb promote --accept-data-loss 2>&1); rc=$?
  if [ "$rc" = 1 ] && [ "$(role_of b)" = follow ] && echo "$out" | grep -q -- '--peer-fenced'; then
    ok "loss acceptance alone cannot promote across a partition"
  else
    bad "unsafe or unexpected response during the cut: $(echo "$out" | tail -2)"
    return 1
  fi
  if Mb promote --accept-data-loss --force >"$WORK/force.log" 2>&1; then
    bad "legacy --force bypassed the operator decision"
    return 1
  fi
  kill_node a || { bad "failed to stop A"; return 1; }
  out=$(recover_b 2>&1); rc=$?
  [ "$rc" = 0 ] && ok "confirmed recovery after stopping both A processes" || { bad "promotion failed: $out"; return 1; }
  # Deliberately false fencing statement on disposable isolated nodes only.
  # No software check of a supplied record can prove physical isolation.
  blocked_voter || { bad "unguarded voter restart"; return 1; }
  Ma up --alone --peer-fenced "fixture-$RIG" >/dev/null || { bad "isolated test fixture"; return 1; }
  waitq a "select 1" 1 60 >/dev/null || { bad "old server restart"; return 1; }
  $CT network disconnect ${RIG}-link ${RIG}-b-keeper >/dev/null 2>&1   # promote made a new Keeper container; on the rig that put it back on the link
  q b -q "insert into app.w select number + 2001, 'b' from numbers(50)"; q b -q "insert into extra.n values (3, NULL)"
  [ "$(q a -q "select count() from app.w where src = 'a'")/$(q b -q "select count() from app.w where src = 'b'")" = 50/50 ] && ok "the false fencing statement produced two leaders with 50 rows the other does not have" || bad "split brain writes"
  linkheal; sleep 15
  running ${RIG}-a-keeper && running ${RIG}-b-keeper && running ${RIG}-a && running ${RIG}-b && ok "15 s after the link came back all four containers still run (the Keepers use different Raft ports and never talk)" || bad "a container stopped after the link came back"
  out=$(Ma status 2>&1); rc=$?; [ $rc = 1 ] && echo "$out" | grep -q 'BOTH NODES SAY LEAD' && ok "status on the old lead says BOTH NODES SAY LEAD (exit 1)" || bad "status on the old lead (exit $rc): $(echo "$out" | tr '\n' ' ' | cut -c1-900)"
  out=$(Mb status 2>&1); rc=$?; [ $rc = 1 ] && echo "$out" | grep -q 'BOTH NODES SAY LEAD' && ok "status on the promoted node says the same" || bad "status on the promoted node (exit $rc): $(echo "$out" | tr '\n' ' ' | cut -c1-900)"
  local degraded check_rc
  degraded=$(Ma check --json); check_rc=$?
  if [ "$check_rc" = 1 ] && echo "$degraded" | python3 -c '
import json, sys
r = json.load(sys.stdin)
sys.exit(0 if not r["healthy"] and "split_brain" in r["reasons"] else 1)'; then
    ok "check reports split_brain"
  else bad "expected split_brain: $degraded (rc=$check_rc)"; fi
  Ma verify >/dev/null 2>&1; rc=$?; [ $rc != 0 ] && ok "verify does not call the two sides identical (exit $rc)" || bad "verify during split brain said identical"
  echo "  $(Ma verify 2>&1 | tail -2 | tr '\n' ' ' | cut -c1-200)"
  local n
  for n in a b; do
    out=$(Mn $n verify --database extra 2>&1); rc=$?
    [ $rc = 1 ] && echo "$out" | grep -q 'extra.n .*same count, different content' && ok "verify on $n: rows that hold a NULL and differ are different content" || bad "verify on $n with NULLs: exit $rc: $out"
  done
  Mb rejoin --yes >/dev/null 2>&1; [ $? = 1 ] && ok "rejoin on the node with the higher epoch refuses" || bad "rejoin on the promoted node did not refuse"
  out=$(Ma rejoin --yes --wait "$REJOIN_WAIT" 2>&1); rc=$?; [ $rc = 0 ] && ok "rejoin on the old lead: exit 0" || { bad "rejoin: $(echo "$out" | tail -3 | tr '\n' ' ' | cut -c1-300)"; keeper_says b; return; }
  det=$(q a -q "select count() from system.detached_parts where database = 'app'")
  echo "  after the rejoin: rows by origin $(show "select src, count() from app.w group by src order by src"); the old lead set $det part(s) aside"
  [ "$(q a -q "select count() from app.w where src = 'a'")" = 0 ] && ok "the 50 rows written on the old lead during the split are in no table now (they are in detached parts)" || bad "old lead rows still in the table"
  Ma verify --wait 60 >/dev/null 2>&1 && ok "verify says IDENTICAL after the rejoin" || bad "verify after rejoin"
  Ma salvage > "$WORK/salvage.out" 2>&1; rc=$?; grep ' row(s) in ' "$WORK/salvage.out" | sed 's/^ */  /'
  [ $rc = 1 ] && grep -q ' 50 of them are not in the table now' "$WORK/salvage.out" && ok "salvage counts 50 rows the pair does not have (exit 1, nothing changed)" || bad "salvage: exit $rc: $(tail -2 "$WORK/salvage.out" | tr '\n' ' ' | cut -c1-250)"
  grep -q 'extra.ev .* 202501_0_0_0 .* skipped' "$WORK/salvage.out" && ok "salvage lists the partition detached by hand as skipped" || bad "salvage did not skip the detached partition: $(tr '\n' ' ' < "$WORK/salvage.out" | cut -c1-600)"
  Ma salvage --apply >/dev/null 2>&1; rc=$?; synced 60
  [ "$(show 'select count() from extra.ev')/$(show 'select count(), countIf(note is null) from extra.n')" = "A=[1] B=[1]/A=[3/2] B=[3/2]" ] && ok "after salvage --apply the detached partition stayed out, both rows with a NULL are on both nodes" || bad "extra after salvage: $(show 'select * from extra.ev') $(show 'select * from extra.n')"
  Ma salvage --include-detached > "$WORK/salvage.out" 2>&1; n=$?
  # rejoin sets the empty part that DETACH left behind aside too, so there can be more than one
  [ $n = 1 ] && grep -q 'extra.ev: 1 row(s) in [0-9]* detached part(s); 1 of them are not in the table now' "$WORK/salvage.out" && ok "salvage --include-detached reads it when asked" || bad "salvage --include-detached: exit $n: $(tail -3 "$WORK/salvage.out" | tr '\n' ' ' | cut -c1-300)"
  c=$(q b -q "select count() from app.w"); dup=$(q b -q "select count() - uniqExact(id) from app.w")
  echo "  after salvage --apply (exit $rc): rows by origin $(show "select src, count() from app.w group by src order by src")"
  [ "$c" = 150 ] && [ "$dup" = 0 ] && ok "salvage --apply brought the 50 rows back on both nodes: 150 rows, 0 duplicate ids" || bad "after salvage: $c rows, $dup duplicate ids"
  check "verify says IDENTICAL" Ma verify --wait 60
}
s10() { echo "== s10 split brain: block unconfirmed promotion, then simulate a false fencing statement on an isolated pair"
  echo "-- the old lead only inserts during the split"; splitbrain nomerge
  echo "-- the old lead also merges its parts during the split (OPTIMIZE FINAL): its new rows end up in one part with rows the pair already has"; splitbrain merge
}

s11() { echo "== s11 the follow is away while the lead writes and merges"
  local i t0 t
  fresh || return
  kill_node b
  for i in $(seq 1 20); do q a -q "insert into app.t select number + $((i * 100000)), 'r$i' from numbers(50000)"; done
  q a -q "optimize table app.t final"
  echo "  on the lead while the follow was away: 20 INSERTs of 50000 rows, then OPTIMIZE FINAL; active parts now $(q a -q "select count() from system.parts where database = 'app' and table = 't' and active")"
  start_follow; t0=$(ms)
  t=$(waitq b "select count() from app.t" 1000000 180) && synced 120 && ok "the follow had all 1000000 rows $t ms after its containers were started; queues empty after $(( $(ms) - t0 )) ms" || bad "the follow did not catch up: $(show 'select count() from app.t')"
  q b -q "system flush logs" 2>/dev/null
  echo "  parts the follow handled for app.t: $(q b -q "select concat(toString(countIf(event_type = 'DownloadPart')), ' fetched, ', toString(countIf(event_type = 'MergeParts')), ' merged locally') from system.part_log where database = 'app' and table = 't' and event_time > now() - 300" 2>&1 | cut -c1-120)"
  check "verify says IDENTICAL" Ma verify --wait 60
  echo "  $(Ma verify)"
}

# with_view [CLUSTER]: a counter that a materialized view fills from app.w, and a user, here or ON CLUSTER
with_view() {
  local where=${1:-}
  q a -q "create table app.n $where (k UInt8, n UInt64) engine = ReplicatedSummingMergeTree order by k" >/dev/null &&
    q a -q "create materialized view app.n_mv $where to app.n as select 1 as k, count() as n from app.w group by k" >/dev/null &&
    q a -q "create user app_reader $where" >/dev/null
}
# view_missing OUTPUT WHAT: B's join named the view and the user, `verify` fails, and the operator creates the view on B
view_missing() {
  local out rc id
  echo "$1" | sed -n '/Not copied/,$p' | sed 's/^/         /'
  echo "$1" | grep -Eq 'app\.n_mv +MaterializedView exists only on the peer' && echo "$1" | grep -Eq 'app_reader +user exists only on the peer' &&
    ok "$2 names the view and the user it did not copy" || bad "$2 does not name the missing view and user"
  out=$(Ma verify --wait 30 2>&1); rc=$?
  [ $rc = 1 ] && echo "$out" | grep -q '1 materialized view(s) on one node only' && ok "verify fails while B lacks the view" || bad "verify without the view on B: exit $rc: $(echo "$out" | tail -2)"
  q a -q "show create table app.n_mv format TSVRaw" >"$WORK/view.sql" && qin b --multiquery <"$WORK/view.sql" || { bad "create the view on B"; return 1; }
  for id in a b; do q $id -q "insert into app.w select number + 100, '$id' from numbers(10)"; done
  synced 60
  out=$(Mb verify --wait 30 2>&1); rc=$?
  [ "$rc" = 0 ] && [[ ${out##*$'\n'} == 'IDENTICAL: '* ]] &&
    grep -Eq 'app_reader +user exists only on the peer' <<<"$out" &&
    ok "with the view on B verify says IDENTICAL and still lists the user" ||
    bad "verify with the view on B: exit $rc: $(tail -2 <<<"$out")"
  id=$(q a -q "select count() from app.w"); echo "  rows in app.w: $id, sum in the view's table: $(show 'select sum(n) from app.n')"
  [ "$(show 'select sum(n) from app.n')" = "A=[$id] B=[$id]" ] && ok "INSERTs on both nodes reached the view's table" || bad "the view's table misses rows"
  # Views that one node may have for itself: a refreshable one, one on a table only A has, one on a system table.
  qin a --multiquery >/dev/null <<'SQL' || { bad "create the views that only A has"; return 1; }
create materialized view app.each_hour refresh every 1 hour append to app.n as with 9 as g select g as k, count() as n from app.w;
create table app.intake (k UInt8, n UInt64) engine = Null;
create materialized view app.intake_mv to app.n as select k, n from app.intake;
create materialized view app.log_mv to app.n as select 8 as k, count() as n from system.query_log group by k;
SQL
  synced 60
  out=$(Mb verify --wait 30 2>&1); rc=$?
  [ $rc = 0 ] && echo "$out" | grep -Eq 'app\.each_hour +refreshable Mat' && echo "$out" | grep -Eq 'app\.intake_mv +local-source Mat' &&
    echo "$out" | grep -Eq 'app\.log_mv +local-source Mat' && ok "a refreshable view and views on tables of A alone are listed without a failure" || bad "views for one node: exit $rc: $(echo "$out" | tail -9)"
  q b -q "create table app.intake (k UInt8, n UInt64) engine = Null"
  Mb verify >"$WORK/verify.out" 2>&1; rc=$?
  [ $rc = 1 ] && grep -Eq 'app\.intake_mv +MaterializedView exists' "$WORK/verify.out" && ok "verify fails once B takes INSERTs for a view it lacks" || bad "the source of a view on both nodes: exit $rc: $(tail -9 "$WORK/verify.out")"
  q b -q "drop table app.intake"
}

s12() { echo "== s12 the follow loses its disks and comes back empty"
  local t0 out rc
  fresh || return
  q a -q "insert into app.t select number, toString(number) from numbers(2000000)"; synced 60
  with_view "on cluster duet" && q a -q "insert into app.w values (1, 'a')" && synced 30 || { bad "create the view and the user"; return; }
  out=$(Ma verify --wait 30 2>&1); rc=$?
  [ "$rc" = 0 ] && [[ ${out##*$'\n'} == 'IDENTICAL: '* ]] &&
    ok "verify says IDENTICAL while both nodes have the view and the user" ||
    bad "verify before disk loss: exit $rc: $(tail -2 <<<"$out")"
  Mb down >/dev/null; $CT volume rm ${RIG}-b-data ${RIG}-b-keeper-data >/dev/null 2>&1
  out=$(Mb rejoin --wipe 2>&1); rc=$?
  if [ "$rc" = 1 ] && echo "$out" | grep -q -- '--yes' && ! $CT container inspect "$RIG-b" >/dev/null 2>&1; then
    ok "rejoin --wipe preview leaves the stopped server alone"
  else
    bad "preview did not preserve stopped state: $out"
    return 1
  fi
  t0=$(ms); out=$(Mb rejoin --yes --wipe --new-volume "$RIG-b-reseed" --wait "$REJOIN_WAIT" 2>&1); rc=$?
  [ $rc = 0 ] && ok "rejoin --wipe on the empty follow: exit 0 after $(( $(ms) - t0 )) ms" || bad "rejoin --wipe exit $rc: $(echo "$out" | tail -4 | tr '\n' ' ' | cut -c1-400)"
  echo "$out" | grep -E 'Keeper joined' | sed 's/^ */         /'
  if $CT volume inspect "$RIG-b-data" "$RIG-b-reseed" >/dev/null 2>&1; then
    ok "rebuilding created a separate server volume and kept its predecessor"
  else
    bad "missing retained or new volume"
  fi
  [ "$(q b -q 'select count() from app.t')" = 2000000 ] && ok "the follow has all 2000000 rows again ($(q b -q "select formatReadableSize(sum(bytes_on_disk)) from system.parts where database = 'app' and active"))" || bad "rows on the follow: $(q b -q 'select count() from app.t' 2>&1 | tail -1)"
  # Keep the rejoin report for view_missing. HEALTHY describes replication, not the view or the user.
  local status_text
  status_text=$(Mb status 2>&1); rc=$?
  [ "$rc" = 0 ] && [ "${status_text##*$'\n'}" = HEALTHY ] &&
    ok "status says HEALTHY" || bad "status after rejoin: exit $rc: $(tail -2 <<<"$status_text")"
  view_missing "$out" "rejoin --wipe"
}

s14() { echo "== s14 planned change of roles: down on the lead, promote on the follow, rejoin"
  local t0 t1 out rc
  fresh || return
  q a -q "insert into app.t select number, 'x' from numbers(100000)"; synced 30
  out=$(Mb promote --accept-data-loss 2>&1); [ $? = 1 ] && echo "$out" | grep -q 'still answers' && ok "promote refuses while the lead answers (no --force)" || bad "promote with a live lead: $(echo "$out" | tail -2 | tr '\n' ' ')"
  t0=$(ms); Ma down >/dev/null || { bad "stop the lead"; return; }; t1=$(ms)
  Mb down > /dev/null || { bad "handoff shutdown"; return; }
  out=$(Mb up --inspect-follow 2>&1); rc=$?
  [ "$rc" = 0 ] && [ "$(role_of b)" = follow ] && ok "a stopped follow starts for inspection with unchanged role" || { bad "inspection failed: $(echo "$out" | tail -3 | tr '\n' ' ')"; return; }
  out=$(recover_b removed 2>&1); rc=$?
  [ $rc = 0 ] && ok "down on the lead took $(( t1 - t0 )) ms, inspection and promotion $(( $(ms) - t1 )) ms: write outage in this drill $(( $(ms) - t0 )) ms" || { bad "promote: $(echo "$out" | tail -2 | tr '\n' ' ')"; return; }
  [ "$(q b -q 'select count() from app.t')" = 100000 ] && ok "the new lead has all 100000 rows" || bad "rows on the new lead"
  t0=$(ms); out=$(Ma rejoin --yes --wait "$REJOIN_WAIT" 2>&1); rc=$?
  [ $rc = 0 ] && ok "rejoin on the old lead: exit 0 after $(( $(ms) - t0 )) ms" || { bad "rejoin: $(echo "$out" | tail -3 | tr '\n' ' ' | cut -c1-300)"; keeper_says b; }
  [ "$(q a -q "select count() from system.detached_parts where database = 'app'")" = 0 ] && ok "nothing was set aside on the old lead (it had been stopped cleanly)" || note "detached parts on the old lead: $(q a -q "select count() from system.detached_parts where database = 'app'")"
  if find "$WORK/conf-a" -type f -path '*/keeper-backup-before-rejoin-*/*' | grep -q .; then
    ok "rejoin kept a Keeper backup even after down removed the container"
  else bad "missing Keeper backup after planned role change"; fi
  [ "$(role_of a)/$(role_of b)/$(epoch_of a)/$(epoch_of b)" = follow/lead/2/2 ] && ok "roles are swapped, both at epoch 2" || bad "state: $(role_of a)/$(role_of b)/$(epoch_of a)/$(epoch_of b)"
  check "status says HEALTHY on the new lead" Mb status
  check "verify says IDENTICAL" Ma verify --wait 60
}

s15() { echo "== s15 a superseded lead is started again; strict boot"
  local t out rc
  fresh || return
  kill_node a; waitq b "select sum(is_readonly) = count() from system.replicas" 1 90 >/dev/null
  recover_b >/dev/null || { bad "promote"; return; }
  blocked_voter && ok "a plain runtime start cannot revive the old voter" || { bad "old voter restarted"; return; }
  out=$(Ma up 2>&1); rc=$?
  [ $rc = 1 ] && echo "$out" | grep -q 'This node believes' && ! running ${RIG}-a-keeper &&
    ok "up on the old lead sees the peer's higher epoch and refuses" || { bad "old lead: $out"; return; }
  if qf a -q "insert into app.w values (7000001, 'stale')" >/dev/null 2>&1; then bad "stale write"; return; fi
  waitq a "select sum(is_readonly) = count() from system.replicas" 1 90 >/dev/null && ok "the old lead's tables are read-only afterwards" || bad "old lead still writable after up"
  Ma guard >/dev/null 2>&1; [ $? = 1 ] && ok "guard exits 1 on the superseded lead" || bad "guard"
  Mb guard >/dev/null 2>&1; [ $? = 1 ] && ok "guard also blocks a restart with a conflicting older lead" || bad "guard on the promoted node"
  out=$(Ma rejoin --yes --wait "$REJOIN_WAIT" 2>&1) && ok "rejoin on the old lead" || {
    bad "rejoin: $(echo "$out" | tail -3 | tr '\n' ' ' | cut -c1-300)"; keeper_says b; return;
  }
  Ma salvage --apply >/dev/null 2>&1; synced 60
  [ "$(show 'select count() from app.w where id = 7000001')" = "A=[0] B=[0]" ] && ok "neither node accepted the stale write" || bad "stale write appeared"
  check "verify says IDENTICAL" Ma verify --wait 60
  # strict boot: b leads now, a follows
  kill_node a; Mb down >/dev/null
  out=$(Mb up 2>&1); rc=$?
  [ $rc = 1 ] && echo "$out" | grep -q 'NOT started' && ok "default up on a lead whose peer does not answer leaves Keeper down (exit 1)" || bad "strict boot: exit $rc: $(echo "$out" | tail -2 | tr '\n' ' ')"
  if Mb up --alone >"$WORK/alone.out" 2>&1; then bad "unattested isolated start"; return 1; fi
  Mb up --alone --peer-fenced "test-$RIG" >/dev/null 2>&1 && t=$(accepts b 7000002 60) && ok "confirmed up --alone starts Keeper; the lead accepted an INSERT $t ms after the command returned" || bad "strict boot --alone"
}

s22() { echo "== s22 a promotion that stops half way is resumed"
  local plan code out rc before
  fresh || return
  q a -q "insert into app.w select number + 1, 'pre' from numbers(50)"; synced 30
  kill_node a; waitq b "select sum(is_readonly) = count() from system.replicas" 1 90 >/dev/null
  stopped_a || { bad "A is not stopped"; return 1; }
  plan=$(Mb promote --plan) || { bad "plan"; return 1; }
  code=$(echo "$plan" | sed -n 's/^Confirmation code: //p')
  # --wait 0 looks once, right after Keeper was started: the wait fails with the new role already on disk
  out=$(Mb promote --confirm "$code" --peer-fenced "test-$RIG" --accept-data-loss --wait 0 2>&1); rc=$?
  [ $rc = 1 ] && [ "$(role_of b)/$(epoch_of b)" = lead/2 ] && echo "$out" | grep -q -- 'promote --resume --peer-fenced' && ok "a wait that ends too early: exit 1, state says lead at epoch 2, the next command is printed" || { bad "interrupted promote: exit $rc: $out"; return 1; }
  before=$($CT inspect -f '{{.Id}}' "$RIG-b-keeper")
  out=$(Mb up 2>&1); rc=$?
  [ $rc = 1 ] && [ "$($CT inspect -f '{{.Id}}' "$RIG-b-keeper")" = "$before" ] && running "$RIG-b-keeper" && ok "up refuses and leaves the recovering Keeper running" || bad "up: exit $rc: $out"
  if Mb promote --resume >/dev/null 2>&1; then bad "resumed without a fence record"; return 1; fi
  kill_node b || { bad "cannot stop B"; return 1; }
  out=$(Mb promote --resume --peer-fenced "test-$RIG" 2>&1); rc=$?
  [ $rc = 0 ] && ok "promote --resume after both containers were killed: exit 0" || { bad "resume: exit $rc: $(echo "$out" | tail -4 | tr '\n' ' ')"; return 1; }
  qf b -q "insert into app.w values (2001, 'b')" && [ "$(q b -q 'select count() from app.w')/$(epoch_of b)" = 51/2 ] && ok "the node takes writes at epoch 2 and has all 50 rows from before" || bad "rows or epoch after resume"
  out=$(Mb promote --resume --peer-fenced "test-$RIG" 2>&1); rc=$?
  [ $rc = 1 ] && echo "$out" | grep -q 'no unfinished promotion' && ok "a second --resume has nothing to do (exit 1)" || bad "second resume: exit $rc: $out"
  out=$(Ma rejoin --yes --wait "$REJOIN_WAIT" 2>&1); rc=$?
  [ $rc = 0 ] && ok "rejoin on the old lead: exit 0" || { bad "rejoin: $(echo "$out" | tail -3 | tr '\n' ' ' | cut -c1-300)"; return 1; }
  check "verify says IDENTICAL" Ma verify --wait 60
}

s20() { echo "== s20 the old lead returns long after the promote"
  local late=${CLICKDUET_TEST_LATE:-150} t0 t1 out rc
  fresh || return
  q a -q "insert into app.w select number + 1, 'pre' from numbers(50)"; synced 30
  kill_node a
  waitq b "select sum(is_readonly) = count() from system.replicas" 1 90 >/dev/null
  out=$(recover_b 2>&1) || { bad "promote: $(echo "$out" | tail -2 | tr '\n' ' ')"; return; }
  t0=$(ms)
  q b -q "insert into app.w select number + 2001, 'b' from numbers(50)"
  echo "  the old lead stays away for $late s. With Keeper's default of 20 tries the promoted Keeper stops offering it its place after about 80 s."
  sleep "$late"
  echo "  the promoted Keeper's last line about it, $(( ($(ms) - t0) / 1000 )) s after the promote:"; keeper_says b 1
  blocked_voter || { bad "old voter could restart"; return; }
  Ma up >/dev/null 2>&1; rc=$?
  [ "$rc" = 1 ] && waitq a "select 1" 1 120 >/dev/null && ! running ${RIG}-a-keeper ||
    { bad "old lead did not stay isolated"; return; }
  t1=$(ms); out=$(Ma rejoin --yes --wait "$REJOIN_WAIT" 2>&1); rc=$?
  [ $rc = 0 ] && ok "rejoin on the old lead $(( (t1 - t0) / 1000 )) s after the promote: exit 0 after $(( $(ms) - t1 )) ms" || { bad "rejoin $(( (t1 - t0) / 1000 )) s after the promote: $(echo "$out" | tail -4 | tr '\n' ' ' | cut -c1-400)"; keeper_says b; return; }
  echo "$out" | grep -E 'Keeper joined' | sed 's/^ */         /'
  [ "$(q a -q "select count() from app.w")" = 100 ] && ok "the old lead has the 50 rows that were written while it was away" || bad "rows on the old lead: $(q a -q "select count() from app.w") of 100"
  check "verify says IDENTICAL" Ma verify --wait 60
}
s23() { echo "== s23 a part that only the old lead has: rejoin --wipe refuses, rejoin delivers it"
  local t0 out rc held times
  fresh || return
  q a -q "insert into app.w select number + 1, 'both' from numbers(100)"; synced 30
  q b -q "system stop fetches app.w"
  q a -q "insert into app.w select number + 1001, 'late' from numbers(50)"
  waitq b "select count() from system.replication_queue where table = 'w' and type = 'GET_PART'" 1 30 >/dev/null || { bad "the follow does not know the part"; return; }
  kill_node a; q b -q "system start fetches app.w"
  waitq b "select sum(is_readonly) = count() from system.replicas" 1 90 >/dev/null
  out=$(recover_b 2>&1) || { bad "promote: $(echo "$out" | tail -2 | tr '\n' ' ')"; return; }
  # Until the old lead's session has ended, and long enough for the pauses between attempts to grow
  sleep 60
  echo "  60 s after the promote the new lead has $(q b -q "select count() from app.w") of 150 rows, $(q b -q "select max(absolute_delay) from system.replicas where table = 'w'") s behind"
  blocked_voter || { bad "old voter could restart"; return; }
  Ma up >/dev/null 2>&1; waitq a "select 1" 1 120 >/dev/null || { bad "the old lead's server does not answer"; return; }
  out=$(Ma rejoin --wipe 2>&1); rc=$?
  [ $rc = 1 ] && echo "$out" | grep -q 'still waits for 1 part(s) (app.w: 1)' && ok "the preview of rejoin --wipe names the part" || bad "preview: exit $rc: $out"
  out=$(Ma rejoin --wipe --yes --new-volume "$RIG-b-reseed" 2>&1); rc=$?
  held=$(q a -q "select count() from app.w")
  [ $rc = 1 ] && echo "$out" | grep -q -- '--accept-data-loss' && [ "$held" = 150 ] && ! $CT volume inspect "$RIG-b-reseed" >/dev/null 2>&1 &&
    ok "rejoin --wipe --yes refuses and changes nothing" || bad "rejoin --wipe --yes: exit $rc, $held rows here: $(echo "$out" | tail -3 | tr '\n' ' ' | cut -c1-400)"
  t0=$(ms); out=$(Ma rejoin --yes --wait "$REJOIN_WAIT" 2>&1); rc=$?
  [ $rc = 0 ] && ok "rejoin on the old lead: exit 0 after $(( $(ms) - t0 )) ms" || { bad "rejoin: $(echo "$out" | tail -4 | tr '\n' ' ' | cut -c1-400)"; keeper_says b; return; }
  times=$(echo "$out" | sed -n 's/^ *Keeper joined after \([0-9.]*\) s\. Replicas active and queues empty after \([0-9.]*\) s.*/\1 \2/p')
  echo "  Keeper joined after ${times% *} s, both replicas complete after ${times#* } s"
  awk -v t="$times" 'BEGIN { split(t, v, " "); exit !(v[2] > 0 && v[2] - v[1] < 20) }' && ok "the part arrived within 20 s after Keeper had joined" || bad "the part took too long: $times"
  [ "$(q a -q "select count() from app.w")/$(q b -q "select count() from app.w")" = 150/150 ] && ok "both nodes have all 150 rows" || bad "rows: $(q a -q "select count() from app.w") and $(q b -q "select count() from app.w") of 150"
  check "verify says IDENTICAL" Ma verify --wait 60
}

s24() { echo "== s24 a follow that joins a lead with a view; another image"
  local out rc second n
  fresh || return
  # The networks and the secret stay. The pair starts again from nothing, and the lead has the objects first.
  Mb down >/dev/null; Ma down >/dev/null
  $CT volume rm "$RIG-a-data" "$RIG-a-keeper-data" "$RIG-b-data" "$RIG-b-keeper-data" >/dev/null || { bad "empty volumes"; return; }
  mv "$WORK/conf-a" "$WORK/old-conf-a" && mv "$WORK/conf-b" "$WORK/old-conf-b" || { bad "set the first pair aside"; return; }
  node_up a --role lead >/dev/null || { bad "a new lead"; return; }
  q a -q "create database app" && q a -q "create table app.w (id UInt64, src String) engine = ReplicatedMergeTree order by id" &&
    with_view && q a -q "insert into app.w values (1, 'a')" || { bad "a lead with a view"; return; }
  out=$(node_up b --role follow 2>&1); rc=$?
  [ $rc = 0 ] || { bad "first up of the follow: $(echo "$out" | tail -2)"; return; }
  wait_healthy || { bad "the pair"; return; }
  view_missing "$out" "the first up"

  used() { $CT inspect --format '{{.Config.Image}}' "$RIG-$1" "$RIG-$1-keeper" | sort -u; }
  second=$(sandbox_image) || { bad "tag a second image"; return; }
  for n in b a; do
    out=$(Mn $n up --image "$second" 2>&1); rc=$?
    [ $rc = 1 ] && echo "$out" | grep -q -- "--set-image" && ok "up --image NEW on $n is refused: $(echo "$out" | head -1 | cut -c1-160)" || bad "up --image NEW on $n: exit $rc: $out"
    out=$(Mn $n up --image "$second" --set-image 2>&1); rc=$?
    [ $rc = 1 ] && echo "$out" | grep -q 'clickduet down' && [ "$(used $n)" = "$IMG" ] && ok "--set-image next to existing containers is refused" || bad "--set-image on $n: exit $rc: $out"
    Mn $n down >/dev/null
    out=$(Mn $n up --image "$second" --set-image 2>&1); rc=$?
    [ $rc = 0 ] && [ "$(used $n)" = "$second" ] && ok "after down both containers of $n use the new image" || bad "new image on $n: exit $rc, $(used $n): $(echo "$out" | tail -2)"
    wait_healthy && ok "HEALTHY after $n" || bad "status after $n"
  done
  check "verify says IDENTICAL" Ma verify --wait 60
}

s16() { echo "== s16 ON CLUSTER DDL while one node is down"
  local t0 out rc t
  fresh || return
  kill_node b
  t0=$(ms); out=$(q a --distributed_ddl_task_timeout 15 -q "create table app.x on cluster duet (id UInt64) engine = ReplicatedMergeTree order by id" 2>&1); rc=$?
  echo "  CREATE ... ON CLUSTER with distributed_ddl_task_timeout = 15 (default 180): exit $rc after $(( $(ms) - t0 )) ms"
  echo "         $(echo "$out" | err1 300)"
  [ "$(q a -q "select count() from system.tables where database = 'app' and name = 'x'")" = 1 ] && ok "the table exists on the node that is up although the statement reported a timeout" || bad "table missing on the lead"
  start_follow; t0=$(ms)
  t=$(waitq b "select count() from system.tables where database = 'app' and name = 'x'" 1 120) && ok "the node that was down ran the queued CREATE $t ms after its containers started" || bad "queued DDL not applied on the returned node"
}

s17() { echo "== s17 insert_quorum = 2"
  local t0 out rc count duration
  fresh || return
  q a -q "insert into app.t settings insert_quorum = 2 values (1, 'q')" && synced 10 && [ "$(q b -q 'select count() from app.t')" = 1 ] && ok "with both nodes up a quorum INSERT succeeds and the row is on both" || bad "quorum insert, healthy pair"
  kill_node b || { bad "cannot stop the follow and its Keeper"; return; }
  t0=$(ms); out=$(qf a -q "insert into app.t settings insert_quorum = 2, insert_quorum_timeout = 5000 values (2, 'q')" 2>&1); rc=$?
  duration=$(( $(ms) - t0 ))
  echo "         $(echo "$out" | err1 300)"
  count=$(quorum_readback "$rc" "$out") || { bad "expected a quorum error and a valid row count on A"; return; }
  ok "with the follow down a quorum INSERT fails (exit $rc after $duration ms)"
  echo "  the row of the failed quorum INSERT is on the lead $count time(s)"
  qf a -q "insert into app.t values (3, 'plain')" && ok "an INSERT without insert_quorum still succeeds on the lead" || bad "plain insert with the follow down"
}

s19() { echo "== s19 bundle and load (offline hosts); Quadlet unit text"
  local b="$WORK/bundle.tar" t0 out rc id0 id1 offline
  offline=$(sandbox_image) || { bad "cannot create test image tag"; return; }
  local IMG=$offline
  rig_down; mkdir -p "$WORK"; rm -f "$b" "$WORK/bad.tar" "$WORK/clickduet.from-bundle"
  t0=$(ms); out=$($M bundle --runtime "$CT" --image "$IMG" --out "$b" 2>&1); rc=$?
  [ $rc = 0 ] && ok "bundle wrote $(wc -c < "$b" | tr -d ' ') bytes in $(( $(ms) - t0 )) ms" || { bad "bundle: $out"; return; }
  echo "$out" | sed -n '1,2p' | sed "s:$WORK:WORK:" | cut -c1-200 | sed 's/^/         /'
  cp "$b" "$WORK/bad.tar"; dd if=/dev/zero of="$WORK/bad.tar" bs=1048576 seek=64 count=1 conv=notrunc 2>/dev/null
  out=$($M load --runtime "$CT" "$WORK/bad.tar" 2>&1); [ $? != 0 ] && echo "$out" | grep -q 'checksum mismatch' && ok "load refuses a bundle with 1 MiB overwritten (checksum mismatch)" || bad "load accepted a damaged bundle: $out"
  id0=$($CT image inspect --format '{{.Id}}' "$IMG")
  $CT image rm "$IMG" >/dev/null || { bad "cannot remove the test tag"; return; }
  if $CT image inspect "$IMG" >/dev/null 2>&1; then bad "test tag remains"; return; fi
  t0=$(ms); out=$($M load --runtime "$CT" "$b" --tool-out "$WORK/clickduet.from-bundle" 2>&1); rc=$?
  id1=$($CT image inspect --format '{{.Id}}' "$IMG" 2>/dev/null)
  [ $rc = 0 ] && [ "$id0" = "$id1" ] && ok "load: exit 0 after $(( $(ms) - t0 )) ms, the image id is the one that was bundled" || bad "load: exit $rc, id $id1, wanted $id0: $out"
  cmp -s "$ROOT/bin/clickduet" "$WORK/clickduet.from-bundle" && [ "$(python3 "$WORK/clickduet.from-bundle" --version)" = "$($M --version)" ] && ok "the program carried in the bundle is byte-identical and runs" || bad "bundled program differs"
  [ "$($CT run --rm --network none --entrypoint /usr/bin/clickhouse "$IMG" local -q 'select 1' 2>/dev/null)" = 1 ] && ok "a container from the loaded image runs with no network" || bad "loaded image does not run"
  rm -f "$b" "$WORK/bad.tar" "$WORK/clickduet.from-bundle"
  [ -s "$WORK/secret" ] || (umask 077; $M secret > "$WORK/secret")
  out=$($M quadlet --name ${RIG}-q --conf "$WORK/conf-q" --node-id 1 --role lead --advertise server-1 --peer server-2 --secret-file "$WORK/secret" --dry-run 2>&1)
  echo "$out" | grep -q '^ExecStartPre=.* guard ' && [ "$(echo "$out" | grep -c '^\[Container\]')" = 2 ] && ok "quadlet --dry-run prints two units, the Keeper one with the guard (text only: NOT run under systemd)" || bad "quadlet --dry-run: $(echo "$out" | head -3)"
}

T0=$(ms)
run_header "clickduet scenarios"
for scenario in "$@"; do
  started=$(ms)
  run_scenario "$scenario"
  echo "  -- $scenario took $(( ($(ms) - started) / 1000 )) s"
done
rig_down
echo "== $PASS ok, $FAIL failed, $(( ($(ms) - T0) / 1000 )) s wall time"
[ "$FAIL" = 0 ]
