"""wuxiankit.lab's trees (sdk/python/wuxiankit_lab.py): a Tree's writes and records, those who listen (on, when, wait:
a write is in the tree before they hear of it, they hear in order), and the Mirror of the game's tree: fed by hand and
from FakeGame, the first read (watch, get, changes), records that came before, out of order, of other prefixes; jumps
that may be gaps (one check, not one per record), gaps for sure (prev), more, lost, the game reloading (another epoch,
however the mirror learns of it: every machine ends with the reason reload), the game being away; the bus event
kit.state and a Client's long-poll; and an extension that follows with @ext.on("state:<prefix>") under ExtensionTest.
The clock is fake: nothing sleeps."""
import contextlib
import io
import re
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

from tests.sdk.test_sdk import load_sdk

wk = load_sdk()
lab = wk.lab
COLLECT = "sm.mail.collect"
GUIDE = Path(__file__).resolve().parents[2] / "src" / "wuxianworkshop" / "data" / "local-extension.md"


def until(fn, seconds=10.0):
    deadline = time.time() + seconds
    while time.time() < deadline:
        if fn():
            return True
        time.sleep(0.005)
    return bool(fn())


def quiet():
    return contextlib.redirect_stderr(io.StringIO())


def pair(prefixes=(COLLECT,), epochs=False, prevs=False, feed=True, **options):
    """a FakeGame and a Mirror that asks it; feed: the game's records go to the mirror as they are written"""
    game = lab.FakeGame(epochs=epochs, prevs=prevs)
    mirror = lab.Mirror(list(prefixes), call=game.call, clock=game.clock, **options)
    if feed:
        game.feed(mirror)
    return game, mirror


def names(game, since=0):
    return [name for name, _ in game.calls[since:]]


class TreeWrites(unittest.TestCase):
    def setUp(self):
        self.clock = lab.FakeClock(100.0)
        self.tree = lab.Tree(clock=self.clock, epoch=7)

    def test_records(self):
        t = self.tree
        self.assertEqual(t.set("ui.popup", "confirm", by="POPUP_SHOW"),
                         {"seq": 1, "t": 100.0, "by": "POPUP_SHOW", "path": "ui.popup", "to": "confirm"})
        self.assertIsNone(t.set("ui.popup", "confirm", by="again"))                 # the value that is there: nothing
        self.assertEqual(t.set("ui.popup", "other", by="x", cause=1),
                         {"seq": 2, "t": 100.0, "by": "x", "cause": 1, "path": "ui.popup", "to": "other"})
        self.assertEqual(t.note("ui.message", {"level": "error"}, by="UI_ERROR_MESSAGE"),
                         {"seq": 3, "t": 100.0, "by": "UI_ERROR_MESSAGE", "path": "ui.message",
                          "note": {"level": "error"}})
        self.assertFalse(t.has("ui.message"))                                       # a note changes no value
        self.assertEqual(t.delete("ui.popup", by="POPUP_HIDE"),
                         {"seq": 4, "t": 100.0, "by": "POPUP_HIDE", "path": "ui.popup", "gone": True})
        self.assertIsNone(t.delete("ui.popup"))
        self.assertEqual(t.snapshot(), {})                                          # a branch with no cell is none
        self.assertEqual((t.seq, t.epoch), (4, 7))

    def test_patch_is_one_batch(self):
        t = self.tree
        t.set("sm.x.y.state", "a")
        recs = t.patch({"sm.x.y.run": 2, "sm.x.y.phase": "running", "sm.x.y.state": lab.NONE,
                        "sm.x.y.end": lab.NONE}, by="start", cause=1)
        self.assertEqual([(r["seq"], r["path"], r.get("to"), r.get("gone"), r["batch"], r["cause"]) for r in recs],
                         [(2, "sm.x.y.run", 2, None, 2, 1), (3, "sm.x.y.phase", "running", None, 2, 1),
                          (4, "sm.x.y.state", None, True, 2, 1)])                   # end was not there: no record
        self.assertEqual(t.snapshot("sm.x.y"), {"run": 2, "phase": "running"})

    def test_values(self):
        t = self.tree
        value = {"F": True, "list": [1, 2]}
        t.set("a.want", value)
        value["F"] = False                                                          # the tree took a copy
        got = t.get("a.want")
        got["list"].append(3)                                                       # and gives copies
        self.assertEqual(t.get("a.want"), {"F": True, "list": [1, 2]})
        self.assertEqual(t.get("a.want.list.2"), 2)                                 # into the cell
        self.assertIsNone(t.get("a.want.X"))
        self.assertEqual(t.get("a.want.X", "none"), "none")
        self.assertIs(t.get("a.off", lab.MISSING), lab.MISSING)
        t.set("a.off", False)
        self.assertTrue(t.has("a.off"))                                             # false is a value
        self.assertIsNone(t.set("a.want", {"F": True, "list": [1, 2]}))             # deep: the same
        self.assertEqual(t.seq_of("a.want"), 1)
        self.assertIsNone(t.seq_of("a.other"))
        for bad in (object(), {1, 2}, float("nan")):
            with self.assertRaises((TypeError, ValueError)):
                t.set("a.bad", bad)                                                 # plain data only
        for bad in ("", "a..b", "a.b c", 3):
            with self.assertRaises(ValueError):
                t.set(bad, 1)

    def test_changes_and_what_the_ring_let_go(self):
        t = lab.Tree(clock=self.clock, keep=3, epoch=7)
        for i in range(1, 4):
            t.set(f"a.c{i}", i)
        t.set("b.x", 1)
        self.assertEqual(t.changes(1), {"seq": 4, "epoch": 7, "items": t.records(since=1)})
        self.assertEqual([r["path"] for r in t.changes(1)["items"]], ["a.c2", "a.c3", "b.x"])
        self.assertEqual([r["path"] for r in t.changes(1, ["a"])["items"]], ["a.c2", "a.c3"])
        self.assertTrue(t.changes(0)["lost"])                                       # record 1 is no longer kept
        self.assertNotIn("lost", t.changes(4))
        t.clear()
        self.assertEqual((t.seq, t.epoch, t.snapshot(), t.changes(0)["items"]), (0, 8, {}, []))


class Listening(unittest.TestCase):
    def setUp(self):
        self.clock = lab.FakeClock()
        self.tree = lab.Tree(clock=self.clock)

    def test_on_a_prefix(self):
        t, got = self.tree, []
        t.on("sm.x", lambda rec: got.append(("sm.x", rec["path"])))
        t.on("sm.x.y.end.reason", lambda rec: got.append(("field", rec["path"])))  # inside a cell: hears the cell
        every = t.on(None, lambda rec: got.append(("all", rec["path"])))
        t.set("sm.x.y.end", {"reason": "done"})
        t.set("sm.xx.y.end", 1)                                                     # sm.xx is not below sm.x
        self.assertEqual(got, [("sm.x", "sm.x.y.end"), ("field", "sm.x.y.end"), ("all", "sm.x.y.end"),
                               ("all", "sm.xx.y.end")])
        t.off(every)
        t.set("sm.xx.y.end", 2)
        self.assertEqual(len(got), 4)

    def test_a_write_is_there_before_its_listeners_hear_and_they_hear_in_order(self):
        t, got = self.tree, []

        def first(rec):
            if rec["path"] == "a.x" and rec["to"] == 1:
                t.set("a.y", "from the callback")
                got.append(("in callback, a.y is", t.get("a.y")))                   # at once
            got.append(("first", rec["path"], rec["to"]))

        t.on("a", first)
        t.on("a", lambda rec: got.append(("second", rec["path"], rec["to"], t.get("a.y"))))
        t.set("a.x", 1)
        self.assertEqual(got, [("in callback, a.y is", "from the callback"),
                               ("first", "a.x", 1), ("second", "a.x", 1, "from the callback"),   # the tree is ahead:
                               ("first", "a.y", "from the callback"),                            # `to` is that moment
                               ("second", "a.y", "from the callback", "from the callback")])

    def test_a_listener_that_raises_does_not_stop_the_next(self):
        t, got = self.tree, []
        t.on("a", lambda rec: 1 / 0)
        t.on("a", lambda rec: got.append(rec["to"]))
        with quiet() as err:
            t.set("a.x", 1)
        self.assertEqual(got, [1])
        self.assertIn("ZeroDivisionError", err.getvalue())

    def test_when(self):
        t, got = self.tree, []
        t.set("sm.x.y.phase", "running")
        t.when({"path": "sm.x.y.phase", "eq": "running"}, lambda res: got.append(("now", res)))
        self.assertEqual(got, [("now", {"ok": True, "seq": 1})])                    # it held already: no record
        t.when({"path": "sm.x.y.phase", "among": ["done", "failed"]}, lambda res: got.append(("once", res["seq"])))
        t.when({"path": "sm.x.y.phase", "eq": "paused"}, lambda res: got.append(("each", res["rec"]["seq"])),
               once=False)
        dropped = t.when({"path": "sm.x.y.phase", "eq": "paused"}, lambda res: got.append("never"))
        t.off(dropped)
        del got[:]
        for phase in ("paused", "running", "paused", "done", "failed", "paused"):
            t.set("sm.x.y.phase", phase)
        self.assertEqual(got, [("each", 2), ("each", 4), ("once", 5), ("each", 7)])

    def test_when_of_changed_and_note(self):
        t, got = self.tree, []
        t.set("a.x", 1)
        t.when({"path": "a.x", "changed": True}, lambda res: got.append(("changed", res["rec"]["to"])), once=False)
        t.when({"path": "a.m", "note": {"level": "error"}}, lambda res: got.append(("note", res["rec"]["note"])))
        self.assertEqual(got, [])                                                   # nothing came since
        t.set("a.x", 2)
        t.note("a.m", {"level": "info"})
        t.set("a.x", 3)
        t.note("a.m", {"level": "error", "text": "no"})
        t.note("a.m", {"level": "error", "text": "again"})                          # (once)
        self.assertEqual(got, [("changed", 2), ("changed", 3), ("note", {"level": "error", "text": "no"})])

    def test_holds(self):
        t = self.tree
        t.set("a.x", 1)
        self.assertTrue(t.holds({"path": "a.x", "eq": 1}))
        self.assertFalse(t.holds({"path": "a.x", "changed": True}))


