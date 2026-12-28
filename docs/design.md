# Design

clickduet 0.1.0, measured with ClickHouse 26.8.61.11. Every number on this
page comes from a log in [test/results/](../test/results/); the scenario names
(s01 ...) and probe names (p1 ...) say which part of the log.

## The problem

ClickHouse replicates a table through ClickHouse Keeper: every insert, merge
and schema change is first written to Keeper's log, and each replica follows
that log. Keeper is a Raft group and accepts a write only when a majority of
its voting members has it. With two machines there is no arrangement of voters
that survives the loss of either machine:

| Keeper layout on two machines | Lose machine 1 | Lose machine 2 |
|---|---|---|
| one voter on machine 1 | no Keeper, and no copy of its state | keeps working |
| two voters | no majority | no majority |
| three voters (2 + 1) | no majority | keeps working |
| **one voter on machine 1, one learner on machine 2** | **no Keeper, but machine 2 has its state** | **keeps working** |

The upstream answer is a third machine. This tool is for the site that has
two servers and is not getting a third.

The fourth row is what clickduet runs. A learner (`can_become_leader` set to
`false` in `raft_configuration`) receives the log and never votes, so the
voter alone is a majority of one: losing the learner's machine changes
nothing. Losing the voter's machine stops all writes, as in every other row,
but the surviving machine holds Keeper's state up to the last entry it
received. What was missing was a way to turn that learner into a voter without
the old voter's consent, and whether that is possible was the first thing
measured.

The fallback, had it not been possible, was the first row plus
`SYSTEM RESTORE REPLICA` on the survivor against an empty Keeper: it rebuilds
the replication metadata from the parts on disk and gives up the
deduplication history, the replication queue and all pending mutations. It was
not needed and was not measured.

## What the probes showed (s00)

`test/probes/keeper-learner.sh` runs these with two bare Keeper containers.
Results: [test/results/](../test/results/), the `probes-*` files.

| Probe | Question | Result |
|---|---|---|
| p1 | Does a voter with one learner serve, and can a client write through the learner? | Yes. `/keeper/config` lists `participant` and `learner`. A write sent to the learner is forwarded to the voter. |
| p2 | What does the learner do alone? | It answers four-letter commands and accepts TCP connections, and never completes a client handshake. |
| p3 | Restart the learner with itself as the only server in the config? | Not enough. It did not accept a write within 25 s. |
| p4 | The same with `--force-recovery`? | **Yes.** Writable 1.6 to 2.4 s after the container started (two runs of 3; medians 2333 and 1619 ms), with all znodes. Restarted without the flag it stays the only voter. |
| p5 same | The old voter returns while the promoted Keeper still listens on the old Raft port | **The promoted Keeper dies** (exit code 133), see below. |
| p5 newport | The same, the promoted Keeper on another Raft port | The promoted Keeper is untouched. The old voter logs `Connection refused`. |
| p6 | Can the promoted Keeper list the absent old voter as its learner in advance? Does an emptied old voter then join by itself? | Yes and yes. Writes do not wait for the absent learner. The emptied old voter had every znode 2 to 8 s after it started (8029 and 2027 ms), with no step on the promoted side. |

So design A stands: one voter, one learner, and `promote` is a force recovery
of the learner.

### The Raft port changes with every promote

p5 is the reason for the least obvious part of the design. After the promote,
the old voter still has its old log and its old config, in which it is the
leader and the other node is its learner. When it comes back it sends
`append_entries` to that learner's address. If the promoted Keeper listens
there, it accepts the request although the sender is not in its cluster
config, rolls back entries it has already applied, and aborts:

```
RaftInstance: rollback logs: 134 - 206, commit idx req 134, quick 206, sm 206, num log entries 1, current count 0
RaftInstance: rollback sm commit index from 206 to 133, it shouldn't happen and may indicate data loss
RaftInstance: session 1 failed to process request message due to error: Trying to rollback invalid ZXID (134). It should be the last preprocessed.
```

Giving the promoted Keeper a new server id does not help
([`dev-arm64-docker-probe-newid.log`](../test/results/dev-arm64-docker-probe-newid.log):
the old voter then logs "the response is from an unknown peer 4" and the
promoted Keeper still exits 133).
Moving it to another port does: the old voter keeps dialling the old port and
gets `Connection refused`.

clickduet therefore derives the Raft port from the pair's epoch, a counter
that `promote` increases: 9234 in odd epochs, 9235 in even ones. A Keeper of
an older epoch can never reach a Keeper of the current one. Both ports must be
open between the two servers.

