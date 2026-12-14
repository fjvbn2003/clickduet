"""Keep destructive integration scenarios inside one private, random namespace."""

import json
import os
import re
import secrets
import shutil
import stat
import subprocess
import sys
from pathlib import Path

TOOL = "clickduet"
PREFIX = "cd"
CONTAINERS = "a b a-keeper b-keeper p-k1 p-k2 p-addr".split()
VOLUMES = "a-data b-data b-reseed a-keeper-data b-keeper-data p-k1-data p-k2-data".split()
NETWORKS = "link lan-a lan-b p-net".split()
UNITS = "a-keeper b-keeper a b".split()
BASE = Path(os.environ.get(TOOL.upper() + "_TEST_DIR") or Path(__file__).resolve().parents[1] / ".work")
PATTERN = re.compile(PREFIX + "-[a-f0-9]{24}")


def check(condition, message):
    if not condition:
        raise ValueError(message)


def identity(directory):
    info = directory.lstat()
    check(stat.S_ISDIR(info.st_mode) and info.st_uid == os.getuid(), "unexpected owner or directory type")
    check(stat.S_IMODE(info.st_mode) == 0o700, "expected a private test directory")
    return [TOOL, str(directory), info.st_dev, info.st_ino]


def create(runtime, pid):
    check(runtime in ("podman", "docker") and pid > 1, "expected a local Podman or Docker test run")
    # The existing scenario scripts turn generated options into shell words.
    check(
        re.fullmatch(r"[\w./-]+", str(BASE.resolve())),
        "choose a test path without spaces or metacharacters",
    )
    BASE.mkdir(mode=0o700, parents=True, exist_ok=True)
    check(not BASE.is_symlink(), "refusing a symlinked test root")
    directory = BASE.resolve() / (PREFIX + "-" + secrets.token_hex(12))
    directory.mkdir(mode=0o700)
    data = {"identity": identity(directory), "runtime": runtime, "owner": pid}
    with (directory / ".owner").open("x") as out:
        json.dump(data, out)
    print(directory)


def remove_resources(runtime, run):
    def engine(*argv):
        out = subprocess.run(
            [runtime, *argv],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            text=True,
            timeout=120,
            check=True,
        )
        return out.stdout.strip().splitlines()

    live = set(engine("container", "ls", "-a", "--format", "{{.Names}}"))
    for suffix in CONTAINERS:
        name = run + "-" + suffix
        if name in live:
            result = engine("container", "inspect", "--format", "{{.Id}} {{.Name}}", name)
            check(len(result) == 1, "expected one container")
            cid, actual = result[0].split()
            check(re.fullmatch("[a-f0-9]{64}", cid) and actual.lstrip("/") == name, "container changed")
            engine("rm", "-f", "-v", cid)
    for kind, suffixes in (("volume", VOLUMES), ("network", NETWORKS)):
        names = set(engine(kind, "ls", "--format", "{{.Name}}"))
        for suffix in suffixes:
            name = run + "-" + suffix
            if name in names:
                # A volume or network in use must never remove another container.
                engine(kind, "rm", name)
    tag = "localhost/" + run + ":offline"
    if tag in engine("image", "ls", "--format", "{{.Repository}}:{{.Tag}}"):
        engine("image", "rm", tag)


def user_units():
    home = Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config")
    check(home.is_absolute(), "expected an absolute user config directory")
    return (home / "containers" / "systemd").resolve()


def manager(*args, required=True):
    return subprocess.run(
        ["systemctl", "--user", *args],
        check=required,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        timeout=180,
    ).returncode


def install_units(directory, names):
    check(
        names and all(name in {directory.name + "-" + s for s in UNITS} for name in names),
        "unexpected test unit",
    )
    units = user_units()
    units.mkdir(parents=True, exist_ok=True)
    for name in names:
        source = directory / "quadlet" / (name + ".container")
        check(stat.S_ISREG(source.lstat().st_mode), "expected a generated unit")
        target = units / source.name
        check(
            not os.path.lexists(target) and manager("cat", name + ".service", required=False) != 0,
            "a unit already uses this name",
        )
        # Keep enough information to clean up even after a SIGKILL. Creating a
        # symlink is exclusive and leaves the generated file in the private run.
        with source.with_suffix(".link").open("x") as f:
            f.write(str(target))
        target.symlink_to(source)
    manager("daemon-reload")


