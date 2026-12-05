"""What a local extension hears while its process runs (its description's hears, the SDK's @ext.on): the description's
hears checked by the rules of a reaction's hear and when (validate.check_hears, one text with reactions.py); the
reactions engine's listeners (their game entries in the union it hears, each item once per extension that hears it,
the first hear that matched, a union the game refuses told to the listeners); and the host (hearing(): the extensions
whose process runs, heard(): the notification heard {entry, item}, at most HEARD_PER_MINUTE a minute, the rest dropped
and counted, nothing for a process that does not run; the row's hears and heard)."""
import asyncio
import unittest

from tests.local.util import HostCase, until
from wuxianworkshop.local import host as H
from wuxianworkshop.local import manifest as M
from wuxianworkshop.local import reactions as R
from wuxianworkshop.local import validate as V

DESC = {"protocol": 2, "capabilities": [], "sources": [], "options": [], "apps": []}


def described(hears):
    return M.check_description("pd", dict(DESC, hears=hears))


class Checked(unittest.TestCase):
    def test_none_is_no_field(self):
        for answer in (DESC, dict(DESC, hears=[]), dict(DESC, hears=None)):
            desc, problems = M.check_description("pd", answer)
            self.assertEqual(problems, [])
            self.assertNotIn("hears", desc)

    def test_kept_each_once(self):
        desc, problems = described([{"entry": "bus:path.arrived"}, {"entry": "bus:path.*", "when": {}},
                                    {"entry": "game:combat.start", "when": {"data.unit.classification": ["elite"]}},
                                    {"entry": "bus:path.arrived"}, {"entry": "voice:said"}])
        self.assertEqual(problems, [])
        self.assertEqual(desc["hears"], [{"entry": "bus:path.arrived"}, {"entry": "bus:path.*"},
                                         {"entry": "game:combat.start",
                                          "when": {"data.unit.classification": ["elite"]}},
                                         {"entry": "voice:said"}])

    def test_wrong_ones_are_errors_with_a_hint(self):
        for hears, words in (("bus:path.arrived", "hears is a list"), ([3], "JSON object"),
                             ([{"entry": "bus:x", "call": "a.b"}], "no call"),
                             ([{"entry": "bus"}], "no hear entry"), ([{"entry": "Bus:x"}], "no hear entry"),
                             ([{"when": {}}], "no hear entry"),
                             ([{"entry": "bus:x", "when": "elite"}], "when is an object"),
                             ([{"entry": "bus:x", "when": {"a b": 1}}], "is no path"),
                             ([{"entry": "bus:x", "when": {"data.u": {"x": 1}}}], "not an object"),
                             ([{"entry": f"bus:t{n}"} for n in range(V.HEARS_MOST + 1)], "at most 16 hears")):
            desc, problems = described(hears)
            self.assertIsNone(desc, hears)
            self.assertEqual(len(problems), 1, problems)
            p = problems[0]
            self.assertEqual(p["level"], "error")
            self.assertTrue(p["where"].startswith("initialize: hears"), p)
            self.assertIn(words, p["message"])
            self.assertTrue(p["hint"], p)
        _, problems = described([{"entry": "bus:"}])
        self.assertIn("bus:path.arrived", problems[0]["hint"])     # how an entry is written

    def test_the_rules_of_a_reaction(self):
        """an entry and a when the description takes are those a reaction takes, with the same words"""
        for entry in ("game:combat", "game:combat.start", "game:*", "bus:path.*", "voice:said", "chat:guild",
                      "bus:", "x", "Game:combat", "bus:a.*.b", "a" * 25 + ":x", "bus:Path"):
            took = described([{"entry": entry}])[0] is not None
            self.assertEqual(took, R.split(entry) is not None, entry)
        for when in (None, {}, {"data.x": 1}, {"data.x": [1, "a", None, True]}, "x", {"a b": 1}, {"x": []},
                     {"x": {"y": 1}}, {f"k{i}": 1 for i in range(9)}, {"x": list(range(17))}):
            try:
                R.Reactions._check_when(when)
                why = None
            except R.ReactionError as e:
                why = str(e)
            self.assertEqual(V.when_problem(when)[1], why, when)
        self.assertIs(R.SOURCE, V.HEAR_SOURCE)
        self.assertIs(R.WHAT, V.HEAR_WHAT)
        self.assertIs(R.PATH, V.WHEN_PATH)
        self.assertIs(M.check_hears, V.check_hears)


