"""The state layer end to end with WuxianKit itself (tests/support/kitgame.py: the framework's own Lua in the mock
client, the real WoWBridge and link, a Service; WUXIAN_KIT names its repository, the tests are skipped without it):
the lab modules switched on, a machine an extension of the game defines (it publishes pub.keys and pub.pulse and
declares a beat), started through its start capability with its category let go without asking. On this side the
daemon's own parts take what the game sends: the reactions engine opens the temporary app that hears
state:sm.<machine> (LocalExt.reactions_hear, kit.app.open) and hands each item of its wakes to the extension that hears
it (Reactions.item), the SDK's Extension takes the notification heard {entry, item} as the workshop sends it, a
Mirror follows (lab.state.follow: its reads are ext.call, answered by the game through the link) and an Executor
gets the keys and the pulses. Then the machine is paused, resumed and finished, its heartbeat stops (the game's clock
stands still while this side's goes on), the UI reloads, an item is lost on its way; and the game's own waits are
seen through, their end heard only by one who listens.
No hardware: the executor's functions write down what they were told. What is not here: a process of the extension's
own and the host's pipe to it (tests/daemon/test_state_process.py), the screen (the mock client hands the frames'
bytes over), a real game."""
import asyncio
import tempfile
import unittest
from pathlib import Path

from tests.sdk.test_sdk import load_sdk
from tests.support import kitgame
from wuxianworkshop.daemon.api import ApiError

wk = load_sdk()
lab = wk.lab
COLLECT = "sm.demo.collect"

# an extension in the game: its machine collects (F held, one tap as it sets out), sorts when told (another tap),
# ends when the program reports it taken; its exit lets the keys go. plan: it publishes what it is given
MACHINE = """
local demo = WuxianKit:Extension("demo", { title = "Demo" })
demo:Scope("mail", "Mail")
__collect = WuxianKit:Lab("sm"):Machine(demo, "collect", {
    title = "Collect", doc = "collects the mail", args = { sender = "string" },
    confirm = { title = "Collect the mail", category = "mail" }, accepts = { "taken", "sort", "plan" }, beat = 1,
    initial = "taking", states = {
        taking = {
            enter = function(m) m:Publish("keys", { F = true }) m:Publish("pulse", { n = 1, key = "1", ms = 50 }) end,
            exit = function(m) m:Publish("keys", {}) end,
            on = { taken = { done = "taken" },
                plan = function(m, ev) m:Publish("plan", ev.data) end,
                sort = function(m)
                    m.data.n = (m.data.n or 1) + 1
                    m:Publish("pulse", { n = m.data.n, key = "H", ms = 80 })
                end } } } })
"""


class GameClock(lab.Clock):
    """the mock game's time as a lab clock (what a wait of the game's goes by)"""

    def __init__(self, game):
        self.game = game

    def now(self):
        return self.game.now()


