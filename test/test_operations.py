"""Offline regression tests. No runtime or cluster is needed."""
import argparse
import io
import json
from pathlib import Path
import os
import runpy
import subprocess
import sys
import tempfile
import unittest
from unittest import mock


CLI = Path(__file__).resolve().parents[1] / "bin" / "clickduet"
tool = runpy.run_path(str(CLI))
write = tool["write_private"]


class PrivateFiles(unittest.TestCase):
    def test_replace_preserves_previous_reader_and_unrelated_files(self):
        # A reader that already opened the old file must see a complete old version.
        with tempfile.TemporaryDirectory() as d:
            file = Path(d, "secret")
            other = Path(d, "other")
            other.write_text("unrelated")
            for suffix in (".tmp", ".new"):
                Path(str(file) + suffix).symlink_to(other)
            file.write_text("old")
            with file.open() as reader:
                write(str(file), "new")
                self.assertEqual(reader.read(), "old")
            self.assertEqual(other.read_text(), "unrelated")
            self.assertEqual(file.read_text(), "new")
            self.assertEqual(file.stat().st_mode & 0o777, 0o600)

    def test_failed_write_keeps_last_good_file_and_removes_scratch(self):
        with tempfile.TemporaryDirectory() as d:
            file = Path(d, "state.json")
            file.write_text("last good")
            with self.assertRaises(UnicodeError):
                write(str(file), "invalid: \ud800")
            self.assertEqual(file.read_text(), "last good")
            self.assertEqual(list(Path(d).iterdir()), [file])

    def test_existing_symlink_does_not_redirect_a_private_write(self):
        with tempfile.TemporaryDirectory() as d:
            other = Path(d, "other")
            other.write_text("unrelated")
            dest = Path(d, "secret")
            dest.symlink_to(other)
            write(str(dest), "new")
            self.assertFalse(dest.is_symlink())
            self.assertEqual(other.read_text(), "unrelated")


class CheckOutput(unittest.TestCase):
    def probe(self, *options):
        with tempfile.TemporaryDirectory() as d:
            # No real runtime can be contacted. A broken config/runtime must be
            # representable to an alert rule without copying stderr to a label.
            cmd = [sys.executable, str(CLI), "check"] + ["--conf", d] + list(options)
            return subprocess.run(cmd, env={"PATH": d}, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                  universal_newlines=True, timeout=10)

    def test_missing_dependency_is_reported_as_degraded(self):
        p = self.probe("--json")
        self.assertEqual(p.returncode, 1, p.stderr)
        result = json.loads(p.stdout)
        self.assertIs(result["healthy"], False)
        self.assertEqual(result["schema"], 1)
        self.assertEqual(result["tool"], "clickduet")
        self.assertTrue(result["reasons"])
        self.assertFalse(any(result["nodes"].values()))
        self.assertEqual(p.stderr, "")

    def test_failure_emits_scrapable_zero(self):
        p = self.probe("--prometheus")
        self.assertEqual(p.returncode, 1, p.stderr)
        self.assertIn('duet_healthy{tool="clickduet"} 0', p.stdout.splitlines())
        for family in ("duet_healthy", "duet_node_up", "duet_fault"):
            self.assertIn("# TYPE %s gauge" % family, p.stdout.splitlines())
            self.assertIn("# HELP %s " % family, p.stdout)
        self.assertEqual(p.stderr, "")

    def test_refuses_invalid_limits_and_ambiguous_formats(self):
        for options in (("--json", "--prometheus"), ("--max-lag-seconds", "-1"), ("--timeout", "0")):
            self.assertEqual(self.probe(*options).returncode, 2)


class OperatorLock(unittest.TestCase):
    def test_busy_node_refuses_mutations_but_still_reports_health(self):
        with tempfile.TemporaryDirectory() as home:
            env = {"HOME": home, "PATH": home}
            options = ["--name", "test"]  # no container runtime on PATH
            with mock.patch.dict(os.environ, env):
                with tool["operation_lock"]("test"):
                    p = subprocess.run([sys.executable, str(CLI), "down"] + options, env=env,
                                       stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=5)
                    self.assertEqual(p.returncode, 1, p.stderr)
                    self.assertIn(b"busy", p.stderr)
                    p = subprocess.run([sys.executable, str(CLI), "check", "--json"] + options, env=env,
                                       stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=5)
                    self.assertIs(json.loads(p.stdout)["healthy"], False)
                    with tool["operation_lock"]("another-node"):
                        pass
                with tool["operation_lock"]("test"):
                    pass


