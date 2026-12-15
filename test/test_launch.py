"""Direct voting Keeper containers require a fresh approved start."""
import contextlib
import io
import json
from pathlib import Path
import runpy
import tempfile
import unittest
from unittest import mock


cli = runpy.run_path(str(Path(__file__).resolve().parents[1] / "bin" / "clickduet"))
cmd = cli["keeper_cmd"]
start_keeper = cli["start_keeper"]


class KeeperLaunch(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name).resolve() / "test pair"
        self.base.mkdir()
        self.st = dict(name="fixture", image="keeper", runtime="podman", keeper_port=9181,
                       raft_bind="none", keeper_data="kvol", networks=[], role="lead",
                       epoch=1, conf=str(self.base))
        ctx = contextlib.redirect_stderr(io.StringIO())
        ctx.__enter__()
        self.addCleanup(ctx.__exit__, None, None, None)

    def test_join_waits_for_an_initialized_local_replica_for_every_table(self):
        check = cli["local_tables_ready"]
        for row, ready in [
            (["3", "3", "0", "1"], True),
            (["3", "3", "1", "1"], False),
            (["3", "2", "0", "1"], False),
            (["0", "0", "0", "0"], False),
            (["1", "1", "0", "0"], False),
            (["?", "?", "0", "1"], False),
        ]:
            query = mock.Mock(return_value=[row])
            with self.subTest(row=row), mock.patch.dict(check.__globals__, sql=query):
                self.assertIs(check(self.st), ready)
                self.assertIn("is_readonly", query.call_args[0][1])
                self.assertIn("is_session_expired", query.call_args[0][1])

    def backup(self, store, path, copied=True):
        seen = []
        source, helper = "a" * 64, "b" * 64

        def runtime(argv, **_):
            seen.append(argv)
            if "container" in argv and "inspect" in argv:
                self.assertEqual(argv[-1], source)
                return 0, source + "|exited|" + json.dumps(store), ""
            if "volume" in argv and "inspect" in argv:
                return 0, "kvol", ""
            if argv[1] == "create":
                self.assertIn("kvol:/duet/keeper:ro", argv)
                self.assertIn("none", argv)
                return 0, helper + "\n", ""
            if argv[1] == "cp":
                self.assertEqual(argv[2], helper + ":/duet/keeper/.")
                if copied:
                    log = Path(argv[3]) / "log"
                    log.mkdir()
                    (log / "changelog.bin").write_bytes(b"keeper state")
                return 0, "", ""
            if argv[1] == "rm":
                self.assertEqual(argv[-1], helper)
                return 0, "", ""
            self.fail("unexpected runtime call: %r" % argv)

        with mock.patch.dict(cmd.__globals__, run=runtime):
            try:
                path.append(cli["backup_keeper"](self.st, "trial", source_id=source))
            finally:
                if any(a[1] == "create" for a in seen):
                    self.assertEqual(seen[-1][-1], helper)

    def test_inspect_stopped_store_then_copy_from_a_read_only_helper(self):
        row = {"Type": "volume", "Destination": "/duet/keeper", "Name": "kvol"}
        dest = []
        self.backup([row], dest)
        self.assertEqual((Path(dest[0]) / "log/changelog.bin").read_bytes(), b"keeper state")
        with self.assertRaises(SystemExit):
            self.backup([row], [], copied=False)
        for mounts in ([], [dict(row, Name="other")], [row, row], [dict(row, Type="bind")]):
            with self.subTest(mounts=mounts), self.assertRaises(SystemExit):
                self.backup(mounts, [])

    def path(self, recover=False):
        args = cmd(self.st, recover=recover)
        value = args[args.index("--mount") + 1]
        self.assertIn("type=bind,", value)
        self.assertIn(",ro", value)
        return Path(value.split("src=", 1)[1].split(",")[0])

    def test_preview_creates_nothing_and_recovery_uses_a_different_source(self):
        self.assertNotEqual(self.path(), self.path(recover=True))
        self.assertEqual(list(self.base.iterdir()), [])
        self.st["role"] = "follow"
        self.assertNotIn("--mount", cmd(self.st))

    def test_source_exists_only_during_launch_even_on_failure(self):
        for recover in (False, True):
            for exc in (None, SystemExit, KeyboardInterrupt):
                with self.subTest(recover=recover, exc=exc):
                    path = self.path(recover)

                    def launch(args, _what):
                        self.assertEqual(args, cmd(self.st, recover=recover))
                        self.assertTrue(path.is_dir())
                        self.assertEqual(path.stat().st_mode & 0o777, 0o700)
                        self.assertEqual(list(path.iterdir()), [])
                        if exc:
                            raise exc()

                    with mock.patch.dict(cmd.__globals__, start=launch):
                        if exc:
                            with self.assertRaises(exc):
                                cli["launch_keeper"](self.st, recover)
                        else:
                            cli["launch_keeper"](self.st, recover)
                    self.assertFalse(path.exists())

    def test_leftovers_and_aliases_are_preserved_and_block_startup(self):
        path = self.path()
        for kind in ("directory", "symlink"):
            if kind == "directory":
                path.mkdir()
            else:
                path.symlink_to(self.base)
            start = mock.Mock()
            with mock.patch.dict(cmd.__globals__, start=start), self.assertRaises(SystemExit):
                cli["launch_keeper"](self.st)
            start.assert_not_called()
            self.assertTrue(path.exists())
            if path.is_symlink():
                path.unlink()
            else:
                path.rmdir()

    def test_delimiters_in_mount_paths_are_rejected(self):
        for char in (",", '"', "\n", "\r"):
            with self.assertRaises(SystemExit):
                cmd(dict(self.st, conf=str(self.base) + char + "more"))

    def test_restart_is_bound_to_the_inspected_stopped_container(self):
        task = mock.Mock()
        path = self.path()
        cid = "c" * 64
        label = cli["launch_label"](self.st)
        marker = dict(Type="bind", Source=str(path), Destination="/run/clickduet-start", RW=False)
        good = cid + "|exited|" + label + "|false|[no]|"

        def runtime(argv, **_):
            if "inspect" in argv:
                return 0, good + json.dumps([marker]) + "\n", ""
            self.assertEqual(argv, ["podman", "start", cid])
            self.assertTrue(path.is_dir())
            task()
            return 0, "", ""

        with mock.patch.dict(cmd.__globals__, run=runtime, container_state=lambda *_: ("exited", 1)):
            start_keeper(self.st, need_leader=False)
        task.assert_called_once()
        self.assertFalse(path.exists())
        valid = good + json.dumps([marker])
        for bad in ("", cid + "|exited|" + label, valid.replace("exited", "running"), valid.replace(label, "legacy"),
                    valid.replace("false|", "true|"), valid.replace("[no]", "[always]"), valid + "\nother",
                    good + "[]", good + "[null]", good + json.dumps([marker, marker]),
                    good + json.dumps([dict(marker, Source="/other")]), good + json.dumps([dict(marker, RW=True)])):
            inspect = mock.Mock(return_value=(0, bad, ""))
            with mock.patch.dict(cmd.__globals__, run=inspect, container_state=lambda *_: ("exited", 1)):
                with self.assertRaises(SystemExit):
                    start_keeper(self.st, need_leader=False)
            self.assertNotIn("start", inspect.call_args[0][0])
            self.assertFalse(path.exists())


if __name__ == "__main__":
    unittest.main()
