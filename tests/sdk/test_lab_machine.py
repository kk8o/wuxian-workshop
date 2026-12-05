"""wuxiankit.lab's Machine (sdk/python/wuxiankit_lab.py): the meaning of the game's state machines, on this computer.
What a spec may be; a run's cells and records; one transition in its order (guard, exits inner first, action, enters
outer first, the state cell, then timers); substates; one event at a time on the machine's own thread; events of a run
that is over; restart; every / after timers and that they end with their state; when; activities (generators) and
that they end with their state; pause freezing time; done / fail and the reasons; needs; the beat; the budget; the
outer events; conditions read from a Mirror. The clock is fake and settle() waits for the machine's thread."""
import contextlib
import io
import threading
import unittest

from tests.sdk.test_sdk import load_sdk

wk = load_sdk()
lab = wk.lab


def quiet():
    return contextlib.redirect_stderr(io.StringIO())


class Base(unittest.TestCase):
    def setUp(self):
        self.clock = lab.FakeClock()
        self.log = []
        self.notes = []

    def say(self, *what):
        """a handler that writes down that it ran (and which event it got)"""
        return lambda m, ev=None: self.log.append(what + ((ev.name,) if ev is not None else ()))

    def machine(self, spec, **options):
        options.setdefault("clock", self.clock)
        m = lab.Machine(spec, log=self.notes.append, **options)
        self.addCleanup(m.close)
        return m

    def started(self, spec, args=None, **options):
        m = self.machine(spec, **options)
        m.start(args)
        self.settle(m)
        return m

    def settle(self, *machines):
        for m in machines:
            self.assertTrue(m.settle(), "the machine is still busy")

    def advance(self, m, seconds, step=None):
        left = seconds
        while left > 1e-9:
            d = left if not step else min(step, left)
            self.clock.advance(d)
            left -= d
            self.settle(m)

    def post(self, m, event, data=None, **kwargs):
        m.post(event, data, **kwargs)
        self.settle(m)

    def cells(self, m):
        return m.tree.snapshot(m.path)


SIMPLE = {"initial": "idle", "states": {"idle": {"on": {"go": "busy"}}, "busy": {"on": {"stop": "idle"}}}}


class Specs(Base):
    def test_what_is_refused(self):
        fn = self.say("x")
        for spec, words in [
            (None, "spec is a dict"),
            ({}, "states is a dict"),
            ({"states": {}}, "states is a dict"),
            ({"states": {"a": {}}}, "'initial'"[1:-1]),
            ({"initial": "b", "states": {"a": {}}}, "is no state"),
            ({"initial": "a", "states": {"a": {}}, "colour": 1}, "has no colour"),
            ({"initial": "a", "states": {"a": {}}, "confirm": {"title": "x"}}, "confirm is the game's"),
            ({"initial": "a", "states": {"a": {"confirm": {"title": "x"}}}}, "confirm is the game's"),
            ({"initial": "a", "states": {"a b": {}}}, "a state's name"),
            ({"initial": "a", "states": {"a": 3}}, "is a dict"),
            ({"initial": "a", "states": {"a": {"entry": fn}}}, "has no entry"),
            ({"initial": "a", "states": {"a": {"enter": "x"}}}, "enter is a function"),
            ({"initial": "a", "states": {"a": {"every": {0.1: "steer"}}}}, "the event's name is the key"),
            ({"initial": "a", "states": {"a": {"every": {"steer": 0}}}}, "every is {event: seconds}"),
            ({"initial": "a", "states": {"a": {"after": {"t": "1"}}}}, "after is {event: seconds}"),
            ({"initial": "a", "states": {"a": {"when": {"stuck": {"path": "x"}}}}}, "one judgement"),
            ({"initial": "a", "states": {"a": {"on": {"go": "nowhere"}}}}, "'nowhere' is no state"),
            ({"initial": "a", "states": {"a": {"on": {"go": 3}}}}, "a state's name, a function"),
            ({"initial": "a", "states": {"a": {"on": {"go": {"to": "a", "done": True}}}}}, "one of to, done and fail"),
            ({"initial": "a", "states": {"a": {"on": {"go": {"too": "a"}}}}}, "a state's name, a function"),
            ({"initial": "a", "states": {"a": {"on": {"go": {"fail": "tired"}}}}}, "fail is a reason"),
            ({"initial": "a", "states": {"a": {"on": {"go": {"fail": "done"}}}}}, "fail is a reason"),
            ({"initial": "a", "states": {"a": {"on": {"go": {"to": "a", "guard": 1}}}}}, "guard is a function"),
            ({"initial": "a", "states": {"a": {"on": {"pause": "a"}}}}, "are the machine's own"),
            ({"initial": "a", "states": {"a": {"states": {"a1": {}}}}}, "initial names one of its substates"),
            ({"initial": "a", "states": {"a": {"initial": "a1"}}}, "initial goes with states"),
            ({"initial": "a", "states": {"a": {"initial": "a1", "states": {"a1": {"initial": "x", "states": {
                "x": {}}}}}}}, "one level deep"),
            ({"initial": "a", "states": {"a": {}}, "beat": 0}, "beat is seconds"),
            ({"initial": "a", "states": {"a": {}}, "on_manual": "panic"}, "on_manual is"),
            ({"initial": "a", "states": {"a": {}}, "pause": 1}, "pause is a function"),
            ({"initial": "a", "states": {"a": {}}, "needs": {"claims": ["keys"]}}, "claims are the game's"),
            ({"initial": "a", "states": {"a": {}}, "needs": {"machines": {"act.cal": "finished"}}}, "is no phase"),
        ]:
            with self.subTest(spec=spec):
                with self.assertRaises(ValueError) as cm:
                    lab.Machine(spec)
                self.assertIn(words, str(cm.exception))
        with self.assertRaises(ValueError):
            lab.Machine(SIMPLE, name="a b")
        with self.assertRaises(ValueError):
            lab.Machine(SIMPLE, ext="my.ext")

    def test_names(self):
        self.assertEqual(lab.Machine(SIMPLE).path, "sm.local.machine")
        self.assertEqual(lab.Machine(dict(SIMPLE, name="drive")).path, "sm.local.drive")
        self.assertEqual(lab.Machine(SIMPLE, name="drive", ext="act").path, "sm.act.drive")

    def test_every_reason_may_fail_a_run(self):
        for reason in lab.REASONS[1:]:
            m = self.started({"initial": "a", "states": {"a": {"on": {"x": {"fail": reason, "detail": "why"}}}}})
            self.post(m, "x")
            self.assertEqual((m.phase, m.end), ("failed", {"reason": reason, "detail": "why"}))


