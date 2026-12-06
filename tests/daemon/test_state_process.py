"""The state layer through a real daemon and a local extension's own process: WuxianKit itself in the mock client
(tests/support/kitgame.py; WUXIAN_KIT names its repository, skipped without it), the daemon started in this process
with a companion loop that runs that game instead of reading a screen, an extension folder added over HTTP whose
program follows a machine with wuxiankit.lab (lab.state.follow, an Executor that writes down what it is told) in a
process the host starts. Everything between is the daemon's own: the host's pipe (initialize, heard, the program's
ext.call of lab.state.*), the reactions engine that opens the temporary app for what the extension hears, the lab
side that reads kit.lab.list for the extension's row, the link's data calls and the game's wakes.
Real time on this side (the process has its own clock), so the test waits for what it expects; the game runs many
times faster than that. The machine is started, paused, resumed (the player's click) and finished, its heartbeat
stops (the game stands still), the UI reloads. No hardware, no game window, no screen: the frames' bytes go to the
Companion as the mock client draws them."""
import json
import os
import shutil
import tempfile
import unittest
import urllib.error
import urllib.request
from pathlib import Path
from unittest import mock

from tests.daemon.test_server import MUTEX
from tests.daemon.test_state_kit import MACHINE, COLLECT
from tests.local.util import until
from tests.support import kitgame
from tests.support.wowmock import Session
from wuxianworkshop.core import mailbox as MB
from wuxianworkshop.daemon import server as daemon
from wuxianworkshop.daemon.companion import CompanionLoop

# the extension's program: a mirror of the machine and an executor's logic; the capability `told` says what the
# executor was told (silence 1.5 s: the test waits for it in real time)
PROGRAM = '''
from wuxiankit import Extension, lab

ext = Extension()
collect = lab.state.follow(ext, ["sm.demo.collect"])
told = []
executor = lab.sm.Executor(collect, "demo.collect", keys=lambda held: told.append(["keys", sorted(held)]),
                           pulse=lambda p: told.append(["pulse", p["n"]]),
                           release=lambda why: told.append(["release", why]), silence=1.5)


@ext.see("told", title="Told", doc="What the executor was told so far, and how the mirror is.")
def what():
    return {"told": list(told), "ready": collect.ready, "stale": collect.stale, "error": collect.error, "epoch": collect.epoch,
            "gaps": collect.gaps, "reads": collect.reads, "who": collect.who, "cells": collect.snapshot("sm.demo.collect")}


ext.run()
'''
MANIFEST = {"id": "collector", "title": "Collector", "version": "0.1.0", "run": ["python", "main.py"],
            "lab": {"state": 1, "sm": 1}}


class GameLoop(CompanionLoop):
    """the daemon's companion loop over the mock client: no window is looked for; each round the game (once the test
    gave one) runs a step, whose frames come to this loop's Companion. frozen: the game stands still"""
    STEP = 0.05

    def __init__(self, addons, **kw):
        super().__init__(addons, find_window=lambda: None, files=False, **kw)
        self.session, self.frozen = None, False

    def _wait(self, seconds):
        if self.session is not None and not self.frozen:
            self.session.run(self.STEP)
        super()._wait(0.002)                             # (a request from another thread is served between two steps)