class Waiting(unittest.TestCase):
    def setUp(self):
        self.clock = lab.FakeClock()
        self.tree = lab.Tree(clock=self.clock)

    def waits(self, *args, **kwargs):
        box = []
        thread = threading.Thread(target=lambda: box.append(self.tree.wait(*args, **kwargs)), daemon=True)
        thread.start()
        return box, thread

    def test_it_holds_already(self):
        self.tree.set("a.x", 1)
        self.assertEqual(self.tree.wait({"path": "a.x", "eq": 1}, 5), {"ok": True, "seq": 1})

    def test_a_record_ends_it(self):
        box, thread = self.waits({"path": "a.x", "gt": 1}, 30)
        self.assertTrue(until(lambda: self.tree._watches))
        self.tree.set("a.x", 1)
        self.tree.set("a.other", 5)
        self.assertEqual(box, [])
        rec = self.tree.set("a.x", 2)
        thread.join(5)
        self.assertEqual(box, [{"ok": True, "seq": 3, "rec": rec}])
        self.assertEqual(self.tree._watches, {})                                    # nothing of it is left

    def test_timeout_by_the_clock(self):
        box, thread = self.waits({"path": "a.x", "eq": 1}, 2.0)
        self.assertTrue(until(lambda: self.tree._watches))
        self.clock.advance(1.9)
        time.sleep(0.05)
        self.assertEqual(box, [])
        self.clock.advance(0.2)
        thread.join(5)
        self.assertEqual(box, [{"ok": False, "seq": 0, "timeout": True}])
        self.assertEqual(self.tree.wait({"path": "a.x", "eq": 1}, 0), {"ok": False, "seq": 0, "timeout": True})

    def test_fail_comes_first(self):
        box, thread = self.waits({"path": "a.x", "eq": 1}, 30, fail={"path": "a.m", "note": {"level": "error"}})
        self.assertTrue(until(lambda: len(self.tree._watches) == 2))
        rec = self.tree.note("a.m", {"level": "error"})
        thread.join(5)
        self.assertEqual(box, [{"ok": False, "seq": 1, "rec": rec, "failed": True}])
        self.tree.set("a.x", 1)                                                     # both hold: the condition wins
        self.assertEqual(self.tree.wait({"path": "a.x", "eq": 1}, 1, fail={"path": "a.x", "has": True}),
                         {"ok": True, "seq": 2})

    def test_changed_counts_from_the_wait_on(self):
        self.tree.set("a.x", 1)
        self.assertTrue(self.tree.wait({"path": "a.x", "changed": True}, 0)["timeout"])   # that write was before
        box, thread = self.waits({"path": "a.x", "changed": True}, 30)
        self.assertTrue(until(lambda: self.tree._watches))
        self.tree.set("a.x", 2)
        thread.join(5)
        self.assertEqual(box[0]["rec"]["to"], 2)

    def test_a_wait_in_a_callback_does_not_hold_up_the_tree(self):
        got = []

        def listener(rec):
            if rec["path"] == "a.go":
                got.append(self.tree.wait({"path": "a.x", "eq": 1}, 30))             # another thread writes a.x

        self.tree.on("a.go", listener)
        threading.Timer(0.05, lambda: self.tree.set("a.x", 1)).start()
        self.tree.set("a.go", True)
        self.assertEqual(got[0]["ok"], True)


class FedByHand(unittest.TestCase):
    """a Mirror without a call: what feed does with what it is given"""

    def setUp(self):
        self.m = lab.Mirror([COLLECT, "ui.popup"])
        self.got = []
        self.m.on(None, lambda rec: self.got.append((rec["seq"], rec["path"])))

    def rec(self, seq, cell, **what):
        return dict({"seq": seq, "t": float(seq), "by": "test", "path": f"{COLLECT}.{cell}"}, **what)

    def test_records_and_items(self):
        m = self.m
        self.assertTrue(m.ready)
        self.assertTrue(m.feed(self.rec(1, "phase", to="running")))
        self.assertTrue(m.feed({"source": "state", "kind": "state", "data": self.rec(2, "pub.keys", to={"F": True}),
                                "time": 1}))                                        # an item heard from the source
        self.assertTrue(m.feed(self.rec(3.0, "run", to=4)))                         # (JSON may bring 3.0)
        self.assertEqual(m.snapshot(COLLECT), {"phase": "running", "pub": {"keys": {"F": True}}, "run": 4})
        self.assertEqual((m.seq, m.seq_of(f"{COLLECT}.run")), (3, 3))
        self.assertFalse(m.feed({"seq": 4, "t": 4, "path": "ui.window.MailFrame.open", "to": True}))    # not mirrored
        self.assertFalse(m.feed({"seq": 5, "t": 5, "path": "sm.mail.driver.phase", "to": "x"}))
        self.assertTrue(m.feed({"seq": 6, "t": 6, "path": "ui.popup", "to": "confirm"}))
        with quiet() as err:
            for junk in (None, "x", {}, {"path": "ui.popup"}, {"seq": "1", "path": "ui.popup"}, {"data": 3},
                         {"seq": 1.5, "path": "ui.popup", "to": 1}):
                self.assertFalse(m.feed(junk))
        self.assertIn("no record", err.getvalue())
        self.assertEqual(self.got, [(1, f"{COLLECT}.phase"), (2, f"{COLLECT}.pub.keys"), (3, f"{COLLECT}.run"),
                                    (6, "ui.popup")])

    def test_prefixes(self):
        self.assertEqual(lab.Mirror(["sm", "sm.mail.collect", "ui.popup", "sm"]).prefixes, ("sm", "ui.popup"))
        self.assertEqual(lab.Mirror("sm.mail").prefixes, ("sm.mail",))
        for bad in ([], [""], ["sm..x"], [3]):
            with self.assertRaises(ValueError):
                lab.Mirror(bad)

    def test_the_same_record_again_and_out_of_order(self):
        m = self.m
        m.feed(self.rec(5, "state", to="taking"))
        self.assertFalse(m.feed(self.rec(5, "state", to="taking")))                 # sent again: dropped
        m.feed(self.rec(9, "state", to="sorting"))
        self.assertFalse(m.feed(self.rec(7, "state", to="full")))                   # older than what is there
        self.assertEqual(m.get(f"{COLLECT}.state"), "sorting")
        self.assertTrue(m.feed(self.rec(8, "phase", to="running")))                 # another cell: late is fine
        self.assertEqual(self.got, [(5, f"{COLLECT}.state"), (9, f"{COLLECT}.state"), (8, f"{COLLECT}.phase")])
        self.assertEqual(m.seq, 9)

    def test_gone_and_notes(self):
        m = self.m
        m.feed(self.rec(1, "pub.keys", to={"F": True}))
        m.feed(self.rec(2, "pub.pulse", to={"n": 1}))
        m.feed(self.rec(3, "pub.keys", gone=True))
        self.assertEqual(m.snapshot(COLLECT), {"pub": {"pulse": {"n": 1}}})
        m.feed(self.rec(4, "pub.pulse", gone=True))
        self.assertEqual(m.snapshot(), {})
        self.assertFalse(m.has(f"{COLLECT}.pub"))
        notes = []
        m.when({"path": f"{COLLECT}.pub.pulse", "note": True}, lambda res: notes.append(res["rec"]["note"]),
               once=False)
        self.assertTrue(m.feed(self.rec(5, "pub.pulse", note={"hit": 1})))
        self.assertFalse(m.feed(self.rec(5, "pub.pulse", note={"hit": 1})))         # the same note again: once
        self.assertEqual(notes, [{"hit": 1}])

    def test_a_jump_is_counted(self):
        m = self.m
        m.feed(self.rec(1, "run", to=1))
        m.feed(self.rec(2, "phase", to="running"))
        self.assertEqual(m.gaps, 0)
        m.feed(self.rec(6, "state", to="taking"))
        self.assertEqual(m.gaps, 1)
        self.assertTrue(m.resync())                                                 # nothing to ask: nothing happens
        m.tick()

    def test_another_epoch_ends_the_machines(self):
        m = self.m
        infos = []
        m.on_sync(infos.append)
        m.feed(self.rec(1, "run", to=3), epoch=10)
        m.feed(self.rec(2, "phase", to="running"), epoch=10)
        m.feed({"seq": 3, "t": 3, "path": "ui.popup", "to": "confirm"}, epoch=10)
        self.assertEqual(m.epoch, 10)
        del self.got[:]
        records = []
        m.on(COLLECT, records.append)
        m.feed({"seq": 1, "t": 50, "path": f"{COLLECT}.run", "to": 1, "epoch": 11})  # the game counts from 1 again
        self.assertEqual([(r["path"], r.get("to"), r.get("gone"), r.get("reload"), r.get("resync"))
                          for r in records],
                         [(f"{COLLECT}.phase", "failed", None, True, None),
                          (f"{COLLECT}.end", {"reason": "reload"}, None, True, None),
                          (f"{COLLECT}.end", None, True, None, True), (f"{COLLECT}.phase", None, True, None, True),
                          (f"{COLLECT}.run", None, True, None, True),
                          (f"{COLLECT}.run", 1, None, None, None)])
        self.assertEqual(infos, [{"full": True, "new": 0, "lost": False, "reload": True, "ended": ["mail.collect"],
                                  "epoch": 11, "seq": 0}])
        self.assertEqual((m.epoch, m.seq, m.snapshot()), (11, 1, {"sm": {"mail": {"collect": {"run": 1}}}}))

    def test_conditions_must_be_in_the_mirror(self):
        with self.assertRaises(ValueError) as cm:
            self.m.wait({"path": "ui.window.MailFrame.open", "eq": True}, 0)
        self.assertIn("is not in this mirror", str(cm.exception))
        with self.assertRaises(ValueError):
            self.m.when({"all": [{"path": f"{COLLECT}.phase", "eq": "done"}, {"path": "player.casting", "eq": False}]},
                        print)
        self.assertTrue(self.m.wait({"path": "sm.mail", "has": False}, 0)["ok"])     # above a prefix: fine


