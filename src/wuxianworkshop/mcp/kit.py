r"""WuxianKit (the extension framework, an optional addon of its own) for the agent, by its Agent access spec: the game's
WuxianKit gives a manifest (kit.manifest: protocol, its version, the language, a revision, every extension with its state
and its docs folder under Interface\AddOns, and for those that are on their capabilities and the events they emit). This
module turns it into MCP:
  - a tool per capability, wk_<extension>_<name> (dots to _), its arguments typed from the declaration ("string",
    "number?", "a|b"); Read ones are read-only, a Send or Change one takes the proposal options (_title, _ttl, _after)
    and answers with the proposal the player confirms in the game; a tool answers with the capability's own answer
    (capability_answer: not the call's envelope), a local one's too;
  - wk_docs (an extension's AGENT.md, its tools, its events and its sources, what an app hears from it; without one,
    the overview: the extensions, the local extensions, the skills, and the apps, an app with a prompt started by its
    skill, with how to wait for their wakes: wk_kit_app_open, then `wuxian listen <id> --once --since <next>`, which
    joins and never opens, and how to listen for a while through a temporary app), wk_wait (a proposal's outcome) and
    wk_propose (several steps in one proposal);
  - the resources wuxian://kit and wuxian://kit/<extension> (the same docs), and a prompt per skill (skills/*.md of a
    docs folder: the manifest's apps', then those of the extensions that are on, then the local extensions': a name
    two have is the game's; an app's skills its own; a skill's front matter also says what the client needs, `needs:
    shell`, and the other MCP servers it uses, `mcp: <name> <https URL>`), which wk_docs {skill, arguments} gives too,
    its arguments filled in the same way.
The local extensions (local/, the same model with another runtime: a process on this computer that 无限工坊 runs) come
from backend.local_manifest() ({revision, extensions: [an extension entry as the kit's, runtime "local", its docs and
skills as absolute paths]}): their capabilities are wk_<extension>_<name> tools too, called through backend.local_call,
documented, listed and given skills by the same code as the kit's. They run without the game, so they stay listed and
callable while it is away or has no WuxianKit; a backend without local_manifest (an older daemon, a test's stand-in) has
none. They are read again when the daemon's events say local.changed with another revision; what the registry says of
each now (backend.local_extensions(): state, approval, since, why, command) is read with them and again for wk_docs.

Both become ONE TABLE (KitTools.table), a row per capability: {tool, cap, where: "game" | "local", ext, kind, title,
doc, args, state} (the game's rows first; a game row has `proposes`, a local one `timeout`). The tool list, the calls
and wk_docs read it. A name two rows would have is an error, not one of them hiding the other: such a row has `problem`
(why), is not listed and fails when called, and the overview tells of it. A tool name longer than MAX_TOOL characters,
two capabilities that make one tool name, a local extension whose id an extension of the game's WuxianKit has (the
game's counts, on or off), a local tool whose name the game has: all problems.

An entry's adds ({app: {wake: {call, timeout} | None, skill: an absolute path | None}}) is what a local extension adds
to an app that is not (or is) its own: the daemon adds the wake call's answer to that app's wakes as notes.<extension>
(told in its line), and wk_docs {skill} and the prompt end the skill of an app (the one its `prompt` names) with a
section per file, by extension id, after NOTE: each at most MAX_SECTION characters, its headings two levels down so
that none passes for a chapter of the skill itself.
Docs and skills are read from the addon folders, not over the game's link. The manifest is kept on disk with its revision.
It is read again when the game tells of another revision (kit.changed, kit.ready: a watch on the events, which then
tells the clients that the lists changed), when the game's UI session changed (a reload or a restart may run another
WuxianKit, or none), or when kit.revision answers another one (asked at most every RECHECK seconds, every AWAY seconds
while it does not answer; AWAY_IDLE seconds once it did not answer AWAY_TRIES times in a row while the link stands by,
as the backend's link_word says it). One ask at a time: a list gives what is known at once and the clients hear when the
ask changed it (only with nothing known yet does it wait, at most FIRST_WAIT seconds). Every view asks the same after a
reload (the daemon's own and each stdio server's), so its asks are SHARED: the daemon asks the game once for all
(daemon/kitcache.py), and answers the others with what that UI session told it. The game is asked only while the AddOns
folder holds WuxianKit, and then first what it exposed (addon_api: an addon that is not running fails no call, so
nothing fails in the log and no run counts in the game). WuxianKit is optional: whatever goes wrong with it (the game
away, an answer this module cannot read) leaves the App's own tools alone, keeps the last manifest and asks again AWAY
seconds later. While the game is away the last manifest stands and calling its tools fails. A WuxianKit from before the
spec still gets its tools, from kit.capabilities; one of a later protocol than this module knows gets wk_docs only (and
no prompts), which says to update 无限工坊. The kept manifest goes when the game answers without WuxianKit, the AddOns
folder has none, or the App removes it (forget_cached; a session that kept it sees the file gone). Another addon's
extension says where it comes from: verified when the extension catalog, as the App last read it, lists its addon.
The parts with no lifecycle are modules of their own: kit_table.py (the table, pure: its rows, tools and naming rules),
kit_docs.py (wk_docs and the resources, rendered from a table), kit_skills.py (the skills: the one front matter parser,
what local extensions add). This module keeps the view: the asks, the watch, the calls, wk_wait / wk_propose, attach.
A stdio server makes no table of its own: it takes the daemon's (kit_shared.py), and falls back to this view only with a
daemon from before that."""
import asyncio
import contextvars
import json
import logging
import os
import re
import time
from pathlib import Path

