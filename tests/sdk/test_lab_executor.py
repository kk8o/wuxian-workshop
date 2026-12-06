"""wuxiankit.lab's Executor (sdk/python/wuxiankit_lab.py): what acts is aligned with what a machine publishes, by
state: keys(held) when pub.keys changes while the machine runs, pulse(p) for a pub.pulse.n not seen yet, and
release(why) when keys is empty or absent, when the machine no longer runs, when its beat stood still for 3 seconds,
when the game reloaded, when the executor is closed. A record that was lost does no harm: the next look is right.
Logic only: the functions here write down what they were called with."""
import contextlib
import io
import unittest

from tests.sdk.test_sdk import load_sdk

wk = load_sdk()
lab = wk.lab
COLLECT = "sm.mail.collect"


def quiet():
    return contextlib.redirect_stderr(io.StringIO())


class Base(unittest.TestCase):
    def setUp(self):
        self.calls = []

    def executor(self, store, machine="mail.collect", **options):
        ex = lab.Executor(store, machine, keys=lambda held: self.calls.append(("keys", held)),
                          pulse=lambda p: self.calls.append(("pulse", p)),
                          release=lambda why: self.calls.append(("release", why)), **options)
        self.addCleanup(ex.close)
        return ex

    def took(self):
        calls, self.calls[:] = list(self.calls), []
        return calls