class Runs(Base):
    def test_a_run_and_its_records(self):
        m = self.machine(SIMPLE, name="drive")
        self.assertEqual((m.run, m.phase, m.state, self.cells(m)), (0, None, None, {}))
        self.assertEqual(m.start({"route": "home"}), 1)
        self.settle(m)
        self.assertEqual((m.run, m.phase, m.state, m.args, m.data), (1, "running", "idle", {"route": "home"}, {}))
        self.assertEqual(self.cells(m), {"run": 1, "phase": "running", "state": "idle"})
        self.clock.advance(2.5)
        self.post(m, "go")
        self.assertEqual(m.log(), [
            {"seq": 1, "t": 0.0, "by": "start", "path": "sm.local.drive.run", "to": 1, "batch": 1},
            {"seq": 2, "t": 0.0, "by": "start", "path": "sm.local.drive.phase", "to": "running", "batch": 1},
            {"seq": 3, "t": 0.0, "by": "start", "path": "sm.local.drive.state", "to": "idle", "batch": 3},
            {"seq": 4, "t": 2.5, "by": "go", "path": "sm.local.drive.state", "to": "busy", "batch": 4}])
        self.assertEqual(m.log(since=3), m.log()[3:])
        view = m.view()
        self.assertEqual((view.run, view.phase, view.state, view.running), (1, "running", "busy", True))

    def test_while_one_runs(self):
        m = self.started(SIMPLE)
        with self.assertRaises(lab.MachineError) as cm:
            m.start()
        self.assertEqual(cm.exception.reason, "busy")
        self.assertIn("restart=True", cm.exception.message)
        m.cancel()
        self.settle(m)
        self.assertEqual(m.start(), 2)                                              # over: the next one may begin
        with self.assertRaises(lab.MachineError):
            m.start()                                                               # (begun or not: one at a time)

    def test_restart_replaces(self):
        left = self.say("exit busy")
        m = self.started({"initial": "busy", "states": {"busy": {"exit": left}}})
        m.data["mine"] = 1
        m.publish("keys", {"W": True})
        ends = []
        m.tree.on(m.path + ".end", lambda rec: ends.append((rec.get("to"), rec.get("gone"))))
        self.assertEqual(m.start(restart=True), 2)
        self.settle(m)
        self.assertEqual(self.log, [("exit busy", "cancel")])
        self.assertEqual(ends, [({"reason": "replaced"}, None), (None, True)])       # ended, then a new run without
        self.assertEqual((m.run, m.phase, m.data), (2, "running", {}))
        self.assertEqual(self.cells(m), {"run": 2, "phase": "running", "state": "busy"})    # what it published is gone

    def test_events_of_a_run_that_is_over_are_dropped(self):
        m = self.machine(SIMPLE)
        m.post("go")                                                                # never started: not kept
        self.assertEqual((m.stats["stale"], m.notes[-1]), (1, "go: dropped, the machine does not run"))
        m.start()
        self.settle(m)
        m.cancel()
        self.settle(m)
        self.post(m, "go")                                                          # it ended
        self.assertEqual((m.state, m.stats["stale"]), ("idle", 2))
        self.assertIn("go: dropped, it is for run 1 and run 1 is cancelled", self.notes[-1])
        m.start()
        self.settle(m)
        self.post(m, "go", run=1)                                                   # an old run's
        self.assertEqual((m.state, m.stats["stale"]), ("idle", 3))
        self.assertIn("it is for run 1 and run 2 is running", self.notes[-1])
        self.post(m, "go", run=2)
        self.assertEqual(m.state, "busy")

    def test_an_event_right_after_start_is_for_that_run(self):
        m = self.machine(SIMPLE)
        m.start()
        m.post("go")                                                                # before its thread got to start
        self.settle(m)
        self.assertEqual(m.state, "busy")

    def test_wait_end(self):
        m = self.machine({"initial": "a", "states": {"a": {"after": {"t": 5}, "on": {"t": {"done": {"n": 3}}}}}})
        run = m.start()
        box = []
        thread = threading.Thread(target=lambda: box.append(m.wait_end(run, 60)), daemon=True)
        thread.start()
        self.advance(m, 5)
        thread.join(5)
        self.assertEqual(box, [{"ok": True, "run": 1, "phase": "done", "reason": "done", "result": {"n": 3}}])
        self.assertEqual(m.wait_end(), box[0])                                      # it ended already
        m.start()
        self.settle(m)
        self.assertEqual(m.wait_end(1, 0), {"ok": False, "run": 2, "replaced": True})

    def test_close(self):
        m = self.started({"initial": "a", "states": {"a": {"exit": self.say("exit a")}}})
        thread = m._thread
        m.close()
        self.assertEqual((m.phase, m.end, self.log), ("cancelled", {"reason": "cancelled"}, [("exit a", "cancel")]))
        self.assertFalse(thread.is_alive())
        with self.assertRaises(lab.MachineError) as cm:
            m.start()
        self.assertEqual(cm.exception.reason, "closed")
        m.post("x")                                                                 # nothing happens
        m.close()


