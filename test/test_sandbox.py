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