class StatusSafety(unittest.TestCase):
    def setUp(self):
        self.local = dict(node=1, role="lead", epoch=3)
        self.peer = dict(node=2, role="follow", epoch=3)
        self.members = {1: "participant", 2: "learner"}
        self.live = self.local.copy()
        self.failures = 0
        self.peer_reads = 0
        self.canary = mock.Mock(return_value=(1, None))
        self.output = []

    @staticmethod
    def macros(state):
        return [["duet_" + key, str(value)] for key, value in state.items()]

    def status(self):
        def sql(st, query, *args, **kwargs):
            if "version()" in query:
                return [["26.8"]]
            if "system.macros" in query:
                return self.macros(self.live)
            return [["2", "0", "0", "0", "2", "0"]]

        def peer_sql(st, query, *args, **kwargs):
            if "system.macros" in query:
                self.peer_reads += 1
                if self.peer_reads <= self.failures:
                    raise tool["SqlError"]("peer", "connection lost")
                return self.macros(self.peer)
            return sql(st, query)

        cmd = tool["cmd_status"]
        with mock.patch.dict(cmd.__globals__, load_state=lambda args: self.local, server_ready=lambda st: True,
                             sql=sql, peer_sql=peer_sql, keeper_members=lambda st: self.members,
                             flw_map=lambda st, cmd: {"zk_synced_non_voting_followers": "1"},
                             stuck_fetches=lambda st: 0, canary=self.canary, say=self.output.append), \
             mock.patch("time.sleep"):
            return cmd(argparse.Namespace(timeout=2))

    def test_rechecks_transient_failure_then_reports_two_leads_without_writing(self):
        self.failures = 1
        self.peer.update(role="lead", epoch=4)
        self.assertEqual(self.status(), 1)
        self.assertIn("BOTH NODES SAY LEAD", " ".join(self.output))
        self.assertEqual(self.peer_reads, 2)
        self.canary.assert_not_called()

    def test_even_a_confirmed_split_never_runs_the_write_probe(self):
        self.peer.update(role="lead", epoch=4)
        self.assertEqual(self.status(), 1)
        self.canary.assert_not_called()

    def test_local_role_drift_or_peer_identity_reuse_never_sends_a_canary(self):
        for target, key in ((self.live, "role"), (self.peer, "node"), (self.peer, "epoch")):
            old = target[key]
            target[key] = {"role": "follow", "node": 1, "epoch": 9}[key]
            with self.subTest(key=key):
                self.assertEqual(self.status(), 1)
                self.canary.assert_not_called()
            target[key] = old

    def test_membership_needs_the_expected_learner(self):
        self.members = {1: "participant", 9: "learner"}
        self.assertEqual(self.status(), 1)
        self.canary.assert_not_called()

    def test_retries_are_bounded(self):
        self.failures = 10
        self.assertEqual(self.status(), 1)
        self.assertEqual(self.peer_reads, 3)
        self.assertIn("UNREACHABLE", " ".join(self.output))
        self.canary.assert_not_called()

    def test_healthy_pair_still_runs_one_canary(self):
        self.assertEqual(self.status(), 0)
        self.assertEqual(self.peer_reads, 1)
        self.canary.assert_called_once_with(self.local, 2)