class Transitions(Base):
    def spec(self):
        say = self.say
        return {"initial": "a", "states": {
            "a": {"enter": say("enter a"), "exit": say("exit a"), "initial": "a1",
                  "on": {"up": say("a handles up"), "out": {"to": "b", "action": say("action out")}},
                  "states": {
                      "a1": {"enter": say("enter a1"), "exit": say("exit a1"),
                             "on": {"next": "a2", "again": "a1",
                                    "guarded": {"to": "b", "guard": lambda m, ev: self.log.append(("guard",))
                                                or ev.get("ok"), "action": say("action guarded")}}},
                      "a2": {"enter": say("enter a2"), "exit": say("exit a2"),
                             "on": {"up": say("a2 handles up"), "home": "a"}}}},
            "b": {"enter": say("enter b"), "exit": say("exit b"), "after": {"t": 1}, "on": {"t": say("b timer"),
                                                                                           "back": "a.a2"}}}}

    def start(self):
        m = self.machine(self.spec())
        m.tree.on(m.path + ".state", lambda rec: self.log.append(("cell", rec["to"], rec["by"])))
        m.start()
        self.settle(m)
        return m

    def test_entering(self):
        m = self.start()
        self.assertEqual(self.log, [("enter a", "start"), ("enter a1", "start"), ("cell", "a.a1", "start")])
        self.assertEqual(m.state, "a.a1")

    def test_one_transition_in_its_order(self):
        m = self.start()
        del self.log[:]
        self.post(m, "guarded", {"ok": False})
        self.assertEqual((self.log, m.state), ([("guard",)], "a.a1"))               # the guard said no: nothing
        del self.log[:]
        self.clock.advance(10)
        self.post(m, "guarded", {"ok": True})
        self.assertEqual(self.log, [("guard",), ("exit a1", "guarded"), ("exit a", "guarded"),
                                    ("action guarded", "guarded"), ("enter b", "guarded"), ("cell", "b", "guarded")])
        del self.log[:]
        self.advance(m, 0.9)
        self.assertEqual(self.log, [])
        self.advance(m, 0.1)
        self.assertEqual(self.log, [("b timer", "t")])                              # its timer began at its entry

    def test_substates(self):
        m = self.start()
        del self.log[:]
        self.post(m, "next")                                                        # a sibling: a is not left
        self.assertEqual(self.log, [("exit a1", "next"), ("enter a2", "next"), ("cell", "a.a2", "next")])
        del self.log[:]
        self.post(m, "up")                                                          # the inner state first
        self.post(m, "out")                                                         # the outer one's when it has none
        self.assertEqual(self.log, [("a2 handles up", "up"), ("exit a2", "out"), ("exit a", "out"),
                                    ("action out", "out"), ("enter b", "out"), ("cell", "b", "out")])
        del self.log[:]
        self.post(m, "back")                                                        # into a substate from outside
        self.assertEqual(self.log, [("exit b", "back"), ("enter a", "back"), ("enter a2", "back"),
                                    ("cell", "a.a2", "back")])
        del self.log[:]
        self.post(m, "home")                                                        # a: its initial substate
        self.assertEqual(self.log, [("exit a2", "home"), ("enter a1", "home"), ("cell", "a.a1", "home")])
        del self.log[:]
        self.post(m, "up")
        self.post(m, "again")                                                       # the state it is in: left, entered
        self.post(m, "nothing")                                                     # nobody handles it
        self.assertEqual(self.log, [("a handles up", "up"), ("exit a1", "again"), ("enter a1", "again")])
        # (the state cell has that value already: no record, as a Set of the same value makes none)
        self.assertEqual(m.stats["ignored"], 1)

    def test_the_state_cell_names_the_event_and_its_cause(self):
        m = self.start()
        m.post("next", cause=41)
        self.settle(m)
        rec = m.log()[-1]
        self.assertEqual((rec["path"], rec["to"], rec["by"], rec["cause"]), (m.path + ".state", "a.a2", "next", 41))


class OneAtATime(Base):
    def test_what_a_handler_posts_waits_for_it_to_return(self):
        def first(m, ev):
            m.post("second")
            m.post("third", {"n": 3})
            self.log.append("first returns")

        m = self.started({"initial": "a", "states": {"a": {"on": {
            "first": first, "second": lambda m, ev: self.log.append("second"),
            "third": lambda m, ev: self.log.append(("third", ev["n"], ev.get("n"), ev.get("x", 0), ev.run))}}}})
        self.post(m, "first")
        self.assertEqual(self.log, ["first returns", "second", ("third", 3, 3, 0, 1)])

    def test_handlers_run_on_the_machines_thread_only(self):
        threads, inside, overlaps = set(), [0], []

        def handle(m, ev):
            threads.add(threading.current_thread().name)
            inside[0] += 1
            overlaps.append(inside[0])
            m.data["n"] = m.data.get("n", 0) + 1
            inside[0] -= 1

        m = self.started({"initial": "a", "states": {"a": {"on": {"hit": handle}}}}, name="count")
        posters = [threading.Thread(target=lambda: [m.post("hit") for _ in range(50)]) for _ in range(6)]
        for p in posters:
            p.start()
        for p in posters:
            p.join()
        self.settle(m)
        self.assertEqual((m.data["n"], threads, set(overlaps)), (300, {"wuxiankit-lab-count"}, {1}))

    def test_the_budget(self):
        def ping(m, ev):
            m.data["n"] = m.data.get("n", 0) + 1
            if m.data["n"] < 450:
                m.post("ping")

        m = self.started({"initial": "a", "states": {"a": {"on": {"ping": ping}}}})
        base = m.stats["events"]
        self.post(m, "ping")
        self.assertEqual((m.data["n"], m.stats["events"] - base), (450, 450))
        self.assertEqual(m.stats["overruns"], 2)                                    # 200, 200, 50
        self.assertIn("200 events in one go", self.notes[0])
        small = self.started({"initial": "a", "states": {"a": {"on": {"ping": ping}}}}, budget=100)
        self.post(small, "ping")
        self.assertEqual((small.data["n"], small.stats["overruns"]), (450, 4))


