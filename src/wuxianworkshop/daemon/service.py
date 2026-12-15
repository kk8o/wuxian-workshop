"""What the daemon does for its clients, behind the HTTP routes (server.py) and the MCP tools (mcp/server.py): the
operations of the HTTP interface (daemon/server.py) as async methods that return the JSON bodies, or raise api.ApiError.

The Companion lives on the worker thread (companion.CompanionLoop); every operation that touches it is a callable handed
to CompanionLoop.request() and awaited here. run and load remember the job ids the Companion hands out; the RUN results
the addon sends back arrive as on_debug() on the worker thread and resolve the waiting futures through the asyncio loop.
Everything the Companion logs or reports goes into the Journal (INFO for its notes).
Before an addon's code goes to the game (load, the start of a watch, a watched file saved) a version of the addon is kept
(agent/history.py): load and watch keep it before they answer, the saves of a watch on the history thread. Its Lua is
checked first (agent/lint.py): a syntax error keeps it out of the game (load answers 422 check_failed, a watched save is
not loaded), the other findings come with load's answer; check() is the whole report, the running game asked about the
names it could not settle. What the game answers (the check's live step, verify: the MCP tool api_verify) is kept per
client build (seen.py), and a kept answer settles a name in later checks without asking again.
Local extensions (local/host.py) are WuxianKit's extensions on this computer: processes that speak JSON-RPC over stdio,
registered, started on their first call, checked, stopped and their output read here, over the same HTTP and MCP
(localext.py LocalExt: local_call, the extension_* operations, the reactions). Their apps are kept the same in WuxianKit
as their manifests say, and the apps their programs drive kept open (localapps.py LocalApps). All of that needs the
game's WuxianKit to be KIT_NEEDS or newer (kitside.py KitSide: which WuxianKit runs). The rest of the parts: who holds
the link (linkctl.py LinkControl), the version report (versions.py VersionReport), the 扩展 page's Agent 接入
(access.py AgentAccess) and catalog (catalog.py CatalogPage), the lab modules of the game's WuxianKit, read only
(lab.py LabSide). Each part gets what it needs at construction; the service
routes the worker's and WuxianKit's events to them (kit_event, link_came_up, game_gone, local_changed) and serves what
they do to the HTTP routes and the MCP tools (thin methods: the MCP server takes the service as its backend).
The wakes of an app that local extensions add to (their manifest's adds.<app>.wake) go into the journal with those
extensions' notes, in the order they came with the app's kit.app events (daemon/notes.py).
"""
import asyncio
import fnmatch
import inspect
import json
import os
import re
import secrets
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from .. import __version__, agents, apidocs, compat, content, extensions, i18n, scaffold, seen
from ..local.host import Host as LocalHost
from ..local.reactions import Reactions, catalog_of
from ..agent import history, lint, made, probes
from ..agent.commands import addon_folder, toc_files
from ..agent.snap import SnapError, capture, in_picture, link_frame, save_snap
from ..cli.mcpconfig import mcp_command
from ..core import mailbox as MB
from ..core.game import isolated
from ..paths import removed_dir, settings_file
from ..updater import Scheduler, Updater
from .access import AgentAccess
from .api import MAX_TIMEOUT_MS, ApiError, chunk_file, parse_run, timeout_seconds
from .catalog import CatalogPage
from .journal import REQUEST_ID
from .kitcache import KIT, SHARED, KitCache
from .kitside import KIT_NEEDS, KitSide   # noqa: F401  (KIT_NEEDS: read as service.KIT_NEEDS)
from .lab import LabSide
from .linkctl import LINK_MODES, LinkControl
from .localapps import LocalApps
from .localext import LOCAL, REACTIONS_APPS, LocalExt
from .notes import Notes
from .quiet import Quiet
from .versions import VersionReport

OWN_READS = ("kit.revision", "kit.manifest", "kit.capabilities", "kit.apps")   # what WuxianKit's views read of it for themselves

WORKER_TIMEOUT = 30.0        # seconds a request may wait for the worker thread (a WGC snapshot may hold it for one)
FONT_SCALES = (90, 100, 110, 125, 150)   # the settings' font_scale: the page's size in per cent (app.js applyScale)
# the settings' extension_approval, who approves a local extension's command before its first run: "ask" the player
# (once for each command, in the App), "auto" the workshop by itself (for developing extensions)
EXTENSION_APPROVALS = ("ask", "auto")
TRY_HOLD = 5                              # seconds past try's window the addon keeps the session (its end marker)
MAX_TOPICS = 16              # topics one ask of addon_events may name (any one matches)
POUR_WAIT = 90.0             # seconds a pour waits for the link to come back (minimized, a loading screen)
POUR_ASK = 20.0              # seconds with the link up and no new segment of a pour before the missing ones are asked
                             # for again (the link brings a lost frame again by itself within seconds: this is for a
                             # segment lost whole), then again after twice that ...
POUR_QUIET = 60.0            # ... and before the answer is given up
POUR_NOTE = 10.0             # seconds between the journal's notes on how far a long answer has come
POUR_POLL = 0.25             # seconds between a pour's looks at how far it is (a segment that comes wakes it at once)
_now = time.monotonic        # the clock of a pour's waits (a test's mock client puts the game's, and POUR_POLL 0)
CATALOG_FIRST = 10           # seconds after start that the daemon reads the extension catalog first (then CATALOG_AGE)
# what `addons` says when it lists addons an agent made (made: true): only the player removes them
MADE_NOTE = ("made: true marks an addon made with the workshop (new_addon). It stays in the game, loading at every "
             "start, until the player removes it: in the App, 插件 (Addons) > Agent 插件 > 移除 (Remove), which moves "
             "its folder and SavedVariables out and can put them back. When one is no longer needed, tell the player "
             "so; never delete it yourself")
# the probe that says which of NAMES the running game has loaded (made_addons)
LOADED_CHUNK = ("local out = {}\nfor i, n in ipairs(NAMES) do\n\tlocal ok, loaded = pcall(C_AddOns.IsAddOnLoaded, n)\n"
                "\tout[i] = (ok and loaded) and 'true' or 'false'\nend\nreturn '[' .. table.concat(out, ',') .. ']'")


def short_list(numbers, most=12):
    """a list of numbers for a note: the first `most`, and how many more"""
    text = ", ".join(map(str, numbers[:most]))
    return text + (f" and {len(numbers) - most} more" if len(numbers) > most else "")


def _pool(comp):
    """the mailbox slots of this game process the link writes (Companion.pool: what the addon reads, at most the
    program's); a stand-in without it (tests): MB.POOL"""
    pool = getattr(comp, "pool", None)
    return pool if isinstance(pool, int) and pool > 0 else MB.POOL


class Pouring:
    """the segments of one pour as they come: the worker thread hands each to add() through the loop"""

    def __init__(self, session):
        self.session, self.loop = session, asyncio.get_running_loop()
        self.got = {}                    # segment number -> its bytes
        self.m = self.size = None        # how many segments there are, and their bytes together (the game's answer)
        self.last = _now()               # when the latest new one came (or the link came back)
        self.came = asyncio.Event()

    def add(self, sid, i, m, data):
        if sid != self.session or (self.m is not None and m != self.m) or i in self.got:
            return
        self.m, self.got[i], self.last = m, data, _now()
        self.came.set()

    def complete(self):
        return self.m is not None and len(self.got) >= self.m

    def missing(self):
        """the numbers of the segments not in yet; None while it is not known how many there are"""
        return None if self.m is None else [i for i in range(1, self.m + 1) if i not in self.got]

    def bytes(self):
        return sum(map(len, self.got.values()))


def resolve_target(addons, spec):
    """the file or folder a load / watch target names: absolute, or relative to the AddOns or the client folder"""
    path = Path(spec)
    if not path.is_absolute():
        path = next((base / spec for base in (addons, addons.parent.parent) if (base / spec).exists()), None)
    return path if path is not None and path.exists() else None


def is_own(addons, path):
    """WoWBridge's own files: loading them again would start a second link"""
    p = path.resolve()
    return any(p == d or d in p.parents for d in (addons.resolve() / "WoWBridge", addons.resolve() / "!WuxianWorkshop"))


def call_load(comp, spec, reset):
    """comp.load(spec), with reset once the Companion's load takes it (the v0.8 addon's CODE reset flag)"""
    try:
        takes_reset = "reset" in inspect.signature(comp.load).parameters
    except (TypeError, ValueError):
        takes_reset = False
    return comp.load(spec, reset=reset) if takes_reset else comp.load(spec)


def _resolve(fut, value):
    if not fut.done():
        fut.set_result(value)


def _fail(fut, error):
    if not fut.done():
        fut.set_exception(error)