class Recovery(unittest.TestCase):
    def test_guard_must_reach_a_local_server_on_the_lead(self):
        guard = tool["cmd_guard"]
        st = {"name": "test", "node": 1, "role": "lead", "epoch": 4}
        with mock.patch.dict(guard.__globals__, load_state=lambda args: st, server_ready=lambda st: False,
                             peer_facts=mock.Mock(side_effect=AssertionError), say=mock.Mock()):
            self.assertEqual(guard(argparse.Namespace(wait_server=0, strict_boot=False)), 1)

    def test_strict_guard_refuses_an_unreachable_peer_but_the_follow_can_boot(self):
        guard = tool["cmd_guard"]
        st = {"name": "test", "node": 1, "role": "lead", "epoch": 4}
        args = argparse.Namespace(wait_server=0, strict_boot=True)
        with mock.patch.dict(guard.__globals__, load_state=lambda args: st, server_ready=lambda st: True,
                             peer_facts=mock.Mock(return_value=(None, "timeout")), say=mock.Mock()):
            self.assertEqual(guard(args), 1)
            self.assertEqual(guard(argparse.Namespace(wait_server=0, strict_boot=False)), 1)
            st["role"] = "follow"
            self.assertEqual(guard(args), 0)

    def test_guard_rejects_unexpected_peer_ids_roles_or_newer_epochs(self):
        guard = tool["cmd_guard"]
        st = {"name": "test", "node": 1, "role": "lead", "epoch": 4}
        args = argparse.Namespace(wait_server=0, strict_boot=False)
        for changes in ({"node": 1}, {"node": 3}, {"role": "invalid"}, {"epoch": 5}, {"role": "lead", "epoch": 3}):
            peer = dict({"node": 2, "role": "follow", "epoch": 4}, **changes)
            with mock.patch.dict(guard.__globals__, load_state=lambda args: st, server_ready=lambda st: True,
                                 peer_facts=mock.Mock(return_value=(peer, None)), say=mock.Mock()):
                self.assertEqual(guard(args), 1, peer)

    def test_a_missing_or_malformed_identity_cannot_be_overridden(self):
        st = dict(name="test", node=1, role="lead", epoch=3)
        refuse = tool["lead_boot_refusal"]
        for reason in ("authentication failed", "peer answered without macros", None):
            self.assertIsNotNone(refuse(st, None, reason, False))
        self.assertIsNone(refuse(st, None, "no connection: all connection tries failed", False))

    def test_quadlet_defaults_to_strict_boot_and_waits_for_the_server(self):
        with tempfile.TemporaryDirectory() as d:
            secret = Path(d, "secret")
            secret.write_text("example-secret-for-testing")
            p = subprocess.run([sys.executable, str(CLI), "quadlet", "--dry-run", "--name", "check",
                                "--role", "lead", "--node-id", "1", "--advertise", "192.0.2.10",
                                "--peer", "192.0.2.11", "--runtime", "podman",
                                "--conf", str(Path(d, "conf with spaces")), "--secret-file", str(secret)],
                               stdout=subprocess.PIPE, stderr=subprocess.PIPE, universal_newlines=True)
            self.assertEqual(p.returncode, 0, p.stderr)
            pre = next(line for line in p.stdout.splitlines() if line.startswith("ExecStartPre="))
            self.assertIn("--strict-boot", pre)
            self.assertIn("--wait-server", pre)
            self.assertEqual(p.stdout.count("PodmanArgs=--entrypoint=/usr/bin/clickhouse"), 2)
            self.assertIn("PodmanArgs=--stop-timeout=60", p.stdout)
            self.assertIn("PodmanArgs=--stop-timeout=30", p.stdout)
            keeper = p.stdout.split("ContainerName=check-keeper", 1)[-1]
            self.assertIn("Restart=no", keeper)
            self.assertNotIn("Restart=always", keeper)
            self.assertNotIn("Entrypoint=", p.stdout)
            self.assertNotIn("example-secret", p.stdout + p.stderr)
            self.assertIn("PodmanArgs=--add-host=n1.clickduet.invalid:127.0.0.1", p.stdout)

    def test_mounted_volume_is_never_forced_out_from_under_another_user(self):
        st = {"runtime": "podman", "keeper_data": "shared-store"}
        def runtime(cmd, timeout):
            # Podman can remove dependent containers on a forced volume rm.
            if cmd[:3] == ["podman", "volume", "rm"]:
                return (0, "", "") if "-f" in cmd else (2, "", "volume is being used")
            raise AssertionError(cmd)
        with mock.patch.dict(tool["empty_store"].__globals__, run=runtime):
            with self.assertRaises(SystemExit) as e:
                tool["empty_store"](st, "keeper_data")
            self.assertEqual(e.exception.code, 1)

    def test_guard_refuses_two_leads_even_at_equal_epoch(self):
        with tempfile.TemporaryDirectory() as d:
            st = {"name": "test", "node": 1, "role": "lead", "epoch": 4}
            Path(d, "state.json").write_text(json.dumps(st))
            args = argparse.Namespace(name="test", conf=d)
            def peer(st, looks):
                return {"role": "lead", "epoch": 4, "node": 2}, None
            with mock.patch.dict(tool["cmd_guard"].__globals__, peer_facts=peer, server_ready=lambda st: True):
                self.assertEqual(tool["cmd_guard"](args), 1)

    def test_rejoin_never_rewinds_a_newer_follow_to_an_older_lead(self):
        with tempfile.TemporaryDirectory() as d:
            st = {"name": "test", "node": 1, "role": "follow", "epoch": 4, "runtime": "docker"}
            Path(d, "state.json").write_text(json.dumps(st))
            args = argparse.Namespace(name="test", conf=d, wipe=True, yes=True, new_volume=None, accept_data_loss=False)
            def peer(st):
                return {"role": "lead", "epoch": 3, "node": 2}, None
            def unexpected(*a, **kw):
                self.fail("made a request to start the wipe before checking both epochs")
            with mock.patch.dict(tool["cmd_rejoin"].__globals__, peer_facts=peer, server_ready=lambda st: True,
                                 container_state=lambda st, name: ("running", 0), peer_sql=unexpected, run=unexpected):
                with self.assertRaises(SystemExit) as e:
                    tool["cmd_rejoin"](args)
                self.assertEqual(e.exception.code, 1)


