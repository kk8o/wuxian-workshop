"""The local extensions as the clients use them (Service.localext; local/host.py runs them): their capabilities called
(local_call, also the game's WuxianKit's see / keep / point ones), the extension_* operations of the HTTP routes and
MCP tools, the host's calls back (an item of a source, a call an extension makes), and the reactions (local/reactions.py)
with the temporary app "reactions" (and its shares, reactions_2, ...) through which they hear the game, and so do the
extensions that hear while they run (their hears, the SDK's @ext.on: the engine's listeners, Host.hearing and
Host.heard).

Needs: the journal, the local host, the notes, the reactions, the local apps (their reconcile and drive), the kit side,
Agent 接入 (the page's view of WuxianKit), and the service's call_exposed / link_is_up / load / soon (late lookups), the
AddOns folder (game_addons_known) and a getter of the extension_approval setting."""
import asyncio
import json
import re
import time
from pathlib import Path

from .. import scaffold
from ..agent import lint
from ..local import gameside as local_gameside
from ..local import home as local_home
from ..local import manifest as local_manifest
from ..local.host import call_error
from ..local.reactions import HEAR_APP, HEAR_APPS, ReactionError, catalog_of, kinds_of, plan_hears
from .api import ApiError, retrieved, timeout_seconds
from .kitcache import KIT, KIT_CALL_MS
from .kitside import KIT_MOST
from .localapps import extension_running
from .notes import REASONS

LOCAL = "local"              # the addon name of the local extensions' events in the journal
REACTIONS_APP = HEAR_APP     # the temporary app through which the reactions hear the game
REACTIONS_APPS = HEAR_APPS   # it and its shares when what they hear is over one app's limit (plan_hears)
REACTIONS_MINUTES = 720
ALLOWED_KINDS = ("see", "keep", "point")   # what local_call calls (say and do are proposals: a later step)
MAX_CHAIN = 4                # hops of a call's caller.chain: one more is a loop (capabilities calling each other)
CALL_TIMEOUT = 30.0          # seconds a capability has that declares no timeout (and a call of the game's)
WAIT_MAX = 600.0             # seconds extension_wait waits at most
WAIT_STEP = 2.0              # seconds between its looks at the extension's row


