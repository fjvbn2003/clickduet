# Measured scenarios

> **Historical test output.** Command lines and boot settings in these logs
> refer to the versions listed below. Use the current [recovery guide](recovery.md)
> for fencing, confirmation, restarts and rejoining.
> [Current tests](../test/results/verify-scope.md) supersede the
> historical direct startup examples. Use a disposable pair only.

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
| Other load | Containers of unrelated work ran on the same engine during the runs; each log's header gives the count (3 in every run). Two of them belonged to another two-node test rig, idle (2 to 3% CPU each), and were seen in every sample taken every 30 s. Timings are therefore not best-case values. |

| | Run 1 | Run 2 |
|---|---|---|
| Scenarios started | 2026-12-14T06:25:44Z | 2026-12-14T06:52:39Z |
| Scenario checks | 136 ok, 0 failed | 135 ok, 0 failed |
| Scenarios wall time | 1615 s | 1676 s |
| Probes | 10 ok, 0 failed, 204 s | 10 ok, 0 failed, 195 s |

Run 1 was started with `CLICKDUET_TEST_OFFLINE=1`, which adds one check to
s19 (the image is removed from the local store before it is loaded back from
the bundle); the scripts are otherwise the same.

Memory after s01, with `--low-memory` and almost no data: servers
384 MiB and 388.3 MiB, Keepers 206.5 MiB and 209.4 MiB (run 1;
run 2: 385.4, 373, 216.5 and 207 MiB).

## Probes (s00): two Keepers, no ClickHouse server

| | Run 1 | Run 2 |
|---|---|---|
| p1 `mntr` `zk_server_state` of the voter and of the learner | `standalone`, `standalone` | `standalone`, `standalone` |
| p2 the client program on a learner without a leader gives up after | 15138 ms | 15166 ms |
| p3 learner restarted as the only configured server, no flag | not writable within 25 s | the same |
| p4 with `--force-recovery`: writable after (3 runs; median) | 2368, 2333, 1776 ms; 2333 ms | 1610, 1619, 1798 ms; 1619 ms |
| p4 restarted without the flag: still the only voter, writable after | 1943 ms | 2191 ms |
| p5 same Raft port: promoted Keeper when the old voter returns | exits, code 133 | exits, code 133 |
| p5 other Raft port | still running, all 80 znodes | still running, all 80 znodes |
| p6 20 writes while the pre-listed learner is absent | 1393 ms (20 client starts) | 1347 ms |
| p6 emptied old voter has every znode after | 8029 ms | 2027 ms |
| p6 a container removed and created again on the probe network without a fixed address got | the same address both times | the same |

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
| One query through a new client (the cost included in outside timings) | median 79 ms | median 78 ms |
| A row inserted on one node is visible on the other at the first look | 81 to 88 ms after the INSERT returned | 77 to 85 ms |
| `status` canary (one INSERT with `insert_quorum = 2`, server time), from the lead | 52, 39, 46, 53, 47 ms; median 47 ms | 66, 49, 55, 50, 56 ms; median 55 ms |
| the same from the follow | 54, 66, 52, 54, 50 ms; median 54 ms | 49, 41, 58, 46, 50 ms; median 49 ms |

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
| Follow caught up after its containers were started | 5492 ms | 3634 ms |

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
| An INSERT on the follow (`insert_keeper_max_retries = 0`) returns an error after | 5181, 5150, 5147, 5173, 5151 ms; median 5151 ms | 5131, 5140, 5139, 5151, 5143 ms; median 5140 ms |
| All replicated tables read-only after | median 5251 ms | median 5237 ms |
| The same INSERT with default Keeper retries (20), `async_insert = 0` | returns after 142811 ms | returns after 142817 ms |
| The same INSERT with every default (`async_insert = 1`) | returns after 120099 ms | returns after 120116 ms |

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
| Follow read-only after the cut | 17922, 30019, 29932 ms; median 29932 ms | 17855, 29944, 30051 ms; median 29944 ms |
| Follow writable again after the link came back | 836, 221, 370 ms; median 370 ms | 1132, 367, 2029 ms; median 1132 ms |
| Follow caught up (20 rows) after the link came back | 2352, 818, 1855 ms | 3066, 2278, 3944 ms |
| `status` on the follow during the cut takes | 7073 ms | 13110 ms |

