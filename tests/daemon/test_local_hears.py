"""What a local extension hears while its process runs, over a real daemon (a FakeGame link; WuxianKit answered by
test_local_api's Kit, tests/local/fixture_ext.py as the extension, its hears given): its game entries join the
reactions' temporary app only while the process runs, the items that app hears and the items of a source on this
computer go to the process as heard {entry, item}, nothing after it stopped, its row's hears and heard, and the
reactions' app opened again when its 12 hours expired."""
import json
import unittest
from unittest import mock

from tests.daemon.test_local_api import SOURCES_MANIFEST, LocalDaemon, kit_refuses
from tests.local.util import until
from wuxianworkshop.local.manifest import use_kit

HEARS = [{"entry": "bus:mail.arrived"}, {"entry": "hx:said", "when": {"data.text": "hi"}}]


class Hears(LocalDaemon, unittest.TestCase):
    LETTER = "Hear"

    def heard(self, eid="hx"):
        return self.ok("POST", "/api/local/call", {"cap": f"{eid}.heard"})["result"]

    def row(self, eid="hx"):
        return next(r for r in self.ok("GET", "/api/local")["extensions"] if r["id"] == eid)

    def hearing(self):
        opened = self.kit.asked("kit.app.open")
        return opened[-1]["temp"]["hear"] if opened and "temp" in opened[-1] else None

    def items(self, *items):
        self.kit.emit("app.reactions", {"app": "reactions", "reason": "item", "items": list(items)})

    def test_heard_while_it_runs(self):
        self.add("hx", hears=HEARS)
        self.ok("POST", "/api/local/call", {"cap": "hx.echo", "args": {"text": ""}})     # it starts
        self.assertTrue(until(lambda: self.hearing() == ["bus:mail.arrived"]), self.kit.calls)  # hx:said is local
        arrived = {"id": 7, "source": "bus", "topic": "mail.arrived", "data": {"node": 3}, "time": 1}
        self.items({"id": 6, "source": "bus", "topic": "mail.full", "data": {}, "time": 1}, arrived)
        self.assertTrue(until(lambda: len(self.heard()) == 1))
        self.assertEqual(self.heard(), [{"entry": "bus:mail.arrived", "item": arrived}])
        self.ok("POST", "/api/local/call", {"cap": "hx.emit", "args": {"text": "no"}})  # its when does not hold
        self.ok("POST", "/api/local/call", {"cap": "hx.emit", "args": {"text": "hi"}})
        self.assertTrue(until(lambda: len(self.heard()) == 2))
        mine = self.heard()[1]
        self.assertEqual((mine["entry"], mine["item"]["source"], mine["item"]["kind"], mine["item"]["data"]),
                         ("hx:said", "hx", "hx.said", {"text": "hi"}))
        row = self.row()
        self.assertEqual((row["hears"], row["heard"]), (HEARS, {"count": 2, "dropped": 0}))

        self.kit.calls.clear()
        self.ok("POST", "/api/local/stop", {"id": "hx"})
        self.assertTrue(until(lambda: self.kit.asked("kit.app.stop")))   # nothing of the game is heard any more
        self.assertEqual(self.kit.asked("kit.app.stop")[-1], {"app": "reactions"})
        self.items(arrived)
        self.assertEqual(self.row()["heard"], {"count": 2, "dropped": 0})   # nothing told, nothing kept
        self.assertEqual(self.heard(), [])                                 # a new run: nothing comes again

    def test_beside_a_reaction_and_after_it_expired(self):
        self.ok("POST", "/api/reactions/set", {"hear": "game:quest", "call": "sense.bags"})
        self.add("hx", hears=HEARS)
        self.ok("POST", "/api/local/call", {"cap": "hx.echo", "args": {"text": ""}})
        self.assertTrue(until(lambda: self.hearing() == ["bus:mail.arrived", "game:quest"]), self.kit.calls)
        self.kit.calls.clear()
        self.kit.emit("kit.app", {"app": "reactions", "on": False, "why": "expired"})
        self.assertTrue(until(lambda: self.hearing() == ["bus:mail.arrived", "game:quest"]), self.kit.calls)
        self.kit.calls.clear()
        self.kit.emit("kit.app", {"app": "reactions", "on": False, "why": "stopped"})   # (not opened again for that)
        self.ok("GET", "/api/local")
        self.assertEqual(self.kit.asked("kit.app.open"), [])

    def opened(self):
        """{app: its hear} as the temporary apps were last opened"""
        return {a["app"]: a["temp"]["hear"] for a in self.kit.asked("kit.app.open") if "temp" in a}

    def reaction_errors(self):
        return [r.get("error") for r in self.ok("GET", "/api/reactions")["reactions"]]

    def test_over_one_apps_limit_merged(self):
        hears = [{"entry": f"bus:mail.{w}"} for w in ("arrived", "opened", "full")] + \
                [{"entry": "game:kill"}, {"entry": "game:danger"}] + \
                [{"entry": f"bus:t{n}"} for n in range(1, 12)]                            # 16, with a reaction 17
        self.ok("POST", "/api/reactions/set", {"hear": "game:quest", "call": "sense.bags"})
        self.add("hx", hears=hears)
        self.ok("POST", "/api/local/call", {"cap": "hx.echo", "args": {"text": ""}})
        merged = sorted(["bus:mail.*", "game:combat", "game:quest"] + [f"bus:t{n}" for n in range(1, 12)])
        self.assertTrue(until(lambda: self.opened().get("reactions") == merged), self.kit.calls)
        self.assertEqual(list(self.opened()), ["reactions"])
        self.assertEqual(self.reaction_errors(), [None])                                  # nothing refused
        self.assertNotIn("hears_refused", self.row())
        manual = {"id": 3, "source": "bus", "topic": "mail.opened", "data": {}, "time": 1}
        kill = {"id": 4, "source": "game", "topic": "combat", "kind": "kill", "data": {}, "time": 1}
        self.items({"id": 2, "source": "bus", "topic": "mail.other", "data": {}, "time": 1}, manual,
                   {"id": 5, "source": "game", "topic": "combat", "kind": "death", "data": {}, "time": 1}, kill)
        self.assertTrue(until(lambda: len(self.heard()) == 2))
        self.assertEqual([h["entry"] for h in self.heard()], ["bus:mail.opened", "game:kill"])   # not the others

    def test_over_one_apps_limit_shared_out(self):
        hears = [{"entry": f"bus:z{n}"} for n in range(1, 17)]                           # 16, with two reactions 18
        for t in ("a", "b"):
            self.ok("POST", "/api/reactions/set", {"hear": f"bus:{t}", "call": "sense.bags"})
        self.add("hx", hears=hears)
        self.ok("POST", "/api/local/call", {"cap": "hx.echo", "args": {"text": ""}})
        self.assertTrue(until(lambda: len(self.opened()) == 2), self.kit.calls)
        shares = self.opened()
        everything = sorted(["bus:a", "bus:b"] + [h["entry"] for h in hears])
        self.assertEqual(sorted(shares["reactions"] + shares["reactions_2"]), everything)
        self.assertEqual((len(shares["reactions"]), shares["reactions_2"]), (16, ["bus:z8", "bus:z9"]))
        self.assertEqual(self.reaction_errors(), [None, None])                            # nothing refused
        z9 = {"id": 5, "source": "bus", "topic": "z9", "data": {}, "time": 1}
        self.kit.emit("app.reactions_2", {"app": "reactions_2", "reason": "item", "items": [z9]})
        self.items({"id": 6, "source": "bus", "topic": "z1", "data": {}, "time": 1})
        self.assertTrue(until(lambda: len(self.heard()) == 2))
        self.assertEqual(sorted(h["entry"] for h in self.heard()), ["bus:z1", "bus:z9"])

        self.kit.calls.clear()                   # both expire at once: each opened again once
        self.kit.emit("kit.app", {"app": "reactions", "on": False, "why": "expired"})
        self.kit.emit("kit.app", {"app": "reactions_2", "on": False, "why": "expired"})
        self.assertTrue(until(lambda: sorted(self.kit.temps) == ["reactions", "reactions_2"]
                              and len(self.kit.asked("kit.app.open")) == 2), self.kit.calls)
        self.ok("GET", "/api/local")
        self.assertEqual(sorted(a["app"] for a in self.kit.asked("kit.app.open")), ["reactions", "reactions_2"])

        self.kit.calls.clear()
        self.ok("POST", "/api/local/stop", {"id": "hx"})                                  # the reactions' two are left
        self.assertTrue(until(lambda: self.kit.asked("kit.app.stop") and self.opened()), self.kit.calls)
        self.assertEqual(self.kit.asked("kit.app.stop"), [{"app": "reactions_2"}])
        self.assertEqual(self.opened(), {"reactions": ["bus:a", "bus:b"]})

    def test_what_the_catalog_says_the_game_refuses_stays_out(self):
        self.svc.kitside.kit_manifest_known = lambda: SOURCES_MANIFEST
        self.ok("POST", "/api/reactions/set", {"hear": "game:quest", "call": "sense.bags"})
        self.add("hx", hears=[{"entry": "bus:mail.arrived"}, {"entry": "game:combat.begin"},
                              {"entry": "voice:said"}])                               # a typo; no extension voice
        self.ok("POST", "/api/local/call", {"cap": "hx.echo", "args": {"text": ""}})
        self.assertTrue(until(lambda: self.hearing() == ["bus:mail.arrived", "game:quest"]), self.kit.calls)
        self.assertTrue(until(lambda: "hears_refused" in self.row()))
        refused = self.row()["hears_refused"]
        self.assertEqual([r["entry"] for r in refused], ["game:combat.begin", "voice:said"])
        self.assertIn("a topic", refused[0]["why"])
        self.assertIn("no source voice", refused[1]["why"])
        self.assertEqual(self.reaction_errors(), [None])                                  # the reaction hears on
        self.assertFalse(any(c[0] == "kit.app.open" and "game:combat.begin" in c[1]["temp"]["hear"]
                             for c in self.kit.calls if c[0] == "kit.app.open"))       # never sent
        logs = self.ok("GET", "/api/local/logs?id=hx")
        self.assertIn("the game does not hear game:combat.begin", json.dumps(logs, ensure_ascii=False))
        self.ok("POST", "/api/local/stop", {"id": "hx"})
        self.assertTrue(until(lambda: "hears_refused" not in self.row()))

    def test_a_source_the_game_gets_while_it_runs_is_heard_then(self):
        """the player switches the lab module state on while the extension runs: WuxianKit's manifest lists the source
        `state` from then on (kit.changed: the views read it again), and the entry that was left out is asked for,
        with no restart of the extension and no reload"""
        self.svc.kitside.kit_manifest_known = lambda: SOURCES_MANIFEST
        self.addCleanup(use_kit, None)                                    # (the rules it takes with the manifest)
        self.addCleanup(setattr, self.svc, "kit_sources", None)
        self.svc.kit_manifest_used(SOURCES_MANIFEST)
        self.add("hx", hears=[{"entry": "bus:mail.arrived"}, {"entry": "state:sm.act.collect"}])
        self.ok("POST", "/api/local/call", {"cap": "hx.echo", "args": {"text": ""}})
        self.assertTrue(until(lambda: self.hearing() == ["bus:mail.arrived"]), self.kit.calls)
        self.assertTrue(until(lambda: "hears_refused" in self.row()))
        self.assertIn("lab module state", self.row()["hears_refused"][0]["why"])
        on = dict(SOURCES_MANIFEST, revision="r5", extensions=[
            dict(e, sources=e["sources"] + [{"name": "state", "values": ["sm", "ui"]}]) if e["id"] == "kit" else e
            for e in SOURCES_MANIFEST["extensions"]])
        self.svc.kitside.kit_manifest_known = lambda: on
        takes = lambda entry: None if entry.startswith("state:") else kit_refuses(entry)     # the game has it now
        with mock.patch("tests.daemon.test_local_api.kit_refuses", takes):
            self.svc.kit_manifest_used(on)                                # as a view of WuxianKit takes it
            self.assertTrue(until(lambda: self.hearing() == ["bus:mail.arrived", "state:sm.act.collect"]), self.kit.calls)
            self.assertTrue(until(lambda: "hears_refused" not in self.row()))
            beat = {"id": 3, "source": "state", "time": 1, "seq": 9, "t": 12.5, "by": "beat", "epoch": 1000,
                    "prev": 8, "path": "sm.act.collect.beat", "to": 4}       # the item as WuxianKit sends it: flat
            self.items({"id": 2, "source": "state", "time": 1, "seq": 8, "path": "sm.act.take.beat", "to": 1,
                        "epoch": 1000, "prev": 0}, beat)
            self.assertTrue(until(lambda: len(self.heard()) == 1))
            self.assertEqual(self.heard(), [{"entry": "state:sm.act.collect", "item": beat}])
            opened = len(self.kit.asked("kit.app.open"))
            self.svc.kit_manifest_used(dict(on, revision="r6"))           # another revision, the same sources:
            self.ok("GET", "/api/local")                                  # nothing is asked again
            self.assertEqual(len(self.kit.asked("kit.app.open")), opened)

    def test_a_refusal_without_a_catalog_leaves_out_that_extension(self):
        self.ok("POST", "/api/reactions/set", {"hear": "game:quest", "call": "sense.bags"})
        self.add("hx", hears=[{"entry": "bus:mail.arrived"}])
        self.add("hy", hears=[{"entry": "game:combat.begin"}, {"entry": "bus:demo.ping"}])
        self.ok("POST", "/api/local/call", {"cap": "hx.echo", "args": {"text": ""}})
        self.ok("POST", "/api/local/call", {"cap": "hy.echo", "args": {"text": ""}})
        self.assertTrue(until(lambda: "hears_refused" in self.row("hy")), self.kit.calls)
        self.assertTrue(until(lambda: self.kit.temps.get("reactions") == ["bus:mail.arrived", "game:quest"]))
        self.assertEqual([r["entry"] for r in self.row("hy")["hears_refused"]], ["bus:demo.ping", "game:combat.begin"])
        self.assertIn("game:combat.begin", self.row("hy")["hears_refused"][0]["why"])
        self.assertNotIn("hears_refused", self.row("hx"))
        self.assertEqual(self.reaction_errors(), [None])
        arrived = {"id": 7, "source": "bus", "topic": "mail.arrived", "data": {}, "time": 1}
        self.items(arrived)
        self.assertTrue(until(lambda: len(self.heard()) == 1))
        self.kit.calls.clear()                   # a change elsewhere: hy is not tried again (no slot for it)
        self.ok("POST", "/api/reactions/set", {"hear": "game:zone", "call": "sense.bags"})
        self.assertTrue(until(lambda: self.kit.temps.get("reactions") == ["bus:mail.arrived", "game:quest",
                                                                           "game:zone"]), self.kit.calls)
        self.assertEqual(len(self.kit.asked("kit.app.open")), 1)

    def test_a_reactions_app_left_running_is_stopped(self):
        self.kit.temps.update(reactions=["bus:old"], reactions_2=["bus:older"])   # a workshop before this one's
        self.kit.emit("kit.ready", {"version": "0.10.4", "revision": "r9"})
        self.assertTrue(until(lambda: not self.kit.temps), self.kit.calls)
        self.assertEqual(sorted(a["app"] for a in self.kit.asked("kit.app.stop")), ["reactions", "reactions_2"])
        self.kit.calls.clear()
        self.ok("POST", "/api/reactions/set", {"hear": "game:quest", "call": "sense.bags"})
        self.assertTrue(until(lambda: self.kit.temps == {"reactions": ["game:quest"]}), self.kit.calls)
        self.kit.emit("kit.ready", {"version": "0.10.4", "revision": "r10"})     # what is needed stays
        self.assertTrue(until(lambda: len(self.kit.asked("kit.app.open")) == 2), self.kit.calls)
        self.ok("GET", "/api/local")
        self.assertEqual(self.kit.asked("kit.app.stop"), [])
        self.assertEqual(self.kit.temps, {"reactions": ["game:quest"]})

    def test_one_that_hears_nothing(self):
        self.add("hx")
        self.ok("POST", "/api/local/call", {"cap": "hx.echo", "args": {"text": ""}})
        self.assertNotIn("hears", self.row())
        self.assertIsNone(self.hearing())


if __name__ == "__main__":
    unittest.main()