class Timers(Base):
    def test_every_and_after(self):
        m = self.started({"initial": "a", "states": {"a": {
            "every": {"steer": 0.25}, "after": {"late": 1.0, "later": 2.0},
            "on": {"steer": lambda m, ev: self.log.append(("steer", m.clock.now())),
                   "late": self.say("late"), "later": self.say("later")}}}})
        self.advance(m, 1.0, step=0.25)
        self.assertEqual(self.log, [("steer", 0.25), ("steer", 0.5), ("steer", 0.75), ("late", "late"),
                                    ("steer", 1.0)])                                # due together: after, then every
        del self.log[:]
        self.advance(m, 0.125)
        self.assertEqual(self.log, [])
        self.advance(m, 5.0)                                                        # far behind: one catches up
        self.assertEqual(self.log, [("steer", 6.125), ("later", "later")])
        del self.log[:]
        self.advance(m, 0.25)                                                       # and on from there
        self.assertEqual(self.log, [("steer", 6.375)])

    def test_every_counts_from_when_it_was_due(self):
        m = self.started({"initial": "a", "states": {"a": {
            "every": {"tick": 1.0}, "on": {"tick": lambda m, ev: self.log.append(m.clock.now())}}}})
        for step in (1.25, 0.75, 1.0):                                              # a little late once
            self.advance(m, step)
        self.assertEqual(self.log, [1.25, 2.0, 3.0])                                # the next is not late for it

    def test_timers_end_with_their_state(self):
        m = self.started({"initial": "a", "states": {
            "a": {"after": {"t": 1.0}, "every": {"e": 0.5}, "on": {"go": "b", "t": self.say("a: t"),
                                                                    "e": self.say("a: e")}},
            "b": {"on": {"t": self.say("b: t"), "e": self.say("b: e"), "back": "a"}}}})
        self.advance(m, 0.25)
        self.post(m, "go")
        self.advance(m, 5.0, step=0.5)
        self.assertEqual(self.log, [])                                              # neither fired, here or there
        self.post(m, "back")                                                        # entered again: from now
        self.advance(m, 0.5)
        self.assertEqual(self.log, [("a: e", "e")])
        self.advance(m, 0.5)
        self.assertEqual(self.log, [("a: e", "e"), ("a: t", "t"), ("a: e", "e")])

    def test_a_timer_event_already_in_the_mailbox_is_dropped_too(self):
        def hold(m, ev):
            m.clock.advance(1.0)                                                    # a's timer is due now ...
            m.post("go")                                                            # ... but go is ahead of it

        m = self.started({"initial": "a", "states": {
            "a": {"after": {"t": 1.0}, "on": {"hold": hold, "go": "b", "t": self.say("a: t")}},
            "b": {"enter": self.say("enter b"), "on": {"t": self.say("b: t")}}}})
        self.post(m, "hold")
        self.advance(m, 1.0)
        self.assertEqual(self.log, [("enter b", "go")])
        self.assertEqual(m.stats["stale"], 0)                                       # (dropped quietly: no stale run)

    def test_the_outer_states_timers_go_on_between_its_substates(self):
        m = self.started({"initial": "a", "states": {"a": {
            "initial": "x", "after": {"t": 1.0}, "on": {"t": self.say("a: t")},
            "states": {"x": {"after": {"tx": 1.0}, "on": {"swap": "y", "tx": self.say("x: tx")}},
                       "y": {"on": {"swap": "x"}}}}}})
        self.advance(m, 0.5)
        self.post(m, "swap")
        self.advance(m, 0.5)
        self.assertEqual(self.log, [("a: t", "t")])

    def test_the_beat(self):
        m = self.started({"initial": "a", "beat": 1, "states": {"a": {}}})
        self.assertEqual(self.cells(m)["beat"], 0)
        self.advance(m, 3.0, step=0.5)
        self.assertEqual(self.cells(m)["beat"], 3)
        self.assertEqual([r["by"] for r in m.log()[-3:]], ["beat"] * 3)
        m.pause()
        self.advance(m, 5.0, step=1.0)
        self.assertEqual(self.cells(m)["beat"], 3)                                  # not while paused
        m.resume()
        self.advance(m, 1.0)
        self.assertEqual(self.cells(m)["beat"], 4)
        m.cancel()
        self.advance(m, 5.0, step=1.0)
        self.assertEqual(self.cells(m)["beat"], 4)
        self.assertNotIn("beat", self.cells(self.started(SIMPLE)))                  # only when declared


