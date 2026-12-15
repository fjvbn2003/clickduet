# A write across a broken link

[Evidence in JSON](two-guest.json) · [Operations guide](../../docs/operations.md) · [한국어 운영 가이드](../../docs/operations.ko.md)

On 2026-12-15 UTC we wrote `v1` on A, waited for B to see it,
interrupted traffic between the guests and wrote `v2` on A. We read
a row in a ReplicatedMergeTree table from both nodes at every step. Once traffic resumed, the
last value reached B without a promotion or a repair.

| Link | Read on A | Read on B | Check exit | Report |
| --- | --- | --- | --- | --- |
| Connected | `v1` | `v1` | 0 | Healthy |
| Partitioned | `v2` | `v1` | 1 | `peer_unavailable` |
| Reconnected | `v2` | `v2` | 0 | Healthy |

A ran the voting Keeper. Both VMs used the same cluster-wide DDL to create the database and table. A local read on B still returned the previous value during the split.

## How we checked

- Two x86-64 KubeVirt guests on separate workers, each with 4 vCPUs and
  5 GiB provisioned memory, Rocky Linux 9.8, SELinux enforcing and
  rootless Podman 5.8.2. Both used `docker.io/clickhouse/clickhouse-server:26.8`. The
  recording includes the container image ID and SHA-256 of the code.
- A temporary rule inside guest B dropped traffic to and from A.
  An independent management path stayed available. The observer ran
  `clickduet check --json --timeout 3` on site A with the pair settings.
  It waited for each row of the table above, then ran `verify --wait 60`.
- Prometheus 3.5.0 `promtool check metrics` accepted both the direct
  `check --prometheus` output and the textfile from `duet-lab collect`.

After verification, `down` succeeded twice on each guest. We checked
that the container was gone and the named data volume still existed.

This is a functional trial with one writer. Timing includes polling and
command startup. It cannot establish a loss bound, a latency target or a
guarantee of convergence after conflicting writes.

## Try the same sequence locally

From [Duet Lab](https://github.com/fjvbn2003/duet-lab), run the following
with a local Docker engine. The disposable Docker networks reproduce the
three observations using containers on one machine. See the [differences
between the two rigs](https://github.com/fjvbn2003/duet-lab/blob/main/docs/validation.md).

```sh
./duet-lab run clickhouse --json evidence.json --report report.html
```

### Starting under systemd

On a disposable rootless Podman host, [the Quadlet test](../quadlet.sh)
moved the pair under systemd and restarted each node. With the peer
stopped, strict boot prevented the voting Keeper from starting. After
recovery, `CREATE TABLE ... ON CLUSTER` succeeded and B returned row 42
inserted on A. An earlier two-guest exercise also checked distributed
DDL, service restarts and strict boot. These guards cannot fence a host
that has already started.

## Loss of the original writer

[Two manual recovery drills](manual-recovery.md) · [Observations](manual-recovery.json)

We killed the original processes and halted A, confirmed that B stayed
in its existing role, explicitly authorized recovery and rejoined A on
its original disk. Both copies contained the expected three values.
The two samples did not exercise concurrent traffic or a destroyed disk.

## Rolling reboot

[Machine-readable observations and source hashes](rolling-reboot.json)

On 2026-12-15 UTC we used two Rocky Linux 9.8 KubeVirt guests
on separate workers, rootless Podman 5.8.2, SELinux enforcing and lingering
user sessions. After moving the services to systemd with the generated units,
we rebooted B and then A. We required a changed kernel boot ID for each
restart and checked systemd, the read-only probe, both copies and `verify`.
The writer was idle during each reboot.

| Operation | Both read before the next write | Both read after |
| --- | --- | --- |
| Move to Quadlet | `v1` | `v2` |
| Reboot B | `v2` | `v3` |
| Reboot A | `v3` | `v4` |

Strict boot was enabled for Keeper. An additional Ubuntu 24.04 Quadlet run with Podman 4.9.3 checked distributed DDL, replica reads and explicit refusal to start an isolated voter.

These are orderly guest restarts with intact disks. They do not establish
availability under load, safety after a simultaneous outage or recovery
from lost storage. No role change is authorized by a restart.