class PublishedHosts(unittest.TestCase):
    def preview(self, directory, action, *extra):
        secret = Path(directory, "secret")
        secret.write_text("x" * 32)
        return subprocess.run([sys.executable, str(CLI), action, "--dry-run", "--conf", directory,
                               "--runtime", "podman", "--role", "lead", "--node-id", "1",
                               "--advertise", "one", "--peer", "two", "--secret-file", str(secret)] + list(extra),
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE, universal_newlines=True, timeout=10)

    def test_local_defaults_for_clickhouse_and_both_keeper_ports(self):
        with tempfile.TemporaryDirectory() as d:
            for action, flag in (("up", "-p "), ("quadlet", "PublishPort=")):
                out = self.preview(d, action)
                self.assertEqual(out.returncode, 0, out.stderr)
                for port in (9000, 8123, 9009, 9181, 9234):
                    self.assertIn(flag + "127.0.0.1:%d:%d" % (port, port), out.stdout)
                    self.assertNotIn(flag + str(port) + ":", out.stdout)
                out = self.preview(d, action, "--raft-bind", "192.0.2.11", "--publish", "192.0.2.11:9000:9000")
                self.assertEqual(out.returncode, 0, out.stderr)
                self.assertIn(flag + "192.0.2.11:9000:9000", out.stdout)
                self.assertIn(flag + "192.0.2.11:9234:9234", out.stdout)
                self.assertNotIn("8123:", out.stdout)

    def test_existing_ports_are_never_silently_replaced_or_ignored(self):
        with tempfile.TemporaryDirectory() as d:
            st = {"name": "clickduet", "role": "lead", "node": 1, "epoch": 1, "networks": [],
                  "publish": ["9000:9000"], "raft_bind": "", "runtime": "podman"}
            state = Path(d, "state.json")
            state.write_text(json.dumps(st))
            for action in ("up", "quadlet"):
                for flag in ("--publish=192.0.2.11:9000:9000", "--raft-bind=192.0.2.11"):
                    result = self.preview(d, action, flag)
                    self.assertNotEqual(result.returncode, 0)
                    self.assertIn("saved port", result.stderr)
                    self.assertEqual(result.stdout, "")
            st["keeper_run_args"] = ["--restart=always"]
            state.write_text(json.dumps(st))
            result = self.preview(d, "up")
            self.assertIn("managed", result.stderr)
            self.assertEqual(json.loads(state.read_text()), st)

    def test_runtime_arguments_cannot_replace_managed_settings(self):
        with tempfile.TemporaryDirectory() as d:
            for action in ("up", "quadlet"):
                for option in ("--keeper-run-arg=--restart=always", "--run-arg=--rm",
                               "--server-run-arg=--user=1001 --restart unless-stopped",
                               "--run-arg=--replace", "--run-arg=-p1234:8123", "--run-arg=--name=other",
                               "--run-arg=--health-on-failure=restart", "--run-arg=--network=host"):
                    with self.subTest(action=action, option=option):
                        p = self.preview(d, action, option)
                        self.assertNotEqual(p.returncode, 0)
                        self.assertIn("managed", p.stderr)
                        self.assertEqual(p.stdout, "")
                self.assertEqual(self.preview(d, action, "--run-arg=--user=1001:1001 --memory=1g").returncode, 0)
            self.assertFalse(Path(d, "state.json").exists())

    def test_quadlet_keeps_per_container_network_options(self):
        with tempfile.TemporaryDirectory() as d:
            secret = Path(d, "secret")
            secret.write_text("x" * 32)
            cmd = [sys.executable, str(CLI), "quadlet", "--dry-run", "--conf", d,
                   "--role", "lead", "--node-id", "1", "--secret-file", str(secret),
                   "--advertise", "a", "--peer", "b", "--run-arg=--add-host=b:192.0.2.12",
                   "--server-run-arg=--network=link:ip=192.0.2.21",
                   "--keeper-run-arg=--network=link:ip=192.0.2.31"]
            text = subprocess.check_output(cmd, universal_newlines=True)
            _, server, keeper = text.split("[Container]")
            for unit in (server, keeper):
                self.assertIn("PodmanArgs=--add-host=b:192.0.2.12", unit)
            self.assertIn("PodmanArgs=--network=link:ip=192.0.2.21", server)
            self.assertNotIn("192.0.2.31", server)
            self.assertIn("PodmanArgs=--network=link:ip=192.0.2.31", keeper)
            self.assertNotIn("192.0.2.21", keeper)

    def test_cluster_ddl_uses_the_same_ids_even_behind_published_ports(self):
        # Host addresses are not assigned to the container's interfaces.
        import xml.etree.ElementTree as ET
        hosts = {"1": "192.0.2.11", "2": "192.0.2.12"}
        views = []
        for node in (1, 2):
            st = dict(name="test", hosts=hosts, node=node, role="lead" if node == 1 else "follow", epoch=1,
                      image="test-image", runtime="docker", networks=["lan"], publish=[], data="data",
                      conf="/tmp/test")
            root = ET.fromstring(tool["server_xml"](st, "test"))
            names = [h.text for h in root.findall("./remote_servers/duet/shard/replica/host")]
            self.assertEqual(len(set(names)), 2)
            self.assertEqual(root.findtext("./distributed_ddl/host_name"), names[node - 1])
            self.assertEqual(root.findtext("./interserver_http_host"), hosts[str(node)])
            cmd = tool["server_cmd"](st)
            self.assertIn("--add-host=%s:127.0.0.1" % names[node - 1], cmd)
            self.assertIn("--add-host=%s:%s" % (names[2 - node], hosts[str(3 - node)]), cmd)
            views.append(names)
        self.assertEqual(views[0], views[1])

    def test_quadlet_uses_the_same_local_alias_as_the_container(self):
        with tempfile.TemporaryDirectory() as d:
            secret = Path(d, "secret")
            secret.write_text("x" * 32)
            common = ["--dry-run", "--conf", d, "--role", "lead", "--node-id", "1", "--secret-file", str(secret),
                      "--advertise", "192.0.2.11", "--peer", "192.0.2.12"]
            def render(cmd):
                return subprocess.check_output([sys.executable, str(CLI), cmd] + common, universal_newlines=True)
            for action in ("up", "quadlet"):
                text = render(action)
                # The image declares VOLUME /var/lib/clickhouse. All persistent
                # paths are under /duet, even during Keeper recovery.
                self.assertEqual(text.count("--tmpfs=/var/lib/clickhouse:ro"), 2)
            options = [word for word in render("up").split() if word.startswith("--add-host=")]
            self.assertEqual(len(options), 2)
            for option in options:
                self.assertIn(option, render("quadlet"))


