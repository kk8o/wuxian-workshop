"""agent/made.py: which addons an agent made (the .toc's X-Made-With, a history that begins with "new"), never the
workshop's own, WuxianKit or its extensions; a removal moves the folder and the SavedVariables files (account-wide and
per character) into removed\\<id>\\ with a manifest, the files only once the game has exited; restore puts them back.
All in a temporary client folder and WUXIAN_HOME."""
import contextlib
import errno
import json
import os
import stat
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

        def move(src, dst, *a):
            calls.append(Path(src).name)
            if Path(src).name == "Busy" and len(calls) == 1:
                raise PermissionError(32, "in use")
            return real(src, dst, *a)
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

    # --- across volumes: a copy and then the source removed -----------------------------------------------------------

    @contextlib.contextmanager
    def cross_volume(self):
        """os.rename refuses every move as between two volumes (EXDEV): the game on D:, %LOCALAPPDATA% on C:"""
        def rename(a, b):
            raise OSError(errno.EXDEV, "Invalid cross-device link", str(a))
        with mock.patch.object(M.os, "rename", rename):
            yield

    @contextlib.contextmanager
    def held(self, path, seen=True):
        """another program holding the file open so that it cannot be removed: on Windows really (opened without
        FILE_SHARE_DELETE), elsewhere its removal fails. seen=False: the look before the copy misses it (opened only
        after that look)"""
        path = Path(path)
        with contextlib.ExitStack() as stack:
            if os.name == "nt":
                stack.enter_context(open(path, "rb"))
            else:
                real = os.remove

                def remove(p, *a, **k):
                    if Path(p) == path:
                        raise PermissionError(errno.EBUSY, "in use", str(p))
                    return real(p, *a, **k)
                stack.enter_context(mock.patch.object(M.os, "remove", remove))
            real_in_use = M._in_use
            stack.enter_context(mock.patch.object(
                M, "_in_use", lambda p: seen and (Path(p) == path or real_in_use(p))))
            yield

    def addon_of_five(self, name):
        files = {f"{name}.lua": "a = 1\n", "b.lua": "b = 1\n", "c.lua": "c = 1\n", "ui/z_locked.lua": "z = 1\n"}
        folder = self.addon(name, files=files)
        return folder, {p.relative_to(folder).as_posix(): p.read_bytes() for p in folder.rglob("*") if p.is_file()}

    def tree(self, folder):
        return {p.relative_to(folder).as_posix(): p.read_bytes() for p in Path(folder).rglob("*") if p.is_file()}

    def test_across_volumes_a_file_in_use_moves_nothing(self):
        folder, whole = self.addon_of_five("Busy")
        with self.cross_volume():
            with self.held(folder / "ui" / "z_locked.lua"):
                row = M.remove(self.addons, "Busy", False, "toc")
                self.assertEqual((row["folder"], row["waiting"], row["left"]), ("waiting", True, []))
                self.assertEqual(self.tree(folder), whole)                 # nothing removed
                entry = Path(row["path"])
                self.assertFalse((entry / "addon" / "Busy").exists())      # nothing copied
                m = json.loads((entry / "manifest.json").read_text(encoding="utf-8"))
                self.assertIn("ui/z_locked.lua", m["folder_error"])        # the file in use is named
                self.assertEqual(M.settle(True), [])                       # still in use: still waits
                self.assertEqual(self.tree(folder), whole)
            done = M.settle(True)                                          # (its SavedVariables: once the game exits)
            self.assertEqual([(r["folder"], r["saved"]) for r in done], [("moved", "waiting")])
            self.assertFalse(folder.exists())
            self.assertEqual(self.tree(entry / "addon" / "Busy"), whole)
            self.assertEqual([(r["saved"], r["waiting"]) for r in M.settle(False)], [("moved", False)])
            res = M.restore(row["id"])                                     # and back, across volumes too
        self.assertEqual((res["folder"], res["left"], res["path"]), (True, [], None))
        self.assertEqual(self.tree(folder), whole)
        self.assertFalse(entry.exists())

    def test_across_volumes_a_file_that_cannot_go_after_the_copy_keeps_the_copy(self):
        folder, whole = self.addon_of_five("Racy")
        with self.cross_volume():
            with self.held(folder / "ui" / "z_locked.lua", seen=False):    # opened between the look and the removal
                row = M.remove(self.addons, "Racy", False, "toc")
                entry = Path(row["path"])
                self.assertEqual((row["folder"], row["waiting"], row["left"]), ("moved", True, ["ui/z_locked.lua"]))
                self.assertEqual(self.tree(entry / "addon" / "Racy"), whole)       # the whole copy stays
                self.assertEqual(self.tree(folder), {"ui/z_locked.lua": whole["ui/z_locked.lua"]})   # only the file in use is left
                self.assertTrue(M.waiting())
                m = json.loads((entry / "manifest.json").read_text(encoding="utf-8"))
                self.assertEqual(m["left"], ["ui/z_locked.lua"])
                self.assertIn("ui/z_locked.lua", m["folder_error"])
                self.assertEqual(M.settle(True), [])                       # still in use
                with self.assertRaises(M.MadeError) as cm:
                    M.restore(row["id"])                                   # not over the file in use
                self.assertEqual(cm.exception.code, "in_use")
                self.assertIn("ui/z_locked.lua", str(cm.exception))
            done = M.settle(True)                                          # let go: the file left goes
            self.assertEqual([(r["folder"], r["left"], r["waiting"]) for r in done], [("moved", [], False)])
            self.assertFalse(folder.exists())
            self.assertFalse(M.waiting())
            res = M.restore(row["id"])
        self.assertEqual(self.tree(folder), whole)
        self.assertFalse(entry.exists())
        self.assertEqual(res["left"], [])

    def test_across_volumes_a_file_left_that_was_changed_meanwhile_stays(self):
        folder, whole = self.addon_of_five("Edited")
        with self.cross_volume():
            with self.held(folder / "b.lua", seen=False):
                row = M.remove(self.addons, "Edited", False, "toc")
            (folder / "b.lua").write_text("b = 2\n", encoding="utf-8")   # the player's edit after the move
            M.settle(True)
        entry = Path(row["path"])
        m = json.loads((entry / "manifest.json").read_text(encoding="utf-8"))
        self.assertNotIn("left", m)
        self.assertTrue(any("b.lua" in p for p in m["problems"]))
        self.assertEqual((folder / "b.lua").read_text(encoding="utf-8"), "b = 2\n")   # not ours any more: stays
        self.assertEqual(self.tree(entry / "addon" / "Edited"), whole)

    def test_across_volumes_a_copy_that_fails_is_taken_back(self):
        folder, whole = self.addon_of_five("Full")
        real = M.shutil.copy2
        n = []

        def copy2(a, b, *k, **kw):
            n.append(a)
            if len(n) == 3:
                raise OSError(errno.ENOSPC, "No space left on device", str(b))
            return real(a, b, *k, **kw)
        with self.cross_volume(), mock.patch.object(M.shutil, "copy2", copy2):
            row = M.remove(self.addons, "Full", False, "toc")
        self.assertEqual(row["folder"], "waiting")
        self.assertEqual(self.tree(folder), whole)
        self.assertFalse((Path(row["path"]) / "addon" / "Full").exists())

    def test_put_back_across_volumes_with_a_file_of_the_entry_in_use(self):
        folder, whole = self.addon_of_five("Back")
        row = M.remove(self.addons, "Back", False, "toc")
        entry = Path(row["path"])
        copy = entry / "addon" / "Back"
        with self.cross_volume():
            with self.held(copy / "c.lua", seen=False):
                res = M.restore(row["id"])
        self.assertEqual(self.tree(folder), whole)                        # back whole
        self.assertEqual((res["folder"], res["left"], res["path"]), (True, ["c.lua"], str(entry)))
        self.assertEqual(self.tree(copy), {"c.lua": whole["c.lua"]})          # what could not go stays in the entry
        m = json.loads((entry / "manifest.json").read_text(encoding="utf-8"))
        self.assertEqual(m["left_in_entry"], ["c.lua"])
        self.assertEqual(M.removed(), [])

    def test_what_a_put_back_left_in_the_entry_goes_once_it_can(self):
        """files of the entry's copy in use when it was put back across volumes are removed by settle() once they are
        let go, as with a removal's; then the entry goes, nothing else being in it"""
        folder, whole = self.addon_of_five("Later")
        row = M.remove(self.addons, "Later", False, "toc")
        entry = Path(row["path"])
        copy = entry / "addon" / "Later"
        with self.cross_volume():
            with self.held(copy / "c.lua", seen=False), self.held(copy / "ui" / "z_locked.lua", seen=False):
                res = M.restore(row["id"])
                self.assertEqual((res["left"], res["changed"], res["path"]), (["c.lua", "ui/z_locked.lua"], [], str(entry)))
                self.assertTrue(M.waiting())                                 # the daemon keeps looking
                self.assertEqual(M.settle(True), [])                         # still held: nothing to say
            with self.held(copy / "ui" / "z_locked.lua", seen=False):
                [done] = M.settle(True)                                      # one let go
                self.assertEqual((done["restored"], done["left"], done["path"]), (True, ["ui/z_locked.lua"], str(entry)))
                self.assertEqual(self.tree(copy), {"ui/z_locked.lua": whole["ui/z_locked.lua"]})
            [done] = M.settle(True)                                          # the other: the entry goes with it
        self.assertEqual((done["restored"], done["left"], done["path"]), (True, [], None))
        self.assertFalse(entry.exists())
        self.assertFalse(M.waiting())
        self.assertEqual(self.tree(folder), whole)                           # what was put back is untouched

    def test_an_emptied_entry_a_program_is_in_goes_later(self):
        """put back across volumes, the copy's emptied folder stays while a program has its current folder in it: the
        entry waits (entry_left) and settle() removes it once it can"""
        folder, whole = self.addon_of_five("Cwd")
        row = M.remove(self.addons, "Cwd", False, "toc")
        entry = Path(row["path"])
        copy = entry / "addon" / "Cwd"
        real, busy = os.rmdir, [True]

        def rmdir(p, *a, **k):
            if busy[0] and Path(p) == copy:
                raise PermissionError(errno.EBUSY, "in use", str(p), 32)
            return real(p, *a, **k)
        with self.cross_volume(), mock.patch.object(M.os, "rmdir", rmdir):
            res = M.restore(row["id"])
            self.assertEqual((res["folder"], res["left"], res["path"]), (True, [], str(entry)))
            m = json.loads((entry / "manifest.json").read_text(encoding="utf-8"))
            self.assertIs(m["entry_left"], True)
            self.assertTrue(M.waiting())
            self.assertEqual(M.settle(True), [])
            busy[0] = False
            [done] = M.settle(True)
        self.assertEqual((done["restored"], done["path"]), (True, None))
        self.assertFalse(entry.exists())
        self.assertEqual(self.tree(folder), whole)

    def test_a_file_left_in_the_entry_and_changed_since_stays(self):
        """only a file as it was when it was put back goes: one changed in the entry since stays and is said; kept
        SavedVariables files keep the entry"""
        folder, whole = self.addon_of_five("Edited")
        self.saved("Edited")
        row = M.remove(self.addons, "Edited", False, "toc")
        entry = Path(row["path"])
        copy = entry / "addon" / "Edited"
        self.saved("Edited")                                                 # the game made them again: ours kept in the entry
        with self.cross_volume():
            with self.held(copy / "b.lua", seen=False), self.held(copy / "c.lua", seen=False):
                res = M.restore(row["id"])
                self.assertEqual((res["left"], len(res["kept"])), (["b.lua", "c.lua"], 3))
            os.utime(copy / "b.lua", ns=(0, 10 ** 18))                       # an editor saved it meanwhile
            [done] = M.settle(True)
        self.assertEqual((done["left"], done["changed"], done["path"]), ([], ["b.lua"], str(entry)))
        self.assertEqual(self.tree(copy), {"b.lua": whole["b.lua"]})          # c.lua went, b.lua stays
        m = json.loads((entry / "manifest.json").read_text(encoding="utf-8"))
        self.assertNotIn("left_in_entry", m)
        self.assertTrue(any("b.lua" in p and "changed" in p for p in m["problems"]))
        self.assertFalse(M.waiting())                                        # not waited for: the player's to look at
        self.assertEqual(M.settle(True), [])
        self.assertTrue((entry / "wtf").is_dir())                            # the kept files stay with it

    def settle_logged(self):
        """what the daemon's settle_made writes in its log, as lines"""
        import types
        from wuxianworkshop.daemon.service import Service
        lines = []
        journal = types.SimpleNamespace(add=lambda kind, text: lines.append(text))
        Service.settle_made(types.SimpleNamespace(closed=False, game_runs=lambda: True, journal=journal))
        return lines

    def test_the_log_says_what_stayed(self):
        """settle_made's line: a file changed since it was put back stays, and the line says so (not "removed"); an
        older record (no left_stamps) keeps its files and does not call them changed"""
        folder, whole = self.addon_of_five("Edited")
        row = M.remove(self.addons, "Edited", False, "toc")
        entry = Path(row["path"])
        copy = entry / "addon" / "Edited"
        with self.cross_volume():
            with self.held(copy / "b.lua", seen=False), self.held(copy / "c.lua", seen=False):
                M.restore(row["id"])
            os.utime(copy / "b.lua", ns=(0, 10 ** 18))
            [line] = self.settle_logged()
        self.assertIn("b.lua", line)
        self.assertIn("changed since it was put back", line)
        self.assertIn("1 file(s) in use then are removed", line)
        self.assertEqual(self.tree(copy), {"b.lua": whole["b.lua"]})
        # an older record: left_in_entry without left_stamps
        folder, whole = self.addon_of_five("Older")
        row = M.remove(self.addons, "Older", False, "toc")
        entry = Path(row["path"])
        copy = entry / "addon" / "Older"
        with self.cross_volume():
            with self.held(copy / "c.lua", seen=False):
                M.restore(row["id"])
            m = json.loads((entry / "manifest.json").read_text(encoding="utf-8"))
            del m["left_stamps"]
            (entry / "manifest.json").write_text(json.dumps(m), encoding="utf-8")
            [line] = self.settle_logged()
        m = json.loads((entry / "manifest.json").read_text(encoding="utf-8"))
        self.assertEqual(self.tree(copy), {"c.lua": whole["c.lua"]})             # kept: not known as it was
        self.assertNotIn("changed_in_entry", m)
        self.assertFalse(any("changed" in p for p in m.get("problems", [])), m.get("problems"))
        self.assertIn("c.lua", line)
        self.assertNotIn("removed from", line)
        self.assertFalse(M.waiting())

    def test_a_write_between_the_check_and_the_stamps_is_kept(self):
        """a file in use that the copy's check found as it was copied, written by its holder before restore noted how
        it was: it counts as changed (kept), not as the copy put back (which settle would remove)"""
        folder, whole = self.addon_of_five("Racy")
        row = M.remove(self.addons, "Racy", False, "toc")
        entry = Path(row["path"])
        copy = entry / "addon" / "Racy"
        real, done = M._drop_dirs, []

        def drop_dirs(p):                                                     # (in _move, after each file's check)
            if Path(p) == copy and not done:
                done.append(1)
                with open(copy / "b.lua", "wb") as f:
                    f.write(b"b = 2 -- the holder's newer text\n")
            return real(p)
        with self.cross_volume(), mock.patch.object(M, "_drop_dirs", drop_dirs):
            with self.held(copy / "b.lua", seen=False):
                res = M.restore(row["id"])
        self.assertEqual((res["left"], res["changed"]), ([], ["b.lua"]))
        M.settle(True)
        self.assertEqual((copy / "b.lua").read_bytes(), b"b = 2 -- the holder's newer text\n")
        self.assertEqual(self.tree(folder), whole)

    @unittest.skipUnless(os.name == "nt", "a file held open blocks its removal on Windows")
    def test_across_volumes_a_saved_variables_file_in_use_stays_whole(self):
        self.addon("SvBusy")
        files = self.saved("SvBusy")
        with self.cross_volume():
            with open(files[0], "rb"):
                row = M.remove(self.addons, "SvBusy", False, "toc")
        entry = Path(row["path"])
        m = json.loads((entry / "manifest.json").read_text(encoding="utf-8"))
        self.assertEqual(row["files"], 2)
        self.assertTrue(files[0].is_file())
        self.assertFalse((entry / "wtf" / files[0].relative_to(self.game / "WTF")).exists())
        self.assertEqual(len(m["problems"]), 1)

    def test_while_the_folder_waits_its_saved_variables_stay(self):
        """a folder that waits (a link across volumes, in use) stays in AddOns and the game still loads it: its
        SavedVariables files stay under WTF too (moved, the addon would start with no settings); they go once the
        folder has gone"""
        libs, whole = self.outside({"lib.lua": "lib = 1\n"})
        folder = self.addon("Mine")
        files = self.saved("Mine")
        self.junction(folder / "Libs", libs)
        with self.cross_volume():
            row = M.remove(self.addons, "Mine", False, "toc")
            self.assertEqual((row["folder"], row["saved"], row["files"], row["link"]), ("waiting", "waiting", 0, "Libs"))
            self.assertTrue(all(f.is_file() for f in files))
            self.assertEqual(M.settle(False), [])                            # still a link: all of it waits
            self.assertTrue(all(f.is_file() for f in files))
            os.rmdir(folder / "Libs")
            done = M.settle(False)
        self.assertEqual([(r["folder"], r["saved"], r["files"]) for r in done], [("moved", "moved", 3)])
        self.assertFalse(any(f.exists() for f in files))
        self.assertEqual(self.tree(libs), whole)

    def test_while_a_folder_in_use_waits_its_saved_variables_stay(self):
        self.addon("Busy2")
        files = self.saved("Busy2")
        real = M._move
        calls = []

        def move(src, dst, *a):
            if Path(src).name == "Busy2" and not calls:
                calls.append(src)
                raise PermissionError(32, "in use")
            return real(src, dst, *a)
        with mock.patch.object(M, "_move", move):
            row = M.remove(self.addons, "Busy2", False, "toc")
            self.assertEqual((row["folder"], row["saved"]), ("waiting", "waiting"))
            self.assertTrue(all(f.is_file() for f in files))
            done = M.settle(False)
        self.assertEqual([(r["folder"], r["saved"], r["files"]) for r in done], [("moved", "moved", 3)])
        self.assertFalse(any(f.exists() for f in files))

    @unittest.skipUnless(os.name == "nt", "a read-only folder blocks its removal on Windows")
    def test_across_volumes_a_read_only_folder_goes_too(self):
        """a folder with the read-only attribute (attrib +R, kept by an unpacker): Windows removes it only once the
        attribute is off; the removal takes it off, the emptied folder goes, nothing waits"""
        folder, whole = self.addon_of_five("ReadOnly")
        os.chmod(folder / "ui", stat.S_IREAD)
        self.addCleanup(lambda: (folder / "ui").exists() and os.chmod(folder / "ui", stat.S_IWRITE))
        with self.cross_volume():
            row = M.remove(self.addons, "ReadOnly", False, "toc")
            self.assertEqual((row["folder"], row["left"], row["left_folder"], row["waiting"]),
                             ("moved", [], False, False))
            self.assertFalse(folder.exists())
            res = M.restore(row["id"])
        self.assertEqual(res["folder"], True)
        self.assertEqual(self.tree(folder), whole)

    def test_an_empty_folder_that_cannot_be_removed_says_why(self):
        """an emptied folder that stays for another reason than a program's current folder: the reason is said, it is
        not waited for (stuck_folder: removed by hand, not "later by itself"), and restore does not ask to close a
        terminal"""
        folder, whole = self.addon_of_five("Stuck")
        real = os.rmdir

        def rmdir(p, *a, **k):
            if Path(p) == folder:
                raise PermissionError(errno.EACCES, "Access is denied", str(p), 5)
            return real(p, *a, **k)
        with self.cross_volume(), mock.patch.object(M.os, "rmdir", rmdir), \
                mock.patch.object(M.os, "chmod", lambda *a, **k: None):
            row = M.remove(self.addons, "Stuck", False, "toc")
            self.assertEqual((row["folder"], row["left_folder"], row["stuck_folder"], row["waiting"]),
                             ("moved", False, True, False))
            self.assertIn("cannot be removed", row["error"])
            self.assertNotIn("current folder", row["error"])
            self.assertFalse(M.waiting())
            self.assertEqual(M.settle(False), [])
            with self.assertRaises(M.MadeError) as cm:
                M.restore(row["id"])
        self.assertEqual(cm.exception.code, "addon_exists")
        self.assertIn("cannot be removed", str(cm.exception))
        self.assertNotIn("terminal", str(cm.exception))

    def test_across_volumes_a_file_written_during_the_copy_stays(self):
        """a file written into the folder, or one changed, while it is copied: not removed with the rest (the copy
        does not hold it so), left in AddOns and named; nothing waits for it"""
        folder, whole = self.addon_of_five("Busy3")
        real = M.shutil.copytree

        def copytree(src, dst, *a, **k):
            out = real(src, dst, *a, **k)
            if Path(src) != folder:                                          # (a sub-folder's copy)
                return out
            (Path(src) / "New.lua").write_bytes(b"new = 1\n")
            (Path(src) / "b.lua").write_bytes(b"b = 22\n")
            return out
        with self.cross_volume(), mock.patch.object(M.shutil, "copytree", copytree):
            row = M.remove(self.addons, "Busy3", False, "toc")
        entry = Path(row["path"])
        self.assertEqual((row["folder"], row["changed"], row["left"], row["waiting"]),
                         ("moved", ["New.lua", "b.lua"], [], False))
        self.assertEqual(self.tree(folder), {"New.lua": b"new = 1\n", "b.lua": b"b = 22\n"})
        self.assertEqual(self.tree(entry / "addon" / "Busy3"), whole)
        self.assertIn("written while it was copied", row["error"])
        with self.assertRaises(M.MadeError) as cm:
            M.restore(row["id"])
        self.assertEqual(cm.exception.code, "addon_exists")
        self.assertIn("New.lua", str(cm.exception))
        self.assertEqual(M.settle(False), [])

    def test_across_volumes_a_toc_left_in_addons_keeps_the_saved_variables(self):
        """the .toc written while the folder was copied (an agent still editing it) stays in AddOns: the game still
        loads what is left of the addon, so its SavedVariables files stay too (waiting) until that .toc is gone"""
        folder, whole = self.addon_of_five("Edited2")
        files = self.saved("Edited2")
        real = M.shutil.copytree

        def copytree(src, dst, *a, **k):
            out = real(src, dst, *a, **k)
            if Path(src) == folder:
                (folder / "Edited2.toc").write_text("## Interface: 16001\n## Version: 2\n", encoding="utf-8")
            return out
        with self.cross_volume(), mock.patch.object(M.shutil, "copytree", copytree):
            row = M.remove(self.addons, "Edited2", False, "toc")
        self.assertEqual((row["folder"], row["saved"], row["changed"], row["waiting"], row["loads"]),
                         ("moved", "waiting", ["Edited2.toc"], True, True))
        self.assertTrue(all(p.exists() for p in files))
        self.assertEqual(M.settle(False), [])                                  # still loaded: they stay
        self.assertTrue(all(p.exists() for p in files))
        (folder / "Edited2.toc").unlink()                                       # the player takes it out
        self.assertEqual([(r["saved"], r["files"], r["waiting"]) for r in M.settle(False)], [("moved", 3, False)])
        self.assertFalse(any(p.exists() for p in files))

    # --- a move the process stopped in ---------------------------------------------------------------------------------

    @contextlib.contextmanager
    def dies(self, name, at):
        """the process stops (closed, killed: no OSError, nothing after it runs) at the at-th call of M.<name>
        (M.shutil.<name> when M has none)"""
        owner = M if hasattr(M, name) else M.shutil
        real = getattr(owner, name)
        n = []

        def dying(*a, **k):
            n.append(a)
            if len(n) == at:
                raise KeyboardInterrupt("the process stops here")
            return real(*a, **k)
        with mock.patch.object(owner, name, dying):
            yield

    def stopped(self, name, at):
        """a removal across volumes of an addon with SavedVariables that stops at the at-th call of name: (its folder,
        its files, its SavedVariables files, the entry)"""
        folder, whole = self.addon_of_five("Mine")
        saved = self.saved("Mine")
        with self.cross_volume(), self.dies(name, at):
            with self.assertRaises(KeyboardInterrupt):
                M.remove(self.addons, "Mine", False, "toc")
        entry = next(M.removed_dir().iterdir())
        return folder, whole, saved, entry

    def manifest(self, entry):
        return json.loads((entry / "manifest.json").read_text(encoding="utf-8"))

    def test_a_removal_stopped_while_removing_goes_on_at_settle(self):
        folder, whole, saved, entry = self.stopped("_unlink", 2)
        self.assertEqual(self.tree(entry / "addon" / "Mine"), whole)              # the copy is whole
        self.assertNotEqual(self.tree(folder), whole)                             # AddOns lacks files
        self.assertEqual((self.manifest(entry)["folder"], self.manifest(entry)["moving"]), ("waiting", "removing"))
        with self.cross_volume():
            done = M.settle(False)
            self.assertEqual([(r["folder"], r["saved"], r["waiting"]) for r in done], [("moved", "moved", False)])
            self.assertFalse(folder.exists())
            self.assertEqual(self.tree(entry / "addon" / "Mine"), whole)
            self.assertNotIn("moving", self.manifest(entry))
            res = M.restore(entry.name)
        self.assertEqual((res["folder"], len(res["files"]), res["path"]), (True, 3, None))
        self.assertEqual(self.tree(folder), whole)
        self.assertTrue(all(p.exists() for p in saved))
        self.assertFalse(entry.exists())

    def test_restore_after_a_removal_stopped_midway_puts_it_back_whole(self):
        """put back before settle saw to it: the files AddOns lacks come from the copy, the copy is never removed
        before the folder is whole"""
        folder, whole, saved, entry = self.stopped("_unlink", 3)
        with self.cross_volume():
            res = M.restore(entry.name)
        self.assertEqual((res["folder"], res["path"]), (True, None))
        self.assertEqual(self.tree(folder), whole)
        self.assertTrue(all(p.exists() for p in saved))                          # never moved: still there
        self.assertFalse(entry.exists())
        self.assertFalse(M.waiting())

    def test_restore_keeps_the_copy_while_a_file_cannot_be_put_back(self):
        folder, whole, saved, entry = self.stopped("_unlink", 2)

        def copy2(a, b, *k, **kw):
            raise OSError(errno.ENOSPC, "No space left on device", str(b))
        with self.cross_volume(), mock.patch.object(M.shutil, "copy2", copy2):
            with self.assertRaises(M.MadeError) as cm:
                M.restore(entry.name)
        self.assertEqual(cm.exception.code, "in_use")
        self.assertIn("could not be put back", str(cm.exception))
        self.assertEqual(self.tree(entry / "addon" / "Mine"), whole)              # the one whole copy stays
        with self.cross_volume():
            M.restore(entry.name)
        self.assertEqual(self.tree(folder), whole)
        self.assertFalse(entry.exists())

    def test_a_stop_while_putting_back_leaves_no_half_file(self):
        """the process stops again while a file is copied back into AddOns: no half of it stands as the file, the next
        restore puts it back whole"""
        folder, whole, saved, entry = self.stopped("_unlink", 2)

        def half(a, b, *k, **kw):
            Path(b).write_bytes(Path(a).read_bytes()[:1])
            raise KeyboardInterrupt("the process stops here")
        with self.cross_volume(), mock.patch.object(M.shutil, "copy2", half):
            with self.assertRaises(KeyboardInterrupt):
                M.restore(entry.name)
        with self.cross_volume():
            res = M.restore(entry.name)
        self.assertEqual(res["folder"], True)
        self.assertEqual(self.tree(folder), whole)
        self.assertFalse(entry.exists())

    def test_a_removal_stopped_while_copying_starts_again(self):
        folder, whole, saved, entry = self.stopped("copy2", 3)
        self.assertEqual(self.tree(folder), whole)                               # nothing removed yet
        self.assertTrue((entry / "addon" / "Mine").is_dir())                     # a part of a copy
        self.assertEqual(self.manifest(entry)["moving"], "copying")
        with self.cross_volume():
            done = M.settle(False)
        self.assertEqual([(r["folder"], r["saved"]) for r in done], [("moved", "moved")])
        self.assertFalse(folder.exists())
        self.assertEqual(self.tree(entry / "addon" / "Mine"), whole)

    def test_a_removal_stopped_midway_before_its_stage_was_kept(self):
        """an entry of a removal that stopped before its manifest said where it was (an older version's): the folder in
        AddOns made whole from the copy, the copy dropped, the move done again"""
        folder, whole, saved, entry = self.stopped("_unlink", 2)
        m = self.manifest(entry)
        del m["moving"], m["copied"]
        (entry / "manifest.json").write_text(json.dumps(m), encoding="utf-8")
        with self.cross_volume():
            done = M.settle(False)
        self.assertEqual([(r["folder"], r["saved"]) for r in done], [("moved", "moved")])
        self.assertFalse(folder.exists())
        self.assertEqual(self.tree(entry / "addon" / "Mine"), whole)

    def test_a_manifest_not_written_after_the_move(self):
        """the folder and the SavedVariables files moved, then the manifest could not be written (the disk full):
        settle sees the folder gone and names the files; restore puts all of them back, before settle too"""
        for settle_first in (True, False):
            with self.subTest(settle_first=settle_first):
                folder = self.addon(f"Gone{settle_first}")
                whole = self.tree(folder)
                saved = self.saved(folder.name)
                real = M._write
                n = []

                def write(entry, data):
                    n.append(1)
                    if len(n) == 2:
                        raise OSError(errno.ENOSPC, "No space left on device")
                    return real(entry, data)
                with mock.patch.object(M, "_write", write), self.assertRaises(OSError):
                    M.remove(self.addons, folder.name, False, "toc")
                entry = next(e for e in M.removed_dir().iterdir() if e.name.endswith(folder.name))
                self.assertFalse(folder.exists())
                if settle_first:
                    done = M.settle(False)
                    self.assertEqual([(r["folder"], r["saved"], r["files"]) for r in done], [("moved", "moved", 3)])
                res = M.restore(entry.name)
                self.assertEqual((res["folder"], len(res["files"])), (True, 3))
                self.assertEqual(self.tree(folder), whole)
                self.assertTrue(all(p.exists() for p in saved))
                self.assertFalse(entry.exists())

    # --- links: a junction or symbolic link is never reached through -------------------------------------------------

    def junction(self, link, target):
        """a directory junction (no administrator needed), skipped where there is none"""
        if os.name != "nt":
            self.skipTest("directory junctions are Windows'")
        import _winapi
        _winapi.CreateJunction(str(target), str(link))

    def outside(self, files):
        """a folder outside AddOns with files (a developer's repository, a shared library)"""
        self.n_out = getattr(self, "n_out", 0) + 1
        root = Path(self.tmp.name) / "dev" / f"o{self.n_out}"
        for rel, text in files.items():
            p = root / rel
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(text, encoding="utf-8")
        return root, self.tree(root)

    def test_across_volumes_an_addon_folder_that_is_a_junction_waits(self):
        repo, whole = self.outside({".git/HEAD": "ref: refs/heads/main\n", "Mine.lua": "a = 1\n",
                                    "Mine.toc": MADE_TOC.format(name="Mine", title="Mine", mark="无限工坊")})
        self.junction(self.addons / "Mine", repo)
        with self.cross_volume():
            row = M.remove(self.addons, "Mine", False, "toc")
            self.assertEqual((row["folder"], row["waiting"], row["left"]), ("waiting", True, []))
            self.assertEqual(row["link"], "")                                # the folder itself
            self.assertIn("Mine is a link", row["error"])
            self.assertEqual(self.tree(repo), whole)                         # the repository untouched
            self.assertFalse((Path(row["path"]) / "addon" / "Mine").exists())
            self.assertEqual(M.settle(False), [])                            # still a link: still waits
            self.assertEqual(self.tree(repo), whole)
            os.rmdir(self.addons / "Mine")                                   # the player takes the link away
            done = M.settle(False)
        self.assertEqual([r["folder"] for r in done], ["gone"])
        self.assertEqual(self.tree(repo), whole)

    def test_across_volumes_a_junction_in_the_addon_waits(self):
        libs, whole = self.outside({"lib.lua": "lib = 1\n", "sub/x.lua": "x = 1\n"})
        folder = self.addon("Linked")
        self.junction(folder / "Libs", libs)
        with self.cross_volume():
            row = M.remove(self.addons, "Linked", False, "toc")
            self.assertEqual((row["folder"], row["waiting"], row["link"]), ("waiting", True, "Libs"))
            self.assertIn("Libs is a link", row["error"])
            self.assertEqual(self.tree(libs), whole)                         # the shared library untouched
            self.assertTrue((folder / "Linked.lua").is_file())               # the addon as it was
            self.assertTrue(os.path.isjunction(folder / "Libs"))
            self.assertFalse((Path(row["path"]) / "addon" / "Linked").exists())
            os.rmdir(folder / "Libs")                                        # the link taken away
            done = M.settle(False)
            self.assertEqual([r["folder"] for r in done], ["moved"])
        self.assertFalse(folder.exists())
        self.assertEqual(self.tree(libs), whole)

    def test_on_one_volume_a_junction_moves_as_a_link(self):
        libs, whole = self.outside({"lib.lua": "lib = 1\n"})
        folder = self.addon("Same")
        self.junction(folder / "Libs", libs)
        row = M.remove(self.addons, "Same", False, "toc")
        self.assertEqual(row["folder"], "moved")
        self.assertTrue(os.path.isjunction(Path(row["path"]) / "addon" / "Same" / "Libs"))
        M.restore(row["id"])
        self.assertTrue(os.path.isjunction(folder / "Libs"))
        self.assertEqual(self.tree(libs), whole)

    def test_across_volumes_a_symbolic_link_in_the_addon_waits(self):
        libs, whole = self.outside({"lib.lua": "lib = 1\n"})
        folder = self.addon("Sym")
        try:
            os.symlink(libs, folder / "Libs", target_is_directory=True)
        except (OSError, NotImplementedError) as e:
            self.skipTest(f"no symbolic links here: {e}")
        with self.cross_volume():
            row = M.remove(self.addons, "Sym", False, "toc")
        self.assertEqual(row["folder"], "waiting")
        self.assertIn("Libs", row["error"])
        self.assertTrue(os.path.islink(folder / "Libs"))
        self.assertEqual(self.tree(libs), whole)

    def test_a_file_left_is_not_removed_through_a_junction(self):
        folder, whole = self.addon_of_five("Behind")
        with self.cross_volume():
            with self.held(folder / "ui" / "z_locked.lua", seen=False):
                row = M.remove(self.addons, "Behind", False, "toc")
            self.assertEqual(row["left"], ["ui/z_locked.lua"])
            os.remove(folder / "ui" / "z_locked.lua")
            os.rmdir(folder / "ui")
            other, same = self.outside({"z_locked.lua": "z = 1\n"})         # the same bytes, elsewhere
            self.junction(folder / "ui", other)
            M.settle(False)
        self.assertEqual(self.tree(other), same)

    # --- an emptied folder that cannot be removed yet -----------------------------------------------------------------

    @contextlib.contextmanager
    def current_folder(self, path):
        """a program whose current folder is in path: the folder cannot be removed (Windows), its files can"""
        path = Path(path)
        real = os.rmdir

        def rmdir(p, *a, **k):
            if Path(p) == path:                       # (Windows: ERROR_SHARING_VIOLATION; elsewhere EBUSY)
                raise PermissionError(errno.EBUSY, "The process cannot access the file because it is being used "
                                                   "by another process", str(p), 32)
            return real(p, *a, **k)
        with mock.patch.object(M.os, "rmdir", rmdir):
            yield

    def test_across_volumes_an_emptied_folder_held_is_removed_later(self):
        folder, whole = self.addon_of_five("Cwd")
        with self.cross_volume():
            with self.current_folder(folder):
                row = M.remove(self.addons, "Cwd", False, "toc")
                self.assertEqual((row["folder"], row["left"], row["waiting"]), ("moved", [], True))
                self.assertEqual(list(folder.iterdir()), [])                 # emptied, still there
                self.assertTrue(M.waiting())
                self.assertEqual(M.settle(False), [])                        # still held
            done = M.settle(False)
            self.assertEqual([(r["folder"], r["waiting"]) for r in done], [("moved", False)])
            self.assertFalse(folder.exists())
            self.assertFalse(M.waiting())
            M.restore(row["id"])
        self.assertEqual(self.tree(folder), whole)

    def test_restore_clears_the_empty_folder_a_removal_left(self):
        folder, whole = self.addon_of_five("Shell")
        with self.cross_volume():
            with self.current_folder(folder):
                row = M.remove(self.addons, "Shell", False, "toc")
                (folder / "sub").mkdir()                                     # only empty folders: nothing of worth
                with self.assertRaises(M.MadeError) as cm:
                    M.restore(row["id"])                                     # still held: said so
                self.assertEqual(cm.exception.code, "in_use")
                self.assertIn("current folder", str(cm.exception))
                self.assertTrue((Path(row["path"]) / "addon" / "Shell").is_dir())
            res = M.restore(row["id"])                                       # let go: cleared, then put back
        self.assertEqual(res["folder"], True)
        self.assertEqual(self.tree(folder), whole)

    def test_restore_names_what_is_in_a_folder_of_its_name(self):
        folder, whole = self.addon_of_five("Edited2")
        with self.cross_volume():
            with self.held(folder / "b.lua", seen=False):
                row = M.remove(self.addons, "Edited2", False, "toc")
            (folder / "b.lua").write_text("b = 2\n", encoding="utf-8")       # the player's edit after the move
            M.settle(False)
            with self.assertRaises(M.MadeError) as cm:
                M.restore(row["id"])
        self.assertEqual(cm.exception.code, "addon_exists")
        self.assertIn("b.lua", str(cm.exception))
        self.assertIn("changed", str(cm.exception))
        self.assertEqual((folder / "b.lua").read_text(encoding="utf-8"), "b = 2\n")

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
