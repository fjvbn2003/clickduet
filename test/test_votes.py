"""A Keeper health reply and a write result answer different questions."""

import subprocess
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def valid(*fields):
    result = subprocess.run(
        ["bash", "-cu", '. test/probes/votes.sh && validate_votes "$@"', "vote-test", *fields],
        capture_output=True,
        stdin=subprocess.DEVNULL,
        cwd=ROOT,
    )
    if result.stderr or result.returncode not in (0, 1):
        raise AssertionError(result.stderr)
    return result.returncode == 0


class VoteChecks(unittest.TestCase):
    def test_two_voters_stall_and_the_old_value_returns(self):
        data = ["voter", "participant participant", "imok", "session_timeout", "v1", "v1", "v3", "v3"]
        self.assertTrue(valid(*data))
        for i, value in enumerate(
            ("leader", "participant learner", "", "failed", "v2", "v2", "v1", "v1")
        ):
            with self.subTest(i=i):
                self.assertFalse(valid(*data[:i], value, *data[i + 1 :]))
        self.assertTrue(valid(*data[:3], "session_rejected", *data[4:]))
        for other in ("ack", "authentication", "", "timeout", "container_exit"):
            self.assertFalse(valid(*data[:3], other, *data[4:]))

    def test_single_voter_commits_and_learner_must_catch_up(self):
        data = ["learner", "participant learner", "imok", "ack", "v2", "v2", "v3", "v3"]
        self.assertTrue(valid(*data))
        for i, value in enumerate(
            ("voter", "participant participant", "", "failed", "v1", "v1", "v2", "v2")
        ):
            with self.subTest(i=i):
                self.assertFalse(valid(*data[:i], value, *data[i + 1 :]))

    def test_no_session_requires_a_qualifying_server_reply(self):
        good = "Code: 209. DB::NetException: Timeout exceeded while reading from socket (peer: 127.0.0.1:9181, local: 127.0.0.1:12, 5000 ms): while receiving handshake from ZooKeeper. (SOCKET_TIMEOUT)"
        refused = "Code: 999. Coordination::Exception: Keeper server rejected the connection during the handshake."
        for message, ok in (
            (refused, True),
            (refused.replace("handshake", "authentication"), False),
            ("Code: 999. Keeper is busy", False),
            (good, True),
            ("Code: 209. Error", False),
            ("container unavailable", False),
            (good.replace("handshake", "block"), False),
            ("", False),
        ):
            result = subprocess.run(
                [
                    "bash",
                    "-cu",
                    '. test/probes/votes.sh && session_failure "$1"',
                    "timeout-test",
                    message,
                ],
                capture_output=True,
                cwd=ROOT,
                stdin=subprocess.DEVNULL,
            )
            self.assertEqual(result.returncode, int(not ok), result.stderr)
            if ok:
                self.assertEqual(
                    result.stdout.strip(), b"session_timeout" if message == good else b"session_rejected"
                )

    def test_unknown_probe_fails_before_runtime_or_secret_creation(self):
        # Block an accidental runtime access if probe selection regresses.
        import os
        import tempfile

        with tempfile.TemporaryDirectory() as scratch:
            result = subprocess.run(
                ["bash", "test/probes/keeper-learner.sh", "unknown"],
                env=dict(os.environ, CLICKDUET_RUNTIME="disabled", CLICKDUET_TEST_DIR=scratch),
                stdin=subprocess.DEVNULL,
                capture_output=True,
                cwd=ROOT,
                timeout=4,
            )
            self.assertEqual(result.returncode, 2)
            self.assertNotIn(b"Test run", result.stderr)
            self.assertEqual(list(Path(scratch).iterdir()), [])


if __name__ == "__main__":
    unittest.main()
