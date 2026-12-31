# Changelog

All notable changes to clickduet are recorded here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/) and the version
numbers follow [Semantic Versioning](https://semver.org/spec/v2.0.0.html).
While the version is 0.x, any release may change commands, options or output.

## [Unreleased]

- `up` on a new follow and `rejoin` name the views, tables and SQL users that this
  node lacks. `verify` lists them and exits 1 when only one node has a materialized
  view on a table that both nodes have. Before, it reported IDENTICAL while INSERTs
  on the rebuilt node did not reach the view's table. Refreshable views and views on
  a table of one node are only listed. JSON output has a new array,
  `not_replicated`. See
  [Views, other tables and users](docs/operations.md#views-other-tables-and-users).
- `up --image NEW` and `quadlet --image NEW` on an existing node are refused without
  `--set-image`. `--set-image` needs `--image` and both containers removed. Before,
  both kept the old containers and reported success. See
  [Change the ClickHouse image](docs/operations.md#change-the-clickhouse-image).

- Added `serve`, HTTP health checks for a load balancer. `/lead` and `/write` say
  where inserts may go, `/read` and `/read-stale` where reads may go. ClickHouse's
  own `/ping` and `/replicas_status` stay 200 on a follow that refuses inserts and
  on a lead that was superseded. `serve` only reads. See
  [docs/routing.md](docs/routing.md), with an HAProxy example and a systemd unit.
  A new CI job runs both.

- `rejoin --wipe` refuses while the lead still waits for parts that only this
  node has, and its preview names them. Before, the rebuilt pair replaced each
  of them by an empty part and `rejoin` reported success. In the test, three
  acknowledged rows were then on neither node, only in the retained old volume.
  A `rejoin` without `--wipe` delivers them. `--accept-data-loss` goes on
  without them.

- A `rejoin` after a longer outage no longer waits up to a minute for parts that
  the new lead had failed to fetch. ClickHouse doubles the pause between attempts
  up to 60 s, now 5 s. In the test, the time from Keeper having joined to both
  replicas being complete fell from 62.6 s to 5.1 s. An existing pair gets the
  setting when its configuration is written again, by a `rejoin` or by `down` and
  `up`.

- `rejoin` now marks the saved state (`"rejoining": true`) until both replicas are
  complete, so that `serve` keeps clients away from a half finished one. The mark
  goes when `rejoin --yes` ends with status 0, or when the node is promoted.
  Older versions ignore it.

- `verify` no longer reports `IDENTICAL` when the rows that differ hold a
  NULL. The content hash skipped every row with a NULL in any column, so in
  a split brain only the row count was compared. A partition with nothing
  but such rows was called different even when equal. MATERIALIZED columns are
  now part of the hash too. If you relied on an `IDENTICAL` with "the same
  rows in differently merged parts" for a table with Nullable or
  MATERIALIZED columns, run `verify` again. The output format is unchanged.
  A MATERIALIZED column added later with a changing expression such as
  `now()` can now be reported as different, as such a DEFAULT already was.

- `promote` and `rejoin` measure their waits with the monotonic clock. A
  clock step after an outage used to end the wait for Keeper at once.

- Added `promote --resume --peer-fenced RECORD`. It finishes a promotion
  that stopped after the new role was saved, for example because Keeper
  needed longer than `--wait`. Before, `promote` said "already the lead" and
  `up` stopped the working Keeper. `up` now refuses there and changes
  nothing. A node already in this state can be resumed after replacing the
  program. See the
  [recovery guide](docs/recovery.md#a-promotion-that-stopped-half-way).

- **Changed**. `salvage` reads only the parts that `rejoin` set aside
  (`ignored_`, and `clone_` after a long absence). It lists other detached
  parts as skipped. Before, `salvage --apply` inserted partitions that an
  administrator had taken out with `ALTER TABLE ... DETACH`. Use
  `--include-detached` for the old behaviour. `rejoin` no longer counts
  those parts either.

- `client --query "SELECT 1"` works. An option in front was refused as an
  unrecognized argument.

- Check both local Podman networks for container DNS before starting
  scenarios and Quadlet tests. Documented the [manual preflight](docs/operations.md#podman-network-check)
  for operators.

- Added a [planned stop for rootless Quadlets](docs/operations.md#planned-quadlet-stop).
  Stop and check the server before Keeper. Documented failures during
  reboot and a grouped stop, and a [two-host retest](test/results/operations.md#stopping-the-server-first).
  The generated boot order is unchanged.

- Read the system monotonic clock in whole seconds for operator confirmation
  on Python 3.6, where `clock_gettime_ns` is unavailable. Refuse promotion
  if either clock cannot be read. The five-minute window and one-use
  confirmation rules are unchanged.

- Check the actual SQL route from the lead to its returning peer in the
  Quadlet test. Local SQL on the peer can answer sooner. The strict
  startup guard and the requirement for manual recovery are unchanged.
  CI runs this drill in a separate job and requires a user systemd session.

- Added `make compare` to test two Keeper voters against one voter and
  a learner. It checks the client response while B is stopped and reads
  both copies after restarting B. [Results](test/results/verify-scope.md#keeper-votes).

- Reject an unknown scenario before starting any containers. Count an
  incomplete run or an empty scenario as a test failure. Require a
  nonempty set of distinct receipts from every writer in s06. Reject
  an unrelated client error or a failed readback in s17.

### Port defaults

- **Breaking**. New host port mappings default to loopback. Set `--publish` and `--raft-bind`
  explicitly for a two-host deployment. Existing containers and units
  keep their previous bindings. [Check your installation](docs/operations.md#port-settings).
- Restrict extra runtime arguments, including saved options, to supported
  network, identity, logging and resource controls.
- Reject explicit port settings that differ from the saved configuration.

### Verification

- Reject empty inventories and require a match for each `--database`.
  Repeat `--require-table database.table` to catch a required name missing
  from both catalogs. A covered empty table is valid.
- Recheck the selected metadata before reporting a match. Check
  table keys, column definitions and Keeper membership before comparing
  parts. Reject non-finite or negative retry intervals.

### Breaking changes

- Require a temporary read-only bind mount for standalone voting and
  recovery Keepers. [Recreate older containers](docs/operations.md#protect-a-stopped-voter)
  under maintenance. Inspect the stopped store through a read-only helper
  without reopening a startup path.
- During join wait for the local canary and replicated tables to have
  writable, unexpired sessions before reporting success. Recheck the
  expected schema and data independently.

- Require a five-minute, single-use `promote --plan` confirmation, a
  separate `--peer-fenced` record and explicit acceptance of possible
  write loss. Remove the promotion override `--force`. See the
  [recovery guide](docs/recovery.md) before upgrading.
- Check the identity of the server and Keeper and recheck the remote
  voter after backup. Existing leads require a peer response on restart.
  An isolated `up --alone` requires a fence record. Recreate old containers
  and regenerate both Quadlets when upgrading.
- Preview a rejoin without starting containers. Require `rejoin --yes`
  before replacing Keeper state. Rebuild with `--wipe` on fresh storage,
  keeping the previous server data. Account for the additional disk space.
- Keep a refused Keeper unit stopped. Use `up --inspect-follow` for a
  [manual handoff](docs/recovery.md#moving-from-quadlet-to-manual-recovery).
  Refuse recovery with ephemeral or automatically restarted containers.
  Validate both accepted and rejected Keeper handshakes.
- Limit systemd test cleanup to units owned by the test.

### Operations

- Record [two manual recovery drills](test/results/manual-recovery.md)
  on separate hosts, with a process kill, VM halt and rejoin on the original disk.

- Isolate test containers, volumes, networks and files by run. `make clean`
  lists runs. Use `make clean RUN=<run-id>` to remove one inactive run.
- Use a temporary image tag for the offline restore drill. Preserve existing tags.

- Recheck peer identity after a failed status query. Skip the write probe on role, epoch, identity, membership or other reported degradation.

- Record a rolling reboot on two guests, with checks and two-sided reads before and after every write.
- Add English and Korean contributor instructions, branch guidelines and issue templates.
- Pass the ClickHouse entrypoint through PodmanArgs so Podman 4.9 can generate both Quadlet services.

### Added

- Read-only `check` with JSON schema 1, Prometheus gauges and per-probe timeouts.
  See the [operations guide](docs/operations.md) and [two-guest trial](test/results/operations.md).
- Inspect epochs, Keeper membership, table queues and replica delay.
  Apply `--strict-boot` to the Quadlet Keeper guard.
- A per-user operation lock prevents overlapping local changes to the same target.

### Fixed

- Use stable DDL identities behind published ports. Regenerate configs on
  both nodes in a maintenance window, after draining queued DDL.
- Refuse a conflicting voter even at equal epoch. Stop recovery if shutdown
  cannot be confirmed, the peer is older or a volume is busy. Preserve Keeper
  backups after `down` and user files after failed initial setup.
- Carry runtime options into systemd units. Mask the image's unused default
  volume to avoid accumulating anonymous volumes.
- Publish complete Quadlet files atomically. Check container identity before
  shutdown. `down` now fails when the runtime cannot confirm a stop.

## [0.1.0] - 2026-12-14

The first version. The repository was published on 2026-12-14 (local time,
UTC+9).

### Added

- `up`: starts one node, two containers from the one ClickHouse image: the
  server and a ClickHouse Keeper. The lead's Keeper is the only voter, the
  follow's a learner. Each server uses the Keeper on its own node. A lead
  that finds its peer promoted does not start Keeper (`--strict-boot`,
  `--alone` for the case where the peer cannot be asked).
- `join`: on a follow, creates the peer's replicated tables from their
  definitions.
- `status`: roles and epochs of both nodes, Keeper membership, read-only
  tables, queue sizes, and one quorum insert timed end to end. Exit 0
  healthy, 1 degraded. Says so when both nodes claim to lead.
- `verify`: compares the replicated tables of the two nodes by their parts,
  falling back to counts and hashes per partition. `--json`, `--wait`.
- `promote --accept-data-loss`: on the follow, when the lead is lost.
  Force-recovers the learner Keeper as the only voter on the next epoch's
  Raft port. Refuses while the lead answers (`--force`).
- `rejoin`: makes a node follow the peer that was promoted. Parts the
  promoted node does not know are set aside, never deleted. `--wipe` refills
  an emptied node.
- `salvage`: counts the rows in the set-aside parts that the tables do not
  have; `--apply` inserts them.
- `guard`: exit 1 on a superseded lead, for a unit's `ExecStartPre`.
- `bundle` and `load`: the image and the program in one file with checksums,
  for hosts without internet access.
- `quadlet`: the two containers as Podman Quadlet units. Not measured.
- `down`, `client`, `keeper`, `secret`, `version`.

### Fixed after the first CI run (2026-12-10)

The first run on GitHub's x86_64 runners (Docker and Podman) found these.

- `rejoin` never finished when it came later than about 80 s after the
  `promote`: the promoted Keeper had stopped offering the old lead its place
  ("was not accepted by Raft after 20 retries"). Every Keeper config now sets
  `configuration_change_tries_count` to 100000. `rejoin` waits up to 900 s
  (was 300), explains the wait after 30 s, and a second `rejoin` continues
  where a timed-out one stopped. New scenario s20.
- `promote`, `up` and `guard` asked the peer once before treating it as
  absent. They now ask three times, a second apart. `promote` takes about
  5 s longer for it (about 25 s here, was about 20 s).
- Test rig: on Podman the "link cut" left a route between the nodes through
  the gateway of the node's own network. The rig's networks are now created
  with `isolate=true` on Podman.
- ShellCheck warnings in the test scripts (the development host had no
  ShellCheck).

The second run (on the fixes above) found two more, both in the tests.

- Keeper probes, p6 on Podman: the emptied old voter never joined the
  promoted Keeper (0 of 80 znodes after 71 s; 8 s on Docker). The probe's
  containers took whatever address the runtime gave them, and p6 creates
  the old voter again under the same name. Each probe Keeper now has a fixed
  address, as two real servers do, and p6 prints what the runtime does with
  an address that is not fixed.
- ShellCheck: `REJOIN_WAIT` was set in `test/lib.sh` but used only in
  `test/scenarios.sh`; it is now set there. An unused loop variable.

### Measured

- ClickHouse 26.8.61.11 (`clickhouse/clickhouse-server:26.8`, linux/arm64) on
  Docker 29.7.2 under macOS, both nodes on one machine.
- The scenario suite and the Keeper probes, two complete runs each, on the
  code with the fixes above (2026-12-14). Pass
  counts, wall times and every number quoted in the documentation are in
  [docs/scenarios.md](docs/scenarios.md); the raw output is in
  [test/results/](test/results/).
- CI, after the fixes above (2026-12-12): GitHub's ubuntu-24.04 x86_64
  runners, Docker 28.0.4 and Podman 4.9.3 as the runner's unprivileged user.
  Scenarios 135 of 135 with each (1762 s and 2181 s), Keeper probes 10 of 10
  (209 s and 216 s), lint with ShellCheck passed. Logs:
  `test/results/0.1.0-x86_64-ci-*.log`.

### Not measured

Two separate hosts, Linux and x86_64 outside the CI runners, rootful Podman,
SELinux, the Quadlet units under systemd, TLS between the nodes, other
ClickHouse versions. The full
list is in [docs/design.md](docs/design.md#not-measured).

### Known problems

- A superseded lead whose containers are restarted by the runtime accepts
  writes again until `rejoin` is run on it. Only `up` and `guard` ask the
  peer first.
- A planned change of roles stops writes for about 55 s, most of it
  ClickHouse's own shutdown.
- A node that rejoins long after the promote waits for the lead's Keeper to
  offer it its place. The pause between offers grows by 0.5 s each time: 15 s
  when measured 150 s after the promote, not measured for hours or days.
- The Raft port between the two Keepers has no authentication and no TLS.
