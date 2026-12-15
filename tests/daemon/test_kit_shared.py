"""One WuxianKit table for every view (mcp/kit_shared.py): the daemon makes it once per etag and serves it at
/api/kit/table (304 while If-None-Match names it), wk_docs and prompts at /api/kit/docs and /api/kit/prompt; a report's
answer says the etag. A stdio server takes that table (SharedKitTools): no watch, no asks of the game of its own; it
fetches again on a notice (another etag) or when a call found a tool gone (refresh); an older daemon (404) or a client
without the request: it builds its own view, as before; the daemon away: the kept manifest stands."""
import asyncio
import os
import tempfile
import time
import unittest
import urllib.error
import urllib.request
from pathlib import Path
from unittest import mock

from tests.daemon.test_agent_access import WK, Game, manifest, talk
from tests.daemon.test_server import MUTEX, FakeGame, request
from wuxianworkshop.cli.client import DaemonClient
from wuxianworkshop.core import mailbox as MB
from wuxianworkshop.daemon import kitcache, server as daemon
from wuxianworkshop.daemon.api import ApiError
from wuxianworkshop.mcp import kit, kit_shared, server


def wk(tools):
    return sorted(t for t in tools if t.startswith("wk_"))


class SharedTableApi(unittest.TestCase):
    """over a real daemon with a stand-in game"""

    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.env = mock.patch.dict(os.environ, {"WUXIAN_HOME": str(Path(cls.tmp.name) / "home")})
        cls.env.start()
        addons = Path(cls.tmp.name) / "client" / "Interface" / "AddOns"
        (addons / "WoWBridge").mkdir(parents=True)
        MB.install(addons, pool=64)
        cls.handle = daemon.start(worker_factory=lambda on_debug, log: FakeGame(addons, on_debug=on_debug, log=log),
                                  mutex_name=MUTEX + "Shared")
        cls.game = Game(manifest())
        cls.handle.service.call_exposed = cls.game.call_exposed
        cls.handle.service.addon_api = cls.game.addon_api
        (addons / "WuxianKit").mkdir()
        (addons / "WuxianKit" / "WuxianKit.toc").write_text("## Interface: 16001\n## Version: 0.4.0\n", encoding="utf-8")
        # the daemon's own round of reconciling the local apps once the link is up (owed at its start: kit.local.set,
        # kit.apps) goes first: else it can fall between a test's count of what the game was asked and its look
        apps, end = cls.handle.service.apps, time.monotonic() + 20
        while (apps.reconcile_owed or apps.reconciled is None) and time.monotonic() < end:
            time.sleep(0.02)
        if apps.reconcile_owed or apps.reconciled is None:
            cls.tearDownClass()
            raise AssertionError("the daemon's first round of reconciling the local apps did not end within 20 s")

    @classmethod
    def tearDownClass(cls):
        cls.handle.stop()
        cls.env.stop()
        cls.tmp.cleanup()

    def client(self):
        return DaemonClient({"port": self.handle.port, "token": self.handle.token})

    def test_the_table_and_its_etag(self):
        c = self.client()
        wire = c.kit_table()
        self.assertEqual(wk(t["name"] for t in wire["table"]["tools"]), WK)
        self.assertEqual(wire["table"]["manifest"]["revision"], "r1")
        self.assertIsNone(c.kit_table(wire["etag"]))                              # the same: 304
        req = urllib.request.Request(self.handle.url + "api/kit/table", headers={
            "Authorization": f"Bearer {self.handle.token}", "If-None-Match": f'"{wire["etag"]}"'})
        with self.assertRaises(urllib.error.HTTPError) as caught:
            urllib.request.urlopen(req, timeout=20)
        with caught.exception as e:
            self.assertEqual((e.code, e.headers["ETag"]), (304, f'"{wire["etag"]}"'))
        self.assertEqual(c.kit_table("another")["etag"], wire["etag"])
        answer = request(self.handle, "POST", "/api/mcp/report", dict(pid=4242, version=self.handle.service.version))
        self.assertEqual(answer, {"ok": True, "kit": wire["etag"]})               # the reports say it too
        self.game.manifest = manifest("r2")
        try:
            with mock.patch.object(kitcache, "REVISION_FRESH", 0):
                again = c.kit_table(wire["etag"], refresh=True)                    # the daemon's view asks the game
            self.assertNotEqual(again["etag"], wire["etag"])
            self.assertEqual(again["table"]["manifest"]["revision"], "r2")
        finally:
            self.game.manifest = manifest()
            with mock.patch.object(kitcache, "REVISION_FRESH", 0):
                c.kit_table(refresh=True)

    def test_a_stdio_server_takes_it(self):
        c = self.client()
        c.kit_table()                                                             # the daemon's view has looked
        backend = server.HttpBackend(c)
        watched, own = [], backend.addon_events

        async def addon_events(*args):
            watched.append(args)
            return await own(*args)
        backend.addon_events = addon_events
        mcp = server.build_server(backend)
        asked, calls = len(self.game.asked), len(self.game.calls)
        [tools] = talk(mcp, ("2026-07-28", "claude-code", "2.1.293"))           # lists, calls wk_tune_cvar_get
        view = mcp.kit_tools
        self.assertIsInstance(view, kit_shared.SharedKitTools)
        self.assertEqual((wk(tools), view.shared, view.watching, view.local_watching), (WK, True, None, None))
        self.assertEqual(watched, [])                                             # no watch of its own
        self.assertEqual(self.game.asked[asked:], ["tune.cvar.get"])              # the call, no ask of the kit
        self.assertEqual(self.game.calls[calls:], ["tune.cvar.get"])
        self.assertEqual(server.report(mcp)["kit"], {"tools": len(WK), "revision": "r1", "protocol": 1})
        docs = asyncio.run(mcp.call_tool("wk_docs", {})).content[0].text
        self.assertEqual(docs, c.kit_docs()["text"])                              # the daemon's words
        self.assertIn("`tune`", docs)
        page = asyncio.run(mcp.read_resource("wuxian://kit/tune"))
        self.assertEqual(list(page)[0].content, c.kit_docs(extension="tune")["text"])
        with self.assertRaises(Exception) as caught:
            asyncio.run(mcp.call_tool("wk_docs", {"extension": "nope"}))
        self.assertIn("no extension 'nope'", str(caught.exception))
        self.assertIsNone(asyncio.run(view.prompt("nope", {})))
        with self.assertRaises(ApiError) as caught:
            c.kit_prompt("nope")
        self.assertEqual((caught.exception.status, caught.exception.code), (404, "not_found"))


