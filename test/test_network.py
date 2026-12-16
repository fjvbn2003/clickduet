"""Fail before any node starts on a Podman test LAN without local name resolution."""
import os
from pathlib import Path
import subprocess
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[1]


class TestNetwork(unittest.TestCase):
    def exercise(self, a, b, runtime="podman"):
        with tempfile.TemporaryDirectory() as tmp:
            env = {
                "PATH": os.environ["PATH"], "HOME": tmp, "CLICKDUET_RUNTIME": runtime,
                "LAN_A": a, "LAN_B": b,
            }
            # No daemon, host network, actual sandbox, credentials or outside test directory.
            return subprocess.run(["bash", "-uc", r"""
python3() {
    case "$2" in
        new) echo "$HOME/trial" ;;
        finish) : ;;
        *) return 2 ;;
    esac
}
podman() {
    [[ $1 == network && $2 == inspect ]] || return 2
    case "${!#}" in
        trial-lan-a) echo "$LAN_A" ;;
        trial-lan-b) echo "$LAN_B"; [[ "$LAN_B" != error ]] ;;
        *) return 3 ;;
    esac
}
docker() { [[ $1 == version ]] && echo 1.48; }
. test/lib.sh
rig_down() { :; }
net_create() { :; }
node_up() { echo "starting $1" >&2; }
wait_healthy() { :; }
mkdir -p "$WORK"
echo sample > "$WORK/secret"
rig_up
"""], cwd=str(ROOT), env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, universal_newlines=True)

    def test_both_local_networks_must_have_dns(self):
        for a, b, side in [("false", "true", "a"), ("true", "false", "b"),
                           ("true", "", "b"), ("true", "error", "b")]:
            with self.subTest(a=a, b=b):
                out = self.exercise(a, b)
                self.assertNotEqual(out.returncode, 0)
                self.assertNotIn("starting ", out.stderr)
                self.assertIn("trial-lan-" + side, out.stderr)
                self.assertIn("DNS", out.stderr)

    def test_ready_podman_networks_and_docker(self):
        for runtime in ("podman", "docker"):
            out = self.exercise("true", "true", runtime)
            self.assertEqual(out.returncode, 0, out.stderr)
            self.assertIn("starting a\nstarting b", out.stderr)


if __name__ == "__main__":
    unittest.main()
