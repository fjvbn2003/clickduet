"""Every answer of `serve`, over real sockets on loopback. No container runtime is needed."""
import argparse
import contextlib
import json
import os
import re
import runpy
import signal
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

CLI = Path(__file__).resolve().parents[1] / "bin" / "clickduet"
tool = runpy.run_path(str(CLI))
GLOBALS = tool["cmd_serve"].__globals__
PATHS = ("/lead", "/write", "/read", "/read-stale")
OPEN, SHUT = [200] * 4, [503] * 4


def node(number, role, epoch=1, **change):
    f = dict(node=number, role=role, epoch=epoch, marks=[], keeper=True, loading=False, same=True, blocked=0, delay=0)
    f.update(change)
    return f


def peer(number, role, epoch=1):
    return dict(node=number, role=role, epoch=epoch)


class Served(unittest.TestCase):
    def setUp(self):
        self.args = argparse.Namespace(name="n", conf=None, interval=1, stale_after=10, max_lag_seconds=59, timeout=1)
        self.watch = tool["RoleWatch"](self.args)
        self.set("local", node(1, "lead"))
        self.set("peer", peer(2, "follow"))
        self.listener = tool["open_listener"]("127.0.0.1", 0)
        self.address = self.listener.getsockname()
        self.thread = threading.Thread(target=tool["http_loop"],
                                       args=(self.listener, self.watch.state, self.watch.stop))
        self.thread.start()
        self.addCleanup(self.finish)

    def finish(self):
        self.watch.stop.set()
        self.thread.join(5)
        self.assertFalse(self.thread.is_alive())

    def set(self, side, f, age=0.0, gap=False):
        self.watch.record(side, f, time.monotonic() - age, gap)

    def raw(self, data, timeout=8):
        with socket.create_connection(self.address, timeout) as s:
            s.sendall(data)
            out = b""
            while True:
                chunk = s.recv(65536)
                if not chunk:
                    return out
                out += chunk

    def get(self, path, method="GET"):
        reply = self.raw(("%s %s HTTP/1.0\r\n\r\n" % (method, path)).encode())
        head, body = reply.decode("ascii").split("\r\n\r\n", 1)
        return int(head.split(" ")[1]), head, body

    def expect(self, codes, reasons=""):
        """CODES in the order of PATHS. REASONS is what /write says, or /lead when /write is open."""
        got = [self.get(path) for path in PATHS]
        self.assertEqual([g[0] for g in got], codes, got)
        if reasons:
            self.assertEqual(got[0 if codes[1] == 200 else 1][2], "no: %s\n" % reasons)


