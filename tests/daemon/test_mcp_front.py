"""The front of `wuxian mcp` (mcp/front.py): it passes the MCP wire between the agent and a worker process, and puts a new
worker in place when the code changes and nothing is under way, so the agent's session gets the new tools without a
restart. A fake worker (a small script: READY on stderr, an answer per request, saying which process answered) stands in
for the MCP server in most tests; one test runs the real one. The worker's side: freshness, report and Presence.carry
under a front; the daemon's: agent_state and the reports of a front's workers."""
import json
import os
import queue
import subprocess
import sys
import tempfile
import textwrap
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

from wuxianworkshop import compat
from wuxianworkshop.daemon.access import AgentAccess, agent_state
from wuxianworkshop.mcp import front as fronts
from wuxianworkshop.mcp.presence import Presence

FAKE = textwrap.dedent(r'''
    import json, os, sys, time
    log = os.environ.get("FAKE_LOG")
    if os.environ.get("FAKE_FAIL") and os.path.exists(os.environ["FAKE_FAIL"]):
        print("Traceback (most recent call last):\nSyntaxError: invalid syntax", file=sys.stderr, flush=True)
        sys.exit(1)
    print("wuxian-mcp-worker ready", file=sys.stderr, flush=True)
    def out(m):
        sys.stdout.write(json.dumps(m) + "\n"); sys.stdout.flush()
    for line in sys.stdin:
        m = json.loads(line)
        if log:
            with open(os.path.join(log, f"{os.getpid()}.jsonl"), "a") as f:
                f.write(line)
        method, i = m.get("method"), m.get("id")
        if i is None or method is None:
            continue
        if method == "initialize" and (m.get("params") or {}).get("refuse"):
            out({"jsonrpc": "2.0", "id": i, "error": {"code": -32600, "message": "refused"}})
        elif method == "initialize":
            out({"jsonrpc": "2.0", "id": i, "result": {"capabilities": {}, "worker": os.getpid()}})
            if os.environ.get("FAKE_DIE") and os.path.exists(os.environ["FAKE_DIE"]):
                os._exit(0)                              # (ready, initialized, and over)
        elif method == "subscriptions/listen":
            out({"jsonrpc": "2.0", "method": "notifications/subscriptions/acknowledged",
                 "params": {"_meta": {"io.modelcontextprotocol/subscriptionId": i}}})
        elif method == "slow":
            time.sleep(m["params"]["seconds"])
            out({"jsonrpc": "2.0", "id": i, "result": {"worker": os.getpid()}})
        elif method == "crash":
            os._exit(3)
        elif method == "ask":
            out({"jsonrpc": "2.0", "id": "s1", "method": "roots/list"})
            out({"jsonrpc": "2.0", "id": i, "result": {"worker": os.getpid()}})
        elif method == "hang":
            pass                                         # (a call the client cancels: never answered)
        elif method == "ask_and_give_up":
            out({"jsonrpc": "2.0", "id": "s2", "method": "roots/list"})
            out({"jsonrpc": "2.0", "method": "notifications/cancelled", "params": {"requestId": "s2"}})
            out({"jsonrpc": "2.0", "id": i, "result": {"worker": os.getpid()}})
        else:
            out({"jsonrpc": "2.0", "id": i, "result": {"worker": os.getpid(), "method": method}})
''')


class Lines:
    """the client's stdout: the front writes JSON lines here, the test takes them one by one"""

    def __init__(self):
        self.q = queue.Queue()
        self.buf = b""

    def write(self, data):
        self.buf += data
        while b"\n" in self.buf:
            line, self.buf = self.buf.split(b"\n", 1)
            if line.strip():
                self.q.put(json.loads(line))

    def flush(self):
        pass

    def until(self, pred, timeout=30):
        end, seen = time.monotonic() + timeout, []
        while time.monotonic() < end:
            try:
                m = self.q.get(timeout=0.1)
            except queue.Empty:
                continue
            if pred(m):
                return m, seen
            seen.append(m)
        raise AssertionError(f"not heard within {timeout} s; heard {seen}")

    def none(self, pred, seconds):
        """nothing like pred is heard for `seconds`; what was heard"""
        end, seen = time.monotonic() + seconds, []
        while time.monotonic() < end:
            try:
                m = self.q.get(timeout=0.1)
            except queue.Empty:
                continue
            if pred(m):
                raise AssertionError(f"heard {m}")
            seen.append(m)
        return seen


