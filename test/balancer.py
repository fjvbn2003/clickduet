#!/usr/bin/env python3
# SPDX-License-Identifier: MIT-0
"""Clients and stopwatches for test/routing.sh.

The clients here connect the way an application does: over HTTP to ClickHouse, through the balancer.

  balancer.py fill SRC DST "OLD=>NEW*COUNT"...  copy an example, replacing addresses and ports, each exactly COUNT times
  balancer.py answer SECONDS PATH CODE A         poll PATH at A (HOST:PORT) until it answers CODE
  balancer.py answers SECONDS PATH WANT A B      poll PATH on the `serve` at A and B until a, b, none or both answer 200
  balancer.py watch LOG A B                      who answers 200 on each path, logged at each change until LOG.stop exists
  balancer.py kept LOG SINCE PATH NODE           NODE answered 200 on PATH since SINCE, except for one lost probe
  balancer.py never LOG SINCE PATH NODE          NODE did not answer 200 on PATH since SINCE
  balancer.py until SECONDS KIND WANT PORT       new KIND (write or read) connections until each one ends as WANT
  balancer.py clients PORT LOG                   one new writing connection after another, logged until LOG.stop exists
  balancer.py hold PORT LOG                      one connection that stays open and writes, logged until it is closed
  balancer.py moved LOG SINCE OLD NEW            when the writes in a `clients` log moved from OLD to NEW
  balancer.py accepted LOG SINCE                 how many writes a `clients` log accepted after SINCE
  balancer.py event LOG SINCE WORD SECONDS       wait for a line of a `hold` log

Times are milliseconds since the epoch in the logs and since SINCE in the output.
Exit status 1 means that it did not happen; the output then says what was seen.
"""
import collections
import http.client
import os
import socket
import sys
import time

PATHS = ("/lead", "/write", "/read", "/read-stale")
NODES = {"n1": "a", "n2": "b"}
SETTINGS = "/?async_insert=0&insert_keeper_max_retries=0&max_execution_time=3"
STEADY = 3                  # seconds a result has to stay before it counts
BLINK = 1000                # milliseconds: the longest time that one lost and repeated probe may close a path


def ms():
    return int(time.time() * 1000)


def endpoint(text):
    host, port = text.rsplit(":", 1)
    return host.strip("[]"), int(port)


# ---------------------------------------------------------------- examples

def fill(text, changes):
    """TEXT with every "OLD=>NEW*COUNT" applied. Another number of hits means the example changed."""
    for change in changes:
        old, rest = change.split("=>", 1)
        new, count = rest.rsplit("*", 1)
        if text.count(old) != int(count):
            raise ValueError("%r is in the example %d times, not %s" % (old, text.count(old), count))
        text = text.replace(old, new)
    return text


def cmd_fill(source, target, *changes):
    with open(source, encoding="utf-8") as f:
        text = f.read()
    try:
        text = fill(text, changes)
    except ValueError as e:
        print("%s: %s" % (source, e))
        return 1
    with open(target, "w", encoding="utf-8") as f:
        f.write(text)
    return 0


# ---------------------------------------------------------------- HTTP answers

def status(address, path):
    host, port = endpoint(address)
    c = http.client.HTTPConnection(host, port, timeout=3)
    try:
        c.request("GET", path)
        return c.getresponse().status
    except (OSError, http.client.HTTPException):
        return 0
    finally:
        c.close()


def cmd_answer(seconds, path, code, address):
    t0 = time.monotonic()
    while True:
        got = status(address, path)
        if got == int(code):
            print(int((time.monotonic() - t0) * 1000))
            return 0
        if time.monotonic() - t0 > float(seconds):
            print("%s answered %s, 0 is no answer" % (path, got))
            return 1
        time.sleep(0.05)


def who(path, a, b):
    got = status(a, path), status(b, path)
    # 0 is no answer at all: a `serve` that died must not pass for one that says 503.
    return got, {(200, 503): "a", (503, 200): "b", (503, 503): "none", (200, 200): "both"}.get(got, "?")


def cmd_answers(seconds, path, want, a, b):
    t0 = time.monotonic()
    while True:
        got, name = who(path, a, b)
        if name == want:
            print(int((time.monotonic() - t0) * 1000))
            return 0
        if time.monotonic() - t0 > float(seconds):
            print("%s answered %s (A) and %s (B), 0 is no answer" % ((path,) + got))
            return 1
        time.sleep(0.05)


