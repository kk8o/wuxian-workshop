"""wuxiankit.lab against the game as WuxianKit really answers (Core/State/Out.lua, Machine.lua; FakeGame stands in and
answers alike: tests/local/test_lab_kit.py runs the same paths against WuxianKit itself): state.get's {value, seq},
{none, seq} and {tree, seq}; the item of the source `state`, flat, with epoch and prev (a gap is read before the record
is taken; a prev counted by a wider entry; an entry that counts anew); a record whose value was cut is read again; an
empty table that came as []; state.watch's who; the game's own waits seen through (kit.state.waited is listened for
before the wait is asked, or the wait asks again without it; a reload ends it); a condition as the game takes it; an
executor between two runs (the last run's keys are not pressed, the new run's first pulse is one though it reads like
the last). The clock is fake: nothing sleeps."""
import contextlib
import io
import unittest

from tests.sdk.test_sdk import load_sdk

wk = load_sdk()
lab = wk.lab
DRIVE = "sm.act.drive"


def quiet():
    return contextlib.redirect_stderr(io.StringIO())


def names(game, since=0):
    return [name for name, _ in game.calls[since:]]


class AsTheGameAnswers(unittest.TestCase):
    """FakeGame's shapes are WuxianKit's (impl-k5b section 2)"""

    def setUp(self):
        self.game = lab.FakeGame()

    def test_get(self):
        game = self.game
        game.begin("act.drive", "walking", pub={"keys": {}})
        self.assertEqual(game.call("lab.state.get", {"path": f"{DRIVE}.phase"}), {"value": "running", "seq": 4})
        self.assertEqual(game.call("lab.state.get", {"path": f"{DRIVE}.end"}), {"none": True, "seq": 4})
        self.assertEqual(game.call("lab.state.get", {"path": f"{DRIVE}.pub.keys"}), {"value": [], "seq": 4})
        self.assertEqual(game.call("lab.state.get", {"prefix": DRIVE}),
                         {"tree": {"run": 1, "phase": "running", "state": "walking", "pub": {"keys": []}}, "seq": 4})
        self.assertEqual(game.call("lab.state.get", {"prefix": "ui"}), {"tree": [], "seq": 4})     # an empty branch
        self.assertEqual(game.call("lab.state.get", {"prefix": f"{DRIVE}.end"}), {"seq": 4})       # a cell: no tree
        self.assertEqual(game.call("lab.state.get", {"prefix": ""})["tree"]["sm"]["act"]["drive"]["run"], 1)
        with self.assertRaises(lab.GameRefused):
            game.call("lab.state.get", {})
        self.assertEqual((lab.value_in({"value": [], "seq": 4}), lab.value_in({"none": True, "seq": 4}, 0),
                          lab.tree_in({"tree": {"a": 1}, "seq": 1}), lab.tree_in({"seq": 1})), ([], 0, {"a": 1}, None))

    def test_a_batch_is_numbered_by_its_paths_and_an_item_is_the_record_itself(self):
        game, items = self.game, []
        game.sink(items.append, [DRIVE])
        game.begin("act.drive", "walking", beat=True, pub={"keys": {"W": True}}, by="proposal")
        self.assertEqual([i["path"][len(DRIVE) + 1:] for i in items], ["beat", "phase", "pub.keys", "run", "state"])
        first = items[0]
        self.assertEqual({k: first[k] for k in ("id", "source", "seq", "by", "path", "to", "batch", "epoch", "prev")},
                         {"id": 1, "source": "state", "seq": 1, "by": "proposal", "path": f"{DRIVE}.beat", "to": 0,
                          "batch": 1, "epoch": 1, "prev": 0})
        self.assertNotIn("data", first)
        self.assertEqual([i["prev"] for i in items], [0, 1, 2, 3, 4])               # nothing missing between
        self.assertEqual({i["batch"] for i in items}, {1})
        game.finish("act.drive", "done", detail="arrived", pub={"keys": {}})
        self.assertEqual([(i["path"][len(DRIVE) + 1:], i["to"]) for i in items[5:]],
                         [("end", {"reason": "done", "detail": "arrived"}), ("phase", "done"), ("pub.keys", [])])

    def test_a_new_run_takes_away_what_the_last_one_left(self):
        game = self.game
        self.assertEqual(game.begin("act.drive", "walking", beat=True, pub={"keys": {"W": True}, "pulse": {"n": 1}}), 1)
        game.finish("act.drive", "failed", "blocked", "a wall")
        self.assertEqual(game.tree.get(f"{DRIVE}.pub.keys"), {"W": True})           # (its exit did not clean up)
        self.assertEqual(game.begin("act.drive", "walking", pub={"pulse": {"n": 1}}), 2)
        self.assertEqual(game.tree.snapshot(DRIVE), {"run": 2, "phase": "running", "state": "walking",
                                                     "pub": {"pulse": {"n": 1}}})
        gone = [r["path"][len(DRIVE) + 1:] for r in game.tree.records(DRIVE) if r.get("gone")]
        self.assertEqual(gone, ["beat", "end", "pub.keys"])                         # no record of the pulse: it reads
        game.begin("act.drive", "walking")                                          # the same; a restart: the run
        self.assertEqual([(r["path"][len(DRIVE) + 1:], r.get("to")) for r in game.tree.records(DRIVE)[-6:-3]],
                         [("end", {"reason": "replaced"}), ("phase", "cancelled"), ("end", None)])   # under way ends

    def test_changes(self):
        game = self.game
        game.set(f"{DRIVE}.run", 1)
        game.set("ui.popup", "x")
        got = game.call("lab.state.changes", {"since": 0, "prefixes": [DRIVE]})
        self.assertEqual((got["seq"], got["epoch"], [r["path"] for r in got["items"]], "reset" in got),
                         (2, 1, [f"{DRIVE}.run"], False))
        self.assertTrue(game.call("lab.state.changes", {"since": 9})["reset"])      # a seq of another session
        self.assertEqual(len(game.call("lab.state.changes", {"since": 2, "epoch": 7})["items"]), 2)   # ... from 0
        game.forget()
        self.assertEqual(game.call("lab.state.changes", {"since": 0})["lost"], 1)   # a count, as the game's

    def test_watch(self):
        game = self.game
        self.assertEqual(game.call("lab.state.watch", {"prefixes": ["sm", "ui"], "who": "me"}), {"seq": 0, "epoch": 1})
        game.call("lab.state.watch", {"prefixes": ["sm"], "seconds": 9000})
        self.assertEqual(game.leases, {"me": {"sm": 120.0, "ui": 120.0}, "": {"sm": 600.0}})
        game.call("lab.state.watch", {"prefixes": ["sm"], "seconds": 0})            # the shared one given back
        self.assertEqual(game.leases, {"me": {"sm": 120.0, "ui": 120.0}, "": {}})   # mine is still mine

    def test_an_extensions_entries_count_as_the_game_merges_them(self):
        ext = wk.Extension("act")
        got = []
        ext.on("state:sm.act.drive")(lambda item: got.append(("drive", item["seq"], item["prev"])))
        ext.on("state:sm.act")(lambda item: got.append(("act", item["seq"], item["prev"])))
        t = wk.ExtensionTest(ext)
        self.addCleanup(t.close)
        game = lab.FakeGame(t)
        game.set("sm.act.turn.run", 1)
        game.set(f"{DRIVE}.run", 1)
        self.assertEqual(got, [("act", 1, 0), ("drive", 2, 1), ("act", 2, 1)])      # one entry: state:sm.act


