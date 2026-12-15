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
        desc, problems = described([{"entry": "bus:mail.arrived"}, {"entry": "bus:mail.*", "when": {}},
                                    {"entry": "game:combat.start", "when": {"data.unit.classification": ["elite"]}},
                                    {"entry": "bus:mail.arrived"}, {"entry": "voice:said"}])
        self.assertEqual(problems, [])
        self.assertEqual(desc["hears"], [{"entry": "bus:mail.arrived"}, {"entry": "bus:mail.*"},
                                         {"entry": "game:combat.start",
                                          "when": {"data.unit.classification": ["elite"]}},
                                         {"entry": "voice:said"}])

    def test_wrong_ones_are_errors_with_a_hint(self):
        for hears, words in (("bus:mail.arrived", "hears is a list"), ([3], "JSON object"),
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
        self.assertIn("bus:mail.arrived", problems[0]["hint"])     # how an entry is written

    def test_the_rules_of_a_reaction(self):
        """an entry and a when the description takes are those a reaction takes, with the same words"""
        for entry in ("game:combat", "game:combat.start", "game:*", "bus:mail.*", "voice:said", "chat:guild",
                      "bus:", "x", "Game:combat", "bus:a.*.b", "a" * 25 + ":x", "bus:Mail"):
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


class StartedToHear(unittest.TestCase):
    """manifest.hears_problems: a program that hears, started only by the first call, is warned of"""

    def test_start_use_is_warned_of(self):
        hears = {"hears": [{"entry": "bus:mail.arrived"}, {"entry": "game:combat"}]}
        problems = M.hears_problems({"id": "pd", "run": ["python", "main.py"], "start": "use"}, hears)
        self.assertEqual([(p["level"], p["where"]) for p in problems], [("warning", f"{M.MANIFEST}: start")])
        self.assertIn("bus:mail.arrived, game:combat", problems[0]["message"])
        self.assertIn('"start": "workshop"', problems[0]["hint"])

    def test_nothing_else_is(self):
        hears = {"hears": [{"entry": "bus:mail.arrived"}]}
        for m, described in (({"id": "pd", "run": ["python"], "start": "workshop"}, hears),
                             ({"id": "pd", "run": ["python"], "start": "use"}, {"capabilities": []}),
                             ({"id": "pd", "run": ["python"], "start": "use"}, None),
                             ({"id": "pd", "run": [], "start": "use"}, hears)):
            self.assertEqual(M.hears_problems(m, described), [])


class Planned(unittest.TestCase):
    """plan_hears: the union as the temporary apps hear it, merged (bus by prefix, game kinds into their topic) and
    shared out over one app's limit, the entries of a source other than bus always in one share"""

    def test_within_the_limit_as_it_is(self):
        self.assertEqual(R.plan_hears([]), [])
        self.assertEqual(R.plan_hears(["game:quest", "bus:mail.arrived", "game:quest", "nonsense"]),
                         [["bus:mail.arrived", "game:quest"]])
        self.assertEqual(R.plan_hears([f"bus:mail.n{i}" for i in range(16)]), [sorted(f"bus:mail.n{i}"
                                                                                     for i in range(16))])
        kinds = ["game:kill", "game:danger", "game:combat.start"]      # within: not merged at all
        self.assertEqual(R.plan_hears(kinds), [sorted(kinds)])

    def test_merged_bus_by_prefix_game_kinds_into_their_topic(self):
        union = ["bus:mail.arrived", "bus:mail.opened", "bus:mail", "bus:route.step",
                 "game:kill", "game:danger", "game:target", "game:spell.big",      # combat's kinds: game:combat
                 "game:spell.new", "game:xp",                                    # growth's, not spell.* nor combat
                 "game:quest", "game:quest.turnin",                              # the topic covers its kind
                 "game:aura.gift",                                               # alone: as it is
                 "chat:guild", "chat:*", "ui:hover"]
        shares = R.plan_hears(union, most=8)
        self.assertEqual(sorted(e for s in shares for e in s),
                         sorted(["bus:mail", "bus:mail.*", "bus:route.step", "chat:*", "game:aura.gift", "game:combat",
                                 "game:growth", "game:quest", "ui:hover"]))
        game = {"game:aura.gift", "game:combat", "game:growth", "game:quest"}
        self.assertTrue(any(game <= set(s) for s in shares))
        for share in shares:
            self.assertNotIn("game:combat.*", share)
            self.assertFalse(any(e.startswith("game:") and e.endswith(".*") for e in share))

    def test_unknown_kinds_are_not_merged(self):
        union = [f"bus:t{n:02}" for n in range(15)] + ["game:combat.begin", "game:combat.start"]
        shares = R.plan_hears(union)
        game = [s for s in shares if any(e.startswith("game:") for e in s)]
        self.assertEqual(len(game), 1)
        self.assertEqual([e for e in game[0] if e.startswith("game:")], ["game:combat.begin", "game:combat.start"])

    def test_shared_out_a_source_in_one_share(self):
        union = [f"bus:t{n:02}" for n in range(20)] + ["game:quest", "game:kill", "game:zone", "chat:guild",
                                                       "chat:party", "bus:mail.a", "bus:mail.b", "bus:mail"]
        shares = R.plan_hears(union)
        self.assertEqual(sorted(len(s) for s in shares), [11, 16])
        self.assertEqual(sorted(e for s in shares for e in s), sorted(union[:20] + union[20:25] +
                                                                      ["bus:mail", "bus:mail.*"]))
        for whole in ({"game:quest", "game:kill", "game:zone"}, {"chat:guild", "chat:party"},
                      {"bus:mail", "bus:mail.*"}):
            self.assertEqual(sum(1 for s in shares if whole & set(s)), 1, whole)
            self.assertTrue(any(whole <= set(s) for s in shares), whole)

    def test_a_source_over_the_limit_is_all_of_it(self):
        union = [f"bus:t{n:02}" for n in range(10)] + [f"vx:w{n:02}" for n in range(17)]
        shares = R.plan_hears(union)
        self.assertIn(["vx:*"], [[e for e in s if e.startswith("vx:")] for s in shares])

    def test_what_does_not_fit_is_an_error(self):
        union = [f"bus:t{n}" for n in range(65)]
        with self.assertRaises(R.ReactionError) as caught:
            R.plan_hears(union, most=16, apps=4)
        self.assertIn("hear fewer", str(caught.exception))
        self.assertEqual(len(R.plan_hears(union[:64], most=16, apps=4)), 4)

    def test_every_item_heard_once(self):
        union = [f"bus:t{n:02}" for n in range(20)] + ["game:combat", "game:combat.start", "game:combat.end",
                                                       "game:quest.turnin"]
        shares = R.plan_hears(union)
        for item in ({"source": "game", "topic": "combat", "kind": "combat.start"},
                     {"source": "game", "topic": "quest", "kind": "quest.turnin"}):
            hit = [s for s in shares if any(R.matches(R.split(e)[1], "game", item) for e in s)]
            self.assertEqual(len(hit), 1)


CATALOG = {"game": ["combat", "aura", "growth", "quest", "travel", "guild"], "bus": None,    # an older WuxianKit's:
           "chat": ["*", "guild", "party"], "route": ["step", "progress", "arrive", "done"], "vx": None}   # no kinds
KINDS = {"combat": ["alive", "cast.at_me", "combat.end", "combat.start", "combat.parry", "danger", "death", "kill",
                    "spell.big", "target"], "aura": ["aura.bad", "aura.gift"],
         "growth": ["level", "spell.new", "talent", "xp"],                              # (0.10.5's, and combat.parry:
         "quest": ["quest.accept", "quest.progress", "quest.ready", "quest.turnin"],   # a name the copy lacks)
         "travel": ["rest", "taxi", "zone"], "guild": ["guild.achievement", "guild.join", "guild.leave", "guild.level"]}
MANIFEST_KINDS = {"extensions": [
    {"id": "game", "state": "on", "sources": [{"name": "game", "values": list(KINDS), "kinds": KINDS}]},
    {"id": "kit", "state": "on", "sources": [{"name": "bus"}]}]}


class Refused(unittest.TestCase):
    """entry_refused: what WuxianKit's manifest (catalog_of) and the bus's rules say the game refuses"""

    def test_the_catalog_of_a_manifest(self):
        manifest = {"extensions": [
            {"id": "game", "state": "on", "sources": [{"name": "game", "values": ["combat", "quest"]}]},
            {"id": "kit", "state": "on", "sources": [{"name": "bus"}]},
            {"id": "voice", "state": "off", "sources": [{"name": "voice", "values": ["said"]}]}]}
        self.assertEqual(R.catalog_of(manifest), {"game": {"values": ["combat", "quest"], "kinds": None},
                                                  "bus": {"values": None, "kinds": None}})
        given = R.catalog_of(MANIFEST_KINDS)["game"]["kinds"]
        self.assertEqual((given["kill"], given["xp"], given["combat.parry"], len(given)), ("combat", "growth", "combat",
                                                                                         27))
        for none in (None, {}, {"extensions": []}, {"extensions": "x"}):
            self.assertIsNone(R.catalog_of(none))

    def test_refused(self):
        for entry, part in (("game:quest.turnin", "no topic quest"), ("voice:said", "no source"),
                            ("chat:yell", "guild, party"), ("route:arrived", "step"),
                            ("bus:kit.app", "kit.*"), ("bus:app.x", "kit.*"), ("bus:*", "not *")):
            why = R.entry_refused(entry, dict(CATALOG, game=["combat"]) if entry.startswith("game:") else CATALOG)
            self.assertIsNotNone(why, entry)
            self.assertIn(part, why)

    def test_the_manifests_kinds_are_what_counts(self):
        catalog = R.catalog_of(MANIFEST_KINDS)
        for entry in ("game:combat", "game:kill", "game:combat.parry", "game:spell.new", "game:*"):
            self.assertIsNone(R.entry_refused(entry, catalog), entry)     # combat.parry: new, the copy lacks it
        for entry in ("game:combat.begin", "game:spell", "game:combat.*"):
            why = R.entry_refused(entry, catalog)
            self.assertIn("a topic (combat, aura, growth, quest, travel, guild)", why or "", entry)
        kinds = R.kinds_of(catalog)
        self.assertEqual(kinds["game"]["combat.parry"], "combat")
        union = [f"bus:t{n:02}" for n in range(16)] + ["game:combat.parry", "game:kill"]
        self.assertIn("game:combat", [e for s in R.plan_hears(union, kinds=kinds) for e in s])
        self.assertNotIn("game:combat", [e for s in R.plan_hears(union) for e in s])   # (the copy: parry unknown)

    def test_without_kinds_the_copy_then_the_game_says(self):
        for entry in ("game:kill", "game:spell.new", "game:combat"):
            self.assertIsNone(R.entry_refused(entry, CATALOG), entry)
        for entry in ("game:combat.begin", "game:combat.parry", "game:spell"):   # neither knows: not left out
            self.assertIsNone(R.entry_refused(entry, CATALOG), entry)
        self.assertEqual(R.kinds_of(R.catalog_of({"extensions": [
            {"id": "game", "sources": [{"name": "game", "values": ["combat"]}]}]}))["game"], R.GAME_KINDS)
        self.assertEqual(R.kinds_of(None), {"game": R.GAME_KINDS})

    def test_taken(self):
        for entry in ("game:combat", "game:kill", "game:spell.new", "game:*", "chat:guild", "chat:*", "route:*",
                      "route:step", "bus:mail.arrived", "bus:mail.*", "vx:anything"):
            self.assertIsNone(R.entry_refused(entry, CATALOG), entry)

    def test_no_catalog_only_the_bus_rules(self):
        self.assertIsNone(R.entry_refused("game:combat.begin", None))
        self.assertIsNone(R.entry_refused("voice:said", None))
        self.assertIn("kit.*", R.entry_refused("bus:kit.app", None))

    def test_the_description_and_a_reaction_refuse_the_bus_own(self):
        desc, problems = described([{"entry": "bus:kit.app"}, {"entry": "bus:mail.arrived"}])
        self.assertEqual([(p["level"], p["where"]) for p in problems], [("error", "initialize: hears[0]")])
        self.assertIn("kit.*", problems[0]["message"])
        engine = R.Reactions(lambda *a: None, lambda e: None, lambda cap: "keep")
        with self.assertRaises(R.ReactionError):
            asyncio.run(engine.set({"hear": "bus:app.demo", "call": "a.b"}))
        self.assertTrue(asyncio.run(engine.set({"hear": "bus:demo.ping", "call": "a.b"})))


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
        f = Fake({"hx": [{"entry": "bus:mail.arrived"}, {"entry": "voice:said"}, {"entry": "game:combat"}]})
        await f.r.refresh()
        self.assertEqual(f.hears, [["bus:mail.arrived", "game:combat"]])     # voice is on this computer
        await f.r.set({"hear": "game:combat", "call": "voice.play"})        # a reaction's: one union
        await f.r.set({"hear": "game:quest", "call": "voice.play"})
        self.assertEqual(f.hears[-1], ["bus:mail.arrived", "game:combat", "game:quest"])
        self.assertEqual(f.r.listening(), {"hx": ["bus:mail.arrived", "voice:said", "game:combat"]})
        f.listening = {}                                                     # its process stopped
        await f.r.refresh()
        self.assertEqual(f.hears[-1], ["game:combat", "game:quest"])
        await f.r.clear()
        self.assertEqual(f.hears[-1], [])

    async def test_each_item_once_per_extension(self):
        f = Fake({"hx": [{"entry": "bus:mail.*"}, {"entry": "bus:mail.arrived"}],
                  "pd": [{"entry": "bus:mail.arrived", "when": {"data.n": 2}}, {"entry": "voice:said"}],
                  "bad": [{"entry": "nonsense"}, {"x": 1}]})
        await f.r.refresh()
        self.assertEqual(f.r.listening(), {"hx": ["bus:mail.*", "bus:mail.arrived"],
                                           "pd": ["bus:mail.arrived", "voice:said"]})    # what does not read: none
        for n in (1, 2):
            await f.r.item(item("bus", topic="mail.arrived", data={"n": n}))
        await f.r.item(item("voice", kind="voice.said"))
        await f.r.item(item("bus", topic="other"))
        await f.r.item("junk")
        self.assertEqual([(eid, entry, it["data"].get("n")) for eid, entry, it in f.heard],
                         [("hx", "bus:mail.*", 1), ("hx", "bus:mail.*", 2), ("pd", "bus:mail.arrived", 2),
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
        f = Fake({"hx": [{"entry": "bus:mail.arrived"}], "pd": [{"entry": "voice:said"}]})
        f.refuse = "bus:mail.arrived: no source bus"                         # (WuxianKit names the entry)
        await f.r.refresh()
        self.assertEqual(f.told, [("hx", "the game does not hear bus:mail.arrived (the game refused hx's hears: "
                                         "bus:mail.arrived: no source bus)")])
        self.assertEqual(f.r.refused(), {"hx": [{"entry": "bus:mail.arrived",
                                                 "why": "the game refused hx's hears: bus:mail.arrived: no source "
                                                        "bus"}]})
        f.refuse = None
        await f.r.refresh()                                                  # as it was: not asked again
        self.assertEqual(f.hears, [])
        await f.r.hear_again()                                               # a reload: asked again, heard now
        self.assertEqual(f.hears, [["bus:mail.arrived"]])
        self.assertEqual(f.r.refused(), {})

    async def test_a_refusal_of_no_entry_is_asked_again(self):
        """a refusal that names none of the entries (the temporary apps are all taken, the player is not in the world
        yet) is no entry's: nothing is kept as refused, and the next refresh asks again"""
        f = Fake({"hx": [{"entry": "bus:a.x"}], "pd": [{"entry": "bus:b.y"}]})
        f.refuse = "at most 4 temporary apps run at once: stop one (kit.app.stop) or reuse its id"
        await f.r.set({"hear": "game:combat", "call": "voice.play"})
        await f.r.set({"hear": "game:quest", "call": "voice.play"})
        self.assertEqual([r["error"] for r in f.r.list()], ["not heard: " + f.refuse] * 2)
        self.assertEqual({eid: [x["entry"] for x in lost] for eid, lost in f.r.refused().items()},
                         {"hx": ["bus:a.x"], "pd": ["bus:b.y"]})
        self.assertEqual(f.r._mine_refused, {})
        self.assertEqual(f.r._game_refused, {})
        f.refuse = None                                                      # a temporary app stopped
        await f.r.refresh()
        self.assertEqual(f.hears, [["bus:a.x", "bus:b.y", "game:combat", "game:quest"]])
        self.assertEqual([r["error"] for r in f.r.list()], [None, None])
        self.assertEqual(f.r.refused(), {})
        await f.r.refresh()                                                  # heard: not asked again
        self.assertEqual(len(f.hears), 1)

    async def test_a_listener_the_game_refused_that_stops_and_starts_again(self):
        refused = []
        f = Fake({"hx": [{"entry": "bus:bad.x"}], "pd": [{"entry": "bus:good.y"}]})
        f.r._refused_to = lambda eid, lost: refused.append((eid, [x["entry"] for x in lost]))

        async def hear(entries):
            if "bus:bad.x" in entries:
                raise RuntimeError("no such source")
            f.hears.append(entries)
        f.r._hear = hear
        await f.r.refresh()
        self.assertEqual((list(f.r.refused()), [eid for eid, _ in f.told]), (["hx"], ["hx"]))
        del f.listening["hx"]                                                # its process ended
        await f.r.refresh()
        self.assertEqual(f.r.refused(), {})
        self.assertEqual(refused, [("hx", ["bus:bad.x"]), ("hx", [])])
        f.listening["hx"] = [{"entry": "bus:bad.x"}]                         # a new process, the same hears
        await f.r.refresh()
        self.assertEqual(list(f.r.refused()), ["hx"])
        self.assertEqual([eid for eid, _ in f.told], ["hx", "hx"])          # the new one is told too
        self.assertEqual(refused[-1], ("hx", ["bus:bad.x"]))
        self.assertEqual(f.hears[-1], ["bus:good.y"])

    async def test_hear_again_waits_for_a_change_in_flight(self):
        told, gate = [], asyncio.Event()

        async def hear(entries):
            told.append(list(entries))
            if entries == ["bus:new"]:
                await gate.wait()                # the change is in the game's hands

        listening = {"pd": [{"entry": "bus:old"}]}
        r = R.Reactions(lambda *a: None, hear, {}.get, listeners=lambda: listening)
        await r.refresh()
        listening["pd"] = [{"entry": "bus:new"}]
        change = asyncio.ensure_future(r.refresh())
        await asyncio.sleep(0)
        again = asyncio.ensure_future(r.hear_again())   # an app expired meanwhile
        await asyncio.sleep(0.01)
        self.assertEqual(told, [["bus:old"], ["bus:new"]])   # not the old union in between
        gate.set()
        await asyncio.gather(change, again)
        self.assertEqual(told, [["bus:old"], ["bus:new"], ["bus:new"]])

    async def test_the_catalog_leaves_out_and_tells(self):
        refused, told, hears = {}, [], []
        catalog = R.catalog_of(MANIFEST_KINDS)
        listening = {"pd": [{"entry": "game:combat.begin"}, {"entry": "bus:mail.arrived"}],
                     "ok": [{"entry": "game:kill"}]}
        r = R.Reactions(lambda *a: None, hears.append, {"a.b": "keep"}.get, listeners=lambda: listening,
                        catalog=lambda: catalog, refused=lambda eid, lost: refused.__setitem__(eid, lost),
                        tell=lambda eid, text: told.append((eid, text)))
        row = await r.set({"hear": "game:combat.begin", "call": "a.b"})
        self.assertIn("not heard: game:combat.begin", row["error"])
        self.assertEqual(hears[-1], ["bus:mail.arrived", "game:kill"])
        self.assertEqual(list(refused), ["pd"])
        self.assertEqual([x["entry"] for x in refused["pd"]], ["game:combat.begin"])
        self.assertEqual([eid for eid, _ in told], ["pd"])
        await r.refresh()                                     # the same: told once
        self.assertEqual(len(told), 1)
        del listening["pd"]
        await r.refresh()
        self.assertEqual(refused["pd"], [])                   # gone with it

    async def test_without_listeners(self):
        r = R.Reactions(lambda *a: None, lambda e: None, {}.get)
        await r.refresh()
        await r.item(item("bus", topic="x"))
        self.assertEqual(r.listening(), {})


class HostHearing(HostCase):
    HEARS = [{"entry": "bus:mail.arrived"}, {"entry": "fx:said", "when": {"data.text": "hi"}}]

    def test_only_while_it_runs(self):
        row, _ = self.add(hears=self.HEARS)
        self.assertNotIn("hears", row)                            # not described yet
        self.assertEqual(self.host.hearing(), {})
        self.assertFalse(self.host.heard("fx", "bus:mail.arrived", {"source": "bus"}))
        self.host.call_sync("fx.echo", {"text": ""})              # it starts
        self.assertEqual(self.host.hearing(), {"fx": self.HEARS})
        row = self.host.get("fx")
        self.assertEqual((row["hears"], row["heard"]), (self.HEARS, {"count": 0, "dropped": 0}))
        it = {"source": "bus", "topic": "mail.arrived", "data": {"n": 1}, "time": 1}
        self.assertTrue(self.host.heard("fx", "bus:mail.arrived", it))
        self.assertEqual(self.host.call_sync("fx.heard"), [{"entry": "bus:mail.arrived", "item": it}])
        self.assertTrue(any("ready:" in line and "hears bus:mail.arrived, fx:said" in line for line in self.output()))
        self.host.stop("fx")
        self.assertTrue(until(lambda: self.host.get("fx")["state"] == "stopped"))
        self.assertEqual(self.host.hearing(), {})
        self.assertFalse(self.host.heard("fx", "bus:mail.arrived", it))     # nothing kept for later
        self.assertEqual(self.host.get("fx")["heard"], {"count": 1, "dropped": 0})   # its last run's
        self.host.call_sync("fx.echo", {"text": ""})              # a new run: nothing comes again
        self.assertEqual(self.host.call_sync("fx.heard"), [])
        self.assertEqual(self.host.get("fx")["heard"], {"count": 0, "dropped": 0})

    def test_the_link_up_is_told_to_those_that_run(self):
        self.add(hears=self.HEARS)
        self.assertEqual(self.host.link_up(7), 0)                 # it does not run: nothing waits for it
        self.host.call_sync("fx.echo", {"text": ""})
        self.assertEqual(self.host.link_up(7), 1)
        self.assertTrue(until(lambda: self.host.call_sync("fx.heard") == [{"link": {"state": "up", "session": 7}}]))
        self.assertEqual(self.host.get("fx")["heard"], {"count": 0, "dropped": 0})   # no item it heard

    def test_load_warns_of_start_use(self):
        self.add(hears=self.HEARS)
        check = self.host.load_("fx")["check"]
        self.assertTrue(check["ok"], check)
        said = [p for p in check["problems"] if p["where"] == f"{M.MANIFEST}: start"]
        self.assertEqual([p["level"] for p in said], ["warning"])
        self.assertIn("bus:mail.arrived, fx:said", said[0]["message"])

    def test_at_most_600_a_minute(self):
        self.add(hears=self.HEARS)
        self.host.call_sync("fx.echo", {"text": ""})
        now = [100.0]
        self.host.clock = lambda: now[0]
        it = {"source": "bus", "topic": "mail.arrived", "data": {}, "time": 1}
        proc, told = self.host.procs["fx"], []
        for n in range(H.HEARD_PER_MINUTE + 5):
            told.append(self.host.heard("fx", "bus:mail.arrived", it))
            if n % 100 == 99:                                     # (its pipe takes 256 lines that wait at most)
                self.assertTrue(until(proc.outbox.empty))
        self.assertEqual((told.count(True), told.count(False)), (H.HEARD_PER_MINUTE, 5))
        self.assertEqual(self.host.get("fx")["heard"], {"count": H.HEARD_PER_MINUTE, "dropped": 5})
        said = [n for n in self.notes if "more than 600 items within a minute" in n]
        self.assertEqual(len(said), 1)                            # said once a minute
        self.assertTrue(until(lambda: sum("more than 600 items" in line for line in self.output()) == 1))
        now[0] += 59.0
        self.assertFalse(self.host.heard("fx", "bus:mail.arrived", it))
        now[0] += 1.0                                             # the next minute
        self.assertTrue(self.host.heard("fx", "bus:mail.arrived", it))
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
        self.add(hears=[{"entry": "bus:mail.arrived", "when": "elite"}])
        with self.assertRaises(Exception) as cm:
            self.host.call_sync("fx.echo", {"text": ""})
        self.assertIn("when is an object", str(cm.exception))


if __name__ == "__main__":
    unittest.main()