class Decisions(Served):
    def test_a_healthy_pair_from_both_sides(self):
        self.expect(OPEN)
        self.set("local", node(2, "follow"))
        self.set("peer", peer(1, "lead"))
        self.expect([503, 200, 200, 200], "not_lead")

    def test_nothing_is_open_before_the_first_answers(self):
        watch = self.watch
        watch.last["local"] = watch.answered["local"] = (None, None)
        self.expect(SHUT, "local_unavailable")
        self.set("local", node(1, "lead"))
        watch.last["peer"] = watch.answered["peer"] = (None, None)
        self.expect(SHUT, "peer_unchecked")

    def test_a_superseded_lead_gets_no_client_although_its_tables_are_writable(self):
        self.set("peer", peer(2, "lead", 2))
        self.expect(SHUT, "superseded")
        # The peer falls silent. It was promoted all the same, so its age does not matter.
        self.set("peer", None)
        self.expect(SHUT, "superseded")
        self.watch.answered["peer"] = (peer(2, "lead", 2), time.monotonic() - 1000)
        self.expect(SHUT, "superseded")
        # After `rejoin` this node is at the epoch of the peer.
        self.set("local", node(1, "follow", 2))
        self.expect([503, 200, 200, 200], "not_lead")

    def test_the_promoted_node_stays_open_when_the_old_lead_returns(self):
        self.set("local", node(2, "lead", 2))
        self.set("peer", peer(1, "lead", 1))
        self.expect(OPEN)

    def test_two_leads_of_one_epoch_are_both_refused(self):
        self.set("peer", peer(2, "lead"))
        self.expect(SHUT, "split_brain")
        # One lost probe does not open this node again. Only an old answer does.
        self.set("peer", None)
        self.expect(SHUT, "split_brain")
        self.watch.answered["peer"] = (peer(2, "lead"), time.monotonic() - 11)
        self.expect(OPEN)

    def test_a_lost_follow_does_not_close_the_lead(self):
        self.set("peer", None)
        self.expect(OPEN)

    def test_a_follow_without_a_lead_only_answers_reads_of_unknown_age(self):
        self.set("peer", peer(1, "lead"))
        self.set("local", node(2, "follow", keeper=False, delay=None))
        self.set("peer", None)
        self.expect([503, 503, 503, 200], "keeper_unavailable")
        self.set("local", node(2, "follow", keeper=False, blocked=3, delay=None))
        self.expect([503, 503, 503, 200], "keeper_unavailable tables_read_only")

    def test_a_table_without_its_session_closes_inserts_and_current_reads(self):
        self.set("local", node(1, "lead", blocked=1, delay=None))
        self.expect([503, 503, 503, 200], "tables_read_only")

    def test_an_unfinished_operation(self):
        # The data of a half promoted follow is whole. That of a half finished rejoin is not.
        self.set("peer", peer(1, "lead"))
        self.set("local", node(2, "lead", 2, marks=["promotion_unfinished"]))
        self.set("peer", None)
        self.expect([503, 503, 503, 200], "promotion_unfinished")
        for mark in ("rejoin_unfinished", "not_joined"):
            self.set("local", node(2, "follow", marks=[mark]))
            self.expect(SHUT, mark)

    def test_a_server_that_does_not_run_what_the_state_file_says(self):
        self.set("local", node(1, "lead", same=False))
        self.expect([503, 503, 503, 200], "state_mismatch")

    def test_tables_that_are_not_loaded_yet(self):
        self.set("local", node(1, "lead", loading=True, delay=None))
        self.expect(SHUT, "tables_missing")

    def test_the_lag_limit_only_closes_current_reads(self):
        self.set("local", node(1, "lead", delay=59))
        self.expect(OPEN)
        self.set("local", node(1, "lead", delay=60))
        self.expect([200, 200, 503, 200])
        self.assertEqual(self.get("/read")[2], "no: lag_exceeded\n")
        self.args.max_lag_seconds = 60
        self.expect(OPEN)

    def test_the_peer_address_must_not_lead_back_to_this_node(self):
        self.set("peer", peer(1, "lead"))
        self.expect(SHUT, "node_identity")
        # Its epoch says nothing about the other node.
        self.set("peer", peer(1, "lead", 7))
        self.set("peer", peer(2, "follow"))
        self.expect(OPEN)

    def test_stale_and_failed_answers(self):
        self.set("local", node(1, "lead"), age=9)
        self.expect(OPEN)
        self.set("local", node(1, "lead"), age=10.5)
        self.expect(SHUT, "local_stale")
        self.set("local", None)
        self.expect(SHUT, "local_unavailable")

    def test_the_age_does_not_follow_the_wall_clock(self):
        with mock.patch.object(time, "time", return_value=0):
            self.expect(OPEN)

    def test_a_node_that_was_away_asks_its_peer_before_it_opens(self):
        self.set("local", None, gap=True)
        self.set("local", node(1, "lead"))
        self.expect(SHUT, "peer_unchecked")
        self.set("peer", None)              # asked, and nobody answered: a lost follow must not close the lead
        self.expect(OPEN)
        self.set("local", None)             # one lost probe is not a gap
        self.set("local", node(1, "lead"))
        self.expect(OPEN)

    def test_a_suspended_serve_asks_the_peer_before_it_opens(self):
        # serve or its host was stopped for longer than --stale-after. No probe failed, the answers only got old.
        for side, f in (("local", node(1, "lead")), ("peer", peer(2, "follow"))):
            self.watch.last[side] = self.watch.answered[side] = (f, time.monotonic() - 11)
        self.watch.up_since = time.monotonic() - 60
        self.expect(SHUT, "local_stale")
        self.set("local", node(1, "lead"))
        self.expect(SHUT, "peer_unchecked")
        self.set("peer", peer(2, "lead", 2))        # promoted meanwhile
        self.expect(SHUT, "superseded")

    def test_state_is_complete_and_holds_no_names(self):
        code, head, body = self.get("/state")
        self.assertEqual(code, 200)
        self.assertIn("Content-Type: application/json", head)
        state = json.loads(body)
        self.assertEqual((state["schema"], state["tool"], state["lag_seconds"]), (1, "clickduet", 0))
        self.assertEqual((state["nodes"]["local"]["role"], state["nodes"]["local"]["epoch"]), ("lead", 1))
        self.assertEqual(state["nodes"]["peer"]["role"], "follow")
        self.assertLess(state["nodes"]["local"]["age_seconds"], 5)
        self.assertEqual(state["read_stale"], {"ready": True, "reasons": []})
        self.assertEqual(set(state), {"schema", "tool", "nodes", "lag_seconds", "read_only_tables", "lead", "write",
                                      "read", "read_stale"})
        # ClickHouse reports a delay of 0 on a node that is cut off. Nobody knows the real one.
        self.set("local", node(2, "follow", keeper=False, blocked=2, delay=None))
        state = json.loads(self.get("/state")[2])
        self.assertEqual((state["lag_seconds"], state["read_only_tables"]), (None, 2))
        self.set("local", None)
        self.assertEqual(self.get("/state")[0], 200)