class Err:
    def __init__(self):
        self.lines = []

    def write(self, data):
        self.lines.append(data.decode("utf-8", "replace"))

    def flush(self):
        pass


class FrontCase(unittest.TestCase):
    command = None

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        tmp = Path(self.tmp.name)
        (tmp / "fake.py").write_text(FAKE, encoding="utf-8")
        self.log, self.flag, self.die = tmp / "log", tmp / "fail", tmp / "die"
        self.log.mkdir()
        self.env = mock.patch.dict(os.environ, {"FAKE_LOG": str(self.log), "FAKE_FAIL": str(self.flag),
                                                "FAKE_DIE": str(self.die)})
        self.env.start()
        self.code = [1]
        self.out, self.err = Lines(), Err()
        self.front = fronts.Front(command=self.command or [sys.executable, str(tmp / "fake.py")],
                                  stamp=lambda: ("py", 1, self.code[0]), out=self.out, err=self.err, check_every=0.1)
        r, w = os.pipe()
        self.stdin = os.fdopen(w, "wb", buffering=0)
        self.reader = os.fdopen(r, "rb", buffering=0)
        self.thread = threading.Thread(target=self.front.run, args=(self.reader,), daemon=True)
        self.thread.start()
        deadline = time.monotonic() + 60
        while self.front.worker is None and time.monotonic() < deadline:
            time.sleep(0.05)
        self.assertIsNotNone(self.front.worker, "the first worker did not start")

    def tearDown(self):
        try:
            self.stdin.close()
        except OSError:
            pass
        self.thread.join(15)
        self.env.stop()
        self.tmp.cleanup()

    def send(self, msg):
        self.stdin.write((json.dumps(msg) + "\n").encode("utf-8"))

    def ask(self, i, method="echo", **params):
        self.send({"jsonrpc": "2.0", "id": i, "method": method, **({"params": params} if params else {})})
        return self.out.until(lambda m: m.get("id") == i)[0]

    def changed(self):
        self.code[0] += 1

    def swapped(self, old, timeout=30):
        """waits for a worker other than `old` (a Worker)"""
        deadline = time.monotonic() + timeout
        while self.front.worker is old and time.monotonic() < deadline:
            time.sleep(0.05)
        self.assertIsNot(self.front.worker, old, "".join(self.err.lines))

    def received(self, pid):
        path = self.log / f"{pid}.jsonl"
        return [json.loads(x) for x in path.read_text().splitlines()] if path.exists() else []


