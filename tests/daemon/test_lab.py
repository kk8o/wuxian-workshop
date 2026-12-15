"""The lab modules of the game's WuxianKit, read only (daemon/lab.py LabSide; GET /api/lab): the game is asked
kit.lab.list only where the manifest lists it, the answer is kept for the UI session, and while the link stands by a
look answers what is kept (no session is opened) until the player's 刷新. The daemon reads by itself only for an
extension that declares a module, with the link online, once a UI session and after kit.changed. Nothing here changes
a switch: there is no route and no call that could."""
import asyncio
import os
import tempfile
import unittest
import urllib.error
from pathlib import Path
from unittest import mock

from tests.daemon.test_server import MUTEX, FakeGame, request
from tests.local.util import make_extension, until
from wuxianworkshop.core import mailbox as MB
from wuxianworkshop.daemon import lab
from wuxianworkshop.daemon import server as daemon
from wuxianworkshop.daemon.api import ApiError
from wuxianworkshop.daemon.lab import LabSide
from wuxianworkshop.local import validate as V

MODULES = [
    {"id": "state", "version": 1, "status": "试验", "title": "状态树", "why": "统一读法", "users": ["界面指引"],
     "decide_by": "0.11", "on": True, "pending_off": False, "needs": {}},
    {"id": "sm", "version": 1, "status": "试验", "title": "状态机", "why": "按状态推进", "users": ["界面指引"],
     "decide_by": "0.11", "on": False, "pending_off": False, "needs": ["state"]},
]


def manifest(lab=True, revision="r1"):
    caps = [{"id": "kit.apps", "kind": "see", "title": "应用", "doc": "", "args": {}}]
    if lab:
        caps.append({"id": "kit.lab.list", "kind": "see", "title": "实验室", "doc": "", "args": {}})
    return {"protocol": 1, "kit": "0.10.6", "language": "zhCN", "revision": revision, "extensions": [
        {"id": "kit", "title": "核心", "addon": "WuxianKit", "builtin": True, "state": "on", "capabilities": caps}]}


class KitSideStub:
    """the kit side as the lab needs it: the manifest known and the read of kit.lab.list"""

    def __init__(self):
        self.known, self.answer, self.error, self.reads = manifest(), MODULES, None, []

    def kit_manifest_known(self):
        return self.known

    async def kit_read(self, name, args=None):
        self.reads.append(name)
        if self.error is not None:
            raise self.error
        return self.answer