class TheGamesWaits(unittest.TestCase):
    def setUp(self):
        self.game = lab.FakeGame()
        self.game.begin("act.drive", "walking")
        self.until = {"path": f"{DRIVE}.phase", "eq": "done"}

    def waited(self):
        return [data for topic, data in self.game.bus if topic == lab.WAITED_EVENT]

    def test_the_capability_as_it_answers(self):
        game = self.game
        self.assertEqual(game.call("lab.state.wait", {"until": {"path": f"{DRIVE}.phase", "eq": "running"}}),
                         {"ok": True, "seq": 3})
        self.assertEqual(game.call("lab.state.wait", {"until": self.until, "fail": {"path": f"{DRIVE}.run", "eq": 1}}),
                         {"ok": False, "seq": 3})
        self.assertEqual(game.call("lab.state.wait", {"until": self.until}), {"wait": 1, "seq": 3})
        game.finish("act.drive")
        self.assertEqual(self.waited(), [])                                         # nobody listened: nothing sent
        game.listen(lab.WAITED_EVENT)
        game.begin("act.drive", "walking")
        self.assertEqual(game.call("lab.state.wait", {"until": self.until, "timeout": 5}), {"wait": 2, "seq": 8})
        self.assertEqual(game.call("lab.state.wait", {"until": self.until, "timeout": 2})["wait"], 3)
        game.advance(2.0)
        game.finish("act.drive", "failed", "blocked")                               # (not what they wait for)
        game.advance(10.0)
        self.assertEqual([{k: d.get(k) for k in ("wait", "ok", "timeout", "epoch")} for d in self.waited()],
                         [{"wait": 3, "ok": False, "timeout": True, "epoch": 1},    # each at its own time
                          {"wait": 2, "ok": False, "timeout": True, "epoch": 1}])
        with self.assertRaises(lab.GameRefused) as cm:
            game.call("lab.state.wait", {"until": {"path": "a b", "eq": 1}})
        self.assertTrue(cm.exception.message.startswith("until: "), cm.exception.message)
        with self.assertRaises(lab.GameRefused) as cm:
            game.call("lab.state.wait", {"until": self.until, "fail": {"all": []}})
        self.assertTrue(cm.exception.message.startswith("fail: "))

    def test_a_machines_wait(self):
        game = self.game
        game.listen(lab.WAITED_EVENT)
        self.assertEqual(game.call("lab.sm.wait", {"machine": "act.drive", "timeout": 60}), {"wait": 1, "seq": 3})
        game.finish("act.drive", "done", detail="arrived", result={"at": "home"})
        told = self.waited()[0]
        self.assertEqual({k: told[k] for k in told if k != "seq"},
                         {"wait": 1, "ok": True, "epoch": 1, "machine": "act.drive", "run": 1, "phase": "done",
                          "reason": "done", "detail": "arrived", "result": {"at": "home"}})
        self.assertEqual(game.call("lab.sm.wait", {"machine": "act.drive"}),
                         {"ended": True, "machine": "act.drive", "run": 1, "phase": "done", "reason": "done",
                          "detail": "arrived", "result": {"at": "home"}})
        for args, words in (({"machine": "act.fly"}, "no machine act.fly"),
                            ({"machine": "act.drive", "run": 2}, "has no run 2 yet")):
            with self.assertRaises(lab.GameRefused) as cm:
                game.call("lab.sm.wait", args)
            self.assertIn(words, cm.exception.message)
        game.begin("act.drive", "walking")
        with self.assertRaises(lab.GameRefused) as cm:
            game.call("lab.sm.wait", {"machine": "act.drive", "run": 1})
        self.assertIn("is over and not kept", cm.exception.message)
        game.call("lab.sm.wait", {"machine": "act.drive"})
        game.begin("act.drive", "walking")                                          # a restart takes its place
        self.assertEqual({k: self.waited()[-1][k] for k in ("ok", "run", "phase", "reason")},
                         {"ok": True, "run": 2, "phase": "cancelled", "reason": "replaced"})

    def test_a_reload_ends_them_without_a_word(self):
        game = self.game
        game.listen(lab.WAITED_EVENT)
        game.call("lab.state.wait", {"until": self.until})
        game.reload()
        game.advance(60.0)
        self.assertEqual(self.waited(), [])
        game.begin("act.drive", "walking")
        self.assertEqual(game.call("lab.state.wait", {"until": self.until})["wait"], 1)     # counted anew


