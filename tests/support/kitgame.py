"""WuxianKit itself in the mock client (tests/support/wowmock.py), with the real WoWBridge, a real Companion and a
Service: the game for the tests that must know what the extension framework really answers and sends (its state layer
and lab: tests/daemon/test_state_kit.py). WuxianKit is another repository: the environment variable WUXIAN_KIT names
its folder (the one that holds WuxianKit/WuxianKit.toc and tests/kitmock.py, the framework's own stand-in for the rest
of the WoW API, which runs here on top of the workshop's mock as its tests/test_agent.py runs it). MISSING says why
there is none (the tests are skipped then); nothing is ever written there.

KitGame is one such game: call(name, args) is a capability called through the link (Service.call_exposed), events(topic)
what the journal has of a topic, run(seconds) the game's time (frames drawn: the framework's timers run off OnUpdate),
reload() a UI reload with the saved variables. Its Service has no worker: `data` runs the game until the call's result
is there, as the framework's own tests do it."""
import asyncio
import importlib.util
import os
import sys
from pathlib import Path

from tests.support import pours
from tests.support.wowmock import Session, lupa
from wuxianworkshop.daemon.api import parse_run
from wuxianworkshop.daemon.journal import Journal
from wuxianworkshop.daemon.quiet import base_of
from wuxianworkshop.daemon.service import Service
from wuxianworkshop.local import manifest as local_manifest
from wuxianworkshop.transport import link

ENV = "WUXIAN_KIT"
KIT = "WuxianKit"
kitmock, MISSING = None, None
_repo = os.environ.get(ENV)
if not _repo:
    MISSING = f"{ENV} does not name WuxianKit's repository"
elif lupa is None:
    MISSING = "lupa is not installed"
else:
    _root = Path(_repo)
    if not (_root / KIT / f"{KIT}.toc").is_file() or not (_root / "tests" / "kitmock.py").is_file():
        MISSING = f"{ENV}={_repo} is not WuxianKit's repository (no {KIT}/{KIT}.toc, or no tests/kitmock.py)"
    elif not (_root / KIT / "Core" / "State" / "Out.lua").is_file():
        MISSING = f"the WuxianKit at {ENV}={_repo} has no state layer (Core/State/Out.lua)"
    else:
        _spec = importlib.util.spec_from_file_location("wuxian_kitmock", _root / "tests" / "kitmock.py")
        kitmock = importlib.util.module_from_spec(_spec)
        sys.modules["wuxian_kitmock"] = kitmock
        _bytecode, sys.dont_write_bytecode = sys.dont_write_bytecode, True     # (no __pycache__ left in that repository)
        try:
            _spec.loader.exec_module(kitmock)
        except Exception as e:                           # pragma: no cover
            kitmock, MISSING = None, f"{_root / 'tests' / 'kitmock.py'} does not load: {e!r}"
        finally:
            sys.dont_write_bytecode = _bytecode


def load_kit(test, s):
    """WuxianKit's files run in the mock client's session s (before its login), on top of the framework's own
    stand-in for the WoW API it uses: the core's private table (the player's switches: ns.Act)"""
    lua = s.lua
    lua.execute(kitmock.KIT.encode(), lua.table_from({b"load_addon": lambda name: None}))
    kitmock.install(lua, [kitmock.KIT_DIR], loaded=(KIT,))
    ns = kitmock.run_files(test, lua, kitmock.KIT_DIR)
    s.loaded.append(KIT)                                 # (its ADDON_LOADED at the login: its saved variables are in)
    return ns


def saved_of(s):
    """(WoWBridgeDB, {global: literal} of the framework's saved variables) as session s leaves them at a /reload"""
    g = s.lua.globals()
    g[b"__fire"](b"PLAYER_LOGOUT")
    dump = g[b"__dump"]
    saved = {name: dump(g[name.encode()]) for name in ("WuxianKitDB",) if g[name.encode()] is not None}
    return (dump(g[b"WoWBridgeDB"]) if g[b"WoWBridgeDB"] is not None else None), saved