class FreshNetwork(unittest.TestCase):
    def attempt(self, results, runtime="podman", saved=False):
        up = tool["cmd_up"]
        with tempfile.TemporaryDirectory() as tmp:
            conf = Path(tmp, "conf")
            state = dict(name="trial", runtime=runtime, role="lead", conf=str(conf),
                         networks=list(results), epoch=1)
            args = argparse.Namespace(name="trial", conf=str(conf), role="lead", image=None,
                                      alone=False, peer_fenced=None, inspect_follow=False,
                                      dry_run=False, start_timeout=10, set_image=False)
            inspections = []
            def run(cmd, timeout):
                self.assertEqual(cmd[:3], [runtime, "network", "inspect"])
                if "--format" in cmd:
                    self.assertEqual(cmd[3:5], ["--format", "{{.DNSEnabled}}"])
                    inspections.append(cmd[-1])
                    return results[cmd[-1]]
                return 0, "[]", ""

            log = io.StringIO()
            start = mock.Mock(side_effect=SystemExit(77))
            configs = mock.Mock()
            with mock.patch.dict(up.__globals__, run=run, load_state=lambda *a, **kw: state if saved else None,
                                 cpu_check=mock.Mock(), new_state=lambda args: (state, "private-sample"),
                                 unfinished_promotion=lambda st: False,
                                 start_server=start, write_configs=configs), mock.patch("sys.stderr", log):
                with self.assertRaises(SystemExit) as stop:
                    up(args)
            self.assertNotIn("private-sample", log.getvalue())
            if stop.exception.code == 77:
                configs.assert_called_once()
                start.assert_called_once()
                if not saved:
                    self.assertEqual((conf / "secret").read_text(), "private-sample\n")
            else:
                self.assertEqual(stop.exception.code, 1)
                self.assertFalse(conf.exists())
                configs.assert_not_called()
                start.assert_not_called()
                self.assertIn("DNS", log.getvalue())
                self.assertIn("trial-keeper", log.getvalue())
                self.assertIn("trial-net", log.getvalue())
            return stop.exception.code, inspections

    def test_no_config_or_containers_without_a_positive_dns_answer(self):
        for rc, value in [(0, "false"), (0, ""), (0, "true\nfalse"), (1, "true"), (124, "")]:
            with self.subTest(rc=rc, value=value):
                self.assertEqual(self.attempt({"trial-net": (rc, value, "private-sample")}),
                                 (1, ["trial-net"]))

    def test_one_shared_dns_network_is_enough(self):
        results = {"transit": (0, "false\n", ""), "trial-net": (0, "true\n", "")}
        self.assertEqual(self.attempt(results), (77, ["transit", "trial-net"]))

    def test_podman_dns_flag_is_not_required_for_docker_or_recovery(self):
        networks = {"trial-net": (0, "false", "")}
        self.assertEqual(self.attempt(networks, runtime="docker"), (77, []))
        self.assertEqual(self.attempt(networks, saved=True), (77, []))