class SeenThrough(unittest.TestCase):
    """Game.wait and Game.wait_end: the game's wait to its end"""

    def setUp(self):
        self.game = lab.FakeGame()
        self.game.begin("act.drive", "walking")
        self.until = {"path": f"{DRIVE}.phase", "eq": "done"}
        self.client = lab.Game(self.game.call, self.game.events_of, clock=self.game.clock)       # as a Client's
        self.local = lab.Game(self.game.call, clock=self.game.clock)                             # an extension's

    def later(self, seconds, fn):
        """fn() once the game's clock is that many seconds on (what happens in the game while someone waits)"""
        due, done = self.game.clock.now() + seconds, []

        class Thing:
            def tick(_):
                if not done and self.game.clock.now() >= due:
                    done.append(1)
                    fn()
        self.game.add(Thing())

    def test_it_listens_first_then_asks(self):
        order = []
        events = self.game.events_of
        game = lab.Game(lambda name, args: order.append(name) or self.game.call(name, args),
                        lambda *a: order.append("events") or events(*a), clock=self.game.clock)
        self.later(3.0, lambda: self.game.finish("act.drive", "done", detail="arrived"))
        got = game.wait(self.until, 30)
        self.assertEqual(order[:3], ["events", "lab.state.wait", "lab.state.changes"])      # (changes: its epoch)
        self.assertEqual((got["ok"], got["rec"]["path"], got["rec"]["to"], got["epoch"]),
                         (True, f"{DRIVE}.phase", "done", 1))
        self.assertNotIn("wait", got)
        self.assertEqual(self.game.clock.now(), 3.0)
        self.assertEqual(self.game.asked("state.wait"), [{"until": self.until, "timeout": 30.0}])

    def test_as_it_is_asked_and_the_timeout(self):
        self.assertEqual(self.client.wait({"path": f"{DRIVE}.phase", "eq": "running"}), {"ok": True, "seq": 3})
        got = self.client.wait(self.until, 4)
        self.assertEqual((got["ok"], got["timeout"], self.game.clock.now()), (False, True, 4.0))
        self.later(1.0, lambda: self.game.begin("act.drive", "walking"))
        got = self.client.wait(self.until, 9, fail={"path": f"{DRIVE}.run", "gt": 1})
        self.assertEqual((got["ok"], got.get("timeout"), got["rec"]["path"]), (False, None, f"{DRIVE}.run"))
        self.assertEqual(self.client.wait(self.until, block=False), {"wait": 3, "seq": self.game.seq})

    def test_a_condition_as_it_is_written_here_goes_as_the_game_reads_it(self):
        cond = {"all": [(f"{DRIVE}.phase", {"eq": "done"}), {"none": [{"path": f"{DRIVE}.run", "gt": 1},
                                                                       {"1": f"{DRIVE}.beat", "has": True}]}]}
        self.client.wait(cond, 1, fail=lab.Cond({"none": {"path": f"{DRIVE}.run", "has": True}}))
        asked = self.game.asked("state.wait")[0]
        self.assertEqual(asked["until"], {"all": [{"path": f"{DRIVE}.phase", "eq": "done"}, {"none": {"any": [
            {"path": f"{DRIVE}.run", "gt": 1}, {"path": f"{DRIVE}.beat", "has": True}]}}]})
        self.assertEqual(asked["fail"], {"none": {"path": f"{DRIVE}.run", "has": True}})
        self.assertEqual(lab.Cond.wire({"path": "a.b", "near": 1.5, "within": 0.1}),
                         {"path": "a.b", "near": 1.5, "within": 0.1})
        self.assertTrue(lab.Cond({"none": {"path": "a.b", "eq": 1}}).holds({"a": {"b": 2}}))    # the game's none
        with self.assertRaises(ValueError):
            self.client.wait({"path": "a b", "eq": 1})                              # refused here: nothing is asked

    def test_longer_than_the_game_waits(self):
        self.later(200.0, lambda: self.game.finish("act.drive"))
        got = self.client.wait(self.until, 300)
        self.assertEqual((got["ok"], self.game.clock.now()), (True, 200.0))
        asked = self.game.asked("state.wait")
        self.assertEqual([a["timeout"] for a in asked], [120.0, 180.0 - 60.0])      # 120 at most, then what is left
        self.assertEqual(asked[1]["since"], 3)                                      # what came between counts

    def test_the_game_reloaded(self):
        self.later(2.0, self.game.reload)
        self.later(3.0, lambda: self.game.begin("act.drive", "walking"))
        got = self.client.wait(self.until, 20)
        self.assertEqual((got["ok"], got["reload"]), (False, True))
        self.assertLess(self.game.clock.now(), 20.0)                                # not at its timeout: when it shows

    def test_its_end_never_comes(self):
        """the event was lost on the way: after the wait's own time the game is asked how it is"""
        self.game.events_of = None
        lost = lab.Game(self.game.call, lambda topics, since, wait: (self.game.advance(wait) or
                                                                     {"events": [], "next": 0}),
                        clock=self.game.clock)
        self.later(5.0, lambda: self.game.finish("act.drive"))
        got = lost.wait(self.until, 10)
        self.assertEqual((got["ok"], self.game.asked("state.wait")[-1]["timeout"]), (True, 0))

    def test_without_events_it_refuses(self):
        """an extension hears no bus event: asking again and again would use up the game's mailbox, so the wait is
        refused before anything is asked, and the error names the mirror's wait that answers here"""
        before = len(self.game.calls)
        with self.assertRaisesRegex(RuntimeError, r"mirror\.wait\(cond\)"):
            self.local.wait(self.until, 30)
        with self.assertRaisesRegex(RuntimeError, r"machine\(name\)\.wait_end\(\)"):
            self.local.wait_end("act.drive", timeout=30)
        self.assertEqual(len(self.game.calls), before)                             # nothing was asked of the game
        self.assertEqual(self.local.wait(self.until, block=False), {"wait": 1, "seq": self.game.seq})   # as it came
        self.assertEqual(self.waited_sent(), [])                                    # nobody listened, none was sent

    def test_events_that_cannot_be_read_refuse_too(self):
        def broken(topics, since, wait):
            raise ConnectionError("no bus")
        game = lab.Game(self.game.call, broken, clock=self.game.clock)
        with self.assertRaisesRegex(RuntimeError, "no bus"):
            game.wait(self.until, 5)
        self.assertEqual(self.game.asked("state.wait"), [])

    def waited_sent(self):
        return [data for topic, data in self.game.bus if topic == lab.WAITED_EVENT]

    def test_a_machines_end(self):
        self.later(4.0, lambda: self.game.finish("act.drive", "failed", "blocked", "a wall"))
        got = self.client.wait_end("act.drive", timeout=60)
        self.assertEqual({k: got[k] for k in ("ok", "machine", "run", "phase", "reason", "detail")},
                         {"ok": True, "machine": "act.drive", "run": 1, "phase": "failed", "reason": "blocked",
                          "detail": "a wall"})
        self.assertEqual(self.game.asked("sm.wait")[0], {"machine": "act.drive", "run": 1, "timeout": 60.0})
        self.assertEqual(self.client.wait_end("act.drive"),                         # over already: as it is asked
                         {"ok": True, "machine": "act.drive", "run": 1, "phase": "failed", "reason": "blocked",
                          "detail": "a wall"})
        self.game.begin("act.drive", "walking")
        got = self.client.wait_end("act.drive", 2, timeout=3)
        self.assertEqual((got["ok"], got["timeout"], got["run"], "phase" in got), (False, True, 2, False))
        self.later(1.0, lambda: self.game.finish("act.drive"))
        self.assertEqual(self.client.wait_end("act.drive", timeout=30)["phase"], "done")
        with self.assertRaises(lab.GameRefused):
            self.client.wait_end("act.fly")

    def test_of(self):
        class Client:
            def call(self, name, args=None):
                return {"name": name}

            def events(self, topics, since=-1, wait=25.0):
                return {"events": [], "next": 7, "why": (topics, since, wait)}

        game = lab.Game.of(Client())
        self.assertEqual(game.status("a.b"), {"name": "lab.sm.status"})
        self.assertEqual(game.events("kit.state.waited", -1, 0)["why"], ("kit.state.waited", -1, 0))
        self.assertIs(lab.Game.of(game), game)
        with self.assertRaises(TypeError):
            lab.Game.of(object())


