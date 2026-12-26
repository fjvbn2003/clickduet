"""Recovery must require a fresh, state-bound decision by the operator."""

import argparse
import contextlib
import io
import os
import re
import runpy
import socket
import struct
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

CLI = Path(__file__).resolve().parents[1] / "bin" / "clickduet"
tool = runpy.run_path(str(CLI))


class PromotionConfirmation(unittest.TestCase):
    def setUp(self):
        home = tempfile.TemporaryDirectory()
        self.addCleanup(home.cleanup)
        self.root = Path(home.name)
        env = mock.patch.dict(os.environ, HOME=home.name)
        env.start()
        self.addCleanup(env.stop)
        self.view = {"name": "node-b", "peer": "node-a", "position": 42, "mode": "standard"}
        self.request = dict(
            name="node-b", plan=True, confirm=None, peer_fenced=None, accept_data_loss=False
        )

    def gate(self, args, state=None, now=10_000):
        gate = tool["promotion_gate"]
        with mock.patch.dict(gate.__globals__, promotion_time=lambda: (now, now)):
            return gate(argparse.Namespace(**args), self.view if state is None else state)

    def plan(self, **changes):
        with contextlib.redirect_stdout(io.StringIO()) as out:
            self.assertFalse(self.gate(dict(self.request, **changes)))
        match = re.search(r"^Confirmation code: ([0-9a-f]{24})$", out.getvalue(), re.M)
        self.assertIsNotNone(match)
        return dict(
            self.request, plan=False, peer_fenced="INC-37", accept_data_loss=True, confirm=match[1]
        )

    def refuse(self, *args, **kw):
        with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as exc:
            self.gate(*args, **kw)
        self.assertEqual(exc.exception.code, 1)

    def test_cli_removes_the_live_peer_override(self):
        result = subprocess.run(
            [sys.executable, str(CLI), "promote", "--help"], capture_output=True, text=True, check=True
        )
        self.assertNotIn("--force", result.stdout)
        for flag in ("--plan", "--confirm", "--peer-fenced", "--accept-data-loss"):
            self.assertIn(flag, result.stdout)

    def test_manual_examples_keep_planning_and_confirmation_separate(self):
        # Inspect examples as text. Never run contributor-supplied commands.
        root = CLI.parents[1]
        for path in ("README.md", "README.ko.md", "docs/recovery.md",
                     "docs/recovery.ko.md", "examples/README.md"):
            with self.subTest(path=path):
                text = (root / path).read_text(encoding="utf-8")
                blocks = re.findall(r"^```sh\n(.*?)^```$", text, re.MULTILINE | re.DOTALL)
                approvals = [b for b in blocks if ' --confirm "$CODE"' in b]
                self.assertTrue(approvals)
                for block in approvals:
                    self.assertNotIn("--plan", block)
                    self.assertIn("test -t 0", block)
                    self.assertIn("IFS= read -r CODE || exit 1", block)
                    self.assertIn("IFS= read -r RECORD || exit 1", block)
                    self.assertIn('--peer-fenced "$RECORD" --accept-data-loss', block)

    def test_no_plan_is_never_confirmation(self):
        self.refuse(dict(self.request, plan=False, accept_data_loss=True))
        self.refuse(
            dict(self.request, plan=False, accept_data_loss=True, peer_fenced="INC-37", confirm="0" * 24)
        )
        for change in (dict(accept_data_loss=True), dict(peer_fenced="INC-37"), dict(confirm="a" * 24)):
            self.refuse(dict(self.request, **change))
        self.assertFalse(list(self.root.rglob("*.json")))

    def test_confirm_requires_a_separate_fencing_record_and_loss_acceptance(self):
        apply = self.plan()
        self.refuse(dict(apply, accept_data_loss=False))
        for value in (None, "", "yes", "true", "INC 37", "INC-37\n", "a" * 129):
            self.refuse(dict(apply, peer_fenced=value))
        for value in (None, "", "bad", "한글", apply["confirm"][:-1]):
            self.refuse(dict(apply, confirm=value))
        self.assertTrue(self.gate(apply))

    def test_consumed_exactly_once(self):
        apply = self.plan()
        self.assertTrue(self.gate(apply))
        self.assertEqual(list(self.root.rglob("*.json")), [])
        self.refuse(apply)

    def test_second_preview_supersedes_the_first(self):
        first, second = self.plan(), self.plan()
        self.assertNotEqual(first["confirm"], second["confirm"])
        self.refuse(first)
        self.assertTrue(self.gate(second))

    def test_rejects_changed_peer_position_mode_name_and_wrong_target(self):
        for key in self.view:
            self.refuse(self.plan(), state=dict(self.view, **{key: "changed"}))
        self.refuse(dict(self.plan(), name="node-a"))

    def test_expires_after_five_minutes_or_a_clock_rollback(self):
        for now in (9_999, 10_300, 10_301):
            self.refuse(self.plan(), now=now)
        self.assertTrue(self.gate(self.plan(), now=10_299))

    def test_confirmation_compares_the_system_clock_across_separate_processes(self):
        clock = tool["promotion_time"].__globals__["time"]
        # Older Python on macOS counts monotonic() from process start.
        with mock.patch.object(clock, "monotonic", return_value=0.1):
            with mock.patch.object(clock, "clock_gettime_ns", return_value=9_123_999_000_000, create=True) as read:
                self.assertEqual(tool["promotion_time"]()[1], 9123)
                read.assert_called_once_with(clock.CLOCK_MONOTONIC)

    def test_legacy_clock_still_reads_absolute_monotonic_seconds(self):
        sample = tool["promotion_time"]
        old = argparse.Namespace(
            CLOCK_MONOTONIC=7,
            time=lambda: 42.6,
            clock_gettime=mock.Mock(return_value=9_123.75),
            monotonic=mock.Mock(side_effect=AssertionError("process-relative clock")),
        )
        with mock.patch.dict(sample.__globals__, time=old):
            self.assertEqual(sample(), (42, 9123))
        old.clock_gettime.assert_called_once_with(7)
        old.monotonic.assert_not_called()

    def test_clock_failure_refuses_before_publishing_or_consuming_a_confirmation(self):
        gate = tool["promotion_gate"]
        broken = [
            argparse.Namespace(time=lambda: 42),
            argparse.Namespace(CLOCK_MONOTONIC=1, time=lambda: 0, clock_gettime_ns=lambda c: 9),
            argparse.Namespace(CLOCK_MONOTONIC=1, time=lambda: 42, clock_gettime_ns=lambda c: -1),
            argparse.Namespace(CLOCK_MONOTONIC=1, time=lambda: 42),
            argparse.Namespace(CLOCK_MONOTONIC=1, time=lambda: 42,
                               clock_gettime=mock.Mock(return_value=float("inf"))),
            argparse.Namespace(CLOCK_MONOTONIC=1, time=lambda: 42,
                               clock_gettime_ns=mock.Mock(side_effect=OSError("clock failed")),
                               clock_gettime=mock.Mock(side_effect=AssertionError("unexpected fallback"))),
        ]
        apply = self.plan()
        (path,) = self.root.rglob("*.json")
        original = path.read_bytes()
        for clock in broken:
            for request in (self.request, apply):
                with self.subTest(clock=clock, preview=request["plan"]):
                    err = io.StringIO()
                    with mock.patch.dict(gate.__globals__, time=clock), contextlib.redirect_stderr(err):
                        with self.assertRaises(SystemExit) as exc:
                            gate(argparse.Namespace(**request), self.view)
                    self.assertEqual(exc.exception.code, 1)
                    self.assertIn("clock", err.getvalue().lower())
                    self.assertEqual(path.read_bytes(), original)

    def test_either_clock_can_expire_a_plan(self):
        gate = tool["promotion_gate"]
        for clocks in ((10_000, 10_301), (10_301, 10_000), (10_000, 0)):
            args = argparse.Namespace(**self.plan())
            with mock.patch.dict(gate.__globals__, promotion_time=mock.Mock(return_value=clocks)):
                with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
                    gate(args, self.view)

    def test_private_file_and_no_cleartext_topology(self):
        self.plan()
        (path,) = self.root.rglob("*.json")
        self.assertEqual(path.stat().st_mode & 0o777, 0o600)
        self.assertEqual(path.parent.stat().st_mode & 0o777, 0o700)
        self.assertNotIn("node-a", path.read_text())
        self.assertNotIn("node-b", path.read_text())

    def test_unsafe_or_unreadable_record_never_grants_permission(self):
        for case in ("link", "hardlink", "group", "damaged", "fifo", "large", "directory"):
            with self.subTest(case=case):
                apply = self.plan()
                (path,) = self.root.rglob("*.json")
                other = self.root / ("other-" + case)
                if case == "link":
                    path.rename(other)
                    path.symlink_to(other)
                elif case == "hardlink":
                    os.link(path, other)
                elif case == "group":
                    path.chmod(0o640)
                elif case == "damaged":
                    path.write_text("[]")
                elif case == "large":
                    path.write_text(path.read_text() + " " * 8192)
                elif case == "directory":
                    path.parent.chmod(0o770)
                else:
                    path.unlink()
                    os.mkfifo(path)
                self.refuse(apply)
                if case == "link":
                    self.assertTrue(other.exists())
                path.parent.chmod(0o700)
                if os.path.lexists(path):
                    path.unlink()

    def test_failed_consumption_cannot_authorize_mutation(self):
        apply = self.plan()
        with mock.patch.object(os, "unlink", side_effect=PermissionError("busy")):
            self.refuse(apply)


