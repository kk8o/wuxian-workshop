"""The lab modules an extension declares (a preview): the manifest's lab and an addon's ## X-Wuxian-Lab as they are
checked and kept (local/validate.py, manifest.py), shown in a summary where what it requires is (summary.py), and held
against the game's modules in a row (host.py: lab, lab_unmet). The switch itself is the player's, in the game: nothing
here stops an extension for a module that is off."""
import json
import tempfile
import unittest
from pathlib import Path

from wuxianworkshop.local import manifest as M
from wuxianworkshop.local import summary as S
from wuxianworkshop.local import validate as V

from .util import HostCase

GAME = [dict(id="state", version=2, status="试验", title="状态树", why="", users=[], decide_by="0.11", on=True,
             pending_off=False, needs=[]),
        dict(id="sm", version=1, status="试验", title="状态机", why="", users=[], decide_by="0.11", on=False,
             pending_off=False, needs=["state"]),
        dict(id="going", version=1, status="试验", title="", why="", users=[], decide_by="", on=True, pending_off=True,
             needs=[])]


class Rules(unittest.TestCase):
    def check(self, raw):
        out = []
        return V.check_lab(raw, out, "wuxian-extension.json: lab"), out

    def test_what_is_kept(self):
        self.assertEqual(self.check(None), ({}, []))
        self.assertEqual(self.check({}), ({}, []))
        self.assertEqual(self.check({"sm": 1, "state": 3, "a_1": 999999}), ({"a_1": 999999, "sm": 1, "state": 3}, []))

    def test_what_is_refused(self):
        for raw, where, said in (
                (["state"], "wuxian-extension.json: lab", "lab is the lab modules the extension uses, an object"),
                ("state 1", "wuxian-extension.json: lab", "lab is the lab modules the extension uses, an object"),
                ({"State": 1}, "wuxian-extension.json: lab.State", "'State' is no lab module's id"),
                ({"1st": 1}, "wuxian-extension.json: lab.1st", "'1st' is no lab module's id"),
                ({"lab.state": 1}, "wuxian-extension.json: lab.lab.state", "'lab.state' is no lab module's id"),
                ({"s" * 25: 1}, f"wuxian-extension.json: lab.{'s' * 25}", f"{'s' * 25!r} is no lab module's id"),
                ({"state": 0}, "wuxian-extension.json: lab.state", "0 is no version of a lab module"),
                ({"state": -1}, "wuxian-extension.json: lab.state", "-1 is no version of a lab module"),
                ({"state": "1"}, "wuxian-extension.json: lab.state", "'1' is no version of a lab module"),
                ({"state": 1.5}, "wuxian-extension.json: lab.state", "1.5 is no version of a lab module"),
                ({"state": True}, "wuxian-extension.json: lab.state", "True is no version of a lab module"),
                ({"state": None}, "wuxian-extension.json: lab.state", "None is no version of a lab module"),
                ({"state": 10 ** 7}, "wuxian-extension.json: lab.state", "10000000 is no version of a lab module")):
            kept, out = self.check(raw)
            self.assertEqual(kept, {}, raw)
            self.assertEqual([(p["level"], p["where"], p["message"]) for p in out], [("error", where, said)], raw)
            self.assertTrue(out[0]["hint"], raw)
        kept, out = self.check({f"m{i}": 1 for i in range(V.LAB_MOST + 1)})
        self.assertEqual((kept, out[0]["message"]), ({}, "at most 16 lab modules (it gave 17)"))
        kept, out = self.check({"state": 1, "bad id": 1})                # the good one of a bad pair is kept
        self.assertEqual((kept, len(out)), ({"state": 1}, 1))

    def test_the_toc_line(self):
        for text, want in (("state 1, sm 1", {"state": 1, "sm": 1}), ("state 1", {"state": 1}),
                           (" state\t2 ,sm 1,", {"state": 2, "sm": 1}), ("state 1, state 3, state 2", {"state": 3}),
                           ("state", {}), ("state one", {}), ("state 0", {}), ("State 1", {}), ("state 1 2", {}),
                           ("state 1.0", {}), ("state　1", {}), ("", {}), (None, {}),
                           ("sm 1, bad one, state 2", {"sm": 1, "state": 2})):
            self.assertEqual(V.parse_lab(text), want, text)
        self.assertEqual(V.LAB_FIELD, "X-Wuxian-Lab")

    def test_whose_a_capability_and_a_hear_are(self):
        for cap, module in (("lab.state.get", "state"), ("lab.sm.list", "sm"), ("lab.state.a.b", "state"),
                            ("lab.list", None), ("kit.lab.list", None), ("state.get", None), ("lab", None),
                            ("lab.State.get", None), (None, None), (5, None)):
            self.assertEqual(V.lab_module(cap), module, cap)
        for entry, module in (("state:ui.auction", "state"), ("state:*", "state"), ("bus:state.x", None),
                              ("game:state", None), ("sm:x", None), ("state", None), (None, None)):
            self.assertEqual(V.lab_hear_module(entry), module, entry)

    def test_what_the_game_does_not_give(self):
        self.assertEqual(V.lab_unmet({"state": 1}, None), [])            # not known: nothing is unmet
        self.assertEqual(V.lab_unmet({}, GAME), [])
        self.assertEqual(V.lab_unmet({"state": 2, "going": 1}, GAME), [])   # on (one until the next reload: still on)
        self.assertEqual(V.lab_unmet({"state": 3, "sm": 1, "gone": 1}, GAME),
                         [dict(id="gone", needs=1, has=None, why="absent"), dict(id="sm", needs=1, has=1, why="off"),
                          dict(id="state", needs=3, has=2, why="old")])
        self.assertEqual(V.lab_unmet({"state": 1}, []), [dict(id="state", needs=1, has=None, why="absent")])
        said = [V.lab_unmet_text(u) for u in V.lab_unmet({"state": 3, "sm": 1, "gone": 1}, GAME)]
        self.assertEqual(said[0], "needs the lab module gone 1, which the game's WuxianKit does not have")
        self.assertEqual(said[1], "needs the lab module sm 1, which is off: only the player switches a lab module on, "
                                  "in the game (/wk, its settings, 实验室)")
        self.assertEqual(said[2], "needs the lab module state 3; the game's WuxianKit has version 2 of it")