A silent cut takes the follow much longer to notice than a killed peer
(s04): 18 to 30 s here. The upper value matches the 30 s Keeper session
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
| Acknowledged INSERTs before the kill | 184, 178, 180 | 180, 180, 179 |
| Of them missing on the promoted node right after the promote | 0, 0, 0 | 0, 0, 3 |
| Parts recorded in Keeper that the promoted node could not fetch | 0, 0, 0 | 0, 2, 3 |
| `promote`, command start to exit 0 | 25686, 24890, 25302 ms; median 25302 ms | 25491, 25712, 25652 ms; median 25652 ms |
| of which stopping, force-recovering and restarting Keeper | 12.8, 12.2, 12.3 s | 12.5, 12.5, 13.0 s |
| A block the old lead had stored, resent to the promoted node | deduplicated, three times | deduplicated, three times |
| Old lead restarted by the runtime accepts an INSERT after | 5720, 5469, 5721 ms | 5709, 5672, 5694 ms |
| Both Keepers still running with the old lead back | yes (Raft ports 9234 and 9235) | yes |
| `rejoin`, command start to exit 0 | 16424, 17183, 15612 ms; median 16424 ms | 16280, 29414, 29767 ms; median 29414 ms |
| Acknowledged rows missing on the promoted node after the rejoin | 0, 0, 0 | 0, 0, 0 |
| Parts the old lead set aside | 2, 2, 1 | 2, 3, 3 |
| Rows `salvage` found in them that the tables lacked | 1, 1, 1 (the row written to the stale lead) | 1, 3, 2 |
| In the end: acknowledged rows missing, duplicate ids | 0 and 0, three times | 0 and 0, three times |

What these runs say and do not say:

- **Loss at promote**: up to 3 of about 180 acknowledged single-row INSERTs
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
- **`salvage` found more than the stale-lead row** in two of the six runs
  (run 2, rounds 2 and 3: 3 and 2 rows). Every acknowledged row was on the
  promoted node before `salvage` ran and there were no duplicate ids after
  it, so the extra rows were INSERTs the old lead had stored without their
  client getting an answer before the kill.
- **`promote` takes about 25 s** here. About 5 s of that is new since the
  first CI run: `promote` now asks the peer three times, a second apart,
  before it treats it as absent (CHANGELOG, "Fixed after the first CI run").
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

Added later, in the same scenario: a table where each side holds one row
with a NULL that the other lacks, and a partition taken out with
`ALTER TABLE ... DETACH PARTITION` before the split. `verify` must say
"same count, different content" for the first on both nodes. `salvage
--apply` must bring back both rows with a NULL and leave the partition out,
and `salvage --include-detached` must find its row.

### s11 the follow is away while the lead writes and merges

The follow is killed; the lead takes 20 INSERTs of 50000 rows and merges them
into one part; the follow is started.

| | Run 1 | Run 2 |
|---|---|---|
| Follow has all 1000000 rows after | 5554 ms | 5590 ms |
| Queues empty after | 7919 ms | 7072 ms |
| Parts the follow handled | 1 fetched, 0 merged locally | 1 fetched, 0 merged locally |

The follow fetched the merged part instead of replaying 20 inserts and a
merge.

### s12 the follow loses its disks

2000000 rows (15.62 MiB on disk); the follow's containers and both its
volumes are removed; `rejoin --wipe`.

| | Run 1 | Run 2 |
|---|---|---|
| `rejoin --wipe`, command start to exit 0 | 4935 ms | 5248 ms |
| of which until Keeper had joined | 1.7 s | 2.0 s |

### s14 planned change of roles

