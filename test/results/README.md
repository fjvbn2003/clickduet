# Test results

[Two-guest trial](operations.md) · [Machine-readable evidence](two-guest.json)

The saved output of the runs that the documentation quotes. A number in
`README.md`, `docs/` or `CHANGELOG.md` should be findable in one of these
files. The files are the output as it was printed. Nothing was removed from
them. The last line of each (`exit=N`) was added by the shell that started
the run and is the script's exit status. The CI logs have no such line:
GitHub Actions reported each step's status (all passed).

## How to read a header

Every run prints, before its results:

```text
# clickduet scenarios
# started:  2026-12-14T06:25:44Z
# tool:     clickduet 0.1.0
# runtime:  docker, client 29.7.2, server 29.7.2
# host:     Darwin 25.5.0 arm64, macOS 26.5.2; bash 3.2.57(1)-release; python 3.9.6
# engine:   Docker Desktop, kernel 7.0.12-linuxkit, aarch64, 10 CPUs, 8319504384 B
# image:    docker.io/clickhouse/clickhouse-server:26.8
#           id sha256:3ae7..., linux/arm64, 263468124 B
#           digest clickhouse/clickhouse-server@sha256:3ae7...
# server:   ClickHouse 26.8.61.11
# other containers running on this engine when the run started: 3
```

- `tool`: the clickduet version under test.
- `host`: kernel and architecture (`uname -srm`), the operating system, and
  the bash and Python that ran the test. No host name.
- `engine`: for Docker Desktop, the Linux virtual machine the containers run
  in: its kernel, CPUs and memory.
- `image`: the tag, the local image id, platform and size, and the registry
  digest. With Docker Desktop's image store the id is the digest of the image
  index, which is why the two are the same. Run 1 removed the image and
  loaded it back from a bundle in its last scenario; run 2 therefore ran with
  the loaded image, and its header shows the same id and digest.
- `server`: the ClickHouse version the image reports.
- The last header line counts the containers of unrelated work on the same
  engine. They were there during every run. In the 2026-12-14 runs two of
  the three were the idle containers of another two-node test rig (2 to 3%
  CPU each); a check every 30 s saw them in all 128 samples.

## Files

| File | What | Result |
|---|---|---|
| `0.1.0-arm64-docker-scenarios-run1.log` | `CLICKDUET_TEST_OFFLINE=1 test/scenarios.sh`, all scenarios | 136 ok, 0 failed, 1615 s |
| `0.1.0-arm64-docker-scenarios-run2.log` | `test/scenarios.sh`, all scenarios | 135 ok, 0 failed, 1676 s |
| `0.1.0-arm64-docker-probes-run1.log` | `test/probes/keeper-learner.sh` | 10 ok, 0 failed, 204 s |
| `0.1.0-arm64-docker-probes-run2.log` | the same | 10 ok, 0 failed, 195 s |
| `0.1.0-x86_64-ci-docker.log` | GitHub Actions run 48927753722, job `scenarios (docker)`: `test/scenarios.sh`, then `test/probes/keeper-learner.sh`, Docker 28.0.4, ubuntu-24.04 x86_64 | 135 ok, 0 failed, 1762 s; 10 ok, 0 failed, 209 s |
| `0.1.0-x86_64-ci-podman.log` | the same run, job `scenarios (podman)`, Podman 4.9.3 as the runner's unprivileged user | 135 ok, 0 failed, 2181 s; 10 ok, 0 failed, 216 s |
| `dev-arm64-docker-default-init-retry.log` | s13 and s03 from a development run before clickduet set `initialization_retry_period`: the restarted follow needs 67203 ms to catch up | 10 ok, 0 failed |
| `dev-arm64-docker-late-rejoin-default-tries.log` | A promote, then 150 s without the old lead, with Keeper's default `configuration_change_tries_count`: the promoted Keeper's log up to "was not accepted by Raft after 20 retries", and its cluster config afterwards (itself only). Three lines that named a directory of the development host or belonged to a mistake in the script were removed, and the stack trace was cut from the error line | no checks; a transcript |
| `dev-arm64-docker-probe-newid.log` | An earlier form of the Keeper probe in which the promoted Keeper takes a new server id (4) and keeps the Raft port. It still exits 133 when the old voter returns | no checks; a transcript |
| `dev-arm64-docker-s22-s10.log` | `test/scenarios.sh s22 s10` from 2026-12-25: a resumed promotion, and split brain with NULL rows and a detached partition | 47 ok, 0 failed, 399 s |
| `routing-arm64-docker.log` | `test/routing.sh` from 2026-12-25 (UTC): the answers of `serve` in every state of a pair. HAProxy and systemd were not installed, so those parts are skipped (exit 77). Four other containers ran on the same engine when it started | 86 ok, 0 failed, 433 s |
| `routing-x86_64-ci-docker.log` | GitHub Actions run 51867730072, job `routing (docker)`: `test/routing.sh haproxy`, then `test/routing.sh systemd`, HAProxy 2.8.30, systemd 255, Docker 28.0.4, ubuntu-24.04 x86_64 | 107 ok, 0 failed, 510 s; 6 ok, 0 failed, 3 s |

The four `0.1.0-arm64` runs were made one after the other on 2026-12-14
(UTC), on commit `cbc292a` with the code as it is in this repository. The
CI logs are from commit `966034a`, whose code is the same; only
documentation changed after it. The CI log of a job holds the output of
both steps with the runner's timestamps removed.

Run 1 has one check more than run 2: it removes the image before `load` in
s19 and checks that it is gone. The CI runs do not set
`CLICKDUET_TEST_OFFLINE` and have run 2's count.

The other `dev-` files are from 2026-12-10, with earlier code. They are kept for
the one fact each is quoted for.

## Adding a result

Save the complete output of `test/scenarios.sh` (and of
`test/probes/keeper-learner.sh`) under a name that says version, architecture
and runtime, add a line to the table above, and do not edit the saved file.
