# Measured scenarios

`test/scenarios.sh` starts two nodes with the real `clickduet up`, breaks
them, and prints what it measured. `test/probes/keeper-learner.sh` does the
same for two bare Keepers. This page describes each scenario and puts the
results of two complete runs next to each other. Their unedited output is in
[test/results/](../test/results/README.md):

- [`0.1.0-arm64-docker-scenarios-run1.log`](../test/results/0.1.0-arm64-docker-scenarios-run1.log),
  [`0.1.0-arm64-docker-scenarios-run2.log`](../test/results/0.1.0-arm64-docker-scenarios-run2.log)
- [`0.1.0-arm64-docker-probes-run1.log`](../test/results/0.1.0-arm64-docker-probes-run1.log),
  [`0.1.0-arm64-docker-probes-run2.log`](../test/results/0.1.0-arm64-docker-probes-run2.log)

Every number on this page is copied from those four files unless another file
is named next to it. Where a scenario repeats a measurement inside one run,
the table gives the median the script printed and the log has every value.
Times measured from outside a container include starting a client program in
it, about 80 ms each (s01 prints that cost).

## Test host

| | |
|---|---|
| Host | Darwin 25.5.0 arm64, macOS 26.5.2; bash 3.2.57(1)-release; Python 3.9.6 |
| Runtime | Docker 29.7.2 (client and engine), Docker Desktop, kernel 7.0.12-linuxkit, aarch64, 10 CPUs, 8319504384 B memory |
| Tool | clickduet 0.1.0 |
| Server | ClickHouse 26.8.61.11 on both nodes, Keeper from the same binary |
| Image | `docker.io/clickhouse/clickhouse-server:26.8`, linux/arm64, 263468124 B, id and digest `sha256:3ae7c5fd68795510bed0e6dc38d6aeb7d54e60cea1732b16fc3ad787ab5036d6` |
| Topology | Both nodes on this one machine. Each node is two containers on its own network; a third network (`cd-link`) is the wire between the "servers". Cutting the link disconnects both containers of node B from it. |
| Node options | `--low-memory`, named volumes, `--raft-bind none` (the Raft port is reached over the link network, not a published port) |
| Other load | Containers of unrelated work ran on the same engine during the runs; each log's header gives the count. Timings are therefore not best-case values. |

| | Run 1 | Run 2 |
|---|---|---|
| Scenarios started | 2026-12-10T19:32:56Z | 2026-12-10T19:59:37Z |
| Scenario checks | 133 ok, 0 failed | 132 ok, 0 failed |
| Scenarios wall time | 1387 s | 1339 s |
| Probes | 10 ok, 0 failed, 206 s | 10 ok, 0 failed, 205 s |

Run 1 was started with `CLICKDUET_TEST_OFFLINE=1`, which adds one check to
s19 (the image is removed from the local store before it is loaded back from
the bundle). Run 2 prints one more timing in s05 (how long `status` takes on
a follow without a leader); the scripts are otherwise the same.

Memory after s01, with `--low-memory` and almost no data: servers
311.9 MiB and 297.4 MiB, Keepers 198.9 MiB and 142.6 MiB (run 1;
run 2: 330.2, 326.9, 206.4 and 188.6 MiB).

## Probes (s00): two Keepers, no ClickHouse server

| | Run 1 | Run 2 |
|---|---|---|
| p1 `mntr` `zk_server_state` of the voter and of the learner | `standalone`, `standalone` | `standalone`, `standalone` |
| p2 the client program on a learner without a leader gives up after | 15148 ms | 15133 ms |
| p3 learner restarted as the only configured server, no flag | not writable within 25 s | the same |
| p4 with `--force-recovery`: writable after (3 runs; median) | 2443, 2214, 1629 ms; 2214 ms | 1997, 2457, 2500 ms; 2457 ms |
| p4 restarted without the flag: still the only voter, writable after | 2119 ms | 1665 ms |
| p5 same Raft port: promoted Keeper when the old voter returns | exits, code 133 | exits, code 133 |
| p5 other Raft port | still running, all 80 znodes | still running, all 80 znodes |
| p6 20 writes while the pre-listed learner is absent | 1436 ms (20 client starts) | 1530 ms |
| p6 emptied old voter has every znode after | 8257 ms | 8322 ms |