from mcp.server.lowlevel.helper_types import ReadResourceContents
from mcp.server.mcpserver.exceptions import ResourceNotFoundError, ToolError
from mcp_types import CallToolResult, TextContent

from .changes import ListChanges
from . import kit_docs
from .kit_docs import NO_KIT, STATES, approval_of, not_approved
from .kit_skills import (as_prompt, held, inside, named, prompt_of, read_doc, read_supplement, skill_folders,
                         skills_from, supplement_section, supplements, with_adds)
from .kit_table import (ADDON, PREFIX, URI, from_capabilities, local_extensions, newer, Table, tabulate, text,
                        update_note)
from ..daemon.api import ApiError
from ..daemon.kitcache import KIT_CALL_MS, KIT_LONG_MS, SHARED  # noqa: F401  (backends read SHARED as kit.SHARED)
from ..extensions import installed as folder_holds, listed_folders
from ..local.wakes import AWAY_IDLE, AWAY_TRIES
from ..paths import state_dir

logger = logging.getLogger("wuxian.mcp")

ANSWER_MOST = 256 * 1024     # bytes an answer of WuxianKit to a tool may be (the daemon's call takes most: without
                             # it an answer may be 16 MB, and is waited for as long)
RECHECK, AWAY = 600, 30                     # seconds: ask the game for the revision again after; while it is away
# ... and after AWAY_TRIES asks in a row it did not answer while the link stands by (each ask opens a session and
# takes a slot of the game's mailbox), AWAY_IDLE (900 s), as local/drive.py waits
FIRST_WAIT = 8                              # seconds a list waits for the first answer when nothing is known yet
GONE = re.compile(r"WuxianKit has no ")     # a call's failure that says WuxianKit (or that capability) is not running
# seconds wk_wait waits for an event before it asks the game itself (a kit.proposal event may have been dropped).
# Not while the link stands by: each ask opens a session, and the event rings the doorbell anyway (12-05: 15 s asks
# kept the link open through every wait)
ASK_EVERY = 60
POLL = 10                                   # seconds between the watch's asks when it may not wait for events
# the calls of the watch: in the background, so they never start the daemon (a daemon the player quit stays quit; a
# client's own call starts one, as before). HttpBackend reads it
PASSIVE = contextvars.ContextVar("wuxian_kit_passive", default=False)
FINAL = {"done", "failed", "declined", "expired", "undone"}
LOCAL = "local"                             # the daemon's events of the local extensions: addon "local", topic local.*
LOCAL_TIMEOUT = 30                          # seconds a local capability's call waits when it declares no timeout


POSITION = re.compile(r"(\.lua\]?|\[string [^\]]*\]):\d+:")


def brief_error(message):
    """an extension's own refusal (error(msg, 0): no place in the code) without the Lua stack WoWBridge adds to every
    failed call, which tells the agent nothing; an error with a place (a bug in the addon) keeps it"""
    first, _, rest = str(message or "").partition("\n")
    return message if not rest or POSITION.search(first) else first


def lab_off(manifest, name):
    """the lab_off refusal of a tool of a lab module's capability (wk_lab_<module>_..., lab.<module>.*) while the
    game's WuxianKit has that module switched off (the manifest's lab rows, as kit.lab.list), else None"""
    for row in (manifest or {}).get("lab") or []:
        mid = row.get("id") if isinstance(row, dict) else None
        if isinstance(mid, str) and name.startswith(f"{PREFIX}lab_{mid}_") and not row.get("on"):
            title = row.get("title") or mid
            return (f"lab_off: {name} is a capability of the lab module {mid} ({title}), which is off in the game: only "
                    "the player switches it on (/wk, the page 实验室). Tell them; do not retry until kit.changed says "
                    "it changed.")
    return None


async def auto_of(backend):
    """whether 无限工坊 allows local extensions by itself, as the daemon's status says the player's setting
    (daemon.extension_approval): True for "auto", False for "ask", None when it cannot be read (callers then treat it
    as "ask": the player allows each one)"""
    try:
        status = await awaited(backend.status())
        approval = status["daemon"]["extension_approval"]
    except Exception:
        return None
    return {"auto": True, "ask": False}.get(approval) if isinstance(approval, str) else None


def cache_path():
    return state_dir() / "kit-manifest.json"


def load_cached(path):
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) and isinstance(data.get("extensions"), list) else None


SAVED = {}                                  # path -> the revision written there last by this process


