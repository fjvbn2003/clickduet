# Sending clients to the right node

[한국어](routing.ko.md) · [Monitoring](operations.md) · [Manual recovery](recovery.md) · [Overview](../README.md)

`clickduet serve` answers HTTP health checks about one node. A load balancer that
asks both nodes follows a [manual promotion](recovery.md) and a `rejoin` without a
new configuration. `serve` only reads. It never promotes a node, redirects a
client or changes a setting.

## Keeping writes closed after both servers recover

The [HAProxy example below](#haproxy) follows the reported roles. If you
require a separate decision before resuming traffic, start with the
[Duet Lab approval exercise](https://github.com/fjvbn2003/duet-lab/blob/957ee88004d012a9788ded8b22fd4506c4ae1f8b/examples/approved_route/README.md). Only A can receive traffic. A failed
check closes client sessions and never redirects them to B. The route stays
`HELD` after both servers recover until an operator approves it.

The exercise expects `/lead` to pass on A and to return 503 with `no: not_lead` on B.
Both `/read` checks must pass. Inspect the replication queue and compare the rows
you inserted on both servers before reopening.

Prepare HAProxy 3.2.31 with Lua 5.4.9 as shown in the exercise. From the
Duet Lab checkout, simulate the responses locally. Verify that a 61-second-old
review number fails and that the open session ends on a fault. The second
command prints a configuration with example addresses.

```sh
python3 -B examples/approved_route/rehearse.py clickduet A --expiry
python3 -B examples/approved_route/config.py clickduet A --a 192.0.2.11 --b 192.0.2.12
```

Maintenance on either server interrupts this route. Block clients that
can bypass the proxy separately.

## Routing is not fencing

> - **Isolate the old lead before you promote**, as [recovery.md](recovery.md)
>   says. After a promotion, two leads that cannot see each other both answer 200.
>   Neither can know about the other.
> - A 503 stops new connections at the balancer. A client that knows the
>   server's address can still insert there.
> - **Sessions that are already open stay open** until something closes them.
>   The balancer has to do that (`on-marked-down shutdown-sessions` in HAProxy).
> - An answer is about `--interval` old. If the probe of this node hangs, the
>   last answer stays until the probe gives up, and never longer than
>   `--stale-after`.

## Start it

Run one `serve` on each server, as the account that started the node.

```sh
bin/clickduet serve                              # answers on 127.0.0.1:8124
bin/clickduet serve --listen 192.0.2.11:8124     # for a balancer on another host
curl -i http://127.0.0.1:8124/lead
```

There is no login and no TLS. Anyone who reaches the port can read the state, and
64 idle connections keep the balancer out for up to 5 s.
Use loopback or a private address and let the firewall admit the balancer only.
An IPv6 address goes in brackets, `--listen '[::1]:8124'`. Pass the same `--name`
and `--conf` as for the other commands.

| Path | 200 when | Otherwise |
| --- | --- | --- |
| `/lead` | `/write` is 200 and this node is the lead. At most one node, unless there are two leads. | 503 |
| `/write` | This node takes inserts. Its Keeper opens a session, no replicated table is read-only, and no newer lead is known. | 503 |
| `/read` | As `/write`, and the replication delay is within `--max-lag-seconds`. | 503 |
| `/read-stale` | This node answers `SELECT` and is not superseded. Nobody may know how old its rows are. | 503 |
| `/state` | Always. JSON with roles, epochs, delay, the age of each answer and all reasons. | |

`GET`, `HEAD` and `OPTIONS` get the same status. Another path is 404, another
method 405, a request above 8 KiB 431, and one that takes longer than 5 s 408.
At most 64 connections are open at a time. More are closed at once.

For alerts use [`check`](operations.md#is-replication-healthy). It compares both
nodes, which no path here does.

## Which path to use

**Send inserts to `/lead`.** Both nodes take inserts while the pair is healthy, so
two servers that answer 200 on `/write` are normal. A balancer cannot tell them
from two leads that lost each other. Two servers that answer 200 on `/lead` are
always wrong, and the balancer can refuse new clients then.

This costs little. The follow can only insert while the Keeper of the lead
answers. If you use `/write` for both servers, a cut link also interrupts the
clients of the follow. The one case where `/write` helps is a lead whose
ClickHouse server is stopped while its Keeper still runs.

**Send reads to `/read`, and to `/read-stale` when no server is left there.**

| Event | `/lead` | `/write` | `/read` | `/read-stale` |
| --- | --- | --- | --- | --- |
| Healthy pair | lead | both | both | both |
| Follow stopped or hanging | lead | lead | lead | lead |
| Link cut | lead | lead | lead | both |
| Lead lost, nobody promoted yet | none | none | none | follow |
| Follow promoted | new lead | new lead | new lead | new lead |
| Old lead back, before `rejoin` | new lead | new lead | new lead | new lead |
| Two leads that cannot see each other | **both** | both | both | both |
| Two leads that see each other | higher epoch | higher epoch | higher epoch | higher epoch |

When the lead is lost, the follow is read-only until a person promotes it. It
cannot tell a dead lead from a cut link, behind which the lead still takes
inserts. So it leaves `/read` and stays on `/read-stale`. With the example below,
reads go to the lead while the link is cut and to the follow when the lead is gone.

After a promotion the new lead may know of a part that only the old lead has. It
then waits for it, the delay grows, and `/read` closes with `lag_exceeded`. Reads
continue over `/read-stale`. The return of the old lead alone does not end this:
until `rejoin` it uses its own Keeper, and the new lead does not ask it for the part.
In 36 CI runs with inserts all the time, this happened in 30 promotions behind a cut
link and in 2 after the lead was killed. `/read` opens again when the `rejoin` is
complete.

## What the checks of ClickHouse do not show

ClickHouse has `/ping` and `/replicas_status` on its HTTP port. Asked in the
[test run](../test/results/routing-arm64-docker.log) with ClickHouse 26.8.61.11 and
default settings:

| State | `/ping` | `/replicas_status` | `system.replicas` |
| --- | --- | --- | --- |
| Follow without a lead, inserts fail | 200 | 200 | all tables read-only, `absolute_delay` 0 |
| Superseded lead whose Keeper is stopped | 200 | 200 | all tables read-only, `absolute_delay` is the current Unix time |
| Superseded lead that still takes inserts | 200 | 200 | no table read-only, `absolute_delay` 0 |

`/replicas_status` goes by the replication delay relative to the other replica and
closes at 300 s by default. A node without a Keeper session has no usable delay. The
last row is the dangerous one. Inserts there succeed and the pair never gets them.
Only the epoch of the peer shows it.

`serve` compares the epochs. A node that has seen a higher epoch stays closed on
every path until `rejoin`, also when it loses sight of the peer again.

## Reasons

A 503 names its reasons in the body and in `/state`.

| Reason | Meaning |
| --- | --- |
| `not_lead` | Only on `/lead`. This node is the follow. |
| `keeper_unavailable` | The Keeper on this node does not open a session. The lead is lost, the link is cut or Keeper is down. |
| `tables_read_only` | At least one replicated table refuses inserts. `status` shows how many. |
| `lag_exceeded` | Only on `/read`. The largest `absolute_delay` is above the limit. |
| `superseded` | The peer was promoted after this node. [Rejoin](recovery.md) this node. |
| `split_brain` | Both nodes lead at the same epoch. Both answer 503. [Choose one](recovery.md). |
| `promotion_unfinished` | A `promote` stopped half way. [Resume it](recovery.md#a-promotion-that-stopped-half-way). |
| `rejoin_unfinished` | A `rejoin` is running or stopped half way. Tables may be missing. Run `rejoin --yes` again, with `--wipe` if the first one had it. |
| `not_joined` | A new follow has not reached the lead yet. |
| `tables_missing` | The server has not loaded all replicated tables, or `join` has not finished. |
| `state_mismatch` | The running server has another role or epoch than the saved state. Normal for a moment during `promote`. |
| `peer_unchecked` | This node just started to answer, or its last answer had expired, and it has not asked its peer since. |
| `local_unavailable` | The last probe of this node failed. A lost probe is repeated once, at once. |
| `local_stale` | No probe finished within `--stale-after`. |
| `node_identity` | The peer address leads back to this node. |

If the peer does not answer, the lead stays open. Otherwise the loss of the follow
would stop inserts.

One read-only table closes `/lead`, `/write` and `/read` for the whole node, because
a balancer does not know which table a client wants. Tables that are just being
created do not count.

| Option | Default | |
| --- | --- | --- |
| `--listen HOST:PORT` | `127.0.0.1:8124` | |
| `--interval S` | 2 | Seconds between probes of each node. |
| `--stale-after S` | 10 | An older answer counts as none. At least twice `--interval` and at least 1 s above it, at most 300. Measured on the monotonic clock. |
| `--max-lag-seconds N` | 59 | For `/read`, as in `check`. |

Requests read the last result and never start a probe. Each probe opens and closes
one Keeper session and starts two `clickhouse-client` processes in the container.
They are not written to `system.query_log`. In the test run each idle server used
2.9 to 3.0 s of CPU time per minute without `serve` and 5.6 to 5.7 s with it.

## What it does not see

- A full disk, too many parts, missing grants or quotas. No probe inserts anything.
- Whether clients reach the published port of ClickHouse. The probe runs inside the
  container.
- Rows that differ. Use `verify`.
- That its own host was suspended or its virtual machine paused. The monotonic
  clock can stand still meanwhile, so old answers look recent for one more probe.
  Not tested.
- What it knew before a restart. A superseded lead that cannot reach its peer when
  `serve` starts answers 200 again. Do not start its Keeper (`up` refuses that) and
  keep it isolated.
- A pair that was set up again under the same name with new state. Epochs start at 1
  again, so restart `serve` on both servers.
- Tables that only the other node has. A table created without `ON CLUSTER duet` does
  not close `/read` on the node that lacks it, but `check` reports it. Add a new
  follow to the balancer after `up` or `join` has ended with status 0.
- Inserts with `insert_quorum = 2`. They fail while the follow is down, although the
  lead answers 200.

## As a systemd user unit

Copy [clickduet-serve.service](../examples/routing/clickduet-serve.service) to
`~/.config/systemd/user/` and put in your own path and address.

The `routing` job in CI checks this unit and starts it, with systemd 255.

```ini
[Unit]
Description=clickduet health checks for a load balancer

[Service]
ExecStart=/usr/bin/python3 %h/clickduet/bin/clickduet serve --listen 192.0.2.11:8124
Restart=on-failure
RestartSec=2

[Install]
WantedBy=default.target
```

```sh
systemctl --user daemon-reload
systemctl --user enable --now clickduet-serve
loginctl enable-linger "$USER"
journalctl --user -u clickduet-serve     # one line each time an answer changes
```

This unit may start at boot. It answers 503 until the node runs, and it does not
start the node. It needs no change after `promote` or `rejoin`.

## HAProxy

> This example can resume traffic without a separate approval.
> To require one, use the [single-destination exercise](#keeping-writes-closed-after-both-servers-recover).

The file is [haproxy.cfg](../examples/routing/haproxy.cfg).

> HAProxy was not installed where this was developed. The `routing` job in CI runs
> the file with the HAProxy of Ubuntu 24.04. Check your own copy with
> `haproxy -c -f haproxy.cfg` and rehearse a promotion before you use it.

```text
# Role checks only. This file does not require approval to resume connections.
# See docs/routing.md for the operator-controlled route.
global
    maxconn 4096

defaults
    mode tcp
    timeout connect 3s
    timeout check 3s
    timeout client 1h
    timeout server 1h

frontend clickhouse_write
    bind 127.0.0.1:8123
    # Two servers that both say "lead" and cannot see each other. Take no new clients.
    tcp-request connection reject if { nbsrv(clickhouse_lead) gt 1 }
    default_backend clickhouse_lead

backend clickhouse_lead
    option httpchk GET /lead
    http-check expect status 200
    default-server check port 8124 inter 2s downinter 1s fall 2 rise 1 on-marked-down shutdown-sessions
    server clickhouse1 192.0.2.11:8123
    server clickhouse2 192.0.2.12:8123

# Rows arrive here a moment after they were inserted on the other server.
frontend clickhouse_read
    bind 127.0.0.1:8133
    # No server can show that its rows are current, for example after the lead was lost.
    use_backend clickhouse_read_stale if { nbsrv(clickhouse_read) eq 0 }
    default_backend clickhouse_read

backend clickhouse_read
    option httpchk GET /read
    http-check expect status 200
    default-server check port 8124 inter 2s downinter 1s fall 2 rise 1 on-marked-down shutdown-sessions
    server clickhouse1 192.0.2.11:8123
    server clickhouse2 192.0.2.12:8123

backend clickhouse_read_stale
    option httpchk GET /read-stale
    http-check expect status 200
    default-server check port 8124 inter 2s downinter 1s fall 2 rise 1 on-marked-down shutdown-sessions
    server clickhouse1 192.0.2.11:8123
    server clickhouse2 192.0.2.12:8123
```

- The servers have to publish port 8123 on these addresses. The
  [quick start](../README.md#quick-start) publishes 9000 and 9009 only, so add
  `--publish 192.0.2.11:8123:8123` at the first `up`. For native clients write 9000
  instead of 8123 in the three backends.
- Bind the frontends where the applications run, or on an address only they can
  reach. On one of the two servers choose free ports.
- ClickHouse sees the balancer's address as the client. Create the application users
  with `ON CLUSTER duet`, because users are not replicated.
- `on-marked-down shutdown-sessions` closes the sessions to a lost lead. A client
  whose insert was under way has to treat it as unknown and
  [check](operations.md#resolve-an-uncertain-insert).
- Keep `fall` at 2 or more. One lost probe answers 503 for about 0.1 s, and a single
  failed check must not close the sessions to a healthy node.
- Do not mark a server as `backup` in `clickhouse_lead`. HAProxy would then count one
  server when both lead, and the `reject` line would not work.
- The `reject` line stops new connections only. With two leads both servers stay up,
  so a session that was already open keeps inserting into the old one.
- Rows inserted on the lead reach the other server a moment later. An application that
  must read its own insert at once should read over the write port.

## What was tested

`test/routing.sh` starts two real nodes with ClickHouse 26.8.61.11 and one `serve`
for each with the default interval, all on one machine, and walks through every state
in the tables above. The [log of one run](../test/results/routing-arm64-docker.log)
is from Docker 29.7.2 on arm64, without HAProxy. Times are from the event to the
answer, asked every 50 ms:

| Event | Until the answers changed |
| --- | --- |
| Lead frozen (`docker pause`), no node on `/lead` | 2.7 s |
| Lead killed, no node on `/lead` | 1.4 s |
| Lead killed, the follow off `/write` and `/read` | 3.0 s |
| Follow hangs (its server process is stopped with a signal), off all paths | 3.8 s |
| Link cut, the follow off `/write` and `/read` | 2.6 s |
| Follow promoted, on `/lead` | 0.9 s after `promote` returned |
| Old lead rejoined, on `/write` and `/read` | 0.8 s after `rejoin` returned |

- 40 tables were created and dropped while `serve` ran. No path closed.
- The client of a probe was killed 5 times. `/lead` was away from 200 for at most
  122 ms each time.
- `/read-stale` on the follow stayed 200 from the kill of the lead to the end of the
  promotion.
- The old lead did not answer 200 on any path after it came back.

A change shows up at the next probe, so these times depend on when it falls into the
interval. The balancer adds its own delay, 2 failed checks in the example.
`test/test_serve.py` covers every reason above without a container.

HAProxy 2.8.30 ran with the example in CI, on Ubuntu 24.04 with Docker 28.0.4
([log](../test/results/routing-x86_64-ci-docker.log)). CI repeats it with Podman.
These are single trials:

| Event | Clients behind HAProxy |
| --- | --- |
| Lead frozen | The open session was closed after 6.0 s. New reads went to the follow. In 36 later runs with Podman the session took 4.0 to 10.4 s, and in 2 of them longer than the 10 s for which the client waited. |
| Lead killed, follow promoted by hand | 42 s without an accepted insert. The promotion took 27 s of that. |
| Link cut | New reads went only to the lead. |
| Two leads | 0 of 495 new inserts accepted. **A session opened before the promotion still wrote to the old lead.** |
| Link restored | The session on the superseded lead was closed after 2.2 s. |

Two separate servers, many tables and load have not been tested.

```sh
test/routing.sh                  # both parts
test/routing.sh haproxy          # one part, haproxy or systemd
```

A part whose program is missing is skipped, and the script then ends with
status 77. Without HAProxy the first part still checks what `serve` tells a
balancer in each state.
