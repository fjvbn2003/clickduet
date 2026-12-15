# Manual recovery of a two-node ClickHouse pair

[Two guest-loss drills with manual recovery](../test/results/manual-recovery.md)

[한국어](recovery.ko.md) · [Monitoring](operations.md) · [Overview](../README.md)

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
with the same options. Enter the displayed code and a non-secret incident
or change reference on separate lines.

```sh
read -r CODE
read -r RECORD
bin/clickduet promote --confirm "$CODE" --peer-fenced "$RECORD" --accept-data-loss
```

## When to stop

- If you cannot establish isolation, stop. A timeout, a DNS failure or a
  refused connection cannot prove the old writer is off. Block automatic
  restarts as well as client access.
- Preserve both data directories and recoverable backups before approving.
  If a disk is lost, preserve the surviving copy and decide how much
  missing data is acceptable.
- Review again after a state change or expiry. `--accept-data-loss` alone
  cannot promote. The promotion override `--force` has been removed.
  There is no third voter and no promotion on a timer.

`--plan` leaves data and roles unchanged. A new plan supersedes the prior
one for that node. A user-private record under `~/.cache/clickduet/recovery`
contains a state fingerprint and a one-use code. The CLI consumes the code
before the operation, including attempts that subsequently fail. Restrict
the operator account. Do not pipe the preview into confirmation. This
workflow relies on independent fencing, access control and change review.

### Keeper and a returning lead

For a planned change, stop application writes, wait for synchronization
and compare the replicated tables. Stop the lead with `clickduet down` and
prevent its units from starting. Keep the follow running for inspection.
A responsive server or a local Keeper that can still open a session blocks
promotion. Do not proceed on an incomplete Keeper log. A log entry alone
cannot prove that every part reached the follow.

On subsequent starts the lead needs a responding peer with a compatible
identity. `--strict-boot` remains accepted. A fresh pair still starts the
first lead before the follow. Only for an existing lead independently
confirmed as the sole authority, `up --alone --peer-fenced RECORD` permits
one isolated start. A conflicting or invalid peer response still blocks it.
The override cannot be stored in a unit. Standalone containers use
`--restart no`. Recreate older containers during maintenance and regenerate
both Quadlets after role changes. The units check the peer before Keeper
starts. Never start a container directly. [Check voter startup
protection](operations.md#protect-a-stopped-voter) and keep the old host fenced.

### Moving from Quadlet to manual recovery

Keep application traffic off both hosts throughout this procedure. Use
the original `--name` and `--conf` on every command. Record your unit files,
image, ports and mounts. Verify that backups can be restored.

1. Fence the old lead independently, including any path for it to reboot.
   A runtime container with automatic removal can disappear before the
   pre-recovery Keeper backup. Do not promote it in place.
2. On the surviving follow, stop the Keeper service and then the server
   with `systemctl --user stop NAME-keeper.service NAME.service`. Suspend
   automatic starts, including on boot. Verify both units are inactive,
   the two containers are gone, and the original volumes are still present.
   Preserve both volumes before restarting. Avoid a machine reboot during
   this handoff.
3. Run `clickduet up --inspect-follow` on the surviving follow. It requires
   an initialized follow and starts both containers with their persisted
   identity. It waits for the local Keeper log. It skips joining and
   seeding, and leaves the role unchanged. The server still publishes its
   configured ports. Keep client access blocked, including to local tables.
   If inspection fails, investigate the remaining containers and retained
   logs before proceeding. Never create a replacement volume to bypass it.
4. Review `promote --plan` and the separate confirmation at the top of
   this guide. After recovery and rejoin, return one host at a time to
   systemd. Start with the new follow. Run `down` to remove standalone
   containers, regenerate the two Quadlets, reload the user manager,
   start the units, run `join` and verify both sides after each change.
   If Keeper refuses to start, inspect the peer before any manual retry.

### Returning the old lead

Preview `clickduet rejoin` on the old lead with applications isolated.
If the server is stopped the preview cannot contact the remote lead.
Verify both roles directly, then confirm with `clickduet rejoin --yes`.
This starts the local server if needed and replaces Keeper state. Its
Keeper backup covers coordination state only. Keep a separate data backup.
Inspect detached parts with `clickduet salvage`. Review missing IDs and
duplicates before considering `salvage --apply`. Test a restore of every
table engine used by the application.

## Rebuilding on fresh storage

Use this only after loss of a follow's disk or a reviewed decision to
rebuild. On a named volume, review `clickduet rejoin --wipe`. After backing
up both servers and confirming the recovery direction, use
`clickduet rejoin --wipe --yes`. A random volume name is the default.
To select a name, include the same unused `--new-volume NAME` on both
commands. The old server volume remains. A host data directory is moved
aside in the same parent directory. Check `previous_data` in `state.json`,
storage capacity, mount ownership, monitoring and backup coverage. Regenerate
units before enabling them. Only replicated tables can be seeded. Recover
local tables and detached or missing data separately.

## Before restoring traffic

1. After any loss of contact or failed command, inspect the actual running
   roles on both hosts before retrying.
2. Run `bin/clickduet check --json` and `bin/clickduet verify --wait 60` on both
   nodes. Check application-specific data and preserve divergent histories.
3. Both copies can agree after losing the same write. Check an independent
   ledger or [reconcile client acknowledgements](https://github.com/fjvbn2003/duet-lab/blob/main/docs/reconciliation.md).
   Verify a separate backup restore and meet your loss and recovery-time
   objectives before reopening traffic.

Replication lag and data volume affect both loss and recovery time.
Validate these limits against your own workload and failure modes.