This is a hazard for anyone who force-recovers a Keeper by hand, with or
without clickduet. It is listed under [Upstream findings](#upstream-findings).

## Layout

Each server runs two containers from the one ClickHouse image. The image's
entrypoint script is not used: the containers start `/usr/bin/clickhouse`
directly (`server`, `keeper`), and the tool never runs a shell inside a
container.

```
 server 1 (lead)                                server 2 (follow)
 +--------------------------+                   +--------------------------+
 | clickduet        server  |<--- 9000, 9009 -->| clickduet        server  |
 |    | 9181 (node network) |                   |    | 9181 (node network) |
 | clickduet-keeper  VOTER  |<--- 9234/9235 --->| clickduet-keeper LEARNER |
 +--------------------------+       Raft        +--------------------------+
```

- **Each server talks only to the Keeper on its own node.** The follow's
  server sends its Keeper requests to the local learner, which forwards writes
  to the voter. Keeper's client port (9181) never crosses the link; it is
  published on `127.0.0.1` only, for the tool's four-letter commands.
- **Roles belong to the node, not to the tables.** Both servers accept
  `SELECT` and `INSERT` at all times while the pair is healthy. "Lead" only
  says where the voting Keeper is.
- **Replica identity** comes from macros (`{shard}` = 1, `{replica}` = `n1` or
  `n2`) and `default_replica_path` =
  `/clickhouse/tables/{shard}/{database}/{table}`, so
  `ENGINE = ReplicatedMergeTree` needs no arguments. The usual `{uuid}` in
  that path was dropped: it requires `ON CLUSTER` on every `CREATE`, and with
  the path above the same `CREATE` run on each node separately also joins the
  two replicas (s01).
- **Two clusters** in `remote_servers`: `duet` (both replicas, for
  `ON CLUSTER`) and `duet_peer` (the other replica only, which is how the tool
  reads the peer's state). Both carry a `<secret>`.
- **Data paths.** Data lives under `/duet` in the containers, a path the image
  does not own, with every path of the stock config that points into
  `/var/lib/clickhouse` overridden. A read-only tmpfs covers the image's
  default volume so that restarting a Keeper or server with a new container
  does not accumulate anonymous volumes. Put any extra storage on an explicit
  persistent mount. The processes run as root inside their
  containers ([SECURITY.md](../SECURITY.md)).
- **Secrets.** One shared secret file; the cluster secret and the
  part-transfer password are derived from it with HMAC-SHA256. Each node has
  its own random admin password, which never leaves the node.

The server config also sets `merge_tree.initialization_retry_period` to 5 s
(`--init-retry`). With the default of 60 s a restarted follow, whose server
starts a moment before its Keeper answers, needed 67 s to catch up; with 5 s
it needed 4 to 6 s (s03 in [scenarios.md](scenarios.md)).

`max_postpone_time_for_failed_replicated_fetches_ms` and the same setting for
merges are 5 s, not 60 s. A new lead keeps asking for a part that only the old
lead has, and pauses longer after each failure. `rejoin` ends when the part is
there. After 75 s without the old lead it took 62.6 s from Keeper having joined
with the default, and 5.1 s with 5 s (one run each, arm64 Docker, s23 covers it).

## Roles and the epoch

`state.json` in the node's config directory holds the role (`lead` or
`follow`) and the epoch. The same two values are written into the server's
macros (`duet_role`, `duet_epoch`), so each node can read the other's through
`clusterAllReplicas('duet_peer', system.macros)`, a query that needs no
Keeper. Nothing about roles is stored in Keeper itself: the question "who
leads" has to be answerable exactly when Keeper is not.

| Command | Role | Epoch |
|---|---|---|
| `up --role lead` (first time) | lead | 1 |
| `up --role follow` (first time) | follow | the lead's |
| `promote` | follow becomes lead | +1 |
| `rejoin` | becomes follow | the peer's |

The node with the higher epoch was promoted last and is the one to keep.
`rejoin` refuses to run on it.

### Boot guard

A lead that was superseded while it was down must not start its Keeper again:
its server would accept writes the promoted node never sees. `up` starts the
server first (it starts without Keeper; replicated tables are read-only until
Keeper is there), asks the peer for its role and epoch, and only then starts
Keeper. If the peer is a lead with an equal or higher epoch, `up` stops a
Keeper that may already be running and exits 1 (s15).

Older direct containers could be restarted without the CLI. For a
standalone voter we now require an empty read-only bind mount whose
source exists only during the approved start. Separate recovery and
normal launches use different sources. Reuse checks the ID, actual
mount, restart and removal policies and a label bound to the private
configuration, node name, Keeper store and epoch. A stopped store is
checked by ID and mounted read-only in an isolated backup helper.
[Limits and upgrade](operations.md#protect-a-stopped-voter).

The generated
Quadlet starts the server first and runs `clickduet guard` before Keeper.
The guard waits for local SQL readiness. It refuses a peer with the wrong
identity, a newer epoch or a competing lead at the same epoch.
A refused start stays stopped until reviewed. Keeper uses `Restart=no`.
The server can restart independently. Each user boot may still request
both services. Review [manual handoff](recovery.md#moving-from-quadlet-to-manual-recovery)
before touching a surviving learner.

A restarted learner without its voter can wait three minutes before
serving `lgif`. Inspection mode sets the initial Keeper wait to five
seconds. It retains the non-voting configuration. Keeper 26.8 can reply
to the session request with a 36-byte payload both on success and on
rejection. Validate the whole response. A refusal carries protocol code
42, the requested timeout, session ID zero and a zeroed password.
A connected but silent learner can also time out without sending any
bytes. Unexpected or incomplete replies block promotion, as does a live
session. The operator must still fence the old lead independently.

An existing lead requires a peer response by default. Only a supervised
`up --alone --peer-fenced RECORD` may permit this existing lead to start
while its peer is isolated. Neither a new lead nor a unit may use that
exception. See [published ports and restarts](operations.md#published-ports-and-restarts).

## promote

Use the [operator procedure](recovery.md) on the follow.

1. Stop the old voter and prevent its return. A live peer, an uncertain
   response or a working Keeper session blocks promotion.
2. Check the server's role, node ID and epoch against disk. Record both
   containers and start times, the Keeper term and received and committed
   positions. Review the risk before requesting a code with `--plan`.
3. Confirm with the single-use code, independent fence reference and
   acceptance of possible loss. The CLI rechecks the peer and local state.
4. Stop the approved Keeper by ID, back up its log and snapshots and check
   the peer again. Only then remove the stopped Keeper and advance the epoch.

5. Start Keeper with only itself in `raft_configuration`, on the new epoch's
   Raft port, with `--force-recovery` and no restart policy. Wait until
   `/keeper/config` lists exactly this node as `participant`.
6. Replace that container with the normal one (no automatic restart) whose
   config already lists the other node as a learner on the new port.
7. Wait until no replicated table is read-only and a test row can be inserted.

The server is not restarted: it reconnects to the new Keeper by itself.

From step 5 until the normal Keeper is started, `state.json` carries
`"recovering": true`. A failed wait, a lost shell or a power cut in between
leaves a node that says lead without a normal Keeper. `up` refuses there,
because it would stop a Keeper that may have recovered, and
`promote --resume --peer-fenced RECORD` goes on from step 5 or 6. The code
is not needed again: the decision is made, and only the peer can have
changed, so the peer is asked again. All waits use the monotonic clock. A
step of the wall clock neither ends nor extends them (s22 covers the
interrupted promotion).

The mark goes as soon as the normal Keeper is started, not when it serves.
From there the node is an ordinary lead, which `up --alone --peer-fenced
RECORD` starts while the peer is away. A mark left behind by a lost shell
would block `up` later, when the old lead already follows this node.

Step 6 is what makes `rejoin` a one-node operation. Keeper adds a server from
its config file to the cluster when that server shows up (p6); until then the
missing learner costs nothing.

Keeper does not wait for that server forever by default. It offers the place,
pauses, offers again, each pause 0.5 s longer than the one before, and after
`configuration_change_tries_count` tries (default 20) it logs

```
Configuration change (Add server 1) was not accepted by Raft after 20 retries. (RAFT_ERROR)
```

and never tries again until it is restarted. With the default that was 78 s
after the promoted Keeper's first try
([`dev-arm64-docker-late-rejoin-default-tries.log`](../test/results/dev-arm64-docker-late-rejoin-default-tries.log)),
and a `rejoin` later than that waited for nothing. The first runs on the Mac
did not show it because every rejoin there came within a minute of its
promote; the first run on a slower host did (s10 on the Podman runner).
clickduet therefore sets `configuration_change_tries_count` to 100000 in every
Keeper config, and s20 lets the old lead stay away for 150 s before it
rejoins.

The price is the growing pause. 150 s after the promote the pause between two
offers was 15 s (try 30). A node that rejoins a day later can wait minutes for
the next offer; how many was not measured. `rejoin` waits up to 900 s
(`--wait`), says what it is waiting for after 30 s, and can be run again.
Restarting the lead's Keeper container starts the offers from 0.5 s again, at
the cost of a pause in writes.

The first half of step 1 has a hole that cannot be closed with two nodes: a
lead that is alive behind a cut link looks the same as a dead one. That is
s10, and it is why `promote` is a command for a person and not a daemon.

### What is lost

Keeper replicates to the learner asynchronously; an entry counts as committed
when the voter has it. So the promoted node can be behind in two ways:

- **Entries that never reached the learner.** INSERTs the old lead
  acknowledged in its last moments. They are gone from the pair until the old
  lead returns with its disk; `rejoin` then sets those parts aside and
  `salvage` brings the rows back.
- **Entries that reached the learner whose parts did not.** The log says a
  part exists; the only replica that has it is down. `promote` reports the
  count. The promoted node fetches those parts by itself as soon as the old
  lead's server answers again, before any `rejoin` (s06).

How much of either a failure costs depends on the insert rate at that moment.
s06 measures it for one small load; the numbers are in
[scenarios.md](scenarios.md) and should not be read as a bound.

An application that needs an INSERT to be on both nodes before it is
acknowledged can ask for it per query with `insert_quorum = 2`. The price is
that such inserts fail whenever the other node is down (s17), and what a
failed quorum insert leaves behind is not "nothing": the row is on the local
replica.

## rejoin

On the node that is to follow (the old lead, or a follow that lost its
disks), with the peer leading:

1. Preview with `rejoin`. A stopped node cannot ask the peer without
   starting its server. After `--yes`, confirm the peer is the expected lead,
   check both epochs and repeat the check before stopping any container.
2. Stop the server and Keeper. Copy the Keeper data into the config directory
   (`keeper-backup-before-rejoin-*`), then empty the Keeper volume: this
   node's Keeper history is the branch that lost.
3. Become follow at the peer's epoch. Write the configs.
4. Start Keeper as a learner on the new Raft port and wait until the peer's
   Keeper lists it. The peer's Keeper decides when: see
   [promote](#promote) for how often it offers the place.
5. Start the server. It compares its parts with what the promoted Keeper
   lists for this replica. Parts Keeper does not know are moved to
   `detached/` with the prefix `ignored_`; missing ones are fetched from the
   peer. If the node was away so long that Keeper had marked its replica as
   lost, the server starts over from the peer's parts and moves its own extra
   parts to `detached/` with the prefix `clone_`.
6. Wait until the replication queues are empty. Report the detached parts.

For step 5 the server config temporarily sets
`replicated_max_ratio_of_wrong_parts` to 1. With the default (0.5) a table
whose unknown parts hold more than half of its rows refuses to initialise and
stays read-only; s10 produced exactly that (150 of 200 rows) before the
setting was added. Nothing is deleted either way.

`rejoin --wipe --yes` reserves new storage for replicated tables. It
moves a host directory aside or creates a fresh named volume and verifies
its random ownership label. The CLI records prior storage in `previous_data`.
It removes this replica's registration from Keeper (`SYSTEM DROP REPLICA`),
creates the peer's replicated tables and lets them fetch parts (s12).
It refuses while the peer's queue names this replica as the source of a part. Once
this replica is registered anew, ClickHouse treats such a part as lost and puts an
empty one in its place, on both nodes (s23).
Keep independent backups. Local tables and any missing history still need
a separate recovery decision.

## salvage

A part that `rejoin` set aside can hold rows the pair lacks, rows it already
has, or both: when the old lead merged parts during the split, its new rows
sit in one part together with rows that were replicated long before. Two
obvious approaches therefore fail, and both were tried:

- `ALTER TABLE ... ATTACH PART 'ignored_all_0_30_7'` is rejected
  (`Unexpected part name`): a detached part must be renamed first, which
  needs file access inside the container.
- Attaching the part to its table adds every row in it. For a merged part
  that duplicates everything the pair already had.

`salvage` copies each detached part out of the container and back in
(runtime `cp`) into the `detached/` directory of a scratch `MergeTree` table
with the same columns and keys, attaches it there, and takes the set
difference against the real table (`EXCEPT DISTINCT`, whole rows).
`salvage` prints the count; `salvage --apply` inserts those rows through a
normal `INSERT`, so they replicate. The detached parts stay where they are.

Only parts with the prefixes from step 5 of [rejoin](#rejoin), `ignored_` and
`clone_`, are read. `system.detached_parts` also lists what an administrator
took out with `ALTER TABLE ... DETACH` (no prefix) and parts the server put
aside for another reason, such as `broken-on-start_`. Inserting those would
undo a decision, so `salvage` lists them as skipped. `--include-detached`
reads them too.

Limits of that comparison: identical rows count once, so a row that
legitimately appears twice in the detached parts comes back once; and a row
the pair has since changed (an `ALTER UPDATE` or a newer version in a
`ReplacingMergeTree`) no longer equals its old self and is inserted again.
A row deleted or dropped on the new lead since the split comes back as well.
Tables with projections or skip indexes were not measured.

## status and verify

`status` reads the local state, the peer's role and epoch, both nodes'
`system.replicas`, and then inserts one row into `clickduet.canary` with
`insert_quorum = 2`. That insert returns only when the peer has the row, so
its duration is a real end-to-end measurement of the replication path.

Whether the local Keeper has a leader is asked with a bare ZooKeeper
handshake on `127.0.0.1` (44 bytes). No four-letter command answers that
question for a learner (see [Upstream findings](#upstream-findings)), and the
client program takes 15 s to give up on a Keeper without a leader.

`verify` selects user `Replicated*MergeTree` tables. It reads
[`system.tables`](https://clickhouse.com/docs/operations/system-tables/tables)
for the engine, partition, sorting, primary and sampling keys and
[`system.columns`](https://clickhouse.com/docs/operations/system-tables/columns)
for column positions, names, types and default kinds and expressions. In
[`system.replicas`](https://clickhouse.com/docs/operations/system-tables/replicas)
both records must have the same Keeper path, different replica names and
two registered replicas. Two registered replicas can still be unhealthy.
Use `check` for connectivity. Read the same metadata again before returning
a match. These reads can miss a change followed by a reversal.

For compatible tables, `verify` compares the name, row count and
`hash_of_all_files` of active parts per partition. Replicas that are in
sync have the same parts, so no row is read. When the part sets differ (one
side has merged further, or a fetch is pending) it falls back to
`count()` and `sum(cityHash64(tuple(*)))` per partition, with MATERIALIZED
columns included. The tuple matters: `cityHash64(*)` is NULL for a row with
any NULL in it, and `sum()` skips that row. Exit 0 identical, 1 different, 2
cannot compare.

A column added by `ALTER` with a changing DEFAULT or MATERIALIZED expression,
such as `now()`, is computed at every read of the older parts. If the part
sets differ as well, such a partition is reported as different although the
stored rows are equal.

## Limits

- **No automatic failover.** Two nodes cannot tell a dead peer from a cut
  link. A person runs `promote`.
- **Losing the lead stops writes on the follow** until that person acts.
  Reads continue.
- **A promote can lose acknowledged inserts**, and whether it did is not
  knowable on the promoted node.
- **Split brain is possible** and is not prevented: by a `promote` during a
  link cut, or by an old lead that restarts by itself after a promote. Both
  sides then accept writes. `status` shows it on either node as soon as they
  can talk; `rejoin` and `salvage` repair it, with the row-comparison limits
  above.
- **Nothing fences the old lead.** There is no STONITH here. Keeping
  applications away from a superseded lead is the operator's job.
- **Schema changes during a split** (`ALTER`, `DROP` on one side only) were
  not measured.
- **One shard.** The pair is one shard with two replicas.

## Measured

Two complete runs on the host described in [scenarios.md](scenarios.md); that
page has every value and what each scenario does.

| What | Run 1 | Run 2 |
|---|---|---|
| Scenario checks | 136 ok, 0 failed, 1615 s | 135 ok, 0 failed, 1676 s |
| Force recovery of the learner alone: writable after (p4, median of 3) | 2333 ms | 1619 ms |
| Empty learner joins a promoted Keeper that lists it (p6) | 8029 ms | 2027 ms |
| Quorum insert through both nodes, from the lead (s01, median of 5) | 47 ms | 55 ms |
| Lead killed: follow's tables read-only after (s04, median of 5) | 5251 ms | 5237 ms |
| Link cut: follow's tables read-only after (s05, median of 3) | 29932 ms | 29944 ms |
| INSERT on the read-only follow with client defaults returns after (s04) | 142811 ms | 142817 ms |
| `promote`, command to exit 0 (s06, median of 3) | 25302 ms | 25652 ms |
| Acknowledged INSERTs missing right after the promote (s06, 3 passes) | 0, 0, 0 of 184, 178, 180 | 0, 0, 3 of 180, 180, 179 |
| Old lead restarted by the runtime accepts an INSERT after (s06) | 5469 to 5721 ms | 5672 to 5709 ms |
| `rejoin` of the old lead (s08, median of 3) | 16424 ms | 29414 ms |
| After `rejoin` and `salvage --apply`: acknowledged rows missing, duplicates (s09) | 0, 0 | 0, 0 |
| `rejoin --wipe`, 2000000 rows (s12) | 4935 ms | 5248 ms |
| Planned change of roles: time without writes (s14) | 54552 ms | 55035 ms |

## Where this differs from the first plan

The plan was written before any measurement. What changed, and why:

| Plan | What clickduet does | Reason |
|---|---|---|
| Servers list both Keepers in `<zookeeper>` | Each server lists only its own node's Keeper | The learner forwards writes, and port 9181 need not cross the link. |
| Fixed Raft port | Raft port alternates with the epoch | p5: a returning old voter kills the promoted Keeper on the same port. |
| New Keeper server id after a promote | Ids stay 1 and 2 | A new id did not protect the promoted Keeper. |
| `rejoin` adds the learner with a `reconfig` on the lead | The promoted Keeper's config lists the learner in advance, with `configuration_change_tries_count` raised | p6: Keeper adds it when it appears. `rejoin` needs no step on the lead. With the default count that held for 78 s only (s20). |
| Epoch stored in a znode | Epoch in `state.json` and in server macros | It must be readable when Keeper is not serving. |
| `default_replica_path` with `{uuid}` | `/clickhouse/tables/{shard}/{database}/{table}` | `{uuid}` fails for a `CREATE` without `ON CLUSTER`. |
| A `switch` command | `down`, `promote`, `rejoin` | One code path for planned and unplanned changes; s14 measures it. |
| `salvage` attaches the detached parts | `salvage` inserts the rows the tables lack | Prefixed parts cannot be attached, and merged parts duplicate rows. |
| Keeper digest ACL | None in 0.1.0 | Not done. Port 9181 is local to the node. |

## Upstream findings

Things that behaved differently from what the documentation leads one to
expect, on 26.8.61.11. None has been reported upstream yet.

1. **A Keeper accepts `append_entries` from a server that is not in its
   cluster config, rolls back applied entries and aborts** (p5 same). Expected:
   the request is rejected.
2. **`mntr`, `srvr` and `stat` report `standalone` for a voter that has a
   learner and for the learner itself**, with or without a leader. The
   documentation's examples show `leader` and `follower`.
3. **No four-letter command tells whether a learner has a leader.** `mntr`,
   `srvr`, `stat` and `lgif` read the same in both states; `isro` answers `ro`
   for every learner.
4. **Force recovery of a learner** (`can_become_leader` = false) works and is
   not described anywhere.
5. **`ATTACH PART` does not accept the name a part was detached under**
   (`ignored_...`), and there is no SQL to rename a detached part.
6. **`initialization_retry_period` defaults to 60 s**, which keeps a restarted
   node read-only for a minute whenever the server starts just before Keeper.
7. **Shutdown is slow in two places.** A ClickHouse server with a live peer
   took about 30 s to stop (s14), and a Keeper that a ClickHouse server is
   still connected to took about 10 s (seen during development; without
   clients 0.3 s, p3).
8. **Keeper gives up on a server that is in its config file and not in the
   cluster after 20 tries, 78 s here, and logs it once as an error.** Nothing
   but a restart makes it try again, the pause between tries (0.5 s more each
   time) is not configurable, and the documentation of
   `configuration_change_tries_count` does not say what happens when the
   count runs out.

## Not measured

Separate Linux guests, SELinux and Quadlet restart behavior are covered by
[deployment checks](../test/results/operations.md). Outstanding cases include

- A CPU without AVX2, rootful Podman and host directories for the database.
- Two voting Keepers (the plan's s02): rejected on the argument in the first
  table, not by measurement.
- Data larger than a few tens of megabytes; long-running load; many tables.
- TLS between the nodes; Keeper ACLs.
- ClickHouse versions other than 26.8.61.11, and upgrades.
