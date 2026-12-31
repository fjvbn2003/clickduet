# Operating clickduet

[Operator approval and recovery](recovery.md)

[Rolling reboot on two guests](../test/results/operations.md#rolling-reboot) · [Observations](../test/results/rolling-reboot.json)

[한국어](operations.ko.md) · [Quick start](../README.md#quick-start) · [Routing](routing.md) · [Security](../SECURITY.md)

## Podman network check

Use the account that runs the containers on **each host**. For a new,
disposable pair using the default name, first create the dedicated
network once with `podman --remote=false network create clickduet-net`.
If the network exists, check ownership before using it. Never remove a
live network as a troubleshooting step. For `--name NAME` the default
network is `NAME-net`. Substitute the shared local network if you set
`--network`.

```sh
podman --remote=false info --format '{{.Host.NetworkBackend}}'
podman --remote=false network inspect --format '{{.DNSEnabled}}' clickduet-net
```

The first line identifies the backend. Expect `true` from
[network inspect](https://docs.podman.io/en/v4.9.3/markdown/podman-network-inspect.1.html).
If you get `false` or an error, stop here. On minimal Ubuntu 24.04 with
Podman 4.9 and CNI, we installed
`golang-github-containernetworking-plugin-dnsname` and tested a new
network. For Netavark, check `aardvark-dns`. Installing a plugin may
leave existing networks unchanged.

On a new Podman node, `clickduet up` looks for `DNSEnabled=true` on at
least one network shared by the server and Keeper (the default network
or one of the `--network` arguments). If it cannot confirm that, it stops
before saving the secret or starting either container. A network created
during the attempt may still exist. After fixing the backend, try a new
dedicated network. Keep the other options and add `--network NAME` to
your original command.

An existing node uses its saved configuration. Check DNS on both hosts
before starting the pair. Even a `true` flag cannot tell you whether the
server can resolve `NAME-keeper` during a partition. If you see
`Cannot use any of provided ZooKeeper nodes`, check name resolution
inside the server container, the local network and Keeper. Keep the
data and configuration intact. A DNS error does not tell you which
node should lead.

## Is replication healthy?

Run as the account that started the node. Examples use the default container and configuration. If customized, pass the same `--name` and `--conf` options as at setup.

```sh
bin/clickduet check --json --timeout 5
bin/clickduet check --prometheus --max-lag-seconds 59
```

`check` reads existing state. Use `status` when an actual test write is acceptable. Run `verify` separately to compare data. It can be expensive. Plan for a quiet interval.

| Signal | Interpretation |
| --- | --- |
| Exit 0 | The probe passed with the chosen threshold. |
| Exit 1 | Inspect the fault list. A valid degraded report is useful monitoring data. |
| Other exit, missing or invalid report | Treat monitoring as failed and inspect the configuration, permissions and runtime. |
| JSON schema 1 | `tool`, `healthy`, `nodes` (`local`, `peer`), `reasons` and numeric `metrics`. Missing measurements are unknown. |
| Prometheus | `duet_healthy{tool="clickduet"}` is 1 or 0. `duet_node_up` records probe responses. `duet_fault` appears only for active reasons. Tool measurements start with `duet_clickduet_`. |

The threshold above is an example. `--timeout` accepts 1 to 999 seconds per probe, default 5. Use a separate deadline for the whole command. A missing response can also mean that the probe lacks access.

The local state file is compared with running server macros. The probe checks distinct identities, complementary roles, matching epochs, Keeper membership, the learner connection and replication state on both servers.

- `local_lead` is 1 on the host of the voting Keeper. `queue_size` sums replication queue entries on both nodes.
- `lag_seconds` is the maximum absolute delay across the replicated tables. The default ceiling is 59 seconds. A nonempty queue alone does not trip the threshold.
- Configure the same `--name` and `--conf` as at startup. If the local server is unavailable the probe may be unable to query the peer through it.

## Verify the expected tables

Pause application writes and schema changes. Get the required names from
a trusted deployment record. For example, the service may need both an
orders table and its audit history.

```sh
bin/clickduet check --json
bin/clickduet verify --database shop --require-table shop.orders \
  --require-table shop.audit --wait 60 --json
```

Repeat `--database` to filter databases and `--require-table` for each
mandatory table. Supply exact names with one dot between components.
Every other eligible table in the selected databases is still compared.
Without `--database`, all eligible databases are in scope.

| Exit | Meaning |
| --- | --- |
| 0 | Selected checks matched, including any required tables. An existing table may have zero rows. |
| 1 | The comparison can report a difference, including a table visible on only one side. Inspect diagnostics and status. |
| 2 | Cannot compare. Check for a named database without a user `Replicated*MergeTree` table, an empty selection, a required table missing from both nodes or a read error. |

The `structure` array names each incompatible table and its reasons.
`table_definition` covers engine and keys. `columns` covers positions, names,
types and defaults. `keeper_path`, `replica_name` and `replica_count` flag a
different Keeper path, a shared replica name or a count other than two.
An attached replica can be offline. Check the actual Keeper endpoints,
replication queues, TTL, projections and full DDL separately.

### Views, other tables and users

`up` on a new follow and `rejoin --wipe` create only the replicated tables of
the lead. Materialized views, ordinary views, dictionaries, tables of other
engines, SQL users and roles are not copied. The command names them in its
last lines. `verify` lists every such object that only one node has. JSON
output has them in `not_replicated`. Grants, quotas, row policies, settings
profiles, SQL functions and named collections are neither copied nor listed.

A materialized view on one node only makes `verify` exit 1 when the table it
reads exists on both nodes. An INSERT on the other node does not reach the
target table of the view, and replication then gives both nodes the same
incomplete table. View definitions are not compared. These are listed
without a failure:

- `refreshable MaterializedView`. Running it on one node can be intended.
- `local-source MaterializedView`. Every reported input is a system
  table or is absent on the other node, as with a local Kafka table.
- Other objects and users.

For example, suppose the dependencies list includes both a local queue
and `shop.orders`. If both nodes have `shop.orders`, a missing incremental
view still counts as a difference. If the list contains an incomplete
row, `verify` exits 2 (`CANNOT COMPARE`). Check `system.tables` on both
nodes and repeat the comparison before deciding where to write.

In scenario `s12` we emptied B’s disks and got all two million rows back.
Two lines remained at the end of `rejoin --wipe`.

```text
app.n_mv     MaterializedView exists only on the peer
app_reader                       user exists only on the peer
```

After we recreated the view on B, `verify` said `IDENTICAL` and still
listed `app_reader`. Check that the application can connect and that new
inserts reach the view’s target table. In the test `app.w` held 21 rows
and the sum in the target table was 21 on each node.

Create what is missing before clients use the follow. Start with the users,
because a view can name one as its `DEFINER`. With both nodes up, `CREATE USER
IF NOT EXISTS ... ON CLUSTER duet` adds a user where it is missing. Use the
same password and repeat its grants with `ON CLUSTER duet`.

This prints the statement for a view on the lead. Run it on the follow:

```sql
SHOW CREATE TABLE app.daily_mv FORMAT TSVRaw;
```

It does not insert earlier rows as long as it has no `POPULATE`. A replicated
target table already has its rows. For rows that a missing view skipped,
compute the target table again from the source table.

A view without `TO` keeps its rows in a table named `.inner_id.UUID`. If that
table is not replicated, the view starts empty on the follow. If it is
replicated, the follow already has the table and the statement above fails.
Remove the follow's copy with ``DROP TABLE app.`.inner_id.UUID` SYNC``, on the
follow only and while the lead has all rows. Then print the statement with
its UUIDs on the lead and run it on the follow, which fetches the rows again:

```sql
SELECT create_table_query FROM system.tables
WHERE database = 'app' AND name = 'daily_mv'
SETTINGS show_table_uuid_in_table_create_query_if_not_nil = 1 FORMAT TSVRaw;
```

The reads are independent. A change followed by a reversal may be missed.
Aggregate hashes can collide. Compare acknowledged writes and business
invariants separately before resuming traffic. A match never changes the
writer. See [tested failure cases](../test/results/verify-scope.md).

## Resolve an uncertain insert

With `insert_quorum = 2` a timeout can mean that one server has the row.
In [s17](scenarios.md#s17-insert_quorum--2) the client got code 319 while
the row was already on A. A failed request can also leave no row.

1. Give each write a stable application ID. Save the intended payload and ID
   outside the pair before sending. Keep a timed-out operation pending.
2. Pause retries for that ID. Query both local tables by ID when safe, compare
   the payload and reconcile again after replication settles. A stale or
   unreachable B cannot establish absence. If two rows match or the payload
   differs, stop and investigate.
3. Use an application idempotency check. For a retry that relies on ClickHouse
   [insert deduplication](https://clickhouse.com/docs/guides/developer/deduplicating-inserts-on-retries),
   verify the settings and window first. Reuse identical blocks and the same
   token for that operation only. Check downstream views separately. If the
   outcome is still unknown, keep it in the reconciliation queue.

## Collect from a scheduler

With [Duet Lab](https://github.com/fjvbn2003/duet-lab) checked out alongside this repository, run the following once a minute as the same operator. Use a private writable directory already configured in node_exporter and readable by the exporter.

```sh
../duet-lab/duet-lab collect --pair west --directory /var/lib/node_exporter/textfile_collector \
  bin/clickduet --max-lag-seconds 59
```

[Collector setup and alert rules](https://github.com/fjvbn2003/duet-lab/tree/main/monitoring) cover failed probes, missing files and stale samples. Treat an alert as a request to investigate. Never automate a role change or repair from this signal.

## Recovery checklist

The CLI locks local lifecycle operations by OS account and container name. Independent hosts or other accounts can still issue competing commands. Coordinate across sites before acting. Retain independent backups and record both nodes' roles and the last application writes you can confirm.

1. Confirm who serves writes. Compare both epochs and inspect Keeper membership. Stop application writes and isolate any stale voter before rejoining it. Preserve the server and Keeper volumes, configuration and detached parts.
2. For an unreachable lead, investigate both servers through an independent channel. On the follow, review `promote --plan` and the [approval procedure](recovery.md). It cannot tell how much the old lead acknowledged. Fence the old host before accepting data loss.
3. After reviewing `rejoin` and confirming with `rejoin --yes` on the returning host, inspect `salvage` before considering `--apply`. Inspection uses a scratch table and reads only the parts `rejoin` set aside. Partitions you detached yourself are listed as skipped. Only insert-only workloads with the right duplicate semantics are suitable. Review mutations, deletes, legitimate duplicate rows and schema changes manually.
4. Confirm the same epoch, drained queues and matching replicated tables. Repeat from both nodes.

```sh
bin/clickduet keeper mntr
bin/clickduet check --json
bin/clickduet verify --wait 60
```

### Published ports and restarts

Each server must recognize its own [distributed DDL tasks](https://github.com/ClickHouse/ClickHouse/blob/26.8/src/Interpreters/DDLTask.cpp#L357-L390). For IPv4 addresses, the generated cluster uses stable per-node aliases. The local alias resolves to loopback inside its container. Its peer resolves that alias to the advertised IP. The interserver address remains the advertised host.

Before upgrading an existing pair, pause writers and DDL, inspect `system.distributed_ddl_queue`, and resolve unfinished tasks. Back up both volumes and both configuration directories. Recreate containers using the saved configuration and volumes (`down`, then `up` for directly managed nodes). Restart one host at a time, confirm health between hosts, then test DDL on a scratch database. Inspect actual schemas before retrying a timed-out DDL.

For a Podman node set up with `up`, the generated `quadlet` units require the existing voter to check the peer before starting. Stop directly managed containers before handing control to systemd. Use one supervisor per node. After role or epoch changes regenerate both units and reload systemd. Do not use runtime commands to start the containers.

## Protect a stopped voter

Use `up` for direct containers. During launch it creates a private,
empty directory under `--conf` named `.keeper-start` for the voting Keeper
or `.keeper-recovery` during recovery. The required read-only bind at
`/run/clickduet-start` loses its host source immediately after the
runtime call. A completed operation leaves no startup directory.
This does not lock the server or learner. A privileged user, an old
container or service, a copied volume or a false fencing declaration
can defeat the protection. Always isolate both network and power paths.

1. For an upgrade use a healthy pair. Stop application reads and writes
   and DDL. Confirm the epoch and all required tables on both nodes.
   Take and test independent backups. Preserve the saved configurations,
   all volumes, image IDs and logs. Confirm a single supervisor per host.
2. Replace older direct containers one node at a time, learner first.
   Run `down`, check the exact IDs are gone, then `up` with the existing
   name, configuration and runtime. The original volumes must remain.
   Never use `--wipe` or an isolated start to pass an upgrade check.
3. Require `status` and `verify --require-table database.table --wait 60`
   for your actual inventory before moving to the voter. Budget downtime
   during voter restart. Repeat the checks. Local SQL availability alone
   is insufficient. Normal join also waits for the canary and writable
   local replicated tables. A writable session cannot prove that every
   row arrived. Reconcile client records before reopening traffic.
4. For user services, follow the [Quadlet procedure](recovery.md#moving-from-quadlet-to-manual-recovery).
   Each generated Keeper unit guards its own start. A direct and a managed
   start must never race on the same storage.

Use paths visible to a local runtime, without commas, double quotes or
newlines. A killed CLI, power loss or runtime timeout may leave an
operation in doubt. Isolate traffic. Disable other supervisors and
confirm no outstanding operation or delayed runtime request. Check both
actual processes, IDs, epochs, mounts and logs. Never create either
directory by hand. Only the owner may use `rmdir` on a confirmed,
abandoned empty directory. Stop if it is a link, changed or nonempty.
A missing path or failed command cannot prove that a host is fenced.

## Change the ClickHouse image

`up` keeps the image that the node was set up with. It refuses another
`--image` unless `--set-image` is given and both containers are removed.
`CLICKDUET_IMAGE` is only the default of the first `up`.

1. Check the pair with `status` and `verify`. Make a backup.
2. On the follow run `down`, then `up --image NEW --set-image`. Wait for
   `status` and `verify` to pass.
3. Repeat on the lead. It takes no inserts while it restarts.

If the new image cannot be pulled, `up` fails and the new name stays saved.
Repeat it, or go back with `up --image OLD --set-image`.

For Quadlet stop both units first, then write them again with
`quadlet --image NEW --set-image`. `version` says when a container was made
from another image than the saved one.

Scenario s24 uses a second tag of the same image. A change of the ClickHouse
version was not tested, and the Quadlet steps were not run. Read the release
notes about running two versions together.

## Rehearse first

Run `./duet-lab run clickhouse --report report.html` inside [Duet Lab](https://github.com/fjvbn2003/duet-lab) to see a disposable pair disconnect, disagree and converge. This rehearsal creates its own Docker containers and uses no production addresses.

## Stopping and restarting a node

`down` checks the name and container layout, stops by ID and only removes a
stopped container. It accepts an absent container. A failed runtime query
or an unconfirmed stop returns an error. Do not move traffic on the strength
of a failed stop. Isolate existing writers and check the runtime and service
manager before continuing.

Use `systemctl --user` for systemd-managed services. Coordinate restarts
with the service manager so it cannot recreate a container while the CLI is
working on it. Run `systemctl --user daemon-reload` after replacing a unit.

### Planned Quadlet stop

**Stop the server first. Check it before stopping Keeper.** Keeper
starts after the server so its boot guard can query the peer. When
systemd stops both in one job, Keeper can stop first. In our [two-host
trial](../test/results/operations.md#stopping-the-server-first) a server
then hit its stop timeout. Reversing the names in one command cannot
enforce the required order.
[On Ubuntu 24.04](../test/results/operations.md#ubuntu-2404), grouped restarts
left both servers running after forced exits. Ordered stops on two VMs
completed cleanly. After reboot, wait for the peer link and both data
checks even if SSH already works.

Use this example for one host with both generated rootless units running.
Arrange exclusive access, block application traffic, pause external
restarts and preserve a restorable backup. For planned maintenance wait
for replication and compare both copies. During [manual recovery](recovery.md#moving-from-quadlet-to-manual-recovery)
keep the former lead isolated and follow the recovery checklist.

From the repository root, as the account that owns the units, replace
`NAME` with the original `--name` (default `clickduet`). Preview first.

```sh
python3 -B examples/stop-quadlet.py --name NAME
```

Expect the local node number, server then Keeper, and `Preview only.
No service was stopped.` Match the host and both units to your records.
Only then request the stop.

```sh
python3 -B examples/stop-quadlet.py --name NAME --apply
```

Expect exit 0 and two lines like these after the plan.

```text
Stopped and checked NAME.service
Stopped and checked NAME-keeper.service
```

The [example](../examples/stop-quadlet.py) checks the local units, Podman
labels and container IDs. It requires inactive services with
`Result=success`, `ExecMainStatus=0` and absent containers by name and ID.
It cannot fence a host or prevent a concurrent start. Confirm the
original volumes remain and inspect the journal.

```sh
journalctl --user -b -u NAME.service -u NAME-keeper.service --no-pager
```

**Stop on any discrepancy.** A timeout, a failed unit, status 125 or
137, or a missing service requires review. One unit may already be
stopped. Do not retry blindly, start a service just to stop it or
promote the peer. Keep traffic blocked and check Podman and both journals.
A second apply against stopped units is refused.

For planned maintenance only, reboot one host at a time. Inspect the
previous journal with `-b -1` and confirm the peer's boot ID is unchanged.
Recheck the tunnel, the SQL path below, `check`, `verify` and a known
application value on both hosts before touching the next host. Our
first tunnel check after B restarted failed. We paused and repeated
only the read checks. If this is a recovery handoff, return to the
[recovery steps](recovery.md#moving-from-quadlet-to-manual-recovery) without rebooting.

## Checking a recovered link

For a managed restart, a local `SELECT 1` on B only confirms that B
responds locally. Before asking the lead to check B, read the peer
identity from A's server over the same path that the guard uses.

```sql
SELECT macro, substitution
FROM clusterAllReplicas('duet_peer', system.macros)
WHERE macro IN ('duet_node', 'duet_role', 'duet_epoch')
ORDER BY macro
SETTINGS connect_timeout_with_failover_ms = 1500,
         connections_with_failover_max_tries = 1
```

Use an authenticated SQL session on A. Check the expected node, role and
epoch against the saved state. If the read fails or gives an unexpected
answer, leave Keeper stopped and investigate. This query cannot authorize
a start. Keep the [managed guard](recovery.md) in place. The
[Quadlet drill](../test/quadlet.sh) waits for the read path before running
the guard and checks that the refused unit never retried on its own.

`status` makes up to three attempts to read the peer's identity after
connection errors. It checks the live local role and epoch against the
state file and expects exactly the configured Keeper voter and learner.
It skips the quorum write while its read checks report degradation.
A failed write is never retried by this probe. Use `check` for continuous
read-only monitoring and run it on each node.

If both servers claim to lead, immediately isolate client writes to both.
Preserve detached parts and copies of the data and metadata, then inspect
both live identities, epochs and application records. Reconcile changes and
verify backups before choosing a survivor. A higher epoch cannot establish
that all acknowledged writes survived. A timeout never identifies the
authoritative node or grants permission to promote it.

## Port settings

New installations publish to `127.0.0.1` by default (9000, 8123, 9009, 9181, 9234/9235).
For replication across hosts, use the private IPs shown in the
[quick start](../README.md#quick-start) with your own link addresses.
An explicit `--publish` list replaces all default server mappings.
A port mapping without the host IP can publish on every interface.

For Keeper, set `--raft-bind` to the private link address independently.
The example publishes 9000 and 9009, omits HTTP 8123 and keeps the
Keeper client port 9181 local to the host. Allow only the peer on both
9234 and 9235 because the active Raft port changes with the epoch.
Protect plaintext traffic with a private encrypted link.

`--run-arg`, `--server-run-arg` and `--keeper-run-arg` take a limited
set of options with values, including `--add-host`, `--network`, `--user`,
`--memory`, `--cpus` and `--ulimit`. See `EXTRA_OPTIONS` in the executable
for the full list. Extra options cannot replace the container, name,
restart policy, entry point or published ports. The check includes saved
options. Host networking is unsupported.

Existing nodes retain their mappings. Passing different port settings to
`up` stops the operation. During a healthy maintenance window freeze
traffic, verify both copies and backups and save the private `state.json`.
Work one node at a time, learner first. Stop the managing service or
remove direct containers with `down`. Review and edit only `publish` and `raft_bind`
in that file. Preserve its owner and permissions. Review `up --dry-run`
or `quadlet --dry-run` and recreate using the same supervisor. For units,
regenerate them and reload the user manager. Confirm peer connectivity
and data before changing the other node.

Inspect the runtime's `port` output, firewall and container network routes.
Allow only intended clients and the peer. Loopback publication alone
cannot isolate local users or containers sharing a bridge.
[Docker before 28.0.0](https://docs.docker.com/engine/network/port-publishing/)
also allowed access to localhost publications from the same L2 network.
Check [Podman port settings](https://docs.podman.io/en/latest/markdown/podman-run.1.html)
when using Podman.