class Daemonside:
    """HttpBackend as SharedKitTools calls it, over a daemon's view of a stand-in game (kit_shared's daemon side)"""

    def __init__(self, game):
        self.view = kit.KitTools(game, store=False)
        self.fetched = []

    async def kit_table(self, etag=None, refresh=False):
        self.fetched.append((etag, refresh))
        wire = await kit_shared.wire_of(self.view, refresh)
        return None if etag == wire["etag"] else wire

    async def kit_docs(self, extension=None, skill=None, arguments=None):
        return await kit_shared.docs_of(self.view, extension, skill, arguments)

    async def kit_prompt(self, name, arguments=None):
        return await kit_shared.prompt_text(self.view, name, arguments)

    async def call_exposed(self, addon, name, args=None, timeout_ms=10000, most=None):
        return await self.view.backend.call_exposed(addon, name, args, timeout_ms, None, most)

    async def addon_events(self, *args):
        raise AssertionError("a stdio view that takes the daemon's table has no watch")


class StdioView(unittest.IsolatedAsyncioTestCase):
    async def test_a_notice_and_a_refresh(self):
        game = Game(manifest())
        daemonside, told = Daemonside(game), []

        async def notify():
            told.append(1)
        view = kit_shared.SharedKitTools(daemonside, store=False, notify=notify)
        self.assertEqual(wk(t.name for t in await view.list()), WK)
        first = view.etag
        self.assertEqual(daemonside.fetched, [(None, False)])
        await view.list()
        self.assertEqual(len(daemonside.fetched), 1)                              # fresh: not asked again
        view.notice(first)                                                        # the same etag: nothing
        await asyncio.sleep(0.01)
        self.assertEqual(len(daemonside.fetched), 1)

        off = manifest("r2")
        off["extensions"][1]["state"] = "off"                                     # tune turned off in the game
        game.manifest = off
        daemonside.view.stale = True
        await daemonside.view.current(wait=True)                                  # the daemon's view heard of it
        view.notice(kit_shared.etag_of(daemonside.view))                          # (the report's answer)
        await asyncio.sleep(0.05)
        self.assertEqual(daemonside.fetched[-1], (first, False))
        self.assertNotIn("wk_tune_cvar_get", [t.name for t in view.listing()])
        self.assertTrue(told)                                                     # the clients heard

        game.manifest = manifest("r3")                                            # back on; the daemon not told yet
        await view.call("wk_tune_cvar_get", {"name": "x"})                       # unknown here: the daemon asks again
        self.assertEqual(daemonside.fetched[-1][1], True)
        self.assertEqual(game.calls, ["tune.cvar.get"])

    async def test_a_lab_module_that_is_off(self):
        """the daemon's table carries the manifest's lab rows: a stdio view refuses a tool of a module switched off as the
        daemon's own view does (lab_off), not with the usual "not available now" """
        off = dict(manifest(), lab=[{"id": "sm", "title": "状态机", "on": False, "more": "x"}, "junk"])
        daemonside = Daemonside(Game(off))
        view = kit_shared.SharedKitTools(daemonside, store=False)
        await view.list()
        self.assertEqual(view.manifest["lab"], [{"id": "sm", "title": "状态机", "on": False}])
        with self.assertRaises(kit.ToolError) as caught:
            await view.call("wk_lab_sm_post", {})
        self.assertEqual(str(caught.exception), kit.lab_off(off, "wk_lab_sm_post"))
        with self.assertRaises(kit.ToolError) as own:
            await daemonside.view.call("wk_lab_sm_post", {})
        self.assertEqual(str(own.exception), str(caught.exception))

    async def test_an_older_daemon(self):
        """no shared table (404), or a client without the request: this view is KitTools, asks and watches itself"""
        class Older(Game):
            async def kit_table(self, etag=None, refresh=False):
                raise ApiError(404, "http_error", "404 Not Found")
        for game in (Older(manifest()), Game(manifest())):
            view = kit_shared.SharedKitTools(game, store=False)
            self.assertEqual(wk(t.name for t in await view.list()), WK)
            self.assertIs(view.shared, False)
            self.assertIn("kit.revision", game.asked)
            self.assertIsNotNone(view.watching)
            view.watching.cancel()
            if view.local_watching is not None:
                view.local_watching.cancel()

    async def test_the_daemon_away(self):
        """the daemon away: the kept manifest's tools stand, asked again AWAY seconds later; no watch"""
        class Away(Game):
            async def kit_table(self, etag=None, refresh=False):
                raise ApiError(503, "daemon_unreachable", "no daemon")
        with tempfile.TemporaryDirectory() as tmp:
            store = Path(tmp) / "kit-manifest.json"
            kit.save_cached(store, manifest())
            game = Away(manifest())
            view = kit_shared.SharedKitTools(game, store=store)
            self.assertEqual(wk(t.name for t in await view.list()), WK)
            self.assertEqual((view.shared, view.away, view.watching, game.asked), (None, True, None, []))
            self.assertFalse(view.shared_due())
            with mock.patch.object(kit_shared.time, "monotonic", return_value=time.monotonic() + kit.AWAY + 1):
                self.assertTrue(view.shared_due())


if __name__ == "__main__":
    unittest.main()
