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

The network cut, rolling reboot and [expired approval drill](approval-expiry.md)
used the same `bin/clickduet` file and container image. Compare the digest
below with `sha256sum bin/clickduet` before using these observations.

```text
988a250f2c3ee6fe7865593a8521fecba08b6b50bd9c9fb7a46be74277fc9ef0  bin/clickduet
```

- Two x86-64 KubeVirt guests on separate workers, each with 4 vCPUs and
  5 GiB provisioned memory, Rocky Linux 9.8, SELinux enforcing and
  rootless Podman 5.8.2. Both used `docker.io/clickhouse/clickhouse-server:26.8`. The
  recording includes the container image ID and SHA-256 of the code.
- The guests communicated over WireGuard. A temporary rule inside
  guest B dropped traffic to and from A.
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

The two linked drills used an earlier build. In those drills we killed
the original processes and halted A, confirmed that B stayed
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
The writer was idle during each reboot. The three service pairs
shared these two guests. Each pair kept its original roles.

| Operation | Both read before the next write | Both read after |
| --- | --- | --- |
| Move to Quadlet | `v1` | `v2` |
| Reboot B | `v2` | `v3` |
| Reboot A | `v3` | `v4` |

Strict boot was enabled for Keeper. An additional Ubuntu 24.04 Quadlet run with Podman 4.9.3 checked distributed DDL, replica reads and explicit refusal to start an isolated voter.

**The reads passed, but shutdown failed.** During each requested reboot,
systemd recorded failed units for both the server and Keeper. Podman
control processes exited with status 125. In a later stop of both units
in one request, Keeper stopped first on B. The server logged connection
errors and reached the 60 second stop timeout. It exited with status 137.
The same request completed on A. The cause of the reboot errors remains
open. A successful read after reboot cannot rule out a forced stop.

## Stopping the server first

[Planned maintenance](../../docs/operations.md#planned-quadlet-stop) · [한국어](../../docs/operations.ko.md#quadlet-계획-정지) · [Ordered service events](quadlet-stop.json)

We created a fresh ClickHouse 26.8.61.11 pair on the same two guests.
We ran the [stop example](../../examples/stop-quadlet.py) as the user
who owned the containers, waited for the server to stop before stopping
Keeper, and inspected both units and the journal. The two services on
each host returned `Result=success` and `ExecMainStatus=0`. Strict
boot remained on. We rebooted one host at a time.

| Host | Server stopped (UTC) | Keeper stopped (UTC) | Result before continuing |
| --- | --- | --- | --- |
| B | 21:44:34 | 21:44:35 | First tunnel check failed. A separate check passed. Both read `v2`. |
| A | 21:46:54 | 21:46:55 | Tunnel and both reads passed. Both read `v2`. |

Times are from the guest journals on 2026-12-15 at one-second resolution.
On B we paused after the failed transport check. We did not reboot again
or repeat a write. Each reboot changed only the intended guest's boot ID.
After both recoveries we wrote `v3` once, read it on both hosts and ran
`verify`. Both metric formats passed `promtool`. We then stopped B and A
in turn. Volumes remained, containers were absent, and a second `--apply`
on each host returned 1 without another stop. We removed the test environment.

This single follow-up covered a quiet writer and intact disks. It leaves
host shutdown without the explicit stop, power loss, service under load
and lost storage untested by the new procedure. A reboot never authorizes
a role change.

## Ubuntu 24.04

[Machine-readable results](ubuntu-quadlet.json) · [Check network DNS](../../docs/operations.md#podman-network-check) · [한국어](../../docs/operations.ko.md#podman-네트워크-점검)

**Check the last exit status even if the service is running again.**
We kept the same ClickHouse 26.8.61.11 image, CLI and stop helper as
in the Rocky Linux maintenance test. Ubuntu 24.04.5 used systemd 255,
rootless Podman 4.9.3 and CNI. We tested two layouts.

### Two local nodes in one VM

Our first attempt stalled with Keeper name resolution errors. We
interrupted it. With container DNS unavailable, the revised network
check refused to start a pair on either guest. We installed the CNI
`dnsname` plugin, created fresh networks and checked DNS again.

Before creating the table we asked systemd to restart each server and
its Keeper together. Both servers exited with status 137 after 60
seconds, then started again. We also stopped B to test isolation.
That server exited with 137 again. Strict boot refused to start the
voting Keeper on A without the peer. After B came back, the operator
explicitly restarted the voter.

We inserted row `42`, stopped the **server first** on B, waited for
success and then stopped Keeper. We started B, read `42` on both
nodes and repeated the sequence on A. A previous test passed its
reads but forced both servers down during cleanup. The revised
[Quadlet test](../quadlet.sh) checks the same stop order at the end.
All eight service stops after the insert returned 0, including cleanup.

### Two separate VMs

We placed the two KubeVirt guests on different workers and used one
WireGuard link. We migrated a table containing `v1` to Quadlet, verified
a second write (`v2`) and paused writes. The preview left each pair of
services running. We applied the ordered stop and verified both exits
before each reboot. Each time only the intended guest changed boot ID.

| Rebooted host | Server stopped | Keeper stopped | Tunnel check | A and B after recovery |
| --- | --- | --- | --- | --- |
| B | 00:01:00 | 00:01:00 | Failed, paused, passed on recheck | `v2`, `v2` |
| A | 00:02:35 | 00:02:36 | Passed | `v2`, `v2` |

Times are UTC on 2026-12-16 with one-second resolution. The first
tunnel check after reboot failed on B. We paused and verified
the link independently without repeating a reboot or a write.
The cause of the failed check is unknown. We required a working link,
both reads, active units and a passing `verify` before proceeding.

We wrote `v3` after both reboots and read it on both guests. Both
metric formats passed `promtool`. After the final ordered stops the
data volumes remained and a second `--apply` refused to proceed.
The controller finished B before requesting A. The final UTC logs
appear to overlap by one second. Immediately afterwards the guest clocks
differed by about 1.1 seconds. Per-boot monotonic journal times on each
guest confirmed that the server finished before Keeper began stopping.
Use the command results and each host's event order when clocks disagree.

We removed the guests and their disks. This was planned maintenance
with intact storage and no concurrent writers. It does not measure
recovery time under load or justify a promotion.
