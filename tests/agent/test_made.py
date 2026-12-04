"""agent/made.py: which addons an agent made (the .toc's X-Made-With, a history that begins with "new"), never the
workshop's own, WuxianKit or its extensions; a removal moves the folder and the SavedVariables files (account-wide and
per character) into removed\\<id>\\ with a manifest, the files only once the game has exited; restore puts them back.
All in a temporary client folder and WUXIAN_HOME."""
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from wuxianworkshop import scaffold
from wuxianworkshop.agent import history as H
from wuxianworkshop.agent import made as M

MADE_TOC = "## Interface: 16001\n## Title: {title}\n## SavedVariables: {name}DB\n## X-Made-With: {mark}\n\n{name}.lua\n"


class Made(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        self.env = mock.patch.dict(os.environ, {"WUXIAN_HOME": str(root / "home")})
        self.env.start()
        self.game = root / "client"
        self.addons = self.game / "Interface" / "AddOns"
        self.addons.mkdir(parents=True)
        self.wtf = self.game / "WTF" / "Account" / "ACC1"

    def tearDown(self):
        self.env.stop()
        self.tmp.cleanup()

    def addon(self, name, toc=None, mark="无限工坊", files=None):
        folder = self.addons / name
        folder.mkdir()
        (folder / f"{name}.toc").write_text(toc if toc is not None else MADE_TOC.format(name=name, title=name, mark=mark),
                                            encoding="utf-8")
        for rel, text in (files or {f"{name}.lua": "print(1)\n"}).items():
            p = folder / rel
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(text, encoding="utf-8")
        return folder

    def saved(self, name):
        """an account-wide file with its .bak, and one of a character: what the client writes"""
        out = [self.wtf / "SavedVariables" / f"{name}.lua", self.wtf / "SavedVariables" / f"{name}.lua.bak",
               self.wtf / "Realm" / "Hero" / "SavedVariables" / f"{name}.lua"]
        for p in out:
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(f"{name}DB = {{ n = 1 }}\n", encoding="utf-8")
        other = self.wtf / "SavedVariables" / f"{name}Extra.lua"     # another addon's: stays
        other.write_text("x = 1\n", encoding="utf-8")
        return out

    # --- which addons ------------------------------------------------------------------------------------------------

    def test_the_toc_marks_in_both_languages_and_the_scaffolds_own(self):
        self.addon("LootTally")
        self.addon("QuickNote", mark="Wuxian Workshop")
        self.addon("Plain", toc="## Interface: 16001\n## Title: Plain\n\nPlain.lua\n")
        self.addon("Flavour", toc="## Interface: 16001\n\nFlavour.lua\n")
        (self.addons / "Flavour" / "Flavour_Mainline.toc").write_text("## X-Made-With: wuxian workshop [AllowLoadGameType camelot]\n",
                                                                     encoding="utf-8")   # any .toc of the folder counts
        res = scaffold.create(self.addons, "Scaffolded", "脚手架")
        self.assertTrue(res["restart"])
        self.assertEqual(M.made(self.addons), {"Flavour": "toc", "LootTally": "toc", "QuickNote": "toc",
                                               "Scaffolded": "toc"})

    def test_a_history_that_begins_with_new(self):
        self.addon("Unmarked", toc="## Interface: 16001\n\nUnmarked.lua\n")
        self.addon("Kept", toc="## Interface: 16001\n\nKept.lua\n")
        H.save(self.addons, "Unmarked", "new")
        H.save(self.addons, "Kept", "load")
        first = {r["addon"]: r["first"] for r in H.summary()}
        self.assertEqual(first, {"Kept": "load", "Unmarked": "new"})
        self.assertEqual(M.made(self.addons, first), {"Unmarked": "history"})

    def test_never_the_workshops_own_nor_the_kit_and_its_extensions(self):
        for name in ("!WuxianWorkshop", "WoWBridge", "WoWBridge_Lab", "WuxianKit", "Blizzard_Thing", "CatalogOne",
                     "LocalHalf"):
            self.addon(name)                                   # each says X-Made-With: they still are not an agent's
        self.addon("KitExt", toc="## Interface: 16001\n## Dependencies: WuxianKit\n## X-WuxianKit-Extension: kit_ext\n"
                                 "## X-Made-With: 无限工坊\n\nKitExt.lua\n")   # new_extension's game half
        self.addon("Mine")
        first = {name: "new" for name in ("WoWBridge", "WuxianKit", "KitExt", "CatalogOne")}
        self.assertEqual(M.made(self.addons, first, others={"catalogone", "localhalf"}), {"Mine": "toc"})

    def test_describe(self):
        self.addon("LootTally", files={"LootTally.lua": "x" * 100, "Media/a.txt": "y" * 20})
        self.saved("LootTally")
        d = M.describe(self.addons, "LootTally", "toc")
        self.assertEqual((d["name"], d["title"], d["how"], d["files"], d["saved_files"]), ("LootTally", "LootTally", "toc", 3, 3))
        self.assertEqual(d["saved_variables"], ["LootTallyDB"])
        self.assertGreater(d["bytes"], 120)
        self.assertIsNotNone(d["changed"])

    # --- removing ------------------------------------------------------------------------------------------------------

    def test_remove_with_the_game_closed_moves_the_folder_and_the_files(self):
        self.addon("LootTally")
        files = self.saved("LootTally")
        row = M.remove(self.addons, "LootTally", False, "toc", "拾取统计", "0.1.0", clock=lambda: 1_800_000_000)
        self.assertEqual((row["folder"], row["saved"], row["files"], row["waiting"]), ("moved", "moved", 3, False))
        self.assertFalse((self.addons / "LootTally").exists())
        self.assertFalse(any(p.exists() for p in files))
        self.assertTrue((self.wtf / "SavedVariables" / "LootTallyExtra.lua").exists())
        entry = Path(row["path"])
        self.assertEqual(entry.parent, Path(os.environ["WUXIAN_HOME"]) / "removed")
        self.assertTrue(entry.name.endswith("-LootTally"))
        self.assertTrue((entry / "addon" / "LootTally" / "LootTally.lua").is_file())
        self.assertTrue((entry / "wtf" / "Account" / "ACC1" / "Realm" / "Hero" / "SavedVariables" / "LootTally.lua").is_file())
        m = json.loads((entry / "manifest.json").read_text(encoding="utf-8"))
        self.assertEqual((m["addon"], m["title"], m["version"], m["how"], m["folder"], m["saved"]),
                         ("LootTally", "拾取统计", "0.1.0", "toc", "moved", "moved"))
        self.assertEqual(sorted(m["files"]), ["Account/ACC1/Realm/Hero/SavedVariables/LootTally.lua",
                                              "Account/ACC1/SavedVariables/LootTally.lua",
                                              "Account/ACC1/SavedVariables/LootTally.lua.bak"])
        self.assertEqual(m["addons_dir"], str(self.addons))
        self.assertEqual([r["id"] for r in M.removed()], [row["id"]])

    def test_while_the_game_runs_the_files_wait_for_it_to_exit(self):
        self.addon("ZBCoords")
        files = self.saved("ZBCoords")
        row = M.remove(self.addons, "ZBCoords", True, "toc")
        self.assertEqual((row["folder"], row["saved"], row["waiting"]), ("moved", "waiting", True))
        self.assertTrue(all(p.exists() for p in files))           # the running game writes them again at logout
        self.assertTrue(M.waiting())
        self.assertEqual(M.settle(True), [])                      # still running: nothing
        self.assertTrue(all(p.exists() for p in files))
        later = self.wtf / "Other" / "Alt" / "SavedVariables" / "ZBCoords.lua"     # written at logout by another character
        later.parent.mkdir(parents=True)
        later.write_text("ZBCoordsDB = {}\n", encoding="utf-8")
        done = M.settle(False)
        self.assertEqual([(r["id"], r["saved"], r["files"]) for r in done], [(row["id"], "moved", 4)])
        self.assertFalse(any(p.exists() for p in files + [later]))
        self.assertFalse(M.waiting())
        self.assertEqual(M.settle(False), [])

    def test_a_folder_in_use_waits_too(self):
        self.addon("Busy")
        real = M._move
        calls = []

        def move(src, dst):
            calls.append(Path(src).name)
            if Path(src).name == "Busy" and len(calls) == 1:
                raise PermissionError(32, "in use")
            return real(src, dst)
        with mock.patch.object(M, "_move", move):
            row = M.remove(self.addons, "Busy", False, "toc")
            self.assertEqual(row["folder"], "waiting")
            self.assertTrue((self.addons / "Busy").is_dir())
            done = M.settle(True)                                 # a folder is tried again also while the game runs
        self.assertEqual([r["folder"] for r in done], ["moved"])
        self.assertFalse((self.addons / "Busy").exists())

    def test_only_an_agents_addon_and_a_folder_in_addons(self):
        self.addon("Theirs", toc="## Interface: 16001\n\nTheirs.lua\n")
        with self.assertRaises(M.MadeError) as cm:
            M.remove(self.addons, "Theirs", False, None)
        self.assertEqual(cm.exception.code, "not_made")
        for bad in ("..", "../x", "a/b", "", None):
            with self.assertRaises(M.MadeError):
                M.remove(self.addons, bad, False, "toc")
        with self.assertRaises(M.MadeError) as cm:
            M.remove(self.addons, "Missing", False, "toc")
        self.assertEqual(cm.exception.code, "not_found")
        self.assertTrue((self.addons / "Theirs").is_dir())
        self.assertEqual(M.removed(), [])

    # --- restoring -----------------------------------------------------------------------------------------------------

    def test_restore_puts_everything_back(self):
        self.addon("WuxianLoot")
        files = self.saved("WuxianLoot")
        row = M.remove(self.addons, "WuxianLoot", False, "toc")
        res = M.restore(row["id"])
        self.assertEqual((res["addon"], res["folder"], len(res["files"]), res["kept"], res["restart"]),
                         ("WuxianLoot", True, 3, [], True))
        self.assertTrue((self.addons / "WuxianLoot" / "WuxianLoot.lua").is_file())
        self.assertTrue(all(p.exists() for p in files))
        self.assertFalse(Path(row["path"]).exists())               # nothing left: the entry goes
        self.assertEqual(M.removed(), [])
        with self.assertRaises(M.MadeError) as cm:
            M.restore(row["id"])
        self.assertEqual(cm.exception.code, "not_found")

    def test_restore_keeps_a_file_the_game_made_again_and_refuses_a_folder_of_its_name(self):
        self.addon("ItemIdPrice")
        self.saved("ItemIdPrice")
        row = M.remove(self.addons, "ItemIdPrice", False, "toc")
        again = self.wtf / "SavedVariables" / "ItemIdPrice.lua"
        again.write_text("ItemIdPriceDB = { fresh = true }\n", encoding="utf-8")
        self.addon("itemidprice")                                  # a new one of the same name (case aside)
        with self.assertRaises(M.MadeError) as cm:
            M.restore(row["id"])
        self.assertEqual(cm.exception.code, "addon_exists")
        (self.addons / "itemidprice" / "itemidprice.lua").unlink()
        (self.addons / "itemidprice" / "itemidprice.toc").unlink()
        (self.addons / "itemidprice").rmdir()
        res = M.restore(row["id"])
        self.assertEqual(res["kept"], ["Account/ACC1/SavedVariables/ItemIdPrice.lua"])
        self.assertIn("fresh", again.read_text(encoding="utf-8"))  # the game's own stays
        self.assertTrue((Path(res["path"]) / "wtf" / "Account" / "ACC1" / "SavedVariables" / "ItemIdPrice.lua").is_file())
        self.assertEqual(M.removed(), [])                          # put back: no longer listed

    def test_restore_before_the_files_moved_cancels_them(self):
        self.addon("WuxianPrice")
        files = self.saved("WuxianPrice")
        row = M.remove(self.addons, "WuxianPrice", True, "toc")
        M.restore(row["id"])
        self.assertTrue((self.addons / "WuxianPrice").is_dir())
        self.assertEqual(M.settle(False), [])                      # nothing waits any more
        self.assertTrue(all(p.exists() for p in files))

    def test_bad_ids(self):
        for bad in ("../x", "x", "", None, "20261205-120000-../../etc"):
            with self.assertRaises(M.MadeError):
                M.restore(bad)


if __name__ == "__main__":
    unittest.main()