class Fake:
    """the engine with listeners: what heard() was given, the lines tell() was given, what hear() was told"""

    def __init__(self, listening=None, local=("hx", "voice")):
        self.listening = dict(listening or {})
        self.local = set(local)
        self.hears, self.heard, self.told, self.notes = [], [], [], []
        self.refuse = None
        self.r = R.Reactions(self.call, self.hear, {"voice.play": "point"}.get, note=self.notes.append,
                             local_sources=lambda: self.local, listeners=lambda: self.listening,
                             heard=lambda eid, entry, item: self.heard.append((eid, entry, item)),
                             tell=lambda eid, text: self.told.append((eid, text)))

    async def call(self, cap, args, caller):
        return {}

    async def hear(self, entries):
        if self.refuse:
            raise RuntimeError(self.refuse)
        self.hears.append(entries)


def item(source, **fields):
    return dict(source=source, data=fields.pop("data", {}), time=1, **fields)


class Listeners(unittest.IsolatedAsyncioTestCase):
    async def test_their_game_entries_are_heard(self):
        f = Fake({"hx": [{"entry": "bus:path.arrived"}, {"entry": "voice:said"}, {"entry": "game:combat"}]})
        await f.r.refresh()
        self.assertEqual(f.hears, [["bus:path.arrived", "game:combat"]])     # voice is on this computer
        await f.r.set({"hear": "game:combat", "call": "voice.play"})        # a reaction's: one union
        await f.r.set({"hear": "game:quest", "call": "voice.play"})
        self.assertEqual(f.hears[-1], ["bus:path.arrived", "game:combat", "game:quest"])
        self.assertEqual(f.r.listening(), {"hx": ["bus:path.arrived", "voice:said", "game:combat"]})
        f.listening = {}                                                     # its process stopped
        await f.r.refresh()
        self.assertEqual(f.hears[-1], ["game:combat", "game:quest"])
        await f.r.clear()
        self.assertEqual(f.hears[-1], [])

    async def test_each_item_once_per_extension(self):
        f = Fake({"hx": [{"entry": "bus:path.*"}, {"entry": "bus:path.arrived"}],
                  "pd": [{"entry": "bus:path.arrived", "when": {"data.n": 2}}, {"entry": "voice:said"}],
                  "bad": [{"entry": "nonsense"}, {"x": 1}]})
        await f.r.refresh()
        self.assertEqual(f.r.listening(), {"hx": ["bus:path.*", "bus:path.arrived"],
                                           "pd": ["bus:path.arrived", "voice:said"]})    # what does not read: none
        for n in (1, 2):
            await f.r.item(item("bus", topic="path.arrived", data={"n": n}))
        await f.r.item(item("voice", kind="voice.said"))
        await f.r.item(item("bus", topic="other"))
        await f.r.item("junk")
        self.assertEqual([(eid, entry, it["data"].get("n")) for eid, entry, it in f.heard],
                         [("hx", "bus:path.*", 1), ("hx", "bus:path.*", 2), ("pd", "bus:path.arrived", 2),
                          ("pd", "voice:said", None)])
        f.heard[0][2]["data"]["n"] = 99                                      # each its own copy
        self.assertEqual(f.heard[1][2]["data"]["n"], 2)

    async def test_no_cooldown_and_beside_the_reactions(self):
        f = Fake({"hx": [{"entry": "game:combat"}]})
        await f.r.set({"hear": "game:combat", "call": "voice.play"})        # cooldown 10 s: once
        for _ in range(5):
            await f.r.item(item("game", topic="combat", kind="combat.start"))
        await f.r.drain()
        self.assertEqual(len(f.heard), 5)
        self.assertEqual(f.r.list()[0]["fired"], 1)

    async def test_a_listener_that_fails_is_noted(self):
        f = Fake({"hx": [{"entry": "bus:x"}], "pd": [{"entry": "bus:x"}]})
        await f.r.refresh()
        calls = []

        def heard(eid, entry, it):
            calls.append(eid)
            if eid == "hx":
                raise RuntimeError("its pipe is gone")
        f.r._heard_by = heard
        await f.r.item(item("bus", topic="x"))
        self.assertEqual(calls, ["hx", "pd"])
        self.assertTrue(any("hx" in n and "its pipe is gone" in n for n in f.notes), f.notes)

    async def test_a_union_the_game_refuses_is_told(self):
        f = Fake({"hx": [{"entry": "bus:path.arrived"}], "pd": [{"entry": "voice:said"}]})
        f.refuse = "no source bus:path"
        await f.r.refresh()
        self.assertEqual(f.told, [("hx", "the game does not hear bus:path.arrived now: no source bus:path")])
        f.refuse = None
        await f.r.refresh()                                                  # tried again: heard now
        self.assertEqual(f.hears, [["bus:path.arrived"]])

    async def test_without_listeners(self):
        r = R.Reactions(lambda *a: None, lambda e: None, {}.get)
        await r.refresh()
        await r.item(item("bus", topic="x"))
        self.assertEqual(r.listening(), {})


