"""wuxiankit.lab's conditions (sdk/python/wuxiankit_lab.py: Cond) and the values they judge: every leaf (eq, ne, has,
among, match, gt, lt, near / within, changed, note) and all / any / none against tables of trees, the ways a condition
may be written, what is refused and what the message says, and same / matches / pick; and how the module is reached:
wuxiankit.lab is the file next to wuxiankit.py, loaded when first asked for."""
import sys
import unittest
from pathlib import Path

from tests.sdk.test_sdk import load_sdk

wk = load_sdk()
lab = wk.lab

TREE = {
    "ui": {"popup": "confirm", "soft": False, "count": 3, "ratio": 1.5, "empty": {}, "list": ["a", "b", "c"],
           "window": {"MailFrame": {"open": True, "tab": 2,
                                    "state": {"take": {"phase": "done", "got": 3, "items": [{"id": 7}, {"id": 9}]}}}}},
    "sm": {"mail": {"collect": {"run": 3, "phase": "running", "state": "taking.side", "beat": 17,
                             "end": {"reason": "timeout", "detail": "full at 3"},
                             "pub": {"keys": {"F": True}, "pulse": {"n": 4, "key": "H", "ms": 120}}}}},
    "player": {"facing": 1.6, "casting": False},
}

LEAVES = [
    # eq: equal as the game's values are
    ({"path": "ui.popup", "eq": "confirm"}, True),
    ({"path": "ui.popup", "eq": "other"}, False),
    ({"path": "ui.count", "eq": 3}, True),
    ({"path": "ui.count", "eq": 3.0}, True),
    ({"path": "ui.count", "eq": True}, False),                       # true is no number
    ({"path": "ui.soft", "eq": False}, True),                        # false is a value
    ({"path": "ui.soft", "eq": 0}, False),
    ({"path": "ui.nothing", "eq": False}, False),                    # no value is not false
    ({"path": "ui.nothing", "eq": None}, False),
    ({"path": "sm.mail.collect.pub.keys", "eq": {"F": True}}, True),  # tables deep
    ({"path": "sm.mail.collect.pub.keys", "eq": {"F": 1}}, False),
    ({"path": "sm.mail.collect.pub.keys", "eq": {"F": True, "H": True}}, False),
    ({"path": "ui.list", "eq": ["a", "b", "c"]}, True),
    ({"path": "ui.list", "eq": ["a", "b"]}, False),
    ({"path": "ui.empty", "eq": {}}, True),
    ({"path": "ui.empty", "eq": []}, True),                          # an empty table, however JSON wrote it
    # into a cell whose value is a table, into a list (1 the first)
    ({"path": "sm.mail.collect.end.reason", "eq": "timeout"}, True),
    ({"path": "ui.window.MailFrame.state.take.items.2.id", "eq": 9}, True),
    ({"path": "ui.list.1", "eq": "a"}, True),
    ({"path": "ui.list.4", "has": True}, False),
    ({"path": "ui.list.0", "has": True}, False),
    # ne: no value is not equal to anything
    ({"path": "ui.popup", "ne": "confirm"}, False),
    ({"path": "ui.popup", "ne": "other"}, True),
    ({"path": "ui.window.BankFrame.open", "ne": True}, True),        # closed: there is no such cell
    ({"path": "ui.window.MailFrame.open", "ne": True}, False),
    # has
    ({"path": "ui.popup", "has": True}, True),
    ({"path": "ui.popup", "has": False}, False),
    ({"path": "ui.soft", "has": True}, True),
    ({"path": "ui.menu", "has": True}, False),
    ({"path": "ui.menu", "has": False}, True),
    ({"path": "ui.window", "has": True}, True),                      # a branch is there while a cell is under it
    # among
    ({"path": "sm.mail.collect.phase", "among": ["done", "failed"]}, False),
    ({"path": "sm.mail.collect.phase", "among": ["running", "paused"]}, True),
    ({"path": "ui.count", "among": [1, 2, 3]}, True),
    ({"path": "ui.nothing", "among": [None, False]}, False),
    # match: only the fields given; a list by its first items
    ({"path": "ui.window.MailFrame.state.take", "match": {"phase": "done"}}, True),
    ({"path": "ui.window.MailFrame.state.take", "match": {"phase": "done", "got": 3}}, True),
    ({"path": "ui.window.MailFrame.state.take", "match": {"phase": "busy"}}, False),
    ({"path": "ui.window.MailFrame.state.take", "match": {"left": 0}}, False),         # a field it has not
    ({"path": "ui.window.MailFrame.state.take", "match": {"items": [{"id": 7}]}}, True),
    ({"path": "ui.window.MailFrame.state.take", "match": {"items": [{"id": 9}]}}, False),
    ({"path": "ui.window.MailFrame.state.take", "match": {"items": [{}, {"id": 9}, {}]}}, False),   # longer than it
    ({"path": "ui.window.MailFrame.state", "match": {"take": {"got": 3}}}, True),      # tables inside the same way
    ({"path": "ui.list", "match": ["a", "b"]}, True),
    ({"path": "ui.list", "match": ["b"]}, False),
    ({"path": "ui.popup", "match": "confirm"}, True),                # no table: equal
    ({"path": "ui.popup", "match": {"type": "confirm"}}, False),
    ({"path": "ui.empty", "match": {}}, True),
    ({"path": "ui.popup", "match": {}}, False),                      # {} asks for a table
    ({"path": "ui.nothing", "match": {}}, False),
    # gt, lt: numbers only
    ({"path": "ui.count", "gt": 2}, True),
    ({"path": "ui.count", "gt": 3}, False),
    ({"path": "ui.count", "lt": 3.5}, True),
    ({"path": "ui.ratio", "lt": 1.5}, False),
    ({"path": "ui.popup", "gt": 0}, False),
    ({"path": "ui.window.MailFrame.open", "gt": 0}, False),          # true is no number
    ({"path": "ui.nothing", "lt": 5}, False),
    # near, within
    ({"path": "player.facing", "near": 1.57, "within": 0.05}, True),
    ({"path": "player.facing", "near": 1.5, "within": 0.05}, False),
    ({"path": "player.facing", "near": 1.6, "within": 0}, True),
    ({"path": "ui.popup", "near": 1, "within": 9}, False),
    # a wait's leaves hold nothing without a wait
    ({"path": "ui.popup", "changed": True}, False),
    ({"path": "ui.message", "note": True}, False),
]