@unittest.skipIf(kitgame.MISSING, kitgame.MISSING)
class Process(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name).resolve()
        env = mock.patch.dict(os.environ, {"WUXIAN_HOME": str(self.root / "home")})
        env.start()
        self.addCleanup(env.stop)
        self.addCleanup(kitgame.local_manifest.use_kit, None)             # (the rules the daemon read from this kit)
        addons = self.root / "client" / "Interface" / "AddOns"
        (addons / "WoWBridge").mkdir(parents=True)
        MB.install(addons, pool=64)
        (addons / "WuxianKit").mkdir()                                    # installed, as far as the daemon looks:
        shutil.copyfile(kitgame.kitmock.KIT_DIR / "WuxianKit.toc", addons / "WuxianKit" / "WuxianKit.toc")   # its .toc
        self.addons = addons
        self.handle = daemon.start(worker_factory=lambda on_debug, log: GameLoop(addons, on_debug=on_debug, log=log),
                                   mutex_name=MUTEX + "State", extension_approval="auto")
        self.addCleanup(self.handle.stop)
        self.svc, self.loop = self.handle.service, self.handle.service.worker
        self.ns = None
        self.on_loop(self.enter)
        self.assertTrue(until(lambda: self.svc.kitside.kit_version_known(), 30), "WuxianKit's kit.ready")
        self.assertTrue(self.on_loop(lambda: self.ns[b"Act"](b"lab", b"sm", True)[0]))    # the player ticks it
        self.define()

    def on_loop(self, fn, *args):
        """fn on the companion's thread, between two steps of the game (its Lua belongs to that thread)"""
        return self.loop.request(fn, *args).result(60)

    def enter(self, old=None):
        """a UI session of the game begins (old: after a /reload of that one)"""
        if old is None:
            s = Session(self, comp=self.loop.comp, tmp=self.addons.parent)
            self.loop.comp.new_process("P1-100")
        else:
            db, saved = kitgame.saved_of(old)
            s = Session(self, client=old.client, db=db, t0=old.now() + 5, comp=self.loop.comp, tmp=old.tmp, saved=saved)
            s.initial = False
        self.ns = kitgame.load_kit(self, s)
        s.login()
        self.loop.session = s
        return s

    def define(self):
        def do():
            self.loop.session.lua.execute(MACHINE.encode())
            return self.ns[b"Act"](b"grant", b"demo.mail", True)
        self.assertTrue(self.on_loop(do))

    def api(self, method, path, body=None):
        req = urllib.request.Request(self.handle.url.rstrip("/") + path, method=method,
                                     data=json.dumps(body).encode() if body is not None else None,
                                     headers={"Authorization": f"Bearer {self.handle.token}",
                                              "Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=120) as resp:
                return json.loads(resp.read())
        except urllib.error.HTTPError as e:
            with e:
                self.fail(f"{method} {path}: {e.code} {e.read().decode('utf-8', 'replace')}")

    def kit(self, name, args=None):
        """a capability of WuxianKit, as an agent calls it (POST /api/call)"""
        return self.api("POST", "/api/call", {"addon": "WuxianKit", "name": name, "args": args or {}})["result"]

    def told(self):
        return self.api("POST", "/api/local/call", {"cap": "collector.told"})["result"]

    def new(self, since):
        return [tuple(x) for x in self.told()["told"][since:]]

    def wait_told(self, since, want, seconds=30):
        """the executor was told exactly `want` since `since`"""
        want = [tuple(x) for x in want]
        ok = until(lambda: self.new(since)[:len(want)] == want and len(self.new(since)) >= len(want), seconds)
        self.assertTrue(ok, f"told since {since}: {self.new(since)}, not {want}; mirror: "
                            f"{ {k: v for k, v in self.told().items() if k != 'told'} }")
        self.assertEqual(self.new(since), want)
        return since + len(want)

    def row(self):
        return next(r for r in self.api("GET", "/api/local")["extensions"] if r["id"] == "collector")

    def test_a_program_follows_the_machine(self):
        folder = self.root / "ext" / "collector"
        folder.mkdir(parents=True)
        (folder / "wuxian-extension.json").write_text(json.dumps(MANIFEST), encoding="utf-8")
        (folder / "main.py").write_text(PROGRAM, encoding="utf-8")
        self.api("POST", "/api/local/add", {"path": str(folder)})
        self.assertTrue(until(lambda: self.told()["ready"], 60), self.told())              # its first read went through
        state = self.told()
        self.assertEqual((state["stale"], state["error"], state["told"], state["cells"]), (False, None, [], {}))
        self.assertRegex(state["who"], r"^collector\.\d+$")
        # the daemon heard for it: the temporary app with its entry, and its row knows the lab modules are on
        self.assertTrue(until(lambda: self.svc.localext.reactions_open == {"reactions": ["state:sm.demo.collect"]}))
        self.assertTrue(until(lambda: self.row().get("lab") == {"state": 1, "sm": 1} and self.row()["lab_unmet"] == []
                              and self.svc.labside.known() is not None), self.row())
        self.assertEqual(self.row()["hears"], [{"entry": "state:sm.demo.collect"}])

        res = self.kit("demo.collect.start", {"sender": "bank"})
        self.assertEqual((res["state"], res["auto"], res["steps"][0]["result"]), ("done", True, {"run": 1}))
        n = self.wait_told(0, [("keys", ["F"]), ("pulse", 1)])
        self.assertEqual(self.kit("lab.sm.post", {"machine": "demo.collect", "run": 1, "event": "sort"})["phase"], "running")
        n = self.wait_told(n, [("pulse", 2)])
        self.assertEqual(self.kit("lab.sm.pause", {"machine": "demo.collect"}), {"run": 1, "phase": "paused"})  # (a)
        n = self.wait_told(n, [("release", "phase")])
        self.assertEqual(self.kit("lab.sm.resume", {"machine": "demo.collect"})["state"], "pending")         # (b)

        def click():
            run = self.loop.session.lua.globals()[b"WuxianKitProposal"][b"run"]
            run.Click(run)
        self.on_loop(click)                                               # the player confirms it
        n = self.wait_told(n, [("keys", ["F"])])
        self.assertEqual(self.kit("lab.sm.post", {"machine": "demo.collect", "run": 1, "event": "taken"})["phase"], "done")
        n = self.wait_told(n, [("release", "phase")])
        state = self.told()
        self.assertEqual((state["cells"]["phase"], state["cells"]["end"], state["cells"]["pub"]["keys"], state["gaps"],
                          state["reads"]), ("done", {"reason": "done", "detail": "taken"}, [], 0, 1))
        self.assertGreater(self.row()["heard"]["count"], 10)              # its beats came through the host's pipe
        self.assertEqual(self.row()["heard"]["dropped"], 0)

        self.assertEqual(self.kit("demo.collect.start", {"sender": "back"})["steps"][0]["result"], {"run": 2})  # (c)
        n = self.wait_told(n, [("keys", ["F"]), ("pulse", 1)])
        self.loop.frozen = True                                           # the game stands still: no beat comes
        n = self.wait_told(n, [("release", "silent")])
        self.loop.frozen = False
        n = self.wait_told(n, [("keys", ["F"])])

        epoch = self.told()["epoch"]                                      # (d) /reload
        self.on_loop(lambda: self.enter(self.loop.session))
        self.assertTrue(until(lambda: len([e for e in self.events("kit.ready")]) >= 2, 30))
        self.define()
        self.assertTrue(until(lambda: self.kit("kit.lab.list")[1]["on"], 30))
        self.assertEqual(self.kit("demo.collect.start", {"sender": "bank"})["steps"][0]["result"], {"run": 1})
        self.assertTrue(until(lambda: self.told()["epoch"] != epoch, 30), self.told())
        told = self.new(n)
        self.assertIn(("release", "reload"), told)                        # it let go for the reload (or, when the
        self.assertEqual(told[-1], ("keys", ["F"]))                       # beat's silence came first, for that) and
        self.assertEqual(self.told()["cells"]["run"], 1)                  # holds what the new run asks for
        errors = self.on_loop(lambda: kitgame.kitmock.py(self.loop.session.lua.eval(b"__errors")) or [])
        self.assertEqual(errors, [])

    def events(self, topic):
        res = self.api("POST", "/api/addon_events", {"addon": "WuxianKit", "topic": topic, "since": 0})
        return [e["data"] for e in res["events"]]


if __name__ == "__main__":
    unittest.main()
