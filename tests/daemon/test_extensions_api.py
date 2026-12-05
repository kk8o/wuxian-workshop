"""The 扩展 page's API over a real daemon (/api/extensions): the catalog (WUXIAN_EXTENSIONS_FEED: a local one) with what
the game folder holds of each addon; install, then remove, of an addon of the catalog; the refusals; and the addons
found in the game's AddOns that give WuxianKit an extension (detected)."""
import hashlib
import json
import os
import shutil
import tempfile
import unittest
import urllib.error
from pathlib import Path
from unittest import mock

from tests.daemon.test_server import MUTEX, FakeGame, request
from tests.installer.test_extensions import make_catalog, make_zip
from wuxianworkshop.core import mailbox as MB
from wuxianworkshop import extensions
from wuxianworkshop.daemon import server


class ExtensionsApi(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        site = Path(cls.tmp.name) / "site"
        site.mkdir()
        cls.entry = make_catalog(site, make_zip())
        cls.env = mock.patch.dict(os.environ, {"WUXIAN_HOME": str(Path(cls.tmp.name) / "home"),
                                               "WUXIAN_EXTENSIONS_FEED": str(site / "extensions.json")})
        cls.env.start()
        cls.addons = Path(cls.tmp.name) / "client" / "Interface" / "AddOns"
        (cls.addons / "WoWBridge").mkdir(parents=True)
        MB.install(cls.addons, pool=64)
        cls.handle = server.start(worker_factory=lambda on_debug, log: FakeGame(cls.addons, on_debug=on_debug, log=log),
                                  mutex_name=MUTEX + "X")

    @classmethod
    def tearDownClass(cls):
        cls.handle.stop()
        cls.env.stop()
        cls.tmp.cleanup()

    def refused(self, body):
        with self.assertRaises(urllib.error.HTTPError) as cm:
            request(self.handle, "POST", "/api/extensions", body)
        cm.exception.close()
        return cm.exception.code

    def test_list_install_and_remove(self):
        listing = request(self.handle, "GET", "/api/extensions?refresh=1")
        self.assertEqual(listing["catalog"]["error"], "")
        self.assertEqual(listing["addons_dir"], str(self.addons))
        self.assertEqual(extensions.listed_folders(), {"Demo"})        # kept for the agent's tools
        demo = listing["addons"][0]
        self.assertEqual((demo["id"], demo["state"], demo["there"], demo["installed"]), ("demo", "available", False, None))
        done = request(self.handle, "POST", "/api/extensions", {"action": "install", "id": "demo"})
        self.assertEqual((done["result"]["version"], done["result"]["restart"]), ("1.0.0", True))
        self.assertEqual((done["addon"]["state"], done["addon"]["installed"]), ("current", "1.0.0"))
        self.assertTrue((self.addons / "Demo" / "Core.lua").is_file())
        gone = request(self.handle, "POST", "/api/extensions", {"action": "remove", "id": "demo"})
        self.assertEqual((gone["result"]["removed"], gone["addon"]["state"]), (True, "available"))
        self.assertFalse((self.addons / "Demo").exists())
        self.assertEqual(self.refused({"action": "install", "id": "nope"}), 404)
        self.assertEqual(self.refused({"action": "zap", "id": "demo"}), 400)


    def test_a_custom_extension_needs_its_addons(self):
        """an addon that needs folders the game folder lacks lists them (missing) and is not installed"""
        site = Path(os.environ["WUXIAN_EXTENSIONS_FEED"]).parent
        before = (site / "extensions.json").read_text(encoding="utf-8")
        raw = make_zip("Child")
        (site / "Child-1.0.0.zip").write_bytes(raw)
        try:
            (site / "extensions.json").write_text(json.dumps({"format": 1, "addons": [
                {"id": "child", "folder": "Child", "version": "1.0.0", "parent": "demo", "requires": ["Demo", "WoWBridge"],
                 "file": "Child-1.0.0.zip", "size": len(raw), "sha256": hashlib.sha256(raw).hexdigest()}]}), encoding="utf-8")
            child = request(self.handle, "GET", "/api/extensions?refresh=1")["addons"][0]
            self.assertEqual((child["parent"], child["missing"]), ("demo", ["Demo"]))      # WoWBridge is there
            self.assertEqual(self.refused({"action": "install", "id": "child"}), 409)
            self.assertFalse((self.addons / "Child").exists())
        finally:
            (site / "extensions.json").write_text(before, encoding="utf-8")
            request(self.handle, "GET", "/api/extensions?refresh=1")

    def refusal(self, body):
        """(status, error) of an install the daemon refuses"""
        with self.assertRaises(urllib.error.HTTPError) as cm:
            request(self.handle, "POST", "/api/extensions", body)
        with cm.exception:
            return cm.exception.code, json.loads(cm.exception.read())["error"]

    def test_needs_gate_the_install_and_show_in_the_report(self):
        """an entry's needs (its .toc's X-Wuxian-Requires, as the packer writes them): a WuxianKit too old (its .toc in
        AddOns) is needs_kit, a 无限工坊 too old needs_app, in the listing and as the install's refusal, whose message is
        the judge's step; /api/status's versions judges what is installed"""
        site = Path(os.environ["WUXIAN_EXTENSIONS_FEED"]).parent
        before = (site / "extensions.json").read_text(encoding="utf-8")
        raw = make_zip("Child")
        (site / "Child-1.0.0.zip").write_bytes(raw)
        sums = dict(size=len(raw), sha256=hashlib.sha256(raw).hexdigest())
        (self.addons / "WuxianKit").mkdir()
        (self.addons / "WuxianKit" / "WuxianKit.toc").write_text(
            "## Interface: 16001\n## Version: 0.7.0\n## X-Wuxian-Requires: workshop 0.1.0\n", encoding="utf-8")
        try:
            (site / "extensions.json").write_text(json.dumps({"format": 1, "addons": [
                {"id": "child", "folder": "Child", "version": "1.0.0", "file": "Child-1.0.0.zip",
                 "needs": {"WuxianKit": "9.0", "workshop": "0.1.0"}, "min_app": "0.1.0", **sums},
                {"id": "later", "folder": "Later", "version": "1.0.0", "file": "Child-1.0.0.zip",
                 "needs": {"workshop": "99.0"}, "min_app": "99.0", **sums}]}), encoding="utf-8")
            listing = request(self.handle, "GET", "/api/extensions?refresh=1")["addons"]
            self.assertEqual([(a["id"], a["state"], a["needs"]) for a in listing],
                             [("child", "needs_kit", {"WuxianKit": "9.0.0", "workshop": "0.1.0"}),
                              ("later", "needs_app", {"workshop": "99.0.0"})])
            status, error = self.refusal({"action": "install", "id": "child"})
            self.assertEqual((status, error["code"], error["unmet"]),
                             (409, "needs_kit", [{"name": "WuxianKit", "needs": "9.0.0", "has": "0.7.0"}]))
            self.assertEqual(error["message"], "Child 1.0.0 needs WuxianKit 9.0.0: no WuxianKit 9.0.0 or newer is "
                                               "known: update WuxianKit yourself")
            status, error = self.refusal({"action": "install", "id": "later"})
            self.assertEqual((status, error["code"], error["message"]),
                             (409, "needs_app", "Later 1.0.0 needs 无限工坊 99.0.0: update 无限工坊; this copy of "
                                                "无限工坊 does not update itself: the player downloads the new version "
                                                "from https://wuxianwow.com/workshop"))   # (a copy run from a folder)
            self.assertFalse((self.addons / "Child").exists())
            (self.addons / "Child").mkdir()                       # put there by hand: blocked in the report
            (self.addons / "Child" / "Child.toc").write_text("## Version: 1.0.0\n## X-Wuxian-Requires: WuxianKit 9.0\n",
                                                             encoding="utf-8")
            versions = request(self.handle, "GET", "/api/status")["versions"]
            items = {i["id"]: i for i in versions["items"]}
            self.assertEqual((items["wuxiankit"]["kind"], items["wuxiankit"]["installed"], items["wuxiankit"]["state"]),
                             ("kit", "0.7.0", "ok"))
            self.assertEqual((items["child"]["state"], items["child"]["unmet"], items["child"]["action"]),
                             ("blocked", [{"name": "WuxianKit", "needs": "9.0.0", "has": "0.7.0"}], "none"))
            self.assertEqual((versions["next"]["id"], versions["next"]["severity"]), ("child", "blocked"))
            self.assertEqual(items["mcp"]["kind"], "agent")
        finally:
            (site / "extensions.json").write_text(before, encoding="utf-8")
            for name in ("WuxianKit", "Child"):
                shutil.rmtree(self.addons / name, ignore_errors=True)
            request(self.handle, "GET", "/api/extensions?refresh=1")

    def test_the_extensions_found_in_the_game(self):
        """detected: the addons with X-WuxianKit-Extension that are no catalog entry's folder and that no local
        extension put there, each as its summary with official (one of WuxianKit's own ids)"""
        from tests.local.test_summary import toc
        from wuxianworkshop.local import gameside

        made = {"WuxianKit_Guides": "guides", "WuxianGuild": "guild", "Demo": "demo", "Brought": "brought"}
        self.assertFalse(any((self.addons / name).exists() for name in made))
        try:
            for name, gid in made.items():
                (self.addons / name).mkdir()
                (self.addons / name / f"{name}.toc").write_bytes(toc(name, notes=f"{name} 的说明", gid=gid,
                                                                     deps="WuxianKit, EllesmereUI"))
            (self.addons / "Brought" / gameside.MARK).write_text("{}", encoding="utf-8")
            found = request(self.handle, "GET", "/api/extensions")["detected"]
            self.assertEqual([(s["id"], s["official"], s["from"], s["risk"]) for s in found],
                             [("guild", False, "game", "game"), ("guides", True, "game", "game")])
            self.assertEqual(found[0]["game"], [dict(folder="WuxianGuild", title="WuxianGuild", notes="WuxianGuild 的说明",
                                                     version="1.2.0", author=None, requires={}, lab={},
                                                     needs=[dict(addon="EllesmereUI", installed=False)],
                                                     path=str(self.addons / "WuxianGuild"), cannot=None)])
        finally:
            for name in made:
                shutil.rmtree(self.addons / name, ignore_errors=True)
        self.assertEqual(request(self.handle, "GET", "/api/extensions")["detected"], [])

    def test_removing_wuxiankit_forgets_its_manifest(self):
        """the agents' wk_ tools go with WuxianKit: its kept manifest is forgotten when the App removes it"""
        from wuxianworkshop.mcp import kit

        site = Path(os.environ["WUXIAN_EXTENSIONS_FEED"]).parent
        before = (site / "extensions.json").read_text(encoding="utf-8")
        raw = make_zip(folder="WuxianKit", version="0.4.0")
        (site / "WuxianKit-0.4.0.zip").write_bytes(raw)
        (site / "extensions.json").write_text(json.dumps({"format": 1, "addons": [{
            "id": "wuxiankit", "folder": "WuxianKit", "version": "0.4.0", "file": "WuxianKit-0.4.0.zip",
            "size": len(raw), "sha256": hashlib.sha256(raw).hexdigest(), "min_app": "0.1.0"}]}), encoding="utf-8")
        try:
            request(self.handle, "GET", "/api/extensions?refresh=1")
            request(self.handle, "POST", "/api/extensions", {"action": "install", "id": "wuxiankit"})
            self.assertTrue(kit.save_cached(kit.cache_path(), {"revision": "r1", "extensions": []}))
            request(self.handle, "POST", "/api/extensions", {"action": "remove", "id": "wuxiankit"})
            self.assertFalse(kit.cache_path().exists())
        finally:
            (site / "extensions.json").write_text(before, encoding="utf-8")
            request(self.handle, "GET", "/api/extensions?refresh=1")


if __name__ == "__main__":
    unittest.main()