class KeeperResponse(unittest.TestCase):
    def test_four_letter_commands_do_not_accept_ambiguous_fields(self):
        read = tool["flw_map"]
        with mock.patch.dict(read.__globals__, flw=lambda *args: "last_log_idx\t23\nlast_log_idx\t42\n"):
            self.assertEqual(read({}, "lgif"), {})

    def test_does_not_accept_a_response_larger_than_one_mib(self):
        read = tool["flw"]
        sock = mock.MagicMock()
        sock.__enter__.return_value = sock
        sock.recv.side_effect = [b"x" * 65536] * 17 + [b""]
        with mock.patch("socket.create_connection", return_value=sock):
            self.assertFalse(read({"keeper_port": 9181}, "lgif"))
        self.assertLessEqual(sock.recv.call_count, 17)

    def test_dribbling_response_has_an_overall_deadline(self):
        read = tool["flw"]
        sock = mock.MagicMock()
        sock.__enter__.return_value = sock
        sock.recv.side_effect = [b"x", b"y", b"z", b""]
        with mock.patch("socket.create_connection", return_value=sock):
            with mock.patch("time.monotonic", side_effect=[0, 1, 2, 3, 4, 5]):
                self.assertFalse(read({"keeper_port": 9181}, "lgif", timeout=3))
        self.assertLess(sock.recv.call_count, 4)


