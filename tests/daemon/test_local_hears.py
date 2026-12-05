"""What a local extension hears while its process runs, over a real daemon (a FakeGame link; WuxianKit answered by
test_local_api's Kit, tests/local/fixture_ext.py as the extension, its hears given): its game entries join the
reactions' temporary app only while the process runs, the items that app hears and the items of a source on this
computer go to the process as heard {entry, item}, nothing after it stopped, its row's hears and heard, and the
reactions' app opened again when its 12 hours expired."""
import unittest

from tests.daemon.test_local_api import LocalDaemon
from tests.local.util import until

HEARS = [{"entry": "bus:path.arrived"}, {"entry": "hx:said", "when": {"data.text": "hi"}}]


class Hears(LocalDaemon, unittest.TestCase):
    LETTER = "Hear"

    def heard(self):
        return self.ok("POST", "/api/local/call", {"cap": "hx.heard"})["result"]

    def row(self):
        return next(r for r in self.ok("GET", "/api/local")["extensions"] if r["id"] == "hx")

    def hearing(self):
        opened = self.kit.asked("kit.app.open")
        return opened[-1]["temp"]["hear"] if opened and "temp" in opened[-1] else None

    def items(self, *items):
        self.kit.emit("app.reactions", {"app": "reactions", "reason": "item", "items": list(items)})

    def test_heard_while_it_runs(self):
        self.add("hx", hears=HEARS)
        self.ok("POST", "/api/local/call", {"cap": "hx.echo", "args": {"text": ""}})     # it starts
        self.assertTrue(until(lambda: self.hearing() == ["bus:path.arrived"]), self.kit.calls)  # hx:said is local
        arrived = {"id": 7, "source": "bus", "topic": "path.arrived", "data": {"node": 3}, "time": 1}
        self.items({"id": 6, "source": "bus", "topic": "path.stuck", "data": {}, "time": 1}, arrived)
        self.assertTrue(until(lambda: len(self.heard()) == 1))
        self.assertEqual(self.heard(), [{"entry": "bus:path.arrived", "item": arrived}])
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
        self.assertTrue(until(lambda: self.hearing() == ["bus:path.arrived", "game:quest"]), self.kit.calls)
        self.kit.calls.clear()
        self.kit.emit("kit.app", {"app": "reactions", "on": False, "why": "expired"})
        self.assertTrue(until(lambda: self.hearing() == ["bus:path.arrived", "game:quest"]), self.kit.calls)
        self.kit.calls.clear()
        self.kit.emit("kit.app", {"app": "reactions", "on": False, "why": "stopped"})   # (not opened again for that)
        self.ok("GET", "/api/local")
        self.assertEqual(self.kit.asked("kit.app.open"), [])

    def test_one_that_hears_nothing(self):
        self.add("hx")
        self.ok("POST", "/api/local/call", {"cap": "hx.echo", "args": {"text": ""}})
        self.assertNotIn("hears", self.row())
        self.assertIsNone(self.hearing())


if __name__ == "__main__":
    unittest.main()