class WhatAnItemBrings(unittest.TestCase):
    def test_record_of(self):
        item = {"id": 9, "source": "state", "time": 1700000000, "seq": 5.0, "t": 12.5, "by": "beat",
                "path": f"{DRIVE}.beat", "to": 3, "epoch": 1700000001, "prev": 4.0}
        self.assertEqual(lab.state.record_of(item), ({"seq": 5, "t": 12.5, "by": "beat", "path": f"{DRIVE}.beat",
                                                      "to": 3}, 1700000001, 4))
        rec = {"seq": 6, "t": 1.0, "path": "a.b", "gone": True}
        self.assertIs(lab.state.record_of(rec)[0], rec)                             # a bare record: itself
        self.assertEqual(lab.state.record_of({"source": "state", "data": rec, "epoch": 2, "prev": 5}), (rec, 2, 5))
        self.assertEqual(lab.state.record_of(dict(item, cut=True))[0]["cut"], True)
        for bad in (None, {"path": "a.b"}, {"seq": "x", "path": "a.b"}, {"seq": 1, "path": ""}):
            self.assertEqual(lab.state.record_of(bad), (None, None, None))

    def test_may_be_cut(self):
        whole = {"seq": 1, "path": "a.b", "to": {"text": "x" * 400, "list": [1, {"deep": {"er": 1}}]}}
        self.assertFalse(lab.may_be_cut(whole))
        self.assertTrue(lab.may_be_cut(dict(whole, cut=True)))                      # the core says so
        self.assertTrue(lab.may_be_cut({"seq": 1, "path": "a.b", "to": "x" * 500 + "…"}))      # where the core cuts
        self.assertFalse(lab.may_be_cut({"seq": 1, "path": "a.b", "to": "x" * 500}))           # (it would end in …)
        self.assertTrue(lab.may_be_cut({"seq": 1, "path": "a.b", "to": {"s": "啊" * 166 + "…"}}))    # 498 bytes: one
        self.assertFalse(lab.may_be_cut({"seq": 1, "path": "a.b", "to": "啊" * 160 + "…"}))    # more would not fit
        self.assertFalse(lab.may_be_cut({"seq": 1, "path": "a.b", "to": "and so on…"}))        # its own words
        self.assertTrue(lab.may_be_cut({"seq": 1, "path": "a.b", "to": {"a": {"b": {"c": {"d": {}}}}}}))
        self.assertFalse(lab.may_be_cut({"seq": 1, "path": "a.b", "to": {"a": {"b": {"c": 1}}}}))
        self.assertTrue(lab.may_be_cut({"seq": 1, "path": "a.b", "to": {"a": "<table>"}}))     # an older WoWBridge
        self.assertTrue(lab.may_be_cut({"seq": 1, "path": "a.b", "note": {"text": "y" * 500 + "…"}}))
        self.assertFalse(lab.may_be_cut({"seq": 1, "path": "a.b", "gone": True}))

    def test_an_item_as_the_core_lets_it_go(self):
        rec = {"seq": 7, "path": "a.b", "by": "x", "to": {"say": "路" * 300, "n": 1}}
        sent = lab.item_as_sent(dict(rec, id=1, source="state", epoch=1, prev=6))
        self.assertEqual((sent["to"]["say"], sent["to"]["n"], "cut" in sent), ("路" * 166 + "…", 1, False))
        big = lab.item_as_sent(dict(rec, to={"steps": [{"n": i, "note": "x" * 40} for i in range(40)]}, prev=6, epoch=1))
        self.assertEqual(big, {"seq": 7, "path": "a.b", "by": "x", "prev": 6, "epoch": 1, "cut": True})   # no `to` at all
        texts = lab.item_as_sent(dict(rec, to={k: k * 900 for k in "abcd"}))        # four of 500: over 1,700 bytes
        self.assertEqual((texts["cut"], texts["to"]), (True, {k: k * 120 + "…" for k in "abcd"}))
        deep = lab.item_as_sent(dict(rec, to={"1": {"2": {"3": {"4": {"5": {"6": 1}}}}}}))
        self.assertEqual(deep["to"], {"1": {"2": {"3": {"4": {}}}}})                # six levels of tables, the item's own first


