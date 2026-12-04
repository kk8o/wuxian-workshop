"""One table for every view of WuxianKit. The daemon's own view (KitTools over the Service: /mcp's, which the pages read
too) makes the table, the docs index (the resources) and the skills (the prompts) once per (kit revision, local
extensions' state) and serves them with an etag: GET /api/kit/table (wire_of; If-None-Match answers 304 while it is the
same), wk_docs and a resource's text at POST /api/kit/docs (docs_of), a prompt at POST /api/kit/prompt (prompt_text).
The etag (etag_of) is the table's serial, the local extensions' states and approvals, whether the AddOns folder is known
(the skills' folders) and the daemon's start (BOOT): the daemon's answer to a stdio server's report says it too.

A stdio server's view (SharedKitTools) takes that table instead of making one: it asks again when a report's answer says
another etag (notice), when a call found a tool gone (refresh: the daemon's view asks the game), and at most every FRESH
seconds when a list comes; it calls the tools as KitTools does (the game's through call_exposed, the local ones through
local_call). It has no watch and does not ask the game: the daemon's view hears the game's events. A daemon without the
endpoint (an older one: 404 / 405) or a client without the request: the stdio view builds its own, as before. While the
daemon is away, the manifest kept on disk stands, as with KitTools."""
import asyncio
import hashlib
import logging
import os
import time

from mcp.server.mcpserver.exceptions import ToolError
from mcp_types import GetPromptResult, Prompt, PromptMessage, Resource, TextContent

from . import kit_docs
from .kit import AWAY, FIRST_WAIT, PASSIVE, KitTools, load_cached
from .kit_skills import as_prompt, held
from .kit_table import Table, dumped
from ..daemon.api import ApiError

logger = logging.getLogger("wuxian.mcp")

BOOT = os.urandom(6).hex()                  # this process's start: another daemon numbers its tables afresh


# the daemon's side

def etag_of(view):
    """the etag of a view's table as it is now (sync: the report's answer says it)"""
    made = view.made
    states = tuple((r["tool"], r.get("state")) for r in made.table if r["where"] == "local")
    allowed = tuple(sorted((eid, held(e, view.local_rows)) for eid, e in made.local_exts.items()))
    key = repr((BOOT, made.serial, states, allowed, bool(view.addons)))
    return hashlib.sha1(key.encode("utf-8")).hexdigest()[:20]


async def wire_of(view, refresh=False):
    """the shared table: {etag, table (Table.to_wire), resources, prompts}, made once per etag (view.wire keeps the
    last). refresh: the view asks the game and the local extensions first (a stdio call found a tool gone)"""
    if refresh:
        view.stale = view.local_stale = True
    await view.current(wait=refresh)
    wire = getattr(view, "wire", None)
    for _ in range(3):                                 # what changed while the skills were read: made again
        etag = etag_of(view)
        if wire is not None and wire["etag"] == etag:
            return wire
        made = view.made
        skills = await view.skills()
        wire = dict(etag=etag, table=made.to_wire(), resources=dumped(kit_docs.resources(made)),
                    prompts=dumped([as_prompt(s) for s in skills]))
        view.wire = wire
    return wire


async def docs_of(view, extension=None, skill=None, arguments=None):
    """wk_docs as the daemon's view gives it: {text}; ApiError not_found (no such extension or skill) or bad_args"""
    if arguments is not None and not isinstance(arguments, dict):
        raise ApiError(400, "bad_args", "arguments: an object of the skill's arguments by name, e.g. {\"hours\": 2}")
    ask = {k: v for k, v in (("extension", extension), ("skill", skill), ("arguments", arguments)) if v}
    try:
        result = await view.call("wk_docs", ask)
    except ToolError as e:
        raise ApiError(404, "not_found", str(e)) from None
    return dict(text=result.content[0].text)


async def prompt_text(view, name, arguments=None):
    """a skill as a prompt, as the daemon's view fills it in: {description, text}; ApiError not_found"""
    if not isinstance(name, str) or not name:
        raise ApiError(400, "bad_args", "name: a skill's name")
    found = await view.prompt(name, arguments if isinstance(arguments, dict) else {})
    if found is None:
        raise ApiError(404, "not_found", f"no skill {name!r}")
    return dict(description=found.description, text=found.messages[0].content.text)


# a stdio server's side

