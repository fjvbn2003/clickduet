# Using clickduet on two servers

This is the order of use. The addresses are documentation addresses:
`192.0.2.11` is server 1 and `192.0.2.12` is server 2.

[The original timings](../docs/scenarios.md) used one machine. A separate
[two-VM check](../test/results/operations.md) exercised published IPv4 ports,
including distributed DDL. Verify access through your own firewall and check
`system.distributed_ddl_queue` on both hosts. If a task times out, inspect
both schemas before retrying it. [Read the upgrade notes](../docs/operations.md#published-ports-and-restarts)
before recreating an existing pair.

## 0. Before you start

On both servers:

- Podman or Docker, and Python 3.6 or later. Nothing else.
- The image `docker.io/clickhouse/clickhouse-server:26.8`. A server without
  internet access gets it from a bundle (step 1).
- Ports between the two servers, and only between them:

  | Port | What |
  |---|---|
  | 9000 | queries between the nodes, and your applications |
  | 9009 | part transfer between the nodes |
  | 9234 and 9235 | Keeper's Raft port. One of the two is in use at a time; it changes with every `promote` |
  | 8123 | HTTP for your applications, if you use it |

  The Raft port has no authentication. Open it for the peer's address only.

## 1. A server without internet access

On a machine that has the image (same CPU architecture as the servers):

```sh
clickduet bundle --out clickduet-bundle.tar
# wrote clickduet-bundle.tar (266833920 bytes): docker.io/clickhouse/clickhouse-server:26.8 linux/arm64, image id sha256:3ae7..., clickduet 0.1.0
# sha256 57e6...
```

The bundle holds the image, the `clickduet` program and a manifest with their
checksums. Carry the file over, and carry the `sha256` line separately. On
each server:

```sh
shasum -a 256 clickduet-bundle.tar          # compare with the line you carried; sha256sum on Linux
python3 clickduet load clickduet-bundle.tar # or: tar -xf clickduet-bundle.tar clickduet, when the program is not there yet
```

`load` verifies the checksums inside the bundle, refuses an image built for
another architecture, loads the image and checks that the loaded image has the
id the manifest names. Measured (s19): `bundle` 3.9 to 7.4 s; `load` 3.7 s
when the image was already in the local store and 11.0 s after it had been
removed from it; a container from the loaded image ran with no network.

## 2. The shared secret

On one server:

```sh
(umask 077; set -C; clickduet secret > pair.secret)
```

Copy `pair.secret` to the other server over a channel you trust. Both nodes
derive the cluster secret and the part-transfer password from it.

## 3. Start the lead, then the follow

Server 1:

```sh
clickduet up --node-id 1 --role lead \
  --advertise 192.0.2.11 --peer 192.0.2.12 \
  --secret-file pair.secret --raft-bind 192.0.2.11 \
  --publish 192.0.2.11:9000:9000 --publish 192.0.2.11:9009:9009
```

Server 2:

```sh
clickduet up --node-id 2 --role follow \
  --advertise 192.0.2.12 --peer 192.0.2.11 \
  --secret-file pair.secret --raft-bind 192.0.2.12 \
  --publish 192.0.2.12:9000:9000 --publish 192.0.2.12:9009:9009
```

Each `up` starts two containers, `clickduet` (the server) and
`clickduet-keeper`, and keeps its state in `~/.config/clickduet/clickduet`.
The lead must be up first: a new follow asks it for the pair's epoch.
`--dry-run` prints the two run lines and changes nothing.

Useful options: `--data /srv/clickhouse` and `--keeper-data /srv/keeper` keep
the data in host directories instead of named volumes; `--publish` chooses the
port mappings (give it once per port; the default publishes 9000, 8123 and
9009 on loopback). `--low-memory` turns off the background log tables.

## 4. Check

```sh
clickduet status
```

```
this node                          n1, lead, epoch 1, ClickHouse 26.8.61.11
Keeper here                        voter, Raft port 9234, log index 1056, learner in sync
peer                               n2, follow, epoch 1
replicated tables here             1, read-only 0, queue 0, delay 0 s
replicated tables on the peer      1, read-only 0, queue 0, delay 0 s
a write here reaches the peer      76 ms
HEALTHY
```

Exit 0 means healthy, 1 degraded. The last row is a real write: one row
inserted with `insert_quorum = 2`, which returns only when the peer has it.
(The block above is a transcript from the test rig during development; the
numbers of the measured runs are in [docs/scenarios.md](../docs/scenarios.md).)

## 5. Tables

```sh
clickduet client
```

```sql
CREATE DATABASE app ON CLUSTER duet;
CREATE TABLE app.events ON CLUSTER duet (ts DateTime, id UInt64, body String)
  ENGINE = ReplicatedMergeTree ORDER BY (ts, id);
```

`ReplicatedMergeTree` without arguments is enough: the path in Keeper and the
replica name come from the server config clickduet wrote. A plain `MergeTree`
table is not replicated and `verify` does not look at it.

Both nodes accept `INSERT`. Send each batch as one `INSERT`, and resend the
same batch unchanged when you did not get an answer: ClickHouse drops a block
it has already stored (measured: s13).

```sh
clickduet verify          # IDENTICAL: 3 tables, 1000002 rows
```

## 6. The follow is lost

The lead may still accept writes. A returning follow with its disk can
catch up. Keep clients out while verifying both copies. If the follow
lost its disks, see [rebuilding on fresh storage](../docs/recovery.md).
Leave enough space for both copies.

## 7. The lead is lost

### Operator-confirmed promotion

A disconnected follow stays in that role. Pause application writes. Use
independent power or management controls to prevent the old writer from
serving clients or restarting. Record its identity and the evidence. The
record ID documents your decision. This tool cannot enforce an external fence.

Run the following on the follow. **Stop after the first command.** Review
the candidate (server and keeper container ids and start times, epoch and keeper log positions), backups and client acknowledgements.
If the loss is unacceptable, leave writes paused.

```sh
clickduet promote --plan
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
  clickduet promote --confirm "$CODE" --peer-fenced "$RECORD" --accept-data-loss
)
```

Follow the [recovery and upgrade procedure](../docs/recovery.md) to rejoin
the old node. Compare both copies and reconcile client acknowledgements
before routing writes.

## 8. The old lead comes back

Keep the old voter disconnected from clients. Back up server and Keeper
storage. Review the chosen direction and the peer's current epoch. If the
local server is stopped, its preview cannot contact the peer. Check the
other server directly.

```sh
clickduet rejoin
```

After deciding to make this node follow the confirmed lead, run

```sh
clickduet rejoin --yes
clickduet salvage
```

`rejoin --yes` replaces Keeper state and can move parts to `detached/`.
Preserve a copy of detached parts. Inspect the missing rows and duplicates
against client records. `salvage --apply` inserts entire rows. Partitions
you detached yourself are listed as skipped. Review
mutations and deletes first. Run `clickduet verify --wait 60` and check both
roles before allowing writes. Regenerate both Quadlets after role changes.

## 9. Changing roles on purpose

1. Pause application writes. Compare tables and verify empty queues.
2. Prevent automatic restarts on the lead. For rootless Quadlets,
   [stop the server first and then Keeper](../docs/operations.md#planned-quadlet-stop).
   For a standalone setup use `clickduet down`. Confirm isolation and
   preserve both volumes before continuing.
3. Complete the two separate approval steps in section 7 on the follow.
4. Follow section 8 on the old lead before routing traffic.

Allow for shutdown, operator review, recovery and validation time. The
original stop-to-start timing excluded the review period.

## 10. Removing a node

```sh
clickduet down          # containers only; volumes and ~/.config/clickduet/NAME stay
```