JOINED = [
    ({"all": [{"path": "ui.popup", "eq": "confirm"}, {"path": "ui.count", "gt": 2}]}, True),
    ({"all": [{"path": "ui.popup", "eq": "confirm"}, {"path": "ui.count", "gt": 3}]}, False),
    ({"any": [{"path": "ui.popup", "eq": "x"}, {"path": "ui.count", "gt": 2}]}, True),
    ({"any": [{"path": "ui.popup", "eq": "x"}, {"path": "ui.count", "gt": 3}]}, False),
    ({"none": [{"path": "ui.popup", "eq": "x"}, {"path": "ui.count", "gt": 3}]}, True),
    ({"none": [{"path": "ui.popup", "eq": "x"}, {"path": "ui.count", "gt": 2}]}, False),
    ({"none": [{"path": "ui.window.MailFrame.open", "eq": True}]}, False),              # none of one: not
    ({"all": [{"any": [{"path": "sm.mail.collect.phase", "among": ["done", "failed"]},
                       {"path": "sm.mail.collect.beat", "gt": 10}]},
              {"none": [{"path": "player.casting", "eq": True}]}]}, True),
    # the design's example, as it is written here
    ({"all": [{"path": "ui.window.MailFrame.open", "eq": True},
              {"path": "ui.window.MailFrame.state.take", "match": {"phase": "done"}},
              {"path": "sm.mail.collect.phase", "among": ["running", "paused"]},
              {"path": "player.facing", "near": 1.57, "within": 0.05}]}, True),
]

WRITTEN = [                                                           # the same leaf, each way it may be written
    {"path": "ui.popup", "eq": "confirm"},
    ("ui.popup", {"eq": "confirm"}),
    ["ui.popup", {"eq": "confirm"}],
    {"1": "ui.popup", "eq": "confirm"},                              # a Lua table {"ui.popup", eq = ...} as JSON
    {1: "ui.popup", "eq": "confirm"},
]