class KeeperPromotion(unittest.TestCase):
    def setUp(self):
        self.promote = tool["cmd_promote"]
        self.st = dict(
            node=2,
            name="candidate",
            conf="/tmp/example",
            epoch=1,
            role="follow",
            hosts={"1": "old", "2": "new"},
            runtime="podman",
        )
        self.args = argparse.Namespace(
            name="candidate",
            accept_data_loss=True,
            force=False,
            plan=False,
            confirm="a" * 24,
            peer_fenced="test-1",
            resume=False,
            wait=10,
        )
        self.macros = [["duet_node", "2"], ["duet_role", "follow"], ["duet_epoch", "1"]]
        self.query = mock.Mock(return_value=self.macros)
        self.missing = (None, "no connection: all connection tries failed")
        self.hears = (dict(node=1, role="lead", epoch=1), None)
        self.probe = mock.Mock(return_value=self.missing)
        self.gate = mock.Mock(return_value=True)
        self.live = mock.Mock(return_value=False)
        self.token = mock.Mock(return_value=["a" * 64, "running 12:00:00"])
        self.log = dict(last_log_idx="43", last_committed_log_idx="42", last_log_term="1")
        self.index = mock.Mock(return_value=self.log)
        self.stop = mock.Mock()
        self.remove = mock.Mock()
        self.backup = mock.Mock(return_value="backup")
        self.start = mock.Mock(side_effect=AssertionError("unsafe recovery"))
        patches = mock.patch.dict(
            self.promote.__globals__,
            load_state=mock.Mock(return_value=self.st),
            say=mock.Mock(),
            server_ready=mock.Mock(return_value=True),
            peer_facts=self.probe,
            keeper_has_leader=self.live,
            keeper_serving=self.live,
            flw_map=self.index,
            sql=self.query,
            recovery_process=self.token,
            stop_for_recovery=self.stop,
            backup_keeper=self.backup,
            promotion_gate=self.gate,
            remove_stopped=self.remove,
            write_configs=self.start,
            start=self.start,
            die=mock.Mock(side_effect=SystemExit(1)),
        )
        patches.start()
        self.addCleanup(patches.stop)

    def refused(self):
        with self.assertRaises(SystemExit):
            self.promote(self.args)
        self.start.assert_not_called()
        self.remove.assert_not_called()

    def test_preview_is_read_only(self):
        self.args.plan = True
        self.gate.return_value = False
        self.assertEqual(self.promote(self.args), 0)
        self.stop.assert_not_called()
        self.backup.assert_not_called()
        self.gate.assert_called_once()
        messages = [call.args[0] for call in self.promote.__globals__["say"].call_args_list]
        for name in ("Server", "Keeper"):
            self.assertIn("%s container %s started running 12:00:00." % (name, "a" * 64), messages)

    def test_recheck_peer_before_stopping_keeper_and_after_backup(self):
        self.probe.side_effect = [self.missing, self.hears]
        self.refused()
        self.stop.assert_not_called()
        self.probe.side_effect = [self.missing, self.missing, self.hears]
        self.refused()
        self.stop.assert_called_once()
        self.backup.assert_called_once()

    def test_veto_live_keeper_peer_or_malformed_response(self):
        self.live.return_value = None
        self.refused()
        self.live.return_value = True
        self.refused()
        self.live.return_value = False
        for probe in (
            self.hears,
            (None, "the peer answered but was not started by clickduet"),
            (None, "authentication failed"),
            (None, "unknown"),
        ):
            self.probe.return_value = probe
            self.refused()
        self.gate.assert_not_called()
        self.stop.assert_not_called()

    def test_the_new_role_is_saved_with_a_mark_before_keeper_recovers(self):
        saved = []
        self.args.wait = 0
        self.st["rejoining"] = True         # an unfinished rejoin must not keep the promoted node closed for `serve`
        with mock.patch.dict(
            self.promote.__globals__,
            write_configs=lambda st, **_kw: saved.append((st["role"], st["epoch"], st.get("recovering"))),
            launch_keeper=mock.Mock(),
            keeper_members=mock.Mock(return_value=None),
        ):
            self.assertEqual(self.promote(self.args), 1)
        self.assertEqual(saved, [("lead", 2, True)])
        self.assertNotIn("rejoining", self.st)
        self.assertIn("--resume", "".join(call[0][0] for call in self.promote.__globals__["say"].call_args_list))

    def test_live_macros_must_match_disk(self):
        for result in ([], self.macros[:-1], self.macros[:-1] + [["duet_epoch", "2"]]):
            self.query.return_value = result
            self.refused()
        self.gate.assert_not_called()
        self.stop.assert_not_called()

    def test_refuse_missing_or_inconsistent_keeper_log(self):
        for result in (
            {},
            dict(self.log, last_log_idx="x"),
            dict(self.log, last_committed_log_idx="50"),
            dict(self.log, last_committed_log_idx="-1"),
            dict(self.log, last_log_term="0"),
        ):
            self.index.return_value = result
            self.refused()
        self.gate.assert_not_called()
        self.stop.assert_not_called()

    def test_preflight_rejects_changed_position_and_restart(self):
        self.index.side_effect = [self.log, dict(self.log, last_committed_log_idx="43")]
        self.refused()
        self.index.side_effect = None
        self.token.side_effect = [["a" * 64, "start"]] * 3 + [["a" * 64, "restart"]]
        self.refused()
        self.stop.assert_not_called()

    def test_container_identity_must_include_running_process_and_full_id(self):
        identity = tool["recovery_process"]
        with mock.patch.dict(identity.__globals__, run=mock.Mock(return_value=(0, "ab running now", ""))):
            with self.assertRaises(SystemExit):
                identity(self.st, "candidate")
        with mock.patch.dict(
            identity.__globals__, run=mock.Mock(return_value=(0, "a" * 64 + " exited now", ""))
        ):
            with self.assertRaises(SystemExit):
                identity(self.st, "candidate")


