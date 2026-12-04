"""The quiet set (daemon/quiet.py): DEFAULT_QUIET less what an ask of addon_events listens to now, and for GRACE seconds
after it ended; the daemon's addon_events lifts what it waits for, and the loop hands the set to its Companion."""
import asyncio
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from wuxianworkshop.core import mailbox as MB
from wuxianworkshop.daemon import companion as C
from wuxianworkshop.daemon import quiet as Q
from wuxianworkshop.daemon.journal import Journal
from wuxianworkshop.daemon.service import Service

ALL = ("guide.*", "kit.dropped", "kit.extension")


class Overlaps(unittest.TestCase):
    def test_a_whole_topic(self):
        self.assertTrue(Q.overlaps("kit.dropped", "kit.*"))
        self.assertTrue(Q.overlaps("kit.dropped", "kit.dropped"))
        self.assertTrue(Q.overlaps("kit.dropped", "*"))
        self.assertFalse(Q.overlaps("kit.dropped", "kit.[cr]*"))   # WuxianKit's watch (mcp/kit.py)
        self.assertFalse(Q.overlaps("kit.dropped", "kit.app"))

    def test_a_prefix(self):
        for glob in ("guide.change", "guide.*", "*", "g*", "guide.?i", "*.change", "gu[ij]de.ui", "[!x]uide.*"):
            self.assertTrue(Q.overlaps("guide.*", glob), glob)
        for glob in ("guid", "kit.*", "app.guild", "[!g]uide.*", "guide", "local.*", "guidex.*"):
            self.assertFalse(Q.overlaps("guide.*", glob), glob)

    def test_an_odd_bracket_is_a_literal(self):
        self.assertFalse(Q.overlaps("guide.*", "guide[.x"))
        self.assertTrue(Q.overlaps("kit.dropped", "kit.dropped"))

    def test_what_an_ask_lifts(self):
        self.assertEqual(Q.lifted_by(None, None), set(ALL))                    # every event
        self.assertEqual(Q.lifted_by("WuxianKit", None), set(ALL))
        self.assertEqual(Q.lifted_by("Wuxian*", None), set(ALL))
        self.assertEqual(Q.lifted_by("MyAddon", None), set())                  # another addon's own
        self.assertEqual(Q.lifted_by("WuxianKit", ["guide.change"]), {"guide.*"})
        self.assertEqual(Q.lifted_by("MyAddon", ["kit.extension"]), {"kit.extension"})   # the game quiets by topic
        self.assertEqual(Q.lifted_by("WuxianKit", ["kit.*", "app.x"]), {"kit.dropped", "kit.extension"})
        self.assertEqual(Q.lifted_by("WuxianKit", ["app.guild", "kit.app", "kit.ready"]), set())   # wuxian listen
        self.assertEqual(Q.lifted_by("WuxianKit", ["kit.proposal"]), set())    # wk_wait
        self.assertEqual(Q.lifted_by("local", ["local.*"]), set())


class Waiters(unittest.TestCase):
    def setUp(self):
        self.t = 1000.0
        self.q = Q.Quiet(clock=lambda: self.t)

    def test_nobody_listens(self):
        self.assertEqual(self.q.current(), ALL)

    def test_a_waiter_lifts_its_topics_and_grace_follows(self):
        end = self.q.listen("WuxianKit", ["guide.change"])
        self.assertEqual(self.q.current(), ("kit.dropped", "kit.extension"))
        end()
        self.t += Q.GRACE - 1
        self.assertEqual(self.q.current(), ("kit.dropped", "kit.extension"))    # a long poll asks again at once
        again = self.q.listen("WuxianKit", ["guide.*"])
        self.t += 5
        again()
        self.t += Q.GRACE - 1
        self.assertEqual(self.q.current(), ("kit.dropped", "kit.extension"))    # from the last one's end
        self.t += 2
        self.assertEqual(self.q.current(), ALL)

    def test_waiters_overlap(self):
        a = self.q.listen(None, ["kit.*"])
        b = self.q.listen(None, ["guide.ui", "kit.dropped"])
        self.assertEqual(self.q.current(), ())
        b()
        self.t += Q.GRACE + 1
        self.assertEqual(self.q.current(), ("guide.*",))                         # a still waits
        self.assertEqual(self.q.listening(), dict(quiet=["guide.*"], lifted=["kit.dropped", "kit.extension"], asks=1))
        a()
        a()                                                                      # ended twice: once
        self.t += Q.GRACE + 1
        self.assertEqual(self.q.current(), ALL)

    def test_an_ask_that_lifts_nothing_is_not_kept(self):
        end = self.q.listen("WuxianKit", ["app.guild"])
        self.assertEqual(self.q.listening()["asks"], 0)
        end()