REFUSED = [
    (None, "no condition"),
    ("ui.popup", "no condition"),
    ({}, "names its path"),
    ({"eq": 1}, "names its path"),
    ({"path": "ui.popup"}, "one judgement"),
    ({"path": "ui.popup", "eq": 1, "ne": 2}, "one judgement"),
    ({"path": "ui.popup", "is": 1}, "one judgement"),
    ({"path": "ui.popup", "in": [1]}, "among"),                      # the old name: the message lists the judgements
    ({"path": "ui..popup", "eq": 1}, "a path is names"),
    ({"path": "ui.pop up", "eq": 1}, "a path is names"),
    ({"path": "", "eq": 1}, "a path is names"),
    ({"path": 7, "eq": 1}, "a path is names"),
    ({"path": "ui.popup", "has": 1}, "has is true"),
    ({"path": "ui.popup", "changed": False}, "changed is true"),
    ({"path": "ui.popup", "note": "error"}, "note is true"),
    ({"path": "ui.popup", "among": "confirm"}, "among is a list"),
    ({"path": "ui.popup", "among": []}, "among is a list"),
    ({"path": "ui.count", "gt": "3"}, "gt is a number"),
    ({"path": "ui.count", "lt": True}, "lt is a number"),
    ({"path": "player.facing", "near": 1.57}, "near comes with within"),
    ({"path": "player.facing", "near": 1.57, "within": -1}, "near comes with within"),
    ({"path": "player.facing", "eq": 1.57, "within": 0.05}, "within belongs to near"),
    ({"all": []}, "list of one condition or more"),
    ({"all": {"path": "ui.popup", "eq": 1}}, "list of one condition or more"),
    ({"all": [{"path": "ui.popup", "eq": 1}], "any": [{"path": "ui.popup", "eq": 2}]}, "stands alone"),
    ({"all": [{"path": "ui.popup", "eq": 1}], "path": "ui.popup"}, "stands alone"),
    ([{"path": "ui.popup", "eq": 1}, {"path": "ui.count", "eq": 3}], '{"all": [...]}'),
    ({"all": [{"path": "ui.popup", "eq": 1}, {"any": [{"path": "ui.count"}]}]}, "all[1].any[0]"),   # where it is
    ({"not": [{"path": "ui.popup", "eq": 1}]}, "names its path"),
]


class Leaves(unittest.TestCase):
    def test_each_judgement(self):
        for spec, want in LEAVES:
            with self.subTest(spec=spec):
                self.assertIs(lab.Cond(spec).holds(TREE), want)

    def test_joined(self):
        for spec, want in JOINED:
            with self.subTest(spec=spec):
                self.assertIs(lab.Cond(spec).holds(TREE), want)

    def test_the_ways_to_write_a_leaf(self):
        for spec in WRITTEN:
            with self.subTest(spec=spec):
                cond = lab.Cond(spec)
                self.assertTrue(cond.holds(TREE))
                self.assertEqual(cond.paths, ("ui.popup",))
        cond = lab.Cond(WRITTEN[0])
        self.assertIs(lab.Cond.of(cond), cond)                       # a condition made already is taken as it is
        self.assertTrue(lab.Cond({"all": [cond, ("ui.count", {"gt": 1})]}).holds(TREE))
        self.assertTrue(cond.holds(lambda path: "confirm" if path == "ui.popup" else lab.MISSING))    # any reader

    def test_what_is_refused_says_why(self):
        for spec, words in REFUSED:
            with self.subTest(spec=spec):
                with self.assertRaises(ValueError) as cm:
                    lab.Cond(spec)
                self.assertIn(words, str(cm.exception))

    def test_paths_and_touches(self):
        cond = lab.Cond({"all": [{"path": "sm.mail.collect.phase", "eq": "done"},
                                 {"any": [{"path": "sm.mail.collect.end.reason", "eq": "done"},
                                          {"path": "sm.mail.collect.phase", "eq": "failed"}]}]})
        self.assertEqual(cond.paths, ("sm.mail.collect.phase", "sm.mail.collect.end.reason"))  # each once, in order
        self.assertFalse(cond.latching)
        for path, want in (("sm.mail.collect.phase", True), ("sm.mail.collect.end", True),  # the cell a field is in
                           ("sm.mail.collect.end.reason.x", True), ("sm.mail.collect", True),
                           ("sm.mail.collect.state", False), ("sm.mail.driver.phase", False), ("ui.popup", False)):
            self.assertIs(cond.touches(path), want, path)


