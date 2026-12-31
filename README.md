# clickduet

[한국어](README.ko.md) · [Illustrated drill](#row-2-after-error-319) · [Quick start](#quick-start) · [Monitoring and recovery](docs/operations.md) · [Wiki](https://github.com/fjvbn2003/clickduet/wiki) · [Contribute](CONTRIBUTING.md) · [Security](SECURITY.md) · [![CI](https://github.com/fjvbn2003/clickduet/actions/workflows/ci.yml/badge.svg?branch=main)](https://github.com/fjvbn2003/clickduet/actions/workflows/ci.yml)

**Keep a second copy of ClickHouse tables on another server.** Each
host runs ClickHouse and Keeper in Podman or Docker. One Keeper votes,
one learns. Compare replicated partitions, inspect the cost of promotion
and recover inserts left on a returning server.

[After error 319, A held two IDs and B held one](https://fjvbn2003.github.io/duet-lab/cases/clickduet.html). The missing insert reached B without a retry. Keep the request ID and check the actual rows on both sides before sending it again. [Replay the outage](https://fjvbn2003.github.io/duet-lab/?engine=clickhouse).

## Look up the same row ID on both replicas

On `main`, choose **Code → Download ZIP**. Open the extracted `clickduet-main` directory or the root of your clone.

In a [separate trial](test/results/two-guest.json), we cut the link between two VMs and wrote `v2` to A. Use Python 3.9+ to replay both reads of one ReplicatedMergeTree row at each step. This example never contacts a server or changes settings.

```sh
python3 -I -B test/replay.py
```

Expected output

```text
clickduet  recorded trial
connected  A=v1  B=v1  check passed
partitioned  A=v2  B=v1  peer_unavailable
reconnected  A=v2  B=v2  check passed
```

B showed `v2` only after the link recovered. The replay checks one row. A client error can still leave a row with that ID on disk.

### Row 2 after error 319

[![Error 319 leaves IDs 1 and 2 on A while B returns only ID 1.](docs/recovery.svg)](https://fjvbn2003.github.io/duet-lab/flow.html?tool=clickduet&lang=en&step=1)

In a second trial with `insert_quorum=2`, we sent row 2 once. A already had the row when the client received error 319. B received it later without a retry. Check the row count and values for the original request ID on each host before resending.

[Interactive walkthrough](https://fjvbn2003.github.io/duet-lab/flow.html?tool=clickduet&lang=en&step=1) · [Watch the GIF](https://fjvbn2003.github.io/duet-lab/animations/clickduet.gif) · [Recovery checklist](https://github.com/fjvbn2003/duet-lab/wiki/Recovery-decisions)

## Before you deploy

> **Losing the voting Keeper can stop inserts.** The other server can
> still answer `SELECT` while refusing `INSERT` on replicated tables.
> The follower never promotes itself. A successful insert on the former
> lead may be missing from the follower.
>
> Pause application writes, fence the old lead and preserve both histories.
> Reconcile the client receipts before approving [manual recovery](docs/recovery.md).
> Starting the old voter outside its guard can leave two writable histories.
> Review [startup protection](docs/operations.md#protect-a-stopped-voter),
> the [data checks](test/results/verify-scope.md) and the effects of
> `rejoin` and `salvage` before bringing the old server back.

The initial benchmarks ran on one host. We checked published ports,
distributed DDL and systemd restarts [on two Linux VMs](#deployment-checks).

## Who this is for

Use this layout when each of two servers must hold a ClickHouse replica
and run its own Keeper. Plan for an operator to investigate a lost voter
before resuming writes. The pair requires neither Kubernetes nor shared storage.

## Choosing a Keeper layout

| Option | What happens when one server goes down |
|---|---|
| Three ClickHouse Keepers | Needs a third machine. With two of the three on one server, losing that server loses the majority. |
| Two voting Keepers | A majority needs both servers. Choose this if Keeper must stop committing changes when either server is unavailable. |
| One Keeper on one server | Losing that server loses Keeper's state. The survivor has data and no replication metadata. |
| Two independent servers and a `Distributed` table writing to both | No Keeper at all, but nothing repairs a replica that missed writes, and there is no deduplication across them. |
| Asynchronous copy (`clickhouse-backup`, `remote()` in a cron job) | A second copy, not a second server: it lags by the interval and takes no writes. |

clickduet runs **one voting Keeper and one learner**. The learner gets
Keeper's log and never votes, so the voter is a majority by itself. When the
voter's server is lost, an operator must fence it and check for missing
writes before deciding whether to run `promote`. The learner may be behind.
See the [design measurements](docs/design.md).

In a [two-container comparison](test/results/verify-scope.md#keeper-votes)
A answered `imok` after B stopped in **both** layouts. A fresh client
could change a Keeper value only when B was a learner. Run `make compare`
on an isolated host to reproduce this test. Check SQL inserts separately.

During an [insert quorum timeout](test/results/verify-scope.md) the
client got an error but the row was visible on the remaining server.
Reconcile the original request ID before retrying. A second insert with
a different ID could count the event twice.

## How it works

```
 server 1 (lead)                                server 2 (follow)
 +--------------------------+                   +--------------------------+
 | clickduet        server  |<--- 9000, 9009 -->| clickduet        server  |
 |    | 9181 (node network) |                   |    | 9181 (node network) |
 | clickduet-keeper  VOTER  |<--- 9234/9235 --->| clickduet-keeper LEARNER |
 +--------------------------+       Raft        +--------------------------+
```

- Tables are `ReplicatedMergeTree`. **Both servers accept reads and writes**
  while the pair is healthy. "Lead" only says where the voting Keeper is.
- Each server talks to the Keeper on its own node. Keeper's client port never
  crosses the link.
- `promote` increases the pair's *epoch* and moves Keeper to the other of two
  Raft ports, so that a returning old lead cannot reach the promoted Keeper.
  Measured: on the same port, the old voter's first message makes the
  promoted Keeper roll back applied entries and abort.

## Quick start

Use two disposable nodes with synthetic data and dedicated test credentials.
[Install and roll back](https://github.com/fjvbn2003/duet-lab/blob/main/docs/deployment.md) covers the verified client bundle. Rolling the client back does not undo database changes.

With Podman, [check container DNS on each host](docs/operations.md#podman-network-check)
before `up`. The server looks up its local Keeper by container name.

Host ports default to `127.0.0.1`. To connect two hosts, replace the
example addresses with the private link addresses of your servers.
[Port settings and upgrades](docs/operations.md#port-settings)

Requirements on each server: Podman or Docker, Python 3.6+, the image
`clickhouse/clickhouse-server:26.8`. Ports 9000, 9009, 9234 and 9235 open
between the two servers and to nobody else. `bin/clickduet` is the whole
tool: copy that one file to both servers and put it on the `PATH`.

```sh
# once, on one server; copy the file to the other
(umask 077; set -C; clickduet secret > pair.secret)

# server 1 (192.0.2.11)
clickduet up --node-id 1 --role lead   --advertise 192.0.2.11 --peer 192.0.2.12 --secret-file pair.secret \
  --raft-bind 192.0.2.11 --publish 192.0.2.11:9000:9000 --publish 192.0.2.11:9009:9009

# server 2 (192.0.2.12)
clickduet up --node-id 2 --role follow --advertise 192.0.2.12 --peer 192.0.2.11 --secret-file pair.secret \
  --raft-bind 192.0.2.12 --publish 192.0.2.12:9000:9000 --publish 192.0.2.12:9009:9009

clickduet status
clickduet client          # clickhouse-client as the local admin
```

```sql
CREATE DATABASE app ON CLUSTER duet;
CREATE TABLE app.events ON CLUSTER duet (ts DateTime, id UInt64, body String)
  ENGINE = ReplicatedMergeTree ORDER BY (ts, id);
```

Create views and users with `ON CLUSTER duet` too. A follow that joins later or
is rebuilt gets only the replicated tables. `up`, `rejoin` and `verify` name
[what is missing](docs/operations.md#views-other-tables-and-users).

A server without internet access gets the image and the program from one
file: `clickduet bundle` on a connected machine, `clickduet load` on the
server. The whole sequence, including failures, is in
[examples/README.md](examples/README.md).

## Monitor an existing pair

Use `check` for periodic, read-only monitoring of Keeper membership, epochs, replication queues and delay.
`status` attempts a quorum write only after its read checks pass. Use `check` for a read-only probe.

```sh
bin/clickduet check --json
bin/clickduet check --prometheus --max-lag-seconds 59
```

A healthy check exits 0. A degraded check exits 1. The threshold above is an example.
If the epochs disagree, isolate writers and inspect both servers. Preserve Keeper data and detached parts before choosing a recovery path.

See the [operations guide](docs/operations.md) for metrics and recovery steps.

To send clients to the right node, run `clickduet serve` on both servers. It answers
HTTP health checks for HAProxy or another balancer. [Routing guide](docs/routing.md)

To try a partition on a disposable pair, run
`./duet-lab run clickhouse --report replay.html` in [Duet Lab](https://github.com/fjvbn2003/duet-lab).

## Commands

| Command | What it does |
|---|---|
| `up` | Start this node (server and Keeper) and join the pair. A lead whose peer was promoted meanwhile does not start Keeper. `--image NEW --set-image` [changes the image](docs/operations.md#change-the-clickhouse-image). |
| `check [--json] [--max-lag-seconds N]` | Read-only replication checks. Also accepts `--prometheus`. |
| `serve [--listen HOST:PORT]` | HTTP health checks for a load balancer: `/lead`, `/write`, `/read`, `/read-stale`. Read-only. [Routing](docs/routing.md). |
| `status` | Roles, epochs, Keeper membership, read-only tables, queues, and one quorum insert timed end to end. Exit 0 healthy, 1 degraded. |
| `verify [--database D] [--require-table D.T]` | Compare replicated tables. Exit 0 for a match, 1 for differences, 2 for an uncovered selection. [Require tables](docs/operations.md#verify-the-expected-tables). `--json`, `--wait N`. |
| `promote --plan` | Review [the candidate and confirmation procedure](docs/recovery.md) after fencing the old lead. |
| `rejoin [--wipe]` | Preview making this node follow the peer. Confirm with `--yes`. A rebuild with `--wipe` retains the previous server data and seeds replicated tables on fresh storage. It refuses while the lead still waits for parts that only this node has. |
| `promote --resume` | Finish a promotion that stopped half way. Needs `--peer-fenced RECORD`. See the [recovery guide](docs/recovery.md#a-promotion-that-stopped-half-way). |
| `salvage` | Count the rows in the parts `rejoin` set aside that the tables do not have. `--apply` inserts them. Partitions detached by hand are listed and skipped unless you add `--include-detached`. |
| `join` | On a follow: create the peer's replicated tables here. |
| `guard` | Exit 1 if this lead was superseded. For a systemd unit's `ExecStartPre`. |
| `bundle`, `load` | Carry the image and the program to an offline host in one checksummed file. |
| `quadlet` | Generate Podman units. Voter startup requires a peer response. |
| `down` | Remove this node's containers. Data and config stay. |
| `client`, `keeper` | `clickhouse-client` on this node; a Keeper four-letter command. |
| `secret`, `version` | A new shared secret; versions for a bug report. |

### Operator-confirmed promotion

A disconnected follow stays in that role. Pause application writes. Use
independent power or management controls to prevent the old writer from
serving clients or restarting. Record its identity and the evidence. The
record ID documents your decision. This tool cannot enforce an external fence.

Run the following on the follow. **Stop after the first command.** Review
the candidate (server and Keeper container IDs and start times, epoch and Keeper log positions), backups and client acknowledgements.
If the loss is unacceptable, leave writes paused.

```sh
bin/clickduet promote --plan
```

Confirm once within five minutes on the same host, as the same user and
with the same options. Run this block in an interactive terminal only after
verifying isolation, reconciling accepted requests and accepting the risk of
loss. Enter the code and a non-secret incident ID when prompted. If unsure,
cancel input with Ctrl+C and keep writes paused.

```sh
(
  if ! test -t 0
  then
    printf '%s\n' 'Use an interactive terminal.' >&2
    exit 1
  fi
  printf '%s\n' 'Enter the one-time plan code' >&2
  IFS= read -r CODE || exit 1
  test -n "$CODE" || exit 1
  printf '%s\n' 'Enter the incident ID for the verified isolation' >&2
  IFS= read -r RECORD || exit 1
  test -n "$RECORD" || exit 1
  bin/clickduet promote --confirm "$CODE" --peer-fenced "$RECORD" --accept-data-loss
)
```

Follow the [recovery and upgrade procedure](docs/recovery.md) to rejoin
the old node. Compare both copies and reconcile client acknowledgements
before routing writes.

## What happens when

The timings below describe earlier releases. Use the current [recovery procedure](docs/recovery.md) for commands.

Measured with ClickHouse 26.8.61.11; medians where a scenario was repeated.
The complete table, with both runs, is in
[docs/scenarios.md](docs/scenarios.md).

| Event | What happens | Measured (run 1 / run 2) |
|---|---|---|
| Both nodes up | Both accept reads and writes. | `status` quorum insert: median 47 / 55 ms from the lead, 54 / 49 ms from the follow (s01) |
| The follow is killed | The lead keeps accepting writes: 80 of 80 INSERTs. The follow catches up by itself when it is back. | caught up 5.5 / 3.6 s after its containers started (s03) |
| The follow was away while the lead wrote and merged 1000000 rows | It fetches the merged part. | all rows 5.6 / 5.6 s after its containers started (s11) |
| The follow lost its disks | `rejoin --wipe --yes` fills fresh storage. | 2000000 rows (15.62 MiB): 4.9 / 5.2 s (s12) |
| The lead's containers are killed | The follow's INSERTs fail, `SELECT` keeps working. No failover. | first error after 5.2 / 5.1 s, all tables read-only after 5.3 / 5.2 s (medians of 5; s04) |
| The link is cut | The lead keeps accepting writes. The follow turns read-only, later than above. | read-only after 17.9 to 30.1 s, median 29.9 / 29.9 s; writable 0.4 / 1.1 s after the link is back (s05) |
| `promote` on the follow | The follow becomes the lead and accepts writes. | 25.3 / 25.7 s from command to exit 0 (medians of 3; s06) |
| ... what was lost | Acknowledged single-row INSERTs not on the promoted node right after the promote. | 0, 0, 0 of 184, 178, 180 / 0, 0, 3 of 180, 180, 179 (s06) |
| An operator bypasses the guard and starts the old lead | **It accepts writes again**; the promoted Keeper is not disturbed. | first INSERT accepted 5.5 to 5.7 s after its containers started (s06, s15) |
| `rejoin` on the old lead, then `salvage --apply` | It follows the promoted node. Its unknown parts are set aside; the rows the pair lacked are inserted. | `rejoin` 15.6 to 29.8 s, median 16.4 / 29.4 s; afterwards 0 acknowledged rows missing, 0 duplicates, in all 6 passes (s08, s09) |
| The old lead comes back 150 s after the promote | `rejoin` works as above; the promoted Keeper is still offering it its place. | `rejoin` 18.6 / 18.8 s, the 50 rows written meanwhile are on it (s20) |
| Split brain (promote during a link cut; both sides take 50 rows) | `status` says `BOTH NODES SAY LEAD` on both. `rejoin` on the lower epoch, `salvage --apply`. | 150 rows on both nodes, 0 duplicates, also when the old lead had merged its rows with older ones (s10) |
| Planned change of roles | `down`, `promote`, `rejoin`. Nothing lost. | no node accepted writes for 54.6 / 55.0 s (s14) |
| `ON CLUSTER` DDL with one node down | Returns a timeout error; the node that is up has the table; the other runs it when it returns. | queued statement ran 5.6 / 0.7 s after the node's containers started (s16) |
| `insert_quorum = 2` with one node down | The INSERT fails, and the row is on the local replica anyway. | fails after `insert_quorum_timeout` (set to 5 s: 5.1 / 5.1 s; s17) |

Error texts an application sees on the follow while the lead is gone:

```
Code: 999. ... Coordination::Exception: Coordination error: Connection loss. (KEEPER_EXCEPTION)
Code: 242. ... Table is in readonly mode: replica_path=/clickhouse/tables/1/app/w/replicas/n2. (TABLE_IS_READ_ONLY)
```

With the client's defaults an `INSERT` does not fail that quickly:
`insert_keeper_max_retries` is 20 and `async_insert` is on in 26.8, and the
same `INSERT` came back after about 143 s and 120 s respectively (s04). Set
`insert_keeper_max_retries = 0` where the application has its own retry.

## Tested with

**ClickHouse cannot find Keeper on the first start.** On a minimal Ubuntu
24.04 installation, Podman used CNI with no `dnsname` plugin. Both
[first attempts](test/results/ubuntu/first-start.json) stopped before creating
a configuration, container or volume. After installing the plugin we tested
fresh networks on each host. [Check your network](docs/operations.md#podman-network-check)
before starting a new pair.

With local DNS working, we [cut the link](test/results/ubuntu/two-guest.json)
and read `v2` on A while B still returned `v1`. We also
[rebooted B and then A](test/results/ubuntu/rolling-reboot.json)
with strict boot checks enabled. On B, Podman showed `Up` while ClickHouse
was still starting. `up` waits for a local `SELECT 1` before checking the peer.
If that times out, keep the logs. Check disk activity and the server log
before trying again. [Compare the tables you need](docs/operations.md#verify-the-expected-tables)
and reconcile accepted writes before opening the route.

| | |
|---|---|
| clickduet | 0.1.0 |
| ClickHouse | 26.8.61.11, image `docker.io/clickhouse/clickhouse-server:26.8`, linux/arm64, id `sha256:3ae7c5fd68795510bed0e6dc38d6aeb7d54e60cea1732b16fc3ad787ab5036d6` |
| Runtime | Docker 29.7.2 (Docker Desktop, kernel 7.0.12-linuxkit, 10 CPUs, 7.7 GiB) |
| Host | macOS 26.5.2, Darwin 25.5.0, arm64; bash 3.2.57; Python 3.9.6 |
| Topology | both nodes on one machine: four containers, one network as the link |
| Runs | two complete runs of the scenarios (136 and 135 checks, 0 failed, 1615 s and 1676 s) and of the Keeper probes (10 checks each, 0 failed), 2026-12-14 UTC; two idle containers of another test rig ran on the same engine throughout |

Raw output: [test/results/](test/results/).

## Known limits

- No automatic failover, by design. A person runs `promote`.
- While the lead is lost and nobody has promoted, the follow is read-only.
- A promotion can lose acknowledged inserts. `insert_quorum = 2` waits for
  both replicas. Even after a timeout, a row may remain locally (s17).
  Reconcile unique request IDs before retrying.
- New standalone containers stay stopped after reboot. Existing services
  retain their previous settings. `clickduet up` and new Quadlets check
  the peer before starting a voting Keeper. Maintain independent fencing
  and application isolation throughout a recovery.

- `salvage` compares whole rows. Identical rows count once, and a row the
  pair has changed since is inserted again in its old form. The same goes
  for rows deleted or dropped on the new lead in the meantime.
- Budget a write outage for manual recovery. In a 100,000-row drill with
  a [supervisor handoff](docs/recovery.md#moving-from-quadlet-to-manual-recovery),
  it took about 129 seconds from stopping the lead to completing promotion.
  Allow additional time for review, rejoin and verification.
- The Raft port has no authentication. Firewall it to the peer
  ([SECURITY.md](SECURITY.md)).
- One shard, two replicas. No TLS between the nodes in 0.1.0.

## Deployment checks

On 2026-12-14 UTC two Rocky Linux 9.8 x86_64 KubeVirt guests on separate
workers ran rootless Podman 5.8.2 with SELinux enforcing. They used published
IPv4 ports. Both servers completed `CREATE DATABASE` and `CREATE TABLE`
with `ON CLUSTER`. We observed different values during a link cut, matching
values after reconnection and a passing `verify`. We also moved both nodes
to user Quadlet services, restarted each side and tested the strict boot
refusal with the other host's services stopped.

See the [recorded check](test/results/operations.md),
[upgrade notes](docs/operations.md#published-ports-and-restarts) and
[earlier CI run](https://github.com/fjvbn2003/clickduet/actions/runs/48927753722).
The original performance numbers above come from the one-machine runs.

## Not measured

- Rootful Podman and host directories for server or Keeper data.
- Physical failures, long-distance networks and CPUs without AVX2.
- Data beyond tens of megabytes, sustained load, schema changes during a
  split, ClickHouse versions other than 26.8.61.11, upgrades.

## Documentation

- [examples/README.md](examples/README.md): the order of use on two servers.
- [docs/routing.md](docs/routing.md): sending clients to the right node with a load
  balancer.
- [docs/design.md](docs/design.md): why one voter and one learner, what the
  probes showed, how `promote`, `rejoin` and `salvage` work, limits.
- [docs/scenarios.md](docs/scenarios.md): every scenario and its numbers.
- [SECURITY.md](SECURITY.md), [CONTRIBUTING.md](CONTRIBUTING.md),
  [CHANGELOG.md](CHANGELOG.md).

## License

MIT No Attribution. See [LICENSE](LICENSE).

## Related

Two service nodes. No automatic promotion. Check the old writer is isolated before changing who can write.

[Two-VM trial](test/results/operations.md) · [Two manual recovery drills](test/results/manual-recovery.md) · [Expired approval and rejoin](test/results/approval-expiry.md)

[Restore drill](https://fjvbn2003.github.io/duet-lab/recovery.html?engine=clickhouse) · [Compare alternatives](https://fjvbn2003.github.io/duet-lab/compare.html?tool=clickduet&lang=en) · [Tool guide](https://fjvbn2003.github.io/duet-lab/tools.html?tool=clickduet&lang=en) · [12 recovery cases](https://fjvbn2003.github.io/duet-lab/cases/)

Two-node tools in the same series: [pgduet](https://github.com/fjvbn2003/pgduet) (PostgreSQL) · [mariaduet](https://github.com/fjvbn2003/mariaduet) (MariaDB) · [valkeyduet](https://github.com/fjvbn2003/valkeyduet) (Valkey) · [etcdduet](https://github.com/fjvbn2003/etcdduet) (etcd) · [weedduet](https://github.com/fjvbn2003/weedduet) (SeaweedFS) · [sqliteduet](https://github.com/fjvbn2003/sqliteduet) (SQLite) · [couchduet](https://github.com/fjvbn2003/couchduet) (CouchDB) · [natsduet](https://github.com/fjvbn2003/natsduet) (NATS JetStream) · [s3duet](https://github.com/fjvbn2003/s3duet) (S3) · [ociduet](https://github.com/fjvbn2003/ociduet) (OCI images) · [gitduet](https://github.com/fjvbn2003/gitduet) (Git). [Duet Lab](https://github.com/fjvbn2003/duet-lab) compares them and ships the offline kit.

[Report a problem or share a trial](https://github.com/fjvbn2003/clickduet/issues/new/choose) · [Branches](BRANCHING.md) · [Security](SECURITY.md)