class Whens(Base):
    def setUp(self):
        super().setUp()
        self.world = lab.Tree(clock=self.clock)
        self.spec = {"initial": "walking", "states": {
            "walking": {"when": {"stuck": {"path": "player.moving", "eq": False}},
                        "on": {"stuck": lambda m, ev: self.log.append(("stuck", ev.cause, ev["seq"])),
                               "turn": "turning"}},
            "turning": {"on": {"stuck": self.say("turning: stuck"), "turned": "walking"}}}}

    def test_posted_each_time_it_comes_to_hold(self):
        self.world.set("player.moving", True)
        m = self.started(self.spec, source=self.world)
        self.assertEqual(self.log, [])
        self.world.set("player.moving", False)
        self.settle(m)
        self.world.set("player.speed", 0)                                           # another cell: it holds on
        self.world.set("player.moving", True)
        self.world.set("player.moving", False)
        self.settle(m)
        self.assertEqual(self.log, [("stuck", 2, 2), ("stuck", 5, 5)])              # the record that made it hold

    def test_it_holds_when_the_state_is_entered(self):
        self.world.set("player.moving", False)
        m = self.started(self.spec, source=self.world)
        self.assertEqual(self.log, [("stuck", 1, 1)])

    def test_it_ends_with_its_state(self):
        self.world.set("player.moving", True)
        m = self.started(self.spec, source=self.world)
        self.assertEqual(len(self.world._watches), 1)
        self.post(m, "turn")
        self.assertEqual(self.world._watches, {})
        self.world.set("player.moving", False)
        self.settle(m)
        self.assertEqual(self.log, [])
        self.post(m, "turned")                                                      # entered again: it holds
        self.assertEqual(self.log, [("stuck", 2, 2)])
        m.cancel()
        self.settle(m)
        self.assertEqual(self.world._watches, {})

    def test_conditions_read_a_mirror_of_the_game(self):
        game = lab.FakeGame(clock=self.clock)
        mirror = lab.Mirror(["player", "sm.act"], call=game.call, clock=self.clock)
        game.feed(mirror)
        game.set("player.moving", True)
        m = self.started(self.spec, source=mirror)
        game.set("player.moving", False)
        self.settle(m)
        self.assertEqual(self.log, [("stuck", 2, 2)])
        self.assertEqual(m.get("player.moving"), False)
        self.assertNotIn("player", m.tree.snapshot())                               # its own cells are elsewhere
        self.assertNotIn("local", game.tree.snapshot().get("sm", {}))               # and never in the game's tree
        with self.assertRaises(ValueError) as cm:
            lab.Machine({"initial": "a", "states": {"a": {"when": {"x": {"path": "ui.popup", "has": True}}}}},
                        source=mirror)
        self.assertIn("is not in this mirror", str(cm.exception))


class Activities(Base):
    def setUp(self):
        super().setUp()
        self.world = lab.Tree(clock=self.clock)

    def calibrate(self, m, ev):
        self.log.append(("begins", ev.name))
        for step in (1, 2):
            m.publish("pulse", {"n": step})
            yield m.wait(1.0)
            self.log.append(("waited", step, m.clock.now()))
            r = yield m.wait_for({"path": "player.moving", "eq": False}, 3)
            self.log.append(("stopped", step, r["ok"], r.get("timeout"), (r.get("rec") or {}).get("seq")))
        m.post("calibrated")

    def spec(self, activity=None):
        return {"initial": "calibrating", "states": {
            "calibrating": {"activity": activity or self.calibrate, "exit": self.say("exit"),
                            "on": {"calibrated": {"done": "calibrated"}, "skip": "idle"}},
            "idle": {}}}

    def test_wait_and_wait_for(self):
        self.world.set("player.moving", True)
        m = self.started(self.spec(), source=self.world)
        self.assertEqual((self.log, m.view().pub("pulse")), ([("begins", "start")], {"n": 1}))
        self.advance(m, 1.0)
        self.assertEqual(self.log[1:], [("waited", 1, 1.0)])
        self.world.set("player.moving", False)                                      # seq 2
        self.settle(m)
        self.assertEqual(self.log[2:], [("stopped", 1, True, None, 2)])
        self.assertEqual(m.view().pub("pulse"), {"n": 2})
        self.world.set("player.moving", True)
        self.advance(m, 1.0)
        self.advance(m, 2.5)
        self.assertEqual(self.log[3:], [("waited", 2, 2.0)])
        self.advance(m, 0.5)                                                        # 3 s: it did not stop
        self.assertEqual(self.log[4:], [("stopped", 2, False, True, None), ("exit", "calibrated")])
        self.assertEqual((m.phase, m.end), ("done", {"reason": "done", "detail": "calibrated"}))
        self.assertEqual(self.world._watches, {})

    def test_it_goes_on_through_the_mailbox(self):
        def activity(m, ev):
            yield m.wait_for({"path": "player.moving", "eq": False})
            self.log.append(("goes on", threading.current_thread().name))

        self.world.set("player.moving", False)                                      # it holds already
        m = self.started(self.spec(activity), source=self.world, name="cal")
        self.assertEqual(self.log, [("goes on", "wuxiankit-lab-cal")])

    def test_an_activity_ends_with_its_state(self):
        def activity(m, ev):
            try:
                yield m.wait(1.0)
                self.log.append("never: after the wait")
                yield m.wait_for({"path": "player.moving", "eq": False})
            finally:
                self.log.append("the generator was closed")

        m = self.started(self.spec(activity), source=self.world)
        self.advance(m, 0.5)
        self.post(m, "skip")
        self.assertEqual(self.log, ["the generator was closed", ("exit", "skip")])   # clean-up belongs in exit
        self.advance(m, 5.0)
        self.world.set("player.moving", False)
        self.settle(m)
        self.assertEqual(self.log, ["the generator was closed", ("exit", "skip")])
        self.assertEqual((m.state, m.phase, self.world._watches), ("idle", "running", {}))

    def test_a_wait_for_ends_with_its_state_too(self):
        def activity(m, ev):
            yield m.wait_for({"path": "player.moving", "eq": False}, 2)
            self.log.append("never")

        m = self.started(self.spec(activity), source=self.world)
        self.assertEqual(len(self.world._watches), 1)
        self.post(m, "skip")
        self.assertEqual(self.world._watches, {})
        self.advance(m, 5.0)
        self.assertEqual(self.log, [("exit", "skip")])

    def test_one_that_raises_fails_the_run(self):
        def activity(m, ev):
            yield m.wait(1.0)
            raise RuntimeError("no model")

        m = self.started(self.spec(activity))
        with quiet() as err:
            self.advance(m, 1.0)
        self.assertEqual((m.phase, m.end), ("failed", {"reason": "error",
                                                       "detail": "calibrating: activity: RuntimeError: no model"}))
        self.assertEqual(self.log, [("exit", "activity")])                          # exit ran all the same
        self.assertIn("Traceback", err.getvalue())                                  # the stack goes to the log
        self.assertIn("activity failed: RuntimeError: no model", self.notes[-1])

    def test_what_it_may_yield(self):
        def activity(m, ev):
            yield 5

        with quiet():
            m = self.started(self.spec(activity))
        self.assertEqual(m.end["reason"], "error")
        self.assertIn("an activity yields m.wait(seconds) or m.wait_for(cond, seconds)", m.end["detail"])
        for bad in (lambda: lab.sm.wait(-1), lambda: lab.sm.wait("1"), lambda: lab.sm.wait_for({"path": "a.b"}),
                    lambda: lab.sm.wait_for({"path": "a.b", "eq": 1}, -1)):
            with self.assertRaises(ValueError):
                bad()

    def test_a_plain_function_just_runs(self):
        m = self.started(self.spec(lambda m, ev: self.log.append("ran")))
        self.assertEqual((self.log, m.phase), (["ran"], "running"))


