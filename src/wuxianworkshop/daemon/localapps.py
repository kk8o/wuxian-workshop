"""The local extensions' apps in the game's WuxianKit (Service.apps): kept the same as the enabled extensions'
manifests say (reconcile_local_apps: after every kit.ready, when the link comes up with a round owed, and when the
extensions change; one kit.local.sync call where WuxianKit has it, I3), WuxianKit's /wk window told the extensions'
list (tell_roster), the apps their programs drive kept open (local/drive.py, the drive this makes), and what kit.apps
and kit.app events say of the apps: who holds the link (LinkControl) and the reactions of the apps that run.

Needs: the journal, the local host, the reactions, the kit side, the link control, the kit cache, and the service's
call_exposed / link_is_up / link_word / ui_session / soon / later (late lookups: a test's stand-in counts)."""
import asyncio
import copy
import hashlib
import json
import time

from ..local import drive as local_drive
from ..local import manifest as local_manifest
from ..local.host import WAKE_PING
from ..local.manifest import version_tuple
from ..paths import state_dir
from .api import ApiError, retrieved
from .kitcache import KIT, KIT_CALL_MS
from .kitside import KIT_MOST, NO_KIT

SYNC = "kit.local.sync"      # one round of reconciling in one call (I3; an older WuxianKit has none)
KIT_0103 = "0.10.3"          # the first WuxianKit with it, and that keeps a driven run alive itself (kit_0103; its
                             # kit.ready says the version before any manifest is read)
RECONCILE_STALE = 3600.0     # seconds after which a link that comes up reconciles the local apps again though nothing
                             # was owed (came_up): a kit.app event lost while the game could not tell it


async def extension_running(local, eid, why):
    """the Proc of a local extension once it runs (Host.ensure). The caller may go while it starts: the start goes
    on (the Future is the host's, others wait for it too)"""
    inner = asyncio.wrap_future(local.ensure(eid, why))
    inner.add_done_callback(retrieved)
    return await asyncio.shield(inner)