class Front(FrontCase):
    def test_passes_requests_and_answers(self):
        pid = self.ask(1)["result"]["worker"]
        self.assertEqual(self.ask(1)["result"], {"worker": pid, "method": "echo"})
        self.assertEqual(self.ask("x", "tools/list")["result"]["worker"], pid)
        self.assertTrue((Path(self.front.dir) / "state.json").exists())

    def test_handshake_replayed_after_a_change(self):
        """a handshake-era client: the new worker gets its initialize (answered to the front only) and initialized; the
        client hears that the three lists changed, and the next request is the new worker's"""
        init = {"jsonrpc": "2.0", "id": 0, "method": "initialize",
                "params": {"protocolVersion": "2025-11-25", "capabilities": {}, "clientInfo": {"name": "t", "version": "1"}}}
        self.send(init)
        self.out.until(lambda m: m.get("id") == 0)
        self.send({"jsonrpc": "2.0", "method": "notifications/initialized"})
        old = self.ask(1)["result"]["worker"]
        self.changed()
        heard = [self.out.until(lambda m: m.get("method", "").endswith("list_changed"))[0]["method"] for _ in range(3)]
        self.assertEqual(sorted(heard), ["notifications/prompts/list_changed", "notifications/resources/list_changed",
                                         "notifications/tools/list_changed"])
        new = self.ask(2)["result"]["worker"]
        self.assertNotEqual(new, old)
        got = self.received(new)
        self.assertEqual([m.get("method") for m in got[:2]], ["initialize", "notifications/initialized"])
        self.assertTrue(str(got[0]["id"]).startswith(fronts.PRIVATE))
        self.assertEqual(got[0]["params"], init["params"])
        self.out.none(lambda m: m.get("id") == got[0]["id"], 0.3)          # the replayed initialize's answer stays inside
        self.assertEqual(fronts.front_state(dict(dir=str(self.front.dir)))["swaps"], 1)

    def test_a_refused_initialize_is_not_replayed(self):
        """a 2026-07-28 client whose version probe timed out tries initialize, is refused and goes on in the new
        envelope (Claude Code, 2026-12-15): the new worker is not given that initialize — given it, it served the
        handshake era and refused every request after the swap"""
        self.send({"jsonrpc": "2.0", "id": 0, "method": "initialize", "params": {"protocolVersion": "2025-11-25", "refuse": True}})
        self.assertIn("error", self.out.until(lambda m: m.get("id") == 0)[0])
        old, worker = self.ask(1)["result"]["worker"], self.front.worker
        self.changed()
        self.swapped(worker)
        new = self.ask(2)["result"]["worker"]
        self.assertNotEqual(new, old)
        self.assertNotIn("initialize", [m.get("method") for m in self.received(new)])
        self.out.none(lambda m: m.get("method", "").endswith("list_changed"), 0.5)   # no handshake: no bare notifications

    def test_a_modern_request_ends_the_handshake(self):
        """an initialize the worker took, then requests in the 2026-07-28 envelope: the session is 2026-07-28, so the
        new worker is not given the initialize"""
        self.send({"jsonrpc": "2.0", "id": 0, "method": "initialize", "params": {"protocolVersion": "2025-11-25"}})
        self.out.until(lambda m: m.get("id") == 0)
        self.send({"jsonrpc": "2.0", "id": 1, "method": "tools/list",
                   "params": {"_meta": {fronts.VERSION_META: "2026-07-28"}}})
        old, worker = self.out.until(lambda m: m.get("id") == 1)[0]["result"]["worker"], self.front.worker
        self.changed()
        self.swapped(worker)
        new = self.ask(2)["result"]["worker"]
        self.assertNotEqual(new, old)
        self.assertNotIn("initialize", [m.get("method") for m in self.received(new)])

    def test_listen_streams_carried_over(self):
        """2026-07-28: an open listen stream is asked of the new worker under its own id; its second acknowledgement is not
        passed on, and the list changes the client asked for come stamped with the subscription id"""
        listen = {"jsonrpc": "2.0", "id": "L", "method": "subscriptions/listen",
                  "params": {"notifications": {"toolsListChanged": True, "promptsListChanged": True}}}
        self.send(listen)
        self.out.until(lambda m: m.get("method") == "notifications/subscriptions/acknowledged")
        old = self.ask(1)["result"]["worker"]                # the open stream does not hold the swap back
        self.changed()
        m, _ = self.out.until(lambda m: m.get("method") == "notifications/tools/list_changed")
        self.assertEqual(m["params"]["_meta"], {fronts.SUBSCRIPTION_ID: "L"})
        rest = self.out.none(lambda m: m.get("method") in ("notifications/subscriptions/acknowledged",
                                                           "notifications/resources/list_changed"), 0.8)
        self.assertEqual([x.get("method") for x in rest], ["notifications/prompts/list_changed"])
        new = self.ask(2)["result"]["worker"]
        self.assertNotEqual(new, old)
        self.assertEqual(self.received(new)[0], listen)

    def test_no_swap_while_a_call_is_under_way(self):
        """a long call (wk_wait, versions_wait) is answered by the worker that took it; the swap comes after"""
        worker = self.front.worker
        self.send({"jsonrpc": "2.0", "id": 5, "method": "slow", "params": {"seconds": 1.5}})
        time.sleep(0.2)
        self.changed()
        answer, before = self.out.until(lambda m: m.get("id") == 5, 10)
        self.assertFalse([m for m in before if m.get("method")])          # no list change before its answer
        old = answer["result"]["worker"]
        self.swapped(worker)
        self.assertNotEqual(self.ask(6)["result"]["worker"], old)

    def test_no_swap_while_the_worker_waits_for_the_client(self):
        self.send({"jsonrpc": "2.0", "id": 1, "method": "ask"})
        heard = [self.out.until(lambda m: m.get("id") in (1, "s1"))[0] for _ in range(2)]
        self.assertIn({"jsonrpc": "2.0", "id": "s1", "method": "roots/list"}, heard)
        old = self.front.worker
        self.changed()
        time.sleep(0.6)
        self.assertIs(self.front.worker, old)
        self.send({"jsonrpc": "2.0", "id": "s1", "result": {"roots": []}})
        self.swapped(old)

    def test_a_cancelled_call_does_not_hold_the_swap_back(self):
        """the worker answers a cancelled request no more (the MCP package drops its result): once the client cancelled
        it, it is not under way, and the next change of the code is taken"""
        pid, old = self.ask(1)["result"]["worker"], self.front.worker
        self.send({"jsonrpc": "2.0", "id": 7, "method": "hang"})
        time.sleep(0.2)
        self.changed()
        time.sleep(0.6)
        self.assertIs(self.front.worker, old)                # under way: no swap
        self.send({"jsonrpc": "2.0", "method": "notifications/cancelled", "params": {"requestId": 7}})
        self.swapped(old)
        self.assertEqual(self.received(pid)[-1]["method"], "notifications/cancelled")   # passed on to the worker

    def test_a_request_the_worker_gave_up_does_not_hold_the_swap_back(self):
        old = self.front.worker
        self.send({"jsonrpc": "2.0", "id": 1, "method": "ask_and_give_up"})
        self.out.until(lambda m: m.get("id") == 1)
        self.changed()
        self.swapped(old)                                    # the client never answered s2

    def test_new_code_that_does_not_start(self):
        """the old worker stays and serves; the failure is in the front's state for the reports; once the code changes
        again (fixed) it is taken"""
        old, worker = self.ask(1)["result"]["worker"], self.front.worker
        self.flag.write_text("x")
        self.changed()
        deadline = time.monotonic() + 30
        state = {}
        while not state.get("failed") and time.monotonic() < deadline:   # (the file: written a moment after front.failed)
            time.sleep(0.05)
            state = fronts.front_state(dict(dir=str(self.front.dir)))
        self.assertIn("SyntaxError", state["failed"]["error"])
        self.assertEqual(self.ask(2)["result"]["worker"], old)
        time.sleep(0.4)                                      # the same code is not tried again
        self.assertEqual(self.front.n, 2)
        self.flag.unlink()
        self.changed()
        self.swapped(worker)
        self.assertNotEqual(self.ask(3)["result"]["worker"], old)
        self.assertIsNone(fronts.front_state(dict(dir=str(self.front.dir)))["failed"])

    def test_a_new_worker_that_ends_once_it_is_ready(self):
        """it said READY, answered initialize and ended before it was the worker: its end was nobody's then, so it must
        not take the old one's place (the session had a dead worker and no answers). The old one stays"""
        old, worker = self.ask(1, "initialize", protocolVersion="2025-06-18")["result"]["worker"], self.front.worker
        ask = self.front.ask

        def asked(new, msg, timeout):                        # (the end is seen before the front goes on: no race here)
            answer = ask(new, msg, timeout)
            new.proc.wait(10)
            deadline = time.monotonic() + 10
            while not new.ended and time.monotonic() < deadline:
                time.sleep(0.01)
            return answer
        self.front.ask = asked
        self.die.write_text("x")
        self.changed()
        deadline = time.monotonic() + 30
        while self.front.failed is None and time.monotonic() < deadline:
            time.sleep(0.05)
        self.assertIn("ended with code 0", self.front.failed["error"])
        self.assertIs(self.front.worker, worker)
        self.assertFalse(worker.retired)
        self.assertEqual(self.ask(2)["result"]["worker"], old)
        self.front.ask = ask
        self.die.unlink()                                    # code that stays: taken
        self.changed()
        self.swapped(worker)
        self.assertNotEqual(self.ask(3)["result"]["worker"], old)

    def test_the_folders_killed_fronts_left(self):
        """a front that is killed never removes its folder: the next one's start removes those whose process is no
        more, or whose pid another process got since; a running front's stays, and what is no front's folder"""
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            gone = subprocess.Popen([sys.executable, "-c", "pass"])
            gone.wait(30)
            names = dict(dead=f"wuxian-mcp-{gone.pid}-abc_1", own=f"wuxian-mcp-{os.getpid()}-abc_2",
                         live=f"wuxian-mcp-{os.getpid()}-abc_3", again=f"wuxian-mcp-{os.getpid()}-abc_4",
                         other="wuxian-mcp-notes", file=f"wuxian-mcp-{gone.pid}-abc_5")
            for word, name in names.items():
                if word == "file":
                    (root / name).write_text("x")
                else:
                    (root / name).mkdir()
                    (root / name / "state.json").write_text("{}")
            started = {gone.pid: None, os.getpid(): time.time() - 3600, 77: time.time() - 3600}
            with mock.patch("wuxianworkshop.core.game.process_start", started.get):
                self.assertEqual(fronts.sweep(root, own=77), 1)                  # the dead one's
                self.assertEqual(sorted(p.name for p in root.iterdir()), sorted(set(names.values()) - {names["dead"]}))
                started[os.getpid()] = time.time() + 60                           # the pid was given again since
                self.assertEqual(fronts.sweep(root, own=77), 3)
            self.assertEqual(sorted(p.name for p in root.iterdir()), sorted([names["other"], names["file"]]))
            self.assertEqual(fronts.sweep(root / "none"), 0)                      # no such folder: no error

    def test_a_crash(self):
        """the call under way is answered with an error, and the next one goes to a new worker"""
        old = self.ask(1)["result"]["worker"]
        self.send({"jsonrpc": "2.0", "id": 9, "method": "crash"})
        m, _ = self.out.until(lambda m: m.get("id") == 9)
        self.assertIn("call again", m["error"]["message"])
        self.assertNotEqual(self.ask(10)["result"]["worker"], old)

    def test_the_client_closes(self):
        proc, folder = self.front.worker.proc, Path(self.front.dir)
        self.stdin.close()
        self.thread.join(15)
        self.assertFalse(self.thread.is_alive())
        self.assertIsNotNone(proc.wait(10))
        self.assertFalse(folder.exists())