class TheMirror(unittest.TestCase):
    def pair(self, prefixes=(DRIVE,), **options):
        game = lab.FakeGame()
        mirror = lab.Mirror(list(prefixes), call=game.call, clock=game.clock, **options)
        game.feed(mirror)
        return game, mirror

    def test_what_was_written_under_the_read_is_not_told_backwards(self):
        """records between the watch and the branch's own answer are in the branch already: they are not laid over
        it again (a key let go would be pressed once more for a moment)"""
        game = lab.FakeGame()
        game.begin("act.drive", "walking", pub={"keys": {"W": True}})
        m = lab.Mirror([DRIVE], call=game.call, clock=game.clock)

        def watch(args):
            answer = game._cap_state_watch(args)
            game.set(f"{DRIVE}.pub.keys", {"W": True, "A": True})                   # the game goes on meanwhile
            game.set(f"{DRIVE}.pub.keys", {})
            return answer

        game.answer("state.watch", watch)
        seen = []
        m.on(f"{DRIVE}.pub.keys", lambda rec: seen.append(rec.get("to")))
        m.tick()
        self.assertEqual(seen, [[]])                                                # as it is, once
        self.assertEqual(m.get(f"{DRIVE}.pub.keys"), [])
        game.answer("state.watch", None)
        game.feed(m)
        game.set(f"{DRIVE}.pub.keys", {"S": True})                                  # and on from there
        self.assertEqual((seen, len(game.calls)), ([[], {"S": True}], 3))

    def test_an_empty_branch_and_a_prefix_that_is_a_cell(self):
        game, m = self.pair([f"{DRIVE}.pub.keys", "ui"])
        game.set(f"{DRIVE}.run", 1)                                                 # (not one of its prefixes)
        m.tick()
        self.assertEqual((m.ready, m.snapshot()), (True, {}))                       # [] of a branch, no tree of a cell
        game.set(f"{DRIVE}.pub.keys", {})
        self.assertEqual(m.get(f"{DRIVE}.pub.keys"), [])
        self.assertTrue(m.resync(full=True))
        self.assertEqual((m.get(f"{DRIVE}.pub.keys"), m.has(f"{DRIVE}.pub.keys")), ([], True))     # a value: kept
        self.assertTrue(m.holds({"path": f"{DRIVE}.pub.keys", "eq": {}}))           # {} and [] are one empty table
        self.assertTrue(m.holds({"path": f"{DRIVE}.pub.keys", "match": {}}))
        self.assertFalse(m.holds({"path": f"{DRIVE}.pub.keys", "match": {"W": True}}))

    def test_a_cut_record_is_read_again(self):
        game, m = self.pair()
        game.begin("act.drive", "walking")
        base = len(game.calls)
        seen = []
        m.on(DRIVE, seen.append)
        long = {"text": "长" * 400, "steps": [{"n": i, "note": "x" * 30} for i in range(40)]}
        items = []
        game.sink(items.append, [DRIVE])
        game.set(f"{DRIVE}.pub.plan", long)                                         # over 1,700 bytes as an item
        self.assertEqual((items[-1]["cut"], "to" in items[-1]), (True, False))      # ... so it came without its value
        self.assertEqual((m.get(f"{DRIVE}.pub.plan"), game.calls[base:]), (None, []))   # marked, read at the tick
        m.tick()
        self.assertEqual(m.get(f"{DRIVE}.pub.plan"), long)                          # whole
        self.assertEqual(game.calls[base:], [("lab.state.get", {"path": f"{DRIVE}.pub.plan"})])
        self.assertEqual((seen[-1]["reread"], seen[-1]["seq"], "cut" in seen[-1], m.rereads), (True, game.seq, False, 1))
        game.delete(f"{DRIVE}.pub.plan")
        game.set(f"{DRIVE}.pub.text", "x" * 600)                                    # a text: cut at 500 bytes, "…"
        self.assertEqual((items[-1]["to"], "cut" in items[-1]), ("x" * 500 + "…", False))
        m.tick()
        self.assertEqual((m.rereads, m.get(f"{DRIVE}.pub.text")), (2, "x" * 600))
        game.set(f"{DRIVE}.pub.text", "short")
        game.note(f"{DRIVE}.pub.text", {"said": "y" * 600})                         # a note is no state: as it came
        m.tick()
        self.assertEqual((m.rereads, seen[-1]["note"]), (2, {"said": "y" * 500 + "…"}))

    def test_cut_records_of_one_cell_are_read_once_a_second(self):
        game, m = self.pair()
        game.begin("act.drive", "walking")
        base = len(game.calls)
        for i in range(10):                                                         # ten cut writes in one go
            game.set(f"{DRIVE}.pub.text", str(i) * 600)
        m.tick()
        self.assertEqual((names(game, base), m.get(f"{DRIVE}.pub.text")), (["lab.state.get"], "9" * 600))
        game.set(f"{DRIVE}.pub.text", "a" * 600)
        game.advance(0.5)
        m.tick()                                                                    # read a moment ago: not yet
        self.assertEqual((names(game, base), m.get(f"{DRIVE}.pub.text")), (["lab.state.get"], "9" * 600))
        game.advance(0.5)
        m.tick()
        self.assertEqual((names(game, base), m.get(f"{DRIVE}.pub.text")), (["lab.state.get"] * 2, "a" * 600))
        game.set(f"{DRIVE}.pub.text", "b" * 600)
        game.set(f"{DRIVE}.pub.text", "short")                                      # whole: it takes the mark's place
        game.advance(5.0)
        m.tick()
        self.assertEqual((names(game, base), m.get(f"{DRIVE}.pub.text"), m.rereads), (["lab.state.get"] * 2, "short", 2))

    def test_a_cut_record_while_the_game_cannot_be_asked(self):
        game, m = self.pair(lease=0)
        game.begin("act.drive", "walking")
        game.answer("state.get", lambda args: 1 / 0)
        with quiet() as err:
            game.set(f"{DRIVE}.pub.text", "x" * 600)
            m.tick()
        self.assertIn("came cut and could not be read", err.getvalue())
        self.assertEqual((m.get(f"{DRIVE}.pub.text"), m.stale), (None, True))      # still marked, a retry's wait
        game.answer("state.get", None)
        m.tick()
        self.assertIsNone(m.get(f"{DRIVE}.pub.text"))                               # (not yet: 1 s)
        game.advance(1.0)
        m.tick()
        self.assertEqual((m.get(f"{DRIVE}.pub.text"), m.stale), ("x" * 600, False))     # read once it is over
        hand = lab.Mirror([DRIVE])                                                  # fed by hand: nothing to ask
        self.assertFalse(hand.feed({"seq": 1, "path": f"{DRIVE}.pub.plan", "cut": True}))
        self.assertTrue(hand.feed({"seq": 2, "path": f"{DRIVE}.pub.text", "to": "x" * 500 + "…"}))

    def test_a_prev_counted_by_a_wider_entry(self):
        """another listener hears sm.act: the game counts prev by that entry, and this mirror sees a prev it cannot
        have. One read at once, then no more often than the checks of a doubt"""
        game = lab.FakeGame()
        m = lab.Mirror([DRIVE], call=game.call, clock=game.clock, lease=0)
        game.sink(m.feed, ["sm.act"])                                               # (prev counts all of sm.act)
        game.set(f"{DRIVE}.run", 1)
        base = len(game.calls)
        asked = []
        for second in range(40):
            game.set("sm.act.turn.beat", second)                                    # the neighbour's record
            game.beat("act.drive")                                                  # ... is this one's prev
            if len(game.calls) > base + len(asked):
                asked.append(game.clock.now())
            game.advance(1.0)
            m.tick()
        self.assertEqual(asked[:5], [0.0, 2.0, 6.0, 14.0, 24.0])                    # at once, then 2, 4, 8, 10 s on
        self.assertEqual(set(names(game, base)), {"lab.state.changes"})
        self.assertEqual(m.get(f"{DRIVE}.beat"), 40)
        game.lose(1)
        game.set(f"{DRIVE}.state", "turning")                                       # a real gap there: found by the
        game.beat("act.drive")                                                      # next check, not at once
        self.assertIsNone(m.get(f"{DRIVE}.state"))
        game.advance(10.0)
        m.tick()
        self.assertEqual(m.get(f"{DRIVE}.state"), "turning")
        game.lose(1)                                                                # it found something: the next
        game.set(f"{DRIVE}.state", "walking")                                       # gap is read at once again
        game.beat("act.drive")
        self.assertEqual(m.get(f"{DRIVE}.state"), "walking")

    def test_an_entry_that_counts_anew(self):
        game, m = self.pair(lease=0)
        game.begin("act.drive", "walking")
        base = len(game.calls)
        game.lose(1)
        game.set(f"{DRIVE}.state", "turning")                                       # lost while it was not heard
        game._sinks[0][2] = 0                                                       # heard again: prev from 0
        game.beat("act.drive")                                                      # prev 0: nothing to go by
        self.assertEqual((len(game.calls), m.get(f"{DRIVE}.state")), (base, "walking"))
        game.advance(2.0)
        m.tick()                                                                    # one check all the same
        self.assertEqual((names(game, base), m.get(f"{DRIVE}.state")), (["lab.state.changes"], "turning"))

    def test_a_feed_without_prev_and_epoch(self):
        """what follows a Client's kit.state (its records name no prev): a jump is a doubt, checked sparingly"""
        game = lab.FakeGame(epochs=False, prevs=False)
        m = lab.Mirror([DRIVE], call=game.call, clock=game.clock, lease=0)
        game.feed(m)
        game.set(f"{DRIVE}.run", 1)
        base = len(game.calls)
        game.set("ui.hover", 1)
        game.beat("act.drive")
        self.assertEqual((len(game.calls), m.gaps), (base, 1))
        game.advance(2.0)
        m.tick()
        self.assertEqual(names(game, base), ["lab.state.changes"])