class UnfinishedPromotion(unittest.TestCase):
    """After the role changed on disk, a failed wait must leave a way to finish."""

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.st = dict(name="b", node=2, role="lead", epoch=3, runtime="docker", conf=folder.name,
                       keeper_data="b-keeper-data", hosts={"1": "a", "2": "b"}, networks=[])
        self.saved = []
        self.events = []
        self.label = ""
        self.members = mock.Mock(return_value={2: "participant"})
        self.status = "running"
        self.peer = mock.Mock(return_value=(None, "no connection: timed out"))
        self.args = argparse.Namespace(name="b", plan=False, confirm=None, accept_data_loss=False,
                                       peer_fenced="INC-37", resume=True, wait=0)

        def engine(cmd, **_kwargs):
            self.assertEqual(cmd[1:3], ["container", "inspect"])
            return (0, self.label + "\n", "") if self.label else (1, "", "no such container")

        def event(kind, result=None):
            def note(*args, **kwargs):
                self.events.append((kind, kwargs.get("recover") or kwargs.get("keeper_alone") or False))
                return result
            return note

        patch = mock.patch.dict(
            tool["cmd_promote"].__globals__,
            load_state=lambda _args, must=True: self.st,
            save_state=lambda st: self.saved.append(dict(st)),
            run=mock.Mock(side_effect=engine),
            keeper_members=self.members,
            container_state=lambda *_args: (self.status, 0),
            peer_facts=self.peer,
            ensure_network=mock.Mock(),
            start_server=event("server"),
            stop_container=event("stop", "k" * 64),
            backup_keeper=event("backup", "/backup"),
            remove_stopped=event("rm"),
            remove=event("remove"),
            write_configs=event("config"),
            launch_keeper=event("launch"),
            wait_writable=mock.Mock(return_value=0.1),
            stuck_fetches=mock.Mock(return_value=0),
        )
        patch.start()
        self.addCleanup(patch.stop)
        self.out = io.StringIO()
        for stream in (contextlib.redirect_stdout(self.out), contextlib.redirect_stderr(self.out)):
            stream.__enter__()
            self.addCleanup(stream.__exit__, None, None, None)

    def promote(self, **changes):
        for key, value in changes.items():
            setattr(self.args, key, value)
        return tool["cmd_promote"](self.args)

    def refused(self, **changes):
        with self.assertRaises(SystemExit) as exc:
            self.promote(**changes)
        self.assertEqual(exc.exception.code, 1)
        self.assertEqual(self.events, [])

    def test_failed_wait_is_recorded_and_names_the_next_command(self):
        self.st["recovering"] = True
        self.members.return_value = None
        self.assertEqual(self.promote(), 1)
        self.assertTrue(self.st["recovering"])
        self.assertIn("promote --resume --peer-fenced", self.out.getvalue())

    def test_a_recovered_keeper_is_kept_and_the_mark_is_cleared_at_the_end(self):
        self.st["recovering"] = True
        self.assertEqual(self.promote(), 0)
        self.assertEqual(self.events, [("server", False), ("remove", False), ("config", False), ("launch", False)])
        self.assertNotIn("recovering", self.saved[-1])
        self.assertIn("PROMOTED", self.out.getvalue())

    def test_the_mark_is_gone_once_the_normal_keeper_was_started(self):
        # A mark left behind would make `up` refuse later, when the old lead already follows this node.
        self.st["recovering"] = True
        with mock.patch.dict(tool["cmd_promote"].__globals__, keeper_serving=mock.Mock(return_value=False)):
            self.assertEqual(self.promote(), 1)
        self.assertEqual(self.events[-1], ("launch", False))
        self.assertNotIn("recovering", self.saved[-1])
        self.assertFalse(tool["unfinished_promotion"](self.st))
        self.assertIn("up --alone --peer-fenced", self.out.getvalue())
        self.assertNotIn("--resume", self.out.getvalue())

    def test_a_stopped_keeper_is_backed_up_and_recovered_again(self):
        self.st["recovering"] = True
        self.status = "exited"
        self.assertEqual(self.promote(), 0)
        self.assertEqual([kind for kind, _ in self.events[:6]], ["server", "stop", "backup", "rm", "config", "launch"])
        self.assertEqual(self.events[4:6], [("config", True), ("launch", True)])
        self.assertEqual(self.events[-1], ("launch", False))

    def test_a_missing_or_empty_keeper_store_is_not_recovered(self):
        self.st["recovering"] = True
        store = os.path.join(self.st["conf"], "store")
        os.mkdir(store)
        copied = []

        def engine(cmd, **_kwargs):
            if cmd[1:3] == ["volume", "inspect"]:
                return 1, "", "Error: no such volume: b-keeper-data"
            if cmd[1] == "create":
                return 0, "f" * 64 + "\n", ""
            self.assertEqual(cmd[1], "cp")
            copied.append(cmd[-1])
            if self.filled:
                os.mkdir(os.path.join(cmd[-1], "log"))
                with open(os.path.join(cmd[-1], "log", "changelog_1_10.bin"), "w") as f:
                    f.write("x")
            return 0, "", ""

        self.filled = False
        with mock.patch.dict(tool["cmd_promote"].__globals__, backup_keeper=tool["backup_keeper"], run=engine,
                             stop_container=lambda *_a, **_k: False):
            for data in ("b-keeper-data", store):
                self.st.update(keeper_data=data, image="image")
                self.status = None
                with self.subTest(data=data), self.assertRaises(SystemExit) as exc:
                    self.promote()
                self.assertEqual(exc.exception.code, 1)
                self.assertNotIn(("launch", True), self.events)
            self.filled = True
            self.assertEqual(self.promote(), 0)
        self.assertEqual(len(copied), 2)
        self.assertIn(copied[-1], self.out.getvalue())

    def test_a_state_without_the_mark_is_recognised_by_the_recovery_container(self):
        self.refused()                                              # an ordinary lead: nothing to resume
        self.label = tool["launch_label"](self.st)
        self.refused()                                              # its normal Keeper
        self.label = tool["launch_label"](self.st, recover=True)
        self.refused(resume=False)
        self.assertIn("promote --resume --peer-fenced", self.out.getvalue())
        self.assertEqual(self.promote(resume=True), 0)

    def test_resuming_needs_a_fence_record_and_an_absent_peer(self):
        self.st["recovering"] = True
        for changes in (dict(peer_fenced=None), dict(peer_fenced="yes"), dict(peer_fenced="INC-37", plan=True),
                        dict(plan=False, resume=False)):
            self.refused(**changes)
        self.peer.return_value = (dict(node=1, role="lead", epoch=2), None)
        with self.assertRaises(SystemExit):
            self.promote(resume=True)
        self.assertEqual(self.events, [("server", False)])

    def test_a_follow_cannot_resume(self):
        self.st.update(role="follow", recovering=True)
        self.refused()

    def test_up_leaves_the_working_keeper_alone(self):
        self.st["recovering"] = True
        args = argparse.Namespace(name="b", inspect_follow=False, alone=False, peer_fenced=None, role=None,
                                  image=None, set_image=False, dry_run=False)
        with self.assertRaises(SystemExit) as exc:
            tool["cmd_up"](args)
        self.assertEqual(exc.exception.code, 1)
        self.assertEqual(self.events, [])
        self.assertIn("promote --resume --peer-fenced", self.out.getvalue())