class Real(FrontCase):
    """the real MCP server as the worker: an SDK-shaped legacy client lists the tools, the code changes, it hears that the
    tools changed and lists them from the new worker"""
    command = fronts.worker_command()

    def setUp(self):
        self.home = mock.patch.dict(os.environ, {"WUXIAN_HEADLESS": "1"})
        self.home.start()
        super().setUp()

    def tearDown(self):
        super().tearDown()
        self.home.stop()

    def test_new_tools_without_a_restart(self):
        self.send({"jsonrpc": "2.0", "id": 0, "method": "initialize", "params": {
            "protocolVersion": "2025-11-25", "capabilities": {}, "clientInfo": {"name": "t", "version": "1"}}})
        caps = self.out.until(lambda m: m.get("id") == 0, 60)[0]["result"]["capabilities"]
        self.assertTrue(caps["tools"]["listChanged"])
        self.send({"jsonrpc": "2.0", "method": "notifications/initialized"})
        before = {t["name"] for t in self.ask(1, "tools/list")["result"]["tools"]}
        self.assertIn("status", before)
        old = self.front.worker
        self.changed()
        self.out.until(lambda m: m.get("method") == "notifications/tools/list_changed", 120)
        self.assertIsNot(self.front.worker, old)
        self.assertEqual({t["name"] for t in self.ask(2, "tools/list")["result"]["tools"]}, before)
        found = self.ask(3, "tools/call", name="api_search", arguments={"query": "GetTime"})["result"]   # no daemon needed
        self.assertFalse(found.get("isError"))


