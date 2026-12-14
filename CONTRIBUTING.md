# Contributing to clickduet

[한국어](CONTRIBUTING.ko.md) · [Branches and releases](BRANCHING.md) · [Security](SECURITY.md)

A useful first contribution can be a failing test, clearer example,
translation or a brief account of a restore drill. Try a distributed DDL case or document a tested Quadlet and Podman combination.

## Start with a small reproduction

1. Check the [issues](https://github.com/fjvbn2003/clickduet/issues) for related work.
   Include the command, versions, expected behavior and the smallest
   synthetic fixture that demonstrates the problem.
2. Fork the project and create a short-lived branch from current `main`.
3. Run the offline checks below, add a failing regression and run them again
   after the fix. Exercise the changed behavior on a disposable host.
4. Open a focused pull request against `main`. Describe the risk to existing
   data, test output, compatibility and how an operator can roll back.
   Drafts are welcome for early feedback.

### Offline

```sh
make lint unit
```

### Small live test

Use a clean test account and a separate host. Integration scripts can
create and remove containers, networks, volumes or local fixtures with
reserved names. Keep production credentials and data off this host.

```sh
test/scenarios.sh s01
```

## Safety and review

Keep exactly two service endpoints. A third host may observe a test.
A failed probe must never promote, replace, redirect or delete a writer.
Show both refused and successful operations when changing recovery behavior.
Cover a retry after interruption and preserve both originals on uncertainty.
Redact identifiers, secrets, local paths and private network details from
public output. Use [private reporting](SECURITY.md) for vulnerabilities.

## Project-specific notes

Bug reports with a reproducing scenario are the most useful contribution.
Attach the output of `clickduet version`.

## Rules of the house

- The CLI is one Python file, standard library only (Python 3.6+). It reaches
  ClickHouse only through `clickhouse-client` inside the container and Keeper
  through its four-letter commands and `clickhouse keeper-client`. Keep it that
  way: the target is a server where nothing can be installed.
- No shell inside the container. The ClickHouse project has announced images
  built without one; everything clickduet runs in a container is the
  `clickhouse` binary itself. Files go in and out with the runtime's `cp`.
- Every behaviour claimed in the README has a check in `test/scenarios.sh`.
  A change in behaviour comes with a change to a scenario.
- A change must keep both runtimes working. What differs between Podman and
  Docker is kept behind an explicit check of the runtime or the host
  (`remove()`, `relabel()`, the `--ulimit` in `server_cmd()`).
- SQL built by the tool takes identifiers through `qi()` and strings through
  `qs()`. Passwords travel in files and on stdin, never on a command line.
- Numbers in the documentation are measured, and say where. Do not add a
  number that was not measured; write "not measured" instead. A number in the
  documentation must be findable in a file under `test/results/`.

## Running the checks

```sh
make lint                 # python3 -m py_compile, bash -n, and shellcheck if it is installed
make unit                 # offline checks and guard regressions, no containers
test/quadlet.sh           # disposable Linux host with rootless Podman and user systemd
make test                 # all scenarios; Podman, or Docker where there is no Podman
make test T="s01 s06"     # only these scenarios
make probes               # the Keeper probes behind the design
CLICKDUET_RUNTIME=docker make test
make clean                # remove what an interrupted run left behind
```

The scenarios start four containers on the local machine (`cd-a`, `cd-b`,
`cd-a-keeper`, `cd-b-keeper`) with three networks (`cd-link`, `cd-lan-a`,
`cd-lan-b`), four volumes and a work directory `.work/`. They remove all of
them at the end. How long a full run took and how much memory the nodes used
is in [docs/scenarios.md](docs/scenarios.md#test-host).

| Script | What it is |
|---|---|
| `test/scenarios.sh` | The failure scenarios. This is the test suite. |
| `test/lib.sh` | The rig: two nodes on one machine, a network that stands in for the link. |
| `test/probes/keeper-learner.sh` | The Keeper-only probes (s00) that decided the design: learner recovery, the returning old voter, the Raft port. |

`shellcheck` was not available where 0.1.0 was developed, so the scripts have
only been through `bash -n` there. The CI workflow
([.github/workflows/ci.yml](.github/workflows/ci.yml)) runs shellcheck on
every push and pull request; its first runs found the problems listed in
CHANGELOG.md.

## Results

A run prints its own header: the tool version, the host, the runtime, the
image id and digest, and the server version. To add a result, save the
complete output under `test/results/` and add a line to
[test/results/README.md](test/results/README.md). Do not edit a saved log. If
something in it must not be published, say in the index what was removed.

## Releases

The version is the `VERSION` constant in `bin/clickduet`. A release changes
that constant, adds a section to [CHANGELOG.md](CHANGELOG.md) with the runs it
was measured with, and is tagged `vX.Y.Z`.