def remove_units(directory):
    pending = []
    for suffix in UNITS:
        source = directory / "quadlet" / f"{directory.name}-{suffix}.container"
        record = source.with_suffix(".link")
        if not os.path.lexists(record):
            continue
        check(stat.S_ISREG(record.lstat().st_mode), "expected a unit record")
        target = user_units() / source.name
        check(record.read_text() == str(target), "test unit directory changed")
        check(
            target.is_symlink() and os.readlink(target) == str(source),
            "test unit was removed or replaced, inspect it before cleanup",
        )
        pending.append((source, target, record))
    for source, target, record in pending:
        service = source.stem + ".service"
        # A generator interrupted before daemon-reload may have no loaded unit.
        stopped = manager("stop", service, required=False)
        check(stopped in (0, 5), "could not stop " + service)
        if stopped == 0:
            # systemd can unload a successful transient unit immediately.
            # reset-failed on a cleanly stopped unit can itself return 1.
            failed = manager("is-failed", service, required=False)
            check(failed in (0, 1), "could not inspect " + service)
            if failed == 0:
                manager("reset-failed", service)
        check(target.is_symlink() and os.readlink(target) == str(source), "unit changed during cleanup")
        target.unlink()
        record.unlink()
    if pending:
        manager("daemon-reload")


def validate_run(directory, owner):
    check(PATTERN.fullmatch(directory.name), "invalid test run name")
    check(directory.parent == BASE.resolve() and not BASE.is_symlink(), "refusing another test root")
    expected = identity(directory)
    marker = directory / ".owner"
    check(stat.S_ISREG(marker.lstat().st_mode), "missing ownership record")
    data = json.loads(marker.read_text())
    check(
        data["identity"] == expected and data["runtime"] in ("podman", "docker"), "test identity changed"
    )
    pid = data["owner"]
    check(type(pid) is int and 1 < pid <= 2**31 - 1, "invalid owner")
    if owner is None:
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            pass
        else:
            raise ValueError("the test process is still active")
    else:
        check(pid == owner == os.getppid(), "only the starting shell can finish this run")
    return data["runtime"], expected


def clean(directory, owner=None):
    runtime, expected = validate_run(directory, owner)
    remove_units(directory)
    remove_resources(runtime, directory.name)
    check(identity(directory) == expected, "directory changed during cleanup")
    shutil.rmtree(directory)


def main(args):
    if args[0] == "new":
        create(args[1], int(args[2]))
    elif args[0] in ("link", "detach"):
        directory = Path(args[1])
        runtime, _ = validate_run(directory, int(args[2]))
        check(runtime == "podman", "Quadlet requires Podman")
        if args[0] == "link":
            install_units(directory, args[3:])
        else:
            remove_units(directory)
    elif args[0] == "finish":
        clean(Path(args[1]), int(args[2]))
    elif args[0] == "clean":
        run = os.environ.get("RUN")
        if run:
            check(PATTERN.fullmatch(run), "use the exact run ID printed by the test")
            clean(BASE.resolve() / run)
        else:
            print("To remove one interrupted or retained test, use make clean RUN=<run-id>.")
            if BASE.is_dir() and not BASE.is_symlink():
                for path in sorted(BASE.iterdir()):
                    if PATTERN.fullmatch(path.name):
                        print(path.name)
    else:
        raise ValueError("unknown sandbox operation")


if __name__ == "__main__":
    try:
        main(sys.argv[1:])
    except (OSError, ValueError, KeyError, IndexError, TypeError, subprocess.SubprocessError) as exc:
        sys.exit(f"Test sandbox error: {exc}")