class Service:
    def __init__(self, worker_factory, *, journal, mode="developer", game_dir=None, version=__version__, updater=None,
                 sync_addons=False, extension_approval="ask", read_catalog=None):
        self.journal, self.mode, self.game_dir, self.version = journal, mode, game_dir, version
        # who approves a local extension's command (EXTENSION_APPROVALS): "ask" the player, once for each command, or
        # "auto", the workshop by itself (for developing extensions). The mode has no say in it
        self.extension_approval = extension_approval if extension_approval in EXTENSION_APPROVALS else "ask"
        self.sync_addons_on = sync_addons     # the real daemon: the game folder's addons follow the program (sync_addons)
        self.addon_sync, self.addons_pending = None, None
        self.made_checks = None               # the removals of addons an agent made that wait for the game (agent/made.py)
        self.updater, self.update_checks = updater, None      # updater.Updater; made in start() unless given
        self.content, self.content_checks = None, None        # content.ContentUpdater: newer content packs
        # the extension catalog: the one kept on disk from start() on, read again in the background every CATALOG_AGE
        # (read_catalog) and when the 扩展 page looks: status's versions know it without the page and never wait for the
        # website. read_catalog also lets the daemon check the website for content packs and the program's updates by
        # itself; None: the real daemon's (as sync_addons), never an isolated test instance's (WUXIAN_MUTEX): a test's
        # daemon does not reach wuxianwow.com by itself (W2: one that lived past 40 s asked for the content manifest)
        self.ext_catalog = extensions.Catalog(store=extensions.catalog_store())
        self.read_catalog = (sync_addons and not isolated()) if read_catalog is None else bool(read_catalog)
        self.catalog_checks = None
        self.local_mcp = None        # the daemon's own /mcp server (set by the server): its connections, its WuxianKit tools
        self.mcp_lazy = None         # the server.LazyMcp that builds it after the daemon listens (None: no MCP)
        self.kit_cache = KitCache(self.ui_session)   # what every view of WuxianKit asks, asked of the game once
        self.kit_sources = None      # the sources of the WuxianKit manifest last in force, as text (kit_manifest_used)
        self.started = time.time()
        self.pending = {}            # job id -> (asyncio loop, future) of a run / load waiting for its RUN result
        self.describing = {}         # (UI session, addon, brief) -> the addon_api answer on its way: callers share it
        self.pours = {}              # key -> the Pouring of a long answer whose segments come (pour)
        self.tells = None            # (kind, text) the Companion reported during the worker call in progress
        self.worker = worker_factory(on_debug=self.on_debug, log=self.on_log)
        self.thread = None
        self.url = self.mcp_url = None        # set by the server once the port is known
        self.closed = False
        self.tracing = asyncio.Lock()         # one trace at a time: they share the game-side frame
        self.history_pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="wuxian-history")
        self.history_big = set()             # addons too big to keep: said once
        self.loop = None                     # the server's asyncio loop (set before start()): what kit events start
        self.quiet = Quiet()                 # the event topics the game need not ring for: those nobody listens to
        note = lambda text: self.journal.add("INFO", text)      # noqa: E731

        def late(name):
            """a dependency handed to a part: the service's method looked up at each call (a test's stand-in counts)"""
            return lambda *args, **kwargs: getattr(self, name)(*args, **kwargs)

        # the parts, each with what it needs of the rest (daemon/linkctl.py, kitside.py, access.py, versions.py,
        # catalog.py, localapps.py, localext.py)
        self.linkctl = LinkControl(lambda: self.worker, note)
        self.kitside = KitSide(call_exposed=late("call_exposed"), kit_cache=self.kit_cache,
                               view=lambda: self.access.view_known(), quiet=self.quiet,
                               link_is_up=late("link_is_up"), link_word=late("link_word"))
        self.local = LocalHost(note=note, auto=lambda: self.extension_approval == "auto",
                               on_event=lambda eid, item: self.localext.local_event(eid, item),
                               on_call=lambda *a, **k: self.localext.extension_calls(*a, **k),
                               on_change=self.local_changed,
                               taken=lambda: self.kitside.kit_extension_ids(),
                               kit_version=lambda: self.kitside.kit_version_known(),
                               addons_dir=self.game_addons_known,
                               interface=self.client_interface_known,
                               game_side=lambda: self.kitside.game_side_known(),
                               kit_manifest=lambda: self.kitside.kit_manifest_known(),
                               lab_modules=lambda: self.labside.known(),
                               on_report=lambda eid, report: self.apps.local_report(eid, report),
                               verdict=lambda eid: self.version_report.local_verdict(eid))   # local/host.py
        self.reactor = Reactions(lambda *a: self.localext.reaction_call(*a), lambda *a: self.localext.reactions_hear(*a),
                                 lambda cap: self.localext.cap_kind(cap), note=note,
                                 local_sources=lambda: set(self.local.ids()),
                                 listeners=lambda: self.local.hearing(),       # the extensions' own hears (@ext.on)
                                 heard=lambda eid, entry, item: self.local.heard(eid, entry, item),
                                 tell=lambda eid, text: self.local.tell(eid, text),
                                 catalog=lambda: catalog_of(self.kitside.kit_manifest_known()),   # what the game takes
                                 refused=lambda eid, lost: self.local.hears_refused(eid, lost))
        self.notes = Notes(lambda app: self.local.adds(app), lambda *a, **k: self.localext.local_call(*a, **k),
                           self.wake_heard, self.soon,
                           control=lambda app, cmd: self.local.control_call(app, cmd),
                           state=lambda eid: self.localext.extension_state(eid), note=note)   # the notes on the apps' wakes
        self.apps = LocalApps(journal=self.journal, local=self.local, reactor=self.reactor, kitside=self.kitside,
                              linkctl=self.linkctl, kit_cache=self.kit_cache, call_exposed=late("call_exposed"),
                              link_is_up=late("link_is_up"), link_word=late("link_word"),
                              ui_session=late("ui_session"), soon=late("soon"), later=late("later"),
                              bridge=late("bridge_running"))
        self.drive = self.apps.drive         # local/drive.py: the apps the extensions' own programs drive
        self.access = AgentAccess(backend=self, version=version, started=self.started, mcp=lambda: self.local_mcp,
                                  lazy=lambda: self.mcp_lazy, kitside=self.kitside, apps=self.apps,
                                  link_word=late("link_word"), ui_session=late("ui_session"),
                                  addons_dir=late("addons_dir"))
        self.labside = LabSide(kitside=self.kitside, link_word=late("link_word"), ui_session=late("ui_session"),
                               manifest=self.lab_manifest, wanted=lambda: self.local.lab_wanted(),
                               on_change=self.lab_changed)   # daemon/lab.py: WuxianKit's lab modules, read only
        self.version_report = VersionReport(version=version, updater=lambda: self.updater,
                                            addons=late("game_addons_known"), bridge=late("bridge_running"),
                                            kitside=self.kitside, catalog=self.ext_catalog, local=self.local,
                                            agents=self.access.agents_seen, note=note)
        self.catalog = CatalogPage(catalog=self.ext_catalog, report=self.version_report, addons_dir=late("addons_dir"),
                                   kit_changed=self.access.kit_changed, note=note)
        self.localext = LocalExt(journal=self.journal, local=self.local, notes=self.notes, reactor=self.reactor,
                                 apps=self.apps, kitside=self.kitside, access=self.access,
                                 call_exposed=late("call_exposed"), link_is_up=late("link_is_up"), load=late("load"),
                                 soon=late("soon"), addons=late("game_addons_known"),
                                 approval=lambda: self.extension_approval)
        self.apps.hear_rows = self.localext.reactions_seen   # the reactions' apps a round finds and nobody needs
        if self.worker is not None:
            self.worker.quiet_now = self.quiet.current   # (daemon/quiet.py; the Companion says them to the game)
            self.worker.before_load = self.watch_saved   # the saves of a watch keep a version first
            self.worker.on_session = self.session_started
            self.worker.on_up = self.link_came_up
            self.worker.on_pour = self.on_pour      # the segments of a pour (worker thread)
            if hasattr(self.worker, "link_settings"):    # the companion loop (tests may give a stand-in)
                self.worker.on_open_failed = self.open_failed
                self.worker.on_bye = self.link_bye
                self.worker.on_game_gone = self.game_gone
                self.linkctl.link_settings_from(self.stored_settings())

    # --- the worker thread -----------------------------------------------------------------------------------------

    def start(self):
        self.thread = threading.Thread(target=self.worker.run, name="wuxian-companion", daemon=True)
        self.thread.start()
        if self.updater is None:
            self.updater = Updater(note=lambda text: self.journal.add("INFO", text))
        if self.updater.supported and self.read_catalog:
            self.update_checks = Scheduler(self.updater.check).start()
        self.content = content.ContentUpdater(content.PACKS, note=lambda text: self.journal.add("INFO", text))
        if self.read_catalog:
            self.content_checks = Scheduler(self.content.check, first=40, name="wuxian-content").start()
        if self.sync_addons_on:
            self.addon_sync = Scheduler(self.sync_addons, first=8, every=30, name="wuxian-addons").start()
        self.made_checks = Scheduler(self.settle_made, first=made.SETTLE_EVERY, every=made.SETTLE_EVERY,
                                     name="wuxian-made").start()
        self.ext_catalog.load()              # the catalog kept on disk: known at once, read again in the background
        if self.read_catalog:
            first = CATALOG_FIRST if self.ext_catalog.addons else 1        # none kept: read it at once
            self.catalog_checks = Scheduler(self.catalog.catalog_check, first=first, every=CatalogPage.CATALOG_AGE,
                                            name="wuxian-catalog").start()
        self.local.autostart()              # the local extensions that start with 无限工坊 (start "workshop")
        self.kitside.kit_manifest_used(self.kitside.kit_manifest_known())   # the rules and quiet topics of the one kept on disk

    def close(self):
        """stop the worker; whoever waits for a job hears that the daemon is going"""
        self.closed = True
        loop = self.loop
        if loop is not None:                 # the apps driven here: their tasks end (on their loop)
            try:
                loop.call_soon_threadsafe(self.drive.close)
            except RuntimeError:
                pass
        self.notes.close()                   # the wakes still held for their notes go into the journal
        self.history_pool.shutdown(wait=False, cancel_futures=True)
        for checks in (self.update_checks, self.content_checks, self.addon_sync, self.catalog_checks, self.made_checks):
            if checks is not None:
                checks.stop()
        self.worker.stop()
        if self.thread is not None:
            self.thread.join(5.0)
        for loop, fut in list(self.pending.values()):
            try:
                loop.call_soon_threadsafe(_fail, fut, ApiError(503, "stopping", "the daemon is shutting down"))
            except RuntimeError:
                pass
        self.pending.clear()
        self.local.close()                   # the local extensions get shutdown; their trees end after 5 s
        self.journal.close()

    def on_debug(self, kind, text):
        """the Companion's debug output (worker thread): journaled; a RUN result wakes the request waiting for its job;
        WuxianKit's events tell what is known of it (kitcache); the wakes of an app that local extensions add to wait
        for their notes, and its kit.app events behind them (daemon/notes.py: then wake_heard)"""
        if self.tells is not None:
            self.tells.append((kind, text))
        if kind == "EVENT" and self.notes.hold(text):
            return
        entry = self.journal.add(kind, text)
        if kind == "EVENT" and entry.get("addon") == KIT:
            self.kit_cache.heard(entry.get("topic"), entry.get("data"))
            self.kit_event(entry.get("topic"), entry.get("data"))
        if kind == "RUN" and entry["job"] is not None:
            waiter = self.pending.pop(entry["job"], None)
            if waiter is not None:
                loop, fut = waiter
                try:
                    loop.call_soon_threadsafe(_resolve, fut, parse_run(text))
                except RuntimeError:          # the loop is gone: nobody waits
                    pass

    def wake_heard(self, text):
        """(any thread) an event the notes held (an app's wake with its notes, its kit.app event): journaled, and
        heard as on_debug hears WuxianKit's events"""
        entry = self.journal.add("EVENT", text)
        if entry.get("addon") == KIT:
            self.kit_cache.heard(entry.get("topic"), entry.get("data"))
            self.kit_event(entry.get("topic"), entry.get("data"))

    def on_log(self, text):
        """the Companion's and the loop's notes (worker thread)"""
        self.journal.add("INFO", text)

    def ui_session(self):
        """the game's UI session now (the session of the latest frame), or None"""
        return getattr(getattr(self.worker, "comp", None), "current", None)

    def tracked(self, fn, *args):
        """(fn(*args), what the Companion told meanwhile); runs on the worker thread"""
        self.tells = []
        try:
            return fn(*args), self.tells
        finally:
            self.tells = None

    async def call(self, fn, *args, timeout=WORKER_TIMEOUT):
        """fn(*args) on the worker thread; its result, or its ApiError"""
        if self.closed:
            raise ApiError(503, "stopping", "the daemon is shutting down")
        fut = self.worker.request(fn, *args)
        try:
            return await asyncio.wait_for(asyncio.wrap_future(fut), timeout)
        except asyncio.TimeoutError:
            raise ApiError(504, "worker_busy", f"the companion thread did not answer within {timeout:.0f} s") from None
        except RuntimeError as e:              # companion(): the game folder is not known yet
            raise ApiError(503, "no_game_folder", str(e)) from None
        except SystemExit as e:                # core.game.game_dir() found no client folder
            raise ApiError(400, "no_game_folder", str(e)) from None

    @staticmethod
    def tell_error(tells, what):
        """the ApiError behind a None from load / watch: what the Companion said about the target"""
        texts = [t for k, t in tells if k in ("RUN", "WATCH")]
        text = texts[-1] if texts else f"{what} failed"
        if "no such file" in text:
            return ApiError(404, "not_found", text)
        if "refused" in text:
            return ApiError(403, "forbidden", text)
        return ApiError(400, "bad_target", text)

    timeout_seconds = staticmethod(timeout_seconds)

    # --- what the parts serve to the HTTP routes and the MCP tools (mcp/server.py build_server takes the service as
    # its backend; mcp/kit.py KitTools too)

    def kit_manifest_used(self, manifest):
        """(a view of WuxianKit) the manifest in force is this one. When the sources it lists are other ones than
        the last one's (an extension switched in the game; a lab module on: the state tree's source `state`), the
        reactions look again at what the game hears: an entry they left out because the game had no such source
        is asked for now, without waiting for the extension to start again or the UI to reload"""
        self.kitside.kit_manifest_used(manifest)
        before, self.kit_sources = self.kit_sources, json.dumps(catalog_of(manifest), sort_keys=True)
        if before is not None and before != self.kit_sources:
            self.soon(self.reactor.refresh())

    def mcp_report(self, body):
        return self.access.mcp_report(body)

    def install_gate(self, entry):
        return self.version_report.install_gate(entry)

    async def agent_access(self, refresh=False):
        return await self.access.agent_access(refresh)

    async def kit_apps(self, refresh=False):
        return await self.access.kit_apps(refresh)

    async def lab(self, refresh=False):
        return await self.labside.lab(refresh)

    async def lab_manifest(self, ask):
        """(the lab) the WuxianKit manifest in force as the pages' view has it, and whether the game is away; ask
        false: what is known, the game is not asked (the link stands by)"""
        view = await self.access.page_kit()
        manifest = await view.current(wait=True, ask=ask)
        return manifest, bool(getattr(view, "away", False))

    def lab_changed(self):
        """(a thread) the game's lab modules are other ones than were known: the rows of the extensions that declare
        one say so now (their lab_unmet)"""
        if self.local.lab_wanted():
            self.local.changed()

    async def extensions(self, refresh=False):
        return await self.catalog.extensions(refresh)

    async def extension(self, action, ext_id):
        return await self.catalog.extension(action, ext_id)

    async def local_call(self, cap, args=None, timeout_ms=None, caller=None):
        return await self.localext.local_call(cap, args, timeout_ms, caller)

    async def local_extensions(self):
        return await self.localext.local_extensions()

    async def local_manifest(self):
        return await self.localext.local_manifest()

    async def extension_add(self, path, replace=False, sha256=None):
        return await self.localext.extension_add(path, replace, sha256)

    async def extension_remove(self, id):
        return await self.localext.extension_remove(id)

    async def extension_load(self, id):
        return await self.localext.extension_load(id)

    async def extension_wait(self, id, seconds=120):
        return await self.localext.extension_wait(id, seconds)

    async def extension_approve(self, id, fingerprint=None):
        return await self.localext.extension_approve(id, fingerprint)

    async def extension_stop(self, id):
        return await self.localext.extension_stop(id)

    async def extension_set(self, id, enabled=None, options=None):
        return await self.localext.extension_set(id, enabled, options)

    async def extension_check(self, id):
        return await self.localext.extension_check(id)

    async def extension_logs(self, id, since=0, limit=200):
        return await self.localext.extension_logs(id, since, limit)

    async def extension_pack(self, id, to=None):
        return await self.localext.extension_pack(id, to)

    async def extension_summary(self, id=None, path=None):
        return await self.localext.extension_summary(id, path)

    async def extension_install(self, id, replace=None):
        return await self.localext.extension_install(id, replace)

    async def new_extension(self, id, title=None, folder=None, addon=None, where=None):
        return await self.localext.new_extension(id, title, folder, addon, where)

    async def reactions(self):
        return await self.localext.reactions()

    async def reaction_set(self, spec):
        return await self.localext.reaction_set(spec)

    async def reaction_clear(self, id=None, owner=None):
        return await self.localext.reaction_clear(id, owner)

    # --- the addons follow the program --------------------------------------------------------------------------------

    def addons_behind(self):
        """the program's addons whose copy in the game folder must be replaced: another version (why "version"), or a
        ## Interface that is not the client's, a game update having changed it (why "interface": the game would list them
        as out of date and not load them): [dict(name, version, why[, interface, want_interface])]; [] while the game
        folder is not known"""
        from ..installer import addons_for
        from ..installer.addons import client_interface, read_toc
        from ..installer.doctor import base_version
        addons = self.worker.addons
        if addons is None:
            return []
        want, behind = base_version(self.version), []
        interface = client_interface(Path(addons).parent.parent)[1]
        for name in addons_for(self.mode):
            toc = read_toc(Path(addons) / name / f"{name}.toc")
            have = toc.get("Version") if toc else None
            if base_version(have) != want:
                behind.append(dict(name=name, version=have, why="version"))
            elif interface and toc.get("Interface") != str(interface):
                behind.append(dict(name=name, version=have, why="interface", interface=toc.get("Interface"),
                                   want_interface=interface))
        return behind

    @staticmethod
    def _behind_text(b, version):
        if b["why"] == "interface":
            return f"{b['name']} Interface {b['interface'] or '?'} -> {b['want_interface']} (the game was updated)"
        return f"{b['name']} {b['version'] or '(missing)'} -> {version}"

    def sync_addons(self):
        """(a background thread, every 30 s) the addons in the game folder carry the program's version: another version
        there is replaced by the program's own copy while the game is not running (the game finds new files only when
        it starts, and a running game would have to be restarted to work with the program again). While it runs,
        status.addons_update says what waits; an install from 自检与修复 does it at once"""
        if self.closed:
            return
        from ..installer.doctor import base_version
        from ..installer.install import install
        behind = self.addons_behind()
        if not behind:
            self.addons_pending = None
            return
        version = base_version(self.version)
        listed = behind
        if getattr(self.worker, "win", None) is not None:
            if (self.addons_pending or {}).get("addons") != listed:
                self.journal.add("INFO", "addons: " + ", ".join(self._behind_text(b, version) for b in behind)
                                 + " once the game is closed (the program brings its addons along)")
            self.addons_pending = dict(version=version, addons=listed, waiting="game")
            return
        game_dir = str(Path(self.worker.addons).parent.parent)

        def do():
            result = install(game_dir=game_dir, clean=True, mode=self.mode)
            if result.get("restart_for_link"):
                self.worker.installed = time.time()        # a game started from now on knows the new files
            return result

        try:
            result = self.worker.request(do).result(timeout=180)
        except Exception as e:                              # no folder, a file in use: try again next time
            if (self.addons_pending or {}).get("error") != str(e):
                self.journal.add("INFO", f"addons: could not bring them to {version}: {e}")
            self.addons_pending = dict(version=version, addons=listed, waiting="error", error=str(e))
            return
        self.addons_pending = None
        self.journal.add("INFO", f"addons: {', '.join(self._behind_text(b, version) for b in behind)}: installed "
                                 f"({len(result.get('installed') or [])} files, Interface {result.get('interface') or '?'})")

    # --- kept versions (agent/history.py) --------------------------------------------------------------------------

    def addon_of(self, path):
        """the addon folder (directly in AddOns) a file or folder is in, as it is named on disk, or None"""
        return addon_folder(self.worker.addons, path)[0]

    def keep(self, addon, reason, note=""):
        """a version of the addon kept (any thread): its summary, or None when it could not be (journaled; the load
        goes on without it)"""
        addons = self.worker.addons
        if addons is None or not addon:
            return None
        try:
            v = history.save(addons, addon, reason, note)
        except history.TooBig as e:
            if addon.casefold() not in self.history_big:
                self.history_big.add(addon.casefold())
                self.journal.add("INFO", f"history: {e}")
            return None
        except (history.HistoryError, OSError) as e:
            self.journal.add("INFO", f"history: {addon} not kept: {e}")
            return None
        if v["new"]:
            self.journal.add("INFO", f"history: {addon} #{v['id']} kept ({reason}{': ' + note if note else ''})")
        return v

    async def keep_before(self, path, reason):
        """keep the addon a load / watch target is in: {addon, id, new}, or None"""
        addon = self.addon_of(path)
        if addon is None:
            return None
        v = await asyncio.to_thread(self.keep, addon, reason, "" if Path(path).is_dir() else Path(path).name)
        return dict(addon=addon, id=v["id"], new=v["new"]) if v else None

    def rel_name(self, path):
        """a file's name for findings: relative to AddOns when it is in there, else its own name"""
        try:
            return Path(path).resolve().relative_to(Path(self.worker.addons).resolve()).as_posix()
        except (TypeError, ValueError, OSError):
            return Path(path).name

    def watch_saved(self, addon, path):
        """the Companion's hook (worker thread), before a watched file that was saved is loaded again: a syntax error keeps
        it out of the game (WATCH says where; False); else its addon is kept on the history thread and it is loaded"""
        try:
            bad = lint.syntax(path, self.rel_name(path))
        except (OSError, lint.LintError):
            bad = None
        if bad:
            self.journal.add("WATCH", f"{bad['file']}:{bad['line']}: {bad['message']}"
                                      + (f" ({bad['hint']})" if bad["hint"] else "") + ": not loaded, fix it and save again")
            return False
        name = addon or self.addon_of(path)
        if name and not self.closed:
            try:
                self.history_pool.submit(self.keep, name, "save", Path(path).name)
            except RuntimeError:              # shut down meanwhile
                pass
        return True

    async def in_history(self, fn, *args):
        """a history.py operation off the event loop; its HistoryError as an ApiError"""
        try:
            return await asyncio.to_thread(fn, *args)
        except history.HistoryError as e:
            raise ApiError(e.status, e.code, str(e)) from None

    def addons_dir(self):
        addons = self.worker.addons
        if addons is None:
            raise ApiError(503, "no_game_folder", "the game folder is not known yet: start the game, or set it in 设置")
        return Path(addons)

    # --- the operations --------------------------------------------------------------------------------------------

    def game_gone(self):
        """(worker thread) the game process exited, or another one runs now: which WuxianKit the next one runs is not
        known. The apps that held the link hold it on (their extensions run on, and WuxianKit opens them again): the next
        process gets its session without waiting for a doorbell no one may see (the window covered), and kit.apps,
        read once it is up, says which run (holders_are). Openings that fail HOLD_KEPT s after give them up"""
        self.kitside.game_gone()
        self.apps.reconcile_owed = True       # its WuxianKit has none of the apps yet: at its link-up
        if not self.closed:                   # the SavedVariables of the addons removed meanwhile: they can go now
            threading.Thread(target=self.settle_made, name="wuxian-made-settle", daemon=True).start()
        self.linkctl.game_gone()

    def link_word(self):
        """(any thread) how the link to the game is now: "online" (frames come), "standby" (a call opens a session) or
        "offline" (nothing reaches the game)"""
        comp = getattr(self.worker, "comp", None)
        if comp is None:
            return "offline"
        if hasattr(comp, "link_state"):
            return comp.link_state()
        return "online" if getattr(comp, "link_up", False) else "offline"

    def fail_pending(self, text):
        """(any thread) whoever waits for a job's result hears link_down with text now"""
        for job in list(self.pending):
            waiter = self.pending.pop(job, None)
            if waiter is None:
                continue
            loop, fut = waiter
            try:
                loop.call_soon_threadsafe(_fail, fut, ApiError(409, "link_down", text))
            except RuntimeError:
                pass

    def open_failed(self, text):
        """(worker thread) the game did not answer the packet that was to open a session: the calls in it fail now, not
        at their timeout (the Companion's note has put the text in the journal already). Apps kept holding the link
        across a game process (game_gone) let go of it once that is HOLD_KEPT s ago"""
        self.fail_pending(text)
        self.linkctl.open_failed()

    def link_bye(self, why):
        """(worker thread) the player ended the session (/wb hide, "hide") or turned the link off ("off")"""
        text = ("the player turned the link off in the game (/wb off): nothing reaches the game until /wb on"
                if why == "off" else
                "the player ended the session in the game (/wb hide): the next call opens one again")
        self.journal.add("INFO", text)
        self.fail_pending(text)

    async def link_action(self, action, wait=0.0):
        """POST /api/link: "open" ("wake" too: a session now, an empty request to the game; wait: up to so many s for
        its frames) or "rest" (the session over now: WoWBridge shows its BYE and stands by)"""
        if action not in ("open", "wake", "rest"):
            raise ApiError(400, "bad_request", 'action: "open" or "rest"')
        if not isinstance(wait, (int, float)) or isinstance(wait, bool) or not 0 <= wait <= 10:
            raise ApiError(400, "bad_request", "wait: seconds, 0 to 10")

        def do():
            comp = self.worker.companion()
            if action == "rest":
                return comp.rest("ended in the app")
            if comp.standing_by():
                return comp.open("连上 in the app")
            return bool(comp.link_up)

        try:
            ok = await self.call(do)
        except ApiError as e:
            if e.code == "link_down":
                ok = False
            else:
                raise
        if ok and action != "rest":
            stop = time.monotonic() + wait
            while not self.link_is_up() and time.monotonic() < stop:
                await asyncio.sleep(0.05)
        comp = getattr(self.worker, "comp", None)
        state = comp.link_state() if comp is not None and hasattr(comp, "link_state") else \
            ("online" if self.link_is_up() else "offline")
        return dict(action=action, ok=bool(ok), state=state)

    async def status(self):
        w = self.worker
        comp = w.comp
        # blocked: why the screen is not read ("restart": an install added files the running game does not know, so it
        # has to be restarted; "missing": the running game's folder has no WoWBridge yet, installed once the game is
        # closed; "player": player mode), None while the link is read
        link = dict(state="offline", session=None, slot_next=None, pool=None, slots_left=None, hb=None,
                    capture=w.capture, ping_p50=None, last_frame=None, addon_version=None,
                    blocked=getattr(w, "blocked", None), pour=False)
        watch, reload_pending = [], False
        if comp is not None:
            s = comp.sessions.get(comp.current)
            rtts = sorted(comp.rtts[-20:])
            standby = getattr(comp, "standby", False) is True and comp.standing_by()   # not an older one loaded
            link.update(state=comp.link_state() if standby else "online" if comp.link_up else "offline",
                        standby=standby, opening=standby and comp.opening is not None,
                        in_session=standby and bool(comp.session),
                        unanswered=getattr(comp, "unanswered", 0) if standby else 0,   # openings in a row with no frames
                        full=getattr(comp, "full", False) is True,                      # no mailbox slot left
                        hidden=standby and getattr(comp, "hidden", False) is True,   # why it is offline
                        rested=dict(at=round(comp.rested[0], 3), why=comp.rested[1]) if standby and comp.rested else None)
            pool = _pool(comp)                                  # the slots of this game process (the addon's n=)
            link.update(session=comp.current, slot_next=comp.slot, pool=pool,
                        slots_left=max(0, pool - comp.slot + 1) if comp.slot is not None else None,
                        hb=s.hb if s else None,
                        ping_p50=rtts[len(rtts) // 2] if rtts else None, last_frame=comp.last_frame,
                        addon_version=s.version_text if s else None, pour=self.can_pour(),
                        slot_rate=round(comp.slot_rate(time.time(), s) * 60, 2) if comp.slot is not None else None,
                        # hours until the mailbox is used up at the last hour's pace (transport/link.py)
                        slots_hours=(round(comp.slots_hours(time.time(), s), 1)
                                     if comp.slot is not None and hasattr(comp, "slots_hours") else None))
            watch = sorted(str(p) for p in list(comp.watched))      # the worker thread may change it meanwhile
            reload_pending = comp.reload_pending()
        link["mode"] = self.linkctl.link_mode
        link["held_by"] = self.linkctl.held_by()          # auto: the apps that keep the session always, [{id, title}]
        exe, args = mcp_command()                     # what starts `wuxian mcp` here; the ui's 接入 page shows it
        return dict(daemon=dict(version=self.version, pid=os.getpid(), uptime=round(time.time() - self.started, 1),
                                mode=self.mode, extension_approval=self.extension_approval,
                                started=round(self.started, 3), url=self.url,
                                command=[exe, *args[:-1]], isolated=isolated()),
                    game=w.game_status(), link=link, watch=watch, reload_pending=reload_pending, mcp_url=self.mcp_url,
                    kit=self.kitside.kit_status(),
                    addons_dir=str(w.addons) if w.addons else None,
                    update=self.updater.status() if self.updater is not None else None,
                    content=self.content.status() if self.content is not None else None,
                    addons_update=self.addons_pending, versions=await asyncio.to_thread(self.version_report.versions))

    async def apidocs(self, q=None, kind=None, limit=20, name=None, manual=None, call=None, lang=None, systems=False,
                      system=None, offset=0):
        """the API manual (apidocs.py): name = one entry; manual = a topic ("" = the list), in English with lang "en"; q = a
        search ({query, results, counts, total, more}; call = ok / limited / protected / usable keeps those; without q, a
        kind or a call lists what they keep; offset pages); systems = the browser's rows, system = one row's entries;
        none = about"""
        def do():
            ix = apidocs.index()
            if systems:
                return dict(systems=ix.systems())
            if system:
                found = ix.system(system)
                if found is None:
                    raise ApiError(404, "not_found", f"{system}: no such namespace, function group or object")
                return found
            if name:
                entry = ix.get(name)
                if entry is None:
                    raise ApiError(404, "not_found", f"{name}: not in the API manual (api_search finds near names)")
                return entry
            if manual is not None:
                topic = ix.manual(manual or None, lang)
                if topic is None:
                    raise ApiError(404, "not_found", f"no manual topic {manual!r}")
                return topic if isinstance(topic, dict) else dict(topics=topic)
            if q or kind or call:
                return dict(query=q or "", **ix.find(q, kind or None, call or None, limit, offset))
            return ix.about()
        if kind not in (None, "", *apidocs.KINDS):
            raise ApiError(400, "bad_request", "kind: function, event or table")
        if call not in (None, "", "usable", *apidocs.CALLS):
            raise ApiError(400, "bad_request", "call: ok, limited, protected or usable")
        return await asyncio.to_thread(do)

    async def reveal(self, name):
        """opens an addon's folder in Explorer (the 插件 page's 打开文件夹): only a folder directly in AddOns"""
        addons = self.worker.addons
        if addons is None:
            raise ApiError(503, "no_game_folder", "the game folder is not known yet")
        folder = Path(addons) / str(name or "")
        if not name or folder.parent != Path(addons) or not folder.is_dir():
            raise ApiError(404, "not_found", f"no addon folder {name!r} in {addons}")
        os.startfile(folder)
        return dict(opened=True, path=str(folder))

    async def new_addon(self, name, title=None, notes="", template="basic"):
        """a new addon from a template (scaffold.py) in the game's AddOns folder"""
        addons = self.worker.addons
        if addons is None:
            raise ApiError(503, "no_game_folder", "the game folder is not known yet: start the game, or set it in 设置")
        try:
            from ..installer.addons import client_interface
            client, interface = client_interface(Path(addons).parent.parent)
            res = await asyncio.to_thread(scaffold.create, addons, name, title, notes or "", template or "basic",
                                          interface or scaffold.INTERFACE, "", client)
        except scaffold.ScaffoldError as e:
            raise ApiError(400, e.code, str(e)) from None          # bad_addon, or addon_exists
        self.journal.add("INFO", f"new addon {name} ({res['template']}) in {res['path']}")
        await asyncio.to_thread(self.keep, name, "new")
        return dict(res, hint=f"`load {name}` hot-loads it now; the game itself lists it after a full restart")

    async def probe(self, code, timeout_ms, chunk="=probe"):
        """a probes.py chunk run in the game; its JSON answer, or the ApiError that says why there is none. The answer
        comes as probes.answer_chunk sends it: its first piece with the chunk (under that chunk name: "=call" shows in the
        game's debug window, "=probe" does not), the rest as whole_text brings it"""
        key = secrets.token_hex(4)
        res = await self.run(probes.answer_chunk(code, key), timeout_ms=timeout_ms, chunk=chunk)
        return self.answer_json(await self.whole_text(res, key, True, timeout_ms, "probe"))

    async def data_probe(self, verb, payload, timeout_ms, what):
        """a data call (agent/commands.py data_call: what the agent asks of an addon's API, sent as data) answered as a
        probe is (its first piece, the rest poured); its JSON answer, or the ApiError that says why there is none"""
        job, res = await self.data(verb, payload, timeout_ms, what)
        return self.answer_json(await self.whole_text(res, str(job), False, timeout_ms, what))

    async def run_whole(self, code, timeout_ms=10000, addon=None):
        """run, with the whole of what the code returned first (as tostring makes it, up to probes.WHOLE_MOST bytes)
        brought back however long it is: {ok, job, values: [the text], ms, chunk, bytes, note, cut: None, whole: True},
        or run's error result. timeout_ms is for the run's own result; after it the rest comes as long as segments keep
        coming (whole_text)"""
        if not isinstance(code, str) or not code.strip():
            raise ApiError(400, "bad_request", "code: a non-empty string of Lua")
        key = secrets.token_hex(4)
        res = await self.run(probes.answer_chunk(code, key, whole=True), timeout_ms, addon, "=run")
        if not res["ok"]:
            return res
        text = await self.whole_text(res, key, True, timeout_ms, "run")
        return dict(res, values=[text], cut=None, whole=True)

    @staticmethod
    def answer_json(text):
        """the JSON a probe's or data call's whole answer is; ApiError probe_failed (saying where it breaks) when not"""
        try:
            return probes.parse([text])
        except ValueError as e:
            raise ApiError(400, "probe_failed", str(e)) from None

    async def whole_text(self, res, key, kept, timeout_ms, what):
        """the whole text of an answer: res is the call's own RUN result, which brings its first piece (the call itself,
        never asked for again: a call may change something); the rest, when there is more, is poured (pour(): key, and
        kept: whether a probe keeps it). There is no other way: a WoWBridge that does not pour (before 0.9.13) cannot
        bring a long answer back, an ApiError addon_outdated"""
        n, text = self.first_piece(res)
        if n == 1:
            return text
        if not self.can_pour():
            said = f"{what}: its answer is longer than one piece, which the WoWBridge in the game cannot bring back"
            hint = await self.version_report.version_hint("wowbridge")
            raise ApiError(409, "addon_outdated", compat.hinted(said, hint) if hint else said + " (it is too old)")
        return text + (await self.pour(key, kept, self.ui_session(), timeout_ms, what)).decode("utf-8", "replace")

    def can_pour(self):
        """whether the addon in the game pours the rest of a long answer (link features POUR, WoWBridge 0.9.13 on)"""
        comp = getattr(self.worker, "comp", None)
        try:
            return comp is not None and comp.pours()
        except AttributeError:
            return False

    def bridge_running(self):
        """the version of the WoWBridge the game runs, as its HELLO in the current session said it; None: none said"""
        comp = getattr(self.worker, "comp", None)
        s = (getattr(comp, "sessions", None) or {}).get(getattr(comp, "current", None))
        has = getattr(s, "version_text", None)
        return has if isinstance(has, str) and has else None

    # --- versions (compat.py): what runs, what is installed, what is needed, and the one step to take first ----------

    def link_is_up(self):
        return getattr(getattr(self.worker, "comp", None), "link_up", False)

    def on_pour(self, sid, key, i, m, data):
        """(worker thread) a segment of a pour: to the request that waits for it, if one does"""
        p = self.pours.get(key)
        if p is not None:
            try:
                p.loop.call_soon_threadsafe(p.add, sid, i, m, data)
            except RuntimeError:              # the loop is gone: nobody waits
                pass

    async def pour(self, key, kept, session, timeout_ms, what):
        """the rest of a long answer, all that follows its first piece, from a WoWBridge that pours it: one data call
        "pour" and the game sends every segment up (TYPE_POUR, transport/link.py on_pour), joined here in order; their
        bytes. The link brings a frame it lost again by itself; a segment that does not come all the same (lost whole)
        is asked for again (only) after POUR_ASK seconds with the link up and nothing new, once more after twice that.
        With the link down (minimized, a loading screen) it waits for the link, POUR_WAIT seconds at most, and goes on
        when it is back; another UI session (a reload took the answer), or POUR_QUIET seconds with the link up and no new
        segment, is an error"""
        p = self.pours[key] = Pouring(session)       # before the call: a segment may come before its RUN result
        t0 = noted = _now()
        only, due, asked, last = None, True, 0, p.last   # what to ask for next (None: all), whether now, asks since last
        try:
            while not p.complete():
                if self.ui_session() != session:
                    raise ApiError(502, "lua_error", f"the rest of this answer is no longer kept in the game (the UI "
                                                     f"reloaded: session {session} -> {self.ui_session()})")
                if not self.link_is_up():
                    if not await self.link_back(session):
                        if self.ui_session() != session:
                            continue
                        raise ApiError(409, "link_down", f"{what}: no frames came from the game for {POUR_WAIT:.0f} s "
                                                         f"with {len(p.got)} of {p.m or '?'} segments of its answer in")
                    p.last = _now()            # back: the game goes on with it, quiet counts from now
                if due:
                    due = False
                    if await self.ask_pour(p, key, kept, only, timeout_ms, what) == "link_down":
                        due = True                       # asked once the link is back
                    continue
                if p.last != last:
                    asked, last = 0, p.last              # something new came: the asks start over
                quiet = _now() - p.last
                if quiet >= POUR_QUIET:
                    raise ApiError(504, "timeout", f"{what}: no segment of its answer came for {POUR_QUIET:.0f} s "
                                                   f"with the link up ({len(p.got)} of {p.m or '?'} in)")
                if quiet >= POUR_ASK * (asked + 1):
                    asked, only, due = asked + 1, p.missing(), True
                    self.journal.add("INFO", f"{what}: " + (f"segments {short_list(only)} of its answer asked for again"
                                                            if only else "its answer asked for again")
                                     + f" ({quiet:.0f} s without a new one)")
                    continue
                if _now() - noted >= POUR_NOTE:
                    noted = _now()
                    self.journal.add("INFO", f"{what}: segment {len(p.got)} of {p.m or '?'} of its answer, "
                                             f"{p.bytes() / 1024:,.0f} KB in {noted - t0:.1f} s")
                try:
                    await asyncio.wait_for(p.came.wait(), POUR_POLL)
                except asyncio.TimeoutError:
                    pass
                p.came.clear()
        finally:
            self.pours.pop(key, None)
        data = b"".join(p.got[i] for i in range(1, p.m + 1))
        if p.size is not None and len(data) != p.size:
            raise ApiError(502, "pour_failed", f"{what}: the {p.m} segments of its answer hold {len(data)} bytes, the "
                                               f"game said {p.size}")
        self.journal.add("INFO", f"{what}: its answer poured, {p.m} segments, {len(data) / 1024:,.0f} KB in "
                                 f"{_now() - t0:.1f} s")
        return data

    async def ask_pour(self, p, key, kept, only, timeout_ms, what):
        """the data call "pour" (only: those segments alone): None once the game took it, "timeout" or "link_down" when
        that is not known (the pour goes on: its segments may come all the same), an ApiError for what the game said"""
        payload = dict(k=key, g=kept, **({} if only is None else {"only": only}))
        try:
            res = await self.data_result("pour", payload, timeout_ms, what)
        except ApiError as e:
            if e.code not in ("timeout", "link_down"):
                raise
            self.journal.add("INFO", f"{what}: the pour of its answer had no answer ({e.code}); going on")
            return e.code
        if not res.get("ok"):
            raise ApiError(502, "lua_error", f"{res.get('error')}\n{res.get('stack') or ''}".strip())
        said = re.fullmatch(r"(\d+) (\d+)", (res.get("values") or [""])[0])
        if not said:
            raise ApiError(502, "pour_failed", f"the game answered the pour with {str(res.get('values'))[:200]}")
        if p.m is not None and p.m != int(said[1]):
            raise ApiError(502, "pour_failed", f"the game said {said[1]} segments, its segments say {p.m}")
        p.m, p.size = int(said[1]), int(said[2])
        return None

    async def link_back(self, session):
        """whether the link is up in UI session `session`, waiting for it POUR_WAIT seconds at most"""
        stop = time.monotonic() + POUR_WAIT
        while True:
            if self.ui_session() != session:
                return False
            if self.link_is_up():
                return True
            if time.monotonic() >= stop:
                return False
            await asyncio.sleep(0.25)

    @staticmethod
    def first_piece(res):
        """(how many pieces the answer has, the text of its first) from the RUN result that brings it"""
        if not res.get("ok"):
            raise ApiError(502, "lua_error", f"{res.get('error')}\n{res.get('stack') or ''}".strip())
        try:
            return probes.first_piece(res.get("values"))
        except ValueError as e:
            raise ApiError(400, "probe_failed", str(e)) from None

    def data_calls(self):
        """whether the addon in the game takes data calls (CALL records: link features DATA, WoWBridge 0.9.7 on); before
        that, call / respond / addon_api go as code (probes.py chunks)"""
        comp = self.worker.comp if self.worker is not None else None
        try:
            return comp is not None and comp.data_calls()
        except AttributeError:
            return False

    async def data(self, verb, payload, timeout_ms, what):
        """a data call for WoWBridge; waits for its RUN result: (the job id, the result as run() gives it)"""
        timeout = self.timeout_seconds(timeout_ms, 10000)
        loop = asyncio.get_running_loop()
        fut = loop.create_future()

        def start():
            comp = self.worker.companion()
            self.ready(comp, what)
            job = comp.data_call(verb, payload)
            self.pending[job] = (loop, fut)       # on the worker thread, before any RUN result can come
            return job

        job = await self.call(start)
        try:
            res = await asyncio.wait_for(fut, timeout)
        except asyncio.TimeoutError:
            raise ApiError(504, "timeout", f"no answer to {what} (job {job}) within {int(timeout * 1000)} ms: "
                                           f"{await self.give_up(job)}", job=job) from None
        finally:
            self.pending.pop(job, None)           # also when the caller went away
        return job, self.run_result(res)

    async def data_result(self, verb, payload, timeout_ms, what):
        """data() without the job id"""
        return (await self.data(verb, payload, timeout_ms, what))[1]

    async def trace(self, seconds=10, events=None, max_events=200, args=6):
        """the events the game fires for `seconds` (probes.py): each kept one with its time, name and first arguments,
        and how often every one fired; events = names or globs (BAG_*), else all an addon may register, the chattiest
        counted only. Registering starts when the chunk arrives (a few seconds for an unfiltered trace)"""
        if not isinstance(seconds, (int, float)) or isinstance(seconds, bool) or not 1 <= seconds <= 120:
            raise ApiError(400, "bad_request", "seconds: 1..120")
        if not isinstance(max_events, int) or isinstance(max_events, bool) or not 1 <= max_events <= 1000:
            raise ApiError(400, "bad_request", "max_events: 1..1000")
        if not isinstance(args, int) or isinstance(args, bool) or not 0 <= args <= 12:
            raise ApiError(400, "bad_request", "args: 0..12 arguments kept per event")
        try:
            start = probes.trace_start(events, max_events, args)
        except ValueError as e:
            raise ApiError(400, "bad_request", str(e)) from None
        if self.tracing.locked():
            raise ApiError(409, "busy", "a trace is already running")
        async with self.tracing:
            try:
                begun = await self.probe(start, 30000)
                await asyncio.sleep(seconds)
                data = await self.probe(probes.trace_stop(), 60000)
            except BaseException:
                await self.end_trace()
                raise
        result = probes.trace_result(data, events)
        result.update(registered=begun.get("tracing"), unknown=begun.get("unknown") or [])
        self.journal.add("INFO", f"trace: {result['seconds']} s, {sum(c['count'] for c in result['counts'])} events of "
                                 f"{len(result['counts'])} kinds, {result['kept']} kept" + (f" ({events})" if events else ""))
        return result

    async def end_trace(self):
        """a trace that started in the game is stopped when what it was for failed or was given up (the run timed out,
        the link went, the client went away): else the game went on catching every event it registered (an unfiltered
        trace: all an addon may) until a reload. Its own failure is not the one to report"""
        try:
            await asyncio.shield(self.probe(probes.trace_stop(), 15000))
        except BaseException as e:
            self.journal.add("INFO", f"the trace could not be stopped ({type(e).__name__}): a /reload ends it")

    async def inspect(self, target=None, mouse=False, depth=1, snap=False, snap_format=None):
        """frames described (probes.py): the one a Lua expression gives, or the ones under the mouse; with snap, a
        picture of the first one's rectangle (and some margin), a PNG or (snap_format "jpeg") a JPEG"""
        if not isinstance(depth, int) or isinstance(depth, bool) or not 0 <= depth <= 3:
            raise ApiError(400, "bad_request", "depth: 0..3 levels of children")
        self.snap_format(snap_format)
        try:
            code = probes.inspect(target, bool(mouse), depth)
        except ValueError as e:
            raise ApiError(400, "bad_request", str(e)) from None
        data = await self.probe(code, 20000)
        frames = data.get("frames") or []
        result = dict(screen=data.get("screen"), frames=frames)
        rect = frames[0].get("rect") if frames and isinstance(frames[0], dict) else None
        if snap and isinstance(rect, list) and rect[2] > 0 and rect[3] > 0:      # not "<secret>": no place to picture
            sw, sh = (data.get("screen") or [rect[0] + rect[2], rect[1] + rect[3]])[:2]
            x, y = max(0, rect[0] - 12), max(0, rect[1] - 12)
            w, h = min(sw - x, rect[2] + 24), min(sh - y, rect[3] + 24)
            if w > 0 and h > 0:
                result["snap"] = await self.snap([x, y, w, h], None, snap_format)
        return result

    async def api_scan(self, part, names=None):
        """one part of what the running game has, for the API manual (wuxian api-scan; probes.api_scan): its C_
        namespaces' functions, its global functions, its Enum and Constants tables, the fields of the tables named"""
        if names is not None and not (isinstance(names, list) and len(names) <= 1000):
            raise ApiError(400, "bad_request", "names: a list of at most 1000 tables (Enum.X, Constants.X)")
        try:
            code = probes.api_scan(part, names)
        except ValueError as e:
            raise ApiError(400, "bad_request", str(e)) from None
        data = await self.probe(code, 30000)
        if not isinstance(data, dict):
            raise ApiError(400, "probe_failed", f"the game's answer was not understood: {str(data)[:80]}")
        return data

    # an addon's API (WoWBridge API.lua): the events it emits, the functions it exposes. A name is passed to the game
    # quoted (probes.lua_str), so any text without control characters will do
    ADDON_NAME = re.compile(r"^[^\x00-\x1f\x7f]{1,64}\Z")
    CALL_NAME = re.compile(r"^[A-Za-z0-9_.:\-]{1,64}\Z")

    @staticmethod
    def event_view(e):
        """an EVENT entry as `events` and `try` show it; a request (Request) also with its id, how long it waits and
        until when (t + wait), for `respond`"""
        out = dict(id=e["id"], t=e["t"], addon=e.get("addon"), topic=e.get("topic"), data=e.get("data"),
                   dropped=e.get("dropped") or 0)
        if e.get("request"):
            out.update(request=e["request"], wait=e.get("wait"),
                       expires=round(e["t"] + e["wait"], 3) if e.get("wait") else None)
        return out

    async def addon_events(self, addon=None, topic=None, since=0, limit=100, wait=0):
        """the events addons sent with WoWBridge's Emit (journal entries of kind EVENT) from id `since` on (-1: only
        the ones still to come), of that addon (a name or a glob: "MyAddon") and topic (a name or a glob, "scan.*", or a
        list of up to MAX_TOPICS of them: any one matches), at most `limit`; with `wait` seconds and none there yet, it
        waits for the first one. next = the id to ask from next time"""
        if not isinstance(since, int) or isinstance(since, bool) or since < -1:
            raise ApiError(400, "bad_request", "since: an entry id, 0 or more (the `next` of the last call), or -1 for "
                                               "the events still to come")
        if since == -1:
            since = self.journal.next_id
        if not isinstance(limit, int) or isinstance(limit, bool) or not 1 <= limit <= 1000:
            raise ApiError(400, "bad_request", "limit: 1..1000")
        if not isinstance(wait, (int, float)) or isinstance(wait, bool) or not 0 <= wait <= 300:
            raise ApiError(400, "bad_request", "wait: 0..300 seconds")
        if addon is not None and (not isinstance(addon, str) or not addon.strip()):
            raise ApiError(400, "bad_request", "addon: a name or a glob")
        topics = [topic] if isinstance(topic, str) else topic
        if topic is not None and (not isinstance(topics, list) or not 1 <= len(topics) <= MAX_TOPICS
                                  or not all(isinstance(t, str) and t.strip() for t in topics)):
            raise ApiError(400, "bad_request", f"topic: a name or a glob, or a list of 1-{MAX_TOPICS} of them")

        def matches(e):
            return (e["kind"] == "EVENT" and (not addon or fnmatch.fnmatchcase(e.get("addon") or "", addon))
                    and (not topics or any(fnmatch.fnmatchcase(e.get("topic") or "", t) for t in topics)))

        def pick():
            entries, next_id, truncated = self.journal.since(since, self.journal.events.maxlen, ["EVENT"])
            hits = [e for e in entries if matches(e)]
            if len(hits) > limit:
                hits, next_id = hits[:limit], hits[limit]["id"]
            return [self.event_view(e) for e in hits], next_id, truncated

        loop, arrived = asyncio.get_running_loop(), asyncio.Event()
        stop = self.journal.subscribe(loop, lambda e: arrived.set() if matches(e) else None)   # before the first look
        heard = self.quiet.listen(addon, topics)    # what it asks for rings in the game now (daemon/quiet.py)
        try:
            events, next_id, truncated = pick()
            if not events and wait:
                try:
                    await asyncio.wait_for(arrived.wait(), wait)
                except asyncio.TimeoutError:
                    pass
                events, next_id, truncated = pick()
        finally:
            stop()
            heard()
        comp = getattr(self.worker, "comp", None)          # the UI session: another one may run another WuxianKit
        return dict(events=events, next=next_id, truncated=truncated, session=getattr(comp, "current", None))

    async def call_exposed(self, addon, name, args=None, timeout_ms=10000, shared=None, most=None):
        """call a function an addon exposed with WoWBridge's Expose: args (JSON) go to it as a Lua table, its first
        return value comes back as `result`. A function that is not there, or that raised, is an ApiError call_failed
        with the message (and the stack). shared: an ask of WuxianKit's views (kitcache.SHARED; shared over HTTP), for
        which what the daemon knows of WuxianKit answers kit.revision and kit.manifest (daemon/kitcache.py; not when
        the ask names its own most). most: the bytes the answer (its JSON) may be, probes.WHOLE_MOST (16 MB) when not
        given, which is also the most there is (the data call's "m": the game refuses a longer one and sends none of
        it; a WoWBridge before 0.10.0 does not read it and stops at probes.MOST). timeout_ms is for the call's own
        result, which brings the answer's first piece; the rest comes for as long as it keeps coming (pour)"""
        if most is not None and (not isinstance(most, int) or isinstance(most, bool)
                                 or not 1 <= most <= probes.WHOLE_MOST):
            raise ApiError(400, "bad_request", f"most: the bytes the answer may be, 1..{probes.WHOLE_MOST} (16 MB, "
                                               f"which it also is when not given)")
        if not isinstance(addon, str) or not self.ADDON_NAME.match(addon):
            raise ApiError(400, "bad_request", "addon: the addon's folder name")
        if not isinstance(name, str) or not self.CALL_NAME.match(name):
            raise ApiError(400, "bad_request", "name: the name the addon exposed (letters, digits and _ . : -)")
        try:
            code = probes.call_chunk(addon, name, args)       # also what checks args (JSON a Lua table can hold)
        except ValueError as e:
            raise ApiError(400, "bad_request", str(e)) from None
        own = addon == KIT and name in OWN_READS and args is None and (SHARED.get() if shared is None else shared)
        if own and most is None and name in ("kit.revision", "kit.manifest"):
            return await self.kit_cache.call(name, lambda: self.call_game(addon, name, args, timeout_ms, code, own))
        return await self.call_game(addon, name, args, timeout_ms, code, own, most or probes.WHOLE_MOST)

    async def call_game(self, addon, name, args, timeout_ms, code, own=False, most=probes.WHOLE_MOST):
        """call_exposed's call in the game: as data (CALL records; "m": most, the bytes its answer may be), or as the
        chunk `code` for a WoWBridge before 0.9.7 (probes.MOST at most). own: a read of WuxianKit's views, not the
        agent's call: the game neither counts it nor lists it (q; 0.9.9). A call that fails while the game runs
        another WoWBridge than the one installed ends with the judge's step for it (version_hint: by the version of its
        HELLO; that one may know less, a smaller `most` for one), whatever the failure was"""
        t0 = time.time()
        try:
            if self.data_calls():
                req = {"a": addon, "n": name, "d": args, **({"q": True} if own else {}), "m": most}
                data = await self.data_probe("call", req, timeout_ms, "call")
            else:
                data = await self.probe(code, timeout_ms, chunk="=call")
        except ApiError as e:
            if e.code != "probe_failed":
                raise
            self.journal.add("INFO", f"call {addon}.{name}: failed: {e.message.splitlines()[0][:200]}", addon=addon)
            raise ApiError(400, "call_failed", compat.hinted(e.message, await self.version_report.version_hint("wowbridge"))) from None
        self.journal.add("INFO", f"call {addon}.{name}: ok in {time.time() - t0:.1f} s", addon=addon)
        return dict(addon=addon, name=name, ok=True, result=data.get("result") if isinstance(data, dict) else None)

    REQUEST_ID = REQUEST_ID

    async def respond(self, request, data=None, timeout_ms=10000):
        """answer an addon's request (WoWBridge's Request, an event with `request` in `events`): data (JSON) goes to
        its callback as a Lua table. A request that is no longer waiting (timed out, answered, the UI reloaded) is an
        ApiError respond_failed"""
        if not isinstance(request, str) or not self.REQUEST_ID.match(request):
            raise ApiError(400, "bad_request", "request: the id an event of `events` carries (\"5974.3\")")
        try:
            code = probes.reply_chunk(request, data)
        except ValueError as e:
            raise ApiError(400, "bad_request", str(e).replace("args:", "data:")) from None
        try:
            if self.data_calls():
                answer = await self.data_probe("reply", {"r": request, "d": data}, timeout_ms, "respond")
            else:
                answer = await self.probe(code, timeout_ms, chunk="=respond")
        except ApiError as e:
            if e.code != "probe_failed":
                raise
            self.journal.add("INFO", f"respond {request}: failed: {e.message.splitlines()[0][:200]}")
            raise ApiError(400, "respond_failed", e.message) from None
        answer = answer if isinstance(answer, dict) else {}
        addon, topic, failed = answer.get("addon"), answer.get("topic"), answer.get("callback_error")
        self.journal.add("INFO", f"respond {request} ({addon} {topic}): delivered"
                                 + (f", its callback raised: {str(failed)[:200]}" if failed else ""), addon=addon)
        return dict(request=request, ok=True, addon=addon, topic=topic, **({"callback_error": failed} if failed else {}))

    async def addon_api(self, addon=None, brief=False, shared=None):
        """what an addon exposed with WoWBridge's Expose (name and doc, in the order it did) and the topics it emitted
        (with how often); without addon, every addon that took a handle. brief: the names without the docs (WuxianKit's
        tools ask so what runs: its docs come to tens of KB; a WoWBridge before 0.9.9 sends them all the same). shared:
        an ask of WuxianKit's views (kitcache.SHARED; shared over HTTP): WuxianKit's answer is then the one this UI
        session gave already, if any"""
        if addon is not None and (not isinstance(addon, str) or not self.ADDON_NAME.match(addon)):
            raise ApiError(400, "bad_request", "addon: the addon's folder name")
        if addon == KIT and (SHARED.get() if shared is None else shared):
            return await self.kit_cache.describe(lambda: self.describe_once(addon, brief), bool(brief))
        return await self.describe_once(addon, brief)

    async def describe_once(self, addon, brief):
        """addon_api's answer from the game. The same question asked while it is on its way, in the same UI session,
        shares its answer: after a reload every agent's WuxianKit tools ask at once, and each answer goes up the game's
        link"""
        key = (getattr(getattr(self.worker, "comp", None), "current", None), addon, bool(brief))
        task = self.describing.get(key)
        if task is None:
            task = self.describing[key] = asyncio.ensure_future(self.describe(addon, brief))
            task.add_done_callback(lambda t: self.described(key, t))
        return await asyncio.shield(task)

    def described(self, key, task):
        if self.describing.get(key) is task:
            del self.describing[key]
        if not task.cancelled():
            task.exception()             # retrieved: callers that went away leave no "never retrieved" warning

    async def describe(self, addon, brief):
        if self.data_calls():
            data = await self.data_probe("describe", dict(a=addon, **({"b": True} if brief else {})), 15000, "addon_api")
        else:
            data = await self.probe(probes.describe_chunk(addon, brief), 15000)

        def tidy(a):                     # an empty Lua table comes as []: topics are an object
            return dict(a, topics=a.get("topics") or {}, exposed=a.get("exposed") or [])
        if isinstance(data, dict) and isinstance(data.get("addons"), list):
            return dict(addons=[tidy(a) for a in data["addons"] if isinstance(a, dict)])
        return tidy(data) if isinstance(data, dict) else dict(addon=addon, exposed=[], topics={})

    TRY_KINDS = ("ERR", "WARN", "BLOCKED", "OUT", "RELOAD", "EVENT", "SLOTS")

    async def try_(self, code=None, slash=None, seconds=2, addon=None, snap=False, frame=None, events=None,
                   timeout_ms=10000, snap_format=None):
        """do something in the game and collect what came of it: the action (Lua `code`, or a `slash` command line run
        through its handler) and its own result, then for `seconds` the Lua errors (with stacks), print output, warnings
        and blocked actions the game reported, the events that fired (`events`: names or globs, "all"), and a picture at
        the end (`snap`: the screen; `frame`: a Lua expression of a frame, pictured with a margin). A last run after the
        wait (the trace's stop, or a marker) is answered only after everything the game sent before it, so the window
        is complete. Everything in it counts: the player's own actions too (`addon` says whose an entry is).
        snap_format: the picture's, as snap() takes it"""
        if (code is None) == (slash is None):
            raise ApiError(400, "bad_request", "code (Lua) or slash (a command line such as \"/myaddon show\"), one of them")
        if code is not None and (not isinstance(code, str) or not code.strip()):
            raise ApiError(400, "bad_request", "code: a non-empty string of Lua")
        if not isinstance(seconds, (int, float)) or isinstance(seconds, bool) or not 0 <= seconds <= 30:
            raise ApiError(400, "bad_request", "seconds: 0..30, how long to collect after the action")
        if events is not None and (not isinstance(events, str) or not events.strip()):
            raise ApiError(400, "bad_request", 'events: names or globs ("BAG_*, LOOT_OPENED"), or "all"')
        if frame is not None and (not isinstance(frame, str) or not frame.strip()):
            raise ApiError(400, "bad_request", "frame: a Lua expression that gives a frame")
        self.snap_format(snap_format)
        try:
            lua = probes.slash_call(slash) if slash is not None else code
            start = probes.trace_start(None if events.strip().lower() == "all" else events) if events else None
        except ValueError as e:
            raise ApiError(400, "bad_request", str(e)) from None
        first = self.journal.next_id
        t0 = time.time()
        traced, complete = None, True
        if start is not None:
            if self.tracing.locked():
                raise ApiError(409, "busy", "a trace is already running")
            async with self.tracing:
                try:
                    begun = await self.probe(start, 30000)
                    t0 = time.time()
                    action = await self.run(lua, timeout_ms, addon, hold=seconds + TRY_HOLD)
                    await asyncio.sleep(seconds)
                    data = await self.probe(probes.trace_stop(), 60000)   # also the end marker
                except BaseException:
                    await self.end_trace()
                    raise
            traced = probes.trace_result(data, events)
            traced.update(registered=begun.get("tracing"), unknown=begun.get("unknown") or [])
            complete = await self.caught_up()
        else:
            action = await self.run(lua, timeout_ms, addon, hold=seconds + TRY_HOLD)
            await asyncio.sleep(seconds)
            try:
                await self.run("return true", 15000, chunk="=probe")       # the end marker
                complete = await self.caught_up()
            except ApiError:
                complete = False
        entries, _, _ = self.journal.since(first, 1000, list(self.TRY_KINDS))
        out = dict(action=action, seconds=seconds, errors=[], blocked=[], warnings=[], prints=[], emitted=[], notes=[],
                   complete=complete)
        if not action.get("ok"):
            out["errors"].append(dict(t=0.0, message=action.get("error") or "", stack=action.get("stack") or "",
                                      addon=addon, source="action"))
        for e in entries:
            t = round(max(0.0, e["t"] - t0), 2)
            text = e["text"]
            if e["kind"] == "ERR":
                message, _, stack = text.partition("\n")
                out["errors"].append(dict(t=t, message=message, stack=stack, addon=e.get("addon")))
            elif e["kind"] == "BLOCKED":
                out["blocked"].append(dict(t=t, message=text, addon=e.get("addon")))
            elif e["kind"] == "WARN":
                out["warnings"].append(dict(t=t, message=text, addon=e.get("addon")))
            elif e["kind"] == "OUT":
                out["prints"] += [dict(t=t, text=line) for line in text.split("\n")]
            elif e["kind"] == "EVENT":
                seen = self.event_view(e)
                out["emitted"].append(dict(t=t, addon=seen["addon"], topic=seen["topic"], data=seen["data"],
                                           **({"request": seen["request"]} if seen.get("request") else {})))
            else:
                out["notes"].append(dict(t=t, kind=e["kind"], text=text))
        if traced is not None:
            out["events"] = traced
        if frame:
            try:
                seen = await self.inspect(frame, False, 0, True, snap_format)
                out["frame"] = (seen.get("frames") or [None])[0]
                if seen.get("snap"):
                    out["snap"] = seen["snap"]
            except ApiError as e:
                out["notes"].append(dict(t=None, kind="SNAP", text=f"frame {frame}: {e.message}"))
        elif snap:
            try:
                out["snap"] = await self.snap(None, 1280, snap_format)
            except ApiError as e:
                out["notes"].append(dict(t=None, kind="SNAP", text=e.message))
        out["ok"] = bool(action.get("ok")) and not out["errors"] and not out["blocked"]
        out["summary"] = self.try_summary(out, addon)
        self.journal.add("INFO", f"try: {out['summary']}")
        return out

    @staticmethod
    def try_summary(out, addon=None):
        """one line on what came of a try: the action, then the errors, blocked actions and prints of the window"""
        action = out["action"]
        if action.get("ok"):
            values = action.get("values") or []
            head = "the action ran" + (f" (returned {', '.join(map(str, values))[:120]})" if values else "")
        else:
            head = f"the action failed: {(action.get('error') or '').splitlines()[0][:160]}"
        later = [e for e in out["errors"] if e.get("source") != "action"]
        parts = []
        if later:
            mine = [e for e in later if not addon or e.get("addon") in (None, addon)]
            first = (mine or later)[0]["message"][:160]
            parts.append(f"{len(later)} error{'s' if len(later) > 1 else ''} ({first})"
                         + (f", {len(later) - len(mine)} of them from other addons" if addon and len(mine) < len(later) else ""))
        if out["blocked"]:
            parts.append(f"{len(out['blocked'])} blocked ({out['blocked'][0]['message'][:120]})")
        if out["warnings"]:
            parts.append(f"{len(out['warnings'])} warning{'s' if len(out['warnings']) > 1 else ''}")
        parts.append(f"{len(out['prints'])} print line{'s' if len(out['prints']) != 1 else ''}" if out["prints"] else "no prints")
        if out.get("emitted"):
            topics = sorted({e["topic"] or "?" for e in out["emitted"]})
            parts.append(f"{len(out['emitted'])} event{'s' if len(out['emitted']) > 1 else ''} emitted ({', '.join(topics)[:120]})")
        if not later and not out["blocked"]:
            parts.insert(0, "no errors")
        tail = "" if out["complete"] else " (not all of the game's output came in time: some may be missing, see logs)"
        return f"{head}; then in {out['seconds']:g} s: " + ", ".join(parts) + tail

    async def agents(self, action=None, host=None, server=None):
        """the coding agents and an MCP server (agents.py; server: "wuxian", this program, the default, or "wuxianwow",
        无限图鉴): no action = every agent's state; "connect" registers it with one (and checks that the agent can use
        it), "disconnect" removes it, "verify" checks again"""
        server = server or agents.NAME
        if server not in agents.SERVERS:
            raise ApiError(400, "bad_request", f"server: one of {', '.join(agents.SERVERS)}")
        if action in (None, "", "status"):
            return await asyncio.to_thread(agents.status, server=server)
        actions = {"connect": agents.connect, "disconnect": agents.disconnect, "verify": agents.verify}
        if action not in actions:
            raise ApiError(400, "bad_request", 'action: "connect", "disconnect" or "verify"')
        if host not in agents.HOSTS:
            raise ApiError(400, "bad_request", f"host: one of {', '.join(agents.HOSTS)}")
        what = host if server == agents.NAME else f"{host} {server}"
        try:
            result = await asyncio.to_thread(actions[action], host, server=server)
        except agents.AgentError as e:
            self.journal.add("INFO", f"agents: {action} {what} failed: {e}")
            raise ApiError(409, "agent_failed", str(e)) from None
        check = result.get("verify")
        self.journal.add("INFO", f"agents: {action} {what} -> {result['state']}" + (f" ({check['text']})" if check else ""))
        return result

    # --- the extension catalog (extensions.py): the 扩展 page --------------------------------------------------------

    CATALOG_AGE = 600                         # seconds a catalog read stands before the page's next look reads it again
                                              # (and between two of the daemon's own reads: catalog_check)

    # --- Agent 接入 (the 扩展 page): WuxianKit's tools as agents get them, and the MCP servers that serve agents ----------

    MCP_GONE = 75                             # seconds without a report before a stdio server counts as gone (it reports every 20)

    # --- local extensions (local/host.py) and reactions (local/reactions.py) -----------------------------------------

    def soon(self, coro):
        """(any thread) a coroutine on the server's loop; dropped when there is none (a Service without a server)"""
        loop = self.loop
        if loop is None or self.closed:
            coro.close()
            return None
        try:
            return asyncio.run_coroutine_threadsafe(coro, loop)
        except RuntimeError:                  # the loop has closed: the daemon stops
            coro.close()
            return None

    def later(self, fn, *args):
        """(any thread) fn(*args) on the server's loop, in the order asked; dropped when there is none"""
        loop = self.loop
        if loop is None or self.closed:
            return
        try:
            loop.call_soon_threadsafe(fn, *args)
        except RuntimeError:                  # the loop has closed: the daemon stops
            pass

    def link_came_up(self, sid):
        """(worker thread) the game can be told things again and no kit.ready says so: this program started while
        the game ran on, the game was covered, minimized or behind a loading screen, or a session opened from
        standby. The local extensions' apps are reconciled when a round is owed, else the drive hears the link is up
        (LocalApps.came_up); the reactions' temporary app is made what was asked of it meanwhile; the extensions'
        processes are told link (Host.link_up: a mirror of theirs that gave up asking asks again). After a login or
        a reload this comes first and kit.ready does it again"""
        self.apps.came_up(sid)
        self.local.link_up(sid)
        self.soon(self.localext.reactions_hear_again(owed=True))
        self.soon(self.labside.look())        # the lab's modules, when an extension declares one and none are known

    def kit_event(self, topic, data):
        """(any thread) WuxianKit's events for the local side: kit.ready (a login or a reload: it says its version;
        the extensions' apps are reconciled, the reactions' temporary apps opened again), app.reactions (and
        app.reactions_2, ...: what those apps heard: each item to the reactions, and to the local extensions that hear
        it), kit.app (an app started: the reactions its manifest declares are set, it holds the link when it wants it
        live, its activity goes to the reactions; stopped: the reactions it owns go, it lets go of the link; a
        reactions' own app that expired is opened again), kit.option (an app's activity changed: to the reactions),
        kit.local.option (the player changed a local extension's option in the /wk window: local_option). The wakes of
        the apps (app.<id>) and kit.app also go to the drive: those of an app a local extension's program drives are
        its to feed; kit.changed too (an app WuxianKit refused to open is tried again)"""
        apps = self.apps
        if isinstance(topic, str) and (topic in ("kit.app", "kit.changed") or topic.startswith("app.")) \
                and isinstance(data, dict):
            self.later(self.drive.heard, topic, data)
        if topic in ("kit.ready", "kit.changed"):    # the lab's modules may be other ones (daemon/lab.py)
            self.labside.heard(topic)
            self.soon(self.labside.look())
        if topic == "kit.ready":
            self.kitside.ready(data)
            self.localext.reactions_open.clear()
            self.soon(apps.reconcile_local_apps(ready=True))
            self.soon(self.localext.reactions_hear_again())
        elif isinstance(topic, str) and topic.startswith("app.") and topic[4:] in REACTIONS_APPS \
                and isinstance(data, dict) and isinstance(data.get("items"), list):
            for item in data["items"]:
                if isinstance(item, dict):
                    self.soon(self.reactor.item(item))
        elif topic == "kit.app" and isinstance(data, dict) and isinstance(data.get("app"), str) \
                and isinstance(data.get("on"), bool):
            self.later(apps.app_seen_on, data["app"], data["on"])
            if data["app"] not in REACTIONS_APPS:
                self.soon(apps.app_runs(data["app"], data["on"], link=data.get("link"), pace=data.get("pace")))
            elif not data["on"]:
                self.localext.reactions_open.pop(data["app"], None)
                if data.get("why") == "expired":  # its 12 hours are over: what is heard is heard on (a slot a time)
                    self.soon(self.localext.reactions_hear_again())
        elif topic == "kit.option" and isinstance(data, dict) and isinstance(data.get("app"), str) \
                and data.get("name") == "activity":
            self.soon(apps.app_paced(data["app"], data.get("value")))
        elif topic == "kit.local.option" and isinstance(data, dict):
            self.soon(apps.local_option(data))
        elif topic == "kit.dropped" and isinstance(data, dict) and isinstance(data.get("topics"), dict) \
                and any(isinstance(t, str) and t.startswith("kit.app") for t in data["topics"]):
            apps.reconcile_owed = True        # an app's start or stop not heard: kit.apps now, or at the next link-up
            if self.link_is_up():
                self.soon(apps.reconcile_local_apps())

    def local_changed(self, revision):
        """(any thread) the local extensions changed: local.changed in the journal; the reactions look again at which
        of their sources are the game's, WuxianKit's window is told their list when it is another, and the drive
        which apps their programs drive now"""
        self.journal.add("EVENT", json.dumps({"a": LOCAL, "t": "local.changed", "d": {"revision": revision}}))
        self.version_report.versions_local = None   # status's versions read their manifests again
        self.soon(self.reactor.refresh())
        self.apps.roster_again()
        self.soon(self.apps.drive_sync())     # a process started or stopped: the apps it drives

    def game_addons_known(self):
        """(the local host's addons_dir) the game's AddOns folder, or None while the game folder is not known. Never
        an error, unlike addons_dir()"""
        return getattr(self.worker, "addons", None) or None

    def client_interface_known(self):
        """(the local host's interface) the client's Interface number for the .toc files of an extension's game
        addons, as extension_install gives the catalog's; None when it cannot be read"""
        addons = self.game_addons_known()
        if addons is None:
            return None
        from ..installer.addons import client_interface
        try:
            return client_interface(Path(addons).parent.parent)[1]
        except Exception:
            return None

    async def history(self, addon=None, vid=None, against="now"):
        """kept versions (agent/history.py): no addon = the addons that have some; an addon = its versions, newest
        first, and how its files now compare with the latest one; an addon and a version = what changed from that
        version to the files now (against "now"), from the version before it ("prev"), or to another version"""
        if not addon:
            return dict(addons=await self.in_history(history.summary, True))
        if vid in (None, ""):
            return await self.in_history(history.versions, self.worker.addons, addon)
        if against in (None, "", "now"):
            return await self.in_history(history.diff, self.addons_dir(), addon, vid, "now")
        return await self.in_history(history.diff, self.worker.addons, addon, vid, against)

    def precheck(self, path, files):
        """the findings for a load (worker of asyncio.to_thread): the report of the target (file or addon), without the
        notes; the files that could not be checked (outside an addon folder) only for their syntax"""
        try:
            report = lint.check(path, self.worker.addons)
        except (lint.LintError, OSError) as e:
            return dict(errors=[], warnings=[], unresolved=[], note=str(e))
        self.settle_seen(report)
        return dict(errors=report["errors"], warnings=report["warnings"], unresolved=sorted(report["unresolved"]))

    def seen_build(self):
        """the client build the game's answers are kept under (seen.py): the running game's, else the newest known"""
        try:
            build = (self.worker.game_status() or {}).get("build")
        except Exception:                          # a stand-in worker without one (tests)
            build = None
        return seen.current(build)

    def settle_seen(self, report):
        """(any thread) the names of a check's report the game answered before, settled from what is kept"""
        names = lint.live_names(report)
        if names:
            try:
                lint.apply_seen(report, seen.many(self.seen_build(), names))
            except (OSError, ValueError):
                pass
        return report

    async def check(self, target, live=True):
        """the whole check of a file or an addon (agent/lint.py): syntax with Lua 5.1, globals and APIs against this
        client, the .toc and the XML; with live and the link online, the names the manual does not settle are asked of
        the running game (nil there: an error)"""
        if not isinstance(target, str) or not target.strip():
            raise ApiError(400, "bad_request", "target: a file, an addon folder or an addon name")
        addons = self.addons_dir()
        path = resolve_target(addons, target)
        if path is None:
            raise ApiError(404, "not_found", f"check {target}: no such file or addon folder")
        try:
            report = await asyncio.to_thread(lint.check, path, addons)
        except lint.LintError as e:
            raise ApiError(400, "bad_target", str(e)) from None
        await asyncio.to_thread(self.settle_seen, report)
        names = lint.live_names(report)
        if live and names:
            comp = self.worker.comp
            if not self.takes_requests(comp):
                if set(names) - set(report["unconfirmed"]):   # the Usage strings' names alone: nothing to say offline
                    report["live"] = dict(error="the game is not online: the unresolved names were not asked")
            else:
                try:
                    types = await self.probe(lint.live_chunk(names, probes.LUA_JSON, probes.lua_str), 15000)
                except ApiError as e:
                    report["live"] = dict(error=e.message)
                else:
                    if isinstance(types, dict):
                        lint.apply_live(report, types)
                        await asyncio.to_thread(self.keep_seen, types)
                    else:
                        report["live"] = dict(error=f"the game's answer was not understood: {str(types)[:80]}")
        self.journal.add("INFO", f"check {report['addon'] or target}: {len(report['errors'])} errors, "
                                 f"{len(report['warnings'])} warnings" + (" (asked the game)" if report.get("live", {}).get("checked") else ""))
        return report

    def keep_seen(self, types, members=None, more=None, valid=None):
        """(worker of asyncio.to_thread) the game's answers kept for the running game's build (seen.py); {} when they
        could not be"""
        try:
            return seen.record(self.seen_build(), types, members, more, valid)
        except (OSError, ValueError) as e:
            self.journal.add("INFO", f"the game's answers were not kept: {e}")
            return {}

    VERIFY_NAME = re.compile(r"^[A-Za-z_]\w*(?:[.:][A-Za-z_]\w*)*\Z")
    VERIFY_MAX, VERIFY_MEMBERS, VERIFY_BYTES = 100, 200, 160 * 1024

    async def verify(self, names, members=False):
        """the type of each global or dotted name in the running game (Foo, Foo.bar, Foo:bar; read from _G and the
        tables' metatables' __index tables, nothing called but C_EventUtils.IsEventValid for a name in capitals and
        underscores: {type: "event", valid}) and, with members, a table's member names (VERIFY_MEMBERS
        each, VERIFY_BYTES of names in all); the answers are kept (seen.py). {client, build, answers: {name: {type,
        members?, more?}}}"""
        if not (isinstance(names, list) and 1 <= len(names) <= self.VERIFY_MAX
                and all(isinstance(n, str) and len(n) <= 128 and self.VERIFY_NAME.match(n) for n in names)):
            raise ApiError(400, "bad_request", f"names: a list of 1 to {self.VERIFY_MAX} global or dotted names "
                                               f"(Foo, Foo.bar, Foo:bar)")
        names = list(dict.fromkeys(names))
        code = probes.verify(names, bool(members), self.VERIFY_MEMBERS, self.VERIFY_BYTES)
        data = await self.probe(code, 20000)
        if not isinstance(data, dict):
            raise ApiError(400, "probe_failed", f"the game's answer was not understood: {str(data)[:80]}")
        answers, types, lists, more, valid = {}, {}, {}, {}, {}
        for name in names:
            got = data.get(name) if isinstance(data.get(name), dict) else {}
            kind = got.get("type")
            if kind not in seen.TYPES:                     # not answered: nothing to keep
                answers[name] = dict(type=None, error="no answer for it")
                continue
            types[name] = kind
            answers[name] = dict(type=kind)
            if kind == "event":                            # C_EventUtils.IsEventValid's answer
                answers[name]["valid"] = valid[name] = got.get("valid") is True
            if members and kind == "table":
                listed = got.get("members") if isinstance(got.get("members"), list) else []
                answers[name]["members"] = lists[name] = sorted(str(m) for m in listed)
                left = got["count"] - len(listed) if isinstance(got.get("count"), int) else 0
                if left > 0:
                    answers[name]["more"] = more[name] = left
        await asyncio.to_thread(self.keep_seen, types, lists, more, valid)
        try:
            client = (self.worker.game_status() or {}).get("version")
        except Exception:                                  # a stand-in worker without one (tests)
            client = None
        return dict(client=client, build=self.seen_build(), answers=answers)

    async def checkpoint(self, addon, note=""):
        """a version of the addon's files kept now (the latest one, new false, when nothing changed since)"""
        if note is not None and not isinstance(note, str):
            raise ApiError(400, "bad_request", "note: a string")
        v = await self.in_history(history.save, self.addons_dir(), addon, "manual", note or "")
        if v["new"]:
            self.journal.add("INFO", f"history: {addon} #{v['id']} kept (manual{': ' + note if note else ''})")
        return v

    async def restore(self, addon, vid):
        """the addon's files back as a kept version had them; the files before are kept first (saved)"""
        if vid in (None, ""):
            raise ApiError(400, "bad_request", "id: the number of the version to go back to")
        res = await self.in_history(history.restore, self.addons_dir(), addon, vid)
        self.journal.add("INFO", f"history: {addon} restored to #{res['restored']}: {len(res['written'])} files written, "
                                 f"{len(res['removed'])} removed" + (f"; the files before are #{res['saved']}" if res["saved"] else ""))
        folder = (self.addons_dir() / addon).resolve()
        comp = self.worker.comp
        res["watched"] = comp is not None and any(folder in Path(p).resolve().parents for p in list(comp.watched))
        then = ("the addon is watched, so the files written are loaded into the game again now" if res["watched"] else
                f"`load {addon}` runs them in the game now (frames it made stay), `reload` gives a clean start")
        res["hint"] = (f"the files are as #{res['restored']} had them; {then}"
                       + (f"; restore #{res['saved']} undoes this" if res["saved"] else ""))
        return res

    async def forget(self, addon):
        """every kept version of the addon removed (the App's 清空历史)"""
        res = await self.in_history(history.forget, addon)
        self.journal.add("INFO", f"history: the kept versions of {addon} removed")
        return res

    async def update(self, action=None):
        """the program's updates (updater.py): no action = the state; "check" asks the feed; "download" starts the
        download and answers at once (the state follows in /api/status); "apply" is the server's (it has to stop the
        daemon afterwards)"""
        u = self.updater
        if u is None:
            raise ApiError(503, "starting", "the daemon is still starting")
        if action in (None, "", "status"):
            return u.status()
        if action == "check":
            return await asyncio.to_thread(u.check)
        if action == "download":
            if u.status()["state"] != "available":
                raise ApiError(409, "nothing_to_download", "no update found to download: check first")
            threading.Thread(target=u.download, name="wuxian-update-download", daemon=True).start()
            await asyncio.sleep(0.05)
            return u.status()
        raise ApiError(400, "bad_request", 'action: "check", "download" or "apply"')

    @staticmethod
    def run_result(res):
        if res["ok"]:
            return dict(ok=True, job=res["job"], values=res["values"], ms=res["ms"], chunk=res["chunk"], bytes=res["bytes"],
                        note=res["note"], cut=res["cut"])
        return dict(ok=False, job=res["job"], error=res["error"], stack=res["stack"], chunk=res["chunk"])

    async def run(self, code, timeout_ms=10000, addon=None, chunk="=run", hold=0):
        """Lua for the addon to run; waits for the RUN result of that job. chunk: its chunk name, "=run" for the agent's
        and the user's code, "=probe" for this daemon's own (probes, the try's end marker: WoWBridge leaves those out of
        its debug window). hold: seconds the daemon listens after it (try): the addon keeps the session that long"""
        if not isinstance(code, str) or not code.strip():
            raise ApiError(400, "bad_request", "code: a non-empty string of Lua")
        if addon is not None and not isinstance(addon, str):
            raise ApiError(400, "bad_request", "addon: the name of the addon whose namespace the code gets, or null")
        try:
            data = code.encode("utf-8")
        except UnicodeEncodeError:
            raise ApiError(400, "bad_request", "code: not valid text (a lone surrogate)") from None
        timeout = self.timeout_seconds(timeout_ms, 10000)
        loop = asyncio.get_running_loop()
        fut = loop.create_future()

        def start():
            comp = self.worker.companion()
            self.ready(comp, {"=run": "run", "=call": "call", "=respond": "respond"}.get(chunk, "a request to the game"))
            if hold and hasattr(comp, "hold"):
                comp.hold(hold)                   # in the code's packet: prints and errors do not ring
            job = comp.code(data, chunk, addon or "-")
            self.pending[job] = (loop, fut)       # on the worker thread, before any RUN result can come
            return job

        job = await self.call(start)
        try:
            res = await asyncio.wait_for(fut, timeout)
        except asyncio.TimeoutError:
            raise ApiError(504, "timeout", f"no result for job {job} within {int(timeout * 1000)} ms: "
                                           f"{await self.give_up(job)}", job=job) from None
        finally:
            self.pending.pop(job, None)           # also when the caller went away
        return self.run_result(res)

    @staticmethod
    def takes_requests(comp, default=False):
        """whether a request reaches the game now (Companion.takes_requests); a stand-in without it (tests): its link_up,
        or `default`"""
        if comp is None:
            return False
        takes = getattr(comp, "takes_requests", None)
        return takes() if takes is not None else getattr(comp, "link_up", default)

    def ready(self, comp, what):
        """(worker thread) the link takes `what` now, or an ApiError says why not: the mailbox of this game process is
        full, or no frames come (the game is not running, is minimized, at the character screen, on a loading screen).
        A link that stands by (WoWBridge 0.9.14 on) takes it: the records open a session by themselves, and when no
        frames come within link.OPEN_WAIT s the call fails with link_down then (open_failed)"""
        if getattr(comp, "full", False):
            raise ApiError(409, "mailbox_full", f"{what}: the mailbox of this game process is full (all "
                                                f"{_pool(comp)} slots used), nothing reaches the game until it is fully restarted (a /reload "
                                                f"does not help)")
        if not self.takes_requests(comp, getattr(comp, "link_up", True)):
            if getattr(comp, "hidden", False) is True:
                raise ApiError(409, "link_down", f"{what}: the game window is minimized: nothing reaches it until the "
                                                 f"player brings it back")
            raise ApiError(409, "link_down", f"{what}: no frames come from the game (not running, minimized, at the "
                                             f"character screen or on a loading screen); try again once `status` says "
                                             f"the link is online")

    async def give_up(self, job):
        """a job nobody waits for any more: its parts still in the outbox are taken out; what that means, in words"""
        try:
            gone, sent = await self.call(lambda: self.worker.companion().withdraw(job))
        except ApiError:
            return "is the game running with WoWBridge online?"
        if sent:
            return "it went to the game and may still run there (see logs)"
        return "it never reached the game and will not run" + (" (taken back)" if gone else "") + \
            "; is the game running with WoWBridge online?"

    def session_started(self, sid, last_job):
        """(worker thread) a new UI session's HELLO: the jobs up to the newest one it says ran (last_job) ran in the
        session before, whose results went with it; whoever waits for one hears so now rather than at its timeout. The
        new session may run another WuxianKit, or none: the views of it ask again"""
        self.kit_cache.forget()
        self.access.kit_changed()
        self.apps.reconcile_owed = True       # the local apps: at its link-up (and its kit.ready)
        if not last_job:
            return
        for job in [j for j in list(self.pending) if j <= last_job]:      # a copy: the asyncio side pops too
            waiter = self.pending.pop(job, None)
            if waiter is None:
                continue
            loop, fut = waiter
            res = dict(ok=False, job=job, chunk=None, stack="",
                       error=f"it ran in the game, but the UI reloaded (now session {sid}) before its result came back")
            try:
                loop.call_soon_threadsafe(_resolve, fut, res)
            except RuntimeError:
                pass

    async def caught_up(self, wait=6.0):
        """after a try's end marker came back: whether every message the game sent before it is in, waiting up to `wait`
        seconds (the marker, a RUN result, goes up before the game's other output; a lost frame comes again later)"""
        def mark():
            comp = self.worker.comp
            return comp.mark() if comp is not None and hasattr(comp, "mark") else None

        def covered(sid, msg):
            comp = self.worker.comp
            return comp is None or comp.covered(sid, msg)

        if self.worker is None:
            return True
        at = await self.call(mark)
        if at is None:
            return True
        deadline = time.time() + wait
        while not await self.call(covered, *at):
            if time.time() >= deadline:
                return False
            await asyncio.sleep(0.1)
        return True

    @staticmethod
    def load_files(addons, target, mode):
        """what a load sends (worker of asyncio.to_thread: reading the .toc and listing the folder is disk work):
        (the target's path, its Lua files in .toc order, the addon or None for a file, their bytes); ApiError when the
        target cannot be loaded"""
        path = resolve_target(addons, target)
        if path is None:
            raise ApiError(404, "not_found", f"load {target}: no such file or addon folder")
        if is_own(addons, path):
            raise ApiError(403, "forbidden", f"load {target}: refused, WoWBridge's own files would start a second link "
                                             f"(edit them, wuxian install, then reload)")
        if mode == "addon" and path.is_file():
            raise ApiError(400, "bad_request", f"load {target}: a file, not an addon folder")
        if mode == "file" and path.is_dir():
            raise ApiError(400, "bad_request", f"load {target}: a folder, not a file")
        if path.is_file():
            files, addon = [path], None
        else:
            toc = lint.find_toc(path)
            if toc is None:
                raise ApiError(400, "no_toc", f"load {target}: no .toc in that folder")
            files, addon = toc_files(toc)[0], addon_folder(addons, path)[0] or path.name
        return path, files, addon, sum(f.stat().st_size for f in files if f.is_file())

    async def load(self, target, mode=None, reset=True, timeout_ms=30000, check=True):
        """a file, or an addon's Lua files in .toc order, for the addon to run; waits for every job's result. check: the
        files are checked first (agent/lint.py): a syntax error in any of them sends none (422 check_failed), the other
        findings come with the answer (`check`)"""
        if not isinstance(target, str) or not target.strip():
            raise ApiError(400, "bad_request", "target: a file, an addon folder or an addon name")
        if mode not in (None, "file", "addon"):
            raise ApiError(400, "bad_request", 'mode: "file" or "addon"')
        timeout = self.timeout_seconds(timeout_ms, 30000)
        w = self.worker
        if w.comp is None:
            raise ApiError(503, "no_game_folder", "the game folder is not known yet (no game window, no default folder)")
        path, files, addon, size = await asyncio.to_thread(self.load_files, Path(w.addons), target, mode)
        names = [str(f) for f in files]
        # about 3.7 KB of Lua go into the game a second: a big addon gets the time it takes, whatever timeout_ms says
        timeout = min(max(timeout, 5 + size / 2500), MAX_TIMEOUT_MS / 1000)
        found = None
        if check:
            found = await asyncio.to_thread(self.precheck, path, files)
            if found["errors"] and any(f["code"] == "syntax" for f in found["errors"]):
                first = next(f for f in found["errors"] if f["code"] == "syntax")
                raise ApiError(422, "check_failed", f"load {target}: not sent, {first['file']}:{first['line']}: "
                                                    f"{first['message']}" + (f" ({first['hint']})" if first["hint"] else ""),
                               check=found)
        kept = await self.keep_before(path, "load")
        loop = asyncio.get_running_loop()
        futs = [loop.create_future() for _ in files]

        def start():
            comp = w.companion()
            self.ready(comp, f"load {target}")
            jobs = call_load(comp, target, reset)
            if jobs is None:
                return None
            while len(futs) < len(jobs):           # the Companion found more files than we did: wait for those too
                futs.append(loop.create_future())
            for job, fut in zip(jobs, futs):
                if job is None:                    # the file could not be read: the Companion told why
                    loop.call_soon_threadsafe(_resolve, fut, dict(ok=False, job=None, chunk=None, ms=None,
                                                                  error="the file could not be read", stack=""))
                else:
                    self.pending[job] = (loop, fut)
            return jobs

        jobs, tells = await self.call(self.tracked, start)
        if jobs is None:
            raise self.tell_error(tells, f"load {target}")
        deadline = loop.time() + timeout
        results, done = [], 0
        try:
            for i, (job, fut) in enumerate(zip(jobs, futs)):
                name = names[i] if i < len(names) else None
                try:
                    res = await asyncio.wait_for(fut, max(0.0, deadline - loop.time()))
                except asyncio.TimeoutError:
                    results.append(dict(file=name, job=job, ok=False, error=f"timeout: {await self.give_up(job)}",
                                        stack=None, ms=None))
                    continue
                done += 1
                results.append(dict(file=name or chunk_file(res.get("chunk") or ""), job=job, ok=res["ok"],
                                    error=res.get("error"), stack=res.get("stack"), ms=res.get("ms"),
                                    values=res.get("values"), **({"note": res["note"]} if res.get("note") else {})))
        finally:
            for job in jobs:                   # also when the caller went away
                self.pending.pop(job, None)
        body = dict(files=results, addon=addon, ok=all(r["ok"] for r in results), reset=reset, kept=kept, check=found)
        later = await asyncio.to_thread(self.toc_after_start, Path(w.addons), addon)
        if later:
            body["restart"] = (f"{later} changed after the game started: the game reads a .toc only when it starts "
                               f"(its Interface, files, SavedVariables): what the .toc changes takes a full restart of "
                               f"the game (a UI reload is not enough); this hot load works meanwhile")
        if results and not done:
            raise ApiError(504, "timeout", f"no result for {len(results)} file(s) within {int(timeout * 1000)} ms: is the "
                                           f"game running with WoWBridge online?", files=results, addon=addon)
        return body

    def toc_after_start(self, addons, addon):
        """(worker thread) the name of the addon's .toc when it was written after the running game started, else None"""
        try:
            started = float((self.worker.game_status() or {}).get("start") or 0)
            folder = addons / str(addon or "")
            if not started or not addon or not folder.is_dir():
                return None
            for toc in folder.glob("*.toc"):
                stem, name = toc.stem.lower(), str(addon).lower()
                if (stem == name or stem.startswith(name + "_")) and toc.stat().st_mtime > started:
                    return toc.name
        except (OSError, TypeError, ValueError):
            return None
        return None

    async def watch(self, action="list", target=None):
        if action not in ("start", "stop", "list"):
            raise ApiError(400, "bad_request", 'action: "start", "stop" or "list"')
        if action == "start" and (not isinstance(target, str) or not target.strip()):
            raise ApiError(400, "bad_request", "target: a file, an addon folder or an addon name to watch")

        def do():
            comp = self.worker.companion()
            if action == "start":
                if comp.watch(target) is None:
                    return None
            elif action == "stop":
                comp.unwatch(target or None)
            return sorted(str(p) for p in comp.watched)

        kept = None
        if action == "start" and self.worker.addons is not None:
            path = resolve_target(Path(self.worker.addons), target)
            if path is not None and not is_own(Path(self.worker.addons), path):
                kept = await self.keep_before(path, "watch")       # the files before the agent edits them
        watched, tells = await self.call(self.tracked, do)
        if watched is None:
            raise self.tell_error(tells, f"watch {target}")
        return dict(watched=watched, kept=kept) if action == "start" else dict(watched=watched)

    SNAP_WAIT, SNAP_AGAIN = 3.0, 0.1   # a snap waits this long at most for WoWBridge's frame to rest, looking this often

    @staticmethod
    def snap_format(format):
        """a snap's format as asked ("png", the default, or "jpeg"), or 400"""
        if format in (None, ""):
            return "png"
        if format not in ("png", "jpeg"):
            raise ApiError(400, "bad_request", 'format: "png" (the default) or "jpeg"')
        return format

    async def snap(self, region=None, max_width=1280, format=None):
        """a picture of the client area (or the region of it) in the snaps folder: a PNG, or with format "jpeg" a JPEG
        (agent/snap.py: a third of the bytes, encoded ten times faster; what the MCP tools send). WoWBridge's frame is
        in it where the player put it; one that shows a message going up is bigger than at rest, over the UI next to
        it, and the answer the daemon has just read stays up 0.2 s at least (after an inspect or a try nearly always):
        while the region shows such a frame the picture is taken again, SNAP_WAIT seconds at most. link_frame: where the
        frame shows in the picture, busy when it still showed a message"""
        format = self.snap_format(format)
        if region is not None:
            if not (isinstance(region, (list, tuple)) and len(region) == 4
                    and all(isinstance(n, int) and not isinstance(n, bool) and n >= 0 for n in region)):
                raise ApiError(400, "bad_request", "region: [x, y, w, h] in client pixels, or null for the whole client area")
            region = list(region)
        if max_width is not None and not (isinstance(max_width, int) and not isinstance(max_width, bool) and 16 <= max_width <= 8192):
            raise ApiError(400, "bad_request", "max_width: 16..8192 pixels, or null to keep the size")

        def grab():                       # on the worker thread: the window's picture, nothing more (it reads the link too)
            w = self.worker
            if w.win is None:
                raise ApiError(409, "no_game", "no game window: nothing to snap")
            if w.win.minimized:
                raise ApiError(409, "minimized", "the game window is minimized: nothing is drawn")
            # standing by no capture runs: the loop starts one for this picture (stand-ins in tests have no snap_source)
            wgc, started = w.snap_source() if hasattr(w, "snap_source") else (w.wgc, False)
            try:
                return capture(w.win, wgc), wgc is not None, f"{w.win.w}x{w.win.h} client area"
            except SnapError as e:
                raise ApiError(409, "snap_failed", str(e)) from None
            finally:
                if started:
                    wgc.stop()

        loop = asyncio.get_running_loop()
        until = loop.time() + self.SNAP_WAIT
        while True:
            img, wgc, client = await self.call(grab)
            found = await asyncio.to_thread(link_frame, img)
            size = (img.shape[1], img.shape[0])
            busy = found is not None and not found[1] and in_picture(found[0], region, size) is not None
            if not busy or loop.time() >= until:
                break
            await asyncio.sleep(self.SNAP_AGAIN)
        try:
            path, width, height = await asyncio.to_thread(save_snap, img, region, max_width, client, format)
        except SnapError as e:
            raise ApiError(409, "snap_failed", str(e)) from None
        self.journal.add("SNAP", f"{path} {width}x{height}" + ("" if wgc else " (GDI: anything over the game is in it)")
                         + (f" (WoWBridge's frame still showed a message after {self.SNAP_WAIT:g} s)" if busy else ""))
        out = dict(path=str(path), width=width, height=height, url=f"/api/snaps/{path.name}", format=format)
        at = in_picture(found[0], region, size, (width, height)) if found is not None else None
        if at is not None:
            out["link_frame"] = dict(rect=at, busy=busy)
        return out

    async def snap_bytes(self, result):
        """the file of a snap() result, PNG or JPEG (the MCP tool returns it as an image block)"""
        return await asyncio.to_thread(Path(result["path"]).read_bytes)

    async def reload(self, reason=""):
        if reason is None:
            reason = ""
        if not isinstance(reason, str):
            raise ApiError(400, "bad_request", "reason: a string")

        def do():
            comp = self.worker.companion()
            self.ready(comp, "reload")
            n = len(comp.outbox)
            comp.command("reload", reason)         # a nonce (and the reason) after it; the addon asks the user once
            nonce = next((int(d[7:].split()[0]) for k, d in comp.outbox[n:] if k == MB.COMMAND and d.startswith(b"reload ")),
                         None)
            self.journal.add("RELOAD", "requested" + (f": {reason}" if reason else "") +
                             " (the addon shows a button; the UI reloads when the user clicks it)")
            return dict(requested=True, nonce=nonce)

        return await self.call(do)

    async def say(self, text):
        if not isinstance(text, str) or not text:
            raise ApiError(400, "bad_request", "text: what to show in the game's chat")

        if len(text) > 4000:
            raise ApiError(400, "bad_request", "text: at most 4,000 characters for the chat")

        def do():
            comp = self.worker.companion()
            self.ready(comp, "say")
            comp.say(text)
            self.journal.add("INFO", f"say: {text}")
            return dict(queued=True)

        return await self.call(do)

    async def logs(self, since=0, limit=200, kinds=None, tail=False):
        """the journal's entries from id `since` on, oldest first, at most `limit` (1..1000); tail: the newest `limit`
        of them (still oldest first), for what happened lately. next: the `since` of the next read"""
        try:
            since, limit = int(since or 0), int(limit or 200)
        except (TypeError, ValueError):
            raise ApiError(400, "bad_request", "since and limit: integers") from None
        if isinstance(kinds, str):
            kinds = [k.strip().upper() for k in kinds.split(",") if k.strip()]
        entries, next_id, truncated = self.journal.since(max(since, 0), max(1, min(limit, 1000)), kinds or None,
                                                         tail=bool(tail))
        return dict(entries=entries, next=next_id, truncated=truncated)

    async def doctor(self, game_dir=None):
        """the installer's self-check (installer.doctor.run_checks), a placeholder while that module is not there"""
        try:
            from ..installer.doctor import run_checks
        except ImportError as e:
            return dict(checks=[dict(id="doctor", title="self-check", ok=False, fix=None,
                                     detail=f"the self-check module (installer.doctor) is not available yet: {e}")],
                        ok=False, available=False)
        checks = [dict(c) for c in await asyncio.to_thread(run_checks, game_dir=game_dir or self.game_dir, mode=self.mode)]
        # ok is three-valued per check: True, False, or None when it could not be checked (unknown does not fail)
        return dict(checks=checks, ok=not any(c.get("ok") is False for c in checks),
                    unknown=sum(1 for c in checks if c.get("ok") is None), available=True)

    async def fix(self, fix, game_dir=None):
        """run one fix the doctor named: the addon ones are a clean install for this mode; install_webview2 /
        install_dotnet download Microsoft's installer, check its signature and start it (it carries on in its own
        window: check again when it is done)"""
        from ..installer import doctor, runtimes
        if fix in (doctor.FIX_INSTALL, doctor.FIX_INSTALL_CLEAN, doctor.FIX_CREATE_MAIL):
            return dict(fix=fix, install=await self.install(game_dir, clean=True))
        if fix not in doctor.RUNTIME_FIXES:
            raise ApiError(400, "bad_request", f"fix: one of {', '.join([doctor.FIX_INSTALL, doctor.FIX_INSTALL_CLEAN, doctor.FIX_CREATE_MAIL, *doctor.RUNTIME_FIXES])}")
        name = doctor.RUNTIME_FIXES[fix]
        try:
            started = await asyncio.to_thread(runtimes.install, name)
        except runtimes.InstallError as e:
            self.journal.add("INFO", f"{fix}: {e}")
            raise ApiError(502, "install_failed", str(e)) from None
        self.journal.add("INFO", f"{fix}: started {started['path']} (pid {started['pid']})")
        return dict(fix=fix, started=True, title=runtimes.RUNTIMES[name].label(), path=started["path"])

    async def addons(self, game_dir=None):
        """the addons in the client's AddOns folder with their .toc, AddOns.txt state and collected errors
        (installer.addons.list_addons)"""
        from ..installer.addons import list_addons
        try:
            res = await asyncio.to_thread(list_addons, game_dir or self.game_dir)
        except FileNotFoundError as e:
            raise ApiError(404, "no_game_folder", str(e)) from None
        try:
            kept = {r["addon"].casefold(): r for r in await asyncio.to_thread(history.summary)}
        except OSError:
            kept = {}
        by_agent = await asyncio.to_thread(self.made_map, res["addons_dir"], kept)
        for a in res.get("addons") or []:
            r = kept.get(str(a.get("name", "")).casefold())
            a["history"] = dict(versions=r["versions"], latest=r["latest"], latest_id=r["latest_id"]) if r else None
            a["made"] = a.get("name") in by_agent
        if by_agent:
            res["made_note"] = MADE_NOTE
        return res

    # --- the addons an agent made (agent/made.py): the 插件 page's Agent 插件, 移除 and 恢复 -----------------------------

    def game_runs(self):
        """(any thread) whether the game process the loop follows runs: its window is there, or the process it knew has
        not exited yet (its window gone for a moment)"""
        w = self.worker
        if getattr(w, "win", None) is not None:
            return True
        pid = getattr(w, "pid", None)
        if pid and pid[1]:
            from ..core.game import process_start
            now = process_start(pid[0])
            return now is not None and int(now) == pid[1]
        return False

    def made_others(self):
        """the addon folders (casefolded) that are another's and never an agent's: the extension catalog's (as read, or
        as kept) and the local extensions' game addons"""
        out = {a.get("folder") for a in self.ext_catalog.addons or [] if isinstance(a, dict)}
        try:
            out |= extensions.listed_folders() or set()
        except Exception:
            pass
        try:
            for r in self.local.version_rows():
                out |= set(r.get("addons") or [])
        except Exception:
            pass
        return {o.casefold() for o in out if isinstance(o, str)}

    def made_map(self, addons, kept=None):
        """{folder: "toc" | "history"} of the addons in that AddOns folder an agent made (blocking). kept: the history
        summary by casefolded name, read here when not given"""
        if kept is None:
            try:
                kept = {r["addon"].casefold(): r for r in history.summary()}
            except OSError:
                kept = {}
        first = {k: r.get("first") for k, r in kept.items()}
        return made.made(addons, first, self.made_others())

    def settle_made(self):
        """(a background thread) what removals left waiting: a folder that was in use, the SavedVariables files once
        the game has exited; what an addon put back left in its entry (files that were in use)"""
        if self.closed:
            return
        try:
            if not made.waiting():
                return
            done = made.settle(self.game_runs())
        except OSError as e:
            self.journal.add("INFO", f"removed addons: {e}")
            return
        for row in done:
            if row.get("restored"):
                where = row["path"] or "removed\\"
                said = [f"{len(row['removed'])} file(s) in use then are removed from {where}"] if row.get("removed") \
                    else []
                said += [f"{len(row['now_changed'])} file(s) changed since it was put back stay in {where}: "
                         f"{', '.join(row['now_changed'][:10])}"] if row.get("now_changed") else []
                said += [f"{len(row['unknown'])} file(s) stay in {where} (not known to be as they were put back): "
                         f"{', '.join(row['unknown'][:10])}"] if row.get("unknown") else []
                said += [f"{len(row['left'])} file(s) still in use stay in {where}"] if row["left"] else []
                if not said:
                    said = [f"the emptied record {where} is removed" if not row["path"] else
                            f"the emptied record {where} stays (a program has its current folder in it)"]
                self.journal.add("INFO", f"addon {row['addon']} put back: " + "; ".join(said))
                continue
            self.journal.add("INFO", f"removed addon {row['addon']}: folder {row['folder']}, SavedVariables "
                                     f"{row['saved']} ({row['files']} files) in {row['path']}")

    async def loaded_in_game(self, names):
        """{name: whether the running game has it loaded} while the link is online; {} when that cannot be asked"""
        if not names or not self.link_is_up():
            return {}
        code = ("local NAMES = {" + ", ".join(probes.lua_str(n) for n in names) + "}\n" + LOADED_CHUNK)
        try:
            data = await self.probe(code, 4000)
        except Exception:                            # the link went, an older WoWBridge: not known
            return {}
        if not isinstance(data, list) or len(data) != len(names):
            return {}
        return {n: v is True for n, v in zip(names, data)}

    async def made_addons(self):
        """the 插件 page's Agent 插件: {addons: [{name, title, version, notes, how, changed, bytes, files, saved_variables,
        saved_files, loaded: bool | None, errors: {kept, session}, removing: id | None}], removed: [made.removed()
        rows], game_runs, removed_dir}. errors.kept: the count !WuxianWorkshop stored (as of the last logout or
        /reload), session: the ERR entries of this daemon's log; loaded: asked of the game while the link is online"""
        addons = self.addons_dir()

        def look():
            from ..installer.addons import read_errors
            by_agent = self.made_map(addons)
            rows = [made.describe(addons, name, how) for name, how in by_agent.items()]
            stored = {}
            for e in read_errors(addons.parent.parent).get("entries") or []:
                if e.get("addon"):
                    key = e["addon"].casefold()
                    stored[key] = stored.get(key, 0) + (e["count"] if isinstance(e["count"], int) else 1)
            return rows, stored, made.removed(), self.game_runs()

        try:
            rows, stored, removed, runs = await asyncio.to_thread(look)
        except OSError as e:
            raise ApiError(503, "no_game_folder", str(e)) from None
        session = {}
        for e in self.journal.since(0, 100000, kinds=["ERR"])[0]:
            if e.get("addon"):
                session[e["addon"].casefold()] = session.get(e["addon"].casefold(), 0) + 1
        loaded = await self.loaded_in_game([r["name"] for r in rows])
        waiting = {r["addon"].casefold(): r["id"] for r in removed if r["folder"] == "waiting"}
        for r in rows:
            key = r["name"].casefold()
            r["loaded"] = loaded.get(r["name"])
            r["errors"] = dict(kept=stored.get(key, 0), session=session.get(key, 0))
            r["removing"] = waiting.get(key)
        return dict(addons=rows, removed=removed, game_runs=runs, removed_dir=str(removed_dir()))

    async def made_remove(self, addon):
        """(the App's 移除 only) an addon an agent made out of the game: its folder and SavedVariables files into
        removed\\ (agent/made.py; the files once the game has exited). Its row with game_runs and hint"""
        addons = self.addons_dir()
        if not isinstance(addon, str) or not made.FOLDER.match(addon):
            raise ApiError(400, "bad_request", "addon: the name of an addon folder in AddOns")

        def do():
            from ..installer.addons import describe
            folder = addons / addon
            how = self.made_map(addons).get(folder.name) if folder.is_dir() else None
            d = describe(folder) if folder.is_dir() else {}
            runs = self.game_runs()
            return made.remove(addons, addon, runs, how, d.get("title"), d.get("version")), runs

        try:
            row, runs = await asyncio.to_thread(do)
        except made.MadeError as e:
            raise ApiError(e.status, e.code, str(e)) from None
        self.journal.add("INFO", f"removed addon {addon}: folder {row['folder']}, SavedVariables {row['saved']} "
                                 f"({row['files']} files) in {row['path']}"
                                 + (f"; {len(row['left'])} files in use left in AddOns" if row["left"] else ""))
        if row["folder"] == "waiting" and row.get("link") is not None:
            what = f"{row['link']} in its folder" if row["link"] else "its folder"
            hint = (f"{what} is a link (a junction or symbolic link) and AddOns is on another drive than removed\\: "
                    "nothing is moved, neither the folder nor its SavedVariables files, and the game still loads the "
                    "addon; nothing the link points to is touched. Once the link is gone the addon is removed by "
                    "itself; or move the folder by hand")
        elif row["folder"] == "waiting":
            hint = ("its folder is in use: nothing is moved yet, neither the folder nor its SavedVariables files, and "
                    "the game still loads the addon; it is removed by itself as soon as the folder can be moved")
        elif runs:
            hint = ("the game runs: the addon stays loaded until the game starts again; its SavedVariables files are "
                    "moved once the game has exited")
        elif row["saved"] == "waiting":
            hint = ("its .toc stays in AddOns (in use, or written while the folder was moved): the game still loads "
                    "what is left of it, so its SavedVariables files stay where they are until that .toc is gone")
        else:
            hint = "the game does not load it any more"
        if row["left"]:
            hint += (f"; {len(row['left'])} file(s) of its folder are in use by another program (often the game or an "
                     "editor) and cannot be removed yet: they are removed by themselves once it closes them (left)")
        elif row.get("left_folder"):
            hint += ("; its files are moved, but its emptied folder stays in AddOns and is removed by itself once it "
                     f"can be (left_folder): {row.get('error')}")
        elif row.get("stuck_folder"):
            hint += ("; its files are moved, but its emptied folder cannot be removed and stays in AddOns: remove it by "
                     f"hand (stuck_folder): {row.get('error')}")
        if row.get("changed"):
            hint += (f"; {len(row['changed'])} file(s) were written into its folder while it was being moved: they "
                     "stay in AddOns as they are, the removed copy holds the folder as it was (changed)")
        return dict(row, game_runs=runs, hint=hint)

    async def made_restore(self, eid):
        """(the App's 恢复) a removed addon back where it was (agent/made.py restore); files of the entry's copy that
        were in use stay in the entry (left) until settle_made removes them"""
        try:
            res = await asyncio.to_thread(made.restore, eid)
        except made.MadeError as e:
            raise ApiError(e.status, e.code, str(e)) from None
        self.journal.add("INFO", f"removed addon {res['addon']} put back ({len(res['files'])} SavedVariables files"
                                 + (f"; {len(res['kept'])} kept in {res['path']}: the game made them again" if res["kept"] else "")
                                 + (f"; {len(res['left'])} files in use left in {res['path']}" if res["left"] else "")
                                 + (f"; {len(res['changed'])} files written while it was put back left in {res['path']}"
                                    if res["changed"] else "")
                                 + ")")
        hint = "the game finds it when it starts again"
        if res["left"]:
            hint += (f"; {len(res['left'])} file(s) of the removed copy are in use by another program (often an editor) "
                     f"and stay in {res['path']} for now (left): they are removed by themselves once it closes them")
        if res["changed"]:
            hint += (f"; {len(res['changed'])} file(s) of the removed copy were written while it was being put back: "
                     f"they stay in {res['path']} as they are (changed)")
        return dict(res, hint=hint)

    async def errors(self, addon=None, limit=100, game_dir=None):
        """the errors !WuxianWorkshop collected (its SavedVariables, as of the last logout or /reload), newest first;
        only those of `addon` when given"""
        from ..installer.addons import list_errors
        try:
            limit = int(limit)
        except (TypeError, ValueError):
            raise ApiError(400, "bad_request", "limit: an integer") from None
        try:
            return await asyncio.to_thread(list_errors, game_dir or self.game_dir, addon or None, max(1, min(limit, 500)))
        except FileNotFoundError as e:
            raise ApiError(404, "no_game_folder", str(e)) from None

    async def install(self, game_dir=None, clean=True, mode=None):
        """the installer (installer.install.install) for this daemon's mode (or the one given), run on the worker
        thread so that the mailbox is not written meanwhile; a placeholder while that function is not there"""
        try:
            from ..installer.install import install
        except ImportError as e:
            return dict(installed=[], removed=[], restart_required=False, addons_dir=None, available=False,
                        detail=f"the installer (installer.install.install) is not available yet: {e}")
        mode = mode or self.mode
        if mode not in ("player", "developer"):
            raise ApiError(400, "bad_request", 'mode: "player" or "developer"')

        def do():
            # while the game runs, player mode leaves WoWBridge in place: removing it changes nothing in the running
            # game (its Lua is loaded), and putting it back would be files that game does not know, so a switch back
            # to developer mode would need a restart of the game. It goes at an install while the game is closed.
            keep = mode == "player" and getattr(self.worker, "win", None) is not None
            result = dict(install(game_dir=game_dir or self.game_dir, clean=bool(clean), mode=mode, keep_developer=keep))
            if result.get("restart_for_link"):
                self.worker.installed = time.time()   # the loop waits for a game started after the install
            return result

        result = await self.call(do, timeout=180)
        result.setdefault("available", True)
        self.journal.add("INFO", f"install ({mode}): {len(result.get('installed') or [])} installed, "
                                 f"{len(result.get('removed') or [])} removed"
                                 + (", the game has to be restarted" if result.get("restart_for_link") else
                                    ", a restart of the game shows it" if result.get("restart_required") else ""))
        return result

    def stored_settings(self):
        try:
            data = json.loads(settings_file().read_text(encoding="utf-8"))
        except (OSError, ValueError):
            data = {}
        return data if isinstance(data, dict) else {}

    async def settings(self, update=None):
        """GET: the settings; POST: change some (mode, capture, game_dir, language, font_scale: the page's size
        in per cent, onboarded: the 开始 page's steps were done or put off, extension_approval: "ask" or "auto", who
        approves a local extension's command) and keep them. A change of
        mode also installs what that mode needs (developer: WoWBridge and its mailbox; player: removes them); the
        answer then carries that install's result as `install`"""
        stored = self.stored_settings()
        mode_before, approval_before = self.mode, self.extension_approval
        if update:
            if not isinstance(update, dict):
                raise ApiError(400, "bad_request", "a JSON object of settings")
            if "capture" in update and update["capture"] not in ("gdi", "wgc"):
                raise ApiError(400, "bad_request", 'capture: "gdi" or "wgc"')
            if "mode" in update and update["mode"] not in ("player", "developer"):
                raise ApiError(400, "bad_request", 'mode: "player" or "developer"')
            if "extension_approval" in update and update["extension_approval"] not in EXTENSION_APPROVALS:
                raise ApiError(400, "bad_request", 'extension_approval: "ask" or "auto"')
            if "language" in update and update["language"] not in ("auto", "zh-CN", "en"):
                raise ApiError(400, "bad_request", 'language: "auto", "zh-CN" or "en"')
            if "font_scale" in update:                   # the page sends a select's value: "125" or 125
                scale = update["font_scale"]
                if isinstance(scale, str) and scale.isdigit():
                    scale = int(scale)
                if isinstance(scale, bool) or scale not in FONT_SCALES:
                    raise ApiError(400, "bad_request", "font_scale: " + ", ".join(map(str, FONT_SCALES)))
                update = dict(update, font_scale=scale)
            if "game_dir" in update and update["game_dir"] is not None and not isinstance(update["game_dir"], str):
                raise ApiError(400, "bad_request", "game_dir: the client folder, or null")
            if "link_mode" in update and update["link_mode"] not in LINK_MODES:
                raise ApiError(400, "bad_request", 'link_mode: "auto" or "always"')
            if "capture" in update:
                self.worker.capture_wanted = update["capture"]
            if "mode" in update:
                self.mode = update["mode"]
                self.worker.link = update["mode"] == "developer"
            if "game_dir" in update:
                self.game_dir = update["game_dir"] or None
            if "extension_approval" in update:
                self.extension_approval = update["extension_approval"]
            for key in ("language", "font_scale", "onboarded", "link_mode"):
                if key in update:
                    stored[key] = update[key]
            stored.pop("idle_minutes", None)             # 0.9.14 test builds: a session ends when what passes is done
            stored.pop("autostart", None)                # 0.9.13 and before kept a 开机自启 that started nothing
            if "language" in update:                     # what the program says from now on (i18n.py)
                i18n.set_language(update["language"])
            stored.update(mode=self.mode, capture=self.worker.capture_wanted, game_dir=self.game_dir,
                          extension_approval=self.extension_approval)
            path = settings_file()
            tmp = path.with_name(path.name + ".tmp")
            tmp.write_text(json.dumps(stored, ensure_ascii=False, indent=1), encoding="utf-8")
            os.replace(tmp, path)
            self.journal.add("INFO", "settings: " + ", ".join(f"{k}={v}" for k, v in update.items()))
            if "link_mode" in update:
                self.linkctl.link_settings_from(stored)   # 常开: the link opens a session by itself
            if self.extension_approval != approval_before:   # what is allowed changed: the rows (the page reads them
                await asyncio.to_thread(self.local.changed)  # again) and the apps the extensions declare
                self.apps.reconcile_later({})
        answer = dict(mode=self.mode, capture=self.worker.capture_wanted, capture_in_use=self.worker.capture,
                      game_dir=self.game_dir, extension_approval=self.extension_approval,
                      language=stored.get("language", "auto"), onboarded=bool(stored.get("onboarded", False)),
                      font_scale=stored["font_scale"] if stored.get("font_scale") in FONT_SCALES else 100)
        answer["link_mode"] = self.linkctl.link_mode
        if update and self.mode != mode_before:
            try:
                answer["install"] = await self.install()
            except (ApiError, FileNotFoundError, ValueError) as e:     # no client folder yet: the setting still holds
                answer["install"] = dict(available=False, detail=getattr(e, "message", None) or str(e))
        return answer