class Following(Base):
    """a Mirror of the game's machine, fed by FakeGame"""

    def setUp(self):
        super().setUp()
        self.game = lab.FakeGame(epochs=True)
        self.mirror = lab.Mirror([COLLECT], call=self.game.call, clock=self.game.clock)
        self.game.feed(self.mirror)
        self.game.add(self.mirror)                                                  # advance() ticks it

    def running(self, **pub):
        self.game.machine("mail.collect", run=1, phase="running", state="taking", beat=0, pub=pub)

    def beats(self, seconds):
        """the machine's beat every second, for that long"""
        for _ in range(seconds):
            self.game.advance(1.0)
            self.game.beat("mail.collect")

    def test_keys(self):
        ex = self.executor(self.mirror)
        self.assertEqual((self.took(), ex.held), ([], False))                       # nothing there yet
        self.running(keys={"F": True})
        self.assertEqual(self.took(), [("keys", {"F": True})])
        self.assertEqual((ex.held, ex.keys, ex.reason), (True, {"F": True}, None))
        self.game.set(f"{COLLECT}.pub.keys", {"F": True, "H": True})
        self.game.set(f"{COLLECT}.state", "sorting")                                # another cell: nothing to do
        self.game.set(f"{COLLECT}.pub.keys", {"F": True, "H": False, "J": 0})       # only what is down counts
        self.game.set(f"{COLLECT}.pub.keys", ["F", "G"])                            # (a list of names will do)
        self.assertEqual(self.took(), [("keys", {"F": True, "H": True}), ("keys", {"F": True}),
                                       ("keys", {"F": True, "G": True})])

    def test_empty_or_absent_keys_release(self):
        ex = self.executor(self.mirror)
        self.running(keys={"F": True})
        self.game.set(f"{COLLECT}.pub.keys", {})
        self.assertEqual(self.took(), [("keys", {"F": True}), ("release", "empty")])
        self.assertEqual((ex.held, ex.keys, ex.reason), (False, {}, "empty"))
        self.game.set(f"{COLLECT}.pub.keys", {"F": False})                          # still nothing down: not again
        self.game.set(f"{COLLECT}.pub.keys", {"G": True})
        self.game.set(f"{COLLECT}.pub.keys", [])                                    # an empty table as JSON has it
        self.game.set(f"{COLLECT}.pub.keys", {"G": True})
        self.game.delete(f"{COLLECT}.pub.keys")
        self.assertEqual(self.took(), [("keys", {"G": True}), ("release", "empty"), ("keys", {"G": True}),
                                       ("release", "empty")])

    def test_the_machine_no_longer_runs(self):
        self.executor(self.mirror)
        self.running(keys={"F": True})
        self.game.machine("mail.collect", phase="paused")
        self.assertEqual(self.took(), [("keys", {"F": True}), ("release", "phase")])
        self.game.machine("mail.collect", phase="running")                          # it goes on: held again
        self.game.machine("mail.collect", phase="failed", end={"reason": "blocked"})
        self.game.set(f"{COLLECT}.pub.keys", {"F": True, "H": True})                # over: whatever it says
        self.assertEqual(self.took(), [("keys", {"F": True}), ("release", "phase")])
        self.game.machine("mail.collect", run=2, phase="waiting", end=None)
        self.assertEqual(self.took(), [])                                           # waiting is not running
        self.game.machine("mail.collect", phase="running")
        self.assertEqual(self.took(), [("keys", {"F": True, "H": True})])

    def test_the_beat_stands_still(self):
        ex = self.executor(self.mirror)
        self.running(keys={"F": True})
        self.beats(20)                                                              # 20 s straight ahead
        self.assertEqual(self.took(), [("keys", {"F": True})])
        self.game.advance(2.75, step=0.25)                                          # no beat, no record at all
        self.assertEqual(self.took(), [])
        self.game.advance(0.25)
        self.assertEqual(self.took(), [("release", "silent")])                      # 3 s: the link may be gone
        self.assertEqual((ex.held, ex.reason), (False, "silent"))
        self.game.advance(60.0, step=0.5)
        self.game.set(f"{COLLECT}.pub.keys", {"F": True, "H": True})                # a record, but no beat: no
        self.assertEqual(self.took(), [])
        self.game.beat("mail.collect")                                              # it lives: what it says now
        self.assertEqual(self.took(), [("keys", {"F": True, "H": True})])

    def test_a_machine_without_a_beat_cannot_hold_long(self):
        self.executor(self.mirror)
        self.game.machine("mail.collect", run=1, phase="running", pub={"keys": {"F": True}})  # no beat cell
        self.game.advance(3.0, step=0.5)
        self.assertEqual(self.took(), [("keys", {"F": True}), ("release", "silent")])

    def test_the_silence_is_a_choice(self):
        self.executor(self.mirror, silence=1.0)
        other = []
        lab.Executor(self.mirror, "mail.collect", keys=lambda held: other.append("keys"),
                     release=other.append, silence=None)                            # no beat watch at all
        self.running(keys={"F": True})
        self.game.advance(1.0, step=0.25)
        self.assertEqual(self.took(), [("keys", {"F": True}), ("release", "silent")])
        self.game.advance(600.0, step=60.0)
        self.assertEqual(other, ["keys"])

    def test_pulses(self):
        self.running(keys={"F": True}, pulse={"n": 4, "key": "H", "ms": 120})
        self.executor(self.mirror)
        self.assertEqual(self.took(), [("keys", {"F": True})])                      # the pulse that was there: old news
        self.game.set(f"{COLLECT}.pub.pulse", {"n": 5, "key": "J", "ms": 80})
        self.assertEqual(self.took(), [("pulse", {"n": 5, "key": "J", "ms": 80})])
        self.game.set(f"{COLLECT}.pub.pulse", {"n": 5, "key": "J", "ms": 90})       # the same n: not again
        self.game.set(f"{COLLECT}.state", "sorting")
        self.game.beat("mail.collect")
        self.assertEqual(self.took(), [])
        self.game.set(f"{COLLECT}.pub.pulse", {"n": 6, "key": "H", "ms": 80})
        self.game.delete(f"{COLLECT}.pub.pulse")                                    # a new run clears it ...
        self.game.set(f"{COLLECT}.pub.pulse", {"n": 1, "key": "H", "ms": 80})       # ... and counts from 1
        self.game.set(f"{COLLECT}.pub.pulse", {"key": "H"})                         # no n: no pulse
        self.assertEqual([p["n"] for kind, p in self.took() if kind == "pulse"], [6, 1])

    def test_no_pulse_unless_it_runs_and_lives(self):
        self.executor(self.mirror)
        self.running(keys={"F": True})
        self.game.machine("mail.collect", phase="paused")
        self.game.set(f"{COLLECT}.pub.pulse", {"n": 1})
        self.game.machine("mail.collect", phase="running")
        self.assertEqual(self.took(), [("keys", {"F": True}), ("release", "phase"), ("keys", {"F": True})])
        self.game.advance(3.0, step=0.5)                                            # silent
        self.game.set(f"{COLLECT}.pub.pulse", {"n": 2})                             # who knows how old it is
        self.game.beat("mail.collect")
        self.assertEqual(self.took(), [("release", "silent"), ("keys", {"F": True})])    # ... never fired late
        self.game.set(f"{COLLECT}.pub.pulse", {"n": 3})
        self.assertEqual(self.took(), [("pulse", {"n": 3})])

    def test_the_game_reloaded(self):
        ex = self.executor(self.mirror)
        self.running(keys={"F": True})
        self.game.advance(1.0)
        self.game.reload()
        self.game.set(f"{COLLECT}.pub.x", 1)                                        # the first record of the new one
        self.assertEqual(self.took(), [("keys", {"F": True}), ("release", "reload")])    # once, and that is why
        self.assertEqual((ex.held, ex.reason, self.mirror.epoch), (False, "reload", 2))
        self.game.machine("mail.collect", run=1, phase="running", beat=0, pub={"keys": {"G": True}})
        self.assertEqual(self.took(), [("keys", {"G": True})])

    def test_a_reload_releases_even_when_nothing_was_held(self):
        self.executor(self.mirror)
        self.running()
        self.game.reload()
        self.game.advance(34560.0, step=60.0)                                       # the watch's renewal finds it
        self.assertEqual(self.took(), [("release", "reload")])
        self.game.reload()
        self.game.advance(34560.0, step=60.0)                                       # no machine was in the copy
        self.assertEqual(self.took(), [("release", "reload")])

    def test_a_lost_record_does_no_harm(self):
        self.mirror.lease = 0
        self.executor(self.mirror)
        self.running(keys={"F": True})
        self.game.lose(1)
        self.game.set(f"{COLLECT}.pub.keys", {})                                    # "let go" never arrives
        self.assertEqual(self.took(), [("keys", {"F": True})])
        self.beats(2)                                                               # the next records show the jump
        self.assertEqual(self.took(), [("release", "empty")])                       # read from the game: aligned

    def test_before_the_mirror_has_read(self):
        game = lab.FakeGame()
        mirror = lab.Mirror([COLLECT], call=game.call, clock=game.clock)            # nothing feeds it yet
        game.machine("mail.collect", run=1, phase="running", beat=0, pub={"keys": {"F": True}, "pulse": {"n": 9}})
        self.executor(mirror)
        self.assertEqual(self.took(), [])
        mirror.tick()                                                               # the first read
        self.assertEqual(self.took(), [("keys", {"F": True})])                      # held; the old pulse is not fired

    def test_close(self):
        ex = self.executor(self.mirror)
        self.running(keys={"F": True})
        ex.close()
        self.assertEqual(self.took(), [("keys", {"F": True}), ("release", "closed")])
        self.game.set(f"{COLLECT}.pub.keys", {"G": True})
        self.game.advance(10.0, step=1.0)
        ex.close()
        self.assertEqual(self.took(), [])
        self.assertEqual((self.mirror._subs, self.mirror._ticks), ({}, {}))

    def test_a_function_that_raises(self):
        seen = []
        lab.Executor(self.mirror, "mail.collect", keys=lambda held: 1 / 0, release=seen.append)
        with quiet() as err:
            self.running(keys={"F": True})
            self.game.set(f"{COLLECT}.pub.keys", {})
        self.assertEqual(seen, ["empty"])                                           # the next call comes all the same
        self.assertIn("ZeroDivisionError", err.getvalue())

    def test_taken_over_by_a_test(self):
        clock = lab.FakeClock(500.0)                                                # the code's own clock
        tree = lab.Tree(clock=clock)
        ex = self.executor(tree, "mail.collect")
        machine = lab.Machine({"initial": "a", "states": {"a": {}}}, clock=clock)
        self.addCleanup(machine.close)
        game = lab.FakeGame()
        game.take(ex, machine)
        self.assertIs(ex.clock, game.clock)
        self.assertIs(machine.clock, game.clock)
        tree.patch({f"{COLLECT}.run": 1, f"{COLLECT}.phase": "running", f"{COLLECT}.pub.keys": {"F": True}})
        game.advance(3.0, step=1.0)                                                 # its ticks come from advance
        self.assertEqual(self.took(), [("keys", {"F": True}), ("release", "silent")])

    def test_names(self):
        self.assertEqual(lab.Executor(self.mirror, "sm.mail.collect").path, COLLECT)
        with self.assertRaises(ValueError):
            lab.Executor(self.mirror, "mail collect")
        with self.assertRaises(ValueError) as cm:
            lab.Executor(self.mirror, "mail.sort")                                  # the mirror does not copy it
        self.assertIn("is not in this mirror", str(cm.exception))