@unittest.skipIf(kitgame.MISSING, kitgame.MISSING)
class StateLayer(unittest.TestCase):
    STANDBY = True                       # the link stands by, as an installed WoWBridge's does (StateLayerAlways: not)

    def setUp(self):
        self.game = game = kitgame.KitGame(self, lab=("sm",), standby=self.STANDBY)   # the player ticks sm: state
                                                                                        # goes on with it
        self.define()
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        # the local extension's program: it follows the machine and aligns an executor to it
        self.ext = wk.Extension("collector", folder=Path(tmp.name))
        self.clock = lab.FakeClock()                                      # this computer's time
        self.mirror = lab.state.follow(self.ext, [COLLECT], ticker=False, clock=self.clock)
        self.told, self.synced = [], []
        self.mirror.on_sync(self.synced.append)
        self.ex = lab.Executor(self.mirror, "demo.collect", keys=lambda held: self.told.append(("keys", held)),
                               pulse=lambda p: self.told.append(("pulse", p["n"], p["key"])),
                               release=lambda why: self.told.append(("release", why)))
        self.addCleanup(self.ex.close)
        self.t = wk.ExtensionTest(self.ext)
        self.addCleanup(self.t.close)
        self.asked = []                                                   # what the program called, in order
        for name in lab.FakeGame.CAPS:                                    # its ext.call goes to the game, by the link
            self.t.answer(lab.cap(name), lambda args, name=lab.cap(name): self.ask(name, args))
        self.t.initialize()
        # the daemon's side: the reactions engine hears for the extension and hands it what it hears
        self.reactor, self.cursor, self.drop, self.heard = game.svc.reactor, 0, None, []
        self.reactor._listeners = lambda: {"collector": self.ext.describe()["hears"]}
        self.reactor._heard_by = self.hand
        self.hear()
        self.mirror.tick()                                                # its first read

    def define(self):
        self.game.lua(MACHINE)
        self.assertTrue(self.game.ns[b"Act"](b"grant", b"demo.mail", True))      # the player lets Mail go unasked
        self.game.run(1)

    def ask(self, name, args):
        self.asked.append(name)
        return self.game.call(name, args)

    def hear(self):
        """the extension runs and hears: the temporary app is opened in the game with its entries"""
        asyncio.run(self.reactor.refresh())
        self.assertEqual(self.game.svc.localext.reactions_open, {"reactions": ["state:sm.demo.collect"]})

    def hand(self, eid, entry, item):
        """(Host.heard) the notification to the extension's process"""
        self.heard.append((entry, item))
        self.t.notify("heard", dict(entry=entry, item=item))

    def pump(self):
        """what the game sent up since the last look goes where the daemon takes it (Service.kit_event): the items
        of the reactions' app to the reactions engine, which tells the extensions that hear them"""
        events, self.cursor = self.game.page("app.reactions*", self.cursor)
        for e in events:
            for item in e["data"]["items"]:
                if self.drop is not None and self.drop(item):
                    continue                                              # lost on its way
                asyncio.run(self.reactor.item(item))
        self.t.settle()

    def step(self, seconds, game=True, sdk=True):
        """time passes: in the game (its frames, what it sends), on this computer (the mirror's ticks), or both"""
        for _ in range(int(round(seconds / 0.25))):
            if game:
                self.game.run(0.25)
                self.pump()
            if sdk:
                self.clock.advance(0.25)
                self.mirror.tick()

    def took(self):
        told, self.told[:] = list(self.told), []
        return told

    def start(self, **more):
        res = self.game.call("demo.collect.start", dict({"sender": "bank"}, **more))
        self.assertEqual((res["state"], res["auto"]), ("done", True), res)
        self.step(1)
        return res["steps"][0]["result"]["run"]

    def cells(self):
        return self.mirror.snapshot(COLLECT)

    def test_the_machine_followed_and_the_executor_aligned(self):
        game, mirror = self.game, self.mirror
        self.assertEqual((mirror.ready, mirror.stale, self.cells()), (True, False, {}))
        self.assertEqual(self.asked, ["lab.state.watch", "lab.state.get", "lab.state.changes"])
        leases = kitgame.kitmock.py(game.ns[b"State"][b"leases"])
        self.assertEqual(list(leases), [f"out:agent:{mirror.who}|{COLLECT}"])     # a lease of its own
        self.assertRegex(mirror.who, r"^collector\.\d+$")
        del self.asked[:]

        self.assertEqual(self.start(), 1)
        self.assertEqual(self.took(), [("keys", {"F": True}), ("pulse", 1, "1")])
        self.assertEqual({k: self.cells()[k] for k in ("run", "phase", "state", "pub")},
                         {"run": 1, "phase": "running", "state": "taking",
                          "pub": {"keys": {"F": True}, "pulse": {"n": 1, "key": "1", "ms": 50}}})
        first = [item for _, item in self.heard]
        self.assertEqual([i["path"][len(COLLECT) + 1:] for i in first[:6]],
                         ["beat", "phase", "pub.keys", "pub.pulse", "run", "state"])      # one batch, by its paths
        self.assertEqual([i["prev"] for i in first], [0] + [i["seq"] for i in first[:-1]])
        self.assertEqual(({i["epoch"] for i in first}, {i["source"] for i in first}), ({mirror.epoch}, {"state"}))
        self.assertEqual({entry for entry, _ in self.heard}, {"state:sm.demo.collect"})

        self.step(5)                                                      # its heart beats: held, nothing asked
        self.assertEqual((self.took(), self.asked, mirror.gaps), ([], [], 0))
        self.assertGreaterEqual(self.cells()["beat"], 5)
        remote = lab.Game.of(self.ext)                                    # what the program tells the game
        self.assertEqual(remote.post("demo.collect", 1, "sort"), {"run": 1, "phase": "running"})
        self.step(1)
        self.assertEqual(self.took(), [("pulse", 2, "H")])

        self.assertEqual(remote.pause("demo.collect"), {"run": 1, "phase": "paused"})   # (a) paused: let go
        self.step(1)
        self.assertEqual((self.took(), self.ex.held, self.cells()["phase"]), ([("release", "phase")], False, "paused"))
        self.step(5)                                                      # no beat while it is paused: nothing more
        self.assertEqual(self.took(), [])

        proposal = remote.resume("demo.collect", 1)                       # (b) resumed: the player confirms it
        self.assertEqual((proposal["state"], proposal["steps"][0]["cap"]), ("pending", "lab.sm.resume"))
        self.step(1)
        self.assertEqual(self.took(), [])
        game.click_run()
        self.step(1)
        self.assertEqual((self.took(), self.cells()["phase"]), ([("keys", {"F": True})], "running"))
        self.assertEqual(remote.post("demo.collect", 1, "taken"), {"run": 1, "phase": "done"})   # ... and finished
        self.step(1)
        self.assertEqual(self.took(), [("release", "phase")])
        self.assertEqual({k: self.cells()[k] for k in ("phase", "end")},
                         {"phase": "done", "end": {"reason": "done", "detail": "taken"}})
        self.assertEqual(self.cells()["pub"]["keys"], [])                 # the keys let go: an empty table is []
        self.assertEqual(mirror.machine("demo.collect").wait_end(1, 0),
                         {"ok": True, "run": 1, "phase": "done", "reason": "done", "detail": "taken"})
        self.assertEqual((mirror.gaps, mirror.reads, mirror.rereads, self.asked[:3]),
                         (0, 1, 0, ["lab.sm.post", "lab.sm.pause", "lab.sm.resume"]))
        self.assertEqual(game.errors(), [])

    def test_a_second_run_whose_first_pulse_reads_like_the_first_runs(self):
        self.start()
        self.took()
        self.game.call("lab.sm.post", {"machine": "demo.collect", "run": 1, "event": "taken"})
        self.step(1)
        self.assertEqual(self.took(), [("release", "phase")])
        before = len(self.heard)
        self.assertEqual(self.start(), 2)
        paths = [item["path"][len(COLLECT) + 1:] for _, item in self.heard[before:before + 5]]
        self.assertEqual(paths, ["beat", "end", "phase", "pub.keys", "run"])      # no record of the pulse (nor of the
        self.assertEqual(self.took(), [("keys", {"F": True}), ("pulse", 1, "1")])           # state): it reads the same.
        self.assertEqual(self.game.errors(), [])                                  # It is one all the same

    def test_the_heartbeat_stops(self):
        """(c) the link goes quiet while the machine runs: the game's clock stands still, this computer's goes on"""
        self.start()
        self.step(3)
        self.assertEqual(self.took(), [("keys", {"F": True}), ("pulse", 1, "1")])
        self.step(1.75, game=False)                                       # (its last beat: up to a second ago)
        self.assertEqual((self.took(), self.ex.held), ([], True))
        self.step(1.5, game=False)                                        # 3 s without a beat: let go
        self.assertEqual((self.took(), self.ex.held, self.ex.reason), ([("release", "silent")], False, "silent"))
        self.step(20, game=False)
        self.assertEqual(self.took(), [])
        self.step(2)                                                      # the game is back, its heart beats on
        self.assertEqual(self.took(), [("keys", {"F": True})])            # as it is now: no pulse fired late
        self.assertEqual(self.game.errors(), [])

    def test_the_ui_reloads(self):
        """(d) /reload: another epoch. The mirror says so, the machine it copied ends there, the executor lets go"""
        game, mirror = self.game, self.mirror
        self.start()
        self.took()
        epoch, seq = mirror.epoch, mirror.seq
        game.reload()
        self.assertEqual(game.events("kit.ready")[-1]["version"], game.call("kit.manifest")["kit"])
        self.assertEqual([(m["id"], m["on"]) for m in game.call("kit.lab.list")], [("state", True), ("sm", True)])
        self.define()                                                     # (its files ran again)
        game.svc.localext.reactions_open.clear()                          # kit.ready: the app is opened again
        asyncio.run(game.svc.localext.reactions_hear_again())
        got = []
        mirror.on(COLLECT, lambda rec: got.append((rec["path"][len(COLLECT) + 1:], rec.get("to"), rec.get("reload"))))
        self.assertEqual(self.start(), 1)                                 # the machine counts from 1 again
        self.assertEqual(self.took(), [("release", "reload"), ("keys", {"F": True})])    # the new run: held as it is
        self.assertNotEqual(mirror.epoch, epoch)                          # (its pulse came with the read: not fired)
        game.call("lab.sm.post", {"machine": "demo.collect", "run": 1, "event": "sort"})
        self.step(1)
        self.assertEqual(self.took(), [("pulse", 2, "H")])                # the next one is
        self.assertLess(mirror.seq, seq + 20)
        reload = [i for i in self.synced if i["reload"]]
        self.assertEqual([(i["full"], i["ended"], i["epoch"]) for i in reload], [(True, ["demo.collect"], mirror.epoch)])
        self.assertEqual(got[:2], [("phase", "failed", True), ("end", {"reason": "reload"}, True)])
        self.assertEqual((self.cells()["run"], self.cells()["phase"]), (1, "running"))
        self.assertEqual(game.errors(), [])

    def test_a_reload_nothing_tells_of(self):
        """no new record comes after the reload: the watch's renewal finds the other epoch"""
        self.start()
        self.took()
        self.game.reload()
        self.step(3.5, game=False)
        self.assertEqual(self.took(), [("release", "silent")])            # first the beat that no longer comes
        # then, 80 % of what the watch gave on (12 hours where WuxianKit says seconds; before: 600 s), the renewal
        self.clock.advance(self.mirror.granted * lab.RENEW - 4.5)
        self.step(1, game=False)
        self.assertEqual(self.took(), [("release", "reload")])
        self.assertEqual((self.synced[-1]["reload"], self.synced[-1]["ended"], self.cells()), (True, ["demo.collect"], {}))

    def test_an_item_lost_on_its_way(self):
        """the record that lets the keys go never arrives: the next item's prev shows it, and state.changes brings it
        before that item is taken"""
        mirror = self.mirror
        self.start()
        self.step(2)
        self.took()
        del self.asked[:]
        lost = []
        self.drop = lambda item: item["path"] == f"{COLLECT}.pub.keys" and not lost and not lost.append(item)
        order = []
        mirror.on(COLLECT, lambda rec: order.append(rec["seq"]))
        self.game.call("lab.sm.post", {"machine": "demo.collect", "run": 1, "event": "taken"})
        self.step(1)
        self.assertEqual(len(lost), 1)
        self.assertEqual((mirror.gaps, self.asked), (0, []))              # end and phase came; nothing shows yet
        self.assertEqual(self.took(), [("release", "phase")])             # (the phase said it already)
        self.assertEqual(mirror.get(f"{COLLECT}.pub.keys"), {"F": True})  # the copy is behind by that one cell
        run = self.start()                                                # the next run's first item: its prev
        self.assertEqual((run, mirror.gaps, self.asked), (2, 1, ["lab.state.changes"]))
        self.assertEqual(order, sorted(order))                            # the copy went through them in order
        self.assertIn(lost[0]["seq"], order)
        self.assertEqual(self.took(), [("keys", {"F": True}), ("pulse", 1, "1")])
        self.assertEqual(self.game.errors(), [])

    def test_a_value_too_large_for_an_item(self):
        """the core cuts an item of more than 1,700 bytes down (cut = true, its tables gone): the mirror reads the
        cell"""
        game, mirror = self.game, self.mirror
        self.start()
        del self.asked[:]
        plan = {"steps": [{"n": i, "to": f"节点 {i}", "note": "x" * 40} for i in range(1, 41)]}
        game.call("lab.sm.post", {"machine": "demo.collect", "run": 1, "event": "plan", "data": plan})
        self.step(1)
        item = next(i for _, i in self.heard if i["path"] == f"{COLLECT}.pub.plan")
        self.assertEqual((item.get("cut"), "to" in item), (True, False))  # as the game sent it
        self.assertEqual(mirror.get(f"{COLLECT}.pub.plan"), plan)         # whole
        self.assertEqual((self.asked, mirror.rereads), (["lab.state.get"], 1))
        text = {"say": "路" * 300}                                         # 900 bytes: the core ends it at 500 with
        game.call("lab.sm.post", {"machine": "demo.collect", "run": 1, "event": "plan", "data": text})  # "…", no cut
        self.step(1)
        item = [i for _, i in self.heard if i["path"] == f"{COLLECT}.pub.plan"][-1]
        self.assertEqual(("cut" in item, item["to"]["say"]), (False, "路" * 166 + "…"))
        self.assertEqual(item, lab.item_as_sent(dict(item, to=text)))     # (FakeGame cuts an item the same way)
        self.assertEqual((mirror.get(f"{COLLECT}.pub.plan"), mirror.rereads), (text, 2))
        self.assertEqual(game.errors(), [])