class Pausing(Base):
    def spec(self):
        return {"initial": "a", "pause": lambda m: (self.log.append("pause hook"), m.publish("keys", {})),
                "resume": lambda m: self.log.append("resume hook"),
                "states": {"a": {"enter": lambda m, ev: m.publish("keys", {"W": True}),
                                 "exit": self.say("exit a"), "every": {"e": 0.25}, "after": {"t": 1.0},
                                 "on": {"e": self.say("e"), "t": self.say("t"), "x": self.say("x")}}}}

    def test_time_stands_still(self):
        m = self.started(self.spec())
        self.advance(m, 0.5, step=0.25)
        self.assertEqual(self.log, [("e", "e"), ("e", "e")])
        del self.log[:]
        m.pause()
        self.settle(m)
        self.assertEqual((m.phase, self.cells(m)["phase"], self.cells(m)["pub"]), ("paused", "paused", {"keys": {}}))
        self.advance(m, 100.0, step=10.0)
        m.post("x")                                                                 # waits in the mailbox
        self.settle(m)
        self.assertEqual(self.log, ["pause hook"])
        m.pause()                                                                   # again: nothing
        m.resume()
        self.settle(m)
        self.assertEqual((m.phase, self.log), ("running", ["pause hook", "resume hook", ("x", "x")]))
        del self.log[:]
        self.advance(m, 0.25)
        self.assertEqual(self.log, [("e", "e")])                                    # what was left of its period
        self.advance(m, 0.125)
        self.assertEqual(self.log, [("e", "e")])
        self.advance(m, 0.125)
        self.assertEqual(self.log, [("e", "e"), ("t", "t"), ("e", "e")])            # 0.5 s were left of `after`
        self.assertEqual([r["to"] for r in m.log() if r["path"].endswith(".phase")], ["running", "paused", "running"])

    def test_an_activity_does_not_go_on_while_paused(self):
        def activity(m, ev):
            yield m.wait(1.0)
            self.log.append("goes on")

        m = self.started({"initial": "a", "states": {"a": {"activity": activity}}})
        self.advance(m, 0.5)
        m.pause()
        self.advance(m, 10.0)
        self.assertEqual(self.log, [])
        m.resume()
        self.advance(m, 0.5)
        self.assertEqual(self.log, ["goes on"])

    def test_a_when_is_kept_and_posted_after(self):
        world = lab.Tree(clock=self.clock)
        m = self.started({"initial": "a", "states": {"a": {"when": {"stuck": {"path": "p.moving", "eq": False}},
                                                           "on": {"stuck": self.say("stuck")}}}}, source=world)
        m.pause()
        self.settle(m)
        world.set("p.moving", False)
        self.settle(m)
        self.assertEqual(self.log, [])
        m.resume()
        self.settle(m)
        self.assertEqual(self.log, [("stuck", "stuck")])

    def test_cancel_while_paused(self):
        m = self.started(self.spec())
        m.pause()
        m.cancel()
        self.settle(m)
        self.assertEqual((m.phase, m.end, self.log), ("cancelled", {"reason": "cancelled"},
                                                      ["pause hook", ("exit a", "cancel")]))
        m.resume()                                                                  # over: nothing
        self.advance(m, 5.0)
        self.assertEqual(m.phase, "cancelled")
        with self.assertRaises(ValueError):
            m.cancel("tired")

    def test_pause_resume_cancel_may_be_posted(self):
        m = self.started(self.spec())
        self.post(m, "pause")
        self.assertEqual(m.phase, "paused")
        self.post(m, "resume")
        self.assertEqual(m.phase, "running")
        self.post(m, "cancel")
        self.assertEqual(m.phase, "cancelled")


