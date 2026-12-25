"""The files in examples/routing/ are what docs/routing.md shows, and test/routing.sh can still fill them in."""
import os
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "test"))
import balancer  # noqa: E402

# In the order in which the document shows them.
EXAMPLES = ("clickduet-serve.service", "haproxy.cfg")
DOCS = ("docs/routing.md", "docs/routing.ko.md")


def example(name):
    return (ROOT / "examples" / "routing" / name).read_text(encoding="utf-8")


class Documentation(unittest.TestCase):
    def test_both_languages_show_the_files(self):
        for doc in DOCS:
            text = (ROOT / doc).read_text(encoding="utf-8")
            blocks = re.findall(r"^```(?:ini|text)\n(.*?)^```$", text, re.S | re.M)
            self.assertEqual(len(blocks), len(EXAMPLES), doc)
            for name, block in zip(EXAMPLES, blocks):
                with self.subTest(doc=doc, example=name):
                    self.assertEqual(block, example(name))
                    self.assertIn("(../examples/routing/%s)" % name, text)

    def test_every_example_is_shown(self):
        self.assertEqual({p.name for p in (ROOT / "examples" / "routing").iterdir()}, set(EXAMPLES))


class Replacements(unittest.TestCase):
    """The patterns of test/routing.sh, so that a changed example fails here and not first in CI."""

    def patterns(self, name):
        script = (ROOT / "test" / "routing.sh").read_text(encoding="utf-8")
        call = re.search(r"fill \$EX/%s (.*?)\) \|\|" % re.escape(name), script, re.S).group(1)
        return re.findall(r'"([^"]*=>[^"]*\*\d)"', call)

    def test_they_hit_as_often_as_the_script_says(self):
        for name, count in zip(EXAMPLES, (2, 5)):
            with self.subTest(example=name):
                patterns = self.patterns(name)
                self.assertEqual(len(patterns), count)
                balancer.fill(example(name), patterns)

    def test_no_documentation_address_is_left_for_haproxy_and_systemd(self):
        for name in EXAMPLES:
            self.assertNotIn("192.0.2.", balancer.fill(example(name), self.patterns(name)))

    def test_a_changed_example_is_refused(self):
        with self.assertRaises(ValueError):
            balancer.fill(example("haproxy.cfg"), ["192.0.2.11:8123=>x*2"])


class Judgement(unittest.TestCase):
    """What the clients of test/routing.sh saw decides over pass and fail."""

    def test_a_move_without_a_way_back(self):
        rows = [(0, 1, "a"), (10, 11, "a"), (20, 21, "closed"), (30, 31, "a:242"), (40, 41, "b"), (50, 51, "b")]
        good, text = balancer.moved(rows, 5, "a", "b")
        self.assertTrue(good)
        self.assertIn("gap 30 ms", text)
        self.assertIn("a:242 1 times, closed 1 times", text)

    def test_a_write_on_the_old_side_afterwards_fails(self):
        self.assertFalse(balancer.moved([(0, 1, "a"), (10, 11, "b"), (20, 21, "a")], 0, "a", "b")[0])

    def test_no_write_on_the_new_side_fails(self):
        self.assertFalse(balancer.moved([(0, 1, "a"), (10, 11, "closed")], 0, "a", "b")[0])

    def test_silence_is_not_a_refusal(self):
        with tempfile.TemporaryDirectory() as directory:
            log = os.path.join(directory, "clients.log")
            for text, expected in (("", 1), ("5 6 closed\n", 0), ("5 6 closed\n7 8 a\n", 1), ("1 2 a\n5 6 closed\n", 0)):
                with open(log, "w") as f:
                    f.write(text)
                self.assertEqual(self.quiet(balancer.cmd_accepted, log, "4"), expected, text)

    def test_time_away_from_200(self):
        rows = [(0, ["a", "both", "both", "both"]), (1000, ["none", "a", "a", "a"]), (1200, ["a", "a", "a", "a"]),
                (5000, ["b", "b", "b", "b"])]
        lead = balancer.spans(rows, 500, 6000, "/lead", "a")
        self.assertEqual(lead, [(500, 1000), (1200, 5000)])
        self.assertEqual(balancer.longest_gap(lead, 500, 6000), 1000)
        self.assertEqual(balancer.longest_gap(balancer.spans(rows, 500, 5000, "/write", "a"), 500, 5000), 0)
        # A node that never answered 200 was away all the time, and an empty log proves nothing.
        self.assertEqual(balancer.longest_gap(balancer.spans([], 0, 9, "/lead", "a"), 0, 9), 9)
        with tempfile.TemporaryDirectory() as directory:
            log = os.path.join(directory, "watch.log")
            for text, kept, never in (("", 1, 1), ("%d b b b b\n" % (balancer.ms() - 5000), 1, 0),
                                      ("%d a a a a\n" % (balancer.ms() - 5000), 0, 1)):
                with open(log, "w") as f:
                    f.write(text)
                since = balancer.ms() - 4000
                self.assertEqual(self.quiet(balancer.cmd_kept, log, since, "/lead", "a"), kept, text)
                self.assertEqual(self.quiet(balancer.cmd_never, log, since, "/lead", "a"), never, text)

    def quiet(self, command, *args):
        with mock.patch("builtins.print"):
            return command(*args)


class Script(unittest.TestCase):
    def test_an_unknown_part_starts_nothing(self):
        out = subprocess.run(["bash", str(ROOT / "test" / "routing.sh"), "nginx"],
                             stdout=subprocess.PIPE, stderr=subprocess.PIPE, universal_newlines=True, timeout=10)
        self.assertEqual((out.returncode, out.stdout), (2, ""), out.stderr)


if __name__ == "__main__":
    unittest.main()
