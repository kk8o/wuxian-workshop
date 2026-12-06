"""Hearing the state tree (the source state, the lab module state's: a preview): an entry state:<path> is heard by a
path of the tree, its segments as the tree writes them (a frame's name: MailFrame), and hears that path and all under
it. The rule is the state source's alone: every other source keeps its lowercase names. What follows from it: an
entry as kept (a trailing .* left off), what an item is heard by (whole segments, case as written), a manifest's app
hear and reactions, a reaction set by the agent, what the game is told when the union is merged over one app's limit
(by whole segments, never state:*), and what the catalog says while the module is off."""
import json
import tempfile
import unittest
from pathlib import Path

from wuxianworkshop.local import manifest as M
from wuxianworkshop.local import reactions as R
from wuxianworkshop.local import validate as V

from .test_reactions import Fake

MAIL = "state:ui.window.MailFrame.open"
AUCTION = "state:ui.window.AuctionHouseFrame"


def record(path, **more):
    """an item of the state source: a record of the tree's change log"""
    return {"source": "state", "kind": "state.change", "time": 1, "data": dict({"seq": 7, "path": path, "to": True}, **more)}


class Entries(unittest.TestCase):
    def test_a_path_as_the_tree_writes_it(self):
        for entry, what in ((MAIL, "ui.window.MailFrame.open"), (AUCTION, "ui.window.AuctionHouseFrame"),
                            ("state:sm.act.collect", "sm.act.collect"), ("state:ui", "ui"), ("state:UI_2", "UI_2"),
                            ("state:a.b.c.d.e.f.g.h", "a.b.c.d.e.f.g.h"), ("state:" + "a" * 120, "a" * 120),
                            ("state:ui.window.*", "ui.window"), ("state:ui.*", "ui"), ("state:9.x", "9.x")):
            self.assertEqual(V.hear_split(entry), ("state", what), entry)
            self.assertIsNone(V.hear_problem(entry), entry)
        self.assertEqual((V.STATE_SEGMENTS, V.STATE_PATH_BYTES), (8, 120))

    def test_what_is_no_path(self):
        for entry in ("state:", "state:*", "state:.ui", "state:ui.", "state:ui..x", "state:ui.win-dow", "state:ui window",
                      "state:ui.窗口", "state:a.b.c.d.e.f.g.h.i", "state:" + "a" * 121, "state:ui.*.x", "state:ui.**",
                      "state:" + ".".join(["a" * 20] * 6), "state:ui:x", "state:ui.window.*.*"):
            self.assertIsNone(V.hear_split(entry), entry)
            why = V.hear_problem(entry)
            self.assertIn("is no path of the state tree", why, entry)
            self.assertIn("at most 8 segments and 120 bytes", why, entry)
            self.assertIn("state:ui.window.MailFrame", why, entry)
            self.assertLess(len(why), 520, entry)                         # (a long entry is cut in the message)

    def test_other_sources_keep_their_rule(self):
        for entry in ("game:Combat", "bus:Mail.arrived", "route:Step", "chat:Guild", "voice:Said", "State:ui", "bus:a.b.*.c"):
            self.assertIsNone(V.hear_split(entry), entry)
            self.assertEqual(V.hear_problem(entry), f"{entry!r} is no hear entry", entry)
        for entry, what in (("game:combat.start", "combat.start"), ("game:*", "*"), ("bus:mail.*", "mail.*"),
                            ("voice:said", "said"), ("statex:said", "said")):
            self.assertEqual(V.hear_split(entry), (entry.split(":")[0], what), entry)
        self.assertIn("bus is heard by a topic", V.hear_problem("bus:*"))
        self.assertEqual(V.HEAR_WHAT.pattern, r"^(\*|[a-z0-9_]+(\.[a-z0-9_]+)*(\.\*)?)\Z")

    def test_what_an_item_is_heard_by(self):
        item = record("ui.window.MailFrame.open")
        for what, heard in (("ui.window.MailFrame.open", True), ("ui.window.MailFrame", True), ("ui.window", True),
                            ("ui", True), ("ui.window.*", True), ("ui.window.MailFrame.open.x", False),
                            ("ui.window.Mail", False), ("ui.window.mailframe", False), ("ui.Window", False),
                            ("u", False), ("sm", False), ("*", False), ("ui.window.MailFrame.opened", False)):
            self.assertEqual(V.hear_matches(what, "state", item), heard, what)
        self.assertFalse(V.hear_matches("ui", "bus", item))
        self.assertFalse(V.hear_matches("ui", "state", dict(item, source="bus")))
        for where in ({"path": "ui.window.MailFrame"}, {"topic": "ui.window.MailFrame"}, {"kind": "ui.window.MailFrame"},
                      {"kind": "state.ui.window.MailFrame"}, {"data": {"path": "ui.window.MailFrame", "gone": True}}):
            self.assertTrue(V.hear_matches("ui.window", "state", dict({"source": "state"}, **where)), where)
            self.assertFalse(V.hear_matches("ui.windows", "state", dict({"source": "state"}, **where)), where)
        self.assertFalse(V.hear_matches("ui", "state", {"source": "state", "data": "ui"}))
        self.assertTrue(V.hear_matches("said", "voice", {"source": "voice", "kind": "voice.said"}))   # as it was

    def test_the_hears_an_extension_describes(self):
        out = []
        hears = V.check_hears([{"entry": MAIL}, {"entry": "state:ui.window.*"}, {"entry": "state:ui.window"},
                               {"entry": AUCTION, "when": {"data.to": True}}, {"entry": "bus:mail.*"}], out)
        self.assertEqual(out, [])
        self.assertEqual(hears, [{"entry": MAIL}, {"entry": "state:ui.window"},      # (.* and without: one entry)
                                 {"entry": AUCTION, "when": {"data.to": True}}, {"entry": "bus:mail.*"}])
        out = []
        self.assertIsNone(V.check_hears([{"entry": "state:ui.win-dow"}, {"entry": "game:Combat"}], out))
        self.assertEqual([p["where"] for p in out], ["initialize: hears[0]", "initialize: hears[1]"])
        self.assertIn("is no path of the state tree", out[0]["message"])
        self.assertEqual(out[1]["message"], "entry 'game:Combat' is no hear entry")
        self.assertIn("state:ui.window.MailFrame", V.HEAR_HINT)


