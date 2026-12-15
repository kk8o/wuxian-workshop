"""Local extensions over a real daemon (a FakeGame link; WuxianKit's calls answered here, tests/local/fixture_ext.py as
the extension): the HTTP routes and their errors, SSE's `event: local`, local_call to a local extension and to the
game's WuxianKit (see / keep / point only), an extension's own calls, its source's items as journal events, its apps
declared (again after kit.ready only when they changed) and forgotten, the extensions with a local part told to
WuxianKit for its window (kit.local.set), the reactions (a game source through the
temporary app, a local source directly), new_extension, the MCP tools over /mcp and the command line; and packages and
the game half of an extension (/api/local/pack, /api/local/install, a .zip given to /api/local/add), whose game addons
go into the FakeGame's AddOns folder."""
import asyncio
import concurrent.futures
import contextlib
import hashlib
import io
import json
import os
import re
import shutil
import tempfile
import time
import unittest
import urllib.error
import urllib.request
from pathlib import Path
from unittest import mock

from tests.daemon.test_server import MUTEX, FakeGame
from tests.local.util import make_extension, until
from wuxianworkshop import scaffold
from wuxianworkshop.cli import main as cli
from wuxianworkshop.core import mailbox as MB
from wuxianworkshop.daemon import server as daemon
from wuxianworkshop.daemon.api import ApiError
from wuxianworkshop.local import pack as K
from wuxianworkshop.local.reactions import GAME_KINDS

KIT_MANIFEST = {"protocol": 1, "revision": "r1", "extensions": [
    {"id": "sense", "state": "on", "capabilities": [{"id": "sense.bags", "kind": "see", "title": "背包", "args": {}}]},
    {"id": "tune", "state": "on", "capabilities": [{"id": "tune.cvar.set", "kind": "do", "title": "设置", "args": {}}]},
    {"id": "guide", "state": "off", "capabilities": [{"id": "guide.note", "kind": "point", "title": "提示"}]}]}
SYNC_MANIFEST = dict(KIT_MANIFEST, extensions=KIT_MANIFEST["extensions"] + [
    {"id": "kit", "state": "on", "builtin": True, "capabilities": [{"id": "kit.local.sync", "kind": "do", "title": "本机"}]}])
ZED_MANIFEST = {"protocol": 1, "revision": "r2", "extensions": [{"id": "zed", "state": "on", "capabilities": []}]}

# what WuxianKit's sources take in a temporary app's hear (Decl.lua's Entry: each source's check), as Kit refuses them
KIT_TOPICS = ("combat", "aura", "growth", "quest", "travel", "guild")       # Extensions/Game/Game.lua TOPICS
KIT_KINDS = ("combat.start", "combat.end", "danger", "cast.at_me", "kill", "death", "alive", "spell.big", "target",
             "aura.gift", "aura.bad", "xp", "level", "talent", "spell.new", "quest.accept", "quest.progress",
             "quest.ready", "quest.turnin", "zone", "taxi", "rest", "guild.join", "guild.leave", "guild.achievement",
             "guild.level")                                                  # and KINDS
SOURCES_MANIFEST = dict(KIT_MANIFEST, extensions=KIT_MANIFEST["extensions"] + [
    {"id": "game", "state": "on", "capabilities": [],
     "sources": [{"name": "game", "values": list(KIT_TOPICS),                    # (kinds: WuxianKit 0.10.5's)
                  "kinds": {t: [k for k in KIT_KINDS if GAME_KINDS[k] == t] for t in KIT_TOPICS}}]},
    {"id": "kit", "state": "on", "capabilities": [], "sources": [{"name": "bus"}]},
    {"id": "chat", "state": "on", "capabilities": [], "sources": [{"name": "chat", "values": ["*", "guild"]}]}])


def kit_refuses(entry):
    """why WuxianKit refuses a hear entry (its source's check), or None"""
    source, _, what = entry.partition(":")
    if source == "game":
        ok = what == "*" or what in KIT_TOPICS or what in KIT_KINDS
    elif source == "bus":
        base = what[:-2] if what.endswith(".*") else what
        ok = bool(re.match(r"^[a-z][a-z0-9_.]*$", base)) and not base.endswith(".") \
            and base.split(".")[0] not in ("kit", "app")
    elif source in ("chat", "route", "ui"):
        ok = True
    else:
        return f"no source {source}"
    return None if ok else f"{entry}: not a {source} source's"


def with_game(folder, eid, name, addon_version="1.2.0", **fields):
    """an extension's folder with a game addon (addons/<name>: a .toc and core.lua), written over what is there"""
    side = Path(folder) / "addons" / name
    side.mkdir(parents=True, exist_ok=True)
    (side / f"{name}.toc").write_text(f"## Interface: 16001\n## Title: {name}\n## Version: {addon_version}\n\ncore.lua\n",
                                      encoding="utf-8", newline="\n")
    (side / "core.lua").write_text("print('core')\n", encoding="utf-8", newline="\n")
    return make_extension(folder, eid, addons=[name], **fields)


class Kit:
    """WuxianKit in the game as the daemon's Service calls it: what it was asked (calls), the answers of a kit 0.7:
    the apps it was told of (apps: id -> declaration), on: the ids that run, why: how an app's last run ended,
    items: an app's items (kit.app.recent), reports: what kit.app.report was given. syncs: it takes kit.local.sync (I3),
    hashes: the hash it keeps of each app declared by it, refuse: apps it refuses"""

    def __init__(self, svc):
        self.svc, self.calls, self.apps, self.on, self.roster = svc, [], {}, set(), None
        self.why, self.items, self.reports = {}, {}, []
        self.syncs, self.hashes, self.refuse = False, {}, set()
        self.temps = {}                          # a temporary app that runs -> its hear

    def rows(self):
        return [dict(id=app, on=app in self.on, local=decl.get("local"),
                     **{k: decl[k] for k in ("driver", "link") if k in decl}) for app, decl in self.apps.items()] + \
            [dict(id=app, on=True, temp=True, hidden=True) for app in self.temps]   # (hidden: listed while it runs)

    def sync(self, args):
        """kit.local.sync as I3 has it"""
        if "extensions" in args:
            self.roster = json.loads(json.dumps(args["extensions"]))
        out = dict(same=[], declared=[], need=[], refused=[], forgot=[])
        for a in args["apps"]:
            if a["app"] in self.refuse:
                out["refused"].append({"app": a["app"], "why": "no such source\nstack ..."})
            elif "decl" in a:
                self.apps[a["app"]] = json.loads(json.dumps(a["decl"]))
                self.hashes[a["app"]] = a["hash"]
                out["declared"].append(a["app"])
            elif self.hashes.get(a["app"]) == a["hash"] and a["app"] in self.apps:
                out["same"].append(a["app"])
            else:
                out["need"].append(a["app"])
        named = {a["app"] for a in args["apps"]} | set(args.get("keep") or ())
        for app in [a for a, decl in self.apps.items() if decl.get("local") and a not in named]:
            self.apps.pop(app)
            self.hashes.pop(app, None)
            self.on.discard(app)
            out["forgot"].append(app)
        return dict(out, revision=self.revision(), apps=self.rows(), **({"count": len(self.roster)} if "extensions"
                                                                         in args else {}))

    def status(self, app):
        if app not in self.apps:
            raise ApiError(400, "call_failed", f"no app {app}\nstack ...")
        newest = max([i["id"] for i in self.items.get(app, [])] or [0])
        return dict(app=app, on=app in self.on, lease=600, next=newest,
                    **(dict(sent=newest) if app in self.on else dict(why=self.why.get(app))))

    def emit(self, topic, data):
        self.svc.on_debug("EVENT", json.dumps({"a": "WuxianKit", "t": topic, "d": data}))

    def revision(self):
        """the manifest's revision: another whenever the apps' declarations are, as WuxianKit's hash has them"""
        if not self.apps:
            return KIT_MANIFEST["revision"]
        return "r1-" + hashlib.sha1(json.dumps(self.apps, sort_keys=True).encode()).hexdigest()[:8]

    async def call_exposed(self, addon, name, args=None, timeout_ms=10000, shared=None, most=None):
        self.calls.append((name, args))
        if name == "kit.app.declare":
            result = {"app": args["app"], "changed": self.apps.get(args["app"]) != args}
            self.apps[args["app"]] = json.loads(json.dumps(args))
        elif name == "kit.revision":
            result = {"revision": self.revision()}
        elif name == "kit.manifest":
            result = dict(KIT_MANIFEST, revision=self.revision())
        elif name == "kit.apps":
            result = self.rows()
        elif name == "kit.local.sync" and self.syncs:
            result = self.sync(args)
        elif name == "kit.app.describe":
            if args["app"] not in self.apps:
                raise ApiError(400, "call_failed", f"no app {args['app']}\nstack ...")
            result = {"app": args["app"], "by": "agent", "temp": False, "decl": dict(self.apps[args["app"]], lease=120)}
        elif name == "kit.app.forget":
            if self.apps.pop(args["app"], None) is None:
                raise ApiError(400, "call_failed", f"no app {args['app']}\nstack ...")
            self.on.discard(args["app"])
            result = {"app": args["app"]}
        elif name == "kit.app.open" and "temp" not in args:
            result = self.status(args["app"])
            self.on.add(args["app"])
            result = self.status(args["app"])
        elif name == "kit.app.open":
            hear = (args.get("temp") or {}).get("hear", [])
            for entry in hear:                   # one entry refused: the whole declaration is
                if kit_refuses(entry):
                    raise ApiError(400, "call_failed", f"hear: {kit_refuses(entry)}\nstack ...")
            if len(hear) > 16:                   # WuxianKit's app.hear.max
                raise ApiError(400, "call_failed", "hear: at most 16 entries\nstack ...")
            self.temps[args["app"]] = list(hear)
            result = {"on": True}
        elif name == "kit.app.status":
            result = self.status(args["app"])
        elif name == "kit.app.recent":
            self.status(args["app"])
            items = [i for i in self.items.get(args["app"], []) if i["id"] > args.get("since", 0)]
            result = {"items": items, "next": max([i["id"] for i in self.items.get(args["app"], [])] or [0])}
        elif name == "kit.app.report":
            self.reports.append(json.loads(json.dumps(args)))
            result = {"kept": True}
        elif name == "kit.app.stop":
            self.temps.pop(args["app"], None)
            if args["app"] in self.on:
                self.on.discard(args["app"])
                self.why[args["app"]] = args.get("why") or "stopped"
            result = {"on": False}
        elif name == "kit.local.set":
            self.roster = json.loads(json.dumps(args["extensions"]))
            result = {"count": len(self.roster)}
        elif name == "sense.bags":
            result = {"free": 12, "args": args}
        elif name == "kit.local.sync":           # (WoWBridge's words for a WuxianKit without it)
            raise ApiError(400, "call_failed", f"WuxianKit has no {name} (an older WuxianKit?)")
        else:
            raise ApiError(400, "call_failed", f"WuxianKit.{name} is not exposed")
        return {"addon": addon, "name": name, "ok": True, "result": result}

    def asked(self, name):
        return [args for n, args in self.calls if n == name]