class Loop(unittest.TestCase):
    def test_the_companion_asks_the_loop(self):
        with tempfile.TemporaryDirectory() as tmp, mock.patch.dict(os.environ, {"WUXIAN_HOME": str(Path(tmp) / "home")}):
            addons = Path(tmp) / "AddOns"
            (addons / "WoWBridge").mkdir(parents=True)
            MB.install(addons, pool=16)
            loop = C.CompanionLoop(addons, capture="gdi", wait_restart=False, files=False, log=lambda text: None,
                                   find_window=lambda: None)
            self.assertIsNone(loop.comp.quiet_now())            # no daemon: nothing said, as before
            loop.quiet_now = lambda: ("guide.*",)
            self.assertEqual(loop.comp.quiet_now(), ("guide.*",))


class Worker:
    """a stand-in for the companion loop: only what the service sets on it"""


class Daemon(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.journal = Journal()
        self.worker = Worker()
        self.svc = Service(lambda **kw: self.worker, journal=self.journal)

    async def test_the_loop_gets_the_set(self):
        self.assertEqual(self.worker.quiet_now(), ALL)

    async def test_a_waiting_ask_lifts_what_it_waits_for(self):
        task = asyncio.create_task(self.svc.addon_events("WuxianKit", "guide.change", -1, 100, 5))
        await asyncio.sleep(0.05)
        self.assertEqual(self.worker.quiet_now(), ("kit.dropped", "kit.extension"))
        self.journal.add("EVENT", json.dumps(dict(a="WuxianKit", t="guide.change", d={"slot": "input"})))
        got = await asyncio.wait_for(task, 2)
        self.assertEqual([e["topic"] for e in got["events"]], ["guide.change"])
        self.assertEqual(self.svc.quiet.listening()["asks"], 0)
        self.assertEqual(self.worker.quiet_now(), ("kit.dropped", "kit.extension"))   # its grace

    async def test_the_manifest_says_the_base(self):
        """I2: the manifest's quiet topics and its extensions' events marked quiet; an older one: the built-in set"""
        manifest = {"revision": "r1", "quiet": ["kit.dropped", "kit.extension"], "extensions": [
            {"id": "guide", "events": [{"topic": "guide.change", "quiet": True}, {"topic": "guide.wait"}]},
            {"id": "x", "events": [{"topic": "x.tick", "quiet": True}, "bad"]}]}
        self.svc.kit_manifest_used(manifest)
        self.assertEqual(self.worker.quiet_now(), ("kit.dropped", "kit.extension", "guide.change", "x.tick"))
        task = asyncio.create_task(self.svc.addon_events("WuxianKit", "x.*", -1, 100, 5))
        await asyncio.sleep(0.05)
        self.assertEqual(self.worker.quiet_now(), ("kit.dropped", "kit.extension", "guide.change"))
        task.cancel()
        self.svc.kit_manifest_used({"revision": "r0", "extensions": []})     # a WuxianKit before I2
        self.assertEqual(self.worker.quiet_now(), ALL)
        self.svc.kit_manifest_used(None)
        self.assertEqual(self.worker.quiet_now(), ALL)
        self.assertIsNone(Q.base_of({"extensions": []}))
        self.assertEqual(Q.base_of({"quiet": [], "extensions": []}), ())

    async def test_an_ask_that_fails_lifts_nothing(self):
        with self.assertRaises(Exception):
            await self.svc.addon_events("WuxianKit", "guide.change", -2, 100, 5)
        self.assertEqual(self.worker.quiet_now(), ALL)


if __name__ == "__main__":
    unittest.main()