class Folder(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(self.tmp.cleanup)
        self.folder = Path(self.tmp.name).resolve() / "watcher"
        self.folder.mkdir()
        (self.folder / "AGENT.md").write_text("# x\n", encoding="utf-8")

    def addon(self, name, lab=None, gid=None):
        d = self.folder / M.ADDONS_DIR / name
        d.mkdir(parents=True, exist_ok=True)
        lines = ["## Interface: 16001", f"## Title: {name}", "## Version: 1.0.0"]
        lines += [f"## X-WuxianKit-Extension: {gid}"] if gid else []
        lines += [f"## X-Wuxian-Lab: {lab}"] if lab else []
        (d / f"{name}.toc").write_text("\n".join(lines) + "\n\ncore.lua\n", encoding="utf-8")
        (d / "core.lua").write_text("print('x')\n", encoding="utf-8")
        (d / "AGENT.md").write_text("# x\n", encoding="utf-8")

    def check(self, run=True, **fields):
        data = dict({"id": "watcher", "title": "观察"}, **({"run": ["python", "main.py"]} if run else {}), **fields)
        (self.folder / M.MANIFEST).write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
        return M.check_manifest(self.folder)


class Manifest(Folder):
    def test_the_field(self):
        self.assertIn("lab", M.FIELDS)
        m, problems = self.check()
        self.assertEqual((problems, m["lab"], m["game_lab"], M.lab_of(m)), ([], {}, {}, {}))
        m, problems = self.check(lab={"state": 1, "sm": 2})
        self.assertEqual((problems, m["lab"]), ([], {"sm": 2, "state": 1}))
        m, problems = self.check(lab={"state": "1"})
        self.assertIsNone(m)
        self.assertEqual([(p["level"], p["where"]) for p in problems], [("error", "wuxian-extension.json: lab.state")])
        self.assertIn("'1' is no version of a lab module", problems[0]["message"])
        self.assertIn("whole number from 1", problems[0]["hint"])

    def test_with_a_game_half(self):
        self.addon("WuxianWatcher", lab="state 2, sm 1")
        self.addon("WuxianWatcher_More", lab="state 3")
        m, problems = self.check(lab={"state": 1, "plan": 1}, addons=["WuxianWatcher", "WuxianWatcher_More"])
        self.assertEqual(problems, [])
        self.assertEqual((m["lab"], m["game_lab"]), ({"plan": 1, "state": 1}, {"sm": 1, "state": 3}))
        self.assertEqual(M.lab_of(m), {"plan": 1, "sm": 1, "state": 3})  # the higher version where both name one
        self.assertEqual(M.addon_lab(self.folder, "WuxianWatcher"), {"state": 2, "sm": 1})
        self.assertEqual(M.addon_lab(self.folder, "Nothing"), {})

    def test_in_the_game_only(self):
        """its manifest's lab is kept as written, without a warning: what WuxianKit reads is the .toc"""
        self.addon("WuxianWatcher", lab="sm 1", gid="watcher")
        m, problems = self.check(run=False, lab={"state": 1}, addons=["WuxianWatcher"])
        self.assertEqual(problems, [])
        self.assertEqual((m["where"], m["lab"], m["game_lab"], M.lab_of(m)),
                         ("game", {"state": 1}, {"sm": 1}, {"sm": 1, "state": 1}))


class Summary(Folder):
    def test_where_what_it_requires_is(self):
        self.addon("WuxianWatcher", lab="sm 1")
        m, _ = self.check(lab={"state": 1}, requires={"kit": "0.10.0"}, addons=["WuxianWatcher"])
        s = S.of_folder(m)
        self.assertEqual((s["lab"], s["game"][0]["lab"]), ({"state": 1}, {"sm": 1}))
        self.assertEqual((S.lab_list(s), S.lab_of(s)), (["state 1", "WuxianWatcher: sm 1"], {"sm": 1, "state": 1}))
        said = S.lines(s)
        at = said.index("  requires: WuxianKit 0.10.0")
        self.assertEqual(said[at + 1], "  lab modules (a preview): state 1 (off until the player switches them on in "
                                       "the game: /wk, its settings)")
        self.assertIn("    X-Wuxian-Lab: sm 1 (lab modules, a preview: off until the player switches them on in the "
                      "game)", said)

    def test_none_says_nothing_and_a_change_is_seen(self):
        self.addon("WuxianWatcher")
        m, _ = self.check(addons=["WuxianWatcher"])
        old = S.of_folder(m)
        self.assertEqual((old["lab"], old["game"][0]["lab"]), ({}, {}))
        self.assertFalse([line for line in S.lines(old) if "lab" in line.lower()])
        self.addon("WuxianWatcher", lab="sm 1")
        m, _ = self.check(lab={"state": 2}, addons=["WuxianWatcher"])
        changes = S.compare(old, S.of_folder(m))
        self.assertEqual([c for c in changes if c["field"] == "lab"],
                         [dict(field="lab", added=["state 2", "WuxianWatcher: sm 1"], removed=[])])
        self.assertIn("lab: + state 2, WuxianWatcher: sm 1", S.changed(changes))
        self.assertLess(S.FIELDS.index("requires"), S.FIELDS.index("lab"))

    def test_an_addon_found_in_the_game(self):
        self.addon("WuxianWatcher", lab="state 1", gid="watcher")
        s = S.of_addon(self.folder / M.ADDONS_DIR / "WuxianWatcher")
        self.assertEqual((s["lab"], s["game"][0]["lab"]), ({}, {"state": 1}))


class Row(HostCase):
    """a row's lab and lab_unmet: what it declares against the game's modules as the daemon last read them"""

    def test_against_the_games_modules(self):
        row, folder = self.add(lab={"state": 1, "sm": 1})
        self.assertEqual((row["lab"], row["lab_unmet"]), ({"sm": 1, "state": 1}, []))   # the game's are not known
        self.assertIsNone(self.host.lab_known())
        self.assertTrue(self.host.lab_wanted())
        self.host.lab_modules = lambda: GAME
        row = self.host.get("fx")
        self.assertEqual(row["lab_unmet"], [dict(id="sm", needs=1, has=1, why="off")])
        self.assertEqual((row["state"], row["error"], row["unmet"]), ("stopped", None, []))   # nothing stops for it
        self.host.lab_modules = lambda: [dict(GAME[0]), dict(GAME[1], on=True)]
        self.assertEqual(self.host.get("fx")["lab_unmet"], [])
        self.host.lab_modules = lambda: 1 / 0                             # a getter that breaks: not known
        self.assertEqual(self.host.get("fx")["lab_unmet"], [])

    def test_one_that_declares_none(self):
        row, _ = self.add()
        self.assertEqual((row["lab"], row["lab_unmet"]), ({}, []))
        self.assertFalse(self.host.lab_wanted())
        self.host.lab_modules = lambda: GAME
        self.assertEqual(self.host.get("fx")["lab_unmet"], [])

    def test_one_that_is_off_is_not_wanted(self):
        self.add(lab={"state": 1})
        self.assertTrue(self.host.lab_wanted())
        self.host.set("fx", enabled=False)
        self.assertFalse(self.host.lab_wanted())

    def test_the_check_says_what_is_off(self):
        self.host.lab_modules = lambda: GAME
        self.add(lab={"sm": 1})
        found = [p for p in self.host.check("fx")["problems"] if "lab" in p["where"]]
        self.assertEqual([(p["level"], p["where"]) for p in found], [("warning", "wuxian-extension.json: lab.sm")])
        self.assertIn("fx needs the lab module sm 1, which is off", found[0]["message"])


if __name__ == "__main__":
    unittest.main()