`promote` on the follow while the lead answers is refused. Then `down` on the
lead, `promote` on the follow, `rejoin` on the old lead. The current
scenario also stops the follow after shutting down the lead, verifies an
inspection-only restart, checks both roles and verifies the retained
Keeper backup. Two runs with 100,000 rows measured 129,261 ms (Docker
on macOS, arm64) and 128,307 ms (rootless Podman on Rocky Linux, x86-64)
from stopping the lead through confirmation and promotion. These times
exclude human review. Both runs retained all 100,000 rows and passed
`verify` after rejoin.

The historical measurements below used a continuously running follow.

| | Run 1 | Run 2 |
|---|---|---|
| `down` on the lead | 29600 ms | 29422 ms |
| `promote` on the follow | 24948 ms | 25609 ms |
| No node accepted writes for | 54552 ms | 55035 ms |
| `rejoin` on the old lead | 13045 ms | 11642 ms |
| Rows lost, parts set aside | 0, 0 | 0, 0 |

Most of `down` is the ClickHouse server's own shutdown. Its log, read during
development, shows it closing its listening sockets at once and then waiting
for "1 outstanding connections" twice.

### s15 a superseded lead is started again; strict boot

| | Run 1 | Run 2 |
|---|---|---|
| Old lead restarted by the runtime accepts an INSERT after | 5728 ms | 5611 ms |
| `up` on it | stops the stale Keeper, exit 1 | the same |
| Its tables afterwards | read-only | read-only |
| `guard` on the old lead, on the promoted node | exit 1, exit 0 | exit 1, exit 0 |
| `up --strict-boot` on a lead whose peer is down | Keeper not started, exit 1 | the same |
| `up --strict-boot --alone`: lead accepts an INSERT after the command | 1024 ms | 1032 ms |

### s22 a promotion that stops half way is resumed

The lead is killed and `promote` runs with `--wait 0`, so its wait for
Keeper fails after the new role is saved. `promote` must exit 1 and print the
next command. `up` must refuse and leave Keeper running. Then both
containers of this node are killed too, and `promote --resume` must bring it
back at the same epoch with all rows. The old lead rejoins and `verify` says
`IDENTICAL`. Results of this scenario and of the additions to s10:
[`dev-arm64-docker-s22-s10.log`](../test/results/dev-arm64-docker-s22-s10.log).

### s16 `ON CLUSTER` while one node is down

`CREATE TABLE ... ON CLUSTER duet` on the lead with the follow killed and
`distributed_ddl_task_timeout = 15` (default 180).

| | Run 1 | Run 2 |
|---|---|---|
| The statement returns | exit 159 after 16113 ms | exit 159 after 15144 ms |
| The table on the node that is up | exists | exists |
| The returned node runs the queued statement after | 5600 ms | 734 ms |

```
Code: 159. DB::Exception: Received from localhost:9000. DB::Exception: Distributed DDL task /clickhouse/task_queue/ddl/query-0000000003 is not finished on 1 of 2 hosts (0 of them are currently executing the task, 0 are inactive). They are going to execute the query in background. Was waiting for 15.
```

The error means "not finished everywhere yet", not "failed".

### s17 `insert_quorum = 2`

| | Run 1 | Run 2 |
|---|---|---|
| Both nodes up | succeeds, row on both | succeeds, row on both |
| Follow down, `insert_quorum_timeout = 5000` | fails after 5117 ms | fails after 5130 ms |
| The row of the failed INSERT on the lead | present once | present once |
| An INSERT without `insert_quorum` | succeeds | succeeds |

```
Code: 319. DB::Exception: Received from localhost:9000. DB::Exception: Unknown quorum status. The data was inserted in the local replica but we could not verify quorum. Reason: Timeout while waiting for quorum. (UNKNOWN_STATUS_OF_INSERT)
```

### s20 the old lead returns long after the promote

Added after the first CI run, where a `rejoin` that came more than about 80 s
after its `promote` waited for nothing (CHANGELOG). The lead is killed, the
follow is promoted and takes 50 rows, and the old lead stays away for 150 s
before `rejoin`.

