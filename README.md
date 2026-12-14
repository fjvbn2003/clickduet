# clickduet

Replicated ClickHouse on **two servers**: no third node, no shared volume, no
Kubernetes. Two containers per server, started with Podman or Docker by one
Python file.

[한국어](README.ko.md)

> **Read this first.**
>
> - clickduet does **not** fail over by itself. When the server that holds
>   the voting Keeper (the *lead*) is lost, the other one (the *follow*) keeps
>   answering `SELECT` and refuses `INSERT` until a person runs
>   `clickduet promote` on it. Two nodes cannot tell a dead peer from a cut
>   cable, and this tool does not pretend otherwise.
> - A promote **can lose inserts** the old lead acknowledged in its last
>   moments, and the promoted node cannot know whether it did.
> - **Split brain is possible**: promote during a link cut, or let the old
>   lead restart by itself after a promote, and both servers accept writes.
>   `status` shows it, `rejoin` and `salvage` repair it; nothing prevents it.
> - Version 0.1.0 was measured on **one machine** (arm64, Docker), the two
>   nodes as containers. Two real hosts, x86_64 and Podman are **not
>   measured**. See [Not measured](#not-measured).
>
> If you can get a third machine, even a small one, run a three-node Keeper
> instead. That is the supported layout and it fails over without you.

## Who this is for

You operate ClickHouse on premises. You were given two servers. You cannot
use Kubernetes, there is no shared storage, and nobody will approve a third
machine for a coordination service. You still want both servers to hold all
the data and to keep serving when one of them dies.

## Why not ...

| Option | Why it does not fit two servers |
|---|---|
| Three ClickHouse Keepers | Needs a third machine. With two of the three on one server, losing that server loses the majority. |
| Two voting Keepers | A majority of two is two: losing either server stops all writes. Worse than one voter. |
| One Keeper on one server | Losing that server loses Keeper's state. The survivor has data and no replication metadata. |
| Two independent servers and a `Distributed` table writing to both | No Keeper at all, but nothing repairs a replica that missed writes, and there is no deduplication across them. |
| Asynchronous copy (`clickhouse-backup`, `remote()` in a cron job) | A second copy, not a second server: it lags by the interval and takes no writes. |

clickduet runs **one voting Keeper and one learner**. The learner gets
Keeper's log and never votes, so the voter is a majority by itself. When the
voter's server is lost, `promote` force-recovers the learner into the only
voter. That this works, and what goes wrong when the old voter returns, was
measured first; the design follows the measurements
([docs/design.md](docs/design.md)).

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

Requirements on each server: Podman or Docker, Python 3.6+, the image
`clickhouse/clickhouse-server:26.8`. Ports 9000, 9009, 9234 and 9235 open
between the two servers and to nobody else. `bin/clickduet` is the whole
tool: copy that one file to both servers and put it on the `PATH`.

```sh
# once, on one server; copy the file to the other
umask 077; clickduet secret > pair.secret

# server 1 (192.0.2.11)
clickduet up --node-id 1 --role lead   --advertise 192.0.2.11 --peer 192.0.2.12 --secret-file pair.secret

# server 2 (192.0.2.12)
clickduet up --node-id 2 --role follow --advertise 192.0.2.12 --peer 192.0.2.11 --secret-file pair.secret

clickduet status
clickduet client          # clickhouse-client as the local admin
```

```sql
CREATE DATABASE app ON CLUSTER duet;
CREATE TABLE app.events ON CLUSTER duet (ts DateTime, id UInt64, body String)
  ENGINE = ReplicatedMergeTree ORDER BY (ts, id);
```

A server without internet access gets the image and the program from one
file: `clickduet bundle` on a connected machine, `clickduet load` on the
server. The whole sequence, including failures, is in
[examples/README.md](examples/README.md).

## Commands

| Command | What it does |
|---|---|
| `up` | Start this node (server and Keeper) and join the pair. A lead whose peer was promoted meanwhile does not start Keeper. |
| `status` | Roles, epochs, Keeper membership, read-only tables, queues, and one quorum insert timed end to end. Exit 0 healthy, 1 degraded. |
| `verify` | Compare the replicated tables of both nodes. Exit 0 identical, 1 different, 2 cannot compare. `--json`. |
| `promote --accept-data-loss` | On the follow, when the lead is lost: make this node the lead. |
| `rejoin` | On the old lead when it is back (or on a follow that lost its disks, with `--wipe`): follow the peer. Unknown parts are set aside, never deleted. |
| `salvage` | Count the rows in the set-aside parts that the tables do not have. `--apply` inserts them. |
| `join` | On a follow: create the peer's replicated tables here. |
| `guard` | Exit 1 if this lead was superseded. For a systemd unit's `ExecStartPre`. |
| `bundle`, `load` | Carry the image and the program to an offline host in one checksummed file. |
| `quadlet` | Write Podman Quadlet units for this node. **Not measured.** |
| `down` | Remove this node's containers. Data and config stay. |
| `client`, `keeper` | `clickhouse-client` on this node; a Keeper four-letter command. |
| `secret`, `version` | A new shared secret; versions for a bug report. |

## What happens when

Measured with ClickHouse 26.8.61.11; medians where a scenario was repeated.
The complete table, with both runs, is in
[docs/scenarios.md](docs/scenarios.md).

| Event | What happens | Measured (run 1 / run 2) |
|---|---|---|
| Both nodes up | Both accept reads and writes. | `status` quorum insert: median 47 / 55 ms from the lead, 54 / 49 ms from the follow (s01) |
| The follow is killed | The lead keeps accepting writes: 80 of 80 INSERTs. The follow catches up by itself when it is back. | caught up 5.5 / 3.6 s after its containers started (s03) |
| The follow was away while the lead wrote and merged 1000000 rows | It fetches the merged part. | all rows 5.6 / 5.6 s after its containers started (s11) |
| The follow lost its disks | `rejoin --wipe` refills it. | 2000000 rows (15.62 MiB): 4.9 / 5.2 s (s12) |
| The lead's containers are killed | The follow's INSERTs fail, `SELECT` keeps working. No failover. | first error after 5.2 / 5.1 s, all tables read-only after 5.3 / 5.2 s (medians of 5; s04) |
| The link is cut | The lead keeps accepting writes. The follow turns read-only, later than above. | read-only after 17.9 to 30.1 s, median 29.9 / 29.9 s; writable 0.4 / 1.1 s after the link is back (s05) |
| `promote` on the follow | The follow becomes the lead and accepts writes. | 25.3 / 25.7 s from command to exit 0 (medians of 3; s06) |
| ... what was lost | Acknowledged single-row INSERTs not on the promoted node right after the promote. | 0, 0, 0 of 184, 178, 180 / 0, 0, 3 of 180, 180, 179 (s06) |
| The old lead's machine boots | **It accepts writes again**; the promoted Keeper is not disturbed. | first INSERT accepted 5.5 to 5.7 s after its containers started (s06, s15) |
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
- A promote can lose acknowledged inserts. `insert_quorum = 2` on the
  inserts that must not be lost closes that window and makes them fail
  whenever the other node is down (s17).
- Nothing fences a superseded lead. If its machine boots, the runtime
  restarts its containers and it accepts writes again within seconds (s06).
  Start nodes with `clickduet up`, which asks the peer first, and keep
  applications away from the old lead until `rejoin` has run.
- `salvage` compares whole rows. Identical rows count once, and a row the
  pair has changed since is inserted again in its old form.
- A planned change of roles (`down`, `promote`, `rejoin`) stops writes for
  about 55 s (s14).
- The Raft port has no authentication. Firewall it to the peer
  ([SECURITY.md](SECURITY.md)).
- One shard, two replicas. No TLS between the nodes in 0.1.0.

## Not measured

- **Two separate hosts.** In particular `CREATE ... ON CLUSTER` when each
  node reaches the other through published ports. Replication and the tool's
  own commands do not depend on it; if it does not work in your layout,
  create tables on one node and run `clickduet join` on the other.
- **x86_64 and Linux outside CI.** The CI runs the scenarios and the Keeper
  probes on GitHub's ubuntu-24.04 x86_64 runners with Docker 28.0.4 and with
  Podman 4.9.3 as the runner's unprivileged user; all checks pass with both
  (run [48927753722](https://github.com/fjvbn2003/clickduet/actions/runs/48927753722)). The amd64 image needs AVX2 (x86-64-v3); a CPU without it was not
  tried.
- **Rootful Podman**, SELinux, host directories as volumes.
- **Quadlet units and `guard` under systemd.**
- Data beyond tens of megabytes, sustained load, schema changes during a
  split, ClickHouse versions other than 26.8.61.11, upgrades.

## Documentation

- [examples/README.md](examples/README.md): the order of use on two servers.
- [docs/design.md](docs/design.md): why one voter and one learner, what the
  probes showed, how `promote`, `rejoin` and `salvage` work, limits.
- [docs/scenarios.md](docs/scenarios.md): every scenario and its numbers.
- [SECURITY.md](SECURITY.md), [CONTRIBUTING.md](CONTRIBUTING.md),
  [CHANGELOG.md](CHANGELOG.md).

## License

MIT No Attribution. See [LICENSE](LICENSE).