class StateLayerAlways(StateLayer):
    """the same with frames always coming (no standing by), as the framework's own tests run the link"""
    STANDBY = False


@unittest.skipIf(kitgame.MISSING, kitgame.MISSING)
class TheGamesWaits(unittest.TestCase):
    """lab.sm.wait and lab.state.wait through the link, seen through by lab.Game: kit.state.waited comes to one who
    listens for it (an ask of the daemon's events), and to nobody else"""

    def setUp(self):
        self.game = game = kitgame.KitGame(self, lab=("sm",), standby=True)    # the link as an installed one's
        game.lua(MACHINE)
        self.assertTrue(game.ns[b"Act"](b"grant", b"demo.mail", True))
        game.run(1)
        self.assertEqual(game.call("demo.collect.start", {"sender": "bank"})["state"], "done")
        game.run(1)

        def events(topics, since, wait):                                  # Client.events over this game
            if wait:
                game.run(min(wait, 1.0))
            got, nxt = game.page(topics, since)
            return {"events": got, "next": nxt, "session": game.comp.current}
        self.client = lab.Game(game.call, events, clock=GameClock(game))
        self.local = lab.Game(game.call, clock=GameClock(game))                      # an extension's: no events

    def take_in(self, seconds, run=1):
        self.game.lua(f"C_Timer.After({seconds}, function() __collect:Post({run}, 'taken') end)")

    def sent(self):
        return [text for kind, text in self.game.got if kind == "EVENT" and "kit.state.waited" in text]

    def test_nobody_listens_nothing_is_sent(self):
        game = self.game
        self.assertIn("kit.state.waited", game.svc.quiet.current())       # the link told the game so
        answer = game.call("lab.sm.wait", {"machine": "demo.collect", "timeout": 60})
        self.assertEqual(set(answer), {"wait", "seq", "epoch"})          # (epoch: whose session the wait is of)
        self.take_in(1)
        game.run(5)
        self.assertEqual(game.call("lab.sm.status", {"machine": "demo.collect"})["phase"], "done")
        self.assertEqual(self.sent(), [])                                 # the wait ended and told nobody
        self.assertEqual(game.errors(), [])

    def test_a_machines_end_seen_through(self):
        game = self.game
        self.take_in(3)
        got = self.client.wait_end("demo.collect", timeout=60)            # listens, then asks
        self.assertEqual({k: got[k] for k in ("ok", "machine", "run", "phase", "reason", "detail")},
                         {"ok": True, "machine": "demo.collect", "run": 1, "phase": "done", "reason": "done",
                          "detail": "taken"})
        self.assertEqual(got["epoch"], game.call("lab.state.changes", {"since": got["seq"]})["epoch"])
        self.assertEqual(len(self.sent()), 1)
        self.assertEqual(self.client.wait_end("demo.collect")["phase"], "done")   # over: as it is asked
        self.assertEqual(game.call("demo.collect.start", {"sender": "back"})["state"], "done")
        got = self.client.wait_end("demo.collect", timeout=3)
        self.assertEqual((got["ok"], got["timeout"], got["run"]), (False, True, 2))
        self.take_in(2, run=2)
        with self.assertRaises(RuntimeError):                             # without events: refused, not asked again
            self.local.wait_end("demo.collect", timeout=30)               # and again (it would use up the mailbox)
        got = self.client.wait_end("demo.collect", timeout=30)
        self.assertEqual((got["ok"], got["phase"], got["detail"]), (True, "done", "taken"))
        with self.assertRaises(ApiError) as cm:
            self.client.wait_end("demo.fly")
        self.assertIn("no machine demo.fly", cm.exception.message)
        self.assertEqual(game.errors(), [])

    def test_a_condition_seen_through(self):
        game = self.game
        done = {"path": f"{COLLECT}.phase", "eq": "done"}
        self.assertEqual(self.client.wait({"path": f"{COLLECT}.phase", "eq": "running"})["ok"], True)
        self.take_in(3)
        got = self.client.wait({"all": [done, {"none": {"path": f"{COLLECT}.pub.keys", "has": False}}]}, 30)
        # a batch is judged once its last record has come (the game never shows it half written), and a condition
        # with no edge test names that last record: the run's end is one batch (end, phase, what it publishes)
        self.assertEqual((got["ok"], got["rec"]["path"].startswith(COLLECT + "."), "batch" in got["rec"]), (True, True, True))
        self.assertEqual(self.client.get(path=f"{COLLECT}.phase")["value"], "done")
        got = self.client.wait({"path": f"{COLLECT}.phase", "eq": "running"}, 2, fail={"path": f"{COLLECT}.run", "gt": 1})
        self.assertEqual((got["ok"], got.get("timeout")), (False, True))
        self.game.lua("C_Timer.After(2, function() __collect:Start({ sender = 'back' }) end)")
        with self.assertRaises(RuntimeError):                             # an extension's: no events to hear
            self.local.wait({"path": f"{COLLECT}.run", "eq": 2}, 30)
        self.assertEqual(self.client.wait({"path": f"{COLLECT}.run", "eq": 2}, 30)["ok"], True)
        with self.assertRaises(ApiError) as cm:                           # the game's own words for a path it has not
            self.client.wait({"path": f"{COLLECT}.fase", "eq": "done"})
        self.assertIn("until: sm.demo.collect.fase names no cell or signal", cm.exception.message)
        self.assertEqual(game.errors(), [])


if __name__ == "__main__":
    unittest.main()
