"""What a local extension hears while its process runs (the SDK's @ext.on): the entries and when checked as the
workshop checks a reaction's (ValueError at once), initialize's hears (each entry and when once, none: no field), the
notification heard {entry, item} handed to each function that hears the item (its entries and its when), one item at a
time for a function and in order, functions side by side, what one raises in the log and the next item all the same,
the items still waiting dropped at shutdown; and ExtensionTest.hear, which makes the item from the entry and runs the
functions in the test's thread."""
import contextlib
import io
import tempfile
import threading
import time
import unittest
from pathlib import Path

from tests.sdk.test_sdk import load_sdk

wk = load_sdk()


def until(fn, seconds=10.0):
    deadline = time.time() + seconds
    while time.time() < deadline:
        if fn():
            return True
        time.sleep(0.01)
    return bool(fn())


def bus(topic, **data):
    return {"source": "bus", "topic": topic, "data": data, "time": 1}


class Base(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.ext = wk.Extension("pd", folder=Path(tmp.name))


class Declaring(Base):
    def test_entries_and_when_checked(self):
        for bad in ("bus", "bus:", "Bus:x", "bus:Path.x", "bus:a b", ":x", "bus:path.*.x", 3, None,
                    "bus:kit.app", "bus:app.x", "bus:kit", "bus:*", "bus:1x"):           # the bus's own rules
            with self.assertRaises(ValueError, msg=repr(bad)):
                self.ext.on(bad)
        with self.assertRaises(ValueError) as cm:
            self.ext.on()
        self.assertIn("bus:path.arrived", str(cm.exception))
        for when in ("x", {"a b": 1}, {"data.x": {"y": 1}}, {"data.x": []}, {f"k{i}": 1 for i in range(9)}):
            with self.assertRaises(ValueError, msg=repr(when)):
                self.ext.on("bus:path.arrived", when=when)
        with self.assertRaises(TypeError):
            self.ext.on("bus:path.arrived")(None)
        self.assertEqual(self.ext._ons, [])                       # nothing refused was kept

    def test_the_description(self):
        self.assertNotIn("hears", self.ext.describe())            # none: no field (an older workshop sees nothing new)
        self.ext.on("bus:path.arrived", "bus:path.*")(lambda item: None)
        self.ext.on("bus:path.arrived")(lambda item: None)       # the same entry again: once
        self.ext.on("game:combat.start", when={"data.unit.classification": ["elite", "rareelite"]})(lambda i: None)
        self.ext.on("game:combat.start")(lambda item: None)       # another when: another hear
        self.assertEqual(self.ext.describe()["hears"], [
            {"entry": "bus:path.arrived"}, {"entry": "bus:path.*"},
            {"entry": "game:combat.start", "when": {"data.unit.classification": ["elite", "rareelite"]}},
            {"entry": "game:combat.start"}])
        desc, problems = wk.check_description("pd", self.ext.describe())
        self.assertEqual(problems, [])
        self.assertEqual(desc["hears"], self.ext.describe()["hears"])

    def test_at_most_16(self):
        for n in range(wk.HEARS_MOST):
            self.ext.on(f"bus:t{n}")(lambda item: None)
        self.ext.on("bus:t0")(lambda item: None)                  # one that is there: still 16
        with self.assertRaises(ValueError) as cm:
            self.ext.on("bus:t99")
        self.assertIn("wider", str(cm.exception))


class OlderWorkshop(Base):
    """a workshop older than HEARS_WORKSHOP that initializes an extension that hears: one line in its log"""

    def said(self, workshop, hears=True):
        if hears:
            self.ext.on("bus:path.arrived")(lambda item: None)
        t = wk.ExtensionTest(self.ext)
        self.addCleanup(t.close)
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            ans = t.send("initialize", {"protocol": {"min": wk.PROTOCOL, "max": wk.PROTOCOL}, "workshop": workshop,
                                        "id": "pd", "options": {}})
        self.assertIn("result", ans)
        return err.getvalue()

    def test_the_version(self):
        self.assertEqual(wk.__version__, "0.10.0")
        self.assertEqual([wk.hears_in(v) for v in ("0.10.3", "0.10.4", "0.11.0", "1.0.0", "0.10.4-dev.1", "test",
                                                   None, 10)], [False, True, True, True, True, None, None, None])

    def test_older_one_is_told(self):
        said = self.said("0.10.3")
        self.assertIn("does not know @ext.on", said)
        self.assertIn("0.10.4 or later", said)

    def test_otherwise_nothing(self):
        for workshop, hears in (("0.10.4", True), ("test", True), (None, True), ("0.10.3", False)):
            with self.subTest(workshop=workshop, hears=hears):
                self.ext = wk.Extension("pd", folder=self.ext.folder)
                self.assertEqual(self.said(workshop, hears), "")


class Hearing(Base):
    """the notification as the workshop sends it, through the lines of ExtensionTest"""

    def setUp(self):
        super().setUp()
        self.got, self.lock = [], threading.Lock()
        self.t = wk.ExtensionTest(self.ext)
        self.addCleanup(self.t.close)

    def keep(self, name):
        def fn(item):
            with self.lock:
                self.got.append((name, item["topic"], item["data"].get("n")))
        return fn

    def heard(self, item, entry="bus:path.arrived"):
        self.t.notify("heard", {"entry": entry, "item": item})

    def test_each_function_that_hears_it(self):
        self.ext.on("bus:path.arrived")(self.keep("arrived"))
        self.ext.on("bus:path.*")(self.keep("any"))
        self.ext.on("bus:path.arrived", when={"data.n": [2, 3]})(self.keep("late"))
        self.ext.on("game:combat")(self.keep("combat"))
        self.t.initialize()
        for n in range(1, 4):
            self.heard(bus("path.arrived", n=n))
        self.heard(bus("path.stuck", n=9), "bus:path.*")
        self.heard(bus("other", n=0))                             # none hears it
        self.t.settle()
        by = {name: [n for who, _, n in self.got if who == name] for name in ("arrived", "any", "late", "combat")}
        self.assertEqual(by, {"arrived": [1, 2, 3], "any": [1, 2, 3, 9], "late": [2, 3], "combat": []})

    def test_one_at_a_time_in_order_side_by_side(self):
        """a function gets the next item once it returned; another function does not wait for it"""
        gate, seen = threading.Event(), []
        self.ext.on("bus:slow")(lambda item: (gate.wait(5), seen.append(("slow", item["data"]["n"]))))
        self.ext.on("bus:fast")(lambda item: seen.append(("fast", item["data"]["n"])))
        self.t.initialize()
        for n in range(3):
            self.heard(bus("slow", n=n), "bus:slow")
        self.heard(bus("fast", n=7), "bus:fast")
        self.assertTrue(until(lambda: ("fast", 7) in seen))       # the slow one holds only itself
        self.assertEqual(seen, [("fast", 7)])
        gate.set()
        self.t.settle()
        self.assertEqual(seen, [("fast", 7), ("slow", 0), ("slow", 1), ("slow", 2)])

    def test_what_it_raises_goes_to_the_log(self):
        def fn(item):
            if item["data"]["n"] == 1:
                raise RuntimeError("bad item")
            self.got.append(item["data"]["n"])
        self.ext.on("bus:path.arrived")(fn)
        self.t.initialize()
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            for n in range(3):
                self.heard(bus("path.arrived", n=n))
            self.heard("junk")
            self.t.settle()
        self.assertEqual(self.got, [0, 2])
        self.assertIn("RuntimeError: bad item", err.getvalue())
        self.assertIn("'path.arrived' failed", err.getvalue())
        self.assertIn("without an item: dropped", err.getvalue())
        self.assertEqual(self.t.ping(), {})                       # a notification is never answered

    def test_shutdown_drops_what_waits(self):
        gate, seen = threading.Event(), []
        self.ext.on("bus:slow")(lambda item: (gate.wait(5), seen.append(item["data"]["n"])))
        self.t.initialize()
        for n in range(3):
            self.heard(bus("slow", n=n), "bus:slow")
        self.assertTrue(until(lambda: self.ext._jobs == 3))
        self.t.send("shutdown")
        self.assertTrue(until(lambda: self.ext._jobs == 1))       # the two waiting dropped, the one in fn goes on
        gate.set()
        self.assertTrue(self.ext._settle(5))
        self.assertEqual(seen, [0])


class TestHear(Base):
    """ExtensionTest.hear: the item made from the entry, the functions run in the test's thread"""

    def setUp(self):
        super().setUp()
        self.t = wk.ExtensionTest(self.ext)
        self.addCleanup(self.t.close)

    def test_the_items_it_makes(self):
        got = []
        for entry in ("game:combat.start", "game:combat", "bus:path.arrived", "chat:guild", "route:step",
                      "voice:said"):
            self.ext.on(entry)(lambda item, entry=entry: got.append((entry, item)) or entry)
        self.assertEqual(self.t.hear("game:combat.start", {"unit": "x"}), ["game:combat.start", "game:combat"])
        self.assertEqual(self.t.hear("bus:path.arrived"), ["bus:path.arrived"])
        self.assertEqual(self.t.hear("chat:guild", {"text": "hi"}), ["chat:guild"])
        self.assertEqual(self.t.hear("route:step"), ["route:step"])
        self.assertEqual(self.t.hear("voice:said"), ["voice:said"])
        items = {e: dict(i, time=0) for e, i in got}
        self.assertEqual(items["game:combat.start"], {"source": "game", "topic": "combat", "kind": "combat.start",
                                                      "data": {"unit": "x"}, "time": 0})
        self.assertEqual(items["bus:path.arrived"], {"source": "bus", "topic": "path.arrived", "data": {}, "time": 0})
        self.assertEqual(items["chat:guild"], {"source": "chat", "channel": "guild", "data": {"text": "hi"}, "time": 0})
        self.assertEqual(items["route:step"], {"source": "route", "kind": "route.step", "data": {}, "time": 0})
        self.assertEqual(items["voice:said"], {"source": "voice", "kind": "voice.said", "data": {}, "time": 0})
        self.assertIsNotNone(self.t.described)                    # initialize ran first
        self.assertIn({"entry": "route:step"}, self.t.described["hears"])

    def test_the_state_tree_by_a_path(self):
        """state:<path>: the path as the tree writes it (capitals too), heard with all under it; the rule is the
        workshop's own (the shared block), so what the SDK takes the workshop takes"""
        got = []
        self.ext.on("state:ui.window.MailFrame.open", "state:ui.window.AuctionHouseFrame.*")(
            lambda item: got.append(item) or "frames")
        self.ext.on("state:ui.window")(lambda item: "window")
        self.ext.on("state:ui.Window")(lambda item: "other case")
        self.assertEqual(self.ext.describe()["hears"], [{"entry": "state:ui.window.MailFrame.open"},
                                                        {"entry": "state:ui.window.AuctionHouseFrame"},
                                                        {"entry": "state:ui.window"}, {"entry": "state:ui.Window"}])
        self.assertEqual(wk.check_description("pd", self.ext.describe())[1], [])
        self.assertEqual(self.t.hear("state:ui.window.MailFrame.open", {"seq": 7, "to": True}), ["frames", "window"])
        self.assertEqual({k: got[0][k] for k in ("source", "path", "seq", "to")},     # a record of that cell, flat as
                         {"source": "state", "path": "ui.window.MailFrame.open", "seq": 7, "to": True})   # the game's
        self.assertNotIn("data", got[0])
        record = {"source": "state", "seq": 8, "path": "ui.window.AuctionHouseFrame.state.results", "to": 3,
                  "epoch": 1, "prev": 7}                                    # WuxianKit's item: the path at its top
        self.assertEqual(self.t.hear("state:ui.window.AuctionHouseFrame", item=record), ["frames", "window"])
        self.assertEqual(self.t.hear("state:ui.window", item=dict(record, path="ui.window.BankFrame.open")),
                         ["window"])
        inside = {"source": "state", "kind": "state.change", "data": {"path": "ui.window.BankFrame", "to": 3}}
        self.assertEqual(self.t.hear("state:ui.window", item=inside), ["window"])    # (a path in its data: heard too)
        for bad in ("state:*", "state:ui..x", "state:ui.Mail-Frame", "state:a.b.c.d.e.f.g.h.i", "state:" + "a" * 121):
            with self.assertRaises(ValueError, msg=bad) as cm:
                self.ext.on(bad)
            self.assertIn("is no path of the state tree", str(cm.exception))
        with self.assertRaises(ValueError):
            self.ext.on("game:Combat")                            # the other sources: lowercase, as before
        self.assertEqual((wk.hear_split("state:ui.window.MailFrame.*"), wk.STATE_PATH.pattern),
                         (("state", "ui.window.MailFrame"), r"^[A-Za-z0-9_]+(\.[A-Za-z0-9_]+){0,7}\Z"))

    def test_item_given_when_and_errors(self):
        self.ext.on("bus:path.*", when={"data.ok": True})(lambda item: item["topic"])
        self.assertEqual(self.t.hear("bus:path.*", item=bus("path.stuck", ok=True)), ["path.stuck"])
        self.assertEqual(self.t.hear("bus:path.arrived", {"ok": False}), [])       # its when does not hold
        self.assertEqual(self.t.hear("bus:path.arrived", {"ok": 1}), [])           # 1 is no true
        with self.assertRaises(ValueError):
            self.t.hear("bus:path.*")                             # a pattern: the item is needed
        with self.assertRaises(ValueError):
            self.t.hear("nonsense")
        with self.assertRaises(AssertionError):
            self.t.hear("bus:path.*", item=bus("other"))          # the entry does not hear the item given
        with self.assertRaises(AssertionError) as cm:
            self.t.hear("bus:else")                               # no function hears it at all
        self.assertIn("bus:path.*", str(cm.exception))

    def test_what_it_raises_comes_out(self):
        def fn(item):
            raise KeyError("zone")
        self.ext.on("bus:path.arrived")(fn)
        with self.assertRaises(KeyError):
            self.t.hear("bus:path.arrived")

    def test_what_it_emits_is_there(self):
        said = self.ext.source("said", title="说")
        self.ext.on("bus:path.arrived")(lambda item: said.emit({"n": item["data"]["n"]}))
        self.t.hear("bus:path.arrived", {"n": 4})
        self.assertEqual(self.t.events, [{"source": "said", "data": {"n": 4}}])


if __name__ == "__main__":
    unittest.main()