class Side(unittest.TestCase):
    """LabSide alone, its needs given here"""

    def setUp(self):
        self.kit = KitSideStub()
        self.word, self.sid, self.away, self.wanted, self.changes, self.asks = "online", 7, False, True, [], []

        async def manifest_of(ask):
            self.asks.append(ask)
            return self.kit.known, self.away

        self.lab = LabSide(kitside=self.kit, link_word=lambda: self.word, ui_session=lambda: self.sid,
                           manifest=manifest_of, wanted=lambda: self.wanted,
                           on_change=lambda: self.changes.append(1), clock=lambda: 100.0)

    def run_(self, coro):
        return asyncio.run(coro)

    def test_online_it_reads_and_keeps(self):
        out = self.run_(self.lab.lab())
        self.assertEqual((out["state"], out["source"], out["at"], out["error"]), ("ok", "game", 100.0, None))
        self.assertEqual([m["id"] for m in out["modules"]], ["state", "sm"])
        state, sm = out["modules"]
        self.assertEqual(state, dict(id="state", version=1, status="试验", title="状态树", why="统一读法",
                                     users=["界面指引"], decide_by="0.11", on=True, pending_off=False, needs=[]))
        self.assertEqual((sm["on"], sm["needs"]), (False, ["state"]))
        self.assertEqual(self.kit.reads, ["kit.lab.list"])
        self.assertEqual(self.lab.known(), out["modules"])
        self.assertEqual(self.changes, [1])                       # other modules than were known (none)
        self.run_(self.lab.lab())
        self.assertEqual(self.changes, [1])                       # the same again: nothing changed
        self.assertEqual(self.asks, [True, True])

    def test_standing_by_only_the_kept_answer(self):
        self.word = "standby"
        out = self.run_(self.lab.lab())
        self.assertEqual((out["state"], out["modules"], out["source"]), ("unread", None, None))
        self.assertEqual((self.kit.reads, self.asks), ([], [False]))      # nothing asked of the game
        out = self.run_(self.lab.lab(refresh=True))                       # the player's 刷新
        self.assertEqual((out["state"], out["source"]), ("ok", "game"))
        self.assertEqual(self.kit.reads, ["kit.lab.list"])
        out = self.run_(self.lab.lab())                                   # then the kept one, not asked again
        self.assertEqual((out["state"], out["source"], [m["id"] for m in out["modules"]]),
                         ("ok", "cache", ["state", "sm"]))
        self.assertEqual(self.kit.reads, ["kit.lab.list"])
        self.sid = 8                                                      # a reload: another UI session, nothing kept
        self.assertIsNone(self.lab.known())
        self.assertEqual(self.run_(self.lab.lab())["state"], "unread")

    def test_a_wuxiankit_without_a_lab_is_never_asked(self):
        self.kit.known = manifest(lab=False)
        for word in ("online", "standby"):
            self.word = word
            out = self.run_(self.lab.lab(refresh=True))
            self.assertEqual((out["state"], out["modules"]), ("unsupported", None))
        self.kit.known = None
        self.assertEqual(self.run_(self.lab.lab(refresh=True))["state"], "no_kit")
        self.kit.known = manifest()
        self.kit.known["extensions"][0]["state"] = "off"                  # (the capability of an extension that is off)
        self.assertEqual(self.run_(self.lab.lab())["state"], "unsupported")
        self.assertEqual(self.kit.reads, [])

    def test_offline_and_away(self):
        self.word = "offline"
        self.assertEqual(self.run_(self.lab.lab(refresh=True)),
                         dict(state="offline", modules=None, source=None, at=None, error=None))
        self.assertEqual(self.asks, [])
        self.word, self.away = "online", True
        self.assertEqual(self.run_(self.lab.lab())["state"], "offline")
        self.assertEqual(self.kit.reads, [])

    def test_a_read_that_fails(self):
        self.kit.error = ApiError(504, "timeout", "the game did not answer")
        out = self.run_(self.lab.lab())
        self.assertEqual((out["state"], out["modules"], out["error"]), ("error", None, "the game did not answer"))
        self.kit.error = None
        self.run_(self.lab.lab())
        self.kit.error = ApiError(409, "link_down", "no frames come from the game")
        out = self.run_(self.lab.lab())                                   # the kept ones stay on the page
        self.assertEqual((out["state"], out["source"], len(out["modules"])), ("error", "cache", 2))
        self.kit.error, self.kit.answer = None, "nothing"
        out = self.run_(self.lab.lab())
        self.assertEqual((out["state"], out["error"]), ("error", "kit.lab.list answered no list"))

    def test_what_the_game_says_is_data(self):
        self.kit.answer = [{"id": "state", "version": 2.0, "on": 1, "title": " a\n b ", "users": "x", "needs": ["state", 5]},
                           {"id": "Bad Id", "on": True}, "text", {"id": "state", "on": True}, {"id": "sm", "version": "1"}]
        rows = self.run_(self.lab.lab())["modules"]
        self.assertEqual([m["id"] for m in rows], ["state", "sm"])
        self.assertEqual(rows[0], dict(id="state", version=2, status="", title="a b", why="", users=[], decide_by="",
                                       on=False, pending_off=False, needs=["state"]))
        self.assertIsNone(rows[1]["version"])
        self.kit.answer = {}                                              # an empty Lua table
        self.assertEqual(self.run_(self.lab.lab())["modules"], [])

    def test_the_daemon_reads_by_itself_only_when_due(self):
        look = lambda: self.run_(self.lab.look(after=0))     # noqa: E731
        self.wanted = False
        self.assertIsNone(look())                                         # no extension declares a module
        self.wanted, self.word = True, "standby"
        self.assertIsNone(look())                                         # never from standby
        self.word, self.kit.known = "online", manifest(lab=False)
        self.assertIsNone(look())                                         # a WuxianKit without a lab
        self.kit.known, self.sid = manifest(), None
        self.assertIsNone(look())                                         # no UI session
        self.assertEqual(self.kit.reads, [])
        self.sid = 7
        self.assertEqual([m["id"] for m in look()], ["state", "sm"])
        self.assertIsNone(look())                                         # once a UI session
        self.lab.heard("kit.changed")
        self.assertIsNotNone(look())                                      # a switch may have been flipped
        self.kit.error = ApiError(504, "timeout", "x")
        self.lab.heard("kit.changed")
        self.assertIsNone(look())                                         # it failed: not again before the next event
        self.assertIsNone(look())
        self.assertEqual(self.kit.reads, ["kit.lab.list"] * 3)
        self.kit.error = None
        self.lab.heard("kit.ready")                                       # a login or a reload
        self.assertIsNone(self.lab.known())
        self.assertIsNotNone(look())
        self.assertEqual(self.changes, [1, 1])                            # the first read, and the one after kit.ready

    def test_it_only_reads(self):
        """the one capability it names is the read; the module has no call that could change a switch"""
        import inspect

        from wuxianworkshop.daemon import lab
        self.assertEqual(V.LAB_LIST, "kit.lab.list")
        source = inspect.getsource(lab)
        self.assertEqual(source.count("kit_read("), 1)
        self.assertNotIn("call_exposed", source)