class FirstRead(unittest.TestCase):
    def test_watch_get_changes(self):
        game, m = pair(feed=False)
        game.machine("mail.collect", run=1, phase="running", state="taking")
        game.set("ui.popup", "x")
        self.assertFalse(m.ready)
        self.assertIsNone(m.get(f"{COLLECT}.phase"))
        infos = []
        m.on_sync(infos.append)
        m.tick()
        self.assertEqual(game.calls, [
            ("lab.state.watch", {"prefixes": [COLLECT], "seconds": 43200.0, "who": m.who}),  # a lease of its own
            ("lab.state.get", {"prefix": COLLECT}),
            ("lab.state.changes", {"since": 4, "prefixes": [COLLECT]})])
        self.assertEqual((m.ready, m.stale, m.epoch, m.seq, m.reads), (True, False, 1, 4, 1))
        self.assertEqual(m.snapshot(), {"sm": {"mail": {"collect": {"run": 1, "phase": "running", "state": "taking"}}}})
        self.assertEqual(infos, [{"full": True, "new": 0, "lost": False, "reload": False, "ended": [], "epoch": 1,
                                  "seq": 4}])
        m.tick()
        self.assertEqual(len(game.calls), 3)                                        # nothing is due
        self.assertEqual(game.leases, {m.who: {COLLECT: 43200.0}})

    def test_what_differs_is_told_as_records(self):
        game, m = pair(["sm.mail", "ui"], feed=False)
        game.machine("mail.collect", run=1, phase="running", pub={"keys": {"F": True}})
        game.set("ui.popup", "x")
        got = []
        m.on(None, lambda rec: got.append((rec["path"], rec.get("to"), rec["by"], rec.get("resync"))))
        m.tick()
        self.assertEqual(got, [("sm.mail.collect.phase", "running", "resync", True),
                               ("sm.mail.collect.pub.keys", {"F": True}, "resync", True),  # a machine's cell
                               ("sm.mail.collect.run", 1, "resync", True), ("ui.popup", "x", "resync", True)])
        self.assertEqual([args["prefix"] for name, args in game.calls if name == "lab.state.get"], ["sm.mail", "ui"])

    def test_the_first_record_brings_the_read_and_what_was_on_its_way_asks_nothing(self):
        game, m = pair()
        game.machine("mail.collect", run=1, phase="running", state="taking", beat=0)  # four records at once
        self.assertEqual(names(game), ["lab.state.watch", "lab.state.get", "lab.state.changes"])
        self.assertEqual(m.snapshot(COLLECT), {"run": 1, "phase": "running", "state": "taking", "beat": 0})
        game.advance(20)
        m.tick()
        self.assertEqual(len(game.calls), 3)                                        # they fit what the read gave

    def test_records_that_follow_one_another_ask_nothing(self):
        game, m = pair()
        game.set(f"{COLLECT}.run", 1)
        for i in range(50):
            game.beat("mail.collect")
        self.assertEqual((len(game.calls), m.get(f"{COLLECT}.beat"), m.gaps), (3, 50, 0))

    def test_nothing_is_asked_while_it_cannot_be(self):
        game = lab.FakeGame()
        can = [False]
        m = lab.Mirror([COLLECT], call=game.call, clock=game.clock, usable=lambda: can[0])
        game.feed(m)
        game.set(f"{COLLECT}.run", 1)
        m.tick()
        self.assertEqual((game.calls, m.ready, m.stale, m.error), ([], False, False, None))
        can[0] = True
        m.tick()
        self.assertEqual((m.ready, m.get(f"{COLLECT}.run")), (True, 1))

    def test_the_names_come_from_one_place(self):
        self.addCleanup(setattr, lab, "PREFIX", lab.PREFIX)
        lab.PREFIX = "kit"                                                          # 0.11
        game, m = pair(feed=False)
        m.tick()
        self.assertEqual(names(game), ["kit.state.watch", "kit.state.get", "kit.state.changes"])
        self.assertTrue(m.ready)

    def test_watch_may_answer_the_seq_alone(self):
        game, m = pair(feed=False)
        game.set(f"{COLLECT}.run", 1)
        game.answer("state.watch", lambda args: game.seq)
        m.tick()
        self.assertEqual((m.ready, m.seq), (True, 1))
        game.answer("state.watch", {"no": "seq"})
        with quiet():
            self.assertFalse(m.resync(full=True))
        self.assertIn("did not answer the tree's seq", m.error)

    def test_the_records_overflow_under_the_read(self):
        game, m = pair(feed=False)
        game.set(f"{COLLECT}.run", 1)
        answers = [{"seq": 1, "epoch": 1, "items": [], "lost": True}]

        def changes(args):
            return answers.pop() if answers else game.tree.changes(args.get("since") or 0, args.get("prefixes"))

        game.answer("state.changes", changes)
        m.tick()
        self.assertEqual(names(game), ["lab.state.watch", "lab.state.get", "lab.state.changes"] * 2)   # read again
        self.assertTrue(m.ready)
        game.answer("state.changes", {"seq": 1, "epoch": 1, "items": [], "lost": True})
        with quiet():
            self.assertFalse(m.resync(full=True))
        self.assertIn("overflowed 3 times", m.error)
        self.assertTrue(m.stale)


class Gaps(unittest.TestCase):
    def setUp(self):
        self.game, self.m = pair(lease=0)
        self.game.set(f"{COLLECT}.run", 1)                                          # (its record brings the read)
        self.game.machine("mail.collect", phase="running", pub={"keys": {"F": True}})
        self.base = len(self.game.calls)
        self.assertEqual((self.base, self.game.seq), (3, 3))

    def other_branch(self):
        self.game.set("ui.hover", self.game.seq)                                    # a record the mirror never sees

    def test_a_jump_is_checked_once_not_per_record(self):
        game, m = self.game, self.m
        for i in range(5):
            self.other_branch()
            game.set(f"{COLLECT}.state", f"s{i}")                                   # every one a jump
        self.assertEqual(len(game.calls), self.base)                                # the read was a moment ago
        self.assertEqual(m.gaps, 1)
        game.advance(1.9)
        m.tick()
        self.assertEqual(len(game.calls), self.base)
        game.advance(0.2)
        m.tick()
        self.assertEqual(game.calls[self.base:], [("lab.state.changes", {"since": 3, "prefixes": [COLLECT],
                                                                           "epoch": 1})])
        m.tick()
        self.assertEqual(len(game.calls), self.base + 1)                            # the doubt is gone

    def test_checks_that_find_nothing_come_less_often(self):
        game, m = self.game, self.m
        asked = []
        for _ in range(60):                                                         # a minute of other branches
            self.other_branch()
            game.beat("mail.collect")
            game.advance(1.0)
            m.tick()
            if len(game.calls) > self.base + len(asked):
                asked.append(game.clock.now())
        self.assertEqual(asked[:4], [2.0, 6.0, 14.0, 24.0])                         # 2 s, then 4, 8, 10, 10, ...
        self.assertEqual(asked[4:], [34.0, 44.0, 54.0])
        self.assertEqual(set(names(game, self.base)), {"lab.state.changes"})

    def test_a_record_that_was_lost_is_found(self):
        game, m = self.game, self.m
        got = []
        m.on(COLLECT, lambda rec: got.append((rec["seq"], rec["path"], rec.get("to"))))
        game.lose(1)
        game.set(f"{COLLECT}.pub.keys", {})                                         # seq 4 never arrives
        game.set(f"{COLLECT}.state", "sorting")                                     # seq 5: a jump
        self.assertEqual(m.get(f"{COLLECT}.pub.keys"), {"F": True})
        game.advance(2.0)
        m.tick()
        self.assertEqual(m.get(f"{COLLECT}.pub.keys"), [])                          # (an empty table, off the wire)
        self.assertEqual(got, [(5, f"{COLLECT}.state", "sorting"), (4, f"{COLLECT}.pub.keys", [])])  # each once
        self.other_branch()
        game.set(f"{COLLECT}.state", "taking")
        game.advance(2.0)                                                           # it found something: 2 s again
        m.tick()
        self.assertEqual(names(game, self.base), ["lab.state.changes"] * 2)

    def test_a_lost_write_older_than_what_is_there_does_not_come_back(self):
        game, m = self.game, self.m
        game.lose(1)
        game.set(f"{COLLECT}.state", "lost")
        game.set(f"{COLLECT}.state", "newer")
        game.advance(2.0)
        m.tick()
        self.assertEqual(m.get(f"{COLLECT}.state"), "newer")

    def test_the_records_are_no_longer_kept(self):
        game, m = self.game, self.m
        got, infos = [], []
        m.on(COLLECT, lambda rec: got.append((rec["path"], rec.get("to"), rec.get("gone"), rec.get("resync"))))
        m.on_sync(infos.append)
        game.lose(3)
        game.set(f"{COLLECT}.pub.keys", {})
        game.delete(f"{COLLECT}.run")
        game.set(f"{COLLECT}.state", "sorting")
        game.forget()                                                               # the ring overflowed
        game.beat("mail.collect")
        game.advance(2.0)
        m.tick()
        self.assertEqual(names(game, self.base), ["lab.state.changes", "lab.state.watch", "lab.state.get",
                                                  "lab.state.changes"])
        self.assertEqual(m.snapshot(COLLECT), {"phase": "running", "pub": {"keys": []}, "state": "sorting", "beat": 1})
        self.assertEqual(got, [(f"{COLLECT}.beat", 1, None, None),
                               (f"{COLLECT}.pub.keys", [], None, True),             # (a cell is told whole)
                               (f"{COLLECT}.run", None, True, True), (f"{COLLECT}.state", "sorting", None, True)])
        self.assertEqual([(i["full"], i["lost"], i["reload"]) for i in infos], [(True, True, False)])
        self.assertEqual(m.reads, 2)