class Waiting(unittest.TestCase):
    def test_a_wall_clock_step_neither_ends_nor_extends_a_wait(self):
        for step in (3600, -3600):
            ticks = iter(range(1000))
            wall = iter([0] + [step] * 1000)
            looks = []
            with self.subTest(step=step), mock.patch("time.monotonic", lambda: next(ticks)), \
                    mock.patch("time.time", lambda: next(wall)), mock.patch("time.sleep"):
                self.assertIsNone(tool["wait_for"](lambda: looks.append(1), 5))
            self.assertEqual(len(looks), 5)


class KeeperHandshake(unittest.TestCase):
    @staticmethod
    def reply(version=0, session=9, duration=10000):
        return struct.pack(">iiiqi", 36, version, duration, session, 16) + bytes(16)

    def handshake(self, response, final=b""):
        check = tool["keeper_has_leader"]
        sock = mock.Mock()
        # Every byte arrives separately, including the length prefix.
        sock.recv.side_effect = [bytes([b]) for b in response] + [final]
        with mock.patch.object(socket, "create_connection", return_value=sock):
            result = check(dict(keeper_port=9181))
        sock.close.assert_called_once()
        return result, sock.sendall.call_count

    def test_only_an_accepted_session_gets_a_close(self):
        self.assertEqual(self.handshake(self.reply()), (True, 2))
        self.assertEqual(self.handshake(self.reply(42, 0)), (False, 1))
        self.assertEqual(self.handshake(b"", socket.timeout()), (False, 1))

    def test_empty_truncated_timed_out_or_unknown_reply_is_inconclusive(self):
        for invalid in (
            b"",
            b"\x00",
            self.reply()[:4],
            self.reply()[:-1],
            self.reply(42, 1),
            self.reply(0, 0),
            self.reply(12, 0),
            self.reply(42, 0, 0),
            b"????",
        ):
            with self.subTest(reply=invalid):
                self.assertEqual(self.handshake(invalid), (None, 1))
        self.assertEqual(self.handshake(self.reply()[:8], socket.timeout()), (None, 1))

    def test_only_inspection_shortens_the_initial_wait_for_the_absent_lead(self):
        state = dict(role="follow", node=2, epoch=1, keeper_hosts={"1": "a", "2": "b"})
        render = tool["keeper_xml"]
        self.assertNotIn("<startup_timeout>", render(state))
        xml = render(state, inspecting=True)
        self.assertIn("<startup_timeout>5000</startup_timeout>", xml)
        self.assertIn("<can_become_leader>false</can_become_leader>", xml)


