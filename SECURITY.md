# Security policy

Only the latest release is supported. clickduet is experimental (0.x); fixes go
into a new release rather than being backported.

## Reporting a vulnerability

Please do not open a public issue for a security problem. Report it privately
through GitHub: open the repository's **Security** tab and choose
**Report a vulnerability**. Include the output of `clickduet version` (the
tool, Python, the container runtime, the image and the ClickHouse server) and
the steps to reproduce.

## What clickduet sets up

- **One shared secret, two derived passwords.** The file you give with
  `--secret-file` is copied into the config directory
  (`~/.config/clickduet/NAME`, mode 0700, files 0600). Two values are derived
  from it with HMAC-SHA256 and written into the server's config:
  - the cluster secret of `remote_servers` (`<secret>`), which lets one node
    run queries on the other;
  - the password of `interserver_http_credentials`, which protects the part
    transfer on port 9009.
- **One local admin password per node.** `up` generates a random password for
  the `default` user, stores its SHA-256 in the server's `users.d`, and the
  password itself in `client/client.xml`, which is mounted read-only into the
  server container. `clickduet client` and every SQL statement the tool sends
  use that file. The password is different on each node and is never sent to
  the peer.
- **Nothing secret on a command line or in the environment.** SQL is sent on
  standard input, passwords are read from files inside the container, and the
  containers get no secret environment variables, so `ps` and
  `docker inspect` do not show them.
- **The tool never writes to the peer.** Everything it does to the peer is a
  `SELECT` through the one-replica cluster `duet_peer`. `promote` and `rejoin`
  change only the node they run on. Replication itself, of course, writes to
  both.
- **Keeper's client port stays on the host.** Port 9181 is published on
  `127.0.0.1` only and is otherwise reachable only on the node's own container
  network. Each ClickHouse server talks to the Keeper on its own node; no
  Keeper client connection crosses the link.

## What it does not protect

- **The Raft port has no authentication.** Keeper's Raft port (9234 in odd
  epochs, 9235 in even ones) crosses the link in plain text, and Keeper accepts
  Raft messages from whoever connects. This is not a theoretical concern: in
  the probes for this project a Keeper that was no longer a member of the
  cluster sent one `append_entries` request, and the receiving Keeper rolled
  back entries it had applied and aborted
  ([docs/design.md](docs/design.md#the-raft-port-changes-with-every-promote)).
  Publish the Raft port only on the address of the link (`--raft-bind`), and
  allow it from the peer only (firewalld rich rule or nftables). Keeper can use
  TLS for Raft; clickduet 0.1.0 does not configure it.
- **Whoever holds the shared secret and reaches port 9000 owns both nodes.**
  With a cluster `<secret>`, the receiving server trusts the sender about which
  user a query runs as. Treat the secret like the admin password of both
  servers, and allow port 9000 from the peer and your applications only.
- **No TLS between the nodes in 0.1.0.** Queries (9000), part transfer (9009)
  and Raft travel unencrypted. Use a private link, or a tunnel such as
  WireGuard between the two servers. The [two-host trials](test/results/operations.md)
  used WireGuard. [New port defaults](docs/operations.md#port-settings) use
  loopback. Check older saved configurations independently.
- **The processes run as root inside their containers.** clickduet starts the
  `clickhouse` binary directly (it does not use the image's entrypoint script,
  which needs a shell) and keeps the data under `/duet`, a path the image does
  not own, so that the same command line works with a named volume and with a
  host directory. With rootless Podman, root in the container is your
  unprivileged user on the host. With rootful Docker it is root, confined by
  the runtime's default capability set. `--run-arg=--user=UID:GID` runs them as
  another user if you prepare the ownership of the data and config
  directories; that was not measured.
- **Keeper's four-letter commands and client port are open to the host.**
  Any local user who can connect to `127.0.0.1:9181` can read and change
  Keeper's data. clickduet 0.1.0 sets no Keeper ACL.
- **`serve` has no login and no TLS.** Whoever reaches its port can read roles,
  epochs, the replication delay and the number of read-only tables. It listens on
  `127.0.0.1` unless you pass `--listen`. Admit only the load balancer.
- **Backups made by `promote` and `rejoin`** (`keeper-backup-*` in the config
  directory) contain Keeper's log and snapshots: table definitions, part
  names and checksums, not rows. They are never deleted by the tool.
- **A bundle's checksum proves integrity, not origin.** `clickduet load`
  verifies the SHA-256 values stored inside the bundle. Someone who can replace
  the bundle can replace those too. Carry the `sha256` line that
  `clickduet bundle` prints over a separate channel and compare it before
  loading.
- **The peer is trusted completely.** Whatever the peer writes is replicated
  here, including `DROP TABLE` and `ALTER`. A compromised peer is a compromised
  pair, as with any replication.
- **Data at rest** is not encrypted by clickduet.