class GapsForSure(unittest.TestCase):
    """the feed names the record it sent before (prev): no guessing"""

    def setUp(self):
        self.game, self.m = pair(prevs=True, lease=0)
        self.game.machine("mail.collect", run=1, phase="running", pub={"keys": {"F": True}})
        self.base = len(self.game.calls)

    def test_jumps_ask_nothing(self):
        game, m = self.game, self.m
        for i in range(20):
            game.set("ui.hover", i)
            game.set(f"{COLLECT}.state", f"s{i}")
            game.advance(1.0)
            m.tick()
        self.assertEqual((len(game.calls), m.gaps), (self.base, 0))

    def test_a_gap_is_read_at_once(self):
        game, m = self.game, self.m
        game.lose(1)
        game.set(f"{COLLECT}.pub.keys", {})
        self.assertEqual(m.get(f"{COLLECT}.pub.keys"), {"F": True})
        got = []
        m.on(COLLECT, lambda rec: got.append(rec["seq"]))
        game.beat("mail.collect")                                                   # its prev never came
        self.assertEqual(m.get(f"{COLLECT}.pub.keys"), [])
        self.assertEqual((names(game, self.base), m.gaps), (["lab.state.changes"], 1))
        self.assertEqual(got, [game.seq - 1, game.seq])                             # told in the order they were written


class Reloads(unittest.TestCase):
    def follow(self, **options):
        game, m = pair(**options)
        game.machine("mail.collect", run=3, phase="running", state="taking", pub={"keys": {"F": True}})
        game.machine("mail.sort", run=1, phase="done", end={"reason": "done"})      # another prefix: not mirrored
        self.records, self.infos = [], []
        m.on(COLLECT, lambda rec: self.records.append((rec["path"], rec.get("to"), rec.get("gone"),
                                                     "reload" if rec.get("reload") else
                                                     "resync" if rec.get("resync") else rec["by"])))
        m.on_sync(self.infos.append)
        game.advance(5.0)
        return game, m

    def check(self, game, m, after=None):
        self.assertEqual(self.records[:2], [(f"{COLLECT}.phase", "failed", None, "reload"),
                                            (f"{COLLECT}.end", {"reason": "reload"}, None, "reload")])
        self.assertEqual(sorted(self.records[2:7]), sorted(
            [(f"{COLLECT}.{cell}", None, True, "resync") for cell in ("end", "phase", "pub.keys", "run", "state")]
            if after is None else after))
        self.assertEqual([(i["full"], i["reload"], i["ended"], i["epoch"]) for i in self.infos],
                         [(True, True, ["mail.collect"], 2)])
        self.assertEqual(m.epoch, 2)

    def test_the_item_names_the_epoch(self):
        game, m = self.follow(epochs=True)
        base = len(game.calls)
        game.reload()
        game.set(f"{COLLECT}.run", 1)                                               # the first record of the new one
        self.assertEqual(names(game, base), ["lab.state.changes", "lab.state.watch", "lab.state.get",
                                             "lab.state.changes"])                 # at once
        self.check(game, m, after=[(f"{COLLECT}.{cell}", None, True, "resync")
                                   for cell in ("end", "phase", "pub.keys", "state")]
                   + [(f"{COLLECT}.run", 1, None, "resync")])
        self.assertEqual((m.snapshot(), m.seq), ({"sm": {"mail": {"collect": {"run": 1}}}}, 1))

    def test_a_seq_that_was_comes_with_another_record(self):
        game, m = self.follow()
        game.reload()
        game.set("ui.popup", "x")
        game.set(f"{COLLECT}.run", 1)                                               # seq 2 again, another record
        self.assertEqual(m.epoch, 2)
        self.assertEqual(m.get(f"{COLLECT}.run"), 1)
        self.assertIsNone(m.get(f"{COLLECT}.phase"))
        self.assertEqual(self.infos[0]["ended"], ["mail.collect"])

    def test_nothing_comes_after_the_reload_the_watch_tells(self):
        for epochs in (False, True):                                                # by its seq, or by its epoch
            with self.subTest(epochs=epochs):
                game, m = self.follow(epochs=epochs)
                game.reload()
                game.advance(34554.0)
                m.tick()
                self.assertEqual(m.epoch, 1)                                        # nothing told it yet
                game.advance(1.5)                                                   # 80 % of the lease
                m.tick()
                self.check(game, m)
                self.assertEqual(m.snapshot(), {})

    def test_a_game_that_names_no_epoch_at_all(self):
        game, m = self.follow()
        game.answer("state.changes", lambda args: {k: v for k, v in game.tree.changes(
            args.get("since") or 0, args.get("prefixes")).items() if k != "epoch"})
        game.reload()
        game.advance(34555.0)
        m.tick()                                                                    # the watch's seq went back
        self.assertEqual([(i["reload"], i["ended"]) for i in self.infos], [(True, ["mail.collect"])])
        self.assertEqual(self.records[:2], [(f"{COLLECT}.phase", "failed", None, "reload"),
                                            (f"{COLLECT}.end", {"reason": "reload"}, None, "reload")])
        self.assertEqual(m.snapshot(), {})

    def test_a_wait_for_the_end_gets_the_reload(self):
        game, m = self.follow(epochs=True)
        box = []
        view = m.machine("mail.collect")
        thread = threading.Thread(target=lambda: box.append(view.wait_end(3, 60)), daemon=True)
        thread.start()
        self.assertTrue(until(lambda: m._watches))
        game.reload()
        game.set(f"{COLLECT}.pub.x", 1)
        thread.join(5)
        self.assertEqual((box[0]["ok"], box[0]["reason"]), (True, "reload"))


class Away(unittest.TestCase):
    def test_the_game_is_away_then_back(self):
        game, m = pair(feed=False)
        game.set(f"{COLLECT}.run", 1)
        game.down = True
        tried = []
        with quiet() as err:
            for _ in range(80):                                                     # 20 s, a tick every 0.25
                before = len(game.calls)
                m.tick()
                if len(game.calls) > before:
                    tried.append(game.clock.now())
                game.advance(0.25)
        self.assertEqual(tried, [0.0, 1.0, 3.0, 8.0, 18.0])                         # after 1, 2, 5, 10 s
        self.assertEqual((m.ready, m.stale), (False, True))
        self.assertIn("GameDown", m.error)
        self.assertEqual(err.getvalue().count("did not answer"), 1)                 # said once
        game.down = None
        with quiet() as err:
            game.advance(30.0)
            m.tick()
        self.assertEqual((m.ready, m.stale, m.error, m.get(f"{COLLECT}.run")), (True, False, None, 1))
        self.assertIn("reads the game again", err.getvalue())

    def test_before_initialize_is_answered_it_tries_every_tick(self):
        game, m = pair(feed=False)
        game.down = lab.GameDown("ext.call works after initialize is answered", "starting")
        with quiet():
            for _ in range(5):
                m.tick()
            self.assertEqual(len(game.calls), 5)
            game.down = None
            m.tick()
        self.assertTrue(m.ready)

    def test_records_while_it_is_away_do_not_ask_each_time(self):
        game, m = pair()
        game.down = True
        with quiet():
            for i in range(10):
                game.set(f"{COLLECT}.state", f"s{i}")
            self.assertEqual(len(game.calls), 1)
            self.assertFalse(m.ready)
            game.down = None
            game.advance(1.0)
            game.set(f"{COLLECT}.state", "taking")
        self.assertEqual((m.ready, m.get(f"{COLLECT}.state")), (True, "taking"))

    def test_a_copy_that_was_read_goes_stale_and_catches_up(self):
        game, m = pair()
        game.set(f"{COLLECT}.run", 1)
        game.advance(34561.0)
        game.down = True
        with quiet():
            m.tick()                                                                # the watch's renewal fails
            self.assertEqual((m.ready, m.stale), (True, True))
            game.lose(1)
            game.set(f"{COLLECT}.phase", "running")
            game.down = None
            game.advance(1.0)
            m.tick()
        self.assertEqual((m.stale, m.get(f"{COLLECT}.phase"), m.reads), (False, "running", 1))  # no whole read

    def test_a_reload_cuts_the_retrys_wait_short(self):
        """reads failed one after another (the next try is 30 s away), then the game reloaded: its first record asks
        at once, so the copy is not of the old session for long; one try for that epoch, not one per record"""
        game, m = pair(epochs=True)
        game.machine("mail.collect", run=1, phase="running")
        game.down = True
        with quiet():
            for _ in range(5):
                m.resync()
            self.assertTrue(m.stale)
            game.reload()
            base = len(game.calls)
            game.set(f"{COLLECT}.run", 1)                                           # the new session's first record
            self.assertEqual(names(game, base), ["lab.state.changes"])              # tried at once (down still)
            game.set(f"{COLLECT}.state", "x")
            game.advance(0.5)
            m.tick()
            self.assertEqual(names(game, base), ["lab.state.changes"])              # the retry's wait holds again
            game.down = None
            game.advance(1.0)
            m.tick()
        self.assertEqual((m.epoch, m.stale, m.get(f"{COLLECT}.state")), (2, False, "x"))