class SupervisorHandoff(unittest.TestCase):
    def setUp(self):
        self.st = dict(
            node=2,
            role="follow",
            epoch=3,
            name="node-b",
            runtime="podman",
            data="server-data",
            keeper_data="keeper-data",
        )
        self.args = argparse.Namespace(
            name="node-b",
            inspect_follow=True,
            alone=False,
            peer_fenced=None,
            role=None,
            start_timeout=30,
            image=None,
            set_image=False,
            dry_run=False,
        )

    def test_only_an_existing_initialized_follow_without_containers(self):
        up = tool["cmd_up"]
        for state in (None, dict(self.st, role="lead"), dict(self.st, needs_lead=True)):
            with (
                self.subTest(state=state),
                mock.patch.dict(
                    up.__globals__,
                    load_state=lambda *a, **kw: state,
                    new_state=mock.Mock(side_effect=AssertionError("created a new node")),
                    write_configs=mock.Mock(side_effect=AssertionError("rewrote config")),
                ),
            ):
                with self.assertRaises(SystemExit):
                    up(self.args)
        with mock.patch.dict(
            up.__globals__,
            load_state=lambda *a, **kw: self.st,
            write_configs=mock.Mock(side_effect=AssertionError("rewrote config")),
        ):
            for rc, names in [(1, ""), (0, "node-b"), (0, "other\nnode-b-keeper\n")]:
                with mock.patch.dict(up.__globals__, run=mock.Mock(return_value=(rc, names, ""))):
                    with self.assertRaises(SystemExit):
                        up(self.args)

    def test_neither_storage_location_may_be_created_implicitly(self):
        up = tool["cmd_up"]
        for missing in ("keeper-data", "server-data"):
            seen = []

            def runtime(argv, **kwargs):
                seen.append(argv[-1])
                return (int(argv[-1] == missing), "", "")

            with mock.patch.dict(
                up.__globals__,
                run=runtime,
                load_state=lambda *a, **kw: self.st,
                write_configs=mock.Mock(side_effect=AssertionError("rewrote config")),
            ):
                with self.assertRaises(SystemExit):
                    up(self.args)
            self.assertIn(missing, seen)

    def test_inspection_never_runs_join_or_starts_an_election(self):
        up = tool["cmd_up"]
        mocks = {
            name: mock.Mock()
            for name in (
                "ensure_network",
                "write_configs",
                "start_server",
                "start_keeper",
                "peer_outage",
                "cmd_join",
                "cmd_promote",
                "recovery_view",
            )
        }
        with mock.patch.dict(
            up.__globals__,
            **mocks,
            load_state=lambda *a, **kw: self.st,
            run=mock.Mock(return_value=(0, "", "")),
            wait_for=mock.Mock(return_value=True),
        ):
            self.assertEqual(up(self.args), 0)
        mocks["start_keeper"].assert_called_once_with(self.st, need_leader=False)
        mocks["recovery_view"].assert_called_once_with(self.st)
        mocks["peer_outage"].assert_called()
        mocks["cmd_join"].assert_not_called()
        mocks["cmd_promote"].assert_not_called()

    def test_podman_start_time_with_spaces_is_preserved(self):
        process = tool["recovery_process"]
        start = "2026-12-14 21:57:36.293315207 +0000 UTC"
        cid = "b" * 64
        response = (0, cid + "|running|" + start + "|false|no", "")
        with mock.patch.dict(process.__globals__, run=mock.Mock(return_value=response)):
            self.assertEqual(process(self.st, self.st["name"]), [cid, start])

    def test_auto_removal_or_restart_blocks_destructive_recovery(self):
        process = tool["recovery_process"]
        cid = "a" * 64
        for policy in ("true no", "false always", "false unless-stopped", "false", "unknown no"):
            response = (0, cid + "|running|2026-01-19T00:00:00Z|" + policy.replace(" ", "|"), "")
            with mock.patch.dict(process.__globals__, run=mock.Mock(return_value=response)):
                with self.assertRaises(SystemExit):
                    process(self.st, self.st["name"])
        response = (0, cid + "|running|2026-01-19T00:00:00Z|false|no", "")
        with mock.patch.dict(process.__globals__, run=mock.Mock(return_value=response)):
            self.assertEqual(process(self.st, self.st["name"]), [cid, "2026-01-19T00:00:00Z"])


if __name__ == "__main__":
    unittest.main()