class HostHearing(HostCase):
    HEARS = [{"entry": "bus:path.arrived"}, {"entry": "fx:said", "when": {"data.text": "hi"}}]

    def test_only_while_it_runs(self):
        row, _ = self.add(hears=self.HEARS)
        self.assertNotIn("hears", row)                            # not described yet
        self.assertEqual(self.host.hearing(), {})
        self.assertFalse(self.host.heard("fx", "bus:path.arrived", {"source": "bus"}))
        self.host.call_sync("fx.echo", {"text": ""})              # it starts
        self.assertEqual(self.host.hearing(), {"fx": self.HEARS})
        row = self.host.get("fx")
        self.assertEqual((row["hears"], row["heard"]), (self.HEARS, {"count": 0, "dropped": 0}))
        it = {"source": "bus", "topic": "path.arrived", "data": {"n": 1}, "time": 1}
        self.assertTrue(self.host.heard("fx", "bus:path.arrived", it))
        self.assertEqual(self.host.call_sync("fx.heard"), [{"entry": "bus:path.arrived", "item": it}])
        self.assertTrue(any("ready:" in line and "hears bus:path.arrived, fx:said" in line for line in self.output()))
        self.host.stop("fx")
        self.assertTrue(until(lambda: self.host.get("fx")["state"] == "stopped"))
        self.assertEqual(self.host.hearing(), {})
        self.assertFalse(self.host.heard("fx", "bus:path.arrived", it))     # nothing kept for later
        self.assertEqual(self.host.get("fx")["heard"], {"count": 1, "dropped": 0})   # its last run's
        self.host.call_sync("fx.echo", {"text": ""})              # a new run: nothing comes again
        self.assertEqual(self.host.call_sync("fx.heard"), [])
        self.assertEqual(self.host.get("fx")["heard"], {"count": 0, "dropped": 0})

    def test_at_most_600_a_minute(self):
        self.add(hears=self.HEARS)
        self.host.call_sync("fx.echo", {"text": ""})
        now = [100.0]
        self.host.clock = lambda: now[0]
        it = {"source": "bus", "topic": "path.arrived", "data": {}, "time": 1}
        proc, told = self.host.procs["fx"], []
        for n in range(H.HEARD_PER_MINUTE + 5):
            told.append(self.host.heard("fx", "bus:path.arrived", it))
            if n % 100 == 99:                                     # (its pipe takes 256 lines that wait at most)
                self.assertTrue(until(proc.outbox.empty))
        self.assertEqual((told.count(True), told.count(False)), (H.HEARD_PER_MINUTE, 5))
        self.assertEqual(self.host.get("fx")["heard"], {"count": H.HEARD_PER_MINUTE, "dropped": 5})
        said = [n for n in self.notes if "more than 600 items within a minute" in n]
        self.assertEqual(len(said), 1)                            # said once a minute
        self.assertTrue(until(lambda: sum("more than 600 items" in line for line in self.output()) == 1))
        now[0] += 59.0
        self.assertFalse(self.host.heard("fx", "bus:path.arrived", it))
        now[0] += 1.0                                             # the next minute
        self.assertTrue(self.host.heard("fx", "bus:path.arrived", it))
        self.assertTrue(until(lambda: len(self.host.call_sync("fx.heard")) == H.HEARD_PER_MINUTE + 1))
        self.assertEqual(self.host.get("fx")["heard"], {"count": H.HEARD_PER_MINUTE + 1, "dropped": 6})

    def test_one_that_hears_nothing(self):
        self.add()
        self.host.call_sync("fx.echo", {"text": ""})
        row = self.host.get("fx")
        self.assertNotIn("hears", row)
        self.assertNotIn("heard", row)
        self.assertEqual(self.host.hearing(), {})
        self.assertFalse(self.host.heard("fx", "bus:x", {"source": "bus"}))

    def test_a_wrong_one_does_not_start(self):
        self.add(hears=[{"entry": "bus:path.arrived", "when": "elite"}])
        with self.assertRaises(Exception) as cm:
            self.host.call_sync("fx.echo", {"text": ""})
        self.assertIn("when is an object", str(cm.exception))


if __name__ == "__main__":
    unittest.main()
