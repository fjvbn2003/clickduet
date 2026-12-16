"""Exercise shutdown ordering and failure handling without calling a service manager."""
import contextlib
import io
import runpy
import subprocess
import unittest
from pathlib import Path
from unittest.mock import patch

helper = Path(__file__).resolve().parents[1] / "examples" / "stop-quadlet.py"
main = runpy.run_path(str(helper))["main"]


class Shutdown(unittest.TestCase):
    def setUp(self):
        self.stops = []
        self.labels = {"pair": "a" * 64, "pair-keeper": "b" * 64}
        self.issue = None

    def command(self, argv, **options):
        self.assertGreater(options["timeout"], 0)
        service = argv[-1]
        name = service.split(".service")[0]
        rc, text = 0, ""
        if argv[0] == "systemctl":
            self.assertEqual(argv[1], "--user")
            self.assertIn(name, self.labels)
            if argv[2] == "stop":
                self.stops.append(name)
                rc = 1 if self.issue == "stop" else 0
            else:
                self.assertEqual(argv[2], "show")
                keeper = name.endswith("-keeper")
                stopped = name in self.stops
                state = "inactive" if stopped else "active"
                if self.issue == "restart" and stopped:
                    state = "active"
                node = 2 if keeper and self.issue == "wrong node" else 1
                unit = {
                    "Id": service, "LoadState": "loaded", "ActiveState": state,
                    "Description": "clickduet node %d, ClickHouse %s" % (node, "Keeper" if keeper else "server"),
                    "Result": "success", "Job": "", "NeedDaemonReload": "no",
                    "ExecMainStatus": "0", "SourcePath": "/fixtures/%s.container" % name,
                }
                if keeper and self.issue == "invalid source":
                    unit["SourcePath"] = "/other.service"
                if stopped and self.issue == "missing status":
                    del unit["Result"]
                if stopped and (self.issue == "forced" or (keeper and self.issue == "keeper failed")):
                    unit["ExecMainStatus"] = "137"
                if stopped and self.issue == "manager":
                    unit["Result"] = "exit-code"
                if keeper and self.issue == "job":
                    unit["Job"] = "7"
                if keeper and self.issue == "reload":
                    unit["NeedDaemonReload"] = "yes"
                text = "\n".join(k + "=" + v for k, v in unit.items())
        elif argv[0] == "podman":
            self.assertEqual(argv[1:3], ["--remote=false", "container"])
            if argv[3] == "exists":
                rc = {"runtime": 125, "present": 0}.get(self.issue, 1)
            else:
                self.assertEqual(argv[3], "inspect")
                token = self.labels[name]
                if self.issue == "replacement" and self.stops:
                    token = "c" * 64
                label = "other.service" if self.issue == "wrong owner" else name + ".service"
                text = "%s running %s %s" % (name, label, token)
        else:
            self.fail("unexpected command")
        return subprocess.CompletedProcess(argv, rc, text + "\n", "")

    def invoke(self, *args):
        with patch("os.geteuid", return_value=1000), patch("subprocess.run", self.command), \
                contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            return main(["--name", "pair"] + list(args))

    def test_preview_never_stops_a_service(self):
        self.assertEqual(self.invoke(), 0)
        self.assertEqual(self.stops, [])

    def test_stops_server_then_keeper(self):
        self.assertEqual(self.invoke("--apply"), 0)
        self.assertEqual(self.stops, ["pair", "pair-keeper"])

    def test_both_members_checked_before_either_stop(self):
        for self.issue in ("wrong node", "invalid source", "wrong owner", "job", "reload"):
            with self.subTest(problem=self.issue):
                self.assertNotEqual(self.invoke("--apply"), 0)
                self.assertEqual(self.stops, [])

    def test_ambiguous_stop_leaves_keeper_alone(self):
        for self.issue in ("forced", "manager", "missing status", "stop", "runtime", "restart", "present", "replacement"):
            with self.subTest(problem=self.issue):
                self.stops = []
                self.assertNotEqual(self.invoke("--apply"), 0)
                self.assertEqual(self.stops, ["pair"])

    def test_failed_keeper_stop_is_reported(self):
        self.issue = "keeper failed"
        self.assertEqual(self.invoke("--apply"), 1)
        self.assertEqual(self.stops, ["pair", "pair-keeper"])

    def test_rejects_unsafe_names_and_partial_approval_flags(self):
        for args in (["--name", "bad/name"], ["--name", "a" * 64],
                     ["--name", "pair", "--ap"], ["--apply"]):
            with self.subTest(args=args), contextlib.redirect_stderr(io.StringIO()), \
                    patch("os.geteuid", return_value=1000), patch("subprocess.run") as runner:
                with self.assertRaises(SystemExit) as error:
                    main(args)
                self.assertEqual(error.exception.code, 2)
                runner.assert_not_called()

    def test_rejects_system_manager(self):
        with patch("os.geteuid", return_value=0), patch("subprocess.run") as runner, \
                contextlib.redirect_stderr(io.StringIO()):
            with self.assertRaises(SystemExit):
                main(["--name", "pair", "--apply"])
            runner.assert_not_called()

    def test_missing_manager_and_timeout_stop_work(self):
        for problem in (OSError("missing"), subprocess.TimeoutExpired("systemctl", 4)):
            with patch("os.geteuid", return_value=1000), patch("subprocess.run", side_effect=problem), \
                    contextlib.redirect_stderr(io.StringIO()):
                self.assertNotEqual(main(["--name", "pair", "--apply"]), 0)


if __name__ == "__main__":
    unittest.main()