class Ending(Base):
    def test_done_and_fail_in_on(self):
        spec = {"initial": "a", "states": {"a": {"exit": self.say("exit a"), "on": {
            "arrived": {"done": "arrived"}, "fine": {"done": True}, "found": {"done": {"x": 1}, "detail": "by luck"},
            "give_up": {"fail": "timeout"}, "lost": {"fail": "lost", "detail": "off the route",
                                                     "action": self.say("action")}}}}}
        for event, phase, end in (("arrived", "done", {"reason": "done", "detail": "arrived"}),
                                  ("fine", "done", {"reason": "done"}),
                                  ("found", "done", {"reason": "done", "detail": "by luck", "result": {"x": 1}}),
                                  ("give_up", "failed", {"reason": "timeout"}),
                                  ("lost", "failed", {"reason": "lost", "detail": "off the route"})):
            del self.log[:]
            m = self.started(spec)
            self.post(m, event)
            self.assertEqual((m.phase, m.end, self.cells(m)["end"]), (phase, end, end), event)
            self.assertEqual(self.log, ([("action", "lost")] if event == "lost" else []) + [("exit a", event)])
            self.assertEqual([(r["path"].rsplit(".", 1)[1], r["by"]) for r in m.log()[-2:]],
                             [("phase", event), ("end", event)])                    # one batch, named by the event
            self.assertEqual(m.log()[-1]["batch"], m.log()[-2]["seq"])

    def test_done_and_fail_in_a_handler(self):
        def finish(m, ev):
            m.done({"at": 3}, "home")
            m.post("more")                                                          # the run is over: never handled
            self.log.append("returns first")

        m = self.started({"initial": "a", "states": {"a": {"exit": self.say("exit a"),
                                                           "on": {"finish": finish, "more": self.say("more"),
                                                                  "bad": lambda m, ev: m.fail("blocked", "a wall"),
                                                                  "worse": lambda m, ev: m.fail("tired")}}}})
        self.post(m, "finish")
        self.assertEqual((m.phase, m.end), ("done", {"reason": "done", "detail": "home", "result": {"at": 3}}))
        self.assertEqual(self.log, ["returns first", ("exit a", "finish")])
        m.start()
        self.settle(m)
        self.post(m, "bad")
        self.assertEqual((m.phase, m.end), ("failed", {"reason": "blocked", "detail": "a wall"}))
        m.start()
        self.settle(m)
        with quiet():
            self.post(m, "worse")                                                   # no reason of the list: an error
        self.assertEqual((m.phase, m.end["reason"]), ("failed", "error"))
        self.assertIn("'tired' is no reason", m.end["detail"])

    def test_from_another_thread(self):
        m = self.started(SIMPLE)
        m.fail("halted", "the device said stop")
        self.settle(m)
        self.assertEqual((m.phase, m.end), ("failed", {"reason": "halted", "detail": "the device said stop"}))
        m.start()
        m.done()
        self.settle(m)
        self.assertEqual((m.run, m.phase, m.end), (2, "done", {"reason": "done"}))

    def test_a_handler_that_raises(self):
        def boom(m, ev):
            raise KeyError("route")

        spec = {"initial": "a", "states": {
            "a": {"exit": self.say("exit a"), "on": {"act": boom, "move": {"to": "b", "action": boom},
                                                     "enter": "c", "guard": {"to": "b", "guard": boom}}},
            "b": {"enter": self.say("enter b")},
            "c": {"enter": boom, "exit": self.say("exit c")}}}
        for event, where, log in (("act", "a: on.act", [("exit a", "act")]),
                                  ("move", "a: on.move", [("exit a", "move")]),            # b was never entered
                                  ("guard", "a: on.guard: guard", [("exit a", "guard")]),
                                  ("enter", "c: enter", [("exit a", "enter"), ("exit c", "enter")])):
            del self.log[:]
            m = self.machine(spec)
            m.start()
            with quiet() as err:
                self.settle(m)
                self.post(m, event)
            self.assertEqual((m.phase, m.end), ("failed", {"reason": "error",
                                                           "detail": f"{where}: KeyError: 'route'"}), event)
            self.assertEqual(self.log, log, event)
            self.assertIn("Traceback", err.getvalue())

    def test_an_exit_that_raises_does_not_hide_why_it_ended(self):
        def boom(m, ev):
            raise KeyError("route")

        m = self.started({"initial": "a", "states": {"a": {"exit": boom, "on": {"x": {"fail": "timeout"}}}}})
        with quiet():
            self.post(m, "x")
        self.assertEqual((m.phase, m.end), ("failed", {"reason": "timeout"}))

    def test_enter_may_end_the_run(self):
        m = self.started({"initial": "a", "states": {"a": {"enter": lambda m, ev: m.done(detail="at once"),
                                                           "exit": self.say("exit a"), "after": {"t": 1},
                                                           "on": {"t": self.say("t")}}}})
        self.assertEqual((m.phase, m.end, self.log), ("done", {"reason": "done", "detail": "at once"},
                                                      [("exit a", "start")]))
        self.advance(m, 5)
        self.assertEqual(len(self.log), 1)

    def test_publish(self):
        m = self.started(SIMPLE)
        m.publish("keys", {"W": True})
        m.publish("pulse", {"n": 1, "key": "A", "ms": 120})
        m.publish("keys", {"W": True})                                              # the same: no record
        self.assertEqual(self.cells(m)["pub"], {"keys": {"W": True}, "pulse": {"n": 1, "key": "A", "ms": 120}})
        self.assertEqual([(r["path"], r["by"]) for r in m.log()[-2:]],
                         [(m.path + ".pub.keys", "publish"), (m.path + ".pub.pulse", "publish")])
        m.publish("pulse", None)
        self.assertEqual(self.cells(m)["pub"], {"keys": {"W": True}})
        for bad in ("a.b", "", 3):
            with self.assertRaises(ValueError):
                m.publish(bad, 1)