class FirstStart(unittest.TestCase):
    def test_unreachable_lead_preserves_every_unrelated_file_in_the_config_directory(self):
        up = tool["cmd_up"]
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp, "conf")
            folder.mkdir()
            unrelated = folder / "keep"
            unrelated.write_text("user notes")
            st = dict(name="check", node=2, epoch=1, role="follow", conf=str(folder))
            args = argparse.Namespace(name="check", dry_run=False, start_timeout=3, conf=str(folder),
                                      alone=False, peer_fenced=None, inspect_follow=False)
            with mock.patch.dict(up.__globals__, new_state=lambda args: (st, "example"),
                                 write_configs=mock.Mock(), cpu_check=mock.Mock(), ensure_network=mock.Mock(),
                                 start_server=mock.Mock(), peer_facts=mock.Mock(return_value=(None, "timeout")),
                                 remove=mock.Mock(), die=mock.Mock(side_effect=SystemExit(1))):
                with self.assertRaises(SystemExit):
                    up(args)
            self.assertTrue(unrelated.exists(), "failed startup removed unrelated files")
            self.assertEqual(unrelated.read_text(), "user notes")


class SavedImage(unittest.TestCase):
    """An existing container keeps its image, so `up` must not accept another one and report success."""

    def up(self, image, set_image, containers="", listed=0):
        cmd = tool["cmd_up"]
        st = dict(name="site", node=1, epoch=1, role="lead", conf="/none", runtime="docker", image="old:1")
        args = argparse.Namespace(name="site", conf="/none", role=None, image=image, set_image=set_image, alone=False,
                                  peer_fenced=None, inspect_follow=False, dry_run=False, start_timeout=3)
        with mock.patch.dict(cmd.__globals__, load_state=lambda *a, **kw: st, write_configs=mock.Mock(),
                             run=lambda *a, **kw: (listed, containers, ""), unfinished_promotion=lambda st: False,
                             ensure_network=mock.Mock(), start_server=mock.Mock(side_effect=SystemExit(77))), \
                mock.patch("sys.stderr", io.StringIO()) as err, self.assertRaises(SystemExit) as stop:
            cmd(args)
        return stop.exception.code, st["image"], err.getvalue()

    def test_another_image_is_refused_without_set_image(self):
        code, image, err = self.up("new:2", False)
        self.assertEqual((code, image), (1, "old:1"))
        self.assertIn("up --image new:2 --set-image", err)
        for same in (None, "old:1"):
            self.assertEqual(self.up(same, False)[:2], (77, "old:1"))

    def test_set_image_needs_absent_containers(self):
        for left in ("site\n", "site-keeper\n"):
            code, image, err = self.up("new:2", True, left)
            self.assertEqual((code, image), (1, "old:1"))
            self.assertIn("clickduet down", err)
        self.assertEqual(self.up("new:2", True, "another\n")[:2], (77, "new:2"))
        code, image, err = self.up("new:2", True, listed=1)
        self.assertEqual((code, image), (1, "old:1"))
        self.assertIn("cannot list the containers", err)

    def test_set_image_without_an_image_is_refused(self):
        with mock.patch.dict("os.environ", CLICKDUET_IMAGE="new:2"):
            code, image, err = self.up(None, True)
        self.assertEqual((code, image), (1, "old:1"))
        self.assertIn("--set-image needs --image", err)

    def test_version_accepts_a_short_name_and_reports_another_image(self):
        cmd, said = tool["cmd_version"], mock.Mock()
        for made_from, saved, differs in (("docker.io/ch/server:1", "ch/server:1", False), ("ch/server:1", "ch/server:1", False),
                                          ("docker.io/ch/server:1", "ch/server:2", True)):
            said.reset_mock()
            with mock.patch.dict(cmd.__globals__, load_state=lambda *a, **kw: dict(name="site", runtime="podman", image=saved),
                                 run=lambda *a, **kw: (0, made_from + "\n", ""), image_facts=lambda *a: None,
                                 server_ready=lambda st: False, say=said):
                cmd(argparse.Namespace(runtime="podman", image=None))
            self.assertEqual("was made from" in str(said.call_args_list), differs)