class LocalApps:
    def __init__(self, *, journal, local, reactor, kitside, linkctl, kit_cache, call_exposed, link_is_up, link_word,
                 ui_session, soon, later, bridge=None):
        self.journal, self.local, self.reactor, self.kitside, self.linkctl = journal, local, reactor, kitside, linkctl
        self.kit_cache, self.call_exposed, self.link_is_up, self.ui_session = kit_cache, call_exposed, link_is_up, ui_session
        self.soon, self.later = soon, later
        self.bridge = bridge or (lambda: None)   # the WoWBridge the game runs (its HELLO's version), or None
        self.drive = local_drive.Drive(self.drive_kit, self.drive_wake, link_word,     # local/drive.py: the apps
                                       note=lambda text: self.journal.add("INFO", text),   # their programs drive
                                       path=state_dir() / local_drive.FILE,
                                       usable=lambda: self.kitside.kit_outdated() is None,
                                       carried=self.carried)
        self.declaring = None                # an asyncio.Lock: one round of reconciling the local apps at a time
        self.app_memory = {}                 # app -> (our declaration, WuxianKit's of it) as JSON when they last agreed
        self.app_checked = {}                # app -> (UI session, WuxianKit's revision) in which they last agreed: no
                                             # kit.app.describe of it while both are the same
        self.reconcile_owed = True           # a round of reconcile_local_apps is owed (the daemon started, another
                                             # game process or UI session, the extensions changed while the game
                                             # could not be told, a round that did not get through): came_up
        self.reconciled = None               # (UI session, time.monotonic()) of the last round that got through
        self.app_held = {}                   # app -> the game state of its extension's addon that keeps it undeclared
        self.roster_told = None              # (UI session, the roster as JSON) WuxianKit was last told (tell_roster)
        self.roster_sent = 0                 # how many times it was told (local_option: once for a change)
        self.roster_lock = None              # an asyncio.Lock: one telling at a time
        self.sync_missing = None             # the UI session in which WuxianKit answered it has no kit.local.sync
        self.sync_known = {}                 # app -> (UI session, hash) WuxianKit said it has (same, declared): only
                                             # those go without their declaration (it keeps hashes for a UI session)
        self.ready_session = None            # the UI session whose kit.ready had its round: a second one is a new start
        self.up_session = None               # the UI session whose link came up after a round of another one (a
                                             # reload, another game process): its first kit.ready asks nothing when
                                             # that round got through and nothing was owed since
        self.apps_seen = None                # (UI session, kit.apps rows) as the last round read them, kept by kit.app
        self.reconciling = None              # the Future of the last round reconcile_later started
        self.reacting = None                 # an asyncio.Lock: the apps' own reactions are put and taken one at a time
        self.hear_rows = None                # async fn(rows): a round's kit.apps rows (LocalExt.reactions_seen)

    def came_up(self, sid):
        """(worker thread) the link came up and no kit.ready says so (Service.link_came_up): the apps are reconciled
        when a round is owed (reconcile_owed: this program's first, another game process or UI session, what was
        added, removed or turned off meanwhile), in another UI session than the last round's, or RECONCILE_STALE s
        after it; else the drive only hears that the link is up (it reads an app's status when that is not fresh),
        and WuxianKit's window is told the extensions' list when it is another (a process that started or stopped
        meanwhile: no call else). 12-03 to 12-05 a round in each of some 1,200 sessions from standby: kit.apps, a
        kit.app.describe of each app, each session longer for it"""
        last = self.reconciled
        if self.reconcile_owed or last is None or last[0] != sid or time.monotonic() - last[1] >= RECONCILE_STALE:
            if last is not None and last[0] != sid:
                self.up_session = sid        # (a reload: the kit.ready that follows may find this round enough)
            self.soon(self.reconcile_local_apps())
        else:
            self.soon(self.drive_sync("up"))
            self.roster_again()

    def app_seen_on(self, app, on):
        """(the loop) a kit.app event: the rows kit_apps answers with while standing by say it"""
        for row in self.apps_seen[1] if self.apps_seen is not None else ():
            if row.get("id") == app:
                row["on"] = on

    async def drive_kit(self, name, args):
        """(the drive) a call of the game's WuxianKit: its result. ApiError as call_exposed raises it; drive.Absent
        when the game runs no WuxianKit"""
        try:
            return ((await self.call_exposed(KIT, name, args, KIT_CALL_MS, most=KIT_MOST)) or {}).get("result")
        except ApiError as e:
            if e.code == "call_failed" and NO_KIT in str(e.message or ""):
                raise local_drive.Absent() from None
            raise

    async def drive_wake(self, eid, app, wake):
        """(the drive) a wake handed to the extension's program (Host.wake): back once it answered, however long
        that takes; meanwhile the extension is asked ping every WAKE_PING seconds (one that does not answer is
        hung: its app is driven no more)"""
        fut = asyncio.wrap_future(self.local.wake(eid, app, wake))
        fut.add_done_callback(retrieved)
        try:
            while True:
                done, _ = await asyncio.wait({fut}, timeout=WAKE_PING)
                if done:
                    return fut.result()
                await asyncio.to_thread(self.local.ping_waiting, eid)
        except asyncio.CancelledError:        # the app is driven no more: the extension is told cancel
            fut.cancel()
            raise

    async def drive_sync(self, event=None, want=None):
        """the drive told which apps to drive now: those of driver "local" whose extension's process runs
        (Host.driven), none while the game's WuxianKit is too old. event: "ready" after a kit.ready, "up" when the
        link is back or the apps were declared anew (the drive's tasks try again at once, and its kept reports go).
        want: a round's declarations (app -> (extension, declaration)): the drive keeps cursors of those only"""
        try:
            wanted = {} if self.kitside.kit_outdated() else await asyncio.to_thread(self.local.driven)
            self.drive.sync(wanted, event)
            if want is not None:
                apps = {}
                for app, (eid, _) in want.items():
                    apps.setdefault(eid, set()).add(app)
                await self.drive.declared(apps)
        except Exception as e:                # a bug: said, and the daemon goes on
            self.journal.add("INFO", f"local extensions: the apps their programs drive could not be told: {e!r}")

    def local_report(self, eid, report):
        """(an extension's reader thread) a report of an app its program drives: to the game (the drive)"""
        self.later(self.drive.report, eid, report)

    async def declare(self, eid, decl):
        """kit.app.declare of one app of a local extension: "ok"; None when not now (the game away, or it runs no
        WuxianKit); else WuxianKit's refusal, journaled"""
        if not self.link_is_up():
            return None
        try:
            await self.call_exposed(KIT, "kit.app.declare", decl, KIT_CALL_MS, most=KIT_MOST)
        except ApiError as e:
            text = str(e.message)
            if e.code != "call_failed" or NO_KIT in text:
                return None
            first = text.splitlines()[0][:300] if text else "refused"
            self.journal.add("INFO", f"local extension {eid}: WuxianKit did not take its app {decl.get('app')}: {first}")
            return first
        return "ok"

    async def app_described(self, app):
        """WuxianKit's declaration of an app now as JSON (kit.app.describe: normalized); None when it has none, or
        cannot say (the game away)"""
        try:
            answer = await self.call_exposed(KIT, "kit.app.describe", {"app": app}, KIT_CALL_MS, most=KIT_MOST)
        except ApiError:
            return None
        result = (answer or {}).get("result")
        if not isinstance(result, dict) or not isinstance(result.get("decl"), dict):
            return None
        return json.dumps(result["decl"], sort_keys=True, ensure_ascii=False)

    async def tell_roster(self, ready=False, again=False, since=None):
        """WuxianKit told the extensions added to this computer that have a local part (kit.local.set, the whole list:
        its /wk window lists them beside the game's own, as the App's 扩展 page does, each with whether its process
        runs, the game addons it brings, its options and their values: local/adds.py roster; the player changes the
        boolean, number and choice ones there, kit.local.option, local_option). It keeps the list until its UI
        reloads, so: once in each UI session (ready: its kit.ready came, it has none), and again when the list is
        another (again: now, whether or not; since: unless it was told since the roster_sent given, the list being
        the same). The game away, or one without WuxianKit: at the next round; a WuxianKit that refuses the list is
        not asked again until it is another. One at a time (roster_lock): a reconcile, a change of the extensions
        and the player's option may come together"""
        if self.roster_lock is None:
            self.roster_lock = asyncio.Lock()
        async with self.roster_lock:
            if self.kitside.kit_outdated():           # an older WuxianKit knows other fields: it is told nothing
                return
            if ready or (again and (since is None or self.roster_sent == since)):
                self.roster_told = None
            session = self.ui_session()
            roster = await asyncio.to_thread(self.local.roster)
            told = (session, json.dumps(roster, sort_keys=True, ensure_ascii=False))
            if self.roster_told == told:
                return
            try:
                await self.call_exposed(KIT, "kit.local.set", {"extensions": roster}, KIT_CALL_MS, most=KIT_MOST)
            except ApiError as e:
                text = str(e.message or "")
                if e.code != "call_failed" or NO_KIT in text:
                    return                    # the game went away, or runs no WuxianKit: at the next round
                self.journal.add("INFO", "local extensions: WuxianKit did not take their list: "
                                         + text.partition("\n")[0][:300])
            else:
                self.roster_sent += 1
            self.roster_told = told

    async def local_option(self, data):
        """WuxianKit's kit.local.option {extension, name, value}: the player changed an option of a local extension in
        the game's /wk window (only WuxianKit's core sends it; kit_event hears WuxianKit's events only). A boolean,
        number or choice is checked and set as /api/local/set sets it (the extension, when it runs, is told all of
        them); a text is changed in the App only, so it is refused. Either way WuxianKit is told the list once more
        (it shows the new value until then, and the value here after): once, also when the change itself had the
        list told (local_changed) before this got to it"""
        eid, name = data.get("extension"), data.get("name")
        sent = self.roster_sent
        try:
            await asyncio.to_thread(self.local.option_from_game, eid, name, data.get("value"))
        except ApiError as e:
            first = str(e.message or "").partition("\n")[0][:300]
            self.journal.add("INFO", f"local extension {eid}: the option {name} from /wk is not taken ({e.code}): "
                                     f"{first}")
        else:
            self.journal.add("INFO", f"local extension {eid}: the option {name} set from /wk")
        await self.tell_roster(again=True, since=sent)

    def roster_again(self):
        """(any thread) the local extensions changed (their options in the App, a description, a process that
        started or stopped): WuxianKit's /wk window told the list again when it is another, while the game is online
        now (it is told at the next kit.ready or link-up anyway; nothing opens the link for it)"""
        if self.ui_session() is not None and self.link_is_up() and not self.kitside.kit_missing:
            self.soon(self.tell_roster())

    async def reconcile_local_apps(self, ready=False):
        """WuxianKit's apps of the local extensions made what the enabled extensions' manifests say, while the game is
        online (after every kit.ready, each time the link comes up, and when an extension was added, removed, turned
        on or off, loaded or approved; the game away: when it is back). An app WuxianKit has as a local one (kit.apps: its row's
        local) that no enabled extension declares any more is forgotten (kit.app.forget: it stops, its declaration
        goes, the player's options of it stay). The others are declared (kit.app.declare) when they are new or not
        what WuxianKit has (kit.app.describe, against what it answered when it last took ours). First of all WuxianKit
        is told the extensions themselves (tell_roster: the rows its window has for them). The reactions of
        the apps that run are set; ready (a new UI session): those of the apps that do not run go, as when they
        stopped (their kit.app event may have been missed). An app a program drives that runs in the game while that
        program does not is stopped (why "extension"). Last, the drive is told which apps to keep open now
        (drive_sync). A WuxianKit older than KIT_NEEDS is told none of it (kit_outdated), and a game that runs none
        (kit_missing) is asked nothing more. An app that agreed in this UI session while WuxianKit's revision (its
        manifest's hash, the apps' declarations in it) is the same is not described again (app_checked). A round
        that did not get through (the game away, kit.apps not read) leaves one owed (reconcile_owed: link_came_up).
        A WuxianKit that takes kit.local.sync (I3) does all of it in one call, and one more with the declarations it
        lacks (sync_round); an older one gets the calls above. Either way kit.ready forgets what was agreed only while
        this UI session has had no round yet: after a reload link_came_up's round comes first, and kit.ready's then
        finds everything agreed (12-05: a reload reconciled twice, roster and every describe again); when nothing
        was owed since, it asks the game nothing at all (the rows that round read stand)"""
        if self.declaring is None:
            self.declaring = asyncio.Lock()
        try:
            async with self.declaring:
                owed = self.reconcile_owed
                self.reconcile_owed = True    # until this round gets through (one before it may have cleared it)
                session = self.ui_session()
                if session is None or not self.link_is_up():
                    return
                was = self.kitside.kit_outdated()
                await self.kitside.kit_asked()
                if self.kitside.kit_missing:
                    # no WuxianKit in this game: nothing to tell it. A call of it would only be a red line, and a
                    # notice, in the player's game (0.10.2, a player's report)
                    await self.drive_sync()
                    self.reconciled_in(session)
                    return
                old = self.kitside.kit_outdated()
                if old:
                    if old != was or ready:
                        self.journal.add("INFO", f"local extensions: the game runs WuxianKit {old['has']}, older "
                                                 f"than the {old['needs']} this 无限工坊 works with: it is told "
                                                 f"nothing of them (no list, no apps, no reports) until it is updated")
                    await self.drive_sync()
                    self.reconciled_in(session)
                    return
                fresh = ready and (self.reconciled is None or self.reconciled[0] != session
                                   or self.ready_session == session)    # (a second kit.ready: WuxianKit loaded anew)
                seen = self.apps_seen
                again = ready and not fresh and not owed and self.up_session == session and seen is not None \
                    and seen[0] == session
                if ready:
                    self.ready_session = session
                want = {}
                for eid, decl in await asyncio.to_thread(self.local.declarations):
                    if isinstance(decl, dict) and isinstance(decl.get("app"), str):
                        want.setdefault(decl["app"], (eid, decl))
                if again:
                    # the first kit.ready of a UI session whose round (the link came up) got through, nothing owed
                    # since: WuxianKit has it all, so the game is asked nothing more; the reactions of the apps that
                    # do not run go and the drive hears ready by the rows that round read (kept by kit.app). 12-05:
                    # a reload asked kit.local.sync three times
                    await self.apps_running(copy.deepcopy(seen[1]), want, True)
                    await self.drive_sync("ready", want)
                    self.reconciled_in(session)
                    return
                held = self.held_apps(want, await asyncio.to_thread(self.local.held_games))
                if self.kit_syncs(session):
                    done = await self.sync_round(session, ready, fresh, want, held)
                    if done is not None:
                        if done:
                            self.reconciled_in(session)
                        return
                await self.tell_roster(fresh)
                read = True
                try:
                    rows = await self.kitside.kit_read("kit.apps")
                except ApiError as e:         # the game went away, or it runs no WuxianKit
                    rows, read = None, e.code == "call_failed"
                if isinstance(rows, list):
                    rows = [r for r in rows if isinstance(r, dict) and isinstance(r.get("id"), str)]
                    await self.holders_from(rows, want)
                else:
                    rows = []
                await self.stop_undriven(rows, want)
                await self.hear_rows_seen(rows)
                for row in rows:
                    if not isinstance(row.get("local"), dict) or row["id"] in want:
                        continue
                    try:
                        await self.call_exposed(KIT, "kit.app.forget", {"app": row["id"]}, KIT_CALL_MS, most=KIT_MOST)
                    except ApiError as e:
                        first = str(e.message or "").partition("\n")[0][:300]
                        self.journal.add("INFO", f"local extensions: WuxianKit did not forget the app {row['id']} "
                                                 f"({e.code}): {first}")
                    else:
                        await self.forgotten(row["id"], row["local"].get("id"))
                for app in [a for a in self.app_memory if a not in want]:
                    del self.app_memory[app]
                for app in [a for a in self.app_checked if a not in want]:
                    del self.app_checked[app]
                if fresh:                     # WuxianKit began anew: what it has is looked at once more
                    self.app_checked.clear()
                revision = await self.kitside.kit_revision() if want else None
                agreed, declared = [], False
                for app, (eid, decl) in want.items():
                    if app in held:
                        continue
                    ours = json.dumps(decl, sort_keys=True, ensure_ascii=False, default=repr)
                    if revision is not None and self.app_checked.get(app) == (session, revision) \
                            and (self.app_memory.get(app) or (None,))[0] == ours:
                        agreed.append(app)    # nothing of it changed on either side since they agreed
                        continue
                    self.app_checked.pop(app, None)
                    theirs = await self.app_described(app)
                    if theirs is not None and self.app_memory.get(app) == (ours, theirs):
                        agreed.append(app)
                        continue
                    result = await self.declare(eid, decl)
                    if result is None:
                        return                # the game went away: at the next kit.ready
                    self.app_memory.pop(app, None)
                    if result == "ok":
                        declared = True
                        theirs = await self.app_described(app)
                        if theirs is not None:
                            self.app_memory[app] = (ours, theirs)
                            agreed.append(app)
                if declared:                  # the declarations made it another revision: the one they agree in
                    revision = await self.kitside.kit_revision(fresh=True)
                if revision is not None:      # the cache's manifest is looked up by the revision the round ends with
                    self.kit_cache.said(revision)
                if revision is not None and self.ui_session() == session:
                    for app in agreed:
                        self.app_checked[app] = (session, revision)
                await self.apps_running(rows, want, ready)
                await self.drive_sync("ready" if ready else "up", want)
                if read:
                    self.reconciled_in(session)
        except Exception as e:                # a bug: said, and the daemon goes on
            self.journal.add("INFO", f"local extensions: reconciling their apps failed: {e!r}")

    def held_apps(self, want, held):
        """the wanted apps that are not declared now: they hear their own extension's game addon, which is not loaded
        (held: Host.held_games); said once each, and what was agreed of them forgotten"""
        out = set()
        for app, (eid, decl) in want.items():
            state, names = held.get(eid) or (None, ())
            if any(isinstance(h, str) and h.partition(":")[0] in names for h in decl.get("hear") or []):
                if self.app_held.get(app) != state:      # said once: its row tells the player what to do
                    self.journal.add("INFO", f"local extension {eid}: its app {app} hears its own game "
                                             f"addon, which is not loaded ({state}): declared once it is")
                self.app_held[app] = state
                self.app_memory.pop(app, None)
                self.app_checked.pop(app, None)
                out.add(app)
            else:
                self.app_held.pop(app, None)
        for app in [a for a in self.app_held if a not in want]:     # (an app no extension declares any more)
            del self.app_held[app]
        return out

    async def hear_rows_seen(self, rows):
        """the rows of the round to hear_rows (the reactions' apps that run and are not needed: stopped), when set"""
        if self.hear_rows is not None:
            try:
                await self.hear_rows(rows)
            except ApiError:
                pass

    async def stop_undriven(self, rows, want):
        """kit.app.stop of each app a program drives that runs in the game while that program does not (it went
        while the game could not be told)"""
        driven = await asyncio.to_thread(self.local.driven)
        for row in rows:
            if row.get("driver") == "local" and row.get("on") is True and row["id"] in want \
                    and row["id"] not in driven:
                try:
                    await self.call_exposed(KIT, "kit.app.stop", {"app": row["id"], "why": "extension"},
                                            KIT_CALL_MS, most=KIT_MOST)
                except ApiError:              # its lease ends it
                    pass

    async def forgotten(self, app, eid=None):
        """WuxianKit forgot a local app no extension declares any more: said, what was known of it goes, it stopped"""
        whose = f"local extension {eid}: its app" if eid else "local extensions: the app"
        self.journal.add("INFO", f"{whose} {app} is no longer declared: WuxianKit forgot it")
        self.app_memory.pop(app, None)
        self.app_checked.pop(app, None)
        self.linkctl.app_titles.pop(app, None)
        await self.app_runs(app, False)

    async def apps_running(self, rows, want, ready):
        """the apps' own reactions: there while the app runs; ready (a new UI session): gone of those that do not"""
        for row in rows:
            if row["id"] in want and (row.get("on") is True or ready and row.get("on") is False):
                await self.app_runs(row["id"], row["on"], link=row.get("link"), pace=row.get("pace"))

    @staticmethod
    def sync_hash(decl):
        """an app's declaration as kit.local.sync remembers it (I3): the sha1 of its canonical JSON, 16 hex digits"""
        text = json.dumps(decl, sort_keys=True, ensure_ascii=False, separators=(",", ":"), default=repr)
        return hashlib.sha1(text.encode("utf-8")).hexdigest()[:16]

    def kit_0103(self):
        """whether the game's WuxianKit said (kit.ready) it is KIT_0103 or later: it takes kit.local.sync (I3), and it
        keeps the runs of the apps this program drives alive while WoWBridge hears the App (drive.py due)"""
        seen = self.kitside.kit_seen
        return version_tuple(seen) is not None and not local_manifest.unmet({"kit": KIT_0103}, kit=seen)

    def carried(self):
        """(drive.py due) whether the game keeps the runs of the apps this program drives alive itself while WoWBridge
        hears the App: WuxianKit 0.10.3 or later, with a WoWBridge 0.10.3 or later (its handle's Listening; the game
        keeps the WoWBridge it started with until it restarts)"""
        has = self.bridge()
        return self.kit_0103() and version_tuple(has) is not None \
            and not local_manifest.unmet({"kit": KIT_0103}, kit=has)

    def kit_syncs(self, session):
        """whether the game's WuxianKit takes kit.local.sync (I3): its kit.ready said SYNC_KIT or later, or the manifest
        known lists it; and it has not answered in this UI session that it has none (an older one, a manifest kept from
        another). The version first: a daemon that never read the manifest (its first start, 12-05) would otherwise
        reconcile the first round the older way, a dozen calls"""
        if self.sync_missing == session:
            return False
        if self.kit_0103():
            return True
        manifest = self.kitside.kit_manifest_known() or {}
        return any(isinstance(c, dict) and c.get("id") == SYNC
                   for x in manifest.get("extensions") or [] if isinstance(x, dict)
                   for c in x.get("capabilities") or [])

    async def kit_sync(self, body):
        """kit.local.sync: its answer as a dict (rows of apps that are dicts with an id)"""
        answer = ((await self.call_exposed(KIT, SYNC, body, KIT_CALL_MS, most=KIT_MOST)) or {}).get("result")
        if not isinstance(answer, dict):
            raise ApiError(400, "call_failed", f"{SYNC} answered {answer!r:.80}")
        answer["apps"] = [r for r in answer.get("apps") or [] if isinstance(r, dict) and isinstance(r.get("id"), str)]
        return answer

    async def sync_round(self, session, ready, fresh, want, held):
        """a round with kit.local.sync (I3): one call with the list of extensions (when WuxianKit was not told this
        one in this UI session) and each app's hash, the app's declaration with it unless WuxianKit said in this UI
        session that it has that hash (sync_known: it keeps them in memory, so after a reload, or for a declaration
        that changed, it would only answer need); then, when WuxianKit lacks some of them all the same (need), one
        more with their declarations. WuxianKit forgets the local apps that are in neither apps nor keep (held ones
        are kept), and answers its revision and the kit.apps rows: the holders, the reactions and the drive as an
        older one's round has them. True: it got through; False: the game went away (owed); None: this WuxianKit has
        no kit.local.sync after all (the round goes the older way)"""
        if fresh:
            self.roster_told = None
        roster = await asyncio.to_thread(self.local.roster)
        told = (session, json.dumps(roster, sort_keys=True, ensure_ascii=False))
        ours = {app: (eid, decl, self.sync_hash(decl)) for app, (eid, decl) in want.items() if app not in held}
        keep = sorted(app for app in want if app in held)
        body = {"apps": [dict(app=app, extension=eid, hash=h) if self.sync_known.get(app) == (session, h)
                         else dict(app=app, extension=eid, hash=h, decl=decl)
                         for app, (eid, decl, h) in ours.items()], "keep": keep}
        if self.roster_told != told:
            body["extensions"] = roster
        try:
            first = await self.kit_sync(body)
        except ApiError as e:
            text = str(e.message or "")
            if e.code != "call_failed" or NO_KIT in text:
                return False                  # the game went away, or runs no WuxianKit: owed
            if SYNC in text.partition("\n")[0] and ("has no" in text or "not exposed" in text):
                self.sync_missing = session   # an older WuxianKit: its calls from now on in this UI session
            else:
                self.journal.add("INFO", f"local extensions: WuxianKit did not take {SYNC}: "
                                         + text.partition("\n")[0][:300])
            return None
        if "extensions" in body:
            self.roster_told = told
            self.roster_sent += 1
        answers = [first]
        need = [app for app in first.get("need") or [] if app in ours]
        if need:
            body = {"apps": [dict(app=app, extension=ours[app][0], hash=ours[app][2], decl=ours[app][1])
                             for app in need],
                    "keep": sorted(set(keep) | (set(ours) - set(need)))}
            try:
                answers.append(await self.kit_sync(body))
            except ApiError as e:
                text = str(e.message or "")
                if e.code == "call_failed" and NO_KIT not in text:
                    self.journal.add("INFO", f"local extensions: WuxianKit did not take their apps: "
                                             + text.partition("\n")[0][:300])
                return False
        last = answers[-1]
        for app in [a for a in self.sync_known if a not in ours]:
            del self.sync_known[app]
        for a in answers:
            for key in ("same", "declared", "need", "refused"):
                for app in a.get(key) or []:
                    app = app.get("app") if isinstance(app, dict) else app
                    if isinstance(app, str) and app in ours:
                        if key in ("same", "declared"):
                            self.sync_known[app] = (session, ours[app][2])
                        else:
                            self.sync_known.pop(app, None)
            for r in a.get("refused") or []:
                if isinstance(r, dict) and r.get("app") in ours:
                    first_line = str(r.get("why") or "refused").partition("\n")[0][:300]
                    self.journal.add("INFO", f"local extension {ours[r['app']][0]}: WuxianKit did not take its app "
                                             f"{r['app']}: {first_line}")
            for app in a.get("forgot") or []:
                if isinstance(app, str) and app not in want:
                    await self.forgotten(app)
        revision = last.get("revision")
        if isinstance(revision, str) and revision:
            self.kit_cache.said(revision)     # I5: what the manifest is looked up by from now on
        rows = last["apps"]
        await self.holders_from(rows, want)
        await self.stop_undriven(rows, want)
        await self.hear_rows_seen(rows)
        await self.apps_running(rows, want, ready)
        await self.drive_sync("ready" if ready else "up", want)
        return True

    def reconciled_in(self, session):
        """a round of reconcile_local_apps got through in this UI session: none is owed until something says so"""
        self.reconcile_owed, self.reconciled = False, (session, time.monotonic())

    async def holders_from(self, rows, want=None):
        """kit.apps read (after a kit.ready, the link back, the extensions changed): the apps that hold the link made
        what it says, all of them (those that run with link "live"); the activity of the ones that run goes to the
        reactions; the titles are kept for status. want: the local declarations (app -> (extension, declaration)),
        whose titles stand in for a row without one"""
        self.apps_seen = (self.ui_session(), copy.deepcopy(rows))
        live = set()
        for app in [a for a in self.linkctl.app_titles if a not in (want or {}) and all(r["id"] != a for r in rows)]:
            del self.linkctl.app_titles[app]          # (an app the game has no more: its title went with it)
        for row in rows:
            app = row["id"]
            title = row.get("title")
            if not isinstance(title, str) or not title:
                title = ((want or {}).get(app, (None, {}))[1] or {}).get("title")
            if isinstance(title, str) and title:
                self.linkctl.app_titles[app] = title
            if row.get("on") is not True:
                continue
            if row.get("link") == "live":
                live.add(app)
            self.set_activity(app, row.get("pace"))   # None (an app without a pace): not known, forgotten
        self.linkctl.holders_are(live)

    async def app_paced(self, app, activity):
        """an app's activity changed (kit.option activity): the reactions told, in turn with its kit.app events"""
        if self.reacting is None:
            self.reacting = asyncio.Lock()
        async with self.reacting:
            self.set_activity(app, activity)

    async def app_runs(self, app, on, link=None, pace=None):
        """an app started or stopped (its kit.app event, reconcile_local_apps): while it runs the reactions its
        extension's manifest declares for it are set (Host.app_reactions; local/reactions.py app_started), owner the
        app, they hear its activity (pace), and it holds the link when it wants it live (link "live"); when it stops
        they go, with what an agent set with it as owner, and it lets go of the link. An extension whose capability a reaction calls and that never described itself is started
        first"""
        if self.reacting is None:
            self.reacting = asyncio.Lock()
        try:
            async with self.reacting:
                if not on:
                    self.linkctl.hold(app, False)
                    await self.reactor.app_stopped(app)
                    return
                self.linkctl.hold(app, link == "live")
                specs = [s for s in await asyncio.to_thread(self.local.app_reactions, app) or [] if isinstance(s, dict)]
                for cap in {s.get("call") for s in specs}:
                    found = await asyncio.to_thread(self.local.capability, cap)
                    if found is not None and found[1] is None and found[0]["enabled"] \
                            and found[0].get("described") is None:
                        try:
                            await extension_running(self.local, found[0]["id"], f"a reaction of the app {app}")
                        except ApiError:      # it cannot start: the reaction is not taken, and said below
                            pass
                problems = await self.reactor.app_started(app, specs)
                self.set_activity(app, pace)  # after app_started (a start forgets the last run's); None: not known
                for line in problems if specs else []:
                    self.journal.add("INFO", f"local extensions: {line}")
        except Exception as e:                # a bug: said, and the daemon goes on
            self.journal.add("INFO", f"local extensions: the reactions of the app {app} failed: {e!r}")

    def set_activity(self, app, activity):
        """the reactions told an app's activity now (quiet, normal, lively; None or another value: not known,
        forgotten)"""
        if isinstance(app, str):
            self.reactor.set_activity(app, activity if isinstance(activity, str) else None)

    def reconcile_later(self, answer):
        """(the loop) a round of reconcile_local_apps in the background, the answer given meanwhile with reconcile
        "pending": the round waits for the game (from standby a session opens first, seconds), and a tool or the App
        should not (12-05: extension_add answered after the whole round). The apps' rows say how it went; a round the
        game cannot take now is owed until it can"""
        self.reconcile_owed = True
        self.reconciling = self.soon(self.reconcile_local_apps())
        return dict(answer, reconcile="pending") if isinstance(answer, dict) else answer
