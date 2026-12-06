"""The daemon (daemon/server.py) over a real socket, without a game: a CompanionLoop without a screen whose "addon"
reads the mailbox slots the Companion writes and answers every CODE job. Covers the token, Host and Origin checks, the
endpoints, the run / load correlation and timeouts, SSE, daemon.json, the single instance, the MCP endpoint and the
command line as a client."""
import asyncio
import contextlib
import http.client
import io
import json
import os
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from unittest import mock

from wuxianworkshop.core import frame as F, mailbox as MB
from wuxianworkshop.daemon import server
from wuxianworkshop.daemon.api import read_daemon_json
from wuxianworkshop.daemon.companion import CompanionLoop
from wuxianworkshop.cli import main as cli

MUTEX = rf"Local\WuxianWorkshopTest{os.getpid()}"


class FakeGame(CompanionLoop):
    """no window: the loop waits for one; meanwhile this "addon" reads the slots the Companion writes and reports the
    CODE jobs as run: ok with two values, an error for code that calls error(), nothing for code that says sleep"""

    def __init__(self, addons, **kw):
        super().__init__(addons, find_window=lambda: None, files=False, **kw)
        self.comp.new_process("P1-1")
        self.comp.on_frame(F.TYPE_CONTROL, 5, 1, b"HELLO;v=0.7.0;s=5;k=1;m=1")    # a session: tick() writes slots
        self.next_slot = 1

    def _wait(self, seconds):
        self.comp.on_frame(F.TYPE_CONTROL, 5, 1, b"HB;n=1")      # its frames keep coming: the link stays up
        self.comp.tick()
        for slot in range(self.next_slot, self.comp.slot or 1):
            pkt = MB.read_slot(self.addons, slot)
            for kind, data in (pkt["records"] if pkt else []):
                if kind == MB.CODE:
                    self.answer(data)
            self.next_slot = slot + 1
        super()._wait(min(seconds, 0.02))

    def answer(self, data):
        head, _, body = data.partition(b"\n")
        parts = head.decode().split(" ")
        if not parts[1].startswith("1/"):
            return
        job, name = int(parts[0]), parts[3]
        if b"sleep" in body:
            return
        for line in body.decode("utf-8", "replace").splitlines():   # "--emit KIND text": what the game reports meanwhile
            if line.startswith("--emit "):
                kind, _, text = line[7:].partition(" ")
                self.comp.on_debug(kind, text.replace("\\n", "\n"))
        if b"no trace is running" in body:                              # probes.trace_stop(): what it kept, one piece
            self.comp.on_debug("RUN", f'{job} ok {name} ({len(body)} B, 0.3 ms): 1/1\n{{"seconds":1.0,"events":'
                                      f'[[0.4,"BAG_UPDATE",[0],1]],"counts":{{"BAG_UPDATE":1}},"dropped":0}}')
        elif b"local EVENTS, QUIET" in body:                            # probes.trace_start()
            self.comp.on_debug("RUN", f'{job} ok {name} ({len(body)} B, 0.3 ms): 1/1\n{{"tracing":1,"unknown":[]}}')
        elif b"SlashCmdList" in body:                                   # probes.slash_call(): the handler ran
            self.comp.on_debug("RUN", f"{job} ok {name} ({len(body)} B, 0.3 ms): shown")
        elif b"local KEY, PIECE, MOST, WHOLE" in body:                  # a whole run (probes.answer_chunk)
            pieces = 2 if b"BIG" in body else 1
            self.comp.on_debug("RUN", f"{job} ok {name} ({len(body)} B, 0.3 ms): 1/{pieces}\n第一块, (and all)")
        elif b"error(" in body:
            self.comp.on_debug("RUN", f"{job} error {name}: {name}:1: boom\n[string \"{name}\"]:1: in main chunk")
        else:
            self.comp.on_debug("RUN", f"{job} ok {name} ({len(body)} B, 0.3 ms): 42, \"x\"")