class Manifest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(self.tmp.cleanup)
        self.folder = Path(self.tmp.name).resolve() / "watcher"
        self.folder.mkdir()
        (self.folder / "AGENT.md").write_text("# x\n", encoding="utf-8")

    def check(self, **app):
        data = {"id": "watcher", "title": "观察", "run": ["python", "main.py"], "lab": {"state": 1},
                "apps": [dict({"app": "watch", "title": "观察", "prompt": "watch"}, **app)]}
        (self.folder / M.MANIFEST).write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
        return M.check_manifest(self.folder)

    def test_an_apps_hear(self):
        m, problems = self.check(hear=["game:combat", MAIL, "state:ui.window.AuctionHouseFrame.*", "Odd:Entry"])
        self.assertEqual(problems, [])
        self.assertEqual(m["apps"][0]["hear"], ["game:combat", MAIL, AUCTION, "Odd:Entry"])   # the others as written:
        m, problems = self.check(hear=["game:combat", "state:ui.window.Mail Frame"])           # WuxianKit checks those
        self.assertIsNone(m)
        self.assertEqual([(p["level"], p["where"]) for p in problems], [("error", "wuxian-extension.json: apps[0].hear[1]")])
        self.assertIn("'state:ui.window.Mail Frame' is no path of the state tree", problems[0]["message"])
        m, problems = self.check(hear=["state:*"])
        self.assertIn("not *: hear a branch, state:ui", problems[0]["message"])
        m, problems = self.check()                                         # no hear: none kept
        self.assertNotIn("hear", m["apps"][0])

    def test_an_apps_reactions(self):
        m, problems = self.check(reactions=[{"hear": "state:ui.window.MailFrame.*", "call": "watcher.note"},
                                            {"hear": AUCTION, "call": "watcher.note", "when": {"data.to": True}}])
        self.assertEqual(problems, [])
        self.assertEqual([r["hear"] for r in m["apps"][0]["reactions"]], ["state:ui.window.MailFrame", AUCTION])
        m, problems = self.check(reactions=[{"hear": "state:ui..x", "call": "watcher.note"}])
        self.assertIsNone(m)
        self.assertIn("'state:ui..x' is no path of the state tree", problems[0]["message"])
        m, problems = self.check(reactions=[{"hear": "game:Combat", "call": "watcher.note"}])
        self.assertIn("hear is one entry <source>:<what>", problems[0]["message"])   # as it was


