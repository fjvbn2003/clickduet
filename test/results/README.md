# Test results

The saved output of the runs that the documentation quotes. A number in
`README.md`, `docs/` or `CHANGELOG.md` should be findable in one of these
files. The files are the output as it was printed. Nothing was removed from
them. The last line of each (`exit=N`) was added by the shell that started
the run and is the script's exit status.

## How to read a header

Every run prints, before its results:

```text
# clickduet scenarios
# started:  2026-12-10T19:32:56Z
# tool:     clickduet 0.1.0
# runtime:  docker, client 29.7.2, server 29.7.2
# host:     Darwin 25.5.0 arm64, macOS 26.5.2; bash 3.2.57(1)-release; python 3.9.6
# engine:   Docker Desktop, kernel 7.0.12-linuxkit, aarch64, 10 CPUs, 8319504384 B
# image:    docker.io/clickhouse/clickhouse-server:26.8
#           id sha256:3ae7..., linux/arm64, 263468124 B
#           digest clickhouse/clickhouse-server@sha256:3ae7...
# server:   ClickHouse 26.8.61.11
# other containers running on this engine when the run started: 11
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
  engine. They were there during every run.

## Files

| File | What | Result |
|---|---|---|
| `0.1.0-arm64-docker-scenarios-run1.log` | `CLICKDUET_TEST_OFFLINE=1 test/scenarios.sh`, all scenarios | 133 ok, 0 failed, 1387 s |
| `0.1.0-arm64-docker-scenarios-run2.log` | `test/scenarios.sh`, all scenarios | 132 ok, 0 failed, 1339 s |
| `0.1.0-arm64-docker-probes-run1.log` | `test/probes/keeper-learner.sh` | 10 ok, 0 failed, 206 s |
| `0.1.0-arm64-docker-probes-run2.log` | the same | 10 ok, 0 failed, 205 s |
| `dev-arm64-docker-default-init-retry.log` | s13 and s03 from a development run before clickduet set `initialization_retry_period`: the restarted follow needs 67203 ms to catch up | 10 ok, 0 failed |
| `dev-arm64-docker-late-rejoin-default-tries.log` | A promote, then 150 s without the old lead, with Keeper's default `configuration_change_tries_count`: the promoted Keeper's log up to "was not accepted by Raft after 20 retries", and its cluster config afterwards (itself only). Three lines that named a directory of the development host or belonged to a mistake in the script were removed, and the stack trace was cut from the error line | no checks; a transcript |
| `dev-arm64-docker-probe-newid.log` | An earlier form of the Keeper probe in which the promoted Keeper takes a new server id (4) and keeps the Raft port. It still exits 133 when the old voter returns | no checks; a transcript |

The two `0.1.0` scenario runs and the two probe runs were made one after the
other on 2026-12-10 (UTC) with the code as it is in this repository, except
for one line: run 2's `scenarios.sh` prints how long `status` took in s05.

The `dev-` files are from earlier the same day, with earlier code. They are
kept for the one fact each is quoted for.

## Adding a result

Save the complete output of `test/scenarios.sh` (and of
`test/probes/keeper-learner.sh`) under a name that says version, architecture
and runtime, add a line to the table above, and do not edit the saved file.