class Http(Served):
    def test_head_and_options_answer_like_get(self):
        self.set("local", node(1, "lead", delay=60))
        for path, code in (("/lead", 200), ("/read", 503)):
            for method in ("GET", "HEAD", "OPTIONS"):
                status, head, body = self.get(path, method)
                self.assertEqual(status, code)
                self.assertEqual(body == "", method == "HEAD")
                length = int(re.search(r"Content-Length: (\d+)", head).group(1))
                self.assertGreater(length, 0)
                self.assertEqual("Allow: GET, HEAD, OPTIONS" in head, method == "OPTIONS")

    def test_paths_and_methods(self):
        for path in ("/", "/lead/", "/LEAD", "/state.json", "/health", "http://x/lead"):
            self.assertEqual(self.get(path)[0], 404)
        self.assertEqual(self.get("/lead?from=haproxy")[0], 200)
        for method in ("POST", "PUT", "DELETE", "get"):
            status, head, _ = self.get("/lead", method)
            self.assertEqual(status, 405)
            self.assertIn("Allow: GET, HEAD, OPTIONS", head)
        self.assertEqual(self.get("/nowhere", "POST")[0], 404)
        self.assertTrue(self.raw(b"POST /lead HTTP/1.1\r\nContent-Length: 30000\r\n\r\n" + b"x" * 30000)
                        .startswith(b"HTTP/1.1 405 "))

    def test_malformed_requests(self):
        for data in (b"\r\n\r\n", b"GET\r\n\r\n", b"GET /lead\r\n\r\n", b"GET  /lead HTTP/1.1\r\n\r\n",
                     b"GET /lead HTTP/2.0\r\n\r\n", b"\x16\x03\x01\x02\r\n\r\n", b"GET /\xff HTTP/1.1\r\n\r\n",
                     b"GET /lead HTTP/1.1\nX: y\r\n\r\n"):
            self.assertTrue(self.raw(data).startswith(b"HTTP/1.1 400 "), data)
        self.assertEqual(self.get("/lead")[0], 200)

    def test_an_oversized_request_is_refused(self):
        for data in (b"GET /" + b"a" * 20000, b"GET /lead HTTP/1.1\r\nX: " + b"a" * 9000 + b"\r\n\r\n",
                     b"GET /lead HTTP/1.1\r\n" + b"A: b\r\n" * 3000):
            self.assertTrue(self.raw(data).startswith(b"HTTP/1.1 431 "))

    def test_a_slow_header_does_not_extend_its_own_deadline(self):
        with mock.patch.dict(GLOBALS, REQUEST_SECONDS=0.6):
            began = time.monotonic()
            with socket.create_connection(self.address, 5) as s:
                with contextlib.suppress(OSError):
                    for _ in range(20):
                        s.sendall(b"G")
                        time.sleep(0.1)
                reply = s.recv(100)
            self.assertTrue(reply.startswith(b"HTTP/1.1 408 "))
            self.assertLess(time.monotonic() - began, 4)

    def test_connections_above_the_limit_are_closed_and_the_slots_come_back(self):
        self.finish()
        self.watch.stop.clear()
        with mock.patch.dict(GLOBALS, MAX_CONNECTIONS=2, REQUEST_SECONDS=1):
            self.listener = tool["open_listener"]("127.0.0.1", 0)
            self.address = self.listener.getsockname()
            self.thread = threading.Thread(target=tool["http_loop"],
                                           args=(self.listener, self.watch.state, self.watch.stop))
            self.thread.start()
            with socket.create_connection(self.address, 5), socket.create_connection(self.address, 5):
                time.sleep(0.3)
                with socket.create_connection(self.address, 5) as third:
                    try:
                        self.assertEqual(third.recv(10), b"")
                    except ConnectionResetError:
                        pass
            for _ in range(20):
                try:
                    if self.get("/lead")[0] == 200:
                        break
                except (OSError, ValueError, IndexError):
                    pass
                time.sleep(0.2)
            else:
                self.fail("the slots were not released")
            self.finish()

    def test_a_request_never_starts_a_probe(self):
        with mock.patch.dict(GLOBALS, local_facts=mock.Mock(side_effect=AssertionError("probe"))), \
             mock.patch.object(subprocess, "Popen", side_effect=AssertionError("process")):
            for _ in range(20):
                self.assertEqual(self.get("/lead")[0], 200)

    def test_ipv6_literal(self):
        try:
            listener = tool["open_listener"]("::1", 0)
        except OSError:
            self.skipTest("no IPv6 loopback here")
        self.addCleanup(listener.close)
        self.assertEqual(listener.family, socket.AF_INET6)