p2 also shows what the learner still answers alone: `ruok` says `imok`, and a
client connection is accepted and never gets its handshake
("Timeout exceeded while reading from socket ... while receiving handshake
from ZooKeeper").

That a new server id does not protect the promoted Keeper in p5 was measured
with an earlier form of the probe:
[`dev-arm64-docker-probe-newid.log`](../test/results/dev-arm64-docker-probe-newid.log).

## Scenarios

### s01 normal replication

`CREATE ... ON CLUSTER`, inserts on both nodes, one million rows in one
INSERT, `ALTER ADD COLUMN`, `ALTER DELETE` and `ALTER UPDATE` started on the
follow, a table created on one node only and then on the other.

| | Run 1 | Run 2 |
|---|---|---|
| One query through a new client (the cost included in outside timings) | median 80 ms | median 92 ms |
| A row inserted on one node is visible on the other at the first look | 82 to 88 ms after the INSERT returned | 85 to 95 ms |
| `status` canary (one INSERT with `insert_quorum = 2`, server time), from the lead | 47, 60, 57, 144, 56 ms; median 57 ms | 50, 61, 57, 60, 73 ms; median 60 ms |
| the same from the follow | 56, 47, 48, 62, 64 ms; median 56 ms | 45, 48, 60, 62, 65 ms; median 60 ms |

Every replication delay in this scenario is at or below the cost of starting
the client that looks for the row, so the true delay is not resolved here;
the canary is the better number.

A table created on one node without `ON CLUSTER` makes `verify` exit 1. The
same `CREATE` on the other node attaches it to the same path in Keeper, and
rows replicate.

### s13 insert deduplication

| Sent twice | Stored |
|---|---|
| The same 1000-row block (rows carried by the INSERT) to one replica | once |
| The same block to the other replica | once |
| `INSERT ... SELECT` without `ORDER BY` | twice (200 rows for 100) |
| `INSERT ... SELECT ... ORDER BY ALL` | once |
| A block resent after 8 other blocks, window set to 5 | twice |
| One-row `INSERT ... VALUES`, all defaults (`async_insert = 1`) | once |
| One-row `INSERT ... VALUES`, `async_insert = 0` | once |

Same in both runs. 26.8 reports `deduplicate_insert = enable` and
`deduplicate_insert_select = enable_when_possible`: an `INSERT ... SELECT` is
deduplicated only when the `SELECT` is stable. The default window is 10000
blocks or 3600 s.

### s03 the follow is killed while the lead takes INSERTs

80 single-row INSERTs on the lead; the follow's two containers are killed
after about 2 s.

| | Run 1 | Run 2 |
|---|---|---|
| INSERTs the lead accepted | 80 of 80 | 80 of 80 |
| Follow caught up after its containers were started | 6444 ms | 10787 ms |

With the server's default `initialization_retry_period` (60 s) the same step
took 67203 ms
([`dev-arm64-docker-default-init-retry.log`](../test/results/dev-arm64-docker-default-init-retry.log));
clickduet sets it to 5 s.

### s04 the lead is killed: what the follow does

Both containers of the lead are killed (the peer's ports answer with a reset
at once). Five times; the lead is started again in between, without a
promote.

| | Run 1 | Run 2 |
|---|---|---|
| An INSERT on the follow (`insert_keeper_max_retries = 0`) returns an error after | 5128, 5182, 5214, 5115, 5170 ms; median 5170 ms | 5155, 5121, 5125, 4814, 5154 ms; median 5125 ms |
| All replicated tables read-only after | median 5306 ms | median 5225 ms |
| The same INSERT with default Keeper retries (20), `async_insert = 0` | returns after 142834 ms | returns after 142825 ms |
| The same INSERT with every default (`async_insert = 1`) | returns after 120153 ms | returns after 120102 ms |

The first error is

```
Code: 999. DB::Exception: Received from localhost:9000. Coordination::Exception. Coordination::Exception: Coordination error: Connection loss. (KEEPER_EXCEPTION)
```

and once the tables are read-only

```
Code: 242. DB::Exception: Received from localhost:9000. DB::Exception: Table is in readonly mode: replica_path=/clickhouse/tables/1/app/w/replicas/n2. (TABLE_IS_READ_ONLY)
```

With all defaults the client gets, after two minutes,

```
Code: 159. DB::Exception: Received from localhost:9000. DB::Exception: Wait for async insert timeout (120000 ms) exceeded: While executing WaitForAsyncInsert. (TIMEOUT_EXCEEDED)
```

`SELECT` keeps answering throughout. When the lead's containers come back the
pair is healthy again with no command.

### s05 the link is cut

Node B's containers leave the link network: packets are dropped, nothing is
reset. Three times, 15 s or more each.

| | Run 1 | Run 2 |
|---|---|---|
| INSERTs the lead accepted while cut off | 20 of 20, three times | 20 of 20, three times |
| Follow read-only after the cut | 17596, 30102, 29883 ms; median 29883 ms | 17179, 29971, 29911 ms; median 29911 ms |
| Follow writable again after the link came back | 529, 318, 385 ms; median 385 ms | 674, 467, 243 ms; median 467 ms |
| Follow caught up (20 rows) after the link came back | 2879, 1991, 2268 ms | 2169, 1925, 2543 ms |
| `status` on the follow during the cut takes | not printed in run 1 | 7089 ms |

A silent cut takes the follow much longer to notice than a killed peer
(s04): 17 to 30 s here. The upper value matches the 30 s Keeper session
timeout clickduet configures. What an INSERT on the follow does during those
seconds was not measured. `verify` exits 2 while the peer is unreachable.

### s06 to s09 the lead is killed under load, promote, the old lead returns, rejoin, salvage

Four clients send single-row INSERTs to the lead for 5 s; an id counts as
acknowledged when its INSERT returned 0. Then the lead's containers are
killed and the follow is promoted. The old lead's containers are started
again (as the runtime's restart policy would), a row is written to it,
`rejoin` and `salvage --apply` are run on it. Three times per run.

| | Run 1 | Run 2 |
|---|---|---|
| Acknowledged INSERTs before the kill | 180, 161, 159 | 172, 151, 155 |
| Of them missing on the promoted node right after the promote | 0, 1, 4 | 0, 2, 4 |
| Parts recorded in Keeper that the promoted node could not fetch | 0, 1, 4 | 1, 3, 4 |
| `promote`, command start to exit 0 | 20367, 20357, 20435 ms; median 20367 ms | 21283, 20551, 20460 ms; median 20551 ms |
| of which stopping, force-recovering and restarting Keeper | 13.0, 12.6, 12.3 s | 12.0, 12.0, 12.2 s |
| A block the old lead had stored, resent to the promoted node | deduplicated, three times | deduplicated, three times |
| Old lead restarted by the runtime accepts an INSERT after | 5613, 5615, 5757 ms | 5802, 5970, 5785 ms |
| Both Keepers still running with the old lead back | yes (Raft ports 9234 and 9235) | yes |
| `rejoin`, command start to exit 0 | 16560, 29809, 29351 ms; median 29351 ms | 28875, 29376, 29706 ms; median 29376 ms |
| Acknowledged rows missing on the promoted node after the rejoin | 0, 0, 0 | 0, 0, 0 |
| Parts the old lead set aside | 2, 1, 2 | 1, 2, 2 |
| Rows `salvage` found in them that the tables lacked | 1, 1, 1 (the row written to the stale lead) | 1, 1, 1 |
| In the end: acknowledged rows missing, duplicate ids | 0 and 0, three times | 0 and 0, three times |

What these runs say and do not say:

- **Loss at promote**: up to 4 of about 160 acknowledged single-row INSERTs
  were not on the promoted node. Each time the replication queue held at
  least as many parts waiting to be fetched: the log entries had reached the
  learner and the parts had not, so the promoted node knew what it was
  missing and fetched it by itself once the old lead's server answered again. An INSERT whose log entry never reached the learner would
  be invisible to the promoted node; that did not occur in these runs and is
  possible ([design.md](design.md#what-is-lost)).
- **Keeper takes 12 to 13 s of every promote** here, against about 2 s for
  the recovery itself in p4. During development the difference was the Keeper
  container taking about 10 s to stop while the ClickHouse server was still
  connected to it; a Keeper without clients stopped in 0.3 s (p3).
- **The old lead takes writes again** within 6 s of its containers starting.
  Nothing in ClickHouse or in clickduet stops it.
- **`rejoin` time varies** with how long the promoted Keeper has been
  retrying its absent learner; most of it is waiting for Keeper to join.

### s10 split brain

The link is cut and the follow is promoted (no `--force` needed: the lead
does not answer). Both nodes then accept 50 rows the other does not have.
The link comes back. Twice: once the old lead only inserts, once it also runs
`OPTIMIZE FINAL`, which merges its 50 new rows into one part with 50 rows the
pair already had.

| | Old lead only inserts | Old lead also merges |
|---|---|---|
| All four containers running 15 s after the link is back | yes | yes |
| `status`, either node | `BOTH NODES SAY LEAD`, exit 1 | the same |
| `verify` | exit 1: same count, different content | the same |
| `rejoin` on the promoted node (higher epoch) | refuses | refuses |
| `rejoin` on the old lead | exit 0 | exit 0 |
| Old lead's 50 rows afterwards | in no table; 1 part set aside | in no table; 2 parts set aside |
| `salvage` | 50 rows in the parts, 50 not in the table | 150 rows in the parts, 50 not in the table |
| After `salvage --apply` | 150 rows on both nodes, 0 duplicate ids | 150 rows on both nodes, 0 duplicate ids |

Same in both runs (the logs have the same lines). The second column is the case that needs the row
comparison: attaching the merged part would have added 50 duplicates.

### s11 the follow is away while the lead writes and merges

The follow is killed; the lead takes 20 INSERTs of 50000 rows and merges them
into one part; the follow is started.

| | Run 1 | Run 2 |
|---|---|---|
| Follow has all 1000000 rows after | 5721 ms | 5586 ms |
| Queues empty after | 7615 ms | 7063 ms |
| Parts the follow handled | 1 fetched, 0 merged locally | 1 fetched, 0 merged locally |

The follow fetched the merged part instead of replaying 20 inserts and a
merge.

### s12 the follow loses its disks

2000000 rows (15.62 MiB on disk); the follow's containers and both its
volumes are removed; `rejoin --wipe`.

| | Run 1 | Run 2 |
|---|---|---|
| `rejoin --wipe`, command start to exit 0 | 6640 ms | 5399 ms |
| of which until Keeper had joined | 2.6 s | 2.1 s |

### s14 planned change of roles

`promote` on the follow while the lead answers is refused. Then `down` on the
lead, `promote` on the follow, `rejoin` on the old lead.

| | Run 1 | Run 2 |
|---|---|---|
| `down` on the lead | 29182 ms | 29439 ms |
| `promote` on the follow | 20591 ms | 20160 ms |
| No node accepted writes for | 49778 ms | 49603 ms |
| `rejoin` on the old lead | 13087 ms | 12714 ms |
| Rows lost, parts set aside | 0, 0 | 0, 0 |

Most of `down` is the ClickHouse server's own shutdown. Its log, read during
development, shows it closing its listening sockets at once and then waiting
for "1 outstanding connections" twice.

### s15 a superseded lead is started again; strict boot

| | Run 1 | Run 2 |
|---|---|---|
| Old lead restarted by the runtime accepts an INSERT after | 5895 ms | 5762 ms |
| `up` on it | stops the stale Keeper, exit 1 | the same |
| Its tables afterwards | read-only | read-only |
| `guard` on the old lead, on the promoted node | exit 1, exit 0 | exit 1, exit 0 |
| `up --strict-boot` on a lead whose peer is down | Keeper not started, exit 1 | the same |
| `up --strict-boot --alone`: lead accepts an INSERT after the command | 4195 ms | 4609 ms |

### s16 `ON CLUSTER` while one node is down

`CREATE TABLE ... ON CLUSTER duet` on the lead with the follow killed and
`distributed_ddl_task_timeout = 15` (default 180).

| | Run 1 | Run 2 |
|---|---|---|
| The statement returns | exit 159 after 16086 ms | exit 159 after 16068 ms |
| The table on the node that is up | exists | exists |
| The returned node runs the queued statement after | 5761 ms | 5697 ms |

```
Code: 159. DB::Exception: Received from localhost:9000. DB::Exception: Distributed DDL task /clickhouse/task_queue/ddl/query-0000000003 is not finished on 1 of 2 hosts (0 of them are currently executing the task, 0 are inactive). They are going to execute the query in background. Was waiting for 15.
```

The error means "not finished everywhere yet", not "failed".

### s17 `insert_quorum = 2`

| | Run 1 | Run 2 |
|---|---|---|
| Both nodes up | succeeds, row on both | succeeds, row on both |
| Follow down, `insert_quorum_timeout = 5000` | fails after 5162 ms | fails after 5127 ms |
| The row of the failed INSERT on the lead | present once | present once |
| An INSERT without `insert_quorum` | succeeds | succeeds |

```
Code: 319. DB::Exception: Received from localhost:9000. DB::Exception: Unknown quorum status. The data was inserted in the local replica but we could not verify quorum. Reason: Timeout while waiting for quorum. (UNKNOWN_STATUS_OF_INSERT)
```

### s19 bundle and load

| | Run 1 | Run 2 |
|---|---|---|
| `bundle` | 266833920 B in 7364 ms | 266833920 B in 3905 ms |
| `load` of a bundle with 1 MiB overwritten | refused, checksum mismatch | refused, checksum mismatch |
| Image removed from the local store first | yes | no |
| `load` | 10982 ms, image id as bundled | 3698 ms, image id as bundled |
| Program from the bundle | byte-identical, runs | byte-identical, runs |
| Container from the loaded image with `--network none` | runs | runs |
| `quadlet --dry-run` | two units, Keeper's with the guard; text only | the same |

## Not measured

s02 (two voting Keepers) and s18 (the Quadlet units under systemd) from the
plan were not run. Neither were two separate hosts, x86_64 or Podman. The
full list is in [design.md](design.md#not-measured).
