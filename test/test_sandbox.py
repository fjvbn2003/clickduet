"""Exercise the actual shell entry points without touching a real runtime."""

import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TOOL = "clickduet"
PREFIX = "cd"


class SandboxTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        for name in ["test", "bin"]:
            shutil.copytree(ROOT / name, self.root / name)
        shutil.copyfile(ROOT / "Makefile", self.root / "Makefile")
        self.log = self.root / "calls"
        self.log.touch()
        self.work = self.root / ".work"
        self.sentinel = self.work / "conf-a" / "foreign"
        self.sentinel.parent.mkdir(parents=True)
        self.sentinel.write_text("untouched")
        (self.work / "secret").write_text("unrelated")
        for name in ("docker", "podman"):
            fake = self.root / name
            fake.write_text('#!/bin/sh\necho "$*" >> "$LOG"\n')
            fake.chmod(0o700)

    def call(self, *args, **env):
        settings = {
            "PATH": str(self.root) + os.pathsep + os.environ["PATH"],
            "HOME": str(self.root),
            "LOG": str(self.log),
            TOOL.upper() + "_TEST_DIR": str(self.work),
            TOOL.upper() + "_RUNTIME": "docker",
            **env,
        }
        return subprocess.run(
            args, cwd=self.root, env=settings, text=True, capture_output=True, timeout=30
        )

    def preserved(self):
        self.assertEqual(self.sentinel.read_text(), "untouched")
        self.assertEqual((self.work / "secret").read_text(), "unrelated")

    def new(self):
        result = self.call("bash", "-uc", '. test/lib.sh; echo "$WORK"', KEEP="1", RIG="foreign")
        self.assertEqual(result.returncode, 0, result.stderr)
        directory = Path(result.stdout.strip())
        self.assertEqual(directory.parent, self.work)
        self.assertRegex(directory.name, "^" + PREFIX + "-[a-f0-9]{24}$")
        self.assertEqual(directory.stat().st_mode & 0o777, 0o700)
        return directory

    def test_power_cut_waits_for_both_inspected_ids_and_rechecks_before_confirmation(self):
        script = r"""
. test/lib.sh
a=$(printf "%064d" 1)
k=$(printf "%064d" 2)
echo 0 > tries
fake() {
  case "$1" in
    kill) [ "$2" = "$a" ] && [ "$3" = "$k" ];;
    inspect)
      case "$4" in
        "$RIG-a") id=$a;;
        "$RIG-a-keeper") id=$k;;
        *) return 1;;
      esac
      if [ "$3" = '{{.Id}}' ]; then echo "$id"; return; fi
      tries=$(cat tries)
      echo $((tries + 1)) > tries
      if [ "$tries" = 0 ]; then echo "$id|running"; else echo "$id|exited"; fi;;
    *) return 1;;
  esac
}
CT=fake
kill_node a || exit 1
stopped_a || exit 2
[ "$(cat tries)" -ge 3 ] || exit 3
a=$(printf "%064d" 3)
if stopped_a; then exit 4; fi
"""
        result = self.call("bash", "-uc", script)
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_scenario_selection_is_checked_before_allocating_a_sandbox(self):
        lib = self.root / "test/lib.sh"
        lib.write_text("exit 78\n")
        for name in ("", "s99", "s01 s02", "*", "true", "node_up"):
            result = self.call("bash", "test/scenarios.sh", "s01", name)
            self.assertEqual(result.returncode, 2, (name, result.stderr))
            self.assertIn("unknown scenario", result.stderr)
        self.assertEqual(self.call("bash", "test/scenarios.sh", "s01").returncode, 78)
        self.assertEqual(self.log.read_text(), "")

    def test_incomplete_scenarios_are_counted_as_failures(self):
        result = self.call("bash", "-uc", """
. test/lib.sh
no_checks() { return 0; }
partial() { ok "one"; return 1; }
failing() { bad "failure"; return 1; }
run_scenario no_checks
run_scenario partial
run_scenario failing
[ "$FAIL" = 3 ] && [ "$PASS" = 1 ]
""")
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_quorum_probe_requires_an_insert_error_and_a_successful_readback(self):
        result = self.call("bash", "-uc", r"""
. test/lib.sh
msg='Code: 319. DB::Exception: Unknown quorum status. (UNKNOWN_STATUS_OF_INSERT)'
q() { echo "$reply"; return "$rc"; }
rc=0 reply=1
for bad in "" "Code: 999. DB::Exception: just another error" "runc: no such container"; do
  if quorum_readback 1 "$bad"; then exit 1; fi
done
if quorum_readback 0 "$msg"; then exit 2; fi
for reply in "2" "-1" "" "1+1" $'1\n0'; do
  if quorum_readback 63 "$msg"; then exit 3; fi
done
reply=1 rc=1
if quorum_readback 63 "$msg"; then exit 4; fi
rc=0
for reply in 1 0; do
  [ "$(quorum_readback 63 "$msg")" = "$reply" ] || exit 5
done
""")
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_receipts_need_distinct_ids_and_a_successful_count(self):
        script = r"""
. test/lib.sh
f="$WORK/list"
qin() { cat >/dev/null; echo "$reply"; return "$rc"; }
rc=0 reply=0
for text in "" "0" "1,2" $'8\n8' "arbitrary"; do
  echo "$text" > "$f"
  if have b "$f"; then exit 1; fi
done
printf '123\n234\n' > "$f"
for reply in "" 'n/a' "3" "-1" "1+1" $'2\n2'; do
  if have b "$f"; then exit 2; fi
done
reply=2 rc=1
if have b "$f"; then exit 3; fi
rc=0
for reply in 0 1 2; do
  [ "$(have b "$f")" = "$reply" ] || exit 4
done
"""
        result = self.call("bash", "-uc", script)
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_plain_make_clean_never_sweeps_the_checkout_or_host(self):
        result = self.call("make", "clean")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.preserved()
        self.assertFalse(self.log.read_text())

    def test_multiple_runs_and_explicit_cleanup(self):
        one, two = self.new(), self.new()
        self.assertNotEqual(one, two)
        (one / "output").symlink_to(self.sentinel)
        result = self.call("make", "clean", RUN=one.name)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse(one.exists())
        self.assertTrue(two.is_dir())
        self.preserved()

    def test_bad_name_missing_marker_and_symlink_are_refused_before_runtime(self):
        fake = PREFIX + "-" + "1" * 24
        dest = self.work / fake
        dest.symlink_to(self.sentinel.parent)
        for name in ("..", ".", "../" + fake, "other", fake):
            self.assertNotEqual(self.call("make", "clean", RUN=name).returncode, 0, name)
        dest.unlink()
        dest.mkdir()
        self.assertNotEqual(self.call("make", "clean", RUN=fake).returncode, 0)
        self.assertFalse(self.log.read_text())
        self.preserved()

    def test_interrupted_run_uses_only_its_private_prefix(self):
        result = self.call("bash", "-uc", '. test/lib.sh; echo "$WORK"; rig_down; exit 23')
        self.assertEqual(result.returncode, 23, result.stderr)
        run = Path(result.stdout.strip())
        self.assertFalse(run.exists())
        self.preserved()
        calls = self.log.read_text()
        self.assertIn(run.name + "-a", calls)
        names = [word for word in calls.split() if word.startswith(PREFIX + "-")]
        self.assertTrue(names)
        self.assertTrue(all(name.startswith(run.name + "-") for name in names))
        self.assertNotIn("volume rm -f", calls)
        self.assertNotIn("network rm -f", calls)

    def test_swapping_directories_invalidates_the_record(self):
        first, second = self.new(), self.new()
        marker = first / ".owner"
        marker.write_bytes((second / ".owner").read_bytes())
        self.assertNotEqual(self.call("make", "clean", RUN=first.name).returncode, 0)
        self.assertFalse(self.log.read_text())
        self.assertTrue(second.exists())

    def test_remove_by_confirmed_container_id_and_ignore_nearby_names(self):
        directory = self.new()
        runtime = self.root / "docker"
        runtime.write_text(
            '#!/bin/sh\necho "$*" >> "$LOG"\n'
            'case "$1 $2" in\n'
            '  "container ls") printf "%s\\n" "$RUN-a" "$RUN-b-extra" "unrelated" ;;\n'
            '  "container inspect") echo "$IDENTITY /$RUN-a" ;;\n'
            '  "volume ls") printf "%s\\n" "$RUN-a-data" "other" ;;\n'
            '  "network ls") printf "%s\\n" "$RUN-link" "$RUN-other" ;;\n'
            "esac\n"
        )
        failed = self.call("make", "clean", RUN=directory.name, IDENTITY="abc")
        self.assertNotEqual(failed.returncode, 0)
        self.assertNotIn("rm ", self.log.read_text())
        self.assertTrue(directory.is_dir())
        cid = "a" * 64
        passed = self.call("make", "clean", RUN=directory.name, IDENTITY=cid)
        self.assertEqual(passed.returncode, 0, passed.stderr)
        commands = self.log.read_text().splitlines()
        self.assertIn("rm -f -v " + cid, commands)
        self.assertIn("volume rm " + directory.name + "-a-data", commands)
        self.assertIn("network rm " + directory.name + "-link", commands)
        self.assertNotIn("extra", self.log.read_text())
        self.assertNotIn("other", self.log.read_text())
        self.assertFalse(directory.exists())
        self.preserved()

    def test_bundle_uses_a_private_image_name(self):
        result = self.call("bash", "-uc", '. test/lib.sh; echo "$RIG"; sandbox_image')
        name = result.stdout.splitlines()[0]
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.splitlines()[-1], f"localhost/{name}:offline")
        self.assertIn(" localhost/" + name + ":offline", self.log.read_text())

    def install_unit(self, collision=False):
        manager = self.root / "systemctl"
        manager.write_text('#!/bin/sh\necho "manager $*" >> "$LOG"\n[ "$2" != cat ]\n')
        manager.chmod(0o700)
        result = self.call(
            "bash",
            "-uc",
            """. test/lib.sh
trap - EXIT
mkdir -p "$WORK/quadlet" "$HOME/.config/containers/systemd"
name="$RIG-b"
echo '[Container]' > "$WORK/quadlet/$name.container"
if [ "$COLLIDE" = 1 ]; then
  echo original > "$HOME/.config/containers/systemd/$name.container"
fi
echo "$WORK"
python3 test/sandbox.py link "$WORK" "$$" "$name"
rc=$?
exit "$rc"
""",
            COLLIDE=str(int(collision)),
            **{TOOL.upper() + "_RUNTIME": "podman"},
        )
        directory = Path(result.stdout.splitlines()[0])
        self.assertEqual(result.returncode, int(collision), result.stderr)
        target = self.root / ".config/containers/systemd" / (directory.name + "-b.container")
        return directory, target

    def test_keeper_stops_before_the_server_it_can_reactivate(self):
        directory, target = self.install_unit()
        keeper = target.with_name(target.stem + "-keeper.container")
        source = directory / "quadlet" / keeper.name
        source.write_text("[Container]\n")
        source.with_suffix(".link").write_text(str(keeper))
        keeper.symlink_to(source)
        result = self.call("make", "clean", RUN=directory.name)
        self.assertEqual(result.returncode, 0, result.stderr)
        log = self.log.read_text()
        self.assertLess(log.index(f"stop {keeper.stem}.service"), log.index(f"stop {target.stem}.service"))

    def test_interrupted_quadlet_is_removed_before_runtime_cleanup(self):
        directory, target = self.install_unit()
        self.assertTrue(target.is_symlink())
        result = self.call("make", "clean", RUN=directory.name)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse(os.path.lexists(target))
        log = self.log.read_text()
        self.assertIn(f"manager --user stop {target.stem}.service", log)
        self.assertIn(f"manager --user reset-failed {target.stem}.service", log)
        self.assertIn("manager --user daemon-reload", log)
        self.assertLess(log.index("manager --user stop"), log.index("container ls"))
        self.preserved()

    def test_unloaded_unit_can_be_cleaned_after_generator_failure(self):
        directory, target = self.install_unit()
        manager = self.root / "systemctl"
        manager.write_text(
            '#!/bin/sh\necho "manager $*" >> "$LOG"\ncase "$2" in stop) exit 5;; reset-failed) exit 1;; esac\n'
        )
        result = self.call("make", "clean", RUN=directory.name)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse(os.path.lexists(target))
        self.assertNotIn("manager --user reset-failed", self.log.read_text())
        self.preserved()

    def test_inactive_unit_does_not_have_a_failure_to_reset(self):
        directory, target = self.install_unit()
        manager = self.root / "systemctl"
        manager.write_text(
            '#!/bin/sh\necho "manager $*" >> "$LOG"\n'
            'case "$2" in is-failed|reset-failed) exit 1;; esac\n'
        )
        result = self.call("make", "clean", RUN=directory.name)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse(os.path.lexists(target))
        self.assertIn(f"manager --user is-failed {target.stem}.service", self.log.read_text())
        self.assertNotIn("reset-failed", self.log.read_text())
        self.preserved()

    def test_existing_unit_is_never_replaced_or_stopped(self):
        directory, target = self.install_unit(collision=True)
        self.assertEqual(self.call("make", "clean", RUN=directory.name).returncode, 0)
        self.assertEqual(target.read_text(), "original\n")
        self.assertNotIn("manager --user stop", self.log.read_text())
        self.preserved()

    def test_replaced_unit_is_never_stopped_or_dereferenced(self):
        directory, target = self.install_unit()
        target.unlink()
        target.symlink_to(self.sentinel)
        result = self.call("make", "clean", RUN=directory.name)
        self.assertNotEqual(result.returncode, 0)
        self.assertNotIn("manager --user stop", self.log.read_text())
        self.assertNotIn("container ls", self.log.read_text())
        self.assertTrue(target.is_symlink())
        self.assertTrue(directory.is_dir())
        self.preserved()

    def test_changed_config_home_cannot_hide_an_active_unit(self):
        directory, target = self.install_unit()
        result = self.call("make", "clean", RUN=directory.name, XDG_CONFIG_HOME=str(self.root / "other"))
        self.assertNotEqual(result.returncode, 0)
        self.assertTrue(target.is_symlink())
        self.assertTrue(directory.is_dir())
        self.assertNotIn("container ls", self.log.read_text())
        self.preserved()

    def test_restart_while_original_shell_is_active_is_refused(self):
        command = '. test/lib.sh; make clean RUN="$RIG" >/dev/null 2>&1 && exit 1; test -d "$WORK"'
        result = self.call("bash", "-uc", command, KEEP="1")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.preserved()


if __name__ == "__main__":
    unittest.main()
