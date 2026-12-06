"""The lab of the game's WuxianKit (a preview): its modules, read for the App's 设置 page and for the rows of the local
extensions that declare one (Service.labside). A lab module (state, sm) is off until the player switches it on in the
game (/wk, the page 实验室); WuxianKit has no capability that flips a switch, and nothing in this program tries to: the
only thing asked of the game here is its read kit.lab.list, and only where the manifest known lists that capability
(a WuxianKit without a lab is never asked).

What was read is kept for the game's UI session it was read in (a reload or a restart forgets it; kit.changed marks it
old). The page's ask (lab) reads the game while the link is online, and on the player's 刷新; while the link stands by
it answers what is kept, so that looking at the page opens no session. The daemon reads by itself (look) only when an
enabled local extension declares a lab module, the link is online anyway, and nothing is kept of this UI session or
kit.changed came since: once, some seconds after the event, never from standby.

Needs: the kit side (its read and the manifest known), link_word / ui_session, manifest(ask): the manifest in force as
the pages' view of WuxianKit has it and whether the game is away, wanted(): whether an extension declares a module
(blocking), on_change(): the modules kept are other ones now (blocking)."""
import asyncio
import copy
import time

from ..local.validate import LAB_LIST, lab_modules
from .api import ApiError
from .kitside import KitSide

LOOK_AFTER = 3.0             # seconds after kit.ready, kit.changed or a link that came up before the daemon's own read
                             # (the round that reconciles the apps goes first; a burst of changes is one read)
STATES = ("ok", "unread", "error", "unsupported", "no_kit", "offline")


class LabSide:
    def __init__(self, *, kitside, link_word, ui_session, manifest, wanted=None, on_change=None, clock=time.time):
        self.kitside, self.link_word, self.ui_session, self.manifest = kitside, link_word, ui_session, manifest
        self.wanted = wanted or (lambda: False)
        self.on_change, self.clock = on_change, clock
        self.kept = None             # (UI session, lab_modules' rows, when) as the game last answered
        self.asked = None            # the UI session the game was last asked in (also when it did not answer)
        self.stale = False           # kit.changed came since: a module may have been switched
        self.looking = False         # a read of the daemon's own is on its way (look)
        self.reads = 0               # reads that went to the game (tests)

    @staticmethod
    def supported(manifest):
        """whether a WuxianKit manifest lists kit.lab.list (an extension that is on has it)"""
        return KitSide.kit_kind(manifest, LAB_LIST) is not None

    def known(self):
        """(any thread) the modules kept of the game's UI session now (a copy), or None: not read in it"""
        kept, sid = self.kept, self.ui_session()
        if kept is None or sid is None or kept[0] != sid:
            return None
        return copy.deepcopy(kept[1])

    def heard(self, topic):
        """(any thread) kit.ready: a login or a reload, nothing kept holds; kit.changed: what is kept may be old"""
        if topic == "kit.ready":
            self.kept, self.asked, self.stale = None, None, False
        elif topic == "kit.changed":
            self.stale = True

    async def read(self):
        """the game's modules, asked now and kept: lab_modules' rows. ApiError as the call raises it (link_down, a
        timeout, no such capability), or bad_answer when it answered no list"""
        sid = self.ui_session()
        self.asked, self.stale = sid, False
        self.reads += 1
        rows = lab_modules(await self.kitside.kit_read(LAB_LIST))
        if rows is None:
            raise ApiError(502, "bad_answer", f"{LAB_LIST} answered no list")
        before = self.known()
        self.kept = (sid if sid is not None else self.ui_session(), rows, self.clock())
        if rows != before and self.on_change is not None:
            try:
                await asyncio.to_thread(self.on_change)
            except Exception:                    # never the read's failure
                pass
        return copy.deepcopy(rows)

    def answer(self, state, modules=None, source=None, error=None):
        kept = self.kept
        return dict(state=state, modules=modules, source=source,
                    at=round(kept[2], 3) if modules is not None and kept is not None else None, error=error)

    async def lab(self, refresh=False):
        """(GET /api/lab: the 设置 page) {state, modules, source, at, error}. state: ok (modules: lab_modules' rows;
        source "game": read now, "cache": kept of this UI session, read at `at`), unread (the link stands by and
        nothing is kept of this UI session: the player's 刷新 reads), error (the game did not answer: its error says
        why; modules and source are the kept ones when there are), unsupported (the game's WuxianKit has no lab),
        no_kit (no WuxianKit known), offline (nothing reaches the game). While the link stands by the game is not
        asked unless refresh: what is kept answers. Read only: there is nothing here to switch a module with"""
        word = self.link_word()
        if word == "offline":
            return self.answer("offline")
        asked = bool(refresh) or word != "standby"
        manifest, away = await self.manifest(asked)
        if away:
            return self.answer("offline")
        if not isinstance(manifest, dict):
            return self.answer("no_kit")
        if not self.supported(manifest):
            return self.answer("unsupported")
        if asked:
            try:
                return self.answer("ok", await self.read(), "game")
            except ApiError as e:
                kept = self.known()
                return self.answer("error", kept, "cache" if kept is not None else None,
                                   error=str(e.message or e.code))
        kept = self.known()
        return self.answer("unread") if kept is None else self.answer("ok", kept, "cache")

    async def due(self):
        """whether the daemon reads by itself now: the link is online (never from standby: no session is opened for
        it), the manifest known lists kit.lab.list, the game was not asked in this UI session yet or kit.changed came
        since, and an enabled local extension declares a lab module"""
        if self.link_word() != "online":
            return False
        sid = self.ui_session()
        if sid is None or (self.asked == sid and not self.stale):
            return False
        if not self.supported(self.kitside.kit_manifest_known()):
            return False
        try:
            return bool(await asyncio.to_thread(self.wanted))
        except Exception:
            return False

    async def look(self, after=None):
        """(kit.ready, kit.changed, the link came up) the daemon's own read, when it is due, `after` seconds from now
        (default LOOK_AFTER; one at a time: what comes meanwhile is covered by it); the rows, or None when nothing
        was read"""
        if self.looking or not await self.due():
            return None
        self.looking = True
        after = LOOK_AFTER if after is None else after
        try:
            if after:
                await asyncio.sleep(after)
            if not await self.due():
                return None
            return await self.read()
        except ApiError:
            return None
        finally:
            self.looking = False