class Latches(unittest.TestCase):
    """changed and note hold once a record came since the wait began"""

    def test_changed(self):
        cond = lab.Cond({"path": "sm.mail.collect.pub.keys", "changed": True})
        self.assertTrue(cond.latching)
        latches = cond.begin()
        self.assertFalse(cond.holds(TREE, latches))
        cond.saw(latches, {"seq": 1, "path": "sm.mail.collect.phase", "to": "paused"})       # another cell
        cond.saw(latches, {"seq": 2, "path": "sm.mail.collect.pub.keys", "note": {"x": 1}})  # a note is no write
        self.assertFalse(cond.holds(TREE, latches))
        cond.saw(latches, {"seq": 3, "path": "sm.mail.collect.pub.keys", "to": {}})
        self.assertTrue(cond.holds(TREE, latches))
        self.assertFalse(cond.holds(TREE, cond.begin()))             # another wait has not seen it
        gone = cond.begin()
        cond.saw(gone, {"seq": 4, "path": "sm.mail.collect.pub.keys", "gone": True})
        self.assertTrue(cond.holds(TREE, gone))                      # gone is a change too

    def test_changed_above_and_inside_a_cell(self):
        branch = lab.Cond({"path": "sm.mail.collect.pub", "changed": True})
        latches = branch.begin()
        branch.saw(latches, {"seq": 1, "path": "sm.mail.collect.pub.pulse", "to": {"n": 5}})  # a cell below it
        self.assertTrue(branch.holds(TREE, latches))
        field = lab.Cond({"path": "sm.mail.collect.end.reason", "changed": True})
        latches = field.begin()
        field.saw(latches, {"seq": 2, "path": "sm.mail.collect.end", "to": {"reason": "timeout", "detail": "other"}},
                  before={"reason": "timeout", "detail": "full"}, after={"reason": "timeout", "detail": "other"})
        self.assertFalse(field.holds(TREE, latches))                 # the cell was written, this field is the same
        field.saw(latches, {"seq": 3, "path": "sm.mail.collect.end", "to": {"reason": "done"}},
                  before={"reason": "timeout"}, after={"reason": "done"})
        self.assertTrue(field.holds(TREE, latches))

    def test_note(self):
        any_note = lab.Cond({"path": "ui.message", "note": True})
        red = lab.Cond({"path": "ui.message", "note": {"level": "error"}})
        a, r = any_note.begin(), red.begin()
        for cond, latches in ((any_note, a), (red, r)):
            cond.saw(latches, {"seq": 1, "path": "ui.message", "to": "x"})                   # a write is no note
            cond.saw(latches, {"seq": 2, "path": "ui.message.sub", "note": {"level": "error"}})   # another cell
        self.assertFalse(any_note.holds(TREE, a) or red.holds(TREE, r))
        for cond, latches in ((any_note, a), (red, r)):
            cond.saw(latches, {"seq": 3, "path": "ui.message", "note": {"level": "info", "text": "hi"}})
        self.assertTrue(any_note.holds(TREE, a))
        self.assertFalse(red.holds(TREE, r))
        red.saw(r, {"seq": 4, "path": "ui.message", "note": {"level": "error", "text": "no"}})
        self.assertTrue(red.holds(TREE, r))

    def test_latched_leaves_join_like_the_others(self):
        cond = lab.Cond({"all": [{"path": "ui.popup", "changed": True}, {"path": "ui.count", "gt": 2}]})
        latches = cond.begin()
        self.assertFalse(cond.holds(TREE, latches))
        cond.saw(latches, {"seq": 1, "path": "ui.popup", "to": "confirm"})
        self.assertTrue(cond.holds(TREE, latches))
        none = lab.Cond({"none": [{"path": "ui.popup", "changed": True}]})
        latches = none.begin()
        self.assertTrue(none.holds(TREE, latches))
        none.saw(latches, {"seq": 2, "path": "ui.popup", "to": "x"})
        self.assertFalse(none.holds(TREE, latches))