class Needs(Base):
    def setUp(self):
        super().setUp()
        self.world = lab.Tree(clock=self.clock)
        self.spec = {"initial": "a", "needs": {"when": {"path": "ui.window.MailFrame.open", "ne": True},
                                               "machines": {"act.calibrate": "done"}, "timeout": 30},
                     "states": {"a": {"enter": self.say("enter a")}}}

    def test_it_waits_for_what_it_needs(self):
        self.world.set("ui.window.MailFrame.open", True)
        m = self.started(self.spec, source=self.world)
        self.assertEqual((m.phase, m.state, self.log), ("waiting", None, []))
        self.assertEqual(self.cells(m), {"run": 1, "phase": "waiting", "waiting": [
            {"when": {"path": "ui.window.MailFrame.open", "ne": True}},
            {"machine": "act.calibrate", "phase": "done"}]})
        self.post(m, "x")                                                           # not running yet: dropped
        self.assertEqual(m.stats["stale"], 1)
        self.world.delete("ui.window.MailFrame.open")
        self.settle(m)
        self.assertEqual(m.phase, "waiting")                                        # one of two
        self.world.set("sm.act.calibrate.phase", "done")
        self.settle(m)
        self.assertEqual((m.phase, m.state, self.log), ("running", "a", [("enter a", "start")]))
        self.assertEqual(self.cells(m), {"run": 1, "phase": "running", "state": "a"})
        self.advance(m, 60)
        self.assertEqual(m.phase, "running")                                        # its timeout ended with the wait
        self.assertEqual(self.world._watches, {})

    def test_blocked_after_its_timeout(self):
        m = self.started(self.spec, source=self.world)
        self.assertEqual(self.cells(m)["waiting"], [{"machine": "act.calibrate", "phase": "done"}])
        self.advance(m, 29)
        self.assertEqual(m.phase, "waiting")
        self.advance(m, 1)
        self.assertEqual((m.phase, m.end), ("failed", {"reason": "blocked",
                                                       "detail": "what it needs did not come in 30 s"}))
        self.assertEqual((self.log, self.cells(m).get("waiting"), self.world._watches), ([], None, {}))

    def test_nothing_lacking_begins_at_once_and_cancel_ends_the_wait(self):
        self.world.set("sm.act.calibrate.phase", "done")
        m = self.started(self.spec, source=self.world)
        self.assertEqual((m.phase, self.log), ("running", [("enter a", "start")]))
        self.world.delete("sm.act.calibrate.phase")
        m.start(restart=True)
        self.settle(m)
        self.assertEqual(m.phase, "waiting")
        m.cancel()
        self.settle(m)
        self.assertEqual((m.phase, m.end, self.world._watches), ("cancelled", {"reason": "cancelled"}, {}))


class Outer(Base):
    def test_halted_preempted_manual(self):
        spec = {"initial": "a", "states": {"a": {"exit": self.say("exit a")}}}
        m = self.started(spec)
        self.post(m, "halted", {"detail": "the device lost the link"})
        self.assertEqual((m.phase, m.end), ("failed", {"reason": "halted", "detail": "the device lost the link"}))
        m = self.started(spec)
        self.post(m, "preempted")
        self.assertEqual(m.phase, "paused")
        m = self.started(spec)
        self.post(m, "manual")
        self.assertEqual(m.phase, "paused")                                         # on_manual: pause
        m = self.started(dict(spec, on_manual="cancel"))
        self.post(m, "manual")
        self.assertEqual((m.phase, m.end), ("cancelled", {"reason": "manual"}))
        m = self.started(dict(spec, on_manual="ignore"))
        self.post(m, "manual")
        self.assertEqual(m.phase, "running")

    def test_a_state_may_handle_them_itself(self):
        m = self.started({"initial": "a", "states": {"a": {"on": {"halted": "b", "manual": self.say("manual")}},
                                                     "b": {}}})
        self.post(m, "manual")
        self.post(m, "halted")
        self.assertEqual((m.phase, m.state, self.log), ("running", "b", [("manual", "manual")]))


class Sharing(Base):
    def test_two_machines_in_one_tree_see_each_other(self):
        tree = lab.Tree(clock=self.clock)
        first = self.machine({"initial": "a", "states": {"a": {"on": {"x": {"done": True}}}}}, name="first",
                             tree=tree)
        second = self.machine({"initial": "a", "needs": {"machines": {"local.first": "done"}},
                               "states": {"a": {}}}, name="second", tree=tree)
        first.start()
        second.start()
        self.settle(first, second)
        self.assertEqual((first.phase, second.phase), ("running", "waiting"))
        first.post("x")
        self.settle(first)
        self.settle(second)
        self.assertEqual((first.phase, second.phase), ("done", "running"))
        self.assertEqual(sorted(tree.snapshot("sm.local")), ["first", "second"])
        seqs = [r["seq"] for r in tree.records()]
        self.assertEqual(seqs, list(range(1, len(seqs) + 1)))                       # one tree, one count

    def test_another_clock_only_between_runs(self):
        m = self.started(SIMPLE)
        with self.assertRaises(lab.MachineError):
            m.use_clock(lab.FakeClock())
        m.cancel()
        self.settle(m)
        m.use_clock(lab.FakeClock(50.0))
        m.start()
        self.settle(m)
        self.assertEqual(m.phase, "running")

    def test_the_real_clock(self):
        m = lab.Machine({"initial": "a", "states": {"a": {"after": {"t": 0.05}, "on": {"t": {"done": "in time"}}}}})
        self.addCleanup(m.close)
        m.start()
        self.assertEqual(m.wait_end(timeout=10), {"ok": True, "run": 1, "phase": "done", "reason": "done",
                                                  "detail": "in time"})


if __name__ == "__main__":
    unittest.main()