| | Run 1 | Run 2 |
|---|---|---|
| The promoted Keeper's last line about the old lead, 150 s after the promote | try 30, backing off for 15000 ms | the same |
| `rejoin` on the old lead, command start to exit 0 | 18604 ms | 18839 ms |
| of which until Keeper had joined | 17.1 s | 17.4 s |
| The old lead has the 50 rows written while it was away; `verify` | yes; IDENTICAL | yes; IDENTICAL |

With Keeper's default of 20 tries the promoted Keeper would have stopped
offering the place before the old lead came back
([`dev-arm64-docker-late-rejoin-default-tries.log`](../test/results/dev-arm64-docker-late-rejoin-default-tries.log));
clickduet raises the count, so it was still offering it, every 15 s by then.

### s23 a part that only the old lead has

Not part of the two runs above. The follow knows from the log about 50 rows it
has not fetched when the lead is killed. After the promotion the new lead waits
for them. `rejoin --wipe` on the old lead has to refuse, and `rejoin` has to
deliver them. In a development run on 2026-12-29 (arm64, Docker) the new lead had
100 of 150 rows 60 s after the promote. Keeper joined after 2.3 s and both
replicas were complete after 4.6 s, with all 150 rows.

### s24 a follow that joins a lead with a view, and another image

Not part of the two runs above. A lead with a materialized view and a user gets
its first follow. `up` has to name both, `verify` has to fail until the view
exists on the follow, and INSERTs on both nodes must then reach the view's
table. A refreshable view, a view on a table of A alone and a view on a system
table must not fail `verify`. s12 checks the same after `rejoin --wipe`. After that
both nodes change to a second tag of the image, the follow first. On 2026-12-31
(UTC+9; x86_64, Docker) s12 and s24 passed all 27 checks in 2 of 2 runs.

### s19 bundle and load

| | Run 1 | Run 2 |
|---|---|---|
| `bundle` | 266833920 B in 3812 ms | 266833920 B in 3644 ms |
| `load` of a bundle with 1 MiB overwritten | refused, checksum mismatch | refused, checksum mismatch |
| Image removed from the local store first | yes | no |
| `load` | 5663 ms, image id as bundled | 3034 ms, image id as bundled |
| Program from the bundle | byte-identical, runs | byte-identical, runs |
| Container from the loaded image with `--network none` | runs | runs |
| `quadlet --dry-run` | two units, Keeper's with the guard; text only | the same |

## Quadlet and two-host checks

The original timing runs used one Docker host. We subsequently exercised
the generated user units under systemd, including restart, strict boot
refusal and recovery. Run `test/quadlet.sh` on a disposable rootless Podman
host. See [the deployment checks](../test/results/operations.md) for separate
VMs and [the operations guide](operations.md) for published IPv4 ports.

### SQL readiness after a refused Keeper start

In [this CI run](https://github.com/fjvbn2003/clickduet/actions/runs/49473492119/job/152299373781)
B could answer local SQL, but the lead could not confirm B's identity.
Keeper remained stopped. On Ubuntu 24.04.5 with rootless Podman 4.9.3
we reproduced the timeout on a normal restart. On another guest we
also disconnected the peer's test link for 18 seconds during restart.
Both previous tests failed at the same check. The delayed-link run
exercises this failure mode without identifying the original cause.

The updated test reads the remote identity macro through
[clusterAllReplicas](https://clickhouse.com/docs/sql-reference/table-functions/cluster)
before invoking the guard. From B's first successful local `SELECT 1`,
the read from A first succeeded after 8,026 ms on the normal restart
and 19,632 ms in the delayed-link run. Each sample includes polling
and query time. Neither refused unit restarted itself. Once the guard
accepted the peer, the test manually started Keeper and checked a
distributed table, one insert and the matching row on B. These two
observations do not set a startup deadline for other hosts.

## Not measured

The original failure suite excluded s02 (two voting Keepers).
[The separate Keeper test](../test/results/verify-scope.md#keeper-votes)
uses two real Keepers to compare votes, session establishment and
writes. It does not exercise all of the server scenarios with two
voters. See [other gaps](design.md#not-measured).