class Lease(unittest.TestCase):
    def test_renewed_at_four_fifths(self):
        """12 hours (WuxianKit's longest), renewed at 80 % of what the game gave: one call every 9.6 hours, where a
        lease of 600 s was one every 8 minutes (7.5 an hour, a session from standby each)"""
        game, m = pair(epochs=True)
        game.set(f"{COLLECT}.run", 1)
        watches = []
        for _ in range(3 * 36):                                                     # 3 x 9.6 h, 16 minutes a tick
            game.advance(960.0)
            before = len(game.asked("state.watch"))
            m.tick()
            if len(game.asked("state.watch")) > before:
                watches.append(game.clock.now())
        self.assertEqual(watches, [34560.0, 69120.0, 103680.0])
        self.assertEqual(m.granted, 43200.0)
        self.assertEqual(set(names(game, 3)), {"lab.state.watch"})          # the tree stood still: no more asked
        self.assertEqual(game.leases[m.who][COLLECT], 103680.0 + 43200.0)
        self.assertEqual({a["who"] for a in game.asked("state.watch")}, {m.who})    # the same name each time
        self.assertEqual({a["seconds"] for a in game.asked("state.watch")}, {43200.0})

    def test_an_older_wuxiankit_gives_600_and_says_no_seconds(self):
        """its answer has no seconds: as 600 (its longest), renewed at 480 as before"""
        game = lab.FakeGame(old_watch=True)
        m = lab.Mirror([COLLECT], call=game.call, clock=game.clock)
        game.feed(m)
        game.set(f"{COLLECT}.run", 1)
        self.assertNotIn("seconds", game.call("lab.state.watch", {"prefixes": [COLLECT], "seconds": 43200.0}))
        watches = []
        for _ in range(1500):
            game.advance(1.0)
            before = len(game.asked("state.watch"))
            m.tick()
            if len(game.asked("state.watch")) > before:
                watches.append(game.clock.now())
        self.assertEqual(watches, [480.0, 960.0, 1440.0])
        self.assertEqual(m.granted, 600.0)
        self.assertEqual(game.leases[m.who][COLLECT], 2040.0)                       # the game kept 600 of the 43200
        self.assertEqual({a["seconds"] for a in game.asked("state.watch")[1:]}, {43200.0})

    def test_renewed_by_what_the_game_said_it_gave(self):
        """a watch that gave less than asked (seconds 3600): renewed at 80 % of that; a mirror that asks for less than
        an older WuxianKit's longest renews by its own"""
        game, m = pair()
        game.answer("state.watch", lambda args: {"seq": game.seq, "epoch": game.epoch, "seconds": 3600})
        game.set(f"{COLLECT}.run", 1)
        game.advance(2879.0)
        m.tick()
        self.assertEqual(names(game, 3), [])
        game.advance(1.0)
        m.tick()
        self.assertEqual((names(game, 3), m.granted), (["lab.state.watch"], 3600.0))
        game = lab.FakeGame(old_watch=True)
        m = lab.Mirror([COLLECT], call=game.call, clock=game.clock, lease=100)
        game.feed(m)
        game.set(f"{COLLECT}.run", 1)
        game.advance(80.0)
        m.tick()
        self.assertEqual((names(game, 3), m.granted), (["lab.state.watch"], 100.0))

    def test_a_watch_that_names_no_epoch_reads_nothing_more(self):
        game, m = pair()
        game.set(f"{COLLECT}.run", 1)
        game.answer("state.watch", lambda args: {"seq": game.seq})                  # (WuxianKit's names it)
        game.advance(34560.0)
        m.tick()
        self.assertEqual(names(game, 3), ["lab.state.watch"])

    def test_the_renewal_reads_nothing_more_the_next_records_prev_finds_the_gap(self):
        game, m = pair(epochs=True, prevs=True)
        game.machine("mail.collect", run=1, phase="running", pub={"keys": {"F": True}})
        base = len(game.calls)
        game.lose(1)
        game.set(f"{COLLECT}.pub.keys", {})                                         # lost, and nothing comes after it
        game.set("ui.hover", 1)                                                     # (the tree moves on elsewhere)
        game.advance(34560.0, step=60.0)
        m.tick()                                                                    # the watch: nothing more is read
        self.assertEqual(names(game, base), ["lab.state.watch"])
        self.assertEqual(m.get(f"{COLLECT}.pub.keys"), {"F": True})
        game.beat("mail.collect")                                                   # its prev was never seen here
        self.assertEqual(names(game, base), ["lab.state.watch", "lab.state.changes"])
        self.assertEqual(m.get(f"{COLLECT}.pub.keys"), [])

    def test_who(self):
        game = lab.FakeGame()
        a = lab.Mirror([COLLECT], call=game.call, clock=game.clock)
        b = lab.Mirror([COLLECT], call=game.call, clock=game.clock, who="act:left-1")
        self.assertRegex(a.who, r"^mirror\.\d+\.\d+$")
        a.tick()
        b.tick()
        self.assertEqual(sorted(game.leases), sorted([a.who, "act:left-1"]))        # each its own lease
        for bad in ("", "a b", "x" * 41, 5):
            with self.assertRaises(ValueError):
                lab.Mirror([COLLECT], who=bad)

    def test_no_lease(self):
        game, m = pair(lease=0)
        game.set(f"{COLLECT}.run", 1)
        self.assertEqual(game.asked("state.watch"), [{"prefixes": [COLLECT], "seconds": 10.0, "who": m.who}])
        game.advance(300.0)
        m.tick()
        self.assertEqual(len(game.calls), 3)

    def test_another_clock(self):
        game, m = pair()
        game.set(f"{COLLECT}.run", 1)
        clock = lab.FakeClock(5000.0)
        m.use_clock(clock)
        m.tick()                                                                    # what was due is due now
        self.assertEqual(names(game, 3), ["lab.state.watch"])
        clock.advance(479.0)
        m.tick()
        self.assertEqual(len(game.calls), 4)


class AwayIdle(unittest.TestCase):
    """reads that keep failing: the RETRY steps, then only every AWAY_IDLE s while the link is not known to be online
    (each ask of a game that stands by opens a session: 12-06, one every 60 s for as long as it was away); a record,
    a kit.ready or the link back asks at once"""

    def tries(self, game, m, seconds):
        tried = []
        with quiet():
            for _ in range(int(seconds)):
                before = len(game.calls)
                m.tick()
                if len(game.calls) > before:
                    tried.append(game.clock.now())
                game.advance(1.0)
        return tried

    def test_after_the_retry_steps_every_900_s(self):
        for link in (None, "standby", "offline"):                                   # None: an extension's (not known)
            with self.subTest(link=link):
                game, m = pair(feed=False, link=(lambda: link) if link else None)
                game.down = True
                self.assertEqual(self.tries(game, m, 2000), [0.0, 1.0, 3.0, 8.0, 18.0, 48.0, 948.0, 1848.0])
                self.assertEqual((m.idle, m.stale, lab.AWAY_TRIES, lab.AWAY_IDLE), (True, True, 6, 900.0))

    def test_online_it_keeps_to_the_retry_steps(self):
        game, m = pair(feed=False, link=lambda: "online")                         # (a session is open anyway)
        game.down = True
        self.assertEqual(self.tries(game, m, 200), [0.0, 1.0, 3.0, 8.0, 18.0, 48.0, 108.0, 168.0])
        self.assertFalse(m.idle)

    def test_a_record_asks_at_once(self):
        game, m = pair()
        game.set(f"{COLLECT}.run", 1)
        game.down = True
        with quiet():
            for _ in range(6):
                m.resync()
        self.assertTrue(m.idle)
        base = len(game.calls)
        game.down = None
        game.set(f"{COLLECT}.run", 2)                                               # the game writes: it is there
        self.assertEqual(names(game, base)[:1], ["lab.state.changes"])
        self.assertEqual((m.idle, m.stale, m.get(f"{COLLECT}.run")), (False, False, 2))

    def test_the_link_back_asks_at_once(self):
        word = ["standby"]
        looked = []

        def link():
            looked.append(word[0])
            return word[0]
        game, m = pair(feed=False, link=link)
        game.set(f"{COLLECT}.run", 1)
        game.down = True
        self.assertEqual(len(self.tries(game, m, 60)), 6)
        self.assertTrue(m.idle)
        looked.clear()
        self.assertEqual(self.tries(game, m, 100), [])                              # standby: waits
        self.assertEqual(len(looked), 10)                                           # a look every LINK_LOOK s, no more
        game.down, word[0] = None, "online"
        self.assertEqual(len(self.tries(game, m, 11)), 1)                           # read at its next look
        self.assertEqual((m.idle, m.ready, m.stale, m.get(f"{COLLECT}.run")), (False, True, False, 1))

    def test_a_pump_that_hears_kit_ready_asks_at_once(self):
        game = lab.FakeGame()
        client = FakeClient(game)
        game.set(f"{COLLECT}.run", 1)
        m = lab.state.follow(client, [COLLECT], ticker=False, clock=game.clock)
        game.down = True
        with quiet():
            for _ in range(6):
                m.resync()
        self.assertTrue(m.idle)
        game.down = None
        client.queue.clear()                                                        # (no record comes: only that)
        client.ready = True                                                         # kit.ready on the bus
        m.pump.step()
        self.assertFalse(m.idle)
        base = len(game.calls)
        m.tick()
        self.assertEqual((names(game, base), m.ready, m.stale), (["lab.state.watch", "lab.state.get",
                                                                   "lab.state.changes"], True, False))
        m.close()

    def test_a_pump_that_hears_kit_ready_finds_a_reload_nothing_tells_of(self):
        """no record comes after the reload, and the watch's renewal is hours away: kit.ready has the copy checked"""
        game = lab.FakeGame()
        client = FakeClient(game)
        m = lab.state.follow(client, [COLLECT], ticker=False, clock=game.clock)
        game.machine("mail.collect", run=1, phase="running")
        m.pump.step()
        self.assertEqual((m.ready, m.epoch, m.get(f"{COLLECT}.phase")), (True, 1, "running"))
        ended = []
        m.on_sync(ended.append)
        game.reload()
        game.advance(600.0)
        m.tick()
        self.assertEqual(m.epoch, 1)                                                # nothing told it yet
        client.ready = True
        m.pump.step()
        m.tick()
        self.assertEqual((m.epoch, m.get(f"{COLLECT}.phase"), [i["ended"] for i in ended]),
                         (2, None, [["mail.collect"]]))
        m.close()

    def test_starting_counts_no_try(self):
        game, m = pair(feed=False)
        game.down = lab.GameDown("ext.call works after initialize is answered", "starting")
        with quiet():
            for _ in range(20):
                m.tick()
        self.assertEqual((len(game.calls), m.idle), (20, False))