class Api(unittest.TestCase):
    """GET /api/lab over a real daemon, WuxianKit a stand-in"""

    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.env = mock.patch.dict(os.environ, {"WUXIAN_HOME": str(Path(cls.tmp.name) / "home")})
        cls.env.start()
        cls.addons = Path(cls.tmp.name) / "client" / "Interface" / "AddOns"
        (cls.addons / "WoWBridge").mkdir(parents=True)
        MB.install(cls.addons, pool=16)
        (cls.addons / "WuxianKit").mkdir()
        (cls.addons / "WuxianKit" / "WuxianKit.toc").write_text("## Interface: 16001\n## Version: 0.10.6\n",
                                                               encoding="utf-8")
        cls.handle = daemon.start(worker_factory=lambda on_debug, log: FakeGame(cls.addons, on_debug=on_debug, log=log),
                                  mutex_name=MUTEX + "L", extension_approval="auto")
        cls.calls, cls.manifest = [], manifest()

        async def call_exposed(addon, name, args=None, timeout_ms=10000, shared=None, most=None):
            cls.calls.append(name)
            if name == "kit.revision":
                return {"ok": True, "result": {"revision": cls.manifest["revision"]}}
            if name == "kit.manifest":
                return {"ok": True, "result": cls.manifest}
            if name == "kit.lab.list":
                return {"ok": True, "result": MODULES}
            raise ApiError(400, "call_failed", f"WuxianKit.{name} is not exposed")

        async def addon_api(addon=None, brief=False, shared=None):
            return {"addon": "WuxianKit", "exposed": [{"name": n} for n in ("kit.revision", "kit.manifest")], "topics": {}}

        cls.handle.service.call_exposed, cls.handle.service.addon_api = call_exposed, addon_api

    @classmethod
    def tearDownClass(cls):
        cls.handle.stop()
        cls.env.stop()
        cls.tmp.cleanup()

    def test_the_page_reads_it(self):
        svc = self.handle.service
        out = request(self.handle, "GET", "/api/lab?refresh=1")
        self.assertEqual((out["state"], out["source"]), ("ok", "game"))
        self.assertEqual([(m["id"], m["on"], m["version"], m["status"]) for m in out["modules"]],
                         [("state", True, 1, "试验"), ("sm", False, 1, "试验")])
        self.assertEqual(svc.local.lab_known(), out["modules"])           # what the extensions' rows are judged by
        self.calls.clear()
        with mock.patch.object(svc, "link_word", lambda: "standby"):
            out = request(self.handle, "GET", "/api/lab")                 # standing by: the kept answer, nothing asked
            self.assertEqual((out["state"], out["source"], len(out["modules"])), ("ok", "cache", 2))
            self.assertEqual([c for c in self.calls if not c.startswith(("kit.app", "kit.local"))], [])
            #                                                               (the apps' own reconciling may ask kit.apps)
            request(self.handle, "GET", "/api/lab?refresh=1")
            self.assertIn("kit.lab.list", self.calls)

    def test_an_extension_that_declares_a_module(self):
        """the daemon reads the modules by itself for it (after kit.changed, the link online), and its row says which
        of them the game does not give; the rows are told to have changed"""
        svc = self.handle.service
        folder = make_extension(Path(self.tmp.name) / "ext" / "watcher", "watcher", lab={"state": 1, "sm": 1})
        row = request(self.handle, "POST", "/api/local/add", {"path": str(folder)})
        self.addCleanup(request, self.handle, "POST", "/api/local/remove", {"id": "watcher"})
        self.assertEqual(row["lab"], {"sm": 1, "state": 1})
        request(self.handle, "GET", "/api/lab?refresh=1")                 # (the manifest is known: it lists kit.lab.list)
        svc.labside.heard("kit.ready")                                    # a login: nothing kept
        self.assertEqual(request(self.handle, "GET", "/api/local")["extensions"][0]["lab_unmet"], [])   # not known yet
        before = request(self.handle, "GET", "/api/local")["revision"]
        self.calls.clear()
        with mock.patch.object(lab, "LOOK_AFTER", 0):
            svc.kit_event("kit.changed", {"revision": "r2"})
            self.assertTrue(until(lambda: svc.labside.known() is not None and not svc.labside.looking))
        self.assertEqual(self.calls.count("kit.lab.list"), 1)
        listing = request(self.handle, "GET", "/api/local")
        self.assertEqual(listing["extensions"][0]["lab_unmet"], [dict(id="sm", needs=1, has=1, why="off")])
        self.assertGreater(listing["revision"], before)
        with mock.patch.object(lab, "LOOK_AFTER", 0):                     # nothing new: not read again
            asyncio.run_coroutine_threadsafe(svc.labside.look(), svc.loop).result(30)
            with mock.patch.object(svc, "link_word", lambda: "standby"):  # and never from standby
                svc.labside.heard("kit.changed")
                self.assertIsNone(asyncio.run_coroutine_threadsafe(svc.labside.look(), svc.loop).result(30))
        self.assertEqual(self.calls.count("kit.lab.list"), 1)
        check = request(self.handle, "POST", "/api/local/check", {"id": "watcher"})   # extension_check says it too
        self.assertIn("watcher needs the lab module sm 1, which is off",
                      " ".join(p["message"] for p in check["problems"] if p["where"].endswith("lab.sm")))

    def test_there_is_nothing_to_post(self):
        with self.assertRaises(urllib.error.HTTPError) as caught:
            request(self.handle, "POST", "/api/lab", {"id": "state", "on": True})
        self.assertEqual(caught.exception.code, 405)
        caught.exception.close()


if __name__ == "__main__":
    unittest.main()
