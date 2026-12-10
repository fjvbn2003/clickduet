# Using clickduet on two servers

This is the order of use. The addresses are documentation addresses:
`192.0.2.11` is server 1 and `192.0.2.12` is server 2.

**What was measured and what was not.** Every command on this page was run
and measured with both nodes on one machine: four containers, and a container
network standing in for the wire between the servers
([docs/scenarios.md](../docs/scenarios.md)). The layout below, two separate
hosts with published ports, was **not measured**. Two things in it differ from
the test rig and deserve your own test before you rely on them:

- Each node's ClickHouse reaches the other through a published port, and its
  own advertised address is not an address inside its container. Replication
  and the tool's own commands do not depend on that. `CREATE ... ON CLUSTER`
  might: ClickHouse runs such a statement only on a host it recognises as
  itself. If `ON CLUSTER` does not work in your layout, create the table on
  one node and run `clickduet join` on the other, which copies the definitions
  of all replicated tables.
- The firewall. See step 0.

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
umask 077
clickduet secret > pair.secret
```

Copy `pair.secret` to the other server over a channel you trust. Both nodes
derive the cluster secret and the part-transfer password from it.

## 3. Start the lead, then the follow

Server 1:

```sh
clickduet up --node-id 1 --role lead \
  --advertise 192.0.2.11 --peer 192.0.2.12 \
  --secret-file pair.secret --raft-bind 192.0.2.11
```

Server 2:

```sh
clickduet up --node-id 2 --role follow \
  --advertise 192.0.2.12 --peer 192.0.2.11 \
  --secret-file pair.secret --raft-bind 192.0.2.12
```

Each `up` starts two containers, `clickduet` (the server) and
`clickduet-keeper`, and keeps its state in `~/.config/clickduet/clickduet`.
The lead must be up first: a new follow asks it for the pair's epoch.
`--dry-run` prints the two run lines and changes nothing.

Useful options: `--data /srv/clickhouse` and `--keeper-data /srv/keeper` keep
the data in host directories instead of named volumes; `--publish` chooses the
port mappings (give it once per port; the default publishes 9000, 8123 and
9009 on all addresses); `--low-memory` turns off the background log tables.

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

Nothing to do on the lead: it keeps accepting writes. When the follow is back
(`clickduet up` after a reboot, or the runtime's restart policy), it catches
up by itself. A follow that lost its disks:

```sh
clickduet rejoin --wipe
```

## 7. The lead is lost

The follow answers `SELECT` and refuses `INSERT` and `ALTER`
(`TABLE_IS_READ_ONLY`). Nothing fails over by itself: the follow cannot tell a
dead lead from a cut cable, and guessing wrong gives you two diverging copies.
A person decides. On the follow:

```sh
clickduet promote                      # prints what will be lost and changes nothing
clickduet promote --accept-data-loss
```

`promote` refuses while the lead still answers. What it cannot see is a lead
that is alive behind a cut link, so check that yourself: is the old lead
really down, or at least cut off from the applications?

Point the applications at the promoted node.

## 8. The old lead comes back

It still believes it leads, and it accepts writes that the promoted node never
sees (measured: about 6 s after its containers start). Keep applications away
from it, then on the old lead:

```sh
clickduet rejoin
clickduet salvage             # rows in the set-aside parts that the pair does not have
clickduet salvage --apply     # insert them
clickduet verify
```

`rejoin` empties the old lead's Keeper (after copying it into the config
directory), makes it a learner of the promoted node and restarts the server.
Parts the promoted node does not know are moved to `detached/`, never deleted.

To stop a superseded lead from starting its Keeper at boot, start the node
with `clickduet up` (it asks the peer first), or use the Quadlet units, whose
Keeper unit runs `clickduet guard` before it starts (not measured).

## 9. Changing roles on purpose

```sh
# on the lead
clickduet down
# on the follow
clickduet promote --accept-data-loss
# on the old lead
clickduet rejoin        # starts the server again and makes this node the follow
```

Measured: no node accepted writes for about 50 s (30 s of it is the lead's
ClickHouse shutting down), and no row was lost.

## 10. Removing a node

```sh
clickduet down          # containers only; volumes and ~/.config/clickduet/NAME stay
```
