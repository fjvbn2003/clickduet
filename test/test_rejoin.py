"""Check that a mistaken recovery operation leaves the original server data available."""

import argparse
import contextlib
import io
import json
import runpy
import tempfile
import unittest
from pathlib import Path
from unittest import mock

TOOL = runpy.run_path(str(Path(__file__).resolve().parents[1] / "bin" / "clickduet"))


class Rejoin(unittest.TestCase):
    def setUp(self):
        self.st = dict(
            name="site",
            runtime="podman",
            node=1,
            role="lead",
            epoch=1,
            data="original",
            keeper_data="keeper-store",
        )
        self.args = argparse.Namespace(
            name="site", wipe=False, yes=False, new_volume=None, wait=3, start_timeout=5, no_seed=False,
            accept_data_loss=False,
        )
        self.run = mock.Mock(side_effect=AssertionError("unexpected runtime mutation"))
        self.attach = mock.Mock(side_effect=AssertionError("unexpected container action"))
        self.peer = mock.Mock(return_value=({"role": "lead", "epoch": 2, "node": 2}, None))
        self.state = mock.Mock(return_value=(None, None))
        self.cmd = TOOL["cmd_rejoin"]
        patches = mock.patch.dict(
            self.cmd.__globals__,
            run=self.run,
            load_state=lambda a: self.st,
            peer_facts=self.peer,
            container_state=self.state,
            start_server=self.attach,
            write_configs=self.attach,
            stop_for_recovery=self.attach,
            ensure_network=self.attach,
            server_ready=lambda st: True,
            peer_sql=mock.Mock(return_value=[]),
            apart=mock.Mock(return_value=[("app.daily_mv", "MaterializedView", "peer")]),
        )
        patches.start()
        self.addCleanup(patches.stop)
        self.out = io.StringIO()
        for context in [contextlib.redirect_stdout(self.out), contextlib.redirect_stderr(self.out)]:
            context.__enter__()
            self.addCleanup(context.__exit__, None, None, None)

    def test_preview_never_starts_stopped_services(self):
        for wipe in (False, True):
            self.args.wipe = wipe
            self.assertEqual(self.cmd(self.args), 1)
        self.assertIn("--yes", self.out.getvalue())
        self.attach.assert_not_called()
        self.peer.assert_not_called()

    def test_online_preview_shows_the_chosen_direction_without_touching_disks(self):
        self.state.return_value = ("running", 0)
        self.assertEqual(self.cmd(self.args), 1)
        self.assertIn("n2", self.out.getvalue())
        self.assertIn("epoch 2", self.out.getvalue())
        self.attach.assert_not_called()

    def test_repeating_a_finished_rejoin_still_names_what_is_missing(self):
        self.state.return_value = ("running", 0)
        self.args.yes = True
        self.st.update(role="follow", epoch=2)
        with mock.patch.dict(self.cmd.__globals__, keeper_members=lambda st: {st["node"]: "learner"},
                             rejoin_ready=lambda *args: True):
            self.assertEqual(self.cmd(self.args), 0)
        self.assertIn("already follows", self.out.getvalue())
        self.assertIn("app.daily_mv", self.out.getvalue())
        self.attach.assert_not_called()

    def test_wipe_refuses_while_the_lead_waits_for_parts_of_this_node(self):
        self.state.return_value = ("running", 0)
        self.args.wipe = True
        asked = []

        def peer_sql(st, query, **_kw):
            asked.append(query)
            return [["app", "t", "2"], ["app", "w", "1"]] if "replication_queue" in query else [["/path"]]

        with mock.patch.dict(self.cmd.__globals__, peer_sql=peer_sql, wait_for=lambda fn, *args: fn()):
            self.assertEqual(self.cmd(self.args), 1)
            self.assertIn("still waits for 3 part(s) (app.t: 2, app.w: 1)", self.out.getvalue())
            self.args.yes = True
            with self.assertRaises(SystemExit):
                self.cmd(self.args)
        self.assertIn("without --wipe", self.out.getvalue())
        self.assertIn("source_replica = 'n1'", asked[0])
        self.attach.assert_not_called()

    def test_accepting_the_loss_needs_wipe(self):
        self.args.accept_data_loss = True
        with self.assertRaises(SystemExit):
            self.cmd(self.args)
        self.attach.assert_not_called()

    def test_changed_peer_aborts_before_stop(self):
        self.state.return_value = ("running", 0)
        self.args.yes = True
        self.peer.side_effect = [
            ({"role": "lead", "epoch": 2, "node": 2}, None),
            ({"role": "lead", "epoch": 3, "node": 2}, None),
        ]
        with self.assertRaises(SystemExit):
            self.cmd(self.args)
        self.attach.assert_not_called()

    def test_existing_database_cannot_be_removed_via_empty_store(self):
        with self.assertRaises(SystemExit):
            TOOL["empty_store"](self.st, "data")
        self.run.assert_not_called()

    def test_new_volume_cannot_point_to_a_keeper_or_an_existing_database(self):
        self.args.wipe = True
        for name in ["original", "keeper-store", "../data", "--bad", ".", "/srv/data"]:
            with self.subTest(name=name), self.assertRaises(SystemExit):
                TOOL["rebuild_destination"](self.st, name)
        self.run.assert_not_called()

    def test_volume_requires_fresh_ownership_label_and_preserves_source(self):
        calls = []

        def engine(cmd, timeout):
            calls.append(cmd)
            if cmd[1:3] == ["volume", "create"]:
                return 0, "fresh\n", ""
            if cmd[1:3] == ["volume", "inspect"]:
                label = next(arg for arg in calls[0] if "=" in arg)
                key, value = label.split("=", 1)
                return 0, json.dumps([{"Name": "fresh", "Labels": {key: value}}]), ""
            self.fail(cmd)

        self.run.side_effect = engine
        old = TOOL["replace_server_data"](self.st, "fresh")
        self.assertEqual(old, "original")
        self.assertEqual(self.st["data"], "fresh")
        self.assertEqual(self.st["previous_data"], ["original"])
        self.assertFalse(any("rm" in cmd for cmd in calls))

    def test_volume_returned_by_name_alone_is_never_trusted(self):
        self.run.side_effect = [(0, "fresh", ""), (0, '[{"Name":"fresh","Labels":{}}]', "")]
        with self.assertRaises(SystemExit):
            TOOL["replace_server_data"](self.st, "fresh")
        self.assertEqual(self.st["data"], "original")
        self.assertNotIn("previous_data", self.st)

    def test_host_directory_keeps_old_files(self):
        with tempfile.TemporaryDirectory() as d:
            data = Path(d).resolve() / "local"
            data.mkdir()
            (data / "backup").write_text("keep")
            self.st["data"] = str(data)
            old = TOOL["replace_server_data"](self.st, None)
            self.assertEqual((Path(old) / "backup").read_text(), "keep")
            self.assertEqual(self.st["data"], str(data))
            self.assertEqual(self.st["previous_data"], [old])
            self.assertEqual(list(data.iterdir()), [])

    def test_host_symlink_cannot_be_moved(self):
        with tempfile.TemporaryDirectory() as d:
            folder = Path(d).resolve()
            path = folder / "alias"
            path.symlink_to(folder)
            self.st["data"] = str(path)
            with self.assertRaises(SystemExit):
                TOOL["replace_server_data"](self.st, None)
            self.assertTrue(path.is_symlink())

    def rejoin_running(self, **overrides):
        self.state.return_value = ("running", 0)
        self.args.yes = True
        self.marks = []             # the mark `serve` reads, at each time the state is saved
        self.server_id = "a" * 64
        self.keeper_id = "b" * 64
        self.stopped = mock.Mock(return_value=self.keeper_id)
        self.backup = mock.Mock(return_value="backup")
        self.remove = mock.Mock()
        self.seeding = mock.Mock(return_value=1)
        self.run.side_effect = None
        self.run.return_value = (0, "", "")
        self.peer_id = {"role": "lead", "epoch": 2, "node": 2}
        self.globs = dict(
            recovery_process=mock.Mock(return_value=[self.server_id, "start"]),
            stop_for_recovery=self.stopped,
            backup_keeper=self.backup,
            stop_container=self.stopped,
            remove_stopped=self.remove,
            empty_store=mock.Mock(return_value=None),
            write_configs=mock.Mock(side_effect=lambda st, **_kw: self.marks.append(st.get("rejoining"))),
            save_state=mock.Mock(side_effect=lambda st: self.marks.append(st.get("rejoining"))),
            keeper_members=mock.Mock(return_value={1: "learner", 2: "participant"}),
            queues_empty=mock.Mock(return_value=True),
            sql=mock.Mock(
                return_value=[["duet_node", "1"], ["duet_role", "follow"], ["duet_epoch", "2"]]
            ),
            seed_tables=self.seeding,
            start=mock.Mock(),
            keeper_cmd=mock.Mock(),
            detached=mock.Mock(return_value=[]),
            wait_for=lambda fn, *args: fn(),
        )
        self.globs.update(overrides)
        patches = mock.patch.dict(self.cmd.__globals__, self.globs)
        patches.start()
        self.addCleanup(patches.stop)
        self.assertEqual(self.peer.return_value[0], self.peer_id)

    def test_stopped_keeper_is_backed_up_and_removed_by_id(self):
        self.rejoin_running()
        self.assertEqual(self.cmd(self.args), 0)
        self.assertEqual(self.backup.call_args.kwargs["source_id"], self.keeper_id)
        self.remove.assert_called_once_with(self.st, self.keeper_id)
        self.assertIn("REJOINED", self.out.getvalue())

    def test_failed_seed_cannot_report_success_even_with_an_empty_queue(self):
        self.rejoin_running()
        self.seeding.side_effect = TOOL["SqlError"]("local", "cannot create")
        with mock.patch("time.sleep"):
            self.assertEqual(self.cmd(self.args), 1)
        self.assertNotIn("REJOINED", self.out.getvalue())
        self.assertIn("could not create", self.out.getvalue())
        self.assertFalse(self.globs["write_configs"].call_args.kwargs.get("rejoining"))

    def test_the_mark_stays_until_both_replicas_are_complete(self):
        self.rejoin_running()
        self.assertEqual(self.cmd(self.args), 0)
        self.assertEqual(self.marks, [True, True, None])
        self.st.update(role="lead", epoch=1)
        self.marks.clear()
        self.globs["queues_empty"].return_value = False
        self.assertEqual(self.cmd(self.args), 1)
        self.assertEqual(self.marks, [True, True])
        # The same command again finds a learner. It clears the mark only when the queues are empty.
        self.marks.clear()
        self.assertEqual(self.cmd(self.args), 1)
        self.assertTrue(self.st["rejoining"])
        self.globs["queues_empty"].return_value = True
        self.assertEqual(self.cmd(self.args), 0)
        self.assertEqual(self.marks, [None])

    def test_unfinished_queue_never_prints_success(self):
        self.rejoin_running(queues_empty=mock.Mock(return_value=False))
        self.assertEqual(self.cmd(self.args), 1)
        self.assertNotIn("REJOINED", self.out.getvalue())

    def test_already_a_learner_is_not_proof_that_replication_is_healthy(self):
        self.st.update(role="follow", epoch=2)
        self.rejoin_running(queues_empty=mock.Mock(return_value=False))
        self.assertEqual(self.cmd(self.args), 1)
        self.stopped.assert_not_called()

    def test_changed_authority_after_rejoin_is_a_failure(self):
        self.rejoin_running()
        self.peer.side_effect = [(self.peer_id, None)] * 2 + [(dict(self.peer_id, epoch=3), None)]
        self.assertEqual(self.cmd(self.args), 1)
        self.assertNotIn("REJOINED", self.out.getvalue())

    def test_a_wall_clock_step_does_not_end_the_wait_for_keeper(self):
        member = {1: "learner", 2: "participant"}
        self.rejoin_running(keeper_members=mock.Mock(side_effect=[None, None, member, member]))
        wall = iter(range(0, 3600 * 1000, 3600))
        with mock.patch("time.time", lambda: next(wall)), mock.patch("time.sleep"):
            self.assertEqual(self.cmd(self.args), 0)
        self.assertIn("REJOINED", self.out.getvalue())

    def test_only_parts_set_aside_by_the_rejoin_are_reported(self):
        self.rejoin_running(detached=mock.Mock(return_value=[
            ["shop", "ev", "202501_0_0_0", "", "300"],
            ["shop", "ev", "ignored_202601_0_0_0", "ignored", "300"],
        ]))
        self.assertEqual(self.cmd(self.args), 0)
        self.assertIn("  1 part(s) of this node", self.out.getvalue())

    def test_queues_require_matching_nonempty_replicas_on_both_hosts(self):
        check = TOOL["queues_empty"]
        one = ["app", "events", "/app/events", "n1", "0", "0", "0", "2", "2"]
        two = one[:3] + ["n2"] + one[4:]
        with mock.patch.dict(
            check.__globals__, sql=mock.Mock(return_value=[one]), peer_sql=mock.Mock(return_value=[two])
        ):
            self.assertTrue(check(self.st))
            for bad in ([], [two, two], [one], [two[:-1]]):
                check.__globals__["peer_sql"].return_value = bad
                self.assertFalse(check(self.st))
            for index, value in (
                (1, "other"),
                (2, "/elsewhere"),
                (4, "1"),
                (5, "1"),
                (6, "1"),
                (7, "1"),
                (8, "3"),
            ):
                row = two.copy()
                row[index] = value
                check.__globals__["peer_sql"].return_value = [row]
                self.assertFalse(check(self.st))