class Machines(unittest.TestCase):
    def test_views(self):
        game, m = pair(["sm"])
        game.machine("mail.collect", run=2, phase="running", state="taking.side", beat=4,
                     pub={"keys": {"F": True}, "pulse": {"n": 1}})
        game.machine("mail.sort", run=1, phase="failed", end={"reason": "timeout", "detail": "no mail"})
        game.set("sm.mail.notes", "x")                                              # no machine: it has no phase
        self.assertEqual(m.machines(), ["mail.collect", "mail.sort"])
        collect, cal = m.machine("mail.collect"), m.machine("sm.mail.sort")
        self.assertEqual((collect.name, collect.path, collect.run, collect.phase, collect.state, collect.beat, collect.end),
                         ("mail.collect", "sm.mail.collect", 2, "running", "taking.side", 4, None))
        self.assertEqual((collect.running, collect.final, cal.running, cal.final), (True, False, False, True))
        self.assertEqual((collect.pub("keys"), collect.pub("pulse")["n"], collect.pub("x", 0)), ({"F": True}, 1, 0))
        self.assertEqual(cal.wait_end(), {"ok": True, "run": 1, "phase": "failed", "reason": "timeout",
                                          "detail": "no mail"})
        self.assertEqual(collect.wait_end(2, 0), {"ok": False, "run": 2, "timeout": True})
        self.assertEqual(collect.wait_end(1, 5), {"ok": False, "run": 2, "replaced": True})  # run 1 is long over


class LongAnswers(unittest.TestCase):
    """state.changes answers a page at a time (more: read on from its seq), and a value of more than ANSWER_BYTES
    comes as {cut: true, bytes} (from state.get {path} too; {prefix} gives it whole): FakeGame as the game (page=,
    cut_bytes= bring them about without that many bytes), the mirror reads every page and each such cell whole"""

    BIG = {"rows": ["x" * 20] * 5}                       # some 120 bytes on the wire

    def test_the_game_pages_and_cuts(self):
        game = lab.FakeGame(page=2, cut_bytes=50)
        for i in range(5):
            game.set(f"{COLLECT}.state", f"s{i}")
        first = game.call("lab.state.changes", {"since": 0})
        self.assertEqual(([r["seq"] for r in first["items"]], first["seq"], first["more"]), ([1, 2], 2, True))
        last = game.call("lab.state.changes", {"since": 4})
        self.assertEqual(([r["seq"] for r in last["items"]], last["seq"], "more" in last), ([5], 5, False))
        one = game.call("lab.state.changes", {"since": 0, "limit": 1})
        self.assertEqual(([r["seq"] for r in one["items"]], one["seq"]), ([1], 1))
        self.assertEqual(len(lab.FakeGame().call("lab.state.changes", {"since": 0})["items"]), 0)
        game.set("ui.big", self.BIG)
        rec = game.call("lab.state.changes", {"since": 5})["items"][0]
        self.assertEqual(rec["to"]["cut"], True)
        self.assertGreater(rec["to"]["bytes"], 50)
        self.assertTrue(lab.cut_mark(rec["to"]) and lab.may_be_cut(rec))
        self.assertTrue(lab.cut_mark(game.call("lab.state.get", {"path": "ui.big"})["value"]))
        self.assertEqual(game.call("lab.state.get", {"prefix": "ui.big"})["tree"], self.BIG)
        self.assertFalse(lab.cut_mark({"cut": True, "bytes": 3, "more": 1}) or lab.cut_mark({"cut": 1, "bytes": 3}))

    def test_a_catch_up_reads_every_page(self):
        """the last records of a run lie on the second page and none follows them: read on all the same"""
        game = lab.FakeGame(page=2)
        m = lab.Mirror([COLLECT], game.call, clock=game.clock)
        game.add(m)
        game.feed(m)
        game.begin("mail.collect", state="taking")
        m.tick()
        game.lose(4)                                                                # never come as items
        game.set(f"{COLLECT}.state", "sorting")
        game.set(f"{COLLECT}.state", "sending")
        game.finish("mail.collect", "done")
        base = len(game.calls)
        m._ask_soon()                                                               # (as after kit.ready)
        game.advance(5, step=1)
        self.assertEqual((m.get(f"{COLLECT}.phase"), m.get(f"{COLLECT}.end")), ("done", {"reason": "done"}))
        sinces = [a["since"] for a in game.asked("state.changes")[-(len(game.calls) - base):]]
        self.assertEqual(sinces, [3, 5])                                            # a page each, from its seq on
        self.assertEqual(m.seq, game.seq)

    def test_a_whole_read_reads_every_page(self):
        game = lab.FakeGame(page=1)
        m = lab.Mirror([COLLECT], game.call, clock=game.clock)
        game.begin("mail.collect", state="taking")
        real = game._cap_state_get
        game.answer("state.get", lambda a: (real(a), game.set(f"{COLLECT}.state", "sorting"),
                                            game.set(f"{COLLECT}.beat", 1))[0])   # two records while it reads
        m.tick()
        self.assertEqual((m.get(f"{COLLECT}.state"), m.get(f"{COLLECT}.beat")), ("sorting", 1))
        self.assertEqual(len(game.asked("state.changes")), 2)                      # one record a page

    def test_a_value_cut_in_the_changes_is_read_whole(self):
        game = lab.FakeGame(cut_bytes=50)
        m = lab.Mirror(["ui"], game.call, clock=game.clock)
        game.add(m)
        game.feed(m)
        game.set("ui.small", 1)
        m.tick()
        game.lose(1)
        game.set("ui.big", self.BIG)                                                # comes with the catch-up: cut
        game.set("ui.small", 2)                                                     # its prev shows the gap
        self.assertIsNone(m.get("ui.big"))                                          # marked, not the mark
        game.advance(2, step=0.25)
        self.assertEqual((m.get("ui.big"), m.get("ui.small"), m.rereads), (self.BIG, 2, 1))
        self.assertEqual(game.asked("state.get")[-2:], [{"path": "ui.big"}, {"prefix": "ui.big"}])

    def test_a_cell_the_game_cannot_give_whole_backs_off(self):
        """state.get {prefix} of a cut cell fails as well (more than WoWBridge answers): that cell alone waits longer
        each time (RETRY), and after the last step the mark is its value; the mirror itself is not stale for it"""
        game = lab.FakeGame(cut_bytes=50)
        m = lab.Mirror(["ui"], game.call, clock=game.clock)
        game.add(m)
        game.feed(m)
        game.set("ui.small", 1)
        m.tick()
        real = game._cap_state_get

        def get(a):
            if a.get("prefix") == "ui.big":
                raise lab.GameRefused("the answer is more than 256 KB", "failed")
            return real(a)
        game.answer("state.get", get)
        game.lose(1)
        game.set("ui.big", self.BIG)
        game.set("ui.small", 2)
        base = len(game.calls)
        with contextlib.redirect_stderr(io.StringIO()):
            game.advance(60, step=0.25)
        calls = len(game.calls) - base
        self.assertLessEqual(calls, 2 * len(lab.RETRY) + 4, calls)               # not 3 a second
        self.assertFalse(m.stale)
        with contextlib.redirect_stderr(io.StringIO()):
            game.advance(sum(lab.RETRY), step=1)
        self.assertTrue(lab.cut_mark(m.get("ui.big")))                            # the mark, as an older SDK left it
        self.assertEqual(m.get("ui.small"), 2)
        base = len(game.calls)
        with contextlib.redirect_stderr(io.StringIO()):
            game.advance(120, step=1)
        self.assertEqual([a for n, a in game.calls[base:] if n.endswith("state.get")
                          and "ui.big" in (a.get("path"), a.get("prefix"))], [])           # read no more


