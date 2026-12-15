"""agent/history.py: the kept versions of addons, their diffs and restores, in a temporary WUXIAN_HOME."""
import os
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from wuxianworkshop.agent import history as H


class History(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        self.env = mock.patch.dict(os.environ, {"WUXIAN_HOME": str(root / "home")})
        self.env.start()
        self.addons = root / "AddOns"
        self.folder = self.addons / "Foo"
        self.write("Foo.toc", "## Interface: 16001\nCore.lua\n")
        self.write("Core.lua", "local a = 1\nprint(a)\n")

    def tearDown(self):
        self.env.stop()
        self.tmp.cleanup()

    def write(self, rel, text, mtime=None):
        p = self.folder / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(text.encode("utf-8") if isinstance(text, str) else text)
        if mtime is not None:
            os.utime(p, ns=(mtime, mtime))
        return p

    def save(self, reason="manual", note=""):
        return H.save(self.addons, "Foo", reason, note)

    def test_a_version_only_when_the_files_changed(self):
        v1 = self.save("watch")
        self.assertEqual((v1["id"], v1["new"], v1["count"], v1["counts"]["added"]), (1, True, 2, 2))
        again = self.save("load")
        self.assertEqual((again["id"], again["new"]), (1, False))
        self.write("Core.lua", "local a = 2\nprint(a)\n")
        self.write("New.lua", "x = 1\n")
        (self.folder / "Foo.toc").unlink()
        v2 = self.save("save", "Core.lua")
        self.assertEqual((v2["id"], v2["new"], v2["reason"], v2["note"]), (2, True, "save", "Core.lua"))
        self.assertEqual((v2["added"], v2["changed"], v2["removed"]), (["New.lua"], ["Core.lua"], ["Foo.toc"]))
        listed = H.versions(self.addons, "Foo")
        self.assertEqual([v["id"] for v in listed["versions"]], [2, 1])              # newest first
        self.assertTrue(listed["now"]["same"])
        self.write("New.lua", "x = 2\n")
        now = H.versions(self.addons, "Foo")["now"]
        self.assertEqual((now["same"], now["since"], now["changed"]), (False, 2, ["New.lua"]))

    def test_dot_folders_big_files_and_too_big_addons(self):
        self.write(".git/HEAD", "ref: refs/heads/main\n")
        self.write("media/big.blp", b"x" * 300)
        with mock.patch.object(H, "MAX_FILE", 200):
            v = self.save()
        self.assertEqual(v["count"], 2)
        self.assertEqual(v["skipped"], [dict(path="media/big.blp", size=300)])
        with mock.patch.object(H, "MAX_TOTAL", 10), self.assertRaises(H.TooBig):
            self.save()
        with mock.patch.object(H, "MAX_FILES", 1), self.assertRaises(H.TooBig):
            self.save()

    def test_same_size_and_time_stamp_is_not_read_again(self):
        stamp = time.time_ns() - 10 ** 10
        self.write("Core.lua", "local a = 1\n", stamp)
        self.save()
        self.write("Core.lua", "local b = 1\n", stamp)       # same size, same time stamp: taken to be unchanged
        self.assertFalse(self.save()["new"])
        self.write("Core.lua", "local c = 1\n", stamp + 10 ** 7)     # NTFS keeps 100 ns steps
        self.assertTrue(self.save()["new"])

    def test_restore_writes_back_removes_and_can_be_undone(self):
        self.write("ui/Window.lua", "w = 1\n")
        self.save("watch")
        self.write("Core.lua", "broken(\n")
        self.write("extra/deep/More.lua", "m = 1\n")
        (self.folder / "ui" / "Window.lua").unlink()
        self.write(".git/HEAD", "keep me\n")
        res = H.restore(self.addons, "Foo", 1)
        self.assertEqual((res["restored"], res["saved"], res["saved_new"]), (1, 2, True))
        self.assertEqual(res["written"], ["Core.lua", "ui/Window.lua"])
        self.assertEqual(res["removed"], ["extra/deep/More.lua"])
        self.assertEqual((self.folder / "Core.lua").read_text(), "local a = 1\nprint(a)\n")
        self.assertEqual((self.folder / "ui" / "Window.lua").read_text(), "w = 1\n")
        self.assertFalse((self.folder / "extra").exists())                         # emptied folders go too
        self.assertTrue((self.folder / ".git" / "HEAD").exists())                  # never kept, never touched
        v2 = H.versions(self.addons, "Foo")["versions"][0]
        self.assertEqual((v2["id"], v2["reason"], v2["note"]), (2, "restore", "#1"))
        H.restore(self.addons, "Foo", 2)                                            # the restore undone
        self.assertEqual((self.folder / "Core.lua").read_text(), "broken(\n")
        self.assertEqual((self.folder / "extra" / "deep" / "More.lua").read_text(), "m = 1\n")
        self.assertFalse((self.folder / "ui" / "Window.lua").exists())

    def test_restore_over_a_name_that_differs_only_in_case(self):
        """core.lua then, Core.lua now: on NTFS one file. The restore leaves core.lua, with the version's text"""
        (self.folder / "Core.lua").unlink()
        self.write("core.lua", "local a = 1\n")
        self.save()
        (self.folder / "core.lua").unlink()
        self.write("Core.lua", "local a = 2\n")
        res = H.restore(self.addons, "Foo", 1)
        self.assertEqual((res["written"], res["removed"]), (["core.lua"], ["Core.lua"]))
        self.assertEqual([p.name for p in self.folder.iterdir() if p.suffix == ".lua"], ["core.lua"])
        self.assertEqual((self.folder / "core.lua").read_text(), "local a = 1\n")

    def test_restore_brings_back_a_deleted_addon_and_a_read_only_file(self):
        self.save()
        self.write("Core.lua", "changed\n")
        os.chmod(self.folder / "Core.lua", 0o444)
        H.restore(self.addons, "Foo", 1)
        self.assertEqual((self.folder / "Core.lua").read_text(), "local a = 1\nprint(a)\n")
        os.chmod(self.folder / "Core.lua", 0o666)
        import shutil
        shutil.rmtree(self.folder)
        res = H.restore(self.addons, "Foo", 1)
        self.assertEqual((res["saved"], sorted(res["written"])), (None, ["Core.lua", "Foo.toc"]))
        self.assertTrue((self.folder / "Foo.toc").is_file())
        with self.assertRaises(H.NotFound):
            H.restore(self.addons, "Foo", 9)

    def test_diffs(self):
        self.write("art.tga", b"\0\1\2")
        self.save()
        self.write("Core.lua", "local a = 2\nprint(a)\n")
        self.write("Chinese.lua", "-- 说明\n".encode("gb18030"))
        self.write("art.tga", b"\0\1\2\3")
        d = H.diff(self.addons, "Foo", 1)
        self.assertEqual((d["base"], d["to"], d["truncated"]), (1, "now", False))
        rows = {f["path"]: f for f in d["files"]}
        self.assertEqual({p: f["status"] for p, f in rows.items()},
                         {"Core.lua": "changed", "Chinese.lua": "added", "art.tga": "changed"})
        self.assertIn("-local a = 1\n+local a = 2", rows["Core.lua"]["diff"])
        self.assertEqual((rows["Core.lua"]["plus"], rows["Core.lua"]["minus"]), (1, 1))
        self.assertIn("+-- 说明", rows["Chinese.lua"]["diff"])
        self.assertEqual((rows["art.tga"]["binary"], rows["art.tga"]["new_size"]), (True, 4))
        self.save()
        prev = H.diff(self.addons, "Foo", 2, "prev")
        self.assertEqual((prev["base"], prev["to"], len(prev["files"])), (1, 2, 3))
        first = H.diff(self.addons, "Foo", 1, "prev")
        self.assertEqual((first["base"], {f["status"] for f in first["files"]}), (None, {"added"}))
        back = H.diff(self.addons, "Foo", 2, 1)
        self.assertIn("-local a = 2\n+local a = 1", {f["path"]: f for f in back["files"]}["Core.lua"]["diff"])
        cut = H.diff(self.addons, "Foo", 1, max_lines=4)
        self.assertTrue(cut["truncated"])
        self.assertEqual(sum(len(f.get("diff", "").splitlines()) for f in cut["files"]), 4)

    def test_old_versions_go_automatic_ones_first(self):
        with mock.patch.object(H, "KEEP", 3):
            for i, reason in enumerate(["watch", "load", "manual", "save", "save"]):
                self.write("Core.lua", f"v = {i}\n")
                self.save(reason)
            kept = [(v["id"], v["reason"]) for v in reversed(H.versions(self.addons, "Foo")["versions"])]
        self.assertEqual(kept, [(1, "watch"), (3, "manual"), (5, "save")])
        home = Path(os.environ["WUXIAN_HOME"]) / "history" / "Foo"
        self.assertEqual(sorted(p.name for p in (home / "versions").iterdir()), ["000001.json", "000003.json", "000005.json"])
        objects = [p for p in (home / "objects").rglob("*") if p.is_file()]
        self.assertEqual(len(objects), 4)                    # Foo.toc and Core.lua of 1, 3 and 5
        for vid in (1, 3, 5):
            H.diff(self.addons, "Foo", vid)                   # every kept version still reads
        (home / "index.json").unlink()                        # the index is made again from the versions
        self.assertEqual([v["id"] for v in H.versions(self.addons, "Foo")["versions"]], [5, 3, 1])
        self.assertEqual(self.save("manual")["new"], False)
        self.write("Core.lua", "v = 9\n")
        self.assertEqual(self.save()["id"], 6)

    def test_restore_with_keep_versions_kept_never_drops_its_target(self):
        """KEEP versions there: the "restore" version a restore keeps first prunes one, never the one it goes back to"""
        with mock.patch.object(H, "KEEP", 3):
            self.save("new")
            self.write("Old.lua", "only in #2\n")
            self.write("Core.lua", "unique to #2\n")
            self.assertEqual(self.save("load")["id"], 2)
            (self.folder / "Old.lua").unlink()
            self.write("Core.lua", "v = 3\n")
            self.write("Extra.lua", "x = 3\n")
            self.save("save")
            self.write("Core.lua", "edited, not loaded yet\n")
            res = H.restore(self.addons, "Foo", 2)
            ids = [v["id"] for v in reversed(H.versions(self.addons, "Foo")["versions"])]
        self.assertEqual((res["restored"], res["saved"]), (2, 4))
        self.assertEqual(ids, [1, 2, 4])                     # #3, the oldest automatic one beside the target, went
        self.assertEqual(sorted(p.name for p in self.folder.iterdir()), ["Core.lua", "Foo.toc", "Old.lua"])
        self.assertEqual((self.folder / "Core.lua").read_text(), "unique to #2\n")
        self.assertEqual((self.folder / "Old.lua").read_text(), "only in #2\n")
        self.assertTrue(H.versions(self.addons, "Foo")["now"]["same"] is False)   # the latest is #4, the files before
        self.assertEqual(H.diff(self.addons, "Foo", 2)["files"], [])
        H.restore(self.addons, "Foo", 4)                     # and #4 still undoes it
        self.assertEqual((self.folder / "Core.lua").read_text(), "edited, not loaded yet\n")

    def test_a_restore_that_cannot_finish_puts_the_files_back(self):
        self.save()
        self.write("Core.lua", "edited\n")
        self.write("Extra.lua", "extra\n")
        self.write("Old.lua", "old\n")
        self.save()                                          # #2
        H.restore(self.addons, "Foo", 1)
        before = {p.name: p.read_bytes() for p in self.folder.iterdir()}
        real = H._write_file

        def write(dest, data):
            if dest.name == "Old.lua":                       # in use
                raise PermissionError(13, "in use", str(dest))
            return real(dest, data)
        with mock.patch.object(H, "_write_file", write):
            with self.assertRaises(H.Stopped) as cm:
                H.restore(self.addons, "Foo", 2)             # Core.lua and Extra.lua written, then Old.lua cannot be
        self.assertEqual(cm.exception.code, "restore_stopped")
        self.assertIn("Old.lua", str(cm.exception))
        self.assertIn("as they were before it", str(cm.exception))
        self.assertEqual({p.name: p.read_bytes() for p in self.folder.iterdir()}, before)

    def test_a_restore_that_cannot_finish_nor_go_back_says_so(self):
        self.write("Extra.lua", "extra\n")
        self.write("Core.lua", "v1\n")
        self.save()
        (self.folder / "Extra.lua").unlink()
        self.write("Core.lua", "v2\n")
        self.write("Old.lua", "old\n")
        self.save()                                          # #2
        H.restore(self.addons, "Foo", 1)                     # Old.lua gone, Extra.lua back, Core.lua v1
        real = H._write_file
        calls = []

        def stubborn(dest, data):
            calls.append(dest.name)
            if dest.name == "Old.lua" or (dest.name == "Extra.lua" and "Old.lua" in calls):
                raise PermissionError(13, "in use", str(dest))
            return real(dest, data)
        with mock.patch.object(H, "_write_file", stubborn):
            with self.assertRaises(H.Stopped) as cm:
                H.restore(self.addons, "Foo", 2)             # Extra.lua removed, Core.lua written, Old.lua fails
        self.assertIn("could not be put back", str(cm.exception))
        self.assertIn("Extra.lua", str(cm.exception))
        self.assertIn("restore #3", str(cm.exception))
        self.assertEqual((self.folder / "Core.lua").read_text(), "v1\n")   # put back
        H.restore(self.addons, "Foo", 3)
        self.assertEqual((self.folder / "Extra.lua").read_text(), "extra\n")

    @unittest.skipUnless(os.name == "nt", "a file held open blocks its replacement on Windows")
    def test_a_file_held_open_stops_the_restore_with_nothing_changed(self):
        self.save()
        self.write("Core.lua", "edited\n")
        self.write("Extra.lua", "extra\n")
        before = {p.name: p.read_bytes() for p in self.folder.iterdir()}
        with open(self.folder / "Core.lua", "rb"):         # an editor holding it (no FILE_SHARE_DELETE)
            with self.assertRaises(H.Stopped) as cm:
                H.restore(self.addons, "Foo", 1)             # Extra.lua removed first, then Core.lua cannot be replaced
        self.assertIn("Core.lua", str(cm.exception))
        self.assertEqual({p.name: p.read_bytes() for p in self.folder.iterdir()}, before)
        self.assertEqual(H.restore(self.addons, "Foo", 1)["written"], ["Core.lua"])

    def test_a_damaged_content_stops_a_restore_before_anything_is_touched(self):
        self.save()
        self.write("Core.lua", "edited\n")
        home = Path(os.environ["WUXIAN_HOME"]) / "history" / "Foo"
        for obj in (home / "objects").rglob("*"):
            if obj.is_file():
                obj.write_bytes(b"not zlib")
        with self.assertRaises(H.HistoryError):
            H.restore(self.addons, "Foo", 1)
        self.assertEqual((self.folder / "Core.lua").read_text(), "edited\n")
        self.assertEqual(len(H.versions(self.addons, "Foo")["versions"]), 1)   # no "restore" version either

    def test_pruning_keeps_the_contents_of_a_version_file_it_could_not_remove(self):
        real = Path.unlink

        def unlink(path, *a, **k):
            if path.name == "000002.json":
                raise PermissionError(13, "in use", str(path))
            return real(path, *a, **k)
        with mock.patch.object(H, "KEEP", 2):
            self.save("manual")
            self.write("Core.lua", "only #2\n")
            self.save("load")
            self.write("Core.lua", "v3\n")
            with mock.patch.object(Path, "unlink", unlink):
                self.save("load")                            # #2 goes from the index, its file stays
            ids = [v["id"] for v in reversed(H.versions(self.addons, "Foo")["versions"])]
        self.assertEqual(ids, [1, 2, 3])                     # the index is made again from the files
        H.restore(self.addons, "Foo", 2)
        self.assertEqual((self.folder / "Core.lua").read_text(), "only #2\n")

    # --- links: a junction or symbolic link in an addon is not followed ---------------------------------------------

    def junction(self, link, target):
        if os.name != "nt":
            self.skipTest("directory junctions are Windows'")
        import _winapi
        _winapi.CreateJunction(str(target), str(link))

    def test_a_link_in_the_addon_is_neither_kept_nor_written_through(self):
        shared = Path(self.tmp.name) / "Shared"                       # a library another addon uses
        shared.mkdir()
        (shared / "lib.lua").write_bytes(b"shared\n")
        self.write("Libs/lib.lua", "ours\n")
        self.save()                                                   # #1: Libs a folder of the addon
        (self.folder / "Libs" / "lib.lua").unlink()
        (self.folder / "Libs").rmdir()
        self.junction(self.folder / "Libs", shared)
        v2 = self.save()                                              # #2: Libs a link: not in it
        self.assertEqual(v2["removed"], ["Libs/lib.lua"])
        self.assertTrue(H.is_link(self.folder / "Libs"))
        self.assertFalse(H.is_link(self.folder / "Core.lua"))
        with self.assertRaises(H.HistoryError) as cm:
            H.restore(self.addons, "Foo", 1)                          # would write through the link: refused
        self.assertIn("Libs/lib.lua", str(cm.exception))
        self.assertEqual((shared / "lib.lua").read_bytes(), b"shared\n")
        self.write("Core.lua", "edited\n")
        H.restore(self.addons, "Foo", 2)                              # one without Libs: the link and its files stay
        self.assertTrue(H.is_link(self.folder / "Libs"))
        self.assertEqual(sorted(p.name for p in shared.iterdir()), ["lib.lua"])
        self.assertEqual((self.folder / "Core.lua").read_text(), "local a = 1\nprint(a)\n")

    def test_an_addon_folder_that_is_a_junction_is_kept_and_restored_in_place(self):
        repo = Path(self.tmp.name) / "dev" / "Dev"                    # a developer's repository, linked into AddOns
        (repo / ".git").mkdir(parents=True)
        (repo / ".git" / "HEAD").write_bytes(b"ref: refs/heads/main\n")
        (repo / "Dev.lua").write_bytes(b"v1\n")
        self.junction(self.addons / "Dev", repo)
        H.save(self.addons, "Dev", "manual")
        (repo / "Dev.lua").write_bytes(b"v2\n")
        (repo / "New.lua").write_bytes(b"new\n")
        res = H.restore(self.addons, "Dev", 1)
        self.assertEqual(res["removed"], ["New.lua"])
        self.assertEqual((repo / "Dev.lua").read_bytes(), b"v1\n")
        self.assertEqual((repo / ".git" / "HEAD").read_bytes(), b"ref: refs/heads/main\n")   # dot folders untouched
        self.assertTrue(H.is_link(self.addons / "Dev"))
        for p in sorted(repo.rglob("*"), reverse=True):
            p.unlink() if p.is_file() else p.rmdir()
        repo.rmdir()                                                  # the link left pointing nowhere
        with self.assertRaises(H.HistoryError) as cm:
            H.restore(self.addons, "Dev", 1)
        self.assertIn("a link to a folder that is not there", str(cm.exception))
        self.assertFalse(repo.exists())                               # nothing made through it

    def test_names_summary_and_forget(self):
        for bad in ("", "../x", "a/b", ".hidden", "WoWBridge", "!WuxianWorkshop", None):
            with self.assertRaises(H.HistoryError):
                H.save(self.addons, bad, "manual")
        with self.assertRaises(H.NotFound):
            H.save(self.addons, "Missing", "manual")
        with self.assertRaises(H.HistoryError):
            self.save("whatever")
        self.save()
        rows = H.summary(sizes=True)
        self.assertEqual([(r["addon"], r["versions"], r["latest_id"]) for r in rows], [("Foo", 1, 1)])
        self.assertGreater(rows[0]["bytes"], 0)
        self.assertEqual(H.versions(self.addons, "Other"), dict(addon="Other", versions=[], now=None))
        H.forget("Foo")
        self.assertEqual(H.summary(), [])
        with self.assertRaises(H.NotFound):
            H.forget("Foo")


if __name__ == "__main__":
    unittest.main()