class Worker(unittest.TestCase):
    """the worker's side: what it says of itself under a front"""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def env(self, version=fronts.FRONT, state=None):
        if state is not None:
            (self.dir / "state.json").write_text(json.dumps(state), encoding="utf-8")
        return mock.patch.dict(os.environ, {fronts.ENV_FRONT: f"{version} 4242 1700000000", fronts.ENV_DIR: str(self.dir)})

    def fresh(self, program, changed=False):
        from wuxianworkshop.mcp import server
        with mock.patch.object(server, "LOADED", (1, 1)), \
                mock.patch.object(server, "code_stamp", return_value=(1, 2) if changed else (1, 1)):
            return server.freshness(program)

    def test_front_of(self):
        self.assertIsNone(fronts.front_of({}))
        self.assertIsNone(fronts.front_of({fronts.ENV_FRONT: "x 1 2"}))
        self.assertEqual(fronts.front_of({fronts.ENV_FRONT: "1 22 333", fronts.ENV_DIR: "d"}),
                         dict(version=1, pid=22, started=333, dir="d"))

    def test_freshness(self):
        from wuxianworkshop.mcp import server
        v = server.__version__
        major, minor, patch = server.version_key(v)
        newer = f"{major}.{minor}.{patch + 1}"
        with self.env():
            renew = self.fresh(v, changed=True)
            self.assertEqual((renew["stale"], renew.get("renewing")), (False, True))
            self.assertEqual(renew["front"], dict(version=fronts.FRONT, pid=4242))
            away = self.fresh(newer)
            self.assertTrue(away["stale"])
            self.assertIn(str(Path(server.__file__).resolve().parents[1]), away["action"])
            self.assertFalse(self.fresh(v)["stale"])
        with self.env(state=dict(failed=dict(error="SyntaxError: x"))):
            failed = self.fresh(v, changed=True)
            self.assertTrue(failed["stale"])
            self.assertIn("SyntaxError", failed["why"])
        with self.env(version=0):
            old = self.fresh(v, changed=True)
            self.assertTrue(old["stale"])
            self.assertIn("front", old["why"])
        alone = self.fresh(v, changed=True)                  # no front: as before
        self.assertTrue(alone["stale"])
        self.assertIn("new session", alone["action"])

    def test_report_under_a_front(self):
        from wuxianworkshop.mcp import server
        mcp = mock.Mock(kit_tools=None, presence=Presence(single=True))
        with self.env(state=dict(swaps=2, failed=None)):
            r = server.report(mcp)
        self.assertEqual((r["pid"], r["worker"]), (4242, os.getpid()))
        self.assertEqual(r["front"], dict(version=fronts.FRONT, started=1700000000, swaps=2, failed=None))
        self.assertEqual(r["where"]["package"], str(Path(server.__file__).resolve().parents[1]))
        alone = server.report(mcp)
        self.assertEqual(alone["pid"], os.getpid())
        self.assertNotIn("front", alone)

    def test_presence_carried(self):
        """what the session registered, and its record, outlive the worker"""
        path = self.dir / "presence.json"
        first = Presence(single=True)
        first.carry(path)
        first.records["process"] = {"client": {"name": "claude-code", "version": "2"}, "first": 5.0, "calls": 3,
                                    "listed": None, "tools": None, "revision": None, "protocol": "2026-07-28", "last": 6.0}
        first.registered("myext")
        second = Presence(single=True)
        second.carry(path)
        self.assertTrue(second.registers("myext"))
        self.assertEqual(second.view()[0]["calls"], 3)
        second.removed("myext")
        third = Presence(single=True)
        third.carry(path)
        self.assertFalse(third.registers("myext"))