class KitGame:
    """test: the TestCase (its failures, its cleanups). lab: the lab modules the player switches on once the game is
    in (their ids). standby: the link stands by as an installed WoWBridge's does (a session only while things pass)
    and tells the game which topics nobody listens for, as the daemon does: an event the framework sends only to a
    listener needs one then (Service.addon_events is the ask). Without it frames always come and every event goes
    up, as in the framework's own tests"""

    def __init__(self, test, lab=(), standby=False):
        self.test, self.got, self.journal, self.standby = test, [], Journal(), standby
        self.svc = svc = Service(lambda **kw: None, journal=self.journal)
        self.s = self.ns = self.comp = None
        self.enter(Session(test, db=b'{ appNew = true, link = "standby" }' if standby else None))
        got, game = self.got, self

        async def data(verb, payload, timeout_ms=10000, what="call"):     # the daemon's data call, over this game
            job = game.comp.data_call(verb, payload)
            for _ in range(400):
                game.s.run(0.25)
                text = next((t for k, t in got if k == "RUN" and t.startswith(f"{job} ")), None)
                if text is not None:
                    return job, Service.run_result(parse_run(text))
            test.fail(f"no RUN result for data call {job}")
        svc.data, svc.data_calls = data, lambda: self.comp.data_calls()
        pours.wire(test, svc, self.comp, self)         # (self: the session of the moment runs, also after a reload)
        svc.link_is_up, svc.ui_session = lambda: self.comp.link_up, lambda: self.comp.current
        self.s.run(8)
        for module in lab:
            test.assertTrue(self.ns[b"Act"](b"lab", module.encode(), True)[0], module)
        self.s.run(2)
        if standby:
            svc.quiet.clock = self.now                   # (a listener's grace in the game's time)
            svc.kitside.kit_manifest_used(self.call("kit.manifest"))
            test.addCleanup(local_manifest.use_kit, None)
            self.comp.quiet_now = svc.quiet.current
            self.s.run(2)

    def enter(self, s):
        """a UI session begins in the mock client s: WuxianKit's files run in it, the player logs in"""
        self.test.addCleanup(s.close)
        self.ns = load_kit(self.test, s)
        if self.comp is None:
            def on_debug(kind, text):
                self.got.append((kind, text))
                self.journal.add(kind, text)
            self.comp = link.Companion(s.addons, clock=s.now, log=lambda text: None, on_debug=on_debug)
            if self.standby:
                self.comp.standby = True
                self.comp.settings(False, 300.0)
            self.comp.new_process("P1-100")
        else:
            self.comp.clock = s.now
        s.comp, self.s = self.comp, s
        s.login()

    def now(self):
        return self.s.now()

    def run(self, seconds, dt=0.05):
        self.s.run(seconds, dt)

    def call(self, name, args=None):
        return asyncio.run(self.svc.call_exposed(KIT, name, args))["result"]

    def page(self, topic, since=0):
        """(the events of a topic or a list of them from journal id `since` on, the id to go on from); asking is
        listening, as with the daemon"""
        got = asyncio.run(self.svc.addon_events(addon=KIT, topic=topic, since=since, limit=1000))
        return got["events"], got["next"]

    def events(self, topic):
        return [e["data"] for e in self.page(topic)[0]]

    def lua(self, code, *args):
        return self.s.lua.execute(code.encode(), *args)

    def errors(self):
        return kitmock.py(self.s.lua.eval(b"__errors")) or []

    def click_run(self):
        """the player clicks 执行 on the proposal the window shows"""
        run = self.s.lua.globals()[b"WuxianKitProposal"][b"run"]
        run.Click(run)

    def reload(self):
        """/reload: a new Lua state with what the addons saved, the same client and link"""
        old = self.s
        db, saved = saved_of(old)
        again = Session(self.test, client=old.client, db=db, t0=old.now() + 5, comp=self.comp, tmp=old.tmp, saved=saved)
        again.initial = False
        self.enter(again)
        self.s.run(8)
        return again