class Probe(unittest.TestCase):
    """One probe of this node, from the rows of the client to the facts."""

    def setUp(self):
        self.st = dict(name="n", runtime="docker", node=2, role="follow", epoch=3, keeper_port=9181)
        self.keeper = True
        self.macros = [["macro", "duet_node", "2"], ["macro", "duet_role", "follow"], ["macro", "duet_epoch", "3"]]
        self.looks = [self.look()]
        self.sql = mock.Mock(side_effect=lambda *a, **k: self.looks.pop(0) if len(self.looks) > 1 else self.looks[0])

    def look(self, expected=3, present=3, canary=1, delay=4, blocked=()):
        return self.macros + [["tables", str(expected), str(present), str(canary), str(delay)]] + \
            [["blocked", "app", name.split("/")[0], name] for name in blocked]       # NAME/VERSION stands for the uuid

    def facts(self):
        with mock.patch.dict(GLOBALS, check_state=lambda args: self.st, keeper_has_leader=lambda st: self.keeper,
                             sql=self.sql), mock.patch("time.sleep"):
            return tool["local_facts"](argparse.Namespace(name="n", timeout=3))

    def test_a_healthy_node(self):
        self.assertEqual(self.facts(), node(2, "follow", 3, delay=4))
        self.assertEqual(self.sql.call_count, 1)

    def test_the_time_limit_reaches_the_client_in_the_container(self):
        self.facts()
        options = self.sql.call_args.kwargs if hasattr(self.sql.call_args, "kwargs") else self.sql.call_args[1]
        text = " ".join(options["extra"])
        for option in ("--handshake_timeout_ms 3000", "--receive_timeout 3", "--max_execution_time 3", "--log_queries 0"):
            self.assertIn(option, text)
        # The client ends by itself before the runtime command is killed.
        self.assertGreater(options["timeout"], 6)

    def test_a_table_that_is_being_created_does_not_close_the_node(self):
        self.looks = [self.look(blocked=["new"], delay=1798233600), self.look(blocked=["newer"], delay=0)]
        self.assertEqual(self.facts(), node(2, "follow", 3))
        self.looks = [self.look(blocked=["t/1"]), self.look(blocked=["t/2"])]      # dropped and created again
        self.assertEqual(self.facts()["blocked"], 0)
        self.looks = [self.look(expected=4), self.look()]
        self.assertFalse(self.facts()["loading"])

    def test_a_table_that_stays_read_only_does(self):
        self.looks = [self.look(blocked=["new", "broken"]), self.look(blocked=["broken"])]
        f = self.facts()
        self.assertEqual((f["blocked"], f["delay"]), (1, None))

    def test_a_missing_canary_or_table_means_not_loaded(self):
        for change in (dict(canary=0), dict(expected=4)):
            self.looks = [self.look(**change)]
            self.assertTrue(self.facts()["loading"], change)

    def test_without_a_keeper_session_the_delay_is_unknown_and_nothing_is_asked_twice(self):
        for self.keeper in (False, None):
            self.sql.reset_mock()
            self.looks = [self.look(blocked=["t", "u"], delay=0)]
            f = self.facts()
            self.assertEqual((f["keeper"], f["blocked"], f["delay"]), (False, 2, None))
            self.assertEqual(self.sql.call_count, 1)

    def test_marks_and_the_saved_role(self):
        self.st.update(role="lead", epoch=4, recovering=True)
        f = self.facts()
        self.assertEqual((f["marks"], f["same"], f["role"], f["epoch"]), (["promotion_unfinished"], False, "follow", 3))
        self.st.update(rejoining=True, needs_lead=True)
        self.assertEqual(len(self.facts()["marks"]), 3)

    def test_no_state_or_a_server_that_clickduet_did_not_start_is_no_answer(self):
        self.macros = []
        self.looks = [self.look()]
        self.assertIsNone(self.facts())
        self.st = None
        self.assertIsNone(self.facts())

    def test_a_damaged_state_file_is_no_state(self):
        with tempfile.TemporaryDirectory() as d:
            args = argparse.Namespace(name="n", conf=d, cmd="serve")
            self.assertIsNone(tool["check_state"](args))
            for text, good in (("{", False), (json.dumps(dict(self.st, role="none")), False), (json.dumps(self.st), True)):
                Path(d, "state.json").write_text(text)
                self.assertEqual(bool(tool["check_state"](args)), good, text)