class Salvage(unittest.TestCase):
    """Rows of a partition an administrator detached must not return unasked."""

    def setUp(self):
        self.rows = [
            ["shop", "ev", "202501_0_0_0", "", "300", "/d/202501_0_0_0/"],
            ["shop", "ev", "ignored_202601_3_3_0", "ignored", "301", "/d/ignored_202601_3_3_0/"],
            ["shop", "ev", "clone_202602_4_4_0_try1", "clone", "302", "/d/clone_202602_4_4_0_try1/"],
            ["shop", "old", "broken-on-start_all_1_1_0", "broken-on-start", "303", "/d/broken/"],
        ]
        self.table = mock.Mock(return_value=(2, 1, 1, None))
        self.args = argparse.Namespace(apply=True, database=None, include_detached=False)
        patch = mock.patch.dict(TOOL["cmd_salvage"].__globals__, load_state=lambda _args: {},
                                sql=mock.Mock(side_effect=lambda *a, **k: self.rows), salvage_table=self.table)
        patch.start()
        self.addCleanup(patch.stop)

    def salvage(self, **changes):
        for key, value in changes.items():
            setattr(self.args, key, value)
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            rc = TOOL["cmd_salvage"](self.args)
        read = {call[0][1:3]: [part[1] for part in call[0][3]] for call in self.table.call_args_list}
        self.table.reset_mock()
        return rc, read, out.getvalue()

    def test_default_reads_only_what_rejoin_set_aside(self):
        rc, read, out = self.salvage()
        self.assertEqual((rc, read), (0, {("shop", "ev"): ["202601_3_3_0", "202602_4_4_0"]}))
        for name in ("202501_0_0_0", "broken-on-start_all_1_1_0"):
            line, = (row for row in out.splitlines() if " %s " % name in row)
            self.assertIn("skipped", line)
        self.assertIn("2 detached part(s) were skipped", out)
        self.assertIn("--include-detached", out)

    def test_an_explicit_option_reads_every_detached_part(self):
        rc, read, out = self.salvage(include_detached=True)
        self.assertEqual(rc, 0)
        self.assertEqual(read, {("shop", "ev"): ["202501_0_0_0", "202601_3_3_0", "202602_4_4_0"],
                                ("shop", "old"): ["all_1_1_0"]})
        self.assertNotIn("skipped", out)
        rc, _, out = self.salvage(apply=False)
        self.assertEqual(rc, 1)
        self.assertIn("salvage --include-detached --apply", out)

    def test_only_skipped_parts_is_not_an_error_and_changes_nothing(self):
        self.rows = self.rows[:1]
        rc, read, out = self.salvage()
        self.assertEqual((rc, read), (0, {}))
        self.assertIn("no parts set aside by `rejoin`", out)
        self.rows = []
        self.assertIn("no detached parts on this node", self.salvage()[2])



if __name__ == "__main__":
    unittest.main()