def request(handle, method, path, body=None):
    """the JSON answer of one request to a daemon started here"""
    req = urllib.request.Request(handle.url.rstrip("/") + path, method=method,
                                 data=json.dumps(body).encode() if body is not None else None,
                                 headers={"Authorization": f"Bearer {handle.token}", "Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=60) as resp:
        return json.loads(resp.read())


class ModeSwitch(unittest.TestCase):
    """the 设置 page's 开发者模式: a switch installs what the mode needs; a restarted daemon keeps the saved mode"""

    def test_switch_and_restart(self):
        with tempfile.TemporaryDirectory() as tmp, mock.patch.dict(os.environ, {"WUXIAN_HOME": str(Path(tmp) / "home")}):
            client = Path(tmp) / "client"
            addons = client / "Interface" / "AddOns"
            addons.mkdir(parents=True)

            def factory(on_debug, log):                  # no Companion: the client folder has no mailbox at times
                return CompanionLoop(None, find_window=lambda: None, files=False, on_debug=on_debug, log=log)
            handle = server.start(game_dir=str(client), worker_factory=factory, mutex_name=MUTEX + "M")
            try:
                self.assertEqual(handle.mode, "developer")                           # nothing saved yet
                res = request(handle, "POST", "/api/settings", {"mode": "player"})
                self.assertEqual((res["mode"], res["install"]["mode"]), ("player", "player"))
                self.assertTrue((addons / "!WuxianWorkshop" / "Core.lua").is_file())
                self.assertFalse((addons / "WoWBridge").exists())
                checks = {c["id"] for c in request(handle, "GET", "/api/doctor")["checks"]}
                self.assertIn("developer_components", checks)
                self.assertNotIn("mailbox", checks)
                self.assertNotIn("install", request(handle, "POST", "/api/settings", {"mode": "player"}))   # no change
            finally:
                handle.stop()
            handle = server.start(game_dir=str(client), worker_factory=factory, mutex_name=MUTEX + "M")
            try:
                self.assertEqual(handle.mode, "player")                              # the saved mode, not the default
                res = request(handle, "POST", "/api/settings", {"mode": "developer"})
                self.assertTrue(res["install"]["restart_for_link"])                  # WoWBridge and its mailbox are new
                self.assertTrue((addons / "WoWBridge" / "mail" / "04096.ttf").is_file())
                self.assertEqual(request(handle, "GET", "/api/status")["daemon"]["mode"], "developer")
            finally:
                handle.stop()


class ExtensionApproval(unittest.TestCase):
    """the setting extension_approval (who approves a local extension's command): "ask" when nothing is saved, the
    saved one at the next start, what start() is told before both; the mode has no say in it"""

    def test_saved_and_told(self):
        with tempfile.TemporaryDirectory() as tmp, mock.patch.dict(os.environ, {"WUXIAN_HOME": str(Path(tmp) / "home")}):
            def factory(on_debug, log):
                return CompanionLoop(None, find_window=lambda: None, files=False, on_debug=on_debug, log=log)

            def start(**more):
                return server.start(game_dir=str(Path(tmp) / "client"), worker_factory=factory, mutex_name=MUTEX + "E",
                                    **more)
            for mode in ("developer", "player"):
                handle = start(mode=mode)
                try:
                    self.assertEqual((handle.service.extension_approval, handle.service.local.auto()), ("ask", False))
                    self.assertEqual(request(handle, "GET", "/api/settings")["extension_approval"], "ask")
                    self.assertEqual(request(handle, "GET", "/api/status")["daemon"]["extension_approval"], "ask")
                finally:
                    handle.stop()
            handle = start()
            try:
                res = request(handle, "POST", "/api/settings", {"extension_approval": "auto"})
                self.assertEqual(res["extension_approval"], "auto")
                self.assertTrue(handle.service.local.auto())
                with self.assertRaises(urllib.error.HTTPError) as cm:
                    request(handle, "POST", "/api/settings", {"extension_approval": "developer"})
                with cm.exception as e:
                    self.assertEqual((e.code, json.loads(e.read())["error"]["code"]), (400, "bad_request"))
            finally:
                handle.stop()
            handle = start()                                         # the saved one
            try:
                self.assertEqual(handle.service.extension_approval, "auto")
                self.assertEqual(request(handle, "GET", "/api/settings")["extension_approval"], "auto")
            finally:
                handle.stop()
            handle = start(extension_approval="ask")                 # told: before the saved one, which stays
            try:
                self.assertEqual(handle.service.extension_approval, "ask")
            finally:
                handle.stop()
            saved = json.loads((Path(tmp) / "home" / "state" / "settings.json").read_text(encoding="utf-8"))
            self.assertEqual(saved["extension_approval"], "auto")


class IsolatedInstance(unittest.TestCase):
    """10-12: a test instance beside the program in use, started in player mode, was switched to developer mode by its
    page (migrateMode) and installed into the running game, then read its screen and wrote its mailbox. With
    WUXIAN_MUTEX set it is isolated (core.game.isolated): the real companion loop finds no game, the switch installs
    nothing, and the default client folder stays as it was"""

    def test_switch_installs_nothing(self):
        with tempfile.TemporaryDirectory() as tmp:
            client = Path(tmp) / "client"                     # stands for the player's: the default client folder
            addons = client / "Interface" / "AddOns"
            addons.mkdir(parents=True)
            env = {"WUXIAN_HOME": str(Path(tmp) / "home"), "WUXIAN_MUTEX": MUTEX + "I"}
            with mock.patch.dict(os.environ, env), mock.patch("wuxianworkshop.core.game.DEFAULT_GAME_DIRS", [str(client)]):
                handle = server.start(mode="player", capture="gdi")          # as a test instance is started: no factory
                try:
                    status = request(handle, "GET", "/api/status")
                    self.assertTrue(status["daemon"]["isolated"])
                    self.assertIsNone(status["addons_dir"])
                    res = request(handle, "POST", "/api/settings", {"mode": "developer"})   # what migrateMode sends
                    self.assertEqual(res["mode"], "developer")
                    self.assertFalse(res["install"]["available"])
                    self.assertIn("WUXIAN_MUTEX", res["install"]["detail"])
                    self.assertEqual(list(addons.iterdir()), [])                # nothing went into the game
                finally:
                    handle.stop()


class LiveDaemon(unittest.TestCase):
    """one daemon for the class: starting uvicorn takes a moment"""

    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.home = Path(cls.tmp.name) / "home"
        cls.env = mock.patch.dict(os.environ, {"WUXIAN_HOME": str(cls.home)})
        cls.env.start()
        cls.client = Path(cls.tmp.name) / "client"
        cls.addons = cls.client / "Interface" / "AddOns"
        (cls.addons / "WoWBridge").mkdir(parents=True)
        MB.install(cls.addons, pool=64)
        foo = cls.addons / "Foo"
        foo.mkdir()
        (foo / "Foo.toc").write_text("## Title: Foo\nCore.lua\nExtra.lua\n", encoding="utf-8")
        (foo / "Core.lua").write_text("-- core\n", encoding="utf-8")
        (foo / "Extra.lua").write_text("error('x')\n", encoding="utf-8")
        cls.fake = None

        def factory(on_debug, log):
            cls.fake = FakeGame(cls.addons, on_debug=on_debug, log=log)
            return cls.fake

        cls.handle = server.start(mode="developer", capture="gdi", game_dir=str(cls.client), worker_factory=factory,
                                  mutex_name=MUTEX)
        cls.base = cls.handle.url.rstrip("/")
        cls.token = cls.handle.token

    @classmethod
    def tearDownClass(cls):
        cls.handle.stop()
        cls.env.stop()
        cls.tmp.cleanup()

    def call(self, method, path, body=None, token=None, headers=None, timeout=20):
        """(status, json) with the token unless told otherwise"""
        data = json.dumps(body).encode() if body is not None else None
        h = {"Authorization": f"Bearer {self.token if token is None else token}"}
        if token == "":
            h = {}
        if data is not None:
            h["Content-Type"] = "application/json"
        h.update(headers or {})
        req = urllib.request.Request(self.base + path, data=data, method=method, headers=h)
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                return resp.status, json.loads(resp.read() or b"null")
        except urllib.error.HTTPError as e:
            with e:
                raw = e.read()
            return e.code, (json.loads(raw) if raw else None)

    # --- access ----------------------------------------------------------------------------------------------------

    def test_token_required(self):
        status, body = self.call("GET", "/api/status", token="")
        self.assertEqual((status, body["error"]["code"]), (401, "unauthorized"))
        status, body = self.call("GET", "/api/status", token="wrong")
        self.assertEqual(status, 401)
        status, body = self.call("POST", "/api/say", {"text": "x"}, token="")
        self.assertEqual(status, 401)
        status, _ = self.call("GET", f"/api/status?token={self.token}", token="")     # GET may use the query string
        self.assertEqual(status, 200)
        status, _ = self.call("GET", "/api/status")
        self.assertEqual(status, 200)

    def test_host_and_origin_checks(self):
        port = self.handle.port
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
        conn.putrequest("GET", "/api/status", skip_host=True)
        conn.putheader("Host", f"evil.example:{port}")
        conn.putheader("Authorization", f"Bearer {self.token}")
        conn.endheaders()
        resp = conn.getresponse()
        self.assertEqual((resp.status, json.loads(resp.read())["error"]["code"]), (403, "bad_host"))
        conn.close()
        status, body = self.call("GET", "/api/status", headers={"Origin": "http://evil.example"})
        self.assertEqual((status, body["error"]["code"]), (403, "bad_origin"))
        status, _ = self.call("GET", "/api/status", headers={"Origin": f"http://127.0.0.1:{port}"})
        self.assertEqual(status, 200)
        status, _ = self.call("GET", "/api/status", headers={"Origin": f"http://localhost:{port}"})
        self.assertEqual(status, 200)
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=10)      # localhost:<port> is a Host too
        conn.putrequest("GET", "/api/status", skip_host=True)
        conn.putheader("Host", f"localhost:{port}")
        conn.putheader("Authorization", f"Bearer {self.token}")
        conn.endheaders()
        self.assertEqual(conn.getresponse().status, 200)
        conn.close()

    def test_session_gives_the_token_to_the_page(self):
        status, body = self.call("GET", "/api/session", token="")
        self.assertEqual((status, body["token"], body["port"]), (200, self.token, self.handle.port))
        status, body = self.call("GET", "/api/session", token="", headers={"Origin": "http://evil.example"})
        self.assertEqual(status, 403)

    def test_root_serves_the_page_or_says_why_not(self):
        with urllib.request.urlopen(self.base + "/", timeout=10) as resp:      # no token needed for the page
            self.assertEqual(resp.status, 200)
            body = resp.read()
        self.assertTrue(b"<html" in body.lower() or b"/api/" in body, body[:200])

    @unittest.skipUnless((server.ui_static_dir() / "app.js").is_file(), "the page is not in this checkout")
    def test_page_files_carry_their_types(self):
        """from UI_TYPES, not the registry; revalidated on every load; never a frame of another page"""
        with urllib.request.urlopen(self.base + "/app.js", timeout=10) as resp:
            self.assertEqual(resp.headers["Content-Type"], "text/javascript; charset=utf-8")
            self.assertEqual(resp.headers["Cache-Control"], "no-cache")
            etag = resp.headers["ETag"]
        with urllib.request.urlopen(self.base + "/", timeout=10) as resp:      # the page itself
            self.assertEqual((resp.headers["X-Frame-Options"], resp.headers["Content-Security-Policy"]),
                             ("DENY", "frame-ancestors 'none'"))
        req = urllib.request.Request(self.base + "/app.js", headers={"If-None-Match": etag})
        with self.assertRaises(urllib.error.HTTPError) as cm:
            urllib.request.urlopen(req, timeout=10)
        with cm.exception:
            self.assertEqual(cm.exception.code, 304)
            self.assertEqual(cm.exception.headers["Cache-Control"], "no-cache")

    # --- the endpoints ---------------------------------------------------------------------------------------------

    def test_status(self):
        status, s = self.call("GET", "/api/status")
        self.assertEqual(status, 200)
        self.assertEqual(s["daemon"]["pid"], os.getpid())
        self.assertEqual(s["daemon"]["mode"], "developer")
        self.assertFalse(s["game"]["found"])
        self.assertEqual(s["link"]["capture"], "gdi")
        self.assertIn(s["link"]["state"], ("online", "offline"))
        self.assertEqual(s["link"]["session"], 5)
        self.assertIsInstance(s["link"]["slot_next"], int)
        self.assertEqual(s["link"]["pool"], MB.LEGACY_POOL)             # an addon 0.7 says no pool: 4,096
        self.assertEqual(s["link"]["slots_left"], MB.LEGACY_POOL - s["link"]["slot_next"] + 1)
        self.assertIs(s["link"]["pour"], False)                         # an addon 0.7: no pours
        self.assertEqual(s["mcp_url"], f"{self.base}/mcp")
        self.assertEqual(s["addons_dir"], str(self.addons))
        self.assertIsInstance(s["watch"], list)
        self.assertIn("reload_pending", s)

    def test_run_ok_error_and_timeout(self):
        status, res = self.call("POST", "/api/run", {"code": "return 1 + 1"})
        self.assertEqual(status, 200)
        self.assertEqual((res["ok"], res["values"], res["chunk"], res["ms"]), (True, ["42", '"x"'], "=run", 0.3))
        self.assertIsInstance(res["job"], int)
        status, res = self.call("POST", "/api/run", {"code": "error('boom')"})
        self.assertEqual((status, res["ok"]), (200, False))
        self.assertIn("boom", res["error"])
        self.assertIn("in main chunk", res["stack"])
        t0 = time.time()
        status, res = self.call("POST", "/api/run", {"code": "sleep", "timeout_ms": 300})
        self.assertEqual((status, res["error"]["code"]), (504, "timeout"))
        self.assertIsInstance(res["job"], int)
        self.assertLess(time.time() - t0, 5)
        status, res = self.call("POST", "/api/run", {"code": ""})
        self.assertEqual(status, 400)
        status, res = self.call("POST", "/api/run", {"code": "x", "timeout_ms": "soon"})
        self.assertEqual(status, 400)
        status, _ = self.call("POST", "/api/run", None, headers={"Content-Type": "application/json"})
        self.assertEqual(status, 400)
        status, res = self.call("POST", "/api/run", {"code": "return SMALL", "whole": True})
        self.assertEqual(status, 200)
        self.assertEqual((res["ok"], res["whole"], res["cut"], res["values"]), (True, True, None, ["第一块, (and all)"]))
        status, res = self.call("POST", "/api/run", {"code": "return BIG", "whole": True})   # an addon that does not pour
        self.assertEqual((status, res["error"]["code"]), (409, "addon_outdated"))            # (0.7.0) has no way to
        self.assertIn("run: its answer is longer than one piece", res["error"]["message"])   # bring back the rest
        self.assertRegex(res["error"]["message"], r"back\. WoWBridge [\d.]+ is installed but the game still runs "
                                                  r"0\.7\.0: restart the game fully \(not /reload")
        status, res = self.call("POST", "/api/run", {"code": "return 1", "whole": "yes"})
        self.assertEqual((status, res["error"]["code"]), (400, "bad_request"))
        status, res = self.call("POST", "/api/run", {"code": "return 1", "whole": False})
        self.assertEqual((res["values"], "whole" in res), (["42", '"x"'], False))
        status, log = self.call("GET", "/api/logs?kinds=RUN")
        self.assertTrue(any(e["job"] is not None and e["kind"] == "RUN" for e in log["entries"]))

    def test_load_addon_file_404_403(self):
        status, res = self.call("POST", "/api/load", {"target": "Foo"})
        self.assertEqual(status, 200)
        self.assertEqual(res["addon"], "Foo")
        self.assertEqual([Path(f["file"]).name for f in res["files"]], ["Core.lua", "Extra.lua"])
        self.assertEqual([f["ok"] for f in res["files"]], [True, False])       # the second file errors, both ran
        self.assertIn("boom", res["files"][1]["error"])
        self.assertFalse(res["ok"])
        status, res = self.call("POST", "/api/load", {"target": "Foo/Core.lua", "mode": "file"})
        self.assertEqual((status, res["ok"], res["addon"]), (200, True, None))
        status, res = self.call("POST", "/api/load", {"target": "Nowhere"})
        self.assertEqual((status, res["error"]["code"]), (404, "not_found"))
        status, res = self.call("POST", "/api/load", {"target": "WoWBridge"})
        self.assertEqual((status, res["error"]["code"]), (403, "forbidden"))
        status, res = self.call("POST", "/api/load", {"target": "Foo", "mode": "file"})
        self.assertEqual(status, 400)

    def test_watch(self):
        status, res = self.call("POST", "/api/watch", {"action": "start", "target": "Foo"})
        self.assertEqual(status, 200)
        self.assertEqual([Path(p).name for p in res["watched"]], ["Core.lua", "Extra.lua"])
        status, res = self.call("POST", "/api/watch", {"action": "list"})
        self.assertEqual(len(res["watched"]), 2)
        status, s = self.call("GET", "/api/status")
        self.assertEqual(len(s["watch"]), 2)
        status, res = self.call("POST", "/api/watch", {"action": "start", "target": "Nowhere"})
        self.assertEqual(status, 404)
        status, res = self.call("POST", "/api/watch", {"action": "stop"})
        self.assertEqual((status, res["watched"]), (200, []))
        status, _ = self.call("POST", "/api/watch", {"action": "begin"})
        self.assertEqual(status, 400)

    def test_reload_say_snap(self):
        status, res = self.call("POST", "/api/reload", {"reason": "test"})
        self.assertEqual((status, res["requested"]), (200, True))
        self.assertIsInstance(res["nonce"], int)
        status, s = self.call("GET", "/api/status")
        self.assertTrue(s["reload_pending"])
        status, res = self.call("POST", "/api/say", {"text": "你好"})
        self.assertEqual((status, res), (200, {"queued": True}))
        status, res = self.call("POST", "/api/say", {})
        self.assertEqual(status, 400)
        status, res = self.call("POST", "/api/snap", {})
        self.assertEqual((status, res["error"]["code"]), (409, "no_game"))
        status, res = self.call("POST", "/api/snap", {"region": [1, 2, 3]})
        self.assertEqual(status, 400)
        status, _ = self.call("GET", "/api/snaps/none.png")
        self.assertEqual(status, 404)
        status, _ = self.call("GET", "/api/snaps/..%5c..%5cdaemon.json")
        self.assertEqual(status, 404)

    def test_logs_cursor(self):
        self.call("POST", "/api/say", {"text": "cursor one"})
        self.call("POST", "/api/say", {"text": "cursor two"})
        status, res = self.call("GET", "/api/logs?since=0&limit=2")
        self.assertEqual(status, 200)
        self.assertEqual(len(res["entries"]), 2)
        self.assertEqual(res["next"], res["entries"][-1]["id"] + 1)
        self.assertFalse(res["truncated"])
        status, more = self.call("GET", f"/api/logs?since={res['next']}&limit=1000")
        self.assertTrue(all(e["id"] >= res["next"] for e in more["entries"]))
        texts = [e["text"] for e in res["entries"] + more["entries"]]
        self.assertIn("say: cursor one", texts)
        self.assertIn("say: cursor two", texts)
        ids = [e["id"] for e in res["entries"] + more["entries"]]
        self.assertEqual(ids, sorted(ids))
        status, info = self.call("GET", "/api/logs?kinds=INFO&limit=5")
        self.assertTrue(all(e["kind"] == "INFO" for e in info["entries"]))
        status, _ = self.call("GET", "/api/logs?since=x")
        self.assertEqual(status, 400)
        debug_log = (self.home / "logs" / "debug.log").read_text(encoding="utf-8")
        self.assertIn("INFO say: cursor one", debug_log)

    def test_events_sse(self):
        status, res = self.call("GET", "/api/logs?since=0&limit=1")
        req = urllib.request.Request(f"{self.base}/api/events?token={self.token}&since={res['next']}")
        with urllib.request.urlopen(req, timeout=10) as resp:
            self.assertEqual(resp.status, 200)
            self.assertTrue(resp.headers["content-type"].startswith("text/event-stream"))
            self.call("POST", "/api/say", {"text": "over sse"})
            seen, event, data = [], None, []
            deadline = time.time() + 10
            while time.time() < deadline:
                line = resp.readline().decode("utf-8").rstrip("\r\n")
                if line.startswith("event:"):
                    event = line[6:].strip()
                elif line.startswith("data:"):
                    data.append(line[5:].strip())
                elif line == "" and data:
                    seen.append((event, json.loads("".join(data))))
                    event, data = None, []
                    if any(ev == "log" and d["text"] == "say: over sse" for ev, d in seen):
                        break
        kinds = [ev for ev, _ in seen]
        self.assertIn("status", kinds)                                   # the first status comes right after the backlog
        self.assertTrue(any(ev == "log" and d["text"] == "say: over sse" and d["kind"] == "INFO" for ev, d in seen), seen)

    def test_events_of_a_list_of_topics(self):
        """POST /api/addon_events takes topic as a list (any one matches); a bad one is 400 bad_request; `wuxian events`
        takes --topic again for more, and a single one goes as a string (what a daemon before 0.9.13 reads)"""
        svc = self.handle.service
        status, mark = self.call("POST", "/api/addon_events", {"since": -1})
        for topic in ("app.guild", "chat.message", "kit.ready"):
            svc.on_debug("EVENT", json.dumps({"a": "WuxianKit", "t": topic, "d": {"n": 1}}))
        status, res = self.call("POST", "/api/addon_events", {"addon": "WuxianKit", "topic": ["app.guild", "kit.*"],
                                                              "since": mark["next"]})
        self.assertEqual((status, [e["topic"] for e in res["events"]]), (200, ["app.guild", "kit.ready"]))
        status, res = self.call("POST", "/api/addon_events", {"topic": ["ok", ""]})
        self.assertEqual((status, res["error"]["code"]), (400, "bad_request"))
        self.assertTrue(res["error"]["message"].startswith("topic: "))
        code, out, err = self.run_cli("events", "--since", str(mark["next"]), "--topic", "app.*", "--topic", "kit.ready",
                                      "--json")
        self.assertEqual((code, [json.loads(x)["topic"] for x in out.splitlines()]), (0, ["app.guild", "kit.ready"]), err)
        sent = []
        from wuxianworkshop.cli.client import DaemonClient
        with mock.patch.object(DaemonClient, "post", lambda self, path, timeout=None, **body: sent.append(body["topic"])):
            DaemonClient({"port": 1, "token": "t"}).addon_events(topic=["one"])
            DaemonClient({"port": 1, "token": "t"}).addon_events(topic=("one", "two"))
        self.assertEqual(sent, ["one", ["one", "two"]])

    def test_a_call_and_its_most(self):
        """POST /api/call passes most on to the service (a bad one is 400 bad_request, before the game is asked);
        `wuxian call --most` asks with it; `whole` is no field any more: one sent is not read"""
        svc = self.handle.service
        for bad in ("yes", True, 0, 16 * 1024 * 1024 + 1):
            status, res = self.call("POST", "/api/call", {"addon": "Foo", "name": "big", "most": bad})
            self.assertEqual((status, res["error"]["code"]), (400, "bad_request"), bad)
            self.assertTrue(res["error"]["message"].startswith("most: "))
        seen = []

        async def call_exposed(addon, name, args=None, timeout_ms=10000, shared=None, most=None):
            if addon == "Foo":                    # (not the daemon's own round of WuxianKit's calls at link-up)
                seen.append((addon, name, args, timeout_ms, shared, most))
            return dict(addon=addon, name=name, ok=True, result="长" * 3)
        with mock.patch.object(svc, "call_exposed", call_exposed):
            status, res = self.call("POST", "/api/call", {"addon": "Foo", "name": "big", "most": 4096,
                                                          "timeout_ms": 3000})
            self.assertEqual((status, res), (200, dict(addon="Foo", name="big", ok=True, result="长长长")))
            code, out, err = self.run_cli("call", "Foo", "big", "--most", "1048576")
            self.assertEqual((code, json.loads(out), err), (0, "长长长", ""))
            code, out, err = self.run_cli("call", "Foo", "big")
            self.assertEqual((code, json.loads(out), err), (0, "长长长", ""))
            status, res = self.call("POST", "/api/call", {"addon": "Foo", "name": "big", "whole": True})
            self.assertEqual((status, "whole" in res), (200, False))
        self.assertEqual(seen, [("Foo", "big", None, 3000, False, 4096), ("Foo", "big", None, 10000, False, 1048576),
                                ("Foo", "big", None, 10000, False, None), ("Foo", "big", None, 10000, False, None)])

    def test_doctor_install_settings(self):
        status, res = self.call("GET", "/api/doctor")
        self.assertEqual(status, 200)
        self.assertIsInstance(res["checks"], list)
        for c in res["checks"]:
            self.assertEqual(set(c) >= {"id", "ok", "detail"}, True)
        status, res = self.call("POST", "/api/install", {"game_dir": str(self.client), "clean": True})
        self.assertEqual(status, 200)
        self.assertIn("installed", res)
        self.assertIn("removed", res)
        self.assertIn("restart_required", res)
        status, res = self.call("GET", "/api/settings")
        self.assertEqual((status, res["mode"], res["capture"]), (200, "developer", "gdi"))
        status, res = self.call("POST", "/api/settings", {"capture": "wgc", "autostart": True})   # an old page's
        self.assertEqual((status, res["capture"], "autostart" in res), (200, "wgc", False))     # 开机自启: gone
        self.assertEqual(json.loads((self.home / "state" / "settings.json").read_text(encoding="utf-8"))["capture"], "wgc")
        status, res = self.call("POST", "/api/settings", {"capture": "gdi"})
        self.assertEqual(res["capture"], "gdi")
        status, res = self.call("POST", "/api/settings", {"capture": "x11"})
        self.assertEqual(status, 400)
        self.assertEqual(self.call("GET", "/api/settings")[1]["font_scale"], 100)          # the page's size, in per cent
        status, res = self.call("POST", "/api/settings", {"font_scale": "125"})              # a select's value is text
        self.assertEqual((status, res["font_scale"]), (200, 125))
        self.assertEqual(json.loads((self.home / "state" / "settings.json").read_text(encoding="utf-8"))["font_scale"], 125)
        for bad in (120, "big", True, None):
            self.assertEqual(self.call("POST", "/api/settings", {"font_scale": bad})[0], 400)
        self.assertEqual(self.call("GET", "/api/settings")[1]["font_scale"], 125)
        status, res = self.call("POST", "/api/show")
        self.assertEqual((status, res), (200, {"shown": False}))

    def test_fix(self):
        """POST /api/fix: the addon fixes are an install; a runtime's is Microsoft's installer, started (a stand-in)"""
        from wuxianworkshop.installer import runtimes
        with mock.patch.object(runtimes, "install", return_value=dict(name="webview2", path=r"C:\x\MicrosoftEdgeWebview2Setup.exe",
                                                                      pid=1, exit_code=None)) as install:
            status, res = self.call("POST", "/api/fix", {"fix": "install_webview2"})
        self.assertEqual((status, res["started"], res["title"]), (200, True, "Microsoft Edge WebView2 运行时"))
        install.assert_called_once_with("webview2")
        with mock.patch.object(runtimes, "install", side_effect=runtimes.InstallError("not Microsoft's")):
            status, res = self.call("POST", "/api/fix", {"fix": "install_dotnet"})
        self.assertEqual((status, res["error"]["code"]), (502, "install_failed"))
        status, res = self.call("POST", "/api/fix", {"fix": "format_c"})
        self.assertEqual(status, 400)
        status, res = self.call("POST", "/api/fix", {"fix": "install", "game_dir": str(self.client)})
        self.assertEqual(status, 200)
        self.assertIn("installed", res["install"])

    def test_addons_and_errors(self):
        status, res = self.call("GET", "/api/addons")
        self.assertEqual(status, 200)
        self.assertIn("WoWBridge", [a["name"] for a in res["addons"]])
        self.assertFalse(res["errors"]["available"])                     # no SavedVariables in the test client
        status, res = self.call("GET", "/api/errors?addon=WoWBridge&limit=5")
        self.assertEqual((status, res["entries"], res["total"]), (200, [], 0))
        status, res = self.call("GET", "/api/errors?limit=many")
        self.assertEqual(status, 400)
        nowhere = urllib.parse.quote(str(self.client / "nowhere"))
        status, res = self.call("GET", f"/api/addons?game_dir={nowhere}")
        self.assertEqual((status, res["error"]["code"]), (404, "no_game_folder"))

    def test_daemon_json_describes_this_daemon(self):
        info = read_daemon_json()
        self.assertEqual((info["pid"], info["port"], info["token"], info["mode"]), (os.getpid(), self.handle.port, self.token, "developer"))
        self.assertEqual(info["mcp_url"], f"{self.base}/mcp")
        self.assertIn("started", info)
        self.assertIn("version", info)

    def test_second_instance_is_refused(self):
        with self.assertRaises(server.AlreadyRunning) as cm:
            server.start(worker_factory=lambda on_debug, log: None, mutex_name=MUTEX)
        self.assertEqual(cm.exception.info["port"], self.handle.port)
        self.assertTrue(read_daemon_json())                              # ours is still there

    # --- MCP -------------------------------------------------------------------------------------------------------

    def test_mcp_tools_and_status(self):
        from mcp import Client
        from mcp.client.streamable_http import streamable_http_client
        from mcp.shared._httpx_utils import create_mcp_http_client

        async def go():
            async with create_mcp_http_client(headers={"Authorization": f"Bearer {self.token}"}) as http:
                async with Client(streamable_http_client(f"{self.base}/mcp", http_client=http)) as c:
                    tools = {t.name: t for t in (await c.list_tools()).tools}
                    result = await c.call_tool("status", {})
                    run = await c.call_tool("run", {"code": "return 7"})
                    bad = await c.call_tool("run", {"code": "error('x')"})
                    return tools, result, run, bad

        tools, result, run, bad = asyncio.run(go())
        self.assertEqual(set(tools) >= {"status", "run", "load", "watch", "snap", "reload", "logs", "say", "doctor", "install"}, True)
        self.assertTrue(tools["status"].annotations.read_only_hint)
        self.assertTrue(tools["logs"].annotations.read_only_hint)
        self.assertTrue(tools["reload"].annotations.destructive_hint)
        self.assertTrue(tools["install"].annotations.destructive_hint)
        self.assertFalse(tools["run"].annotations.read_only_hint)
        self.assertEqual(result.structured_content["daemon"]["pid"], os.getpid())
        self.assertFalse(result.is_error)
        self.assertEqual(run.structured_content["values"], ["42", '"x"'])
        self.assertTrue(bad.is_error)
        self.assertIn("boom", bad.content[0].text)

    def test_mcp_needs_the_token(self):
        req = urllib.request.Request(f"{self.base}/mcp", data=b'{"jsonrpc":"2.0","id":1,"method":"ping"}', method="POST",
                                     headers={"Content-Type": "application/json", "Accept": "application/json, text/event-stream"})
        with self.assertRaises(urllib.error.HTTPError) as cm:
            urllib.request.urlopen(req, timeout=10)
        with cm.exception:
            self.assertEqual(cm.exception.code, 401)

    # --- the command line as a client ------------------------------------------------------------------------------

    def run_cli(self, *argv):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = cli.main(list(argv))
        return code, out.getvalue(), err.getvalue()

    def test_cli_status_run_logs_watch(self):
        code, out, err = self.run_cli("status")
        self.assertEqual(code, 0, err)
        self.assertIn(f"pid {os.getpid()}", out)
        self.assertIn("game    not running", out)
        code, out, err = self.run_cli("run", "return", "1")
        self.assertEqual((code, out), (0, '42\n"x"\n'))
        code, out, err = self.run_cli("run", "error('x')")
        self.assertEqual(code, 1)
        self.assertIn("boom", err)
        code, out, err = self.run_cli("run", "--timeout", "0.3", "sleep")
        self.assertEqual(code, 1)
        self.assertIn("timeout", err)
        code, out, err = self.run_cli("load", "Foo")
        self.assertEqual(code, 1)                                       # Extra.lua errors
        self.assertIn("ok     ", out)
        self.assertIn("ERROR  ", out)
        code, out, err = self.run_cli("load", "Foo/Core.lua")
        self.assertEqual(code, 0)
        code, out, err = self.run_cli("logs", "--since", "0", "--limit", "3")
        self.assertEqual(code, 0)
        self.assertEqual(len(out.rstrip("\n").split("\n")) >= 3, True)
        code, out, err = self.run_cli("logs")
        self.assertEqual(code, 0)
        code, out, err = self.run_cli("watch", "list")
        self.assertEqual((code, out), (0, "(nothing is watched)\n"))
        code, out, err = self.run_cli("say", "hello", "there")
        self.assertEqual((code, out), (0, "queued\n"))
        code, out, err = self.run_cli("snap")
        self.assertEqual(code, 1)
        self.assertIn("no game window", err)
        code, out, err = self.run_cli("reload")
        self.assertEqual(code, 0)
        self.assertIn("reload requested", out)
        code, out, err = self.run_cli("doctor")
        self.assertIn(code, (0, 1))
        code, out, err = self.run_cli("mcp-config", "claude")
        self.assertIn(f"{self.base}/mcp", out)                          # the running daemon's http entry is in it


class Lifecycle(unittest.TestCase):
    """start, daemon.json, quit through the API, everything gone"""

    def test_start_quit_cleanup(self):
        with tempfile.TemporaryDirectory() as tmp, mock.patch.dict(os.environ, {"WUXIAN_HOME": tmp}):
            addons = Path(tmp) / "Interface" / "AddOns"
            (addons / "WoWBridge").mkdir(parents=True)
            MB.install(addons, pool=16)
            quit_seen = []
            handle = server.start(worker_factory=lambda on_debug, log: FakeGame(addons, on_debug=on_debug, log=log),
                                  mutex_name=MUTEX + "L")
            handle.on_quit = lambda: quit_seen.append(True)
            try:
                self.assertTrue(handle.running)
                self.assertEqual(read_daemon_json()["port"], handle.port)
                out = io.StringIO()
                with contextlib.redirect_stdout(out):
                    code = cli.main(["quit"])                           # POST /api/quit through the client
                self.assertEqual(code, 0)
                self.assertIn("stopped", out.getvalue())
                self.assertTrue(handle.wait(10))
                self.assertFalse(handle.running)
                self.assertIsNone(read_daemon_json())
                self.assertEqual(quit_seen, [True])
                with self.assertRaises(OSError):
                    urllib.request.urlopen(handle.url, timeout=2)
                again = server.start(worker_factory=lambda on_debug, log: FakeGame(addons, on_debug=on_debug, log=log),
                                     mutex_name=MUTEX + "L")             # the mutex was released
                again.stop()
                self.assertIsNone(read_daemon_json())
            finally:
                handle.stop()

    def test_a_reader_holds_the_write_off_for_a_moment(self):
        # Windows refuses to replace a file that is open: a client reading daemon.json just then made the write fail
        with tempfile.TemporaryDirectory() as tmp, mock.patch.dict(os.environ, {"WUXIAN_HOME": tmp}):
            server.write_daemon_json({"port": 1, "token": "a"})
            reader = open(server.daemon_file(), encoding="utf-8")
            threading.Timer(0.15, reader.close).start()
            server.write_daemon_json({"port": 2, "token": "b"})
            self.assertTrue(reader.closed)
            self.assertEqual(read_daemon_json()["port"], 2)
            with open(server.daemon_file(), encoding="utf-8"), mock.patch.object(server, "REPLACE_WAITS", (0.01,)):
                with self.assertRaises(PermissionError):                # held off for good: the error, as before
                    server.write_daemon_json({"port": 3, "token": "c"})
            self.assertFalse(server.daemon_file().with_name("daemon.json.tmp").exists())   # and no .tmp left

    def test_a_reader_holds_the_delete_off_for_a_moment(self):
        # deleting an open file fails on Windows too: left there, daemon.json named a daemon that had exited
        with tempfile.TemporaryDirectory() as tmp, mock.patch.dict(os.environ, {"WUXIAN_HOME": tmp}):
            server.write_daemon_json({"pid": 7, "port": 1, "token": "a"})
            reader = open(server.daemon_file(), encoding="utf-8")
            threading.Timer(0.15, reader.close).start()
            server.remove_daemon_json(7)
            self.assertTrue(reader.closed)
            self.assertFalse(server.daemon_file().exists())

    def test_a_read_while_it_is_replaced(self):
        # opening it while the daemon replaces it fails for a moment: read again, it is not "no daemon"
        from wuxianworkshop.daemon import api
        text = json.dumps({"port": 4, "token": "d"})
        for answers, want, naps in (([PermissionError(), PermissionError(), text], 4, 2),
                                    ([PermissionError()] * 4, None, 3),
                                    ([FileNotFoundError()], None, 0)):            # none there: no daemon, at once
            fake = mock.Mock()
            fake.read_text.side_effect = answers
            with mock.patch.object(api, "daemon_file", return_value=fake), mock.patch.object(api.time, "sleep") as nap:
                info = api.read_daemon_json()
            self.assertEqual(info and info["port"], want)
            self.assertEqual(nap.call_count, naps)


class LateMcp(unittest.TestCase):
    """the App's daemon listens before its MCP server is built (LazyMcp): the first /mcp request builds it at once"""

    def test_built_at_the_first_request(self):
        from mcp import Client
        from mcp.client.streamable_http import streamable_http_client
        from mcp.shared._httpx_utils import create_mcp_http_client

        with tempfile.TemporaryDirectory() as tmp, mock.patch.dict(os.environ, {"WUXIAN_HOME": tmp}), \
                mock.patch.object(server, "MCP_AFTER", 600):
            addons = Path(tmp) / "Interface" / "AddOns"
            (addons / "WoWBridge").mkdir(parents=True)
            MB.install(addons, pool=16)
            handle = server.start(worker_factory=lambda on_debug, log: FakeGame(addons, on_debug=on_debug, log=log),
                                  mutex_name=MUTEX + "M", window=True)
            try:
                self.assertIsNone(handle.mcp.endpoint)                   # not built: the window and its page first
                self.assertEqual(read_daemon_json()["mcp_url"], handle.url + "mcp")

                async def go():
                    async with create_mcp_http_client(headers={"Authorization": f"Bearer {handle.token}"}) as http:
                        async with Client(streamable_http_client(handle.url + "mcp", http_client=http)) as c:
                            return {t.name for t in (await c.list_tools()).tools}

                self.assertIn("status", asyncio.run(go()))
                self.assertIs(handle.service.local_mcp, handle.mcp.mcp)
            finally:
                handle.stop()

    def test_a_build_that_fails_names_no_mcp(self):
        """a broken mcp package (or anything else that stops the build): /mcp answers 503 at once, and the daemon no longer
        names it (daemon.json, status) for the agents' configurations"""
        from wuxianworkshop.mcp import server as mcp_server
        for problem in (ImportError("No module named 'mcp_types'"), SystemExit(3)):
            with self.subTest(problem=type(problem).__name__), tempfile.TemporaryDirectory() as tmp, \
                    mock.patch.dict(os.environ, {"WUXIAN_HOME": tmp}), mock.patch.object(mcp_server, "build_server", side_effect=problem):
                addons = Path(tmp) / "Interface" / "AddOns"
                (addons / "WoWBridge").mkdir(parents=True)
                MB.install(addons, pool=16)
                handle = server.start(worker_factory=lambda on_debug, log: FakeGame(addons, on_debug=on_debug, log=log),
                                      mutex_name=MUTEX + "N")                  # window=False: built at once
                try:
                    deadline = time.time() + 20                                 # the build's thread rewrites daemon.json last
                    while read_daemon_json()["mcp_url"] is not None and time.time() < deadline:
                        time.sleep(0.05)
                    self.assertIn("MCP is off", handle.mcp.error)
                    self.assertIsNone(handle.mcp_url)
                    self.assertIsNone(read_daemon_json()["mcp_url"])
                    self.assertIsNone(request(handle, "GET", "/api/status")["mcp_url"])
                    req = urllib.request.Request(handle.url + "mcp", data=b'{"jsonrpc":"2.0","id":1,"method":"ping"}', method="POST",
                                                 headers={"Authorization": f"Bearer {handle.token}", "Content-Type": "application/json",
                                                          "Accept": "application/json, text/event-stream"})
                    with self.assertRaises(urllib.error.HTTPError) as cm:
                        urllib.request.urlopen(req, timeout=10)
                    with cm.exception:
                        self.assertEqual(cm.exception.code, 503)
                finally:
                    handle.stop()


class ShowRequests(unittest.TestCase):
    """POST /api/show (DaemonHandle.show): the shell's window shows. The shell sets on_show while it makes the window,
    seconds after the daemon listens: until then a request is kept for that window (window=True)"""

    def handle(self, window):
        return server.DaemonHandle(None, None, "t", "developer", window=window)

    def test_no_window_comes(self):
        """`wuxian serve`: shown=false, the program opens a window on the daemon's page itself"""
        handle = self.handle(False)
        self.assertFalse(handle.show())
        shown = threading.Event()
        handle.on_show = shown.set
        self.assertFalse(shown.wait(0.2))                                # nothing was kept

    def test_kept_until_the_window_is_up(self):
        handle = self.handle(True)
        self.assertTrue(handle.show())
        self.assertTrue(handle.show())                                   # twice before it is up: it shows once
        calls, shown = [], threading.Event()

        def on_show():
            calls.append(threading.current_thread().name)
            shown.set()
        handle.on_show = on_show
        self.assertTrue(shown.wait(5))
        self.assertEqual(calls, ["wuxian-show"])                         # on its own thread, not the setter's
        shown.clear()
        self.assertTrue(handle.show())                                   # from now on at once
        self.assertTrue(shown.wait(5))
        self.assertEqual(len(calls), 2)


if __name__ == "__main__":
    unittest.main()