def save_cached(path, manifest):
    """whether it was kept. The same revision is not written again (each view of each session took it: 56 KB on the
    loop each time)"""
    revision = manifest.get("revision") if isinstance(manifest, dict) else None
    if revision is not None and SAVED.get(str(path)) == revision and Path(path).exists():
        return True
    try:
        path = Path(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(path.name + ".tmp")
        tmp.write_text(json.dumps(manifest, ensure_ascii=False), encoding="utf-8")
        os.replace(tmp, path)
        SAVED[str(path)] = revision
        return True
    except OSError:
        return False


def forget_cached(path=None):
    """the kept manifest gone (the game runs no WuxianKit, or the App removed it): no tools from it until the game
    gives one again; a session that kept it sees the file gone"""
    try:
        Path(path or cache_path()).unlink()
    except OSError:
        pass


# --- the docs and skills in the addon folders ---------------------------------------------------------------------


# --- the tools ------------------------------------------------------------------------------------------------------

class KitTools:
    """WuxianKit in the game as MCP tools, docs and prompts, read through a backend (Service or HttpBackend). store: the
    file of the kept manifest (None: state\\kit-manifest.json; False: none). notify: a coroutine function that tells the
    clients the lists changed. wait: how long the watch waits for an event in one ask (0: it asks every POLL seconds
    instead; over HTTP a long wait holds a thread the process would wait for when it ends)"""

    def __init__(self, backend, store=None, notify=None, wait=300):
        self.backend, self.store, self.notify, self.wait_events = backend, store, notify, wait
        self.loaded, self.stale, self.away, self.checked, self.kept = False, True, False, None, False
        self.misses = 0                # asks in a row the game did not answer (away)
        self.addons, self.addons_at, self.watching, self.asking, self.session = None, None, None, None, None
        # the local extensions (backend.local_manifest): their manifest, and how it is read
        self.local, self.local_stale, self.local_away, self.local_checked = None, True, False, None
        self.local_asking, self.local_watching = None, None
        # what the registry says of each local extension now (backend.local_extensions' rows by id: read_rows)
        self.local_rows = {}
        # the one table (kit_table.Table, adopt): its parts are this view's too. self.tools / self.ids stay the game's
        # WuxianKit's (the pages count them as its); listing() gives both
        self.adopt(Table())

    def path(self):
        return cache_path() if self.store is None else Path(self.store)

    def use(self, manifest, save=False, kept=False):
        """the manifest in force (None: no WuxianKit), and the table it makes with the local extensions (tabulate).
        save: the game's answer, kept on disk (without one, what was kept goes); kept: it came from the disk"""
        if not isinstance(manifest, dict) or not isinstance(manifest.get("extensions"), list):
            manifest = None
        exts = {e["id"]: e for e in (manifest or {}).get("extensions") or []
                if isinstance(e, dict) and isinstance(e.get("id"), str)}
        self.tabulate(manifest, exts, self.local_exts)     # the local ones again: their docs name the game's tools
        self.kept = kept and manifest is not None
        self.take_rules(manifest)
        if save and self.store is not False:
            if manifest is not None and manifest.get("revision"):
                self.kept = save_cached(self.path(), manifest)
            else:
                forget_cached(self.path())

    def take_rules(self, manifest):
        """WuxianKit's rules (I2) for this process: the daemon takes its quiet topics too; a stdio server the rules only.
        (Looked up on the class: a stand-in backend's __getattr__ answers every name)"""
        used = self.backend.kit_manifest_used if hasattr(type(self.backend), "kit_manifest_used") else None
        try:
            if used is not None:
                used(manifest)
            elif manifest is not None:
                from ..local.manifest import use_kit
                use_kit(manifest)
        except Exception as e:                             # never the view's failure
            logger.debug(f"the manifest's rules not taken: {e!r}")

    def use_local(self, manifest):
        """the local extensions in force (local_manifest's answer; one this module cannot read: none), and the table
        they make with the game's (tabulate)"""
        self.local = manifest if isinstance(manifest, dict) else None
        self.tabulate(self.manifest, self.exts, local_extensions(manifest))

    def state_of(self, eid):
        """a local extension's state as the registry said it last (one of STATES); "on" while that is not read"""
        row = self.local_rows.get(eid)
        state = row.get("state") if isinstance(row, dict) else None
        return state if state in STATES else "on"

    def tabulate(self, manifest, exts, local_exts):
        """THE TABLE (kit_table.tabulate) of this manifest and these local extensions, in force"""
        self.adopt(tabulate(manifest, exts, local_exts, self.state_of, listed_folders()))

    def adopt(self, made):
        """a table (kit_table.Table) in force, its parts this view's at once (the reporter thread reads them)"""
        self.made = made
        self.manifest, self.exts, self.listed, self.topics = made.manifest, made.exts, made.listed, made.topics
        self.tools, self.ids, self.local_tools, self.local_ids = made.tools, made.ids, made.local_tools, made.local_ids
        self.local_exts, self.local_problems = made.local_exts, made.local_problems
        self.table, self.rows, self.broken = made.table, made.rows, made.broken

    def listing(self):
        return self.made.listing()

    def unlisted(self):
        return self.made.unlisted()

    async def kit(self, name, args=None, timeout_ms=KIT_CALL_MS):
        cached = name in ("kit.revision", "kit.manifest")    # (the daemon's kit cache answers these: no most)
        answer = await self.backend.call_exposed(ADDON, name, args, timeout_ms,
                                                 **({} if cached else {"most": ANSWER_MOST}))
        return (answer or {}).get("result")

    async def installed(self):
        """whether the AddOns folder holds WuxianKit (None: no folder known; the game decides)"""
        addons = await self.addons_dir()
        if not addons:
            return None
        return (await asyncio.to_thread(folder_holds, addons, ADDON))[0]

    async def exposed(self):
        """the names WuxianKit exposed in the game (none when it took no handle: not running), or None when the backend
        cannot tell (it has no addon_api)"""
        describe_ = getattr(self.backend, "addon_api", None)
        if describe_ is None:
            return None
        answer = await describe_(ADDON, True)                        # brief, the names: the docs come to tens of KB
        if not isinstance(answer, dict):
            return None
        return {e.get("name") for e in answer.get("exposed") or [] if isinstance(e, dict)}

    async def ask(self):
        """asks the game what runs (ask_game). Whatever goes wrong (the game away, the link down, an answer this module
        cannot read) keeps the last manifest and asks again AWAY seconds later. Its asks are SHARED: every view (the
        daemon's own, each stdio server's) asks the same after a reload, and the daemon asks the game once for all"""
        shared = SHARED.set(True)
        try:
            await self.ask_game()
        except Exception as e:
            logger.debug(f"WuxianKit not read now: {e!r}")
            self.away, self.stale, self.checked = True, False, time.monotonic()
            self.misses += 1
            return
        finally:
            SHARED.reset(shared)
        self.away, self.stale, self.checked, self.misses = False, False, time.monotonic(), 0

    async def ask_game(self):
        """none when the AddOns folder has no WuxianKit (the game is not asked); else what WuxianKit exposed, then its
        revision, and the manifest when that is another; a WuxianKit from before the spec by kit.capabilities"""
        if await self.installed() is False:
            return self.use(None, save=True)
        exposed = await self.exposed()                     # None: this backend cannot tell; kit.revision decides
        if exposed is not None and "kit.revision" not in exposed:
            if "kit.capabilities" in exposed:              # a WuxianKit from before the spec
                caps = await self.kit("kit.capabilities")
                return self.use(from_capabilities(caps) if isinstance(caps, list) else None, save=True)
            return self.use(None, save=True)               # not running: disabled, or a restart away
        try:
            answer = await self.kit("kit.revision", None, KIT_CALL_MS)
        except ApiError as e:
            if e.code != "call_failed" or exposed is not None:
                raise
            try:                                           # no kit.revision: none, or a WuxianKit before the spec
                caps = await self.kit("kit.capabilities")
            except ApiError as e2:
                if e2.code != "call_failed":
                    raise
                caps = None
            return self.use(from_capabilities(caps) if isinstance(caps, list) else None, save=True)
        revision = answer.get("revision") if isinstance(answer, dict) else None
        if not isinstance(revision, str):
            raise ValueError(f"kit.revision answered {answer!r:.100}")
        if not self.manifest or revision != self.manifest.get("revision"):
            manifest = await self.kit("kit.manifest", None, KIT_LONG_MS)       # failing: as the game away, not an older one
            if not isinstance(manifest, dict) or not isinstance(manifest.get("extensions"), list):
                raise ValueError("kit.manifest answered no manifest")
            self.use(manifest, save=True)

    def due(self):
        return self.stale or self.checked is None or time.monotonic() - self.checked > self.recheck()

    def recheck(self):
        """seconds after the last ask that the game is asked again: RECHECK; while it does not answer AWAY, and
        AWAY_IDLE after AWAY_TRIES such asks in a row while the link stands by"""
        if not self.away:
            return RECHECK
        return AWAY_IDLE if self.misses >= AWAY_TRIES and self.standing_by() else AWAY

    def standing_by(self):
        """whether the link to the game stands by (a call opens a session), as the backend says (one that cannot
        say: no)"""
        word = getattr(self.backend, "link_word", None)
        try:
            return callable(word) and word() == "standby"
        except Exception:
            return False

    def signature(self):
        return ((self.manifest or {}).get("revision"), (self.local or {}).get("revision"),
                tuple(t.name for t in self.listing()), tuple(self.local_exts))

    def refresh(self):
        """the ask in flight, or a new one: a task every caller shares"""
        if self.asking is None or self.asking.done():
            self.asking = asyncio.get_running_loop().create_task(self.asked())
        return self.asking

    async def asked(self):
        """an ask; the clients hear when it changed the lists"""
        before = self.signature()
        await self.ask()
        await self.tell(before)

    async def tell(self, before):
        """the clients hear that the lists changed, when they did since `before` (a signature)"""
        if self.signature() != before and self.notify is not None:
            try:
                await self.notify()
            except Exception as e:                         # nobody to tell, a client gone
                logger.debug(f"list change not told: {e!r}")

    # the local extensions: read from the daemon (no game call), when nothing is known yet, when its events say another
    # revision, and at most every RECHECK seconds besides (every AWAY seconds while it does not answer)

    def has_local(self):
        return getattr(self.backend, "local_manifest", None) is not None

    def local_due(self):
        return (self.local_stale or self.local_checked is None
                or time.monotonic() - self.local_checked > (AWAY if self.local_away else RECHECK))

    def local_refresh(self):
        if self.local_asking is None or self.local_asking.done():
            self.local_asking = asyncio.get_running_loop().create_task(self.local_asked())
        return self.local_asking

    async def local_asked(self):
        """reads the local extensions; whatever goes wrong keeps the last ones (none at first). A daemon from before them
        (404) has none. The clients hear when the lists changed"""
        before = self.signature()
        try:
            answer = await awaited(self.backend.local_manifest())
        except ApiError as e:
            if e.status in (404, 405):                     # an older daemon: no local extensions
                self.use_local(None)
                self.local_away = False
            else:
                logger.debug(f"local extensions not read now: {e!r}")
                self.local_away = True
        except Exception as e:                             # the daemon away: the last ones stand
            logger.debug(f"local extensions not read now: {e!r}")
            self.local_away = True
        else:
            await self.read_rows(tabulate=False)           # the states first: the table's rows carry them
            self.use_local(answer)
            self.local_away = False
        self.local_stale, self.local_checked = False, time.monotonic()
        await self.tell(before)

    async def read_rows(self, tabulate=True):
        """what the registry says of each local extension now (backend.local_extensions: {extensions: [row]}, a row's
        enabled, state, approval, allowed, since, why, command, adds), for the table's states and for wk_docs. No event tells of
        a state, so wk_docs reads them each time. A backend without it, or an answer this module cannot read: the last
        ones stand"""
        ask = getattr(self.backend, "local_extensions", None)
        if ask is None:
            return
        try:
            answer = await awaited(ask())
            rows = answer.get("extensions") if isinstance(answer, dict) else None
            found = ({r["id"]: r for r in rows if isinstance(r, dict) and isinstance(r.get("id"), str)}
                     if isinstance(rows, list) else None)
        except Exception as e:
            logger.debug(f"local extensions' rows not read now: {e!r}")
            return
        if found is None:
            return
        self.local_rows = found
        if tabulate:
            for row in self.table:
                if row["where"] == "local":
                    row["state"] = self.state_of(row["ext"])

    def held(self, ext):
        return held(ext, self.local_rows)

    async def local_current(self, wait=False):
        if not self.has_local() or not self.local_due():
            return
        task = self.local_refresh()
        if wait:
            await asyncio.shield(task)
        elif self.local_checked is None:
            await asyncio.wait({task}, timeout=FIRST_WAIT)

    async def current(self, wait=False, ask=True):
        """the manifest in force. When it may have changed the game is asked in the background (refresh) and the
        clients hear when the lists changed; the caller waits for that with wait, or (at most FIRST_WAIT seconds) when
        nothing is known yet. ask false: what is known only, the game is not asked (the 扩展 page while the link
        stands by)"""
        if not self.loaded:
            self.loaded = True
            if self.manifest is None and self.store is not False and await self.installed() is not False:
                self.use(load_cached(self.path()), kept=True)
        elif self.kept and not self.path().exists():       # the kept one went (WuxianKit removed): its tools go,
            self.use(None)                                 # and the game, when it answers, says what runs now
            self.stale = True
        if self.manifest is not None and await self.installed() is False:    # its folder went: ask (no game call)
            self.stale = True
        if ask and self.due():
            task = self.refresh()
            if wait:
                await asyncio.shield(task)
            elif self.manifest is None and self.checked is None:
                await asyncio.wait({task}, timeout=FIRST_WAIT)
        await self.local_current(wait)
        self.watch()                                       # a WuxianKit installed later is heard too
        return self.manifest

    async def list(self):
        await self.current()
        return self.listing()

    # the watch: kit.changed / kit.ready with another revision, or another UI session (a reload or a restart: WuxianKit
    # may be gone) -> read again; the clients hear when the lists changed

    def watch(self):
        if self.has_local() and (self.local_watching is None or self.local_watching.done()):
            try:
                self.local_watching = asyncio.get_running_loop().create_task(self.local_watch_loop())
            except RuntimeError:
                self.local_watching = None
        if self.watching is not None and not self.watching.done():
            return
        try:
            self.watching = asyncio.get_running_loop().create_task(self.watch_loop())
        except RuntimeError:
            self.watching = None

    def local_heard(self, events):
        """whether these events tell of other local extensions (local.changed with another revision)"""
        for e in events or []:
            if isinstance(e, dict) and e.get("topic") == "local.changed":
                if (e.get("data") or {}).get("revision") != (self.local or {}).get("revision"):
                    return True
        return False

    async def local_watch_loop(self):
        """the daemon's local.* events: local.changed with another revision -> read again (the clients hear when the
        lists changed); after the daemon was away, read again too and follow its events from now"""
        PASSIVE.set(True)
        since, lost = -1, False
        while True:
            t0 = time.monotonic()
            try:
                answer = await self.backend.addon_events(LOCAL, "local.*", since, 100, self.wait_events)
            except Exception:                              # the daemon away: try again later (not a cancel)
                answer = None
            if not isinstance(answer, dict) or "next" not in answer:
                since, lost = -1, True                      # another daemon numbers its events afresh
                await asyncio.sleep(AWAY)
                continue
            since = answer["next"]
            changed = lost or self.local_heard(answer.get("events"))
            lost = False
            if not answer.get("events") and time.monotonic() - t0 < 0.5:
                await asyncio.sleep(POLL if not self.wait_events else 1)
            if changed:
                self.local_stale = True
                try:
                    await asyncio.shield(self.local_refresh())
                except Exception as e:
                    logger.debug(f"local extensions' watch: {e!r}")

    def heard(self, events):
        """whether these events tell of another manifest"""
        for e in events or []:
            if isinstance(e, dict) and e.get("topic") in ("kit.changed", "kit.ready"):
                revision = (e.get("data") or {}).get("revision")
                if not self.manifest or revision != self.manifest.get("revision"):
                    return True
        return False

    async def watch_loop(self):
        PASSIVE.set(True)                                  # this task's calls only
        since = -1
        while True:
            t0 = time.monotonic()
            try:
                # kit.changed and kit.ready, all that heard() reads: a wait on kit.* would also have the game ring for
                # kit.dropped and kit.extension (daemon/quiet.py), and a glob rather than a list any daemon takes
                answer = await self.backend.addon_events(ADDON, "kit.[cr]*", since, 100, self.wait_events)
            except Exception:                              # the daemon away: try again later (not a cancel)
                answer = None
            if not isinstance(answer, dict) or "next" not in answer:
                await asyncio.sleep(AWAY)
                continue
            since = answer["next"]
            session, was = answer.get("session"), self.session
            if session is not None:
                self.session = session
            if not answer.get("events") and time.monotonic() - t0 < 0.5:
                await asyncio.sleep(POLL if not self.wait_events else 1)     # it did not wait: do not spin
            if self.heard(answer.get("events")) or (session is not None and was is not None and session != was):
                self.stale = True
                try:
                    await self.current(wait=True)          # tells the clients when the lists changed
                except Exception as e:
                    logger.debug(f"WuxianKit's watch: {e!r}")

    # the meta tools

    async def addons_dir(self):
        """the AddOns folder as the daemon knows the game: kept once known, asked again at most every AWAY seconds"""
        if not self.addons and (self.addons_at is None or time.monotonic() - self.addons_at > AWAY):
            self.addons_at = time.monotonic()
            try:
                self.addons = (await self.backend.status() or {}).get("addons_dir") or None
            except Exception:
                return None
        return self.addons

    def doc_of(self, addons, ext):
        return read_doc(inside(addons, ext.get("docs"), "AGENT.md")) if ext else None

    async def skills(self):
        """the skills of every docs folder (kit_skills.skill_folders, named): the manifest's apps', those of the game's
        extensions that are on, and the local extensions'"""
        await self.current()
        wanted = skill_folders(self.made, await self.addons_dir(), self.local_rows)
        found = await asyncio.to_thread(lambda: [skills_from(w[3]) for w in wanted])   # (the disk: not on the loop)
        return named(wanted, found)

    async def overview(self):
        m = await self.current()
        await self.read_rows()                             # the local extensions' states and approvals as they are now
        if not m and not self.local_exts:
            return NO_KIT
        addons = await self.addons_dir()
        hub_doc = (await asyncio.to_thread(self.doc_of, addons, self.exts.get("kit"))) if m else None   # (the disk)
        auto = await auto_of(self.backend)
        skills = await self.skills()
        return kit_docs.overview(self.made, hub_doc, self.local_rows, auto, skills)

    async def extension_doc(self, eid):
        await self.current()
        await self.read_rows()                             # a local one's state and approval as they are now
        ext = self.exts.get(eid)                           # the game's first: an id both have is the game's
        if ext is None and eid in self.local_exts:
            return await self.local_doc(self.local_exts[eid])
        if ext is None:
            raise ToolError(f"no extension {eid!r} in the game's WuxianKit or on this computer; there: "
                            f"{', '.join(dict.fromkeys([*self.exts, *self.local_exts])) or 'none'}")
        addons = await self.addons_dir()
        body = (await asyncio.to_thread(self.doc_of, addons, ext) or "").strip()   # (the disk: not on the loop)
        skills = [s for s in await self.skills() if s["ext"] is ext]
        return kit_docs.extension_doc(self.made, ext, body, skills)

    async def local_doc(self, ext):
        """a local extension's docs (kit_docs.local_doc): its AGENT.md (the path its entry gives, not while the player
        has not allowed it), its registry row, the player's approval setting and its skills"""
        eid, held_ = ext["id"], self.held(ext)
        docs = None if held_ else ext.get("docs")
        body = ((await asyncio.to_thread(read_doc, docs)) if isinstance(docs, str) and os.path.isabs(docs) else None) or ""
        row = self.local_rows.get(eid) if isinstance(self.local_rows.get(eid), dict) else {}
        auto = await auto_of(self.backend) if approval_of(row) else None
        skills = [s for s in await self.skills() if s["local"] and s["ext"]["id"] == eid]
        return kit_docs.local_doc(self.made, ext, body, row, auto, held_, skills, with_adds(ext, self.local_rows))

    async def wait(self, proposal, seconds=120):
        """the proposal once it ran, was declined or expired (FINAL), or as it is when the time is up (timeout). It
        waits for kit.proposal events; with none for ASK_EVERY s it asks the game (not while the link stands by), and
        at once when the UI session changed (a reload drops the proposals that have not run). One the game no longer
        has: state "gone", final"""
        if not isinstance(proposal, int) or isinstance(proposal, bool):
            raise ToolError("proposal: the id a Send or Change tool answered with")
        seconds = max(0.0, min(float(seconds if isinstance(seconds, (int, float)) else 120), 600.0))
        try:
            first = await self.backend.addon_events(ADDON, "kit.proposal", -1, 1, 0) or {}
            mark, session = first.get("next", -1), first.get("session")
            try:
                now = await self.kit("kit.proposal", {"id": proposal})
            except ApiError as e:
                if e.code != "call_failed":
                    raise
                now = await self.ran(proposal)            # an older one: what ran is in the history
        except ApiError as e:
            raise ToolError(f"{e.code}: {brief_error(e.message)}") from None
        if not isinstance(now, dict):
            raise ToolError(f"no proposal #{proposal} in the game: it never ran and is gone (a UI reload drops proposals "
                            "that have not run). Propose it again only if the player still wants it.")
        deadline = time.monotonic() + seconds
        while now.get("state") not in FINAL:
            left = deadline - time.monotonic()
            if left <= 0:
                return dict(now, timeout=True)
            t0 = time.monotonic()
            try:
                answer = await self.backend.addon_events(ADDON, "kit.proposal", mark, 100, min(left, ASK_EVERY)) or {}
            except ApiError as e:
                raise ToolError(f"{e.code}: {brief_error(e.message)}") from None
            mark = answer.get("next", mark)
            said = answer.get("session")
            reloaded = said is not None and session is not None and said != session
            session = said if said is not None else session
            events = answer.get("events") or []
            mine = [e.get("data") or {} for e in events if (e.get("data") or {}).get("id") == proposal]
            if mine:
                now = dict(now, **mine[-1])
                if now.get("state") in FINAL:
                    try:
                        full = await self.kit("kit.proposal", {"id": proposal})
                    except ApiError:
                        full = None
                    return full if isinstance(full, dict) and full.get("state") in FINAL else now
            elif reloaded or not events and not self.standing_by():
                try:                                       # an event may have been dropped: ask the game
                    fresh = await self.kit("kit.proposal", {"id": proposal})
                except ApiError:
                    pass
                else:
                    if not isinstance(fresh, dict):
                        return dict(now, state="gone", note="the game no longer has it: a UI reload drops proposals "
                                                             "that have not run. Propose it again only if the "
                                                             "player still wants it.")
                    if fresh.get("state"):
                        now = fresh
            if not events and now.get("state") not in FINAL and time.monotonic() - t0 < 0.5:
                await asyncio.sleep(min(1.0, max(0.0, deadline - time.monotonic())))   # nothing came at once: no spin
        return now

    async def ran(self, proposal):
        """a proposal of the history (kit.history: the last 50 that ran), done or undone; None when not there"""
        try:
            history = await self.kit("kit.history", {"limit": 50})
        except ApiError as e:                              # a WuxianKit before limit refuses the argument
            if e.code != "call_failed":
                raise
            history = await self.kit("kit.history")
        for h in history if isinstance(history, list) else []:
            if isinstance(h, dict) and h.get("id") == proposal:
                return dict(h, state="undone" if h.get("undone") else "done")
        return None

    async def propose(self, a):
        await self.current()
        steps = []
        for i, s in enumerate(a.get("steps") or []):
            if not isinstance(s, dict) or not isinstance(s.get("cap"), str):
                raise ToolError(f"steps[{i}]: {{cap, args}}")
            steps.append({"cap": self.ids.get(s["cap"], s["cap"]), "args": s.get("args") or {}})
        if not steps:
            raise ToolError("steps: at least one {cap, args}")
        body = {"steps": steps, **{k: a[k] for k in ("title", "ttl", "after") if a.get(k) is not None}}
        try:
            return await self.kit("kit.propose", body, KIT_LONG_MS)
        except ApiError as e:
            raise ToolError(f"{e.code}: {brief_error(e.message)}") from None

    async def call(self, name, arguments):
        arguments = arguments or {}
        if name == "wk_docs":
            if arguments.get("skill"):
                given = arguments.get("arguments")
                if given is not None and not isinstance(given, dict):
                    raise ToolError("arguments: an object of the skill's arguments by name, e.g. {\"hours\": 2}")
                found = await self.prompt(str(arguments["skill"]), given or {})
                if found is None:
                    raise ToolError(f"no skill {arguments['skill']!r}: wk_docs with {{}} lists them")
                words = found.messages[0].content.text
            else:
                words = await (self.extension_doc(arguments["extension"]) if arguments.get("extension") else self.overview())
            return CallToolResult(content=[TextContent(type="text", text=words)])
        row = self.rows.get(name)                          # the table says whose a tool is
        if row is not None and row["where"] == "local":    # a local extension's: no game, no WuxianKit needed
            return await self.call_local(name, row, arguments)
        later = newer(self.manifest)
        if later:                                          # a client that listed the tools before
            raise ToolError(update_note(later))
        if name == "wk_wait":
            return result(await self.wait(arguments.get("proposal"), arguments.get("seconds", 120)))
        if name == "wk_propose":
            return result(await self.propose(arguments))
        if row is None:
            self.stale = self.local_stale = True
            await self.current(wait=True)
            row = self.rows.get(name)
            if row is not None and row["where"] == "local":
                return await self.call_local(name, row, arguments)
        cap = row["cap"] if row is not None else None
        if cap is None:
            later = newer(self.manifest)
            if not later and name in self.broken:          # declared, and no tool: a name is one row's or nobody's
                raise ToolError(f"{name} is no tool: {self.broken[name]}. wk_docs lists what is not listed and why.")
            off = None if later else lab_off(self.manifest, name)
            if off:
                raise ToolError(off)
            raise ToolError(update_note(later) if later else
                            f"{name} is not available now: its extension may be off, or the game is away. Call wk_docs "
                            "to see the extensions that are on, and status to check the link.")
        try:
            answer = await self.backend.call_exposed(ADDON, cap, arguments, KIT_LONG_MS, most=ANSWER_MOST)
        except ApiError as e:
            if e.code == "call_failed" and GONE.search(e.message or ""):    # WuxianKit (or this capability) is gone
                self.stale = True
                await self.current(wait=True)              # the clients hear the new lists
                raise ToolError(f"{name} is not in the game now: WuxianKit is not running (removed, disabled, or the "
                                "UI is reloading) or its extension went off. List the tools again.") from None
            raise ToolError(f"{e.code}: {brief_error(e.message)}") from None
        return result(capability_answer(answer))

    def local_timeout(self, row):
        """the milliseconds a local capability's call waits: its row's timeout (seconds, at most 600), else
        LOCAL_TIMEOUT"""
        seconds = row.get("timeout")
        if not isinstance(seconds, (int, float)) or isinstance(seconds, bool) or seconds <= 0:
            seconds = LOCAL_TIMEOUT
        return int(min(seconds, 600) * 1000)

    async def call_local(self, name, row, arguments):
        """a local extension's tool (its row): backend.local_call; its refusal (bad_args, failed, timeout, down ...) as
        the agent reads a game call's. One the player has not approved (needs_approval) says how that is done;
        one that is gone (no_capability) has the tools read again (the clients hear of it)"""
        cap = row["cap"]
        try:
            answer = await awaited(self.backend.local_call(cap, arguments, self.local_timeout(row)))
        except ApiError as e:
            if e.code == "needs_approval":
                raise ToolError(not_approved(e)) from None
            if e.code == "no_capability":
                self.local_stale = True
                await self.local_current(wait=True)
                raise ToolError(f"{name} is not on this computer now: its local extension was turned off, removed or "
                                f"changed. List the tools again. ({e.message})") from None
            raise ToolError(f"{e.code}: {e.message}") from None
        return result(capability_answer(answer))

    # resources and prompts

    async def resources(self):
        await self.current()
        return kit_docs.resources(self.made)

    async def read(self, uri):
        text = await (self.overview() if uri == URI else self.extension_doc(uri[len(URI) + 1:]))
        return [ReadResourceContents(content=text, mime_type="text/markdown")]

    async def prompts(self):
        return [as_prompt(s) for s in await self.skills()]

    async def prompt(self, name, arguments):
        skill = next((s for s in await self.skills() if s["prompt"] == name), None)
        if skill is None:
            return None
        sections = []
        await self.read_rows(tabulate=False)               # what the local extensions add, as the registry has it now
        for eid, title, path in supplements(self.made, self.local_rows, skill["prompt"]):
            words, why = await asyncio.to_thread(read_supplement, path)
            sections.append(supplement_section(eid, title, words, why))
        return prompt_of(skill, arguments, sections)


async def awaited(value):
    """a backend method's answer, whether the method is a coroutine function (Service, HttpBackend) or a plain one"""
    return await value if asyncio.isfuture(value) or asyncio.iscoroutine(value) else value


def capability_answer(answer):
    """what a capability answered, out of the call's envelope (call_exposed's {addon, name, ok, result}, local_call's
    {result}): a tool answers with it, as wk_propose and wk_wait answer with the proposal itself"""
    return answer.get("result") if isinstance(answer, dict) and "result" in answer else answer


def result(answer):
    """a tool's answer: its JSON as text; structured, the answer itself when it is an object, else {result: answer}"""
    return CallToolResult(content=[TextContent(type="text", text=json.dumps(answer, ensure_ascii=False))],
                          structured_content=answer if isinstance(answer, dict) else {"result": answer})


async def tell_changed(mcp, changes=None):
    """the clients hear that the tools, resources and prompts changed: the ones listening (subscriptions/listen, the
    2026-07-28 wire) on the server's subscription bus, and with changes (changes.ListChanges, the server's middleware) the
    handshake-era ones by notification"""
    await (changes if changes is not None else ListChanges()).tell(mcp)


async def optional(what, coro, empty):
    """WuxianKit's part of a list: whatever goes wrong there leaves the App's own (logged, empty)"""
    try:
        return await coro
    except Exception as e:
        logger.warning(f"WuxianKit's {what} left out: {e!r}")
        return empty


def attach(mcp, backend, store=None, wait=300, changes=None, view=None):
    """mcp lists and calls WuxianKit's tools, resources and prompts beside its own (wait: as KitTools'; changes: the
    server's ListChanges, which tells the handshake-era clients too; view: the class of the view, KitTools by default,
    kit_shared.SharedKitTools for a stdio server). WuxianKit is optional: its part never breaks the App's own lists"""
    kit = (view or KitTools)(backend, store, notify=lambda: tell_changed(mcp, changes), wait=wait)
    own_tools, own_call = mcp.list_tools, mcp.call_tool
    own_resources, own_read = mcp.list_resources, mcp.read_resource
    own_prompts, own_prompt = mcp.list_prompts, mcp.get_prompt

    async def passively(what, ask, default):
        """a list the host asks for on its own (every session, at once): WuxianKit's part from a daemon that runs, never
        one started for it (kit.PASSIVE); the refreshes it starts inherit that"""
        token = PASSIVE.set(True)
        try:
            return await optional(what, ask(), default)
        finally:
            PASSIVE.reset(token)

    async def list_tools():
        return await own_tools() + await passively("tools", kit.list, [])

    async def call_tool(name, arguments, context=None):
        if name.startswith(PREFIX):
            return await kit.call(name, arguments)
        return await own_call(name, arguments, context)

    async def list_resources():
        return await own_resources() + await passively("resources", kit.resources, [])

    async def read_resource(uri, context=None):
        if str(uri) == URI or str(uri).startswith(URI + "/"):
            try:
                return await kit.read(str(uri))
            except ToolError as e:
                raise ResourceNotFoundError(str(e)) from None
        return await own_read(uri, context)

    async def list_prompts():
        return await own_prompts() + await passively("prompts", kit.prompts, [])

    async def get_prompt(name, arguments=None, context=None):
        found = await optional("prompt", kit.prompt(name, arguments), None)
        return found if found is not None else await own_prompt(name, arguments, context)

    mcp.list_tools, mcp.call_tool = list_tools, call_tool
    mcp.list_resources, mcp.read_resource = list_resources, read_resource
    mcp.list_prompts, mcp.get_prompt = list_prompts, get_prompt
    return kit