class LocalDaemon:
    """a daemon of its own for a TestCase class (LETTER: its mutex), WuxianKit's calls answered by a Kit, and the
    helpers; each test leaves no extension and no reaction behind. APPROVAL: its extension_approval ("auto": nobody
    is asked before an extension runs, as most tests want; None: as a daemon is started, which asks)"""
    LETTER = "L"
    APPROVAL = "auto"

    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.root = Path(cls.tmp.name).resolve()
        cls.env = mock.patch.dict(os.environ, {"WUXIAN_HOME": str(cls.root / "home")})
        cls.env.start()
        state = cls.root / "home" / "state"
        state.mkdir(parents=True)
        (state / "kit-manifest.json").write_text(json.dumps(KIT_MANIFEST), encoding="utf-8")
        addons = cls.root / "client" / "Interface" / "AddOns"
        (addons / "WoWBridge").mkdir(parents=True)
        MB.install(addons, pool=16)
        cls.handle = daemon.start(worker_factory=lambda on_debug, log: FakeGame(addons, on_debug=on_debug, log=log),
                                  mutex_name=MUTEX + cls.LETTER, extension_approval=cls.APPROVAL)
        cls.svc = cls.handle.service
        cls.kit = Kit(cls.svc)
        cls.svc.call_exposed = cls.kit.call_exposed
        cls.svc.kitside.kit_manifest_known = lambda: KIT_MANIFEST
        cls.addons = addons

    @classmethod
    def tearDownClass(cls):
        cls.handle.stop()
        cls.env.stop()
        cls.tmp.cleanup()

    def setUp(self):
        self.kit.calls.clear()
        self.kit.apps.clear()
        self.kit.on.clear()
        self.kit.roster = None
        self.kit.why.clear()
        self.kit.items.clear()
        self.kit.reports.clear()
        self.kit.syncs = False
        self.kit.hashes.clear()
        self.kit.refuse.clear()
        self.svc.kitside.kit_manifest_known = lambda: KIT_MANIFEST
        self.svc.apps.sync_missing = None
        self.svc.apps.ready_session = None                      # (one UI session for all the tests: each a new one)
        self.svc.apps.up_session = None
        self.svc.apps.sync_known.clear()

    def tearDown(self):
        self.ok("POST", "/api/reactions/clear", {})
        for row in self.svc.local.rows():                  # each test leaves no extension behind
            status, _ = self.call("POST", "/api/local/remove", {"id": row["id"]})
            self.assertEqual(status, 200)

    # --- helpers

    def call(self, method, path, body=None):
        req = urllib.request.Request(self.handle.url.rstrip("/") + path, method=method,
                                     data=json.dumps(body).encode() if body is not None else None,
                                     headers={"Authorization": f"Bearer {self.handle.token}",
                                              "Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=120) as resp:
                return resp.status, json.loads(resp.read())
        except urllib.error.HTTPError as e:
            with e:
                return e.code, json.loads(e.read())
        finally:                                           # the round a change started in the background: done first
            self.settled()

    def settled(self):
        """the background round of reconciling the last change started (reconcile_later) has ended"""
        future = self.svc.apps.reconciling
        if future is not None:
            try:
                future.result(30)
            except Exception:
                pass

    def ok(self, method, path, body=None):
        status, res = self.call(method, path, body)
        self.assertEqual(status, 200, res)
        return res

    def fails(self, method, path, body, status, code):
        got, res = self.call(method, path, body)
        self.assertEqual((got, res["error"]["code"]), (status, code), res)
        return res["error"]["message"]

    def add(self, eid="fx", **fields):
        folder = make_extension(self.root / "ext" / eid, eid, **fields)
        return self.ok("POST", "/api/local/add", {"path": str(folder)}), folder

    def events(self, topic):
        res = self.ok("POST", "/api/addon_events", {"addon": "local", "topic": topic, "since": 0})
        return [e["data"] for e in res["events"]]


class LocalApi(LocalDaemon, unittest.TestCase):
    # --- HTTP

    def test_http_routes(self):
        row, folder = self.add()
        self.assertEqual((row["id"], row["state"]), ("fx", "stopped"))
        listing = self.ok("GET", "/api/local")
        self.assertEqual([r["id"] for r in listing["extensions"]], ["fx"])
        self.assertGreaterEqual(listing["revision"], 1)
        res = self.ok("POST", "/api/local/call", {"cap": "fx.echo", "args": {"text": "你好"}})
        self.assertEqual((res["result"]["text"], res["result"]["caller"]), ("你好", {"by": "agent"}))
        self.assertEqual(self.ok("GET", "/api/local")["extensions"][0]["state"], "running")
        manifest = self.ok("GET", "/api/local/manifest")
        ext = manifest["extensions"][0]
        self.assertEqual((ext["id"], ext["runtime"], ext["state"]), ("fx", "local", "on"))
        self.assertIn("fx.emit", [c["id"] for c in ext["capabilities"]])
        row = self.ok("POST", "/api/local/set", {"id": "fx", "options": {"volume": 70}})
        self.assertEqual(row["options"][0]["value"], 70)
        logs = self.ok("GET", "/api/local/logs?id=fx")
        self.assertIn("fixture up", [line["text"] for line in logs["lines"]])
        self.assertEqual(self.ok("POST", "/api/local/check", {"id": "fx"})["ok"], True)
        res = self.ok("POST", "/api/local/load", {"id": "fx"})
        self.assertEqual((res["row"]["state"], res["check"]["ok"]), ("running", True))
        self.assertEqual(self.ok("POST", "/api/local/stop", {"id": "fx"})["state"], "stopped")
        self.assertEqual(self.ok("POST", "/api/local/set", {"id": "fx", "enabled": False})["state"], "off")
        self.fails("POST", "/api/local/call", {"cap": "fx.echo", "args": {}}, 404, "no_capability")
        self.ok("POST", "/api/local/set", {"id": "fx", "enabled": True})
        for method, path, body, status, code in (
                ("POST", "/api/local/add", {"path": "relative"}, 400, "bad_request"),
                ("POST", "/api/local/add", {"path": str(self.root / "nothing")}, 400, "bad_manifest"),
                ("POST", "/api/local/load", {"id": "ghost"}, 404, "not_found"),
                ("POST", "/api/local/set", {"id": "fx", "options": {"volume": 500}}, 400, "bad_option"),
                ("GET", "/api/local/logs?id=fx&limit=0", None, 400, "bad_request"),
                ("POST", "/api/local/call", {"cap": "fx.picky", "args": {"n": "x"}}, 400, "bad_args"),
                ("POST", "/api/local/call", {"cap": "fx.boom"}, 422, "failed"),
                ("POST", "/api/local/call", {"cap": "fx.ghost"}, 404, "no_capability"),
                ("POST", "/api/local/call", {"cap": "fx.echo", "args": [1]}, 400, "bad_args"),
                ("POST", "/api/local/call", {"cap": "nodot"}, 400, "bad_request"),
                ("POST", "/api/local/new", {"id": "chat"}, 400, "bad_request"),
                ("POST", "/api/local/new", {"id": "fy", "folder": str(folder)}, 409, "folder_not_empty"),
                ("POST", "/api/reactions/set", {"hear": "nothing"}, 400, "bad_args")):
            self.fails(method, path, body, status, code)
        res = self.ok("POST", "/api/local/remove", {"id": "fx"})
        self.assertEqual(res, dict(removed=True, id="fx", path=str(folder), kept=None, addons=[], reconcile="pending"))
        self.assertEqual(self.ok("GET", "/api/local")["extensions"], [])

    # --- packages and the game half

    def row(self, eid):
        return next(r for r in self.ok("GET", "/api/local")["extensions"] if r["id"] == eid)

    def test_what_the_host_knows_of_the_game(self):
        host = self.svc.local
        self.assertEqual(host.taken_ids(), {"sense": None, "tune": None, "guide": None})   # WuxianKit's own, and
                                                                               # the addon each is of (not said here)
        self.assertEqual(Path(host.game_addons()), self.addons)
        self.assertIsNone(host.kit())                                          # (this manifest does not say)
        host.client_interface()                                                # never an error
        folder = make_extension(self.root / "ext" / "zed", "zed")
        with mock.patch.object(self.svc.kitside, "kit_manifest_known", return_value=dict(ZED_MANIFEST, kit="0.7.1")):
            self.assertEqual((host.taken_ids(), host.kit()), ({"zed": None}, "0.7.1"))
            self.assertIn("zed", self.fails("POST", "/api/local/add", {"path": str(folder)}, 400, "bad_manifest"))
        self.ok("POST", "/api/local/add", {"path": str(folder)})               # free again: it is added

    def test_pack_and_install(self):
        self.add()
        folder = with_game(self.root / "ext" / "gx", "gx", "WuxianGx")
        row = self.ok("POST", "/api/local/add", {"path": str(folder)})
        self.assertEqual(row["addons"], [dict(folder="WuxianGx", version="1.2.0", state="missing")])
        res = self.ok("POST", "/api/local/install", {"id": "gx"})
        self.assertEqual(res, dict(id="gx", restart=True, addons=[dict(folder="WuxianGx", state="installed",
                                                                       was="missing", version="1.2.0", kept=None)],
                                   hint="WuxianGx: new in the game's AddOns, restart the game to load it"))
        self.assertTrue((self.addons / "WuxianGx" / "core.lua").is_file())
        self.assertEqual(self.row("gx")["addons"], [dict(folder="WuxianGx", version="1.2.0", state="current")])
        res = self.ok("POST", "/api/local/install", {"id": "gx"})
        self.assertEqual((res["addons"][0]["state"], res["restart"], res["hint"]), ("current", False, None))
        res = self.ok("POST", "/api/local/load", {"id": "gx"})                 # a load says the same three
        self.assertEqual((res["addons"][0]["state"], res["restart"], res["hint"], res["check"]["ok"]),
                         ("current", False, None, True))
        res = self.ok("POST", "/api/local/load", {"id": "fx"})
        self.assertEqual((res["addons"], res["restart"], res["hint"]), ([], False, None))
        packed = self.ok("POST", "/api/local/pack", {"id": "gx"})
        self.assertEqual(sorted(packed), ["file", "files", "id", "sha256", "size", "skipped", "summary", "unpacked",
                                          "version", "warnings"])
        self.assertEqual((packed["summary"]["from"], packed["summary"]["package"]["sha256"], len(packed["warnings"])),
                         ("package", packed["sha256"], 1))
        self.assertIn("env sets FIXTURE_MODE", packed["warnings"][0])
        mine = self.ok("POST", "/api/local/summary", {"id": "gx"})             # the same facts, of the folder
        self.assertEqual((mine["from"], mine["where"], mine["risk"], mine["package"], mine["local"]),
                         ("folder", "both", "local", None, packed["summary"]["local"]))
        self.assertEqual(mine["game"], [dict(folder="WuxianGx", title="WuxianGx", notes=None, version="1.2.0",
                                             author=None, requires={}, lab={}, needs=[],
                                             path=str(self.addons / "WuxianGx"),
                                             cannot=None)])
        self.assertEqual(self.ok("POST", "/api/local/summary", {"path": packed["file"]}), packed["summary"])
        facts = {k: v for k, v in mine.items() if k != "fingerprint"}          # (by its id: with what a yes allows)
        self.assertEqual(self.ok("POST", "/api/local/summary", {"path": str(folder)}), facts)
        self.assertEqual(self.ok("GET", "/api/local/summary?id=gx"), mine)     # the App reads it so
        rows = {r["id"]: r["fingerprint"] for r in self.ok("GET", "/api/local")["extensions"]}
        self.assertEqual((len(mine["fingerprint"]), rows["gx"]), (64, mine["fingerprint"]))
        self.fails("GET", "/api/local/summary", None, 400, "bad_request")
        self.fails("GET", "/api/local/summary?id=ghost", None, 404, "not_found")
        for body, status, code in (({}, 400, "bad_request"), ({"id": "ghost"}, 404, "not_found"),
                                   ({"path": "relative.zip"}, 400, "bad_request"),
                                   ({"path": str(self.root / "nothing")}, 404, "not_found")):
            self.fails("POST", "/api/local/summary", body, status, code)
        self.assertEqual((packed["id"], packed["version"], packed["file"]),
                         ("gx", "0.1.0", str(self.root / "home" / "packages" / "gx-0.1.0.zip")))
        self.assertEqual(K.read(packed["file"])["id"], "gx")
        there = self.root / "there"
        self.assertEqual(self.ok("POST", "/api/local/pack", {"id": "gx", "to": str(there)})["file"],
                         str(there / "gx-0.1.0.zip"))
        self.assertEqual(self.ok("POST", "/api/local/pack", {"id": "gx", "to": str(there / "mine.zip")})["file"],
                         str(there / "mine.zip"))
        for path, body, status, code in (
                ("/api/local/pack", {"id": "ghost"}, 404, "not_found"),
                ("/api/local/pack", {}, 400, "bad_request"),
                ("/api/local/pack", {"id": "gx", "to": "relative"}, 400, "bad_request"),
                ("/api/local/pack", {"id": "gx", "to": 7}, 400, "bad_request"),
                ("/api/local/install", {"id": "ghost"}, 404, "not_found"),
                ("/api/local/install", {}, 400, "bad_request"),
                ("/api/local/install", {"id": "fx"}, 400, "no_addons")):
            self.fails("POST", path, body, status, code)
        with mock.patch.object(self.svc.local, "addons_dir", return_value=None):
            self.fails("POST", "/api/local/install", {"id": "gx"}, 503, "no_game_folder")
            self.assertEqual(self.row("gx")["addons"][0]["state"], "unknown")
            res = self.ok("POST", "/api/local/load", {"id": "gx"})
            self.assertEqual((res["addons"][0]["state"], res["restart"], res["check"]["ok"]), ("unknown", False, True))
            self.assertIn("extension_install gx", res["hint"])
        res = self.ok("POST", "/api/local/remove", {"id": "gx"})
        (gone,) = res.pop("addons")
        self.assertEqual(res, dict(removed=True, id="gx", path=str(folder), kept=None, reconcile="pending"))
        self.assertEqual((gone.pop("kept") is not None, gone),                 # (kept: where the history has it)
                         (True, dict(folder="WuxianGx", removed=True, why=None)))
        self.assertFalse((self.addons / "WuxianGx").exists())
        self.assertTrue((folder / "main.py").is_file())

    def test_an_addon_that_is_someone_elses(self):
        theirs = self.addons / "WuxianHx"
        theirs.mkdir()
        self.addCleanup(shutil.rmtree, theirs, True)
        (theirs / "theirs.lua").write_text("-- not ours\n", encoding="utf-8")
        self.ok("POST", "/api/local/add", {"path": str(with_game(self.root / "ext" / "hx", "hx", "WuxianHx"))})
        self.assertEqual(self.row("hx")["addons"], [dict(folder="WuxianHx", version="1.2.0", state="foreign",
                                                         same=False, there=None)])
        self.assertEqual(self.row("hx")["player"]["action"], "replace_addon")   # only the player says 替换
        self.assertEqual((self.ok("GET", "/api/local/summary?id=hx")["replaces"]), [])   # no approval replaces it
        for replace in (None, [], [{"folder": "WuxianHx", "there": "1.0"}], [{"folder": "Other", "there": None}]):
            status, res = self.call("POST", "/api/local/install", {"id": "hx", "replace": replace})
            self.assertEqual((status, res["error"]["code"]), (409, "addon_exists"), res)
            self.assertEqual((res["done"], res["error"]["done"]), ([], []))    # what it installed before that
            self.assertEqual({k: res["error"][k] for k in ("folder", "same", "there", "newer")},
                             dict(folder="WuxianHx", same=False, there=None, newer=False))
        for replace in (True, False, "same", "yes", 1, ["WuxianHx"], [{"there": None}]):   # no list of {folder, there}
            self.fails("POST", "/api/local/install", {"id": "hx", "replace": replace}, 400, "bad_request")
        res = self.ok("POST", "/api/local/load", {"id": "hx"})                 # it runs all the same, and says so
        self.assertEqual((res["row"]["state"], res["addons"], res["check"]["ok"]), ("running", [], False))
        self.assertEqual([p["level"] for p in res["check"]["problems"] if p["where"] == "addons"], ["error"])
        res = self.ok("POST", "/api/local/remove", {"id": "hx"})
        self.assertEqual(res["addons"], [dict(folder="WuxianHx", removed=False, kept=None, why="foreign")])
        self.assertNotIn("hint", res)
        self.assertEqual(os.listdir(theirs), ["theirs.lua"])

    def test_replacing_an_addon_installed_by_hand(self):
        theirs = self.addons / "WuxianRx"
        theirs.mkdir()
        self.addCleanup(shutil.rmtree, theirs, True)
        (theirs / "WuxianRx.toc").write_text("## Title: WuxianRx\n## Author: Tim\n## Version: 1.1.1\n\nold.lua\n",
                                             encoding="utf-8")
        (theirs / "old.lua").write_text("-- by hand\n", encoding="utf-8")
        folder = with_game(self.root / "ext" / "rx", "rx", "WuxianRx")
        toc = folder / "addons" / "WuxianRx" / "WuxianRx.toc"
        toc.write_text(toc.read_text(encoding="utf-8").replace("## Version", "## Author: Tim\n## Version"),
                       encoding="utf-8")
        self.ok("POST", "/api/local/add", {"path": str(folder)})
        self.addCleanup(self.call, "POST", "/api/local/remove", {"id": "rx"})
        row = self.row("rx")
        self.assertEqual(row["addons"], [dict(folder="WuxianRx", version="1.2.0", state="foreign", same=True,
                                              there="1.1.1")])
        self.assertEqual(row["player"]["action"], "replace_addon")
        self.assertIn("手动安装", row["player"]["text"])
        status, res = self.call("POST", "/api/local/install", {"id": "rx"})       # no replace: as before
        self.assertEqual((status, res["error"]["code"], res["error"]["same"], res["error"]["there"]),
                         (409, "addon_exists", True, "1.1.1"))
        self.assertIn("--replace", res["error"]["message"])
        summary = self.ok("GET", "/api/local/summary?id=rx")                    # what a yes would replace
        self.assertEqual(summary["replaces"], [dict(folder="WuxianRx", there="1.1.1", same=True, newer=False)])
        self.assertEqual(summary["fingerprint"], row["fingerprint"])             # the row's and the summary's: one
        self.assertEqual({k: summary["game"][0][k] for k in ("cannot", "same", "there", "newer")},
                         dict(cannot="foreign", same=True, there="1.1.1", newer=False))
        status, res = self.call("POST", "/api/local/install", {"id": "rx", "replace": [{"folder": "WuxianRx",
                                                                                    "there": "1.0.0"}]})
        self.assertEqual((status, res["error"]["code"]), (409, "addon_exists"))   # not the version it says now
        res = self.ok("POST", "/api/local/install", {"id": "rx", "replace": [{"folder": "WuxianRx", "there": "1.1.1"}]})
        self.assertTrue(res["restart"])
        (got,) = res["addons"]
        self.assertEqual((got["state"], got["was"], got["kept"] is not None), ("installed", "foreign", True))
        self.assertTrue((theirs / "core.lua").is_file())
        self.assertFalse((theirs / "old.lua").exists())
        self.assertIn("kept in the history", res["hint"])
        self.assertEqual(self.row("rx")["addons"][0]["state"], "current")
        self.assertNotEqual((self.row("rx")["player"] or {}).get("action"), "replace_addon")

    def test_a_package_from_the_folder_to_another_computer(self):
        folder = with_game(self.root / "ext" / "px", "px", "WuxianPx")
        home, sent = self.root / "home" / "extensions", self.root / "sent"
        self.ok("POST", "/api/local/add", {"path": str(folder)})
        packed = self.ok("POST", "/api/local/pack", {"id": "px", "to": str(sent)})
        status, res = self.call("POST", "/api/local/add", {"path": packed["file"]})    # never over a linked one
        self.assertEqual((status, res["error"]["code"], res["path"]), (409, "extension_exists", str(folder)), res)
        self.assertIn("extension_remove px", res["error"]["message"])
        self.assertEqual(self.ok("POST", "/api/local/remove", {"id": "px"})["addons"], [])
        row = self.ok("POST", "/api/local/add", {"path": packed["file"]})      # as another computer gets it
        self.assertEqual((row["id"], row["origin"], row["path"], row["approval"], row["allowed"], row["package"]),
                         ("px", "home", str(home / "px"), "needed", False, dict(file=packed["file"], replaced=None)))
        self.assertEqual(row["addons"], [dict(folder="WuxianPx", version="1.2.0", state="missing")])
        self.assertEqual(row["capabilities"], [])                              # nothing of it ran (auto or not)
        for path, body in (("/api/local/install", {"id": "px"}), ("/api/local/load", {"id": "px"}),
                           ("/api/local/call", {"cap": "px.echo", "args": {"text": "a"}})):
            self.fails("POST", path, body, 403, "needs_approval")
        self.assertFalse((self.addons / "WuxianPx").exists())
        row = self.ok("POST", "/api/local/approve", {"id": "px"})              # the player allows it: its game half too
        self.assertEqual((row["approval"], row["addons"]),
                         ("ok", [dict(folder="WuxianPx", version="1.2.0", state="current")]))
        self.assertEqual((row["installed"]["ok"], row["installed"]["restart"]), (True, True))
        self.assertTrue((self.addons / "WuxianPx" / "core.lua").is_file())
        res = self.ok("POST", "/api/local/install", {"id": "px"})
        self.assertEqual((res["addons"][0]["state"], res["restart"], res["hint"]), ("current", False, None))
        res = self.ok("POST", "/api/local/call", {"cap": "px.echo", "args": {"text": "到了"}})
        self.assertEqual(res["result"]["text"], "到了")
        self.ok("POST", "/api/local/set", {"id": "px", "options": {"volume": 70}})
        newer = K.pack(with_game(folder, "px", "WuxianPx", addon_version="1.3.0", version="0.2.0"), sent)["file"]
        status, res = self.call("POST", "/api/local/add", {"path": newer})     # an update: asked first
        self.assertEqual((status, res["error"]["code"], res["old"]["version"], res["new"]["version"], res["same"]),
                         (409, "needs_replace", "0.1.0", "0.2.0", False), res)
        self.assertEqual(res["changes"], [dict(field="version", old="0.1.0", new="0.2.0")])
        self.assertEqual((res["old"]["package"]["file"], res["new"]["package"]["file"]), ("px-0.1.0.zip", "px-0.2.0.zip"))
        offered = res["new"]["package"]["sha256"]
        self.fails("POST", "/api/local/add", {"path": newer, "replace": "yes"}, 409, "needs_replace")
        status, res = self.call("POST", "/api/local/add", {"path": newer, "replace": True, "sha256": "0" * 64})
        self.assertEqual((status, res["error"]["code"], res["sha256"]), (409, "changed", offered), res)   # not the one compared
        self.assertEqual(self.ok("POST", "/api/local/call", {"cap": "px.opts"})["result"], {"volume": 70})   # untouched
        row = self.ok("POST", "/api/local/add", {"path": newer, "replace": True, "sha256": offered})   # asked again
        kept = Path(row["package"]["replaced"])
        self.assertEqual((row["version"], row["path"], row["approval"], row["enabled"], kept.parent),
                         ("0.2.0", str(home / "px"), "needed", True, home / ".removed"))
        self.assertEqual(row["addons"], [dict(folder="WuxianPx", version="1.3.0", state="differs")])
        self.assertEqual(self.svc.local.reg.entry("px")["options"], {"volume": 70})
        self.fails("POST", "/api/local/call", {"cap": "px.echo", "args": {"text": "a"}}, 403, "needs_approval")
        row = self.ok("POST", "/api/local/approve", {"id": "px"})
        self.assertEqual(row["addons"], [dict(folder="WuxianPx", version="1.3.0", state="current")])
        self.assertEqual([(a["folder"], a["state"], a["was"]) for a in row["installed"]["addons"]],
                         [("WuxianPx", "installed", "differs")])
        self.assertEqual(self.ok("POST", "/api/local/call", {"cap": "px.opts"})["result"], {"volume": 70})
        res = self.ok("POST", "/api/local/remove", {"id": "px"})
        self.assertEqual((Path(res["kept"]).parent, [(a["folder"], a["removed"]) for a in res["addons"]]),
                         (home / ".removed", [("WuxianPx", True)]))
        self.assertFalse((self.addons / "WuxianPx").exists())
        self.assertFalse((home / "px").exists())
        self.assertEqual(self.ok("GET", "/api/local")["extensions"], [])

    def test_a_package_that_is_refused(self):
        home, out = self.root / "home" / "extensions", self.root / "refused"
        out.mkdir()
        (out / "junk.zip").write_bytes(b"no zip at all")
        self.fails("POST", "/api/local/add", {"path": str(out / "junk.zip")}, 400, "bad_package")
        self.fails("POST", "/api/local/add", {"path": str(out / "none.zip")}, 400, "bad_package")
        taken = K.pack(make_extension(self.root / "ext" / "zed2", "zed"), out)["file"]
        with mock.patch.object(self.svc.kitside, "kit_manifest_known", return_value=ZED_MANIFEST):   # an id WuxianKit has
            status, res = self.call("POST", "/api/local/add", {"path": taken})
        self.assertEqual((status, res["error"]["code"]), (400, "bad_package"), res)
        self.assertTrue(res["problems"])
        self.assertEqual(res["problems"], res["error"]["problems"])
        good = K.pack(make_extension(self.root / "ext" / "big", "big"), out)["file"]
        with mock.patch.object(K, "MAX_ZIP", 64):
            self.fails("POST", "/api/local/add", {"path": good}, 413, "package_too_big")
        self.assertEqual(self.ok("GET", "/api/local")["extensions"], [])
        self.assertFalse((home / ".incoming").exists())
        self.assertFalse((home / "zed").exists() or (home / "big").exists())

    def test_a_slow_start_is_not_the_calls_time(self):
        """the first call waits for the start (initialize) on top of the call's time: the capability's own timeout, or
        timeout_ms when the caller gives one (shorter or longer)"""
        self.add()
        original = self.svc.local.initialize

        def slow(*args, **kw):
            time.sleep(1.5)
            return original(*args, **kw)
        with mock.patch.object(self.svc.local, "initialize", side_effect=slow):
            res = self.ok("POST", "/api/local/call", {"cap": "fx.echo", "args": {"text": "a"}, "timeout_ms": 1000})
        self.assertEqual(res["result"]["text"], "a")
        msg = self.fails("POST", "/api/local/call", {"cap": "fx.slow", "args": {"seconds": 3}, "timeout_ms": 100},
                         504, "timeout")
        self.assertIn("within 0.1 s", msg)                   # what the caller gave, not the longer of the two
        msg = self.fails("POST", "/api/local/call", {"cap": "fx.slow", "args": {"seconds": 3}}, 504, "timeout")
        self.assertIn("within 1 s", msg)                     # none given: its own timeout (1 s), not 30 s
        res = self.ok("POST", "/api/local/call", {"cap": "fx.slow", "args": {"seconds": 1.3}, "timeout_ms": 5000})
        self.assertEqual(res["result"], {"slept": 1.3})      # given longer than its own: the caller's

    def test_sse_tells_of_changes(self):
        req = urllib.request.Request(f"{self.handle.url.rstrip('/')}/api/events?token={self.handle.token}"
                                     f"&since={self.svc.journal.next_id}&kinds=NONE")
        with urllib.request.urlopen(req, timeout=20) as resp:
            self.add("sse")
            seen, event, data, deadline = [], None, [], time.time() + 20
            while time.time() < deadline and not seen:
                line = resp.readline().decode("utf-8").rstrip("\r\n")
                if line.startswith("event:"):
                    event = line[6:].strip()
                elif line.startswith("data:"):
                    data.append(line[5:].strip())
                elif line == "" and data:
                    if event == "local":
                        seen.append(json.loads("".join(data)))
                    event, data = None, []
        self.assertTrue(seen)
        self.assertEqual([r["id"] for r in seen[0]["extensions"]], ["sse"])
        self.assertGreaterEqual(seen[0]["revision"], 1)

    def test_sse_a_burst_of_changes_is_one_listing(self):
        """twenty changes at once: a listing for the first, the rest in one more (LOCAL_GAP)"""
        self.add("burst")
        req = urllib.request.Request(f"{self.handle.url.rstrip('/')}/api/events?token={self.handle.token}"
                                     f"&since={self.svc.journal.next_id}&kinds=NONE")
        with urllib.request.urlopen(req, timeout=20) as resp:
            while resp.readline().decode("utf-8").strip() != "event: status":     # the stream is up
                pass
            for _ in range(20):
                self.svc.local.changed()
            seen, event, deadline = 0, None, time.time() + 1.5
            resp.fp.raw._sock.settimeout(0.3)
            while time.time() < deadline:
                try:
                    line = resp.readline().decode("utf-8").rstrip("\r\n")
                except (TimeoutError, OSError):
                    continue
                if line == "event: local":
                    seen += 1
        self.assertIn(seen, (1, 2))

    def test_kit_capabilities_and_own_calls(self):
        res = self.ok("POST", "/api/local/call", {"cap": "sense.bags", "args": {"bag": 1}})
        self.assertEqual(res["result"], {"free": 12, "args": {"bag": 1}})
        self.assertIn("proposal", self.fails("POST", "/api/local/call", {"cap": "tune.cvar.set"}, 403, "not_allowed"))
        self.fails("POST", "/api/local/call", {"cap": "guide.note"}, 404, "no_capability")   # its extension is off
        self.fails("POST", "/api/local/call", {"cap": "ghost.thing"}, 404, "no_capability")
        self.add()
        res = self.ok("POST", "/api/local/call", {"cap": "fx.ask", "args": {"cap": "sense.bags", "args": {"bag": 2}}})
        self.assertEqual(res["result"], {"result": {"free": 12, "args": {"bag": 2}}, "error": None})
        res = self.ok("POST", "/api/local/call", {"cap": "fx.ask", "args": {"cap": "tune.cvar.set"}})
        self.assertEqual((res["result"]["error"]["code"], res["result"]["error"]["data"]), (1, {"reason": "not_allowed"}))
        res = self.ok("POST", "/api/local/call", {"cap": "fx.ask", "args": {"cap": "fx.echo", "args": {"text": "x"}}})
        self.assertEqual(res["result"]["result"]["caller"], {"by": "extension", "id": "fx", "chain": ["ext:fx"]})
        self.ok("POST", "/api/local/call", {"cap": "fx.emit", "args": {"text": "说完"}})
        self.assertTrue(until(lambda: self.events("fx.said")))
        item = self.events("fx.said")[0]
        self.assertEqual((item["source"], item["kind"], item["data"]), ("fx", "fx.said", {"text": "说完"}))
        self.assertTrue(self.events("local.changed"))

    def test_apps_declared(self):
        app = {"app": "companion", "title": "语音搭子", "prompt": "companion", "hear": ["game:combat"]}
        _, folder = self.add(apps=[app])
        title = json.loads((folder / "wuxian-extension.json").read_text(encoding="utf-8"))["title"]
        app = dict(app, local={"id": "fx", "title": title})          # the extension it comes with
        self.assertTrue(until(lambda: self.kit.asked("kit.app.declare")))
        self.assertEqual(self.kit.asked("kit.app.declare"), [app])
        self.assertNotIn("launch", self.kit.asked("kit.app.declare")[0])
        self.kit.calls.clear()
        self.kit.emit("kit.ready", {})          # this session's first, after a round that agreed: nothing asked again
        self.assertTrue(until(lambda: self.kit.asked("kit.apps")), self.kit.calls)
        time.sleep(0.3)
        self.assertEqual([n for n, _ in self.kit.calls if n.startswith("kit.app.")], [])
        self.kit.calls.clear()
        self.kit.emit("kit.ready", {})          # another in the same session: WuxianKit loaded anew: compared, the same
        self.assertTrue(until(lambda: self.kit.asked("kit.app.describe")), self.kit.calls)
        time.sleep(0.3)
        self.assertEqual(self.kit.asked("kit.app.declare"), [])
        self.assertEqual(self.kit.asked("kit.app.describe"), [{"app": "companion"}])
        self.kit.apps["companion"]["title"] = "别的"        # the game's is not what it took from us: declared again
        self.kit.calls.clear()
        self.kit.emit("kit.ready", {})
        self.assertTrue(until(lambda: self.kit.asked("kit.app.declare")), self.kit.calls)
        self.assertEqual(self.kit.asked("kit.app.declare"), [app])
        self.kit.calls.clear()
        self.ok("POST", "/api/local/set", {"id": "fx", "enabled": False})     # off with the game online: forgotten now
        self.assertEqual(self.kit.asked("kit.app.forget"), [{"app": "companion"}])
        self.assertEqual(self.kit.apps, {})
        self.ok("POST", "/api/local/set", {"id": "fx", "enabled": True})
        self.assertEqual(self.kit.asked("kit.app.declare"), [app])
        self.kit.calls.clear()
        self.ok("POST", "/api/local/remove", {"id": "fx"})
        self.assertEqual(self.kit.asked("kit.app.forget"), [{"app": "companion"}])

    def test_apps_synced(self):
        """I3: a WuxianKit that takes kit.local.sync gets a round in one call: a declaration it did not say it has in
        this UI session goes with its hash at once (slotsave: else it answers need, one call more), and one more call
        with the declarations it lacks all the same; nothing else is asked (no kit.apps, describe, declare, forget,
        kit.local.set)"""
        self.svc.kitside.kit_manifest_known = lambda: SYNC_MANIFEST
        self.kit.syncs = True
        app = {"app": "companion", "title": "语音搭子", "prompt": "companion", "hear": ["game:combat"]}
        _, folder = self.add(apps=[app])
        title = json.loads((folder / "wuxian-extension.json").read_text(encoding="utf-8"))["title"]
        app = dict(app, local={"id": "fx", "title": title})
        self.assertTrue(until(lambda: self.kit.apps.get("companion") == app), self.kit.calls)
        time.sleep(0.3)
        syncs = [s for s in self.kit.asked("kit.local.sync") if s["apps"]]
        self.assertEqual([[a.get("decl") for a in s["apps"]] for s in syncs][0], [app])     # the first one names it
        self.assertEqual([a.get("decl") for s in syncs[1:] for a in s["apps"]], [None] * (len(syncs) - 1))
        self.assertEqual(syncs[0]["apps"][0]["hash"], self.svc.apps.sync_hash(app))
        self.assertEqual([r["id"] for r in self.kit.roster], ["fx"])
        # (the list itself goes when it changes, as before: kit.local.set; the round's sync then has the same one)
        lone = {n for n, _ in self.kit.calls} - {"kit.local.sync", "kit.local.set", "kit.revision", "kit.manifest"}
        self.assertEqual(lone, set(), self.kit.calls)
        self.kit.calls.clear()
        ready = {"version": "0.11.0", "revision": "r1"}  # (I5: what kit.ready says)
        self.kit.emit("kit.ready", ready)                  # agreed already: one sync, without declarations
        self.assertTrue(until(lambda: self.kit.asked("kit.local.sync")))
        time.sleep(0.3)
        self.assertEqual([n for n, _ in self.kit.calls if n != "kit.revision"], ["kit.local.sync"])
        self.assertNotIn("extensions", self.kit.asked("kit.local.sync")[0])     # the list is the same: not again
        self.kit.hashes.clear()                            # WuxianKit began anew: it asks for them
        self.kit.calls.clear()
        self.kit.emit("kit.ready", ready)
        self.assertTrue(until(lambda: len(self.kit.asked("kit.local.sync")) == 2), self.kit.calls)
        self.assertIn("extensions", self.kit.asked("kit.local.sync")[0])        # a second kit.ready: told anew
        self.assertNotIn("decl", self.kit.asked("kit.local.sync")[0]["apps"][0])     # it said it had it: need
        self.assertEqual(self.kit.asked("kit.local.sync")[1]["apps"][0]["decl"], app)
        self.kit.refuse.add("companion")
        self.kit.hashes.clear()
        self.kit.calls.clear()
        self.kit.emit("kit.ready", ready)
        self.assertTrue(until(lambda: [n for n in self.notes() if "did not take its app companion" in n]))
        self.kit.refuse.clear()
        self.kit.calls.clear()
        self.ok("POST", "/api/local/set", {"id": "fx", "enabled": False})     # off: not named, so forgotten
        self.assertTrue(until(lambda: self.kit.apps == {}), self.kit.calls)
        self.assertEqual(self.kit.asked("kit.app.forget"), [])
        self.assertTrue(until(lambda: [n for n in self.notes() if "companion is no longer declared" in n]))

    def test_a_reload_syncs_once(self):
        """12-05: a reload asked kit.local.sync three times (the link up: the hashes, then the declarations WuxianKit
        no longer had; its kit.ready: the hashes again). Now once: the link up of the new UI session sends the
        declarations with their hashes, and its kit.ready, nothing owed since, asks nothing"""
        self.svc.kitside.kit_manifest_known = lambda: SYNC_MANIFEST
        self.kit.syncs = True
        app = {"app": "companion", "title": "语音搭子", "prompt": "companion", "hear": ["game:combat"]}
        self.add(apps=[app])
        self.assertTrue(until(lambda: "companion" in self.kit.apps), self.kit.calls)
        time.sleep(0.3)
        sid = self.svc.ui_session()
        new = (sid or 0) + 100
        with mock.patch.object(self.svc, "ui_session", return_value=new):
            self.kit.hashes.clear()                                    # a reload: WuxianKit keeps none
            self.kit.calls.clear()
            self.svc.session_started(new, None)
            self.svc.link_came_up(new)
            self.assertTrue(until(lambda: self.kit.asked("kit.local.sync")), self.kit.calls)
            time.sleep(0.3)
            syncs = self.kit.asked("kit.local.sync")
            self.assertEqual(len(syncs), 1, syncs)
            self.assertEqual(syncs[0]["apps"][0]["decl"]["title"], "语音搭子")
            self.assertIn("extensions", syncs[0])                     # (the list, as before)
            self.kit.calls.clear()
            self.kit.emit("kit.ready", {"version": "0.10.4", "revision": "r1"})
            time.sleep(0.5)
            self.assertEqual([n for n, _ in self.kit.calls if n in ("kit.local.sync", "kit.apps", "kit.local.set")
                              or n.startswith("kit.app.")], [], self.kit.calls)
            self.assertFalse(self.svc.apps.reconcile_owed)
            self.kit.emit("kit.ready", {"version": "0.10.4", "revision": "r1"})    # a second: WuxianKit anew
            self.assertTrue(until(lambda: self.kit.asked("kit.local.sync")), self.kit.calls)

    def test_synced_before_any_manifest(self):
        """no manifest known yet (the daemon's first start, 12-05): a kit.ready that says 0.10.3 or later is enough for
        kit.local.sync; no describe or declare of each app"""
        self.svc.kitside.kit_manifest_known = lambda: None
        self.kit.syncs = True
        app = {"app": "companion", "title": "语音搭子", "prompt": "companion", "hear": ["game:combat"]}
        self.add(apps=[app])
        self.kit.calls.clear()
        self.kit.emit("kit.ready", {"version": "0.10.3", "revision": "r1"})
        self.assertTrue(until(lambda: self.kit.asked("kit.local.sync")), self.kit.calls)
        time.sleep(0.3)
        self.assertEqual(self.kit.asked("kit.app.describe"), [])
        self.assertEqual(self.kit.asked("kit.app.declare"), [])
        self.kit.hashes.clear()
        self.kit.calls.clear()
        # the runs kept alive by the game itself (drive.py due): WuxianKit and WoWBridge 0.10.3 both
        bridge = self.svc.apps.bridge
        try:
            for has, carried in (("0.10.3", True), ("0.10.2", False), (None, False)):
                self.svc.apps.bridge = lambda has=has: has
                self.assertIs(self.svc.apps.carried(), carried, has)
        finally:
            self.svc.apps.bridge = bridge
        self.svc.kitside.ready({"version": "0.10.2"})      # an older one says so: the older way
        self.svc.apps.sync_missing = None
        self.assertFalse(self.svc.apps.kit_syncs(self.svc.apps.ui_session()))
        self.assertFalse(self.svc.apps.carried())

    def test_an_older_kit_without_sync(self):
        """a manifest that lists kit.local.sync kept from another WuxianKit, the game's has none: the round goes the
        older way, and does not try kit.local.sync again in this UI session"""
        self.svc.kitside.kit_manifest_known = lambda: SYNC_MANIFEST
        app = {"app": "companion", "title": "语音搭子", "prompt": "companion", "hear": ["game:combat"]}
        self.add(apps=[app])
        self.assertTrue(until(lambda: self.kit.asked("kit.app.declare")), self.kit.calls)
        self.assertEqual(len(self.kit.asked("kit.local.sync")), 1)
        self.kit.calls.clear()
        self.kit.emit("kit.ready", {})
        self.kit.emit("kit.ready", {})
        self.assertTrue(until(lambda: self.kit.asked("kit.app.describe")), self.kit.calls)
        self.assertEqual(self.kit.asked("kit.local.sync"), [])

    def notes(self):
        return [e["text"] for e in self.svc.journal.since(0, 500, ["INFO"], tail=True)[0]]

    def test_the_roster_told(self):
        """WuxianKit is told the extensions that have a local part, for its window: the whole list when it is another
        and after each kit.ready, not again while it is the same; one in the game only is the game's own to show"""
        _, folder = self.add(author="Ann", notes="Quick answers",
                             adds={"officers": {"wake": None, "skill": "AGENT.md"}, "guild": {"skill": "AGENT.md"}})
        title = json.loads((folder / "wuxian-extension.json").read_text(encoding="utf-8"))["title"]
        fx = {"id": "fx", "title": title, "version": "0.1.0", "author": "Ann", "notes": "Quick answers",
              "where": "local", "on": True, "running": False, "addons": [], "adds": ["guild", "officers"]}
        bare = lambda: [{k: v for k, v in r.items() if k != "options"} for r in self.kit.roster or ()]   # noqa: E731
        self.assertTrue(until(lambda: bare() == [fx]), self.kit.roster)  # (described by a test before: with options)
        self.assertEqual(self.kit.asked("kit.local.set")[-1], {"extensions": self.kit.roster})
        self.ok("POST", "/api/local/load", {"id": "fx"})                # it runs, and described its options: told so
        fx.update(running=True, options=[{"name": "volume", "kind": "number", "title": "音量", "value": 50,
                                          "default": 50, "min": 0, "max": 100}])
        self.assertTrue(until(lambda: self.kit.roster == [fx]), self.kit.roster)
        told = len(self.kit.asked("kit.local.set"))
        self.ok("POST", "/api/local/set", {"id": "fx", "options": {"volume": 50}})   # nothing of the list changed:
        time.sleep(0.3)                                                 # not told again
        self.assertEqual(len(self.kit.asked("kit.local.set")), told)
        self.ok("POST", "/api/local/stop", {"id": "fx"})                # its process stopped: told so
        self.assertTrue(until(lambda: self.kit.roster == [dict(fx, running=False)]), self.kit.roster)
        self.ok("POST", "/api/local/call", {"cap": "fx.echo", "args": {"text": "hi"}})   # and that it runs again
        self.assertTrue(until(lambda: self.kit.roster == [fx]), self.kit.roster)
        told = len(self.kit.asked("kit.local.set"))
        self.kit.emit("kit.ready", {})                  # this session's first, after its round: it has this list
        self.assertTrue(until(lambda: self.kit.asked("kit.apps")))
        time.sleep(0.3)
        self.assertEqual(len(self.kit.asked("kit.local.set")), told)
        self.kit.emit("kit.ready", {})                  # another: WuxianKit loaded anew, it has none: told again
        self.assertTrue(until(lambda: len(self.kit.asked("kit.local.set")) == told + 1), self.kit.calls)
        with_game(self.root / "ext" / "pair", "pair", "PairSide", run=["python", "main.py"])
        toc = self.root / "ext" / "pair" / "addons" / "PairSide" / "PairSide.toc"
        toc.write_text(toc.read_text(encoding="utf-8").replace("## Version", "## X-WuxianKit-Extension: pair_game\n"
                                                                             "## Version"),
                       encoding="utf-8", newline="\n")
        self.ok("POST", "/api/local/add", {"path": str(self.root / "ext" / "pair")})
        with_game(self.root / "ext" / "peek", "peek", "PeekSide", run=None, env=None)
        self.ok("POST", "/api/local/add", {"path": str(self.root / "ext" / "peek")})
        self.assertTrue(until(lambda: [r["id"] for r in self.kit.roster or ()] == ["fx", "pair"]), self.kit.roster)
        pair = self.kit.roster[1]
        self.assertEqual((pair["where"], pair["on"], pair["addons"]), ("both", True, ["PairSide"]))
        self.assertNotIn("game", pair)                                 # WuxianKit joins the two halves by the addons
        self.assertNotIn("adds", pair)
        self.assertNotIn("author", pair)
        self.ok("POST", "/api/local/set", {"id": "fx", "enabled": False})
        self.assertTrue(until(lambda: self.kit.roster[0] == dict(fx, on=False, running=False)), self.kit.roster)
        self.ok("POST", "/api/local/remove", {"id": "fx"})
        self.assertTrue(until(lambda: [r["id"] for r in self.kit.roster] == ["pair"]), self.kit.roster)
        self.ok("POST", "/api/local/remove", {"id": "pair"})
        self.ok("POST", "/api/local/remove", {"id": "peek"})
        self.assertTrue(until(lambda: self.kit.roster == []), self.kit.roster)

    # --- reactions

    def test_reactions(self):
        held = concurrent.futures.Future()
        held.set_result(None)
        with mock.patch.object(self.svc.local, "describe", return_value=held) as probe:
            self.add()               # (auto approval starts it once in the background to describe itself: held here,
        probe.assert_called_once_with("fx")     # else it may have described itself before the reaction is set)
        self.fails("POST", "/api/reactions/set", {"hear": "game:combat", "call": "fx.echo"}, 400, "bad_args")
        self.ok("POST", "/api/local/call", {"cap": "fx.echo", "args": {"text": ""}})   # described: its kinds known
        game = self.ok("POST", "/api/reactions/set", {"id": "g", "owner": "companion", "hear": "game:combat",
                                                      "call": "fx.echo", "args": {"text": "战斗"}, "cooldown": 0})
        self.assertEqual(game["id"], "g")
        self.assertTrue(until(lambda: self.kit.asked("kit.app.open")))
        opened = self.kit.asked("kit.app.open")[-1]
        self.assertEqual(opened, {"app": "reactions", "lease": 0, "minutes": 720,      # a temporary app: its declaration
                                  "temp": {"title": "反射", "hear": ["game:combat"], "hidden": True, "digest": False}})
        self.ok("POST", "/api/reactions/set", {"id": "l", "hear": "fx:said", "call": "fx.echo", "args": {"text": "本机"},
                                               "cooldown": 0})
        self.assertEqual(self.kit.asked("kit.app.open")[-1]["temp"]["hear"], ["game:combat"])   # a local source: not the game's
        self.kit.emit("app.reactions", {"app": "reactions", "reason": "item",
                                        "items": [{"id": 1, "source": "game", "kind": "combat", "data": {}}]})
        self.assertTrue(until(lambda: self.reaction("g")["fired"] == 1), self.reaction("g"))
        self.ok("POST", "/api/local/call", {"cap": "fx.emit", "args": {"text": "x"}})
        self.assertTrue(until(lambda: self.reaction("l")["fired"] == 1), self.reaction("l"))
        self.kit.emit("kit.app", {"app": "companion", "on": False})       # its owner stopped: its reactions go
        self.assertTrue(until(lambda: self.reaction("g") is None))
        self.assertTrue(until(lambda: self.kit.asked("kit.app.stop")))    # no game source left
        self.assertEqual(self.kit.asked("kit.app.stop")[-1], {"app": "reactions"})
        self.assertEqual(self.ok("POST", "/api/reactions/clear", {"id": "l"}), {"cleared": 1})

    def test_reactions_after_kit_ready(self):
        self.ok("POST", "/api/reactions/set", {"hear": "game:quest", "call": "sense.bags"})
        self.kit.calls.clear()
        self.kit.emit("kit.ready", {})
        self.assertTrue(until(lambda: self.kit.asked("kit.app.open")))
        self.assertEqual(self.kit.asked("kit.app.open")[-1]["temp"]["hear"], ["game:quest"])

    def reaction(self, rid):
        return next((r for r in self.ok("GET", "/api/reactions")["reactions"] if r["id"] == rid), None)

    # --- new_extension

    def test_new_extension(self):
        def files(folder, eid, title, addon=None, taken=(), where=None):
            make_extension(folder, eid, title=title or eid)
            self.svc.local.discover(force=True)          # a listing of the App just then: it finds nothing
            return [str(Path(folder) / "wuxian-extension.json"), str(Path(folder) / "main.py")]
        with mock.patch.object(scaffold, "new_extension_files", side_effect=files, create=True) as made:
            res = self.ok("POST", "/api/local/new", {"id": "fresh", "title": "新的"})
        home = self.root / "home" / "extensions"
        folder = home / "fresh"
        made.assert_called_once_with(mock.ANY, "fresh", "新的", addon=None, where="local",
                                     taken={"sense": None, "tune": None, "guide": None})
        written = Path(made.call_args[0][0])             # beside the home folder, then moved to its place
        self.assertEqual((written.parent, written.name.startswith("fresh-")), (home / ".incoming", True))
        self.assertFalse(written.parent.exists())
        self.assertEqual((res["row"]["id"], res["row"]["title"], res["row"]["path"]), ("fresh", "新的", str(folder)))
        self.assertNotIn("already", res["row"])
        self.assertNotIn("ask", self.svc.local.entry("fresh"))      # the workshop's own: not one found there
        self.assertTrue((folder / "main.py").is_file())
        self.assertEqual(len(res["files"]), 2)
        self.assertIn("extension_load", res["guide"])
        with mock.patch.object(scaffold, "new_extension_files", None, create=True):
            self.fails("POST", "/api/local/new", {"id": "other"}, 501, "not_available")

    def test_new_extension_with_a_game_half(self):
        home = self.root / "home" / "extensions"
        res = self.ok("POST", "/api/local/new", {"id": "pair", "title": "一对", "addon": " WuxianPair "})
        folder = home / "pair"
        self.assertEqual((res["row"]["id"], res["row"]["path"]), ("pair", str(folder)))
        self.assertEqual([(a["folder"], a["state"]) for a in res["row"]["addons"]], [("WuxianPair", "missing")])
        self.assertTrue((folder / "addons" / "WuxianPair" / "WuxianPair.toc").is_file())
        self.assertIn("addons/WuxianPair/WuxianPair.toc", [f.replace("\\", "/") for f in res["files"]])
        self.assertIn("addons\\WuxianPair", res["guide"])
        manifest = json.loads((folder / "wuxian-extension.json").read_text(encoding="utf-8"))
        self.assertEqual(manifest["addons"], ["WuxianPair"])
        res = self.ok("POST", "/api/local/load", {"id": "pair"})               # as made it passes, and its game half
        self.assertEqual(res["check"]["ok"], True, res["check"])               # goes into the game's AddOns
        self.assertEqual(([(a["folder"], a["state"], a["was"]) for a in res["addons"]], res["restart"]),
                         ([("WuxianPair", "installed", "missing")], True))
        self.assertIn("restart the game", res["hint"])
        self.assertTrue((self.addons / "WuxianPair" / "WuxianPair.toc").is_file())
        for body in ({"id": "odd", "addon": 7}, {"id": "odd", "addon": " "}, {"id": "odd", "addon": "no good"}):
            self.fails("POST", "/api/local/new", body, 400, "bad_request")
        with mock.patch.object(self.svc.local, "taken", return_value=["odd_game"]):    # its game half's id is taken
            self.fails("POST", "/api/local/new", {"id": "odd", "addon": "WuxianOdd"}, 400, "bad_request")
        self.assertFalse((home / "odd").exists())
        self.assertEqual([r["id"] for r in self.ok("GET", "/api/local")["extensions"]], ["pair"])
        res = self.ok("POST", "/api/local/remove", {"id": "pair"})
        self.assertEqual([(a["folder"], a["removed"]) for a in res["addons"]], [("WuxianPair", True)])
        self.assertFalse((self.addons / "WuxianPair").exists())

    # --- MCP

    def test_mcp_tools(self):
        from mcp import Client
        from mcp.client.streamable_http import streamable_http_client
        from mcp.shared._httpx_utils import create_mcp_http_client
        self.add()
        self.ok("POST", "/api/local/call", {"cap": "fx.echo", "args": {"text": ""}})

        async def go():
            async with create_mcp_http_client(headers={"Authorization": f"Bearer {self.handle.token}"}) as http:
                async with Client(streamable_http_client(self.handle.url + "mcp", http_client=http)) as c:
                    tools = {t.name: t for t in (await c.list_tools()).tools}
                    out = {"list": await c.call_tool("local_extensions", {}),
                           "guide": await c.call_tool("extension_guide", {}),
                           "set": await c.call_tool("reaction_set", {"spec": {"hear": "fx:said", "call": "fx.echo"}}),
                           "reactions": await c.call_tool("reactions", {}),
                           "clear": await c.call_tool("reaction_clear", {}),
                           "pack": await c.call_tool("extension_pack", {"id": "fx", "to": str(self.root / "by-mcp")}),
                           "summary": await c.call_tool("extension_summary", {"id": "fx"}),
                           "no summary": await c.call_tool("extension_summary", {}),
                           "install": await c.call_tool("extension_install", {"id": "fx"}),
                           "logs": await c.call_tool("extension_logs", {"id": "ghost"})}
                    return tools, out

        tools, out = asyncio.run(go())
        for name in ("local_extensions", "extension_logs", "extension_guide", "reactions", "extension_summary"):
            self.assertTrue(tools[name].annotations.read_only_hint, name)
        for name in ("new_extension", "extension_add", "extension_remove", "extension_load", "extension_stop",
                     "extension_set", "extension_check", "extension_pack", "extension_install", "reaction_set",
                     "reaction_clear"):                                        # a check starts a process
            self.assertFalse(tools[name].annotations.read_only_hint, name)
        self.assertFalse([n for n in tools if n.startswith("program") or n == "new_program"])
        self.assertEqual(out["list"].structured_content["extensions"][0]["id"], "fx")
        self.assertTrue(out["guide"].content[0].text)
        self.assertEqual(out["set"].structured_content["hear"], "fx:said")
        self.assertEqual(len(out["reactions"].structured_content["reactions"]), 1)
        self.assertEqual(out["clear"].structured_content, {"cleared": 1})
        self.assertEqual(out["pack"].structured_content["file"], str(self.root / "by-mcp" / "fx-0.1.0.zip"))
        self.assertEqual(out["pack"].structured_content["summary"]["package"]["file"], "fx-0.1.0.zip")
        s = out["summary"].structured_content
        self.assertEqual((s["from"], s["id"], s["risk"], s["local"]["run"], s["package"]),
                         ("folder", "fx", "local", ["python", "main.py"], None))
        self.assertTrue(out["no summary"].is_error)
        self.assertIn("bad_request", out["no summary"].content[0].text)
        self.assertTrue(out["install"].is_error)
        self.assertIn("no_addons", out["install"].content[0].text)
        self.assertTrue(out["logs"].is_error)
        self.assertIn("not_found", out["logs"].content[0].text)

    # --- the command line

    def run_cli(self, *argv):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = cli.main(list(argv))
        return code, out.getvalue(), err.getvalue()

    def test_cli(self):
        folder = make_extension(self.root / "ext" / "clix", "clix")
        code, out, err = self.run_cli("ext", "list")
        self.assertEqual(code, 0, err)
        self.assertIn("no local extensions registered", out)
        code, out, err = self.run_cli("ext", "add", str(folder))
        self.assertEqual(code, 0, err)
        self.assertIn("registered: clix", out)
        code, out, err = self.run_cli("wk", "clix.echo", '{"text": "命令行"}')
        self.assertEqual(code, 0, err)
        self.assertEqual(json.loads(out)["text"], "命令行")
        code, out, err = self.run_cli("ext", "set", "clix", "--option", "volume=30")
        self.assertEqual(code, 0, err)
        code, out, err = self.run_cli("ext", "list", "--json")
        self.assertEqual(json.loads(out)["extensions"][0]["options"][0]["value"], 30)
        code, out, err = self.run_cli("ext", "load", "clix")
        self.assertEqual(code, 0, err)
        self.assertIn("ok: 8 capabilities", out)
        code, out, err = self.run_cli("ext", "check", str(folder))
        self.assertEqual(code, 0, err)
        code, out, err = self.run_cli("ext", "logs", "clix")
        self.assertIn("fixture up", out)
        code, out, err = self.run_cli("ext", "dir")
        self.assertEqual((code, out.strip()), (0, str(self.root / "home" / "extensions")), err)
        code, out, err = self.run_cli("ext", "pack", "clix", "--to", str(self.root / "by-cli"))
        self.assertEqual(code, 0, err)
        self.assertIn(f"packed clix 0.1.0: {self.root / 'by-cli' / 'clix-0.1.0.zip'}", out)
        code, out, err = self.run_cli("ext", "install", "clix")
        self.assertEqual(code, 1)
        self.assertIn("no_addons", err)
        code, out, err = self.run_cli("reaction", "set", '{"id": "c", "hear": "clix:said", "call": "clix.echo"}')
        self.assertEqual(code, 0, err)
        code, out, err = self.run_cli("reaction", "list")
        self.assertIn("c: clix:said -> clix.echo", out)
        code, out, err = self.run_cli("reaction", "clear", "--id", "c")
        self.assertIn("cleared 1", out)
        code, out, err = self.run_cli("wk", "clix.boom")
        self.assertEqual(code, 1)
        self.assertIn("failed", err)
        code, out, err = self.run_cli("ext", "stop", "clix")
        self.assertIn("stopped", out)
        code, out, err = self.run_cli("ext", "remove", "clix")
        self.assertIn("clix is no longer registered", out)


if __name__ == "__main__":
    unittest.main()
