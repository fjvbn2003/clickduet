"""Check and optionally stop one local, rootless clickduet Quadlet pair in order."""
import argparse
import os
import re
import subprocess
import sys


class StopError(Exception):
    pass


def call(argv, expected=0, timeout=20):
    result = subprocess.run(argv, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                            stderr=subprocess.PIPE, timeout=timeout, universal_newlines=True)
    if result.returncode != expected:
        raise StopError("%s returned %d, expected %d" % (argv[0], result.returncode, expected))
    return result.stdout.strip()


def service(name, role, active):
    unit = name + ".service"
    props = "Id,SourcePath,Description,LoadState,ActiveState,Result,ExecMainStatus,Job,NeedDaemonReload"
    output = call(["systemctl", "--user", "show", "--property=" + props, unit])
    values = {}
    for row in output.splitlines():
        key, sep, value = row.partition("=")
        if not sep or key in values:
            raise StopError("unexpected systemd output for " + unit)
        values[key] = value
    expected = {
        "Id": unit, "LoadState": "loaded", "Job": "", "NeedDaemonReload": "no",
        "ActiveState": "active" if active else "inactive", "Result": "success", "ExecMainStatus": "0",
    }
    for key, value in expected.items():
        if values.get(key) != value:
            raise StopError("%s has %s=%s" % (unit, key, values.get(key, "unknown")))
    match = re.fullmatch(r"clickduet node ([12]), ClickHouse " + role, values.get("Description", ""))
    if not match or os.path.basename(values.get("SourcePath", "")) != name + ".container":
        raise StopError("cannot identify " + unit)
    return match[1]


PODMAN = ["podman", "--remote=false", "container"]


def running(name, role):
    node = service(name, role, True)
    fmt = '{{.Name}} {{.State.Status}} {{index .Config.Labels "PODMAN_SYSTEMD_UNIT"}} {{.Id}}'
    info = call(PODMAN + ["inspect", "--format", fmt, name]).split()
    if (len(info) != 4 or info[:3] != [name, "running", name + ".service"]
            or not re.fullmatch("[0-9a-f]{64}", info[3])):
        raise StopError("cannot match the running container to " + name + ".service")
    return node, info[3]


def absent(name, role, identity):
    if service(name, role, False) != identity[0]:
        raise StopError("node identity changed")
    # Exit 1 means absent. A runtime failure such as 125 must stop the procedure.
    for ref in (name, identity[1]):
        call(PODMAN + ["exists", ref], expected=1)


def stop(name, role, identity):
    if running(name, role) != identity:
        raise StopError("container changed before stop")
    call(["systemctl", "--user", "stop", name + ".service"], timeout=120)
    absent(name, role, identity)
    print("Stopped and checked " + name + ".service", flush=True)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--name", required=True, help="the original clickduet name on this host")
    parser.add_argument("--apply", action="store_true", help="stop after draining traffic independently")
    args = parser.parse_args(argv)
    name = args.name
    if not re.fullmatch("[A-Za-z0-9][A-Za-z0-9_.-]{0,62}", name):
        parser.error("invalid clickduet name")
    if os.geteuid() == 0:
        parser.error("use the unprivileged account that owns the units")
    keeper = name + "-keeper"
    try:
        server_id = running(name, "server")
        keeper_id = running(keeper, "Keeper")
        if server_id[0] != keeper_id[0] or server_id[1] == keeper_id[1]:
            raise StopError("expected two containers on the same node")
        print("Node %s. Stop %s.service first, then %s.service." % (server_id[0], name, keeper), flush=True)
        if not args.apply:
            print("Preview only. No service was stopped.")
            return 0
        stop(name, "server", server_id)
        stop(keeper, "Keeper", keeper_id)
        absent(name, "server", server_id)
        return 0
    except (StopError, OSError, subprocess.TimeoutExpired, UnicodeError) as exc:
        print("Stop. Check both units, the journal and Podman before continuing. %s" % exc, file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