class BusEvent(unittest.TestCase):
    """kit.state, for those who read the bus"""

    def setUp(self):
        self.game, self.m = pair(feed=False, lease=0)
        self.game.event_sink(self.m.feed_event)

    def test_items(self):
        game, m = self.game, self.m
        game.machine("mail.collect", run=1, phase="running")
        self.assertEqual(game.events[0], {"epoch": 1, "items": [game.tree.records()[0]]})
        self.assertEqual(m.snapshot(COLLECT), {"run": 1, "phase": "running"})
        m.feed_event({"id": 9, "topic": "kit.state", "data": {"epoch": 1, "items": [
            {"seq": 3, "t": 0, "by": "x", "path": f"{COLLECT}.state", "to": "taking"}]}})   # as Client.events has it
        self.assertEqual(m.get(f"{COLLECT}.state"), "taking")
        for junk in (None, 3, {"data": 3}, {"epoch": 1}):
            m.feed_event(junk)

    def test_more(self):
        game, m = self.game, self.m
        game.set(f"{COLLECT}.run", 1)
        base = len(game.calls)
        game.set(f"{COLLECT}.pub.sender", {"points": ["x" * 100] * 80})             # too much for one event
        self.assertEqual(game.events[-1], {"epoch": 1, "seq": 2, "more": True})
        self.assertEqual(names(game, base), ["lab.state.changes"])                  # read by seq, at once
        self.assertEqual(len(m.get(f"{COLLECT}.pub.sender")["points"]), 80)

    def test_another_epoch(self):
        game, m = self.game, self.m
        game.machine("mail.collect", run=1, phase="running")
        infos = []
        m.on_sync(infos.append)
        game.reload()
        game.set(f"{COLLECT}.run", 1)
        self.assertEqual((m.epoch, infos[0]["reload"], infos[0]["ended"]), (2, True, ["mail.collect"]))


class FakeClient:
    """Client.call and Client.events over a FakeGame's kit.state events"""

    def __init__(self, game):
        self.game, self.queue, self.next, self.session, self.truncated = game, [], 0, "s1", False
        self.asked = []
        self.ready = False                                                          # a kit.ready to come with the next
        self.lock = threading.Lock()
        game.event_sink(self.put)

    def put(self, data):
        with self.lock:
            self.queue.append(data)

    def call(self, name, args=None, **kwargs):
        return self.game.call(name, args)

    def events(self, topics, since=-1, wait=25.0, limit=100):
        self.asked.append((topics, since))
        if not self.queue:
            time.sleep(0.005)                                                       # (a long-poll: no spinning)
        with self.lock:
            queued, self.queue = self.queue, []
        events = [{"id": self.next + i + 1, "topic": "kit.state", "data": d} for i, d in enumerate(queued)]
        if self.ready:
            events.append({"id": self.next + len(events) + 1, "topic": "kit.ready", "data": {"version": "0.10.5"}})
            self.ready = False
        self.next += len(events)
        out = {"events": events, "next": self.next, "truncated": self.truncated, "session": self.session}
        self.truncated = False
        return out


class FollowingAClient(unittest.TestCase):
    def test_the_pump(self):
        game = lab.FakeGame()
        client = FakeClient(game)
        m = lab.state.follow(client, [COLLECT], ticker=False, clock=game.clock, lease=0)
        self.assertIsNone(m.ticker)
        game.machine("mail.collect", run=1, phase="running")
        self.assertEqual(m.pump.step(), 2)
        self.assertEqual(m.snapshot(COLLECT), {"run": 1, "phase": "running"})
        self.assertEqual(client.asked, [(["kit.state", "kit.ready"], -1)])
        game.set(f"{COLLECT}.state", "taking")
        m.pump.step()
        self.assertEqual((client.asked[-1], m.get(f"{COLLECT}.state")), ((["kit.state", "kit.ready"], 2), "taking"))
        base = len(game.calls)
        game.lose(1)                                                                # an event the daemon left out
        game.set(f"{COLLECT}.state", "sorting")
        client.truncated = True
        m.pump.step()
        self.assertEqual((names(game, base), m.get(f"{COLLECT}.state")), (["lab.state.changes"], "sorting"))
        client.session = "s2"                                                       # another daemon
        m.pump.step()
        self.assertEqual(names(game, base), ["lab.state.changes"] * 2)
        m.close()

    def test_its_threads(self):
        game = lab.FakeGame()
        client = FakeClient(game)
        game.set(f"{COLLECT}.run", 1)
        m = lab.state.follow(client, [COLLECT], tick=0.01)                          # a real clock, two threads
        self.addCleanup(m.close)
        self.assertTrue(until(lambda: m.ready))                                     # the ticker read the game
        game.set(f"{COLLECT}.phase", "running")
        self.assertTrue(until(lambda: m.get(f"{COLLECT}.phase") == "running"))      # the long-poll brought it
        self.assertEqual(m.wait({"path": f"{COLLECT}.phase", "eq": "running"}, 5)["ok"], True)
        threading.Timer(0.05, lambda: game.set(f"{COLLECT}.phase", "done")).start()
        self.assertEqual(m.wait({"path": f"{COLLECT}.phase", "eq": "done"}, 10)["rec"]["to"], "done")
        m.close()
        self.assertIsNone(m.ticker._thread)

    def test_what_follow_takes(self):
        with self.assertRaises(TypeError):
            lab.state.follow(object(), [COLLECT])