class Shutdown(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.args = argparse.Namespace(runtime="docker", name="sample", conf=directory.name, data="sample-data")
        Path(directory.name, "state.json").write_text(json.dumps(
            dict(name="sample", runtime="docker", data="sample-data", initialised=True)))
        self.changes = []
        self.running = True
        self.missing = False
        self.failure = ""
        self.removed = set()

    def runtime(self, cmd, **opts):
        action = cmd[1]
        rc, data = 0, b""
        if self.failure == "runtime":
            return subprocess.CompletedProcess(cmd, 1, b"", b"unavailable")
        if action == "container" and cmd[2] == "ls":
            return subprocess.CompletedProcess(cmd, 0, b"", b"")
        if action == "container" and cmd[2] == "inspect":
            name = cmd[-1]
            names = {'sample': ['/etc/clickduet', '/duet/data'], 'sample-keeper': ['/etc/clickduet-keeper', '/duet/keeper']}
            ids = {n: ("%064x" % (i + 1)) for i, n in enumerate(names)}
            name = next((n for n, cid in ids.items() if name == cid), name)
            if self.missing or name in self.removed:
                return subprocess.CompletedProcess(cmd, 1, b"", b"missing")
            mounts = [] if self.failure == "other" else [dict(Destination=p) for p in names[name]]
            data = json.dumps([dict(Id=ids[name], Name="/" + name, Mounts=mounts,
                                   State=dict(Status="running" if self.running else "exited"))]).encode()
        else:
            self.changes.append(cmd[1:])
            rc = int(action == self.failure)
            if action == "stop" and not rc and self.failure != "still running":
                self.running = False
            if action == "rm" and not rc:
                self.removed.add(cmd[-1])
        return subprocess.CompletedProcess(cmd, rc, data, b"error")

    def down(self):
        with mock.patch.object(subprocess, "run", side_effect=self.runtime), \
             mock.patch("shutil.which", return_value="docker"), mock.patch("builtins.print"):
            return tool["cmd_down"](self.args)

    def test_runtime_or_stop_failure_never_reports_success_or_forces_removal(self):
        for failure in ("runtime", "other", "stop", "still running", "rm"):
            with self.subTest(failure=failure):
                self.failure, self.running, self.changes = failure, True, []
                with self.assertRaises(SystemExit) as e:
                    self.down()
                self.assertEqual(e.exception.code, 1)
                if failure in ("runtime", "other"):
                    self.assertEqual(self.changes, [])
                if failure != "rm":
                    self.assertFalse(any(cmd[0] == "rm" for cmd in self.changes))
                for cmd in self.changes:
                    self.assertNotIn("-f", cmd)

    def test_only_a_confirmed_stopped_container_is_removed_by_id(self):
        self.assertEqual(self.down(), 0)
        self.assertTrue(any(cmd[0] == "rm" for cmd in self.changes))
        for cmd in self.changes:
            self.assertRegex(cmd[-1], "^[0-9a-f]{64}$")
            self.assertNotIn("-f", cmd)

    def test_an_already_absent_container_does_not_require_a_stop(self):
        self.missing = True
        self.assertEqual(self.down(), 0)
        self.assertEqual(self.changes, [])

    def test_rejects_path_components_in_node_names_before_opening_state(self):
        with tempfile.TemporaryDirectory() as home:
            cmd = [sys.executable, str(CLI), "down", "--name", "../elsewhere"]
            p = subprocess.run(cmd, env={"PATH": "", "HOME": home}, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
            self.assertEqual(p.returncode, 2)
            self.assertIn(b"--name", p.stderr)



class ClientOptions(unittest.TestCase):
    def test_client_options_reach_clickhouse_client_in_order(self):
        for argv, name, rest in (
            (["--query", "SELECT 1"], "clickduet", ["--query", "SELECT 1"]),
            (["--name", "b", "-q", "SELECT 1", "--format", "JSON"], "b", ["-q", "SELECT 1", "--format", "JSON"]),
            (["--multiquery"], "clickduet", ["--multiquery"]),
            ([], "clickduet", []),
        ):
            seen = mock.Mock(return_value=0)
            with self.subTest(argv=argv), mock.patch("sys.argv", ["clickduet", "client"] + argv), \
                    mock.patch.dict(tool["main"].__globals__, cmd_client=seen):
                self.assertEqual(tool["main"](), 0)
                self.assertEqual((seen.call_args[0][0].name, seen.call_args[0][0].rest), (name, rest))

    def test_other_commands_still_refuse_unknown_options(self):
        with mock.patch("sys.argv", ["clickduet", "status", "--query", "x"]), \
                mock.patch("sys.stderr", new_callable=io.StringIO) as err, self.assertRaises(SystemExit) as exc:
            tool["main"]()
        self.assertEqual(exc.exception.code, 2)
        self.assertIn("unrecognized arguments: --query", err.getvalue())


class UnitSettings(unittest.TestCase):
    def test_multiline_quadlet_values_are_refused_before_opening_the_config_directory(self):
        with tempfile.TemporaryDirectory() as home:
            cmd = [sys.executable, "-B", str(CLI), "quadlet", "--out", "unit\nvalue"] + []
            p = subprocess.run(cmd, env={"HOME": home, "PATH": ""}, cwd=home, timeout=5,
                               stdout=subprocess.PIPE, stderr=subprocess.PIPE)
            self.assertEqual(p.returncode, 2)
            self.assertIn(b"line", p.stderr)
            self.assertFalse(list(Path(home).iterdir()))


if __name__ == "__main__":
    unittest.main()