class BetweenTwoRuns(unittest.TestCase):
    """an executor over a mirror of the game: a run's batch comes record by record"""

    def setUp(self):
        self.calls = []
        self.game = lab.FakeGame()
        self.mirror = lab.Mirror([DRIVE], call=self.game.call, clock=self.game.clock)
        self.game.feed(self.mirror)
        self.game.add(self.mirror)
        self.mirror.tick()                                                          # its first read: nothing there yet
        self.ex = lab.Executor(self.mirror, "act.drive", keys=lambda held: self.calls.append(("keys", held)),
                               pulse=lambda p: self.calls.append(("pulse", p["n"])),
                               release=lambda why: self.calls.append(("release", why)))
        self.addCleanup(self.ex.close)

    def took(self):
        calls, self.calls[:] = list(self.calls), []
        return calls

    def test_the_last_runs_keys_are_not_pressed(self):
        game = self.game
        game.begin("act.drive", "walking", beat=True, pub={"keys": {"W": True}})
        self.assertEqual(self.took(), [("keys", {"W": True})])
        game.finish("act.drive", "failed", "blocked")                               # its exit let nothing go
        self.assertEqual(self.took(), [("release", "phase")])
        game.begin("act.drive", "backing", beat=True, pub={"keys": {"S": True}})    # phase comes before pub.keys
        self.assertEqual(self.took(), [("keys", {"S": True})])                      # W was never down again
        game.finish("act.drive", pub={"keys": {}})
        game.begin("act.drive", "resting", beat=True)                               # a run that holds nothing
        self.assertEqual(self.took(), [("release", "phase")])

    def test_the_first_pulse_of_a_run_that_reads_like_the_last_ones(self):
        game = self.game
        tap = {"n": 1, "key": "1", "ms": 50}
        game.begin("act.drive", "casting", beat=True, pub={"pulse": tap})
        self.assertEqual(self.took(), [("pulse", 1)])                               # once, not at the run cell again
        game.finish("act.drive")
        for _ in range(3):
            game.begin("act.drive", "casting", beat=True, pub={"pulse": tap})       # no record of the pulse at all
            game.finish("act.drive")
        self.assertEqual(self.took(), [("pulse", 1)] * 3)
        game.begin("act.drive", "idle", beat=True)                                  # a run without one
        self.assertEqual(self.took(), [])
        game.set(f"{DRIVE}.pub.pulse", tap)
        self.assertEqual(self.took(), [("pulse", 1)])

    def test_a_run_that_waits_first(self):
        game = self.game
        game.begin("act.drive", "walking", beat=True, pub={"keys": {"W": True}, "pulse": {"n": 3}})
        game.finish("act.drive")
        game.begin("act.drive", waiting={"when": True})
        self.assertEqual(self.took(), [("keys", {"W": True}), ("pulse", 3), ("release", "phase")])
        game.machine("act.drive", "needs", phase="running", state="walking", waiting=None, beat=0,
                     pub={"keys": {"W": True}, "pulse": {"n": 1}})
        self.assertEqual(self.took(), [("keys", {"W": True}), ("pulse", 1)])

    def test_empty_is_empty_however_it_came(self):
        game = self.game
        game.begin("act.drive", "walking", beat=True, pub={"keys": {"W": True}})
        game.set(f"{DRIVE}.pub.keys", {})                                           # [] on the wire
        self.assertEqual((self.mirror.get(f"{DRIVE}.pub.keys"), self.took()),
                         ([], [("keys", {"W": True}), ("release", "empty")]))
        self.mirror.feed({"seq": game.seq + 1, "path": f"{DRIVE}.pub.keys", "to": {}})      # {} as another feed has
        game.delete(f"{DRIVE}.pub.keys")
        self.assertEqual(self.took(), [])                                           # all the same: nothing held

    def test_a_lost_record_of_the_first_batch(self):
        game = self.game
        game.begin("act.drive", "walking", beat=True, pub={"keys": {"W": True}})
        game.finish("act.drive", pub={"keys": {}})
        self.took()
        game.lose(2)                                                                # end's and phase's never arrive
        game.begin("act.drive", "walking", beat=True, pub={"keys": {"W": True}})
        self.assertEqual(self.took(), [("keys", {"W": True})])                      # read before the next was taken
        self.assertEqual(self.mirror.gaps, 1)


if __name__ == "__main__":
    unittest.main()
