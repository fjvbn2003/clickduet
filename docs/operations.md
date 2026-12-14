# Operating clickduet

[Operator approval and recovery](recovery.md)

[Rolling reboot on two guests](../test/results/operations.md#rolling-reboot) · [Observations](../test/results/rolling-reboot.json)

[한국어](operations.ko.md) · [Quick start](../README.md#quick-start) · [Security](../SECURITY.md)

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
3. After reviewing `rejoin` and confirming with `rejoin --yes` on the returning host, inspect `salvage` before considering `--apply`. Inspection uses a scratch table. Only insert-only workloads with the right duplicate semantics are suitable. Review mutations, deletes, legitimate duplicate rows and schema changes manually.
4. Confirm the same epoch, drained queues and matching replicated tables. Repeat from both nodes.

```sh
bin/clickduet keeper mntr
bin/clickduet check --json
bin/clickduet verify --wait 60
```

### Published ports and restarts

Each server must recognize its own [distributed DDL tasks](https://github.com/ClickHouse/ClickHouse/blob/26.8/src/Interpreters/DDLTask.cpp#L357-L390). For IPv4 addresses, the generated cluster uses stable per-node aliases. The local alias resolves to loopback inside its container. Its peer resolves that alias to the advertised IP. The interserver address remains the advertised host.

Before upgrading an existing pair, pause writers and DDL, inspect `system.distributed_ddl_queue`, and resolve unfinished tasks. Back up both volumes and both configuration directories. Recreate containers using the saved configuration and volumes (`down`, then `up` for directly managed nodes). Restart one host at a time, confirm health between hosts, then test DDL on a scratch database. Inspect actual schemas before retrying a timed-out DDL.

For a Podman node set up with `up`, the generated `quadlet` units require the existing voter to check the peer before starting. Stop directly managed containers before handing control to systemd. Use one supervisor per node. After role or epoch changes regenerate both units and reload systemd. An ordinary runtime restart can bypass the guard.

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

## Checking a recovered link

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