class LocalExt:
    def __init__(self, *, journal, local, notes, reactor, apps, kitside, access, call_exposed, link_is_up, load, soon,
                 addons, approval):
        self.journal, self.local, self.notes, self.reactor = journal, local, notes, reactor
        self.apps, self.kitside, self.access = apps, kitside, access
        self.call_exposed, self.link_is_up, self.load, self.soon = call_exposed, link_is_up, load, soon
        self.game_addons_known, self.approval = addons, approval
        self.reaction_hears = []             # the game sources the reactions hear (their temporary app's hear)
        self.reactions_open = {}             # {app: its hear} of those apps opened in this UI session
        self.reactions_owed = False          # what they hear changed while the game could not be told
        self.reactions_again = False         # reactions_hear_again asked while one runs: one more after it
        self.reactions_again_runs = False

    def extension_state(self, eid):
        """(any thread) a local extension's state now (off, stopped, starting, running, ...), None when not there"""
        try:
            return self.local.get(eid)["state"]
        except ApiError:
            return None

    def local_event(self, eid, item):
        """(an extension's reader thread) an item of one of its sources: an event of the addon "local" in the journal
        (topic <extension>.<source>), and the reactions hear it"""
        self.journal.add("EVENT", json.dumps({"a": LOCAL, "t": item["kind"], "d": item}, ensure_ascii=False))
        self.soon(self.reactor.item(item))

    def extension_calls(self, eid, cap, args, chain=None):
        """(an extension's reader thread) its call {cap, args}: a Future of the result (ApiError as local_call's).
        chain: the caller chain of the call it is serving, which this call goes on (one hop longer: local_call ends
        a chain of more than MAX_CHAIN hops as a loop)"""
        caller = {"by": "extension", "id": eid, "chain": [x for x in chain or [] if isinstance(x, str)] + [f"ext:{eid}"]}

        async def value():
            return (await self.local_call(cap, args, caller=caller))["result"]
        fut = self.soon(value())
        if fut is None:
            raise ApiError(503, "stopping", "the daemon is shutting down")
        return fut

    def cap_kind(self, cap):
        """see / keep / point / say / do of a capability, a local extension's or the game's WuxianKit's; None"""
        kind = self.local.kind_of(cap)
        if kind is not None:
            return kind
        return self.kitside.kit_kind(self.kitside.kit_manifest_known(), cap)

    @staticmethod
    def local_error(e, cap):
        """the ApiError of a local capability's call that failed (or whose extension did not start), its code one of
        the protocol's reasons (notes.REASONS): the extension's busy and cancelled answers, call_error's, the host's
        needs_approval as it is; whatever else keeps the extension from running (off, stopped, a bad command, the
        daemon stopping, ...) is down"""
        if not isinstance(e, ApiError):
            code = getattr(e, "code", None)
            if code == 2:
                return ApiError(429, "busy", f"{cap}: {e.message}")
            if code == 3:
                return ApiError(499, "cancelled", f"{cap}: {e.message}")
            e = call_error(e, cap)
        if e.code in REASONS:
            return e
        return ApiError(503, "down", str(e.message), **e.extra)

    async def local_call(self, cap, args=None, timeout_ms=None, caller=None):
        """a capability called: a local extension's (started when it does not run: the start is not the call's time),
        else the game's WuxianKit's (see, keep or point only: say and do are proposals, a later step). It has
        timeout_ms when given, else the timeout it declared (CALL_TIMEOUT without one, and for the game's): a local
        extension is told that deadline, told when the time is over (and asked whether it still lives) and when the
        caller went (this coroutine cancelled). caller: who calls ({by, app?, id?, chain?}; default by "agent");
        its chain is the hops the call came by, more than MAX_CHAIN is a loop.
        {result}; ApiError with one of the protocol's reasons as its code (notes.REASONS): no_capability, bad_args,
        failed, timeout, busy, cancelled, down (it cannot start: why, with the end of its output; for the game's: the
        game is not online), needs_approval (the player has not allowed its command yet), not_allowed (a say or do),
        loop; bad_request when the request itself is wrong"""
        if not isinstance(cap, str) or not re.match(r"^[a-z][a-z0-9_]*\.[a-z0-9_.]+\Z", cap):
            raise ApiError(400, "bad_request", "cap: a capability id, <extension>.<name> (voice.say, sense.bags)")
        if args is not None and not isinstance(args, dict):
            raise ApiError(400, "bad_args", f"{cap}: args is an object of its arguments by name")
        seconds = None if timeout_ms is None else timeout_seconds(timeout_ms, None)
        caller = dict(caller) if isinstance(caller, dict) else {"by": "agent"}
        chain = caller.get("chain")
        if chain is not None:
            if not isinstance(chain, list) or not all(isinstance(x, str) for x in chain):
                raise ApiError(400, "bad_request", "caller.chain: a list of texts (the hops the call came by)")
            if len(chain) > MAX_CHAIN:
                raise ApiError(409, "loop", f"{cap}: the call came by more than {MAX_CHAIN} hops "
                                            f"({' > '.join(chain)}): capabilities that call each other in a circle")
        found = await asyncio.to_thread(self.local.capability, cap)
        if found is not None:
            entry, described = found
            eid = entry["id"]
            if not entry["enabled"]:
                raise ApiError(404, "no_capability", f"{cap}: the local extension {eid} is off (extension_set turns it "
                                                     f"on)")
            if described is None and entry.get("described") is not None:
                raise ApiError(404, "no_capability", self.no_such(eid, entry))
            try:
                proc = await extension_running(self.local, eid, f"a call of {cap}")
            except ApiError as e:
                raise self.local_error(e, cap) from None
            if described is None:                          # it had not described itself before this start
                found = await asyncio.to_thread(self.local.capability, cap)
                described = found[1] if found else None
                if described is None:
                    raise ApiError(404, "no_capability", self.no_such(eid, found[0] if found else entry))
            limit = seconds if seconds is not None else float(described.get("timeout") or CALL_TIMEOUT)
            fut = self.local.call(proc, described["name"], args, caller, deadline_ms=int(limit * 1000))
            waiter = asyncio.wrap_future(fut)
            waiter.add_done_callback(retrieved)
            try:
                done, _ = await asyncio.wait({waiter}, timeout=limit)
            except asyncio.CancelledError:                 # the caller went: the extension is told
                self.local.cancel_call(proc, fut)
                raise
            if not done:
                self.local.cancel_call(proc, fut, ping=True)
                raise ApiError(504, "timeout", f"{cap} did not answer within {limit:g} s (extension_logs shows what "
                                               f"it did)")
            if waiter.cancelled():
                raise ApiError(499, "cancelled", f"{cap}: the call was cancelled")
            error = waiter.exception()
            if error is not None:
                raise self.local_error(error, cap) from None
            return dict(result=waiter.result())
        manifest = self.kitside.kit_manifest_known()
        kind = self.kitside.kit_kind(manifest, cap)
        if kind is None and self.link_is_up():
            try:
                view = await self.access.page_kit()
                manifest = await view.current(wait=True)
            except Exception:
                manifest = None
            kind = self.kitside.kit_kind(manifest, cap)
        if kind is None:
            raise ApiError(404, "no_capability", f"no capability {cap}: no local extension has it (local_extensions "
                                                 f"lists them), and the game's WuxianKit has no extension that is on "
                                                 f"with it (or the game is not online)")
        if kind not in ALLOWED_KINDS:
            raise ApiError(403, "not_allowed", f"{cap} is a {kind} capability: a proposal the player confirms; only see, "
                                               f"keep and point capabilities can be called this way")
        try:
            answer = await self.call_exposed(KIT, cap, args, int((seconds or CALL_TIMEOUT) * 1000), most=KIT_MOST)
        except ApiError as e:
            if e.code == "call_failed":
                first, _, rest = str(e.message or "").partition("\n")
                raise ApiError(422, "failed", f"{cap}: {first}") from None
            if e.code == "timeout":
                raise ApiError(504, "timeout", f"{cap}: {e.message}") from None
            raise ApiError(503, "down", f"{cap}: the game is not online ({e.code}: {e.message})") from None
        return dict(result=(answer or {}).get("result"))

    @staticmethod
    def no_such(eid, entry):
        names = [c["id"] for c in ((entry or {}).get("described") or {}).get("capabilities") or []]
        return f"the local extension {eid} has no such capability (it has: {', '.join(names) or 'none'})"

    async def local_extensions(self):
        """{revision, extensions: [row]} (local/host.py Host.row)"""
        return await asyncio.to_thread(self.local.listing)

    async def local_manifest(self):
        """{revision, extensions}: the enabled local extensions as WuxianKit's manifest lists an extension (mcp/kit.py
        renders them as it renders the game's)"""
        return await asyncio.to_thread(self.local.manifest_entries)

    async def extension_add(self, path, replace=False, sha256=None, made=None):
        """registers a local extension by its folder (or its wuxian-extension.json): its row; its apps are told to
        WuxianKit now while the game is online (reconcile_local_apps). Where the setting asks nobody
        (extension_approval "auto"), one that starts on use is started here once, only to learn what it can do
        (Host.describe): its tools and options are there before its first call. Else that is done when the player
        allows its command (extension_approve). path may be a package (.zip) instead: it is installed into the
        extensions folder: its row with package {file, replaced}; that one always waits for the player. Over the
        version there only with replace true (the player said so): without it needs_replace (409) answers old, new,
        changes and same, and nothing is touched (Host.add_package). sha256 (with replace): the package that was
        compared, new.package.sha256 of that answer; another file there by now answers changed (409). made
        (new_extension): the folder its template was written to, which takes the place path (Host.add)"""
        row = await asyncio.to_thread(self.local.add, path, replace, sha256, made)
        self.notes.forgive(row["id"])                      # (a package over the version there: its notes are tried anew)
        if self.approval() == "auto" and row.get("enabled") and row.get("start") == "use" \
                and row.get("allowed") and not row.get("error") and row.get("where") != "game":
            self.local.describe(row["id"]).add_done_callback(retrieved)   # in the background: its row says how it went
        return self.apps.reconcile_later(row)

    async def extension_remove(self, id):
        """stops a local extension and takes it off the registry: {removed, id, path, kept, addons}. A linked one's
        folder stays, one in the extensions folder goes to its .removed (kept), its game addons go out of the game's
        AddOns (addons); WuxianKit forgets its apps, now while the game is online, else at its next kit.ready"""
        res = await asyncio.to_thread(self.local.remove, id)
        self.notes.forgive(id)
        self.apps.drive.forget(res.get("id") or id)      # where its apps' wakes got, its reports not sent yet
        return self.apps.reconcile_later(res)

    async def extension_load(self, id):
        """checks a local extension and (re)starts it: {row, check, addons, restart, hint} (its game addons are
        installed first where the game has none or another version); its apps are made what its manifest says now.
        One in the game only has no process: its addons are installed and, while the game is online, run there now
        (loaded: [{folder, ok, error, check}], as `load` does it), and its row says how the game lists it then. Its
        Lua is checked before anything is installed: a syntax error leaves the game's AddOns as it was (422
        check_failed, as `load` answers it; the findings in the error's `addons`)"""
        before = await asyncio.to_thread(self.local.get, id)
        if before.get("where") == "game" and before.get("enabled"):
            found = (await self.extension_check(before["id"])).get("addons") or []
            bad = [(a, f) for a in found for f in a["errors"] if f.get("code") in ("syntax", "unreadable")]
            if bad:
                (a, f), more = bad[0], len(bad) - 1
                at = f"{a['folder']}/{f['file']}:{f['line']}: " if f.get("file") else f"{a['folder']}: "
                raise ApiError(422, "check_failed", f"extension_load {before['id']}: nothing installed, {at}{f['message']}"
                                                    + (f" ({f['hint']})" if f.get("hint") else "")
                                                    + (f"; {more} more of the kind: extension_check lists them"
                                                       if more else ""), addons=found)
        res = await asyncio.to_thread(self.local.load_, id)
        row = res["row"]
        self.notes.forgive(row["id"])         # loaded again: its notes are tried at once
        res = self.apps.reconcile_later(res)
        if row.get("where") == "game":
            res["loaded"] = await self.game_loaded(res.get("addons") or [])
            res["row"] = await self.extension_waiting(row["id"], fresh=bool(res["loaded"]))
            if res.get("restart") and res["loaded"] and all(x["ok"] for x in res["loaded"]):
                res["hint"] = "; ".join(x for x in (res.get("hint"), "its files ran in the running game just now "
                                                    "(loaded): list the tools again, its wk_ tools may be there; the "
                                                    "game itself takes a new addon or new files only when it starts")
                                        if x)
        return res

    async def game_loaded(self, addons):
        """(extension_load) the addons of an extension in the game only run in the running game now, each as `load
        <folder>` does it: [{folder, ok, error: the first one, or None, check: the findings of its check}]; [] while
        the game is not online. Only those that are in AddOns as the extension has them"""
        if not self.link_is_up():
            return []
        out = []
        for a in addons:
            if a.get("state") not in ("installed", "current"):
                continue
            try:
                done = await self.load(a["folder"], mode="addon")
            except ApiError as e:
                out.append(dict(folder=a["folder"], ok=False, error=e.message, check=e.extra.get("check")))
                continue
            bad = next((f for f in done["files"] if not f["ok"]), None)
            out.append(dict(folder=a["folder"], ok=bool(done["ok"]),
                            error=f"{bad['file']}: {bad['error']}" if bad else None, check=done.get("check")))
        return out

    async def extension_waiting(self, id, fresh=False):
        """(extension_wait, extension_load) a local extension's row with its game half as the game lists it now: when
        it has one and the link is up, the view of WuxianKit is brought up to date first (what kit.changed told it
        is read; fresh: the game is asked whatever was heard)"""
        row = await asyncio.to_thread(self.local.get, id)
        if row.get("game") is None or not self.link_is_up():
            return row
        try:
            view = await self.access.page_kit()
            if fresh:
                view.stale = True
            await asyncio.wait_for(view.current(wait=True), 15)
        except Exception:                     # the game went away meanwhile: the row says what is known
            pass
        return await asyncio.to_thread(self.local.get, id)

    async def extension_wait(self, id, seconds=120):
        """waits for what only the player can do before a local extension works (its row's player): {row, was,
        timeout}. was: the row's player when the wait began (None: nothing to wait for, answered at once); it ends
        when that is done (the row's player is then the next thing, or None), or after seconds (WAIT_MAX at most):
        timeout true. A game that is restarted goes away first: after restart_game, start_game is the same wait.
        update (game.state outdated: WuxianKit did not load its game half for its version) is settled, answered at
        once: nothing ends it but a new version of the extension or of WuxianKit, and a restart after that"""
        if isinstance(seconds, bool) or not isinstance(seconds, (int, float)) or seconds != seconds or seconds < 0:
            raise ApiError(400, "bad_request", f"seconds: how long to wait, 0 to {WAIT_MAX:g}")
        end = time.monotonic() + min(float(seconds), WAIT_MAX)
        row = await self.extension_waiting(id)
        was = row.get("player")
        if was is None or was.get("action") == "update":
            return dict(row=row, was=was, timeout=False)
        same = {was["action"]} | ({"start_game"} if was["action"] == "restart_game" else set())
        while True:
            left = end - time.monotonic()
            if left <= 0:
                return dict(row=row, was=was, timeout=True)
            await asyncio.sleep(min(WAIT_STEP, left))
            row = await self.extension_waiting(id)
            if (row.get("player") or {}).get("action") not in same:
                return dict(row=row, was=was, timeout=False)

    async def extension_approve(self, id, fingerprint=None):
        """the player allows a local extension's command to run (Host.approve; as it is now: a changed command asks
        again). fingerprint: the row's and the summary's, as the player saw them: when the extension is something
        else by now the answer is changed (409) and nothing is approved. Its row, with installed: what became of
        its game addons, which go into the game's AddOns with the
        yes (None: nothing was tried; {ok: true, addons, restart, hint}; {ok: false, code, message, addons}). The
        host starts it then: for good when it starts with 无限工坊 (start "workshop"), else,
        when it never said what it can do, only to learn that; its apps are declared"""
        row = await asyncio.to_thread(self.local.approve, id, "player", fingerprint)
        eid = row["id"]
        self.notes.forgive(eid)
        return self.apps.reconcile_later(dict(await asyncio.to_thread(self.local.get, eid), installed=row.get("installed")))

    async def extension_stop(self, id):
        """stops a local extension (shutdown, then its process tree): its row. One in the game only has no process:
        its row with stopped false and a note"""
        row = await asyncio.to_thread(self.local.stop, id)
        if row.get("where") == "game":
            row = dict(row, stopped=False, note="it is in the game only and has no process to stop: the player turns "
                                                "it off in the game (/wk), extension_set {\"enabled\": false} makes "
                                                "the workshop leave it alone, extension_remove takes its addons out")
        return row

    async def extension_set(self, id, enabled=None, options=None):
        """turns a local extension on or off, and sets some of its options: its row. On: its apps are declared; off:
        WuxianKit forgets them (now while the game is online, else at its next kit.ready)"""
        row = await asyncio.to_thread(self.local.set, id, enabled, options)
        if enabled is not None:
            self.notes.forgive(row["id"])
            return self.apps.reconcile_later(row)
        return row

    async def extension_check(self, id):
        """a local extension (an id, or the full path of a folder) checked without touching its running process:
        {ok, problems, capabilities, tests?}. One in the game only: its manifest and each of its addons' sources
        checked as `check` checks an addon (agent/lint.py; nothing is asked of the game): addons [{folder, path,
        ok, errors, warnings}], ok false when one has errors"""
        res = await asyncio.to_thread(self.local.check, id)
        if res.get("where") == "game":
            for a in res.get("addons") or []:
                try:
                    report = await asyncio.to_thread(lint.check, a["path"], self.game_addons_known())
                    a.update(ok=not report["errors"], errors=report["errors"], warnings=report["warnings"])
                except (lint.LintError, OSError) as e:
                    a.update(ok=False, errors=[dict(file="", line=0, code="unreadable", message=str(e), hint="")],
                             warnings=[])
            res["ok"] = bool(res["ok"]) and all(a["ok"] for a in res.get("addons") or [])
        return res

    async def extension_logs(self, id, since=0, limit=200):
        """a local extension's output by line: {lines: [{n, text}], next, total, reset, cut, row}"""
        return await asyncio.to_thread(self.local.logs, id, since, limit)

    async def extension_pack(self, id, to=None):
        """a local extension's folder as a package, one .zip another computer's extension_add takes (Host.pack):
        {id, version, file, size, files, unpacked, sha256, skipped, summary, warnings}; summary: what whoever gets
        it will see of it, warnings: what to look at before it is sent. to: a folder or the .zip's path (a full
        path); not given: %WUXIAN_HOME%\\packages"""
        return await asyncio.to_thread(self.local.pack, id, to)

    async def extension_summary(self, id=None, path=None):
        """the facts of an extension before it is approved, shared or replaced (Host.summary, local/summary.py): of a
        registered one (id), or of what lies at a full path: a package (.zip; nothing is installed), an extension's
        folder, an addon folder in the game's AddOns that gives WuxianKit an extension"""
        if id is None and path is None:
            raise ApiError(400, "bad_request", "id: a registered extension, or path: the full path of a package, an "
                                               "extension's folder or a game addon's folder")
        return await asyncio.to_thread(self.local.summary, id, path)

    async def extension_install(self, id, replace=None):
        """a local extension's game addons put into the game's AddOns now (Host.install): {id, addons, restart,
        hint}. replace: [{folder, there}], the folders of an addon's name that are not the extension's and are
        replaced (the player's 替换), each only while the version it says is still there; not given: none"""
        if local_gameside.replace_list(replace) is None:
            raise ApiError(400, "bad_request", "replace: the folders in the game's AddOns to replace, [{folder, there}] "
                                               "(there: the version the folder says now, or null)")
        return await asyncio.to_thread(self.local.install, id, replace)

    async def new_extension(self, id, title=None, folder=None, addon=None, where=None):
        """a new local extension from the template (scaffold.new_extension_files) in folder (default
        %WUXIAN_HOME%\\extensions\\<id>; new or empty), registered: {row, files, guide}. addon (a folder name): it
        brings a game half too, addons/<addon> (a WuxianKit extension <id>_game), which extension_load installs.
        where (scaffold.extension_where): game (in the game only: the WuxianKit extension <id> in addons/<addon>, no
        process; it is used at once, as an addon new_addon makes), local or both; None: both with an addon, else
        local"""
        if addon is not None and (not isinstance(addon, str) or not addon.strip()):
            raise ApiError(400, "bad_request", "addon: the folder name of the extension's game addon (WuxianVoice)")
        addon = addon.strip() if addon else None
        if where is not None and not isinstance(where, str):
            raise ApiError(400, "bad_request", "where: game, local or both")
        try:
            where, addon = scaffold.extension_where(id, addon, where)
        except scaffold.ScaffoldError as e:
            raise ApiError(400, getattr(e, "code", "bad_request"), str(e)) from None
        taken = self.local.taken_ids()
        bad = local_manifest.id_problem(id, taken=local_manifest.not_own(taken, [addon]) if where == "game" else taken)
        if bad:
            raise ApiError(400, "bad_request", f"id: {bad['message']}: {bad['hint']}")
        if title is not None and not isinstance(title, str):
            raise ApiError(400, "bad_request", "title: text")
        if folder is None or (isinstance(folder, str) and not folder.strip()):
            from ..paths import home
            path = home() / "extensions" / id
        elif not isinstance(folder, str) or not Path(folder.strip()).is_absolute():
            raise ApiError(400, "bad_request", "folder: the full path of the new extension's folder (new or empty)")
        else:
            path = Path(folder.strip())
        if path.exists() and (not path.is_dir() or any(path.iterdir())):
            raise ApiError(409, "folder_not_empty", f"{path} is not empty: give another folder, or extension_add an "
                                                    f"extension that is there")
        make = getattr(scaffold, "new_extension_files", None)
        if make is None:
            raise ApiError(501, "not_available", "this build of 无限工坊 has no extension template "
                                                 "(scaffold.new_extension_files)")
        # right in the extensions' home folder, discover() would find the template before it is registered and take
        # it for one somebody else put there (ask): it is written beside it, then moved there and registered at once
        staged = local_home.incoming(self.local.home, id) if local_home.inside(path, self.local.home) else None
        try:
            files = await asyncio.to_thread(make, str(staged or path), id, title, addon=addon, taken=taken,
                                            where=where)
        except scaffold.ScaffoldError as e:
            if staged is not None:
                await asyncio.to_thread(local_home.drop_incoming, staged)
            raise ApiError(400, getattr(e, "code", "bad_request"), str(e)) from None
        self.journal.add("INFO", f"new local extension {id} in {path}" + (" (in the game only)" if where == "game"
                                                                          else ""))
        row = await self.extension_add(str(path), made=None if staged is None else str(staged))
        if where == "game":
            return dict(row=row, files=[str(f) for f in files or []],
                        guide=f"Read {path}\\addons\\{addon}\\AGENT.md and guide {{\"topic\": \"game-extension\"}}. "
                              f"Edit addons\\{addon}\\{addon}.lua, then extension_load {{\"id\": \"{id}\"}} (it checks "
                              f"the files, installs the addon into the game's AddOns and runs it in the running game), "
                              f"call its wk_{id}_ tools (list the tools again), read errors and logs when something "
                              f"fails. The game lists a new addon when it starts: extension_wait {{\"id\": \"{id}\"}} "
                              f"waits for what the player has to do (the row's player)")
        return dict(row=row, files=[str(f) for f in files or []],
                    guide=f"Read {path}\\AGENT.md and guide {{\"topic\": \"local-extension\"}} (the whole "
                          f"chapter). Edit main.py, then "
                          f"extension_load {{\"id\": \"{id}\"}} (it checks, restarts and runs its tests), call its "
                          f"wk_{id}_ tools, read extension_logs when something fails"
                          + (f". Its game half is addons\\{addon}: extension_load installs it into the game's AddOns "
                             f"(the game finds a new addon when it starts)" if addon else ""))

    async def reaction_call(self, cap, args, caller):
        """(the reactions) a capability called for a reaction: its result"""
        return (await self.local_call(cap, args, None, caller))["result"]

    def reactions_plan(self):
        """the shares of what the reactions hear now (plan_hears), a source's kinds as the WuxianKit manifest known now
        gives them (kinds_of)"""
        return plan_hears(self.reaction_hears, kinds=kinds_of(catalog_of(self.kitside.kit_manifest_known())))

    async def reactions_hear(self, entries):
        """(the reactions) the game sources they and the listening extensions hear changed: the temporary app
        "reactions" opened with them as its hear (kit.app.open, one call: no lease, no heartbeat; again at each
        kit.ready and when it expired), stopped when there are none. Over one app's limit (app.hear.max) they are
        merged by prefix and shared out among reactions, reactions_2, ... (plan_hears): one call for each app whose
        share changed or that is not open, a stop for each no longer needed. The game away: owed, and done when the
        link is back (link_came_up) or at its kit.ready. WuxianKit's refusal (or a union even the shares do not hold)
        is an ApiError not_heard with its words"""
        self.reaction_hears = [e for e in entries or [] if isinstance(e, str)]
        if not self.link_is_up():
            self.reactions_owed = True
            return
        self.reactions_owed = False
        try:
            shares = self.reactions_plan()
        except ReactionError as e:
            raise ApiError(400, "not_heard", str(e)) from None
        wanted = dict(zip(REACTIONS_APPS, shares))
        for app in [a for a in self.reactions_open if a not in wanted]:
            try:
                await self.call_exposed(KIT, "kit.app.stop", {"app": app}, KIT_CALL_MS, most=KIT_MOST)
            except ApiError:
                pass
            self.reactions_open.pop(app, None)
        for n, (app, share) in enumerate(wanted.items()):
            if self.reactions_open.get(app) == share:
                continue
            decl = dict(app=app, lease=0, minutes=REACTIONS_MINUTES,       # plumbing: a temporary app, not shown
                        temp=dict(title="反射" if n == 0 else f"反射 {n + 1}", hear=list(share), hidden=True,
                                  digest=False))
            try:
                await self.call_exposed(KIT, "kit.app.open", decl, KIT_CALL_MS, most=KIT_MOST)
            except ApiError as e:
                self.reactions_open.pop(app, None)
                if e.code == "call_failed":
                    raise ApiError(400, "not_heard", str(e.message or "").partition("\n")[0]) from None
                return
            self.reactions_open[app] = list(share)

    async def reactions_hear_again(self, owed=False):
        """kit.ready, or one of the reactions' apps expired: those apps opened again with what is heard now (only those
        not open: reactions_hear), through the reactions' own lock (Reactions.hear_again: never between the steps of a
        change). owed (the link is back): only when what they hear changed while the game could not be told. Asks
        that come while one runs make one more after it, not one each (several apps that expired at once)"""
        if owed and not self.reactions_owed:
            return
        self.reactions_again = True
        if self.reactions_again_runs:
            return
        self.reactions_again_runs = True
        try:
            while self.reactions_again:
                self.reactions_again = False
                await self.reactor.hear_again()
        finally:
            self.reactions_again_runs = False

    async def reactions_seen(self, rows):
        """(a round of the apps: the kit.apps rows) the reactions' apps WuxianKit runs that are not needed now, such as
        reactions_2 left by a workshop that exited while its game ran on: stopped (one call each, only for those), under
        the reactions' lock"""
        async def sweep():
            try:
                wanted = set(REACTIONS_APPS[:len(self.reactions_plan())])
            except ReactionError:
                return
            for row in rows or []:
                app = row.get("id") if isinstance(row, dict) else None
                if app in REACTIONS_APPS and row.get("on") is True and app not in wanted:
                    try:
                        await self.call_exposed(KIT, "kit.app.stop", {"app": app}, KIT_CALL_MS, most=KIT_MOST)
                    except ApiError:
                        continue
                    self.reactions_open.pop(app, None)
                    self.journal.add("INFO", f"reactions: the app {app} ran and is not needed now: stopped")
        await self.reactor.locked(sweep)

    async def reactions(self):
        """{reactions: [...]}"""
        return dict(reactions=self.reactor.list())

    async def reaction_set(self, spec):
        """a reaction set (one with its id replaced): that reaction. ApiError bad_args with the engine's words"""
        try:
            return await self.reactor.set(spec)
        except ReactionError as e:
            raise ApiError(400, "bad_args", str(e)) from None

    async def reaction_clear(self, id=None, owner=None):
        """{cleared: n}: the reaction id, the reactions of owner (an app id), or (neither) all"""
        if id is not None and not isinstance(id, str) or owner is not None and not isinstance(owner, str):
            raise ApiError(400, "bad_request", "id, owner: texts")
        return dict(cleared=await self.reactor.clear(id=id, owner=owner))