class Values(unittest.TestCase):
    def test_same(self):
        for a, b, want in ((1, 1, True), (1, 1.0, True), (1, True, False), (0, False, False), (True, True, True),
                           ("a", "a", True), ("1", 1, False), ({}, [], True), ([], {}, True), ({}, {"a": 1}, False),
                           ({"a": {"b": [1, 2]}}, {"a": {"b": [1, 2]}}, True), ({"a": True}, {"a": 1}, False),
                           ([1, 2], [1, 2, 3], False), ([1, [True]], [1, [1]], False), ({"a": 1}, [1], False),
                           (lab.MISSING, lab.MISSING, True), (lab.MISSING, None, False), (None, None, True)):
            self.assertIs(lab.same(a, b), want, (a, b))

    def test_matches(self):
        value = {"phase": "done", "items": [{"id": 7, "n": 2}, {"id": 9}], "flags": {"a": True}}
        for want, ok in (({"phase": "done"}, True), ({"flags": {"a": True}}, True), ({"flags": {"a": 1}}, False),
                         ({"items": [{"id": 7}]}, True), ({"items": [{"n": 2}, {"id": 9}]}, True),
                         ({"items": [{"id": 9}]}, False), ({"items": {"id": 7}}, False), ({"gone": None}, False),
                         ({}, True), ([], True)):
            self.assertIs(lab.matches(value, want), ok, want)

    def test_pick(self):
        value = {"a": {"b": [10, {"c": 3}]}, "1": "one"}
        for parts, want in ((("a", "b", "1"), 10), (("a", "b", "2", "c"), 3), (("a", "b", "3"), lab.MISSING),
                            (("a", "x"), lab.MISSING), (("1",), "one"), ((), value),
                            (("a", "b", "1", "x"), lab.MISSING)):
            self.assertEqual(lab.pick(value, parts), want, parts)
        self.assertFalse(lab.MISSING)                                # (no value is falsy, and it says what it is)
        self.assertEqual(repr(lab.MISSING), "MISSING")


class Reached(unittest.TestCase):
    def test_wuxiankit_lab_is_the_file_next_to_it(self):
        self.assertIs(wk.lab, sys.modules["wuxiankit_lab"])
        self.assertIs(wk.lab, wk.lab)
        self.assertEqual(wk.lab.__file__.replace("\\", "/").rsplit("/", 1)[0],
                         wk.__file__.replace("\\", "/").rsplit("/", 1)[0])
        self.assertIs(sys.modules["wuxiankit.lab"], wk.lab)          # `import wuxiankit.lab` finds it from then on
        with self.assertRaises(AttributeError):
            wk.no_such_name

    def test_what_it_gives(self):
        for name in lab.__all__:
            self.assertTrue(hasattr(lab, name), name)
        scope = {}
        exec("from wuxiankit_lab import *", scope)                                  # (it is in sys.modules by now)
        self.assertIs(scope["Mirror"], lab.Mirror)

    def test_the_design_names(self):
        self.assertIs(lab.state.Mirror, lab.Mirror)
        self.assertIs(lab.sm.Machine, lab.Machine)
        self.assertIs(lab.sm.Executor, lab.Executor)
        self.assertEqual(lab.PREFIX, "lab")                          # the preview's names, in one place
        self.assertEqual(lab.cap("state.get"), "lab.state.get")
        self.assertEqual(lab.REASONS, ("done", "blocked", "lost", "manual", "preempted", "halted", "timeout",
                                       "cancelled", "declined", "expired", "replaced", "reload", "error"))
        self.assertEqual(lab.PHASES, ("waiting", "running", "paused", "done", "failed", "cancelled"))

    def test_it_needs_nothing_but_the_standard_library(self):
        source = Path(lab.__file__).read_text(encoding="utf-8")
        self.assertNotIn("import wuxiankit\n", source)               # alone: FakeGame and Mirror need no workshop
        self.assertNotIn("from wuxiankit ", source.split('"""', 2)[2])


if __name__ == "__main__":
    unittest.main()