class Poller(unittest.TestCase):
    def setUp(self):
        self.lines = []
        self.say = self.lines.append

    def watch(self, local, other):
        args = argparse.Namespace(name="n", interval=0.05, stale_after=0.5, max_lag_seconds=59)
        watch = tool["RoleWatch"](args)
        threads = [threading.Thread(target=watch.poll, args=(side,)) for side in ("local", "peer")]
        patch = mock.patch.dict(GLOBALS, local_facts=local, peer_look=other, say=self.say)
        patch.start()
        for t in threads:
            t.start()

        def finish():
            watch.stop.set()
            for t in threads:
                t.join(5)
            patch.stop()
        self.addCleanup(finish)
        return watch

    def test_a_peer_that_hangs_neither_ages_this_node_nor_piles_up_probes(self):
        release, running, peak = threading.Event(), [], []

        def other(args):
            if not peak:
                peak.append(0)
                return peer(2, "follow")
            running.append(1)
            peak.append(len(running))
            release.wait(3)
            running.pop()
        watch = self.watch(lambda args: node(1, "lead"), other)
        self.addCleanup(release.set)
        time.sleep(1)
        self.assertTrue(watch.state()["lead"]["ready"], watch.state())
        self.assertEqual(max(peak), 1)

    def test_a_local_probe_that_hangs_makes_the_last_answer_stale(self):
        release, calls = threading.Event(), []

        def local(args):
            calls.append(1)
            if len(calls) > 3:
                release.wait(3)
            return node(1, "lead")
        watch = self.watch(local, lambda args: peer(2, "follow"))
        self.addCleanup(release.set)
        time.sleep(0.3)
        self.assertTrue(watch.state()["lead"]["ready"])
        time.sleep(0.6)
        self.assertEqual(watch.state()["lead"]["reasons"], ["local_stale"])

    def order(self, *replies):
        """Poll this node once per item of REPLIES: P for each probe, w for each wait, G where a gap was recorded."""
        order, left = [], list(replies)

        def local(args):
            order.append("P")
            f = left.pop(0)
            if isinstance(f, Exception):
                raise f
            return f
        watch = tool["RoleWatch"](argparse.Namespace(name="n", interval=1, stale_after=3, max_lag_seconds=59))
        watch.stop = mock.Mock(is_set=lambda: not left, wait=lambda seconds: order.append("w"))
        record = watch.record

        def recorded(side, f, began, gap=False):
            if gap:
                order.append("G")
            record(side, f, began, gap)
        watch.record = recorded
        with mock.patch.dict(GLOBALS, local_facts=local, say=self.say):
            watch.poll("local")
        return "".join(order)

    def test_a_lost_probe_is_repeated_at_once_and_only_once(self):
        up, cut = node(1, "lead"), node(1, "lead", keeper=False)
        self.assertEqual(self.order(up, None, up, up), "PwPPwPw")
        self.assertEqual(self.order(up, KeyError("bug"), up), "PwPPw")
        # While a node is down it is asked once per interval. After an answer the next loss is repeated again.
        self.assertEqual(self.order(up, None, None, None, up, None, up), "PwPPGwPGwPwPPw")
        # A lost Keeper session is repeated too, but it is not a gap: the server did answer.
        self.assertEqual(self.order(up, cut, up, cut, cut, cut, up), "PwPPwPPwPwPw")

    def test_a_node_without_a_keeper_is_not_closed_for_an_interval_by_one_lost_probe(self):
        cut = node(2, "follow", keeper=False)
        self.assertEqual(self.order(cut, cut, None, cut, cut), "PPwPPwPw")
        # Two kinds of loss in turn never lead to probes without a pause.
        self.assertEqual(self.order(None, cut, None, cut, None, cut), "PPwPPwPPw")

    def test_no_old_answer_is_given_while_a_lost_probe_is_repeated(self):
        repeated, release, calls = threading.Event(), threading.Event(), []

        def local(args):
            calls.append(1)
            if len(calls) == 1:
                return node(1, "lead")
            if len(calls) == 2:
                return None
            repeated.set()
            release.wait(3)
            return node(1, "follow")        # the role changed meanwhile
        watch = self.watch(local, lambda args: None)
        self.addCleanup(release.set)
        self.assertTrue(repeated.wait(3))
        self.assertEqual(watch.state()["lead"]["reasons"], ["local_unavailable"])
        release.set()
        time.sleep(0.2)
        self.assertEqual(watch.state()["lead"]["reasons"], ["not_lead"])

    def test_a_broken_probe_or_log_does_not_end_the_polling(self):
        replies = [KeyError("bug"), node(1, "lead")]

        def local(args):
            r = replies.pop(0) if len(replies) > 1 else replies[0]
            if isinstance(r, Exception):
                raise r
            return r

        def say(line):
            self.lines.append(line)
            raise BrokenPipeError()
        self.say = say
        watch = self.watch(local, lambda args: None)
        time.sleep(0.4)
        self.assertTrue(watch.state()["lead"]["ready"])
        self.assertLessEqual(len(self.lines), 5)        # only changes are logged