class FollowingAnExtension(unittest.TestCase):
    """an extension hears state:<prefix> and asks with ext.call; ExtensionTest and FakeGame stand in"""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.ext = wk.Extension("act", folder=Path(tmp.name))
        self.clock = lab.FakeClock()
        self.m = lab.state.follow(self.ext, [COLLECT, "ui.window.MailFrame"], ticker=False, clock=self.clock)
        self.t = wk.ExtensionTest(self.ext)
        self.addCleanup(self.t.close)
        self.game = lab.FakeGame(self.t, clock=self.clock)

    def test_what_it_declares(self):
        self.assertEqual(self.ext.describe()["hears"], [{"entry": "state:sm.mail.collect"}, {"entry": "state:ui.window.MailFrame"}])
        self.assertEqual(self.t.check_description(), [])
        self.assertEqual(lab.hear_entries(["sm.mail.collect", "sm.mail", "ui.window.MailFrame", "ui.window.BankFrame",
                                           "act_game"]),
                         ["state:sm.mail.collect", "state:sm.mail", "state:ui.window.MailFrame",
                          "state:ui.window.BankFrame", "state:act_game"])
        with self.assertRaises(ValueError):
            lab.hear_entries(["ui..window"])

    def test_before_initialize_then_the_first_read(self):
        self.m.tick()                                                               # ext.call cannot work yet:
        self.assertEqual((self.m.ready, self.m.stale, self.m.error, self.t.calls), (False, False, None, []))
        self.t.initialize()                                                         # nothing asked, nothing failed
        self.game.machine("mail.collect", run=1, phase="running")                   # (its record brings the read)
        self.assertEqual((self.m.ready, self.m.stale), (True, False))
        self.assertEqual([c["cap"] for c in self.t.calls],
                         ["lab.state.watch", "lab.state.get", "lab.state.get", "lab.state.changes"])
        self.assertEqual(self.t.calls[0]["args"], {"prefixes": [COLLECT, "ui.window.MailFrame"], "seconds": 43200.0,
                                                   "who": self.m.who})
        self.assertRegex(self.m.who, r"^act\.\d+$")                                # the extension's id and a number
        self.assertEqual(self.m.snapshot(COLLECT), {"run": 1, "phase": "running"})

    def test_the_link_up_wakes_one_that_gave_up_asking(self):
        """the game was away for long, its machines do not run when it is back: no record comes for hours, and an
        extension cannot ask the link's state; the workshop's link notification has it asked at the next tick"""
        self.game.machine("mail.collect", run=1, phase="running")
        self.assertTrue(self.m.ready)
        self.game.down = True
        with quiet():
            for _ in range(lab.AWAY_TRIES):
                self.m.resync()
        self.assertEqual((self.m.idle, self.m.stale), (True, True))
        self.game.down = None
        self.clock.advance(100.0)
        base = len(self.t.calls)
        self.m.tick()
        self.assertEqual((len(self.t.calls), self.m.idle), (base, True))            # 900 s are not over: not asked
        self.t.link_up(8)
        self.assertFalse(self.m.idle)
        self.m.tick()
        self.assertGreater(len(self.t.calls), base)
        self.assertEqual((self.m.stale, self.m.get(f"{COLLECT}.run")), (False, 1))
        self.t.link_up(9)                                                           # one that reads well: nothing asked
        base = len(self.t.calls)
        self.m.tick()
        self.assertEqual(len(self.t.calls), base)

    def test_records_come_as_heard_items(self):
        self.game.machine("mail.collect", run=1, phase="running", pub={"keys": {"F": True}})
        self.game.set("ui.window.MailFrame.open", True)
        self.game.set("ui.window.BankFrame.open", True)                             # heard (state:ui.window), left out
        self.game.set("ui.popup", "x")                                              # not heard at all
        self.assertEqual(self.m.snapshot(), {"sm": {"mail": {"collect": {"run": 1, "phase": "running",
                                                                      "pub": {"keys": {"F": True}}}}},
                                             "ui": {"window": {"MailFrame": {"open": True}}}})
        self.assertTrue(self.m.wait({"all": [{"path": "ui.window.MailFrame.open", "eq": True},
                                             {"path": f"{COLLECT}.phase", "eq": "running"}]}, 0)["ok"])

    def test_the_notification_as_the_workshop_sends_it(self):
        self.t.initialize()
        self.m.tick()
        rec = {"seq": 1, "t": 5.0, "by": "start", "path": f"{COLLECT}.phase", "to": "running"}
        self.t.notify("heard", {"entry": "state:sm.mail.collect",                   # as WuxianKit sends it: flat
                                "item": dict(rec, id=7, source="state", time=1, epoch=1, prev=0)})
        self.t.notify("heard", {"entry": "state:sm.mail.collect",                   # a record in the item's data: too
                                "item": {"source": "state", "time": 1,
                                         "data": dict(rec, seq=2, path=f"{COLLECT}.state", to="taking")}})
        self.t.settle()
        self.assertEqual(self.m.snapshot(COLLECT), {"phase": "running", "state": "taking"})
        self.assertEqual(self.m.records(COLLECT)[0], rec)                           # the core's own fields left out

    def test_the_game_is_away(self):
        self.t.initialize()
        self.game.down = True
        with quiet():
            self.m.tick()
            self.assertEqual((self.m.ready, self.m.stale), (False, True))
            self.assertIn("the game is away", self.m.error)                         # ExtensionError, reason down
            self.game.down = None
            self.game.advance(1.0)
            self.m.tick()
        self.assertTrue(self.m.ready)

    def test_an_answer_function_that_raises_is_an_error_of_the_call(self):
        self.t.answer("x.y", lambda args: 1 / 0)
        self.t.initialize()
        with self.assertRaises(wk.ExtensionError) as cm:
            self.ext.call("x.y")
        self.assertIn("ZeroDivisionError", cm.exception.message)
        self.game.down = True
        with self.assertRaises(wk.ExtensionError) as cm:
            self.ext.call("lab.state.get", {"path": "a.b"})
        self.assertEqual(cm.exception.reason, "down")

    def test_the_other_capabilities(self):
        self.t.initialize()
        remote = lab.Game.of(self.ext)
        self.game.machine("mail.collect", run=2, phase="done", state="taking", end={"reason": "done"})
        self.assertEqual(remote.get(f"{COLLECT}.phase"), {"value": "done", "seq": 4})       # as the game answers
        self.assertEqual(remote.get(f"{COLLECT}.beat"), {"none": True, "seq": 4})
        self.assertEqual(remote.get(prefix="sm.mail"), {"seq": 4, "tree": {"collect": {
            "run": 2, "phase": "done", "state": "taking", "end": {"reason": "done"}}}})
        self.assertEqual(remote.get(prefix="sm.nothing"), {"tree": [], "seq": 4})           # (an empty Lua table)
        self.assertEqual((remote.cell(f"{COLLECT}.phase"), remote.cell(f"{COLLECT}.beat"), remote.cell(f"{COLLECT}.beat", 0)),
                         ("done", None, 0))
        self.assertEqual((remote.branch("sm.mail")["collect"]["run"], remote.branch("sm.nothing")), (2, {}))
        row = remote.machines()[0]
        self.assertEqual({k: row[k] for k in ("machine", "run", "phase", "state", "reason")},
                         {"machine": "mail.collect", "run": 2, "phase": "done", "state": "taking", "reason": "done"})
        self.assertEqual({k: remote.status("mail.collect")[k] for k in ("machine", "run", "seq")},
                         {"machine": "mail.collect", "run": 2, "seq": 4})
        asked = len(self.game.calls)
        with self.assertRaises(RuntimeError):                                       # an extension hears no bus event:
            remote.wait_end("mail.collect", run=2)                                  # a wait it cannot see through is
        with self.assertRaises(RuntimeError):                                       # refused, nothing asked
            remote.wait({"path": f"{COLLECT}.phase", "eq": "done"})
        self.assertEqual(len(self.game.calls), asked)
        self.assertEqual(remote.wait_end("mail.collect", run=2, block=False)["ended"], True)  # as it came
        self.assertEqual(remote.wait({"path": f"{COLLECT}.phase", "eq": "x"}, block=False),
                         {"wait": 1, "seq": 4, "epoch": 1})
        self.game.begin("mail.collect", "taking")
        self.assertEqual(remote.post("mail.collect", 3, "halted", {"why": "link"}), {"run": 3, "phase": "running"})
        self.assertEqual(self.game.posts, [{"machine": "mail.collect", "run": 3, "event": "halted",
                                            "data": {"why": "link"}}])
        self.assertEqual(remote.pause("mail.collect"), {"run": 3, "phase": "paused"})
        self.assertEqual(remote.resume("mail.collect", 3)["steps"][0]["result"], {"run": 3, "phase": "running"})
        self.assertEqual(remote.cancel("mail.collect", run=3), {"run": 3, "phase": "cancelled"})
        self.assertEqual([n for n, _ in self.game.calls[-3:]], ["lab.sm.pause", "lab.sm.resume", "lab.sm.cancel"])
        self.assertEqual(self.game.asked("sm.cancel"), [{"machine": "mail.collect", "run": 3}])
        self.assertEqual(self.game.tree.get(f"{COLLECT}.end"), {"reason": "cancelled", "detail": "agent"})
        with self.assertRaises(wk.ExtensionError) as cm:                            # what the game refuses: its words
            remote.pause("mail.collect")
        self.assertIn("mail.collect is not running", cm.exception.message)
        with self.assertRaises(wk.ExtensionError):
            self.ext.call("lab.sm.nothing")

    def test_the_guides_example(self):
        """data/local-extension.md, The state layer: its Python example runs against FakeGame"""
        text = GUIDE.read_text(encoding="utf-8")
        self.assertIn("### The state layer (preview)", text)
        code = next(b for b in re.findall(r"```python\n(.*?)```", text, re.S) if "lab.state.follow(ext" in b)
        module = type(sys)("guide_state_example")
        with mock.patch.dict(sys.modules, {"wuxiankit": wk}):
            exec(compile(code, "local-extension.md", "exec"), module.__dict__)
        self.addCleanup(module.mail.close)
        self.assertTrue(module.mail.ticker._thread.is_alive())                      # as it runs for real
        t = wk.ExtensionTest(module.ext)
        self.addCleanup(t.close)
        game = lab.FakeGame(t)
        game.take(module.mail)                                                      # the test's: no thread, its clock
        self.assertIsNone(module.mail.ticker._thread)
        self.assertIs(module.mail.clock, game.clock)
        self.assertEqual(t.check_description(), [])
        self.assertEqual(module.ext.describe()["hears"], [{"entry": "state:sm.mail_game.collect"}])
        game.machine("mail_game.collect", run=1, phase="running", state="taking", pub={"want": {"count": 3}})
        self.assertEqual(t.call("status"), {"phase": "running", "state": "taking", "want": {"count": 3}})
        game.machine("mail_game.collect", phase="failed", end={"reason": "blocked", "detail": "bags full"})
        self.assertEqual(t.call("collected", {"seconds": 5}), {"ok": True, "run": 1, "phase": "failed",
                                                               "reason": "blocked", "detail": "bags full"})
        game.advance(34561.0)                                                       # taken: advance ticks it
        self.assertEqual([c["cap"] for c in t.calls][-1], "lab.state.watch")        # (the watch's renewal)
        for word in ("lab.PREFIX", "lab.sm.Machine", "lab.sm.Executor", "lab.FakeGame", "kit.state", "reload",
                     "lab.Game.of(ext)", "prev", "epoch", "cut: true", "kit.state.waited", "game.begin("):
            self.assertIn(word, text)

    def test_closed_it_hears_reads_and_renews_nothing(self):
        """follow()'s ext.on stays with the extension: what it still hears after close() is dropped"""
        self.t.initialize()
        self.game.machine("mail.collect", run=1, phase="running")
        self.assertTrue(self.m.ready)
        self.m.close()
        asked = len(self.t.calls)
        self.game.lose(1)
        self.game.set(f"{COLLECT}.phase", "lost")
        self.game.set(f"{COLLECT}.state", "x" * 600)                                # a gap, then a cut value
        self.game.reload()
        self.game.set(f"{COLLECT}.run", 2)                                          # another epoch
        self.t.settle()
        for _ in range(4):
            self.clock.advance(300.0)                                               # renewals were due
            self.m.tick()
        self.assertFalse(self.m.resync(full=True))
        self.assertEqual((len(self.t.calls), self.m.snapshot(COLLECT)), (asked, {"run": 1, "phase": "running"}))

    def test_with_its_ticker_and_the_real_clock(self):
        ext = wk.Extension("live", folder=self.ext.folder)
        m = lab.state.follow(ext, [COLLECT], tick=0.01)
        self.addCleanup(m.close)
        t = wk.ExtensionTest(ext)
        self.addCleanup(t.close)
        game = lab.FakeGame(t)
        game.tree.set(f"{COLLECT}.run", 7)                                          # (there before it reads)
        time.sleep(0.05)                                                            # ticks before initialize:
        self.assertEqual((t.calls, m.error), ([], None))                            # they ask nothing
        t.initialize()
        self.assertTrue(until(lambda: m.ready))
        self.assertEqual(m.get(f"{COLLECT}.run"), 7)
        box = []
        waiter = threading.Thread(target=lambda: box.append(m.machine("mail.collect").wait_end(7, 30)), daemon=True)
        waiter.start()
        game.machine("mail.collect", phase="running")
        game.machine("mail.collect", phase="done", end={"reason": "done", "result": {"at": "home"}})
        waiter.join(10)
        self.assertEqual(box, [{"ok": True, "run": 7, "phase": "done", "reason": "done",
                                "result": {"at": "home"}}])

    def test_the_ticker(self):
        ticks = []
        ticker = lab.Ticker(0.01)
        ticker.add(lambda: ticks.append(1))
        ticker.add(lambda: 1 / 0)                                                   # one that raises: the rest go on
        with quiet():
            ticker.start()
            self.assertTrue(until(lambda: len(ticks) >= 3))
            ticker.stop()
        n = len(ticks)
        time.sleep(0.05)
        self.assertEqual(len(ticks), n)


if __name__ == "__main__":
    unittest.main()