def cmd_watch(log, a, b):
    last = None
    with open(log, "w", buffering=1) as f:
        while not os.path.exists(log + ".stop"):
            now, row = ms(), " ".join(who(path, a, b)[1] for path in PATHS)
            if row != last:
                f.write("%d %s\n" % (now, row))
                last = row
            time.sleep(0.05)
    return 0


def spans(rows, since, until, path, node):
    """[(start, end)] after SINCE in which NODE answered 200 on PATH. ROWS are the changes of a `watch` log."""
    out = []
    for i, (when, names) in enumerate(rows):
        end = rows[i + 1][0] if i + 1 < len(rows) else until
        if end > since and names[PATHS.index(path)] in (node, "both"):
            start = max(when, since)
            if out and out[-1][1] == start:
                out[-1] = (out[-1][0], end)
            else:
                out.append((start, end))
    return out


def longest_gap(found, since, until):
    edges = [since] + [t for span in found for t in span] + [until]
    return max(edges[i + 1] - edges[i] for i in range(0, len(edges), 2))


def read_watch(log):
    with open(log) as f:
        return [(int(line.split()[0]), line.split()[1:]) for line in f if line.endswith("\n")]


def cmd_kept(log, since, path, node):
    since, now = int(since), ms()
    gap = longest_gap(spans(read_watch(log), since, now, path, node), since, now)
    print("%d s, longest time away from 200: %d ms" % ((now - since) // 1000, gap))
    return 0 if gap <= BLINK else 1


def cmd_never(log, since, path, node):
    since, now = int(since), ms()
    rows = read_watch(log)
    found = spans(rows, since, now, path, node)
    print("%d s, 200 for %d ms" % ((now - since) // 1000, sum(b - a for a, b in found)))
    return 0 if rows and not found else 1


# ---------------------------------------------------------------- ClickHouse clients

class Client:
    """One connection to PORT on 127.0.0.1. Every failure is an OSError; ConnectionError when the other side closed it."""

    def __init__(self, port, timeout=3.0):
        self.c = http.client.HTTPConnection("127.0.0.1", int(port), timeout=timeout)
        self.c.connect()
        self.c.auto_open = 0        # never a second connection: it could reach the other node
        user, password = os.environ["CLICKDUET_TEST_LOGIN"].split(":", 1)
        self.headers = {"X-ClickHouse-User": user, "X-ClickHouse-Key": password}

    def ask(self, query):
        """The answer, or "-" and the error code of ClickHouse."""
        try:
            self.c.request("POST", SETTINGS, query.encode(), self.headers)
            r = self.c.getresponse()
            text = r.read().decode("utf-8", "replace").strip()
        except socket.timeout:
            raise
        except (http.client.HTTPException, ConnectionError) as e:
            raise ConnectionResetError("closed: %s" % type(e).__name__)
        return text if r.status == 200 else "-%s" % r.getheader("X-ClickHouse-Exception-Code", "http%d" % r.status)

    def close(self):
        self.c.close()

    def node(self):
        got = self.ask("SELECT getMacro('replica')")
        if got not in NODES:
            raise ValueError("node: %s" % got)
        return NODES[got]

    def write(self):
        return self.ask("INSERT INTO app.routing VALUES (%d, 'probe')" % int(time.time() * 1e6))


def attempt(port, kind):
    """How one new connection ends: a or b (the node that did the work), a:242, closed, refused or timeout."""
    c = None
    try:
        c = Client(port)
        node = c.node()
        got = c.write() if kind == "write" else c.ask("SELECT count() FROM app.routing")
        return node + ":" + got[1:] if got.startswith("-") else node
    except socket.timeout:
        return "timeout"
    except ConnectionRefusedError:
        return "refused"
    except OSError:
        return "closed"
    except ValueError as e:
        return "unexpected:%s" % str(e).replace(" ", "_")[:60]
    finally:
        if c:
            c.close()


def cmd_until(seconds, kind, want, port):
    """WANT is a, b, any (either node) or closed."""
    t0 = time.monotonic()
    since, seen = None, collections.Counter()
    while True:
        began = time.monotonic()
        got = attempt(port, kind)
        seen[got] += 1
        since = (since or began) if got == want or (want == "any" and got in ("a", "b")) else None
        if since and time.monotonic() - since >= STEADY:
            print(int((since - t0) * 1000))
            return 0
        if not since and time.monotonic() - t0 > float(seconds):
            print("wanted %s, saw %s, the last was %s" % (want, tally(seen), got))
            return 1
        time.sleep(0.05)


def tally(counter):
    return ", ".join("%s %d times" % pair for pair in sorted(counter.items())) or "nothing"


def cmd_clients(port, log):
    with open(log, "w", buffering=1) as f:
        while not os.path.exists(log + ".stop"):
            began = ms()
            got = attempt(port, "write")
            f.write("%d %d %s\n" % (began, ms(), got))
            time.sleep(0.02)
    return 0


def cmd_hold(port, log):
    with open(log, "w", buffering=1) as f:
        try:
            c = Client(port, 10)
            f.write("%d open %s\n" % (ms(), c.node()))
            said = None
            while True:
                got = c.write() or "OK"
                if got != said:
                    said = got
                    f.write("%d write %s\n" % (ms(), got))
                # Nothing is due now, so the end of the stream here is the other side closing.
                if c.c.sock is None:
                    raise ConnectionResetError("closed")
                c.c.sock.settimeout(0.5)
                try:
                    if not c.c.sock.recv(1):
                        raise ConnectionResetError("closed")
                except socket.timeout:
                    c.c.sock.settimeout(30)     # longer than HAProxy may take to close it, about 14 s when a node freezes
        except socket.timeout:
            f.write("%d timeout\n" % ms())
        except OSError:
            f.write("%d closed\n" % ms())
        except ValueError as e:
            f.write("%d unexpected %s\n" % (ms(), e))
    return 0


def read_clients(log, since):
    rows = []
    with open(log) as f:
        for line in f:
            part = line.split()
            if line.endswith("\n") and len(part) == 3 and int(part[1]) >= int(since):
                rows.append((int(part[0]), int(part[1]), part[2]))
    return rows


def moved(rows, since, old, new):
    """(True, a sentence) if the accepted writes went from OLD to NEW and never back."""
    since = int(since)
    first = next((r for r in rows if r[2] == new), None)
    if not first:
        return False, "no write was accepted by %s; saw %s" % (new, tally(collections.Counter(r[2] for r in rows)))
    late = [r for r in rows if r[2] == old and r[0] > first[1]]
    if late:
        return False, "%s accepted %d writes after %s had accepted one" % (old, len(late), new)
    before = [r for r in rows if r[2] == old]
    last = before[-1][1] if before else since
    between = collections.Counter(r[2] for r in rows if r[1] > last and r[1] < first[1])
    return True, ("last write accepted by %s at %+d ms, first by %s at %+d ms, gap %d ms; new connections in between: %s"
                  % (old, last - since, new, first[1] - since, first[1] - last, tally(between)))


def cmd_moved(log, since, old, new):
    good, text = moved(read_clients(log, since), since, old, new)
    print(text)
    return 0 if good else 1


def cmd_accepted(log, since):
    rows = read_clients(log, since)
    seen = collections.Counter(r[2] for r in rows if r[0] >= int(since))
    print("%d accepted of %d (%s)" % (seen["a"] + seen["b"], sum(seen.values()), tally(seen)))
    return 0 if sum(seen.values()) and not seen["a"] + seen["b"] else 1


def cmd_event(log, since, word, seconds):
    end = time.monotonic() + float(seconds)
    text = ""
    while True:
        if os.path.exists(log):
            with open(log) as f:
                text = f.read()
            for line in text.splitlines():
                when, what = line.split(" ", 1)
                if what == word and int(when) >= int(since):
                    print(int(when) - int(since))
                    return 0
        if time.monotonic() > end:
            print("no '%s' in: %s" % (word, "; ".join(text.splitlines()[-4:]) or "nothing"))
            return 1
        time.sleep(0.05)


def main(args):
    commands = {name[4:]: f for name, f in globals().items() if name.startswith("cmd_")}
    if not args or args[0] not in commands:
        print(__doc__)
        return 2
    return commands[args[0]](*args[1:])


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