class Daemon(unittest.TestCase):
    """the daemon's side: a stdio server's state, and the reports of a front's workers"""
    V = "0.10.4"

    def rec(self, version=V, changed=False, front=fronts.FRONT, failed=None):
        f = None if front is None else dict(version=front, started=1, swaps=0, failed=failed)
        return dict(version=version, source_changed=changed, front=f)

    def test_agent_state(self):
        self.assertIsNone(agent_state(self.rec(), self.V))
        self.assertEqual(agent_state(self.rec(changed=True), self.V), "renewing")
        self.assertEqual(agent_state(self.rec(changed=True, failed=dict(error="x")), self.V), "code_error")
        self.assertEqual(agent_state(self.rec(version="0.9.13"), self.V), "elsewhere")
        self.assertEqual(agent_state(self.rec(front=None, changed=True), self.V), "stale")
        self.assertEqual(agent_state(self.rec(front=None, version="0.9.13"), self.V), "stale")
        self.assertEqual(agent_state(self.rec(front=0, changed=True), self.V), "stale")
        self.assertEqual(agent_state(dict(version=None), self.V), "stale")

    def access(self):
        a = AgentAccess(backend=None, version=self.V, started=time.time(), mcp=lambda: None, lazy=None, kitside=None,
                        apps=None, link_word=lambda: "online", ui_session=lambda: None, addons_dir=lambda: None)
        a.kit_etag = lambda: None
        return a

    def report(self, worker, started, **more):
        return dict(pid=100, worker=worker, version=self.V, started=started, source_changed=False,
                    agents=[dict(client=dict(name="claude-code", version="2.1"), protocol="2026-07-28", first=1, last=2,
                                 calls=1)],
                    front=dict(version=fronts.FRONT, started=1, swaps=0, failed=None),
                    where=dict(package="C:/wt/src/wuxianworkshop", executable="python", pythonpath=None), **more)

    def test_a_replaced_worker_reports_once_more(self):
        a = self.access()
        a.mcp_report(self.report(201, 10))
        a.mcp_report(self.report(202, 20))
        a.mcp_report(dict(self.report(201, 10), source_changed=True))       # the old one, late: not taken
        self.assertEqual(a.mcp_reports[100]["worker"], 202)
        self.assertEqual(a.agents_seen(), dict(seen=1, stale=0, procs=[]))

    def test_agents_seen_names_the_processes(self):
        a = self.access()
        a.mcp_report(dict(self.report(201, 10), version="0.9.13"))
        a.mcp_report(dict(pid=300, version="0.9.13", started=5, source_changed=False, agents=[]))      # no front: older
        seen = a.agents_seen()
        self.assertEqual(seen["stale"], 2)
        self.assertEqual([(p["pid"], p["state"]) for p in seen["procs"]], [(100, "elsewhere"), (300, "stale")])
        self.assertEqual(seen["procs"][0]["client"], dict(name="claude-code", version="2.1"))
        self.assertEqual(seen["procs"][0]["package"], "C:/wt/src/wuxianworkshop")
        renewing = self.access()
        renewing.mcp_report(dict(self.report(201, 10), source_changed=True))
        self.assertEqual(renewing.agents_seen()["stale"], 0)               # it takes the new code by itself

    def test_the_agent_item(self):
        snap = dict(app=dict(version=self.V, latest=None), kit_needs=None, folders={}, catalog=[], extensions=[], local=[],
                    agents=dict(seen=1, stale=1, procs=[dict(pid=100, state="elsewhere", version="0.9.13",
                                                             client=dict(name="claude-code", version="2.1"),
                                                             package="C:/wt/src/wuxianworkshop", pythonpath=None,
                                                             error=None)]))
        report = compat.judge(snap)
        item = next(i for i in report["items"] if i["id"] == "mcp")
        self.assertEqual((item["state"], item["fix"], item["procs"][0]["pid"]), ("pending", "config", 100))
        self.assertIn("process 100", report["next"]["text"])
        self.assertIn("C:/wt/src/wuxianworkshop", report["next"]["text"])
        self.assertNotIn("new session", report["next"]["text"])


if __name__ == "__main__":
    unittest.main()