class SharedKitTools(KitTools):
    """KitTools over HttpBackend that takes the daemon's table (the module's doc). shared: True once the daemon gave
    one, False when it cannot (an older daemon: this view is KitTools from then on), None before it is known"""
    FRESH = 20.0                    # seconds a table answers for when a list comes (then a 304 at most)

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.shared, self.etag, self.fetched, self.fetching, self.noticed = None, None, None, None, False
        self.stale = self.local_stale = False          # here: the daemon's view asks the game first (refresh)
        self.loop, self.known_resources, self.known_prompts = None, [], []

    def signature(self):
        return super().signature(), self.etag          # (the resources and prompts change with it too)

    def shared_due(self):
        return (self.stale or self.local_stale or self.noticed or self.fetched is None
                or time.monotonic() - self.fetched > (AWAY if self.away else self.FRESH))

    def refetch(self):
        """the fetch in flight, or a new one: a task every caller shares"""
        if self.fetching is None or self.fetching.done():
            self.fetching = asyncio.get_running_loop().create_task(self.fetch())
        return self.fetching

    async def fetch(self):
        """the daemon's table when it is another (the etag); the clients hear when the lists changed"""
        before = self.signature()
        refresh = self.stale or self.local_stale
        self.stale = self.local_stale = self.noticed = False
        try:
            wire = await self.backend.kit_table(self.etag, refresh)
        except AttributeError:                         # a client without the request (a stand-in): built here
            self.shared = False
            return
        except ApiError as e:
            if e.status in (404, 405):                 # an older daemon: this process builds its own view
                logger.info("the daemon serves no shared WuxianKit table: this server builds its own")
                self.shared = False
                return
            self.away_now(refresh, e)
            return
        except Exception as e:
            self.away_now(refresh, e)
            return
        if wire is not None:                           # None: the same etag (304)
            try:
                self.take(wire)
            except (KeyError, TypeError, ValueError) as e:
                self.away_now(refresh, e)
                return
        self.shared, self.away, self.fetched = True, False, time.monotonic()
        await self.tell(before)

    def away_now(self, refresh, why):
        """the daemon away (or its answer unread): asked again AWAY seconds later; the kept manifest stands meanwhile"""
        logger.debug(f"the daemon's WuxianKit table not read now: {why!r}")
        self.away, self.fetched = True, time.monotonic()
        self.stale = self.stale or refresh
        if not self.loaded:
            self.loaded = True
            if self.store is not False:
                self.use(load_cached(self.path()), kept=True)

    def take(self, wire):
        made = Table.from_wire(wire["table"])
        resources = [Resource.model_validate(r) for r in wire["resources"]]
        prompts = [Prompt.model_validate(p) for p in wire["prompts"]]
        self.adopt(made)
        self.known_resources, self.known_prompts = resources, prompts
        self.etag, self.loaded, self.kept = wire["etag"], True, False
        self.take_rules(made.manifest)

    def notice(self, etag):
        """(any thread) the etag of the daemon's table as a report's answer said it: another one is fetched, passively
        (it never starts a daemon)"""
        loop = self.loop
        if self.shared is not True or not isinstance(etag, str) or etag == self.etag or loop is None:
            return

        def kick():
            self.noticed = True
            token = PASSIVE.set(True)
            try:
                self.refetch()
            finally:
                PASSIVE.reset(token)
        try:
            loop.call_soon_threadsafe(kick)
        except RuntimeError:                           # the loop has closed
            pass

    async def current(self, wait=False, ask=True):
        if self.shared is False:
            return await super().current(wait, ask)
        self.loop = asyncio.get_running_loop()
        if ask and self.shared_due():
            task = self.refetch()
            if wait:
                await asyncio.shield(task)
            elif self.shared is None:                  # nothing known yet: a while at most
                await asyncio.wait({task}, timeout=FIRST_WAIT)
        if self.shared is False:                       # learned now: built here from now on
            return await super().current(wait, ask)
        return self.manifest

    async def local_current(self, wait=False):
        if self.shared is False:
            return await super().local_current(wait)
        await self.current(wait=wait)

    def watch(self):
        if self.shared is False:
            super().watch()

    async def uses_shared(self):
        await self.current()
        return self.shared is True

    async def docs(self, **ask):
        try:
            answer = await self.backend.kit_docs(**ask)
        except ApiError as e:
            raise ToolError(e.message if e.code in ("not_found", "bad_args") else f"{e.code}: {e.message}") from None
        return answer.get("text") or ""

    async def overview(self):
        return await self.docs() if await self.uses_shared() else await super().overview()

    async def extension_doc(self, eid):
        return await self.docs(extension=eid) if await self.uses_shared() else await super().extension_doc(eid)

    async def resources(self):
        return list(self.known_resources) if await self.uses_shared() else await super().resources()

    async def prompts(self):
        return list(self.known_prompts) if await self.uses_shared() else await super().prompts()

    async def prompt(self, name, arguments):
        if not await self.uses_shared():
            return await super().prompt(name, arguments)
        try:
            answer = await self.backend.kit_prompt(name, arguments or {})
        except ApiError as e:
            if e.status == 404:
                return None
            raise
        words = TextContent(type="text", text=answer["text"])
        return GetPromptResult(description=answer.get("description"), messages=[PromptMessage(role="user", content=words)])
