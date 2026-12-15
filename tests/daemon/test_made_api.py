"""The addons an agent made over a real daemon (agent/made.py behind /api/made): /api/addons and the MCP `addons` tool
mark them (made, made_note); /api/made lists them with their errors and the removed ones; a removal while the game runs
moves the folder at once and the SavedVariables once the game process has gone; restore puts all back; the workshop's
own addons and another's are refused. No MCP tool removes. A stand-in client folder, never the real one."""
import asyncio
import os
import shutil
import tempfile
import time
import unittest
import urllib.error
from pathlib import Path
from unittest import mock

from tests.daemon.test_server import MUTEX, FakeGame, request
from wuxianworkshop.agent import made as M
from wuxianworkshop.core import mailbox as MB
from wuxianworkshop.daemon import server

PLAIN = "## Interface: 16001\n## Title: {name}\n\n{name}.lua\n"
MADE = "## Interface: 16001\n## Title: {name}\n## SavedVariables: {name}DB\n## X-Made-With: 无限工坊\n\n{name}.lua\n"


class MadeApi(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.env = mock.patch.dict(os.environ, {"WUXIAN_HOME": str(Path(cls.tmp.name) / "home")})
        cls.env.start()
        cls.client = Path(cls.tmp.name) / "client"
        cls.addons = cls.client / "Interface" / "AddOns"
        (cls.addons / "WoWBridge").mkdir(parents=True)
        (cls.addons / "WoWBridge" / "WoWBridge.toc").write_text(MADE.format(name="WoWBridge"), encoding="utf-8")
        MB.install(cls.addons, pool=64)
        cls.wtf = cls.client / "WTF" / "Account" / "ACC1"
        cls.handle = server.start(game_dir=str(cls.client), mutex_name=MUTEX + "MADE",
                                  worker_factory=lambda on_debug, log: FakeGame(cls.addons, on_debug=on_debug, log=log))
        cls.service = cls.handle.service

    @classmethod
    def tearDownClass(cls):
        cls.handle.stop()
        cls.env.stop()
        cls.tmp.cleanup()

    def addon(self, name, toc=MADE):
        folder = self.addons / name
        folder.mkdir()
        (folder / f"{name}.toc").write_text(toc.format(name=name), encoding="utf-8")
        (folder / f"{name}.lua").write_text("print(1)\n", encoding="utf-8")
        return folder

    def saved(self, name):
        out = [self.wtf / "SavedVariables" / f"{name}.lua", self.wtf / "SavedVariables" / f"{name}.lua.bak",
               self.wtf / "Realm" / "Hero" / "SavedVariables" / f"{name}.lua"]
        for p in out:
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(f"{name}DB = {{}}\n", encoding="utf-8")
        return out

    def post(self, body):
        return request(self.handle, "POST", "/api/made", body)

    def refused(self, body):
        with self.assertRaises(urllib.error.HTTPError) as cm:
            self.post(body)
        cm.exception.close()
        return cm.exception.code

    def test_listed_and_marked(self):
        self.addon("LootTally")
        self.addon("Theirs", PLAIN)
        self.addon("WuxianKit")                                    # marked, and still never an agent's
        fresh = request(self.handle, "POST", "/api/new_addon", {"name": "FreshOne"})
        self.assertTrue(fresh["restart"])
        (self.addons / "FreshOne" / "FreshOne.toc").write_text(PLAIN.format(name="FreshOne"), encoding="utf-8")
        self.service.journal.add("ERR", "Interface/AddOns/LootTally/LootTally.lua:3: attempt to compare a secret value")
        listed = request(self.handle, "GET", "/api/addons")
        flags = {a["name"]: a["made"] for a in listed["addons"]}
        self.assertTrue(flags["LootTally"])
        self.assertTrue(flags["FreshOne"])                         # its history begins with "new"
        self.assertFalse(flags["Theirs"])
        self.assertFalse(flags["WuxianKit"])
        self.assertFalse(flags["WoWBridge"])
        self.assertIn("Agent 插件", listed["made_note"])
        d = request(self.handle, "GET", "/api/made")
        rows = {r["name"]: r for r in d["addons"]}
        self.assertTrue({"LootTally", "FreshOne"} <= set(rows))
        self.assertFalse({"Theirs", "WuxianKit", "WoWBridge"} & set(rows))
        self.assertEqual((rows["LootTally"]["how"], rows["FreshOne"]["how"]), ("toc", "history"))
        self.assertEqual(rows["LootTally"]["errors"], {"kept": 0, "session": 1})
        self.assertIsNone(rows["LootTally"]["loaded"])            # the stand-in game answers no such probe
        self.assertEqual(rows["LootTally"]["saved_variables"], ["LootTallyDB"])
        self.assertFalse(d["game_runs"])
        self.assertTrue(d["removed_dir"].endswith("removed"))

    def test_remove_while_the_game_runs_then_it_exits_and_restore(self):
        self.addon("ZBCoords")
        files = self.saved("ZBCoords")
        with mock.patch.object(self.service, "game_runs", return_value=True):
            row = self.post({"action": "remove", "addon": "ZBCoords"})
            self.assertEqual((row["folder"], row["saved"], row["game_runs"]), ("moved", "waiting", True))
            self.assertIn("stays loaded until the game starts again", row["hint"])
            self.assertFalse((self.addons / "ZBCoords").exists())
            self.assertTrue(all(p.exists() for p in files))
            self.service.settle_made()                            # the game still runs: the files stay
            self.assertTrue(all(p.exists() for p in files))
            d = request(self.handle, "GET", "/api/made")
            self.assertNotIn("ZBCoords", [r["name"] for r in d["addons"]])
            removed = {r["addon"]: r for r in d["removed"]}
            self.assertEqual(removed["ZBCoords"]["saved"], "waiting")
        with mock.patch.object(self.service, "game_runs", return_value=False):
            self.service.game_gone()                              # the process went: the files go now
            deadline = time.time() + 10
            while time.time() < deadline and any(p.exists() for p in files):
                time.sleep(0.05)
        self.assertFalse(any(p.exists() for p in files))
        entry = Path(row["path"])
        self.assertTrue((entry / "wtf" / "Account" / "ACC1" / "SavedVariables" / "ZBCoords.lua.bak").is_file())
        logs = [e["text"] for e in request(self.handle, "GET", "/api/logs?limit=1000")["entries"]]
        self.assertTrue(any("removed addon ZBCoords: folder moved, SavedVariables moved (3 files)" in t for t in logs))
        back = self.post({"action": "restore", "id": row["id"]})
        self.assertEqual((back["addon"], back["folder"], len(back["files"]), back["kept"]), ("ZBCoords", True, 3, []))
        self.assertTrue((self.addons / "ZBCoords" / "ZBCoords.lua").is_file())
        self.assertTrue(all(p.exists() for p in files))
        self.assertNotIn("ZBCoords", [r["addon"] for r in request(self.handle, "GET", "/api/made")["removed"]])

    def test_remove_with_the_game_closed(self):
        self.addon("ItemIdPrice")
        files = self.saved("ItemIdPrice")
        with mock.patch.object(self.service, "game_runs", return_value=False):
            row = self.post({"action": "remove", "addon": "ItemIdPrice"})
        self.assertEqual((row["folder"], row["saved"], row["files"]), ("moved", "moved", 3))
        self.assertEqual(row["hint"], "the game does not load it any more")
        self.assertFalse(any(p.exists() for p in files))

    def test_files_in_use_are_said_and_left_listed(self):
        """a move across volumes that could not remove a file in use: remove's row lists it (left) and its hint says
        it goes by itself once the program holding it closes it; a restore that leaves files of the entry's copy says
        they stay in the entry until they are let go, and settle_made removes them then"""
        self.addon("HeldOpen")

        def partly(keep):
            def move(src, dst, *a):                                    # the copy whole, `keep` still at the source
                Path(dst).parent.mkdir(parents=True, exist_ok=True)
                shutil.copytree(src, dst)
                for p in Path(src).iterdir():
                    if p.name != keep:
                        p.unlink()
                raise M.Partly(f"{keep} in use", [keep], stamps={keep: M._stamp(Path(src) / keep)})   # (as copied)
            return move

        with mock.patch.object(self.service, "game_runs", return_value=False), \
                mock.patch.object(M, "_move", partly("HeldOpen.lua")):
            row = self.post({"action": "remove", "addon": "HeldOpen"})
        self.assertEqual((row["folder"], row["left"]), ("moved", ["HeldOpen.lua"]))
        self.assertIn("1 file(s) of its folder are in use by another program (often the game or an editor)", row["hint"])
        self.assertIn("removed by themselves once it closes them", row["hint"])
        removed = {r["addon"]: r for r in request(self.handle, "GET", "/api/made")["removed"]}
        self.assertEqual(removed["HeldOpen"]["left"], ["HeldOpen.lua"])
        logs = [e["text"] for e in request(self.handle, "GET", "/api/logs?limit=1000")["entries"]]
        self.assertTrue(any("removed addon HeldOpen" in t and "1 files in use left in AddOns" in t for t in logs))
        with mock.patch.object(M, "_move", partly("HeldOpen.toc")):
            back = self.post({"action": "restore", "id": row["id"]})
        self.assertEqual(back["left"], ["HeldOpen.toc"])
        self.assertIn("1 file(s) of the removed copy are in use by another program", back["hint"])
        self.assertIn("removed by themselves once it closes them", back["hint"])
        self.assertIn(back["path"], back["hint"])
        self.assertTrue((self.addons / "HeldOpen" / "HeldOpen.lua").is_file())
        self.service.settle_made()                                     # let go: removed from the entry, the entry too
        self.assertFalse(Path(back["path"]).exists())
        logs = [e["text"] for e in request(self.handle, "GET", "/api/logs?limit=1000")["entries"]]
        self.assertTrue(any("addon HeldOpen put back: 1 file(s) in use then are removed" in t for t in logs))
        plain = self.addon("NothingHeld")
        with mock.patch.object(self.service, "game_runs", return_value=False):
            row = self.post({"action": "remove", "addon": "NothingHeld"})
        self.assertEqual(row["left"], [])
        self.assertNotIn("in use", row["hint"])
        back = self.post({"action": "restore", "id": row["id"]})
        self.assertEqual((back["left"], back["hint"]), ([], "the game finds it when it starts again"))
        self.assertTrue(plain.is_dir())

    def test_a_link_and_an_emptied_folder_in_use_are_said(self):
        """a folder not moved across volumes because it holds a link: remove's row names the link and its hint says
        nothing moved (its SavedVariables neither), the game still loads it, nothing it points to is touched; an
        emptied folder that stays (a program's current folder): left_folder"""
        self.addon("Linky")
        files = self.saved("Linky")

        def linked(src, dst, *a):
            raise M.Linked("Libs is a link", str(Path(src) / "Libs"), "Libs")
        with mock.patch.object(self.service, "game_runs", return_value=False), mock.patch.object(M, "_move", linked):
            row = self.post({"action": "remove", "addon": "Linky"})
        self.assertEqual((row["folder"], row["link"], row["waiting"]), ("waiting", "Libs", True))
        self.assertIn("Libs in its folder is a link", row["hint"])
        self.assertIn("nothing the link points to is touched", row["hint"])
        self.assertIn("the game still loads the addon", row["hint"])
        self.assertNotIn("does not load it", row["hint"])
        self.assertNotIn("is in use", row["hint"])
        self.assertEqual((row["saved"], row["files"]), ("waiting", 0))
        self.assertTrue(all(p.exists() for p in files))
        self.addon("Emptied")

        def emptied(src, dst, *a):                                     # the copy whole, the source emptied but there
            Path(dst).parent.mkdir(parents=True, exist_ok=True)
            shutil.copytree(src, dst)
            for p in Path(src).iterdir():
                p.unlink()
            raise M.Partly("the folder stays", [])
        with mock.patch.object(self.service, "game_runs", return_value=False), mock.patch.object(M, "_move", emptied):
            row = self.post({"action": "remove", "addon": "Emptied"})
        self.assertEqual((row["folder"], row["left"], row["left_folder"], row["waiting"]), ("moved", [], True, True))
        self.assertIn("emptied folder stays in AddOns", row["hint"])
        back = self.post({"action": "restore", "id": row["id"]})   # the empty folder cleared first
        self.assertTrue(back["folder"])
        self.assertTrue((self.addons / "Emptied" / "Emptied.lua").is_file())

    def test_refused(self):
        self.addon("NotMine", PLAIN)
        self.assertEqual(self.refused({"action": "remove", "addon": "NotMine"}), 409)
        self.assertEqual(self.refused({"action": "remove", "addon": "WoWBridge"}), 409)
        self.assertEqual(self.refused({"action": "remove", "addon": "Nowhere"}), 404)
        self.assertEqual(self.refused({"action": "remove", "addon": "../x"}), 400)
        self.assertEqual(self.refused({"action": "remove"}), 400)
        self.assertEqual(self.refused({"action": "restore", "id": "20261205-120000-Nothing"}), 404)
        self.assertEqual(self.refused({"action": "restore", "id": "../etc"}), 404)
        self.assertEqual(self.refused({"action": "delete", "addon": "NotMine"}), 400)
        self.assertTrue((self.addons / "NotMine").is_dir())
        self.assertTrue((self.addons / "WoWBridge").is_dir())

    def test_the_mcp_addons_tool_marks_them_and_no_tool_removes(self):
        from mcp import Client
        from mcp.client.streamable_http import streamable_http_client
        from mcp.shared._httpx_utils import create_mcp_http_client
        self.addon("QuickNote")

        async def go():
            async with create_mcp_http_client(headers={"Authorization": f"Bearer {self.handle.token}"}) as http:
                async with Client(streamable_http_client(f"{self.handle.url.rstrip('/')}/mcp", http_client=http)) as c:
                    tools = {t.name: t for t in (await c.list_tools()).tools}
                    listed = await c.call_tool("addons", {})
                    return tools, listed

        tools, listed = asyncio.run(go())
        self.assertIn("made: true", tools["addons"].description)
        self.assertFalse([name for name in tools if "made" in name or name in ("remove_addon", "uninstall")])
        flags = {a["name"]: a["made"] for a in listed.structured_content["addons"]}
        self.assertTrue(flags["QuickNote"])
        self.assertIn("never delete it yourself", listed.structured_content["made_note"])


if __name__ == "__main__":
    unittest.main()