class CommandLine(unittest.TestCase):
    def test_addresses(self):
        parse = tool["listen_address"]
        self.assertEqual(parse("127.0.0.1:8009"), ("127.0.0.1", 8009))
        self.assertEqual(parse("[::1]:8009"), ("::1", 8009))
        self.assertEqual(parse("[fe80::1%eth0]:80"), ("fe80::1%eth0", 80))
        self.assertEqual(parse("server-1:80"), ("server-1", 80))
        for text in ("", "8009", ":8009", "::1:8009", "127.0.0.1", "[::1]", "a:0", "a:65536", "a b:80", "[x]:80"):
            with self.assertRaises(argparse.ArgumentTypeError, msg=text):
                parse(text)

    def run_cli(self, *options, **kw):
        return subprocess.run([sys.executable, "-B", str(CLI), "serve"] + list(options),
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=10, **kw)

    def test_refuses_limits_that_make_no_sense(self):
        for options in (("--interval", "0"), ("--interval", "nan"), ("--stale-after", "2"), ("--stale-after", "inf"),
                        ("--interval", "5", "--stale-after", "4"), ("--max-lag-seconds", "-1"), ("--listen", "::1:80"),
                        ("--stale-after", "3.9"), ("--interval", "5", "--stale-after", "9"),
                        ("--interval", "0.2", "--stale-after", "1.1")):
            p = self.run_cli(*options, env={"PATH": ""})
            self.assertEqual(p.returncode, 2, p.stderr)

    def test_accepts_the_smallest_limits(self):
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            s.listen(1)
            for options in (("--stale-after", "4"), ("--interval", "0.2", "--stale-after", "1.2"),
                            ("--interval", "0.64", "--stale-after", "1.64")):
                # The used port ends it, after the options were accepted.
                p = self.run_cli("--listen", "127.0.0.1:%d" % s.getsockname()[1], *options, env={"PATH": ""})
                self.assertIn(b"cannot listen", p.stderr)

    def test_a_used_port_is_an_error(self):
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            s.listen(1)
            p = self.run_cli("--listen", "127.0.0.1:%d" % s.getsockname()[1], env={"PATH": ""})
        self.assertEqual(p.returncode, 1)
        self.assertIn(b"cannot listen", p.stderr)

    def test_without_a_node_it_answers_503_and_stops_cleanly_on_sigterm(self):
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            port = s.getsockname()[1]
        with tempfile.TemporaryDirectory() as home:
            for number in (signal.SIGTERM, signal.SIGINT):
                p = subprocess.Popen([sys.executable, "-B", str(CLI), "serve", "--listen", "127.0.0.1:%d" % port], env={"PATH": "", "HOME": home},
                                     stdout=subprocess.PIPE, stderr=subprocess.PIPE)
                try:
                    for _ in range(100):
                        with contextlib.suppress(OSError):
                            with socket.create_connection(("127.0.0.1", port), 5) as c:
                                c.sendall(b"GET /read-stale HTTP/1.0\r\n\r\n")
                                self.assertIn(b" 503 ", c.recv(100))
                                break
                        time.sleep(0.05)
                    else:
                        self.fail("no answer")
                    p.send_signal(number)
                    out, err = p.communicate(timeout=8)
                finally:
                    if p.poll() is None:
                        p.kill()
                        p.communicate()
                self.assertEqual((p.returncode, err), (0, b""))
                self.assertIn(b"no usable state", out)
                self.assertIn(b"stopped", out)
            self.assertEqual(os.listdir(home), [])


if __name__ == "__main__":
    unittest.main()