class Reactions(unittest.IsolatedAsyncioTestCase):
    async def test_a_reaction_hears_a_path_and_all_under_it(self):
        f = Fake()
        row = await f.r.set({"hear": "state:ui.window.MailFrame.*", "call": "voice.play", "cooldown": 0})
        self.assertEqual(row["hear"], "state:ui.window.MailFrame")
        self.assertEqual(f.hears, [["state:ui.window.MailFrame"]])        # what the game is told: the path as written
        for path, fires in (("ui.window.MailFrame.open", True), ("ui.window.MailFrame", True),
                            ("ui.window.MailFrameX", False), ("ui.window.mailframe.open", False),
                            ("ui.window.AuctionHouseFrame", False)):
            before = len(f.calls)
            await f.r.item(record(path))
            await f.r.drain()
            self.assertEqual(len(f.calls) - before, int(fires), path)
        with self.assertRaises(R.ReactionError) as caught:
            await f.r.set({"hear": "state:ui.window.Mail-Frame", "call": "voice.play"})
        self.assertIn("is no path of the state tree", str(caught.exception))
        with self.assertRaises(R.ReactionError) as caught:
            await f.r.set({"hear": "game:Combat", "call": "voice.play"})
        self.assertIn("hear is one entry <source>:<what>", str(caught.exception))

    async def test_a_listener_gets_the_record(self):
        heard = []
        f = Fake()
        f.r._listeners = lambda: {"watcher": [{"entry": MAIL}, {"entry": "state:sm", "when": {"data.to": "run"}}]}
        f.r._heard_by = lambda eid, entry, item: heard.append((eid, entry, item["data"]["path"]))
        await f.r.refresh()
        self.assertEqual(f.hears, [sorted([MAIL, "state:sm"])])
        for item in (record("ui.window.MailFrame.open"), record("ui.window.MailFrame"), record("sm.act.collect", to="run"),
                     record("sm.act.collect", to="done"), record("ui.window.mailframe.open")):
            await f.r.item(item)
        self.assertEqual(heard, [("watcher", MAIL, "ui.window.MailFrame.open"), ("watcher", "state:sm", "sm.act.collect")])

    def test_what_the_catalog_says(self):
        off = {"game": {"values": ["combat"], "kinds": None}}
        why = R.entry_refused(MAIL, off)
        self.assertIn("the game has no source state now: it is the lab module state's (a preview)", why)
        self.assertIn("only the player switches on", why)
        for source in ({"values": None, "kinds": None}, {"values": ["ui", "sm"], "kinds": None},
                       {"values": ["ui"], "kinds": {"change": "ui"}}, ["ui"]):
            self.assertIsNone(R.entry_refused(MAIL, dict(off, state=source)), source)   # a path: no list says which
        self.assertIsNone(R.entry_refused(MAIL, None))
        self.assertIn("is no path of the state tree", R.entry_refused("state:*", dict(off, state=["ui"])))


class Merging(unittest.TestCase):
    """plan_hears over one app's limit: the state tree's paths by whole segments, their case kept"""

    def test_within_the_limit_as_they_are(self):
        self.assertEqual(R.plan_hears([MAIL, AUCTION, "state:ui.window.*", "game:quest", "state:ui.window"]),
                         [["game:quest", "state:ui.window", AUCTION, MAIL]])

    def test_merged_by_whole_segments(self):
        fill = [f"bus:t{n:02}" for n in range(14)]
        shares = R.plan_hears(fill + [MAIL, AUCTION, "state:ui.window.MailFrame.take"])
        state = sorted(e for s in shares for e in s if e.startswith("state:"))
        self.assertEqual(state, ["state:ui.window"])                      # the longest path they share
        shares = R.plan_hears(fill + ["state:ui.window.MailFrame.open", "state:ui.window.MailFrameX.open",
                                      "state:ui.window.Mailbox"])
        self.assertEqual(sorted(e for s in shares for e in s if e.startswith("state:")), ["state:ui.window"])
        shares = R.plan_hears(fill + ["state:ui.window.MailFrame", "state:ui.Window.MailFrame", "state:sm.act.collect",
                                      "state:sm.act.collect.step", "state:watcher.count"])
        self.assertEqual(sorted(e for s in shares for e in s if e.startswith("state:")),
                         ["state:sm.act.collect", "state:ui", "state:watcher.count"])   # window and Window: only ui
        for share in shares:
            for entry in share:
                self.assertIsNotNone(V.hear_split(entry), entry)          # never state:*, never a .*

    def test_many_branches_are_shared_out_not_made_all(self):
        union = [f"state:x{n:02}.Frame" for n in range(20)] + [f"state:x{n:02}.Other" for n in range(20)]
        shares = R.plan_hears(union)
        self.assertEqual(sorted(e for s in shares for e in s), sorted(f"state:x{n:02}" for n in range(20)))
        self.assertEqual(sorted(len(s) for s in shares), [4, 16])
        for item in (record("x03.Frame.open"), record("x19.Other")):      # what was merged still hears its own
            self.assertTrue(any(V.hear_matches(e.split(":", 1)[1], "state", item) for s in shares for e in s))

    def test_the_other_sources_merge_as_they_did(self):
        union = [f"bus:t{n:02}" for n in range(10)] + [f"vx:w{n:02}" for n in range(17)] + [MAIL]
        shares = R.plan_hears(union)
        self.assertIn(["vx:*"], [[e for e in s if e.startswith("vx:")] for s in shares])
        self.assertEqual([e for s in shares for e in s if e.startswith("state:")], [MAIL])


if __name__ == "__main__":
    unittest.main()