class WithALocalMachine(Base):
    """the same logic on the Tree of a Machine of this process"""

    def test_it_follows_the_machine(self):
        clock = lab.FakeClock()

        def sort(m, ev):
            m.data["n"] = m.data.get("n", 0) + 1
            m.publish("pulse", {"n": m.data["n"], "key": ev["key"], "ms": 100})

        m = lab.Machine({"initial": "taking", "beat": 1, "states": {
            "taking": {"enter": lambda m, ev: m.publish("keys", {"F": True}),
                        "exit": lambda m, ev: m.publish("keys", {}),               # clean-up in exit
                        "on": {"sort": "sorting", "taken": {"done": "taken"}}},
            "sorting": {"enter": sort, "after": {"stacked": 0.25}, "on": {"stacked": "taking"}}}},
            name="collect", clock=clock)
        self.addCleanup(m.close)
        ex = self.executor(m.tree, m.path)

        def advance(seconds):
            clock.advance(seconds)
            self.assertTrue(m.settle())
            m.tree.tick()

        m.start()
        self.assertTrue(m.settle())
        self.assertEqual(self.took(), [("keys", {"F": True})])
        m.post("sort", {"key": "H"})
        self.assertTrue(m.settle())
        self.assertEqual(self.took(), [("release", "empty"), ("pulse", {"n": 1, "key": "H", "ms": 100})])
        advance(0.25)
        self.assertEqual(self.took(), [("keys", {"F": True})])
        for _ in range(10):
            advance(1.0)                                                            # its beat keeps it held
        self.assertEqual(self.took(), [])
        m.post("taken")
        self.assertTrue(m.settle())
        self.assertEqual(self.took(), [("release", "empty")])                       # exit let go before it ended
        self.assertEqual((ex.held, m.phase), (False, "done"))
        m.start()
        self.assertTrue(m.settle())
        m.pause()
        self.assertTrue(m.settle())
        self.assertEqual(self.took(), [("keys", {"F": True}), ("release", "phase")])


if __name__ == "__main__":
    unittest.main()
