"""Reactions (反射): what the workshop does by itself when something is heard, without waking the agent. The agent sets
a reaction (hear one source, maybe only when the item says so, then call one capability), the workshop calls it each
time an item matches, at most once per cooldown. Only see / keep / point capabilities: a reaction never sends anything
in the player's name nor changes the game (say / do are proposals the player approves, not for reactions).

A spec (set):
    {id?        ^[A-Za-z0-9_.-]{1,32}$; none: r1, r2, ...; the same id again replaces that reaction
     owner?     an app id: the reaction goes when that app stops (app_stopped); none: until cleared or the workshop exits
     hear       one entry as an app's hear writes it, "<source>:<what>": game:combat (a topic), game:combat.start (a kind),
                game:*, route:step, chat:guild, bus:demo.*, voice:said (a source of an extension on this computer)
     when?      {"data.unit.classification": "elite" | ["elite", "rareelite"], ...}: dotted paths into the item, each
                must hold (a list: any of its values)
     call       a capability id ("voice.play", "sense.bags"); see, keep or point
     args?      {} the arguments
     item?      an argument name: the whole item goes as that argument
     cooldown?  seconds (default 10; 0: no cooldown) between two calls of this reaction
     activity?  "quiet" | "normal" | "lively", or a list of them: only while the owner app's activity is one of them
                (it needs an owner, an app with a pace: one whose activity nobody told calls nothing)
     note?      what it is for}

Items (item()): an app's item as the game gives it, {source, kind, data, time, topic?, id?} (game: topic combat and kind
combat.start; route: kind route.step, no topic; chat: the message, channel guild; bus: {topic, data}), or an item of a
source on this computer, {source: "voice", kind: "voice.said", data, time}.

Hearing: the game's sources are heard through one app the daemon opens (kit hear entries); hear(entries) is called with
the union of the game entries of the reactions and of the listeners whenever it changes ([]: nothing to hear). Sources
on this computer (the names local_sources() gives: the extensions' ids) are not in it: the daemon hands their items to
item() itself. What the game gives through that app comes up the link as events, frames on the screen that take no
mailbox slot each: the App acknowledges them together (transport/link.py: a packet some ack_lazy, 10 s, after the
first one not acknowledged, while they flow), and while the link stands by an event that finds no session opens one
(a few slots; bursts within REOPEN share one). The app has no lease, so no heartbeat: it takes one call into the game
(one slot) each time the union changes, after each UI reload and when it expired (12 hours). A union over the
kit's limit of one app's hear (app.hear.max, 16) is not refused: plan_hears merges it (bus entries by prefix, a source's
kinds into their topic: the manifest's kinds, GAME_KINDS for an older WuxianKit's game; the state tree's paths by
whole segments, as they are written: state:ui.window.MailFrame.open and state:ui.window.AuctionHouseFrame into
state:ui.window) and, still over, shares it out among several such apps (HEAR_APPS: one more call each, no more per
event). WuxianKit refuses an app's whole hear for one entry it does not take: what its manifest says the game takes
(catalog_of, entry_refused) is checked first, and an entry it would refuse stays out, told to whose it is; a refusal all
the same is narrowed down: the reactions' own entries one at a time (only that reaction's row says not heard), then one
listener at a time (_tell_game). What was refused so is not asked again until the catalog changes or the game's apps
are opened anew (hear_again: a UI reload, kit.ready).

Listeners: the local extensions that hear while their process runs (their description's hears [{entry, when?}], the
SDK's @ext.on; listeners() gives them, read again at each refresh()): their entries join the union, and an item that
one of an extension's hears hears (and whose when holds) goes to heard(eid, entry, item) once per extension (entry: the
first hear that matched); no cooldown, no capability called: the host tells the process (Host.heard: at most 600 a
minute). When the game does not take the union, tell(eid, line) says so to each listener with a game entry.

An app's own reactions: what a local extension's manifest declares for its app (apps[].reactions: the same fields
without id and owner) is set while that app runs (app_started: owner the app, ids <app>.1, <app>.2, ...) and goes when
it stops, with the reactions the agent set for that owner.

Activity: set_activity(app, activity) tells the engine an app's activity now (WuxianKit's quiet / normal / lively,
from the pace of its kit.app events and of the rows of kit.apps, and its kit.option "activity"; the daemon calls it);
app_stopped forgets it. A reaction with activity calls only while its owner's activity is one of its list (else
nothing, and no cooldown is spent).

Loops: a reaction whose call is not done is not fired again meanwhile; at most MAX_RUNNING calls of all reactions run
at once (what is heard then is dropped, no cooldown spent); a reaction calls MAX_PER_MINUTE times a minute at most
(what it hears until that minute is over calls nothing, and its error says so: a cooldown of 0 and a source that tells
without end, or its own call making what it hears); a call's caller is {"by": "workshop", "chain": ["reaction:<id>"]},
so a capability that calls on (and makes an item that is heard again) ends at the chain's limit."""
import asyncio
import copy
import inspect
import json
import re
import time

from . import validate as V
from .validate import rules

MAX_REACTIONS = 32                              # the reactions the agent set (an app's own are not counted)
MAX_APP_REACTIONS = 16                          # the reactions one app's manifest declares
MAX_RUNNING = 16                                # calls of all reactions at once
MAX_PER_MINUTE = 240                            # calls of one reaction within a minute
DEFAULT_COOLDOWN = 10
MAX_COOLDOWN = 86400
MAX_WHEN = V.WHEN_MOST
MAX_VALUES = V.WHEN_VALUES
MAX_NOTE = 200
MAX_ARGS = 4096                                 # bytes of the args as JSON, roughly
MAX_ERROR = 300
KINDS = ("see", "keep", "point")
ACTIVITIES = ("quiet", "normal", "lively")      # WuxianKit's activities of an app (of its pace), from less to more
HEAR_APP = "reactions"                          # the temporary app through which the game is heard (plan_hears)
HEAR_APPS = (HEAR_APP,) + tuple(f"{HEAR_APP}_{n}" for n in range(2, 9))   # its shares when the union is over a limit

ID = re.compile(r"^[A-Za-z0-9_.-]{1,32}\Z")
SOURCE = V.HEAR_SOURCE                          # a hear entry's source and what (validate.py: the SDK's @ext.on too)
WHAT = V.HEAR_WHAT
CAP = re.compile(r"^[a-z][a-z0-9_]*(\.[a-z0-9_]+)+\Z")
ARG = re.compile(r"^[A-Za-z_][A-Za-z0-9_]{0,31}\Z")
PATH = V.WHEN_PATH
FIELDS = ("id", "owner", "hear", "when", "call", "args", "item", "cooldown", "activity", "note")
DECLARED = ("hear", "when", "call", "args", "item", "cooldown", "activity", "note")   # what an app's manifest says of one
EXAMPLE = ('{"hear": "game:combat.start", "when": {"data.unit.classification": ["elite", "rareelite"]}, '
           '"call": "voice.play", "args": {"pool": "combat_start_elite"}, "owner": "companion"}')


class ReactionError(ValueError):
    """a spec the engine does not take; the message tells the agent what is wrong and how to write it"""


async def maybe(value):
    """a callback's answer, awaited when it is awaitable"""
    return await value if inspect.isawaitable(value) else value


def split(entry):
    """a hear entry's (source, what), or None (validate.py's hear_split: the SDK's @ext.on checks the same)"""
    return V.hear_split(entry)


def matches(what, source, item):
    """whether hear entry <source>:<what> hears item (validate.py's hear_matches): * hears all of the source; else what
    is the item's topic, kind, kind without the source's prefix (route.step: step; voice.said: said) or chat channel;
    <prefix>.* hears what starts with <prefix>."""
    return V.hear_matches(what, source, item)


MISSING, pick, same, holds, scalar = V.MISSING, V.pick, V.same, V.holds, V.scalar      # (validate.py's, one text)


def message_of(error):
    """an exception as one line the agent can read"""
    words = getattr(error, "message", None)
    if not isinstance(words, str) or not words:
        words = str(error) or type(error).__name__
    code = getattr(error, "code", None)
    if isinstance(code, str) and code and not words.startswith(code):
        words = f"{code}: {words}"
    words = " ".join(words.split())
    return words if len(words) <= MAX_ERROR else words[:MAX_ERROR - 1] + "…"


# What the game's sources take, as far as the workshop can tell before the game says so. WuxianKit's manifest lists each
# source of an extension that is on with its known values (kit.manifest: extensions[].sources [{name, values?,
# kinds?}]): values the topics, a channel and the like; kinds, from WuxianKit 0.10.5, {topic: [kind, ...]}, the kinds
# each topic hears (game's: combat.start, kill, ... under combat). Where a source gives kinds, they are what it takes
# besides its values. GAME_KINDS is the fallback for an older WuxianKit, whose game source gives its topics only: the
# kinds and the topic of each copied from its Extensions/Game/Game.lua (KINDS). A name neither knows is not left out:
# the game says (and a refusal is narrowed down to the listener whose it is, Reactions._tell_game).
GAME_KINDS = {
    "combat.start": "combat", "combat.end": "combat", "danger": "combat", "cast.at_me": "combat", "kill": "combat",
    "death": "combat", "alive": "combat", "spell.big": "combat", "target": "combat",
    "aura.gift": "aura", "aura.bad": "aura",
    "xp": "growth", "level": "growth", "talent": "growth", "spell.new": "growth",
    "quest.accept": "quest", "quest.progress": "quest", "quest.ready": "quest", "quest.turnin": "quest",
    "zone": "travel", "taxi": "travel", "rest": "travel",
    "guild.join": "guild", "guild.leave": "guild", "guild.achievement": "guild", "guild.level": "guild",
}
ALL_VALUES = ("chat", "route", "ui")            # sources whose values (and *) are all they take (their check)


def _kinds_given(raw):
    """a source's kinds as the manifest gives them ({topic: [kind]}) as {kind: topic}, or None (none given)"""
    if not isinstance(raw, dict):
        return None
    out = {}
    for topic, kinds in raw.items():
        if isinstance(topic, str) and isinstance(kinds, list):
            out.update({k: topic for k in kinds if isinstance(k, str)})
    return out


def catalog_of(manifest):
    """{source: {values: [str] | None, kinds: {kind: topic} | None}} of the sources WuxianKit's manifest lists (those of
    the extensions that are on), or None when it lists none (no manifest known: nothing can be told before the game
    says so)"""
    exts = manifest.get("extensions") if isinstance(manifest, dict) else None
    if not isinstance(exts, list):
        return None
    out = {}
    for ext in exts:
        if not isinstance(ext, dict) or ext.get("state", "on") != "on":
            continue
        for s in ext.get("sources") or []:
            if isinstance(s, dict) and isinstance(s.get("name"), str):
                values = s.get("values")
                out[s["name"]] = dict(values=[v for v in values if isinstance(v, str)] if isinstance(values, list)
                                      else None, kinds=_kinds_given(s.get("kinds")))
    return out or None


def _source_of(catalog, source):
    """(values, kinds {kind: topic} or None) of a source in the catalog (a bare list: its values only)"""
    known = catalog.get(source)
    if isinstance(known, dict):
        return known.get("values"), known.get("kinds")
    return known, None


def kinds_of(catalog):
    """{source: {kind: topic}} as the catalog gives them, game's from GAME_KINDS where it gives none (an older
    WuxianKit, or no manifest known)"""
    out = {}
    for source in catalog or {}:
        kinds = _source_of(catalog, source)[1]
        if kinds:
            out[source] = kinds
    out.setdefault("game", GAME_KINDS)
    return out


def entry_refused(entry, catalog):
    """why the game would refuse a game hear entry, or None: the shape and the bus's rules (validate.hear_problem),
    then by the catalog (catalog_of; None: not known, nothing more): a source it lists; of one that gives kinds a
    value, one of its kinds or * (nothing else); of game without them a topic, a kind GAME_KINDS knows of a topic it
    lists, or * (another name: not left out, the game says); of a source in ALL_VALUES one of its values or *"""
    why = V.hear_problem(entry)
    if why or catalog is None:
        return why
    source, what = split(entry)
    if source not in catalog:
        if source == V.STATE_SOURCE:
            return (f"{entry}: the game has no source state now: it is the lab module state's (a preview), which "
                    f"only the player switches on, in the game (/wk, the page 实验室)")
        return (f"{entry}: no source {source} in the game (WuxianKit has {', '.join(sorted(catalog))}) nor an "
                f"extension {source} on this computer")
    if source == V.STATE_SOURCE:                 # a path of the state tree: no list of values says which there are
        return None
    values, kinds = _source_of(catalog, source)
    if what == "*" or (values is None and kinds is None):
        return None
    if kinds is not None:                        # (the manifest says them all)
        if what in (values or ()) or what in kinds:
            return None
        topics = ", ".join(v for v in values or sorted(set(kinds.values())) if v != "*")
        such = f" (such as {min(kinds)})" if kinds else ""
        return f"{entry}: the {source} source is heard by a topic ({topics}), a kind{such} or *"
    if source == "game":
        if what in values or GAME_KINDS.get(what) in values:
            return None
        if what in GAME_KINDS:
            return f"{entry}: the game lists no topic {GAME_KINDS[what]} now (it has {', '.join(values)})"
        return None                              # (a name the copy does not know: the game says)
    if source in ALL_VALUES and what not in values:
        return f"{entry}: the {source} source is heard by {', '.join(v for v in values if v != '*')} or *"
    return None


def _packs(union, most, kinds):
    """the union in packs that one share keeps together, each at most most: bus entries by their first segment, those
    of a segment merged into <segment>.* when more than one is under it (bus:mail.arrived and bus:mail.opened:
    bus:mail.*; the topic itself stays: mail.* does not hear it); a source's kinds (kinds: kinds_of, game's at least)
    into their topic when that topic or another of its kinds is there, the others as they are; a source other than
    bus whole (an item two apps heard would come twice; one over most is <source>:*). What <source>:* hears already
    goes. The state tree's paths by their first segment as bus's (_state_packs): by whole segments, their case kept,
    and never state:*"""
    by = {}
    for entry in union:
        source, what = split(entry)
        by.setdefault(source, set()).add(what)
    packs = []
    for source, whats in sorted(by.items()):
        if source == V.STATE_SOURCE:
            packs += _state_packs(whats)
        elif "*" in whats:
            packs.append([f"{source}:*"])
        elif source == "bus":
            segments = {}
            for w in whats:
                segments.setdefault(w.split(".", 1)[0], set()).add(w)
            for seg, ws in sorted(segments.items()):
                under = [w for w in ws if w != seg]
                kept = [seg] if seg in ws else []
                kept += [f"{seg}.*"] if len(under) > 1 or f"{seg}.*" in under else under
                packs.append(sorted(f"bus:{w}" for w in kept))
        else:
            kept = set(whats)
            known = kinds.get(source) or {}
            for topic in set(known.values()):
                under = {w for w in whats if known.get(w) == topic}
                if under and (topic in whats or len(under) > 1):
                    kept = (kept - under) | {topic}
            pack = sorted(f"{source}:{w}" for w in kept)
            packs.append(pack if len(pack) <= most else [f"{source}:*"])
    return packs


def _state_packs(paths):
    """the state tree's paths heard, in packs by their first segment (a branch of the tree: ui, sm, an extension's):
    a path that another one hears already goes (ui.window.MailFrame.open under ui.window), and what is left of a
    branch, when more than one, becomes the longest path they share (ui.window.MailFrame.open and
    ui.window.AuctionHouseFrame: ui.window; at least the branch). Whole segments only, their case as written: MailFrame
    and Mailbox share nothing, ui.window and ui.Window neither"""
    kept = sorted(p for p in paths if not any(q != p and V.state_under(q, p) for q in paths))
    branches = {}
    for p in kept:
        branches.setdefault(p.split(".", 1)[0], []).append(p.split("."))
    packs = []
    for branch, group in sorted(branches.items()):
        shared = group[0]
        for parts in group[1:]:
            n = 0
            while n < min(len(shared), len(parts)) and shared[n] == parts[n]:
                n += 1
            shared = shared[:n]
        packs.append([f"{V.STATE_SOURCE}:{'.'.join(shared)}"])
    return packs


def plan_hears(entries, most=None, apps=None, kinds=None):
    """The union of game entries as the temporary apps hear them: a list of shares, one per app (HEAR_APPS in order),
    each a sorted list of at most most entries (rules()'s app.hear.max), at most apps shares (app.temp.max); [] when
    there is nothing to hear. Within most the union is one share as it is. Over it, it is merged (_packs: bus entries by
    prefix, kinds into their topic: kinds {source: {kind: topic}}, kinds_of(the catalog); none: game's GAME_KINDS) and
    shared out, the entries of one pack always in one share; the items are matched here against each original entry
    again, so a wider entry only brings more items to drop. ReactionError when even that does not fit."""
    most = rules()["app.hear.max"] if most is None else most
    apps = min(rules()["app.temp.max"], len(HEAR_APPS)) if apps is None else min(apps, len(HEAR_APPS))
    union = sorted({":".join(parts) for parts in map(split, entries or ()) if parts})   # (as split keeps an entry)
    if not union:
        return []
    if len(union) <= most:
        return [union]
    shares = []
    for pack in sorted(_packs(union, most, kinds_of(None) if kinds is None else kinds), key=len, reverse=True):
        room = next((s for s in shares if len(s) + len(pack) <= most), None)
        if room is None:
            shares.append(list(pack))
        else:
            room += pack
    if len(shares) > apps:
        raise ReactionError(f"the game sources heard are {sum(map(len, shares))} entries even merged: {most} an app, "
                            f"at most {apps} apps; hear fewer sources (an extension's hears, the reactions)")
    return [sorted(s) for s in shares]


class Reactions:
    """the reactions set now, and what an item makes them call.

    call(cap_id, args, caller) -> awaitable result (raises on failure); caller = {"by": "workshop", "chain":
    ["reaction:<id>"]}.
    hear(entries) -> awaitable: the game's hear entries of all reactions (sorted, each once), called when they change.
    kind_of(cap_id) -> "see" | "keep" | "point" | "say" | "do" | None (no such capability); may be async.
    now() -> seconds (time.time). note(text): a line for the daemon's log (a call or hear that failed), optional.
    local_sources() -> the source names on this computer (the local extensions' ids), whose entries hear() does not
    get; optional (none: every source is the game's). When that set changes, refresh() tells hear the new union.
    listeners() -> {extension id: [{entry, when?}]} of the extensions that hear now; heard(eid, entry, item) (may be
    async) takes an item for one; tell(eid, line): a line for its output. All three optional.
    catalog() -> catalog_of(WuxianKit's manifest known now) or None (not known: nothing is left out before the game
    says so); refused(eid, [{entry, why}]): a listener's entries the game does not hear changed. Optional"""

    def __init__(self, call, hear, kind_of, now=time.time, note=None, local_sources=None, listeners=None, heard=None,
                 tell=None, catalog=None, refused=None):
        self._call, self._hear, self._kind_of, self._now = call, hear, kind_of, now
        self._note, self._local = note, local_sources
        self._listeners, self._heard_by, self._tell = listeners, heard, tell
        self._catalog, self._refused_to = catalog, refused
        self._refused = {}                       # eid -> [{entry, why}] of its game entries the game does not hear
        self._left_out = {}                      # eid -> [{entry, why}]: the game refused its hears with the others
        self._wanted = []                        # the union last asked for (what is heard may be less: _left_out)
        self._game_refused = {}                  # eid -> (catalog as JSON, its game entries, [{entry, why}]) refused
        self._mine_refused = {}                  # a reaction's game entry the game refused -> why (_tell_game)
        self._mine_key = None                    # ... with the catalog (as JSON) it was refused with
        self._listening = {}                     # eid -> [(entry, source, what, when)], as listeners() last said
        self._rows = {}                          # id -> row, in the order they were set
        self._next = 0
        self._heard = []                         # the union hear() last took
        self._hear_error = None                  # why the game refused the hears as a whole (no entry's), or None
        self._lock = asyncio.Lock()
        self._tasks = set()                      # the calls that run now
        self._declared = {}                      # app -> the specs of its manifest that are set (as JSON text)
        self._crowded = False                    # MAX_RUNNING calls ran when something was heard (said once)
        self._activities = {}                    # app -> its activity now (set_activity), while known

    # -- what is set ---------------------------------------------------------------------------------------------------

    async def set(self, spec) -> dict:
        """checks spec, sets the reaction (replacing one of the same id) -> its row; ReactionError when it is wrong"""
        clean = await self._check(spec)
        rid = clean["id"]
        there = self._rows.get(rid)
        if there is not None and there["declared"]:
            raise ReactionError(f"{rid} is a reaction the app {there['declared']} declares itself (its extension's "
                                f"manifest): it is there while the app runs; give yours another id")
        if there is None and sum(1 for r in self._rows.values() if not r["declared"]) >= MAX_REACTIONS:
            raise ReactionError(f"at most {MAX_REACTIONS} reactions are set at once; reaction_clear the ones no longer "
                                f"needed (by id, or by owner), or set again an id that is there to replace it")
        if rid is None:
            rid = self._new_id()
        clean["id"] = rid
        self._store(clean)
        await self._rehear()
        return self._row(clean)

    def _store(self, clean, declared=None):
        clean.update(fired=0, failed=0, last=None, error=None, declared=declared, running=False, minute=None, calls=0)
        self._rows.pop(clean["id"], None)        # a replaced one goes to the end, as a new one
        self._rows[clean["id"]] = clean

    def list(self) -> list:
        """the reactions, in the order they were set: rows {id, owner, hear, when, call, args, item, cooldown, activity,
        note, fired (calls made), failed (calls that failed), last (time of the last call), error (the last failure, why
        the game does not hear it, or that it called too often and calls nothing for the rest of a minute)}"""
        return [self._row(r) for r in self._rows.values()]

    async def clear(self, id=None, owner=None) -> int:
        """clears the reaction id, the reactions of owner (both: that one if it is owner's), or all (neither) -> how
        many"""
        gone = [rid for rid, r in self._rows.items()
                if (id is None or rid == id) and (owner is None or r["owner"] == owner)]
        for rid in gone:
            self._declared.pop(self._rows.pop(rid)["declared"], None)    # an app's own come back when it runs again
        if gone:
            await self._rehear()
        return len(gone)

    async def app_started(self, app, specs) -> list:
        """an app runs: the reactions its extension's manifest declares for it (specs: DECLARED fields each, at most
        MAX_APP_REACTIONS) are set, owner the app, ids <app>.1, <app>.2, ...; the ones set for it before go. The same
        specs again change nothing (the reactions keep their counts and cooldowns). -> the specs that were not taken,
        a line each"""
        if not rules().app_id(app):
            return [f"{app!r} is no app id"]
        specs = list(specs or [])[:MAX_APP_REACTIONS]
        key = json.dumps(specs, sort_keys=True, ensure_ascii=False, default=repr)
        if self._declared.get(app) == key:
            return []
        gone = [rid for rid, r in self._rows.items() if r["declared"] == app]
        for rid in gone:
            del self._rows[rid]
        self._declared.pop(app, None)
        problems = []
        for n, spec in enumerate(specs, 1):
            try:
                if not isinstance(spec, dict):
                    raise ReactionError("a reaction is an object")
                clean = await self._check(dict({k: spec[k] for k in DECLARED if spec.get(k) is not None},
                                               id=f"{app}.{n}", owner=app))
            except ReactionError as e:
                problems.append(f"reaction {n} of app {app}: {e}")
                continue
            self._store(clean, declared=app)
        if not problems:                         # one not taken (its capability is not there yet): again next time
            self._declared[app] = key
        if gone or len(problems) < len(specs):
            await self._rehear()
        return problems

    async def app_stopped(self, app) -> None:
        """an app stopped: its reactions go (its own, and what the agent set with it as owner), and its activity is
        forgotten"""
        if isinstance(app, str) and app:
            self._declared.pop(app, None)
            self._activities.pop(app, None)
            await self.clear(owner=app)

    def set_activity(self, app, activity) -> None:
        """an app's activity now (quiet, normal or lively), as WuxianKit says it; anything else (None) forgets it:
        its reactions with activity call nothing until it is told again. Only kept: nothing is called"""
        if not isinstance(app, str) or not app:
            return
        if isinstance(activity, str) and activity in ACTIVITIES:
            self._activities[app] = activity
        else:
            self._activities.pop(app, None)

    def activities(self) -> dict:
        """{app: activity} of the apps whose activity is known"""
        return dict(self._activities)

    async def refresh(self) -> None:
        """the local extensions changed (one added, removed, started or stopped): the listeners and the sources on this
        computer are read again, and hear is told the new union of game entries"""
        await self._rehear()

    def listening(self) -> dict:
        """{extension id: [entry]} of the listeners as last read"""
        return {eid: [h[0] for h in hears] for eid, hears in self._listening.items()}

    # -- items ---------------------------------------------------------------------------------------------------------

    async def item(self, item) -> None:
        """an item heard: each reaction that hears it, whose when holds and whose cooldown is over, calls its capability
        (in the background: drain() waits for the calls); not while its last call runs, not more than MAX_PER_MINUTE
        times within a minute, and not while MAX_RUNNING calls run"""
        if not isinstance(item, dict) or not isinstance(item.get("source"), str):
            return
        await self._to_listeners(item)
        now = self._now()
        if self._crowded and len(self._tasks) < MAX_RUNNING:
            self._crowded = False
        for r in list(self._rows.values()):
            source, what = split(r["hear"])
            if not matches(what, source, item) or not holds(r["when"], item):
                continue
            if r["activity"] and self._activities.get(r["owner"]) not in r["activity"]:
                continue                         # the owner's activity is not one of its: no cooldown spent
            if r["running"]:                     # its last call is not done: no second one meanwhile
                continue
            if r["last"] is not None and r["cooldown"] and now - r["last"] < r["cooldown"]:
                continue
            if r["minute"] is None or now - r["minute"] >= 60:
                r["minute"], r["calls"] = now, 0
            if r["calls"] >= MAX_PER_MINUTE:     # (no cooldown, and what it hears comes without end): said once
                if not (r["error"] or "").startswith("too often:"):
                    r["error"] = (f"too often: it called {MAX_PER_MINUTE} times within a minute: what it hears until "
                                  f"that minute is over calls nothing (give it a cooldown, or a narrower hear or when)")
                    self._say(f"reaction {r['id']}: {r['error']}")
                continue
            if len(self._tasks) >= MAX_RUNNING:  # too many at once (a loop, or slow capabilities): dropped
                if not self._crowded:
                    self._crowded = True
                    self._say(f"reactions: {MAX_RUNNING} calls run at once: what is heard meanwhile calls nothing")
                continue
            r["last"], r["fired"], r["running"] = now, r["fired"] + 1, True
            r["calls"] += 1
            args = copy.deepcopy(r["args"] or {})
            if r["item"]:
                args[r["item"]] = copy.deepcopy(item)
            task = asyncio.ensure_future(self._fire(r, args))
            self._tasks.add(task)
            task.add_done_callback(self._tasks.discard)

    async def _to_listeners(self, item):
        """the item to each listener that hears it: once per extension, with the first of its hears that matched"""
        if not self._heard_by:
            return
        for eid, hears in list(self._listening.items()):
            entry = next((e for e, source, what, when in hears if matches(what, source, item) and holds(when, item)),
                         None)
            if entry is None:
                continue
            try:
                await maybe(self._heard_by(eid, entry, copy.deepcopy(item)))
            except Exception as e:               # noqa: BLE001 - one listener's trouble is no other's
                self._say(f"reactions: telling {eid} what it heard failed: {message_of(e)}")

    async def drain(self) -> None:
        """waits until the calls started so far are done"""
        while self._tasks:
            await asyncio.gather(*list(self._tasks), return_exceptions=True)

    async def _fire(self, r, args):
        try:
            await maybe(self._call(r["call"], args, {"by": "workshop", "chain": [f"reaction:{r['id']}"]}))
        except asyncio.CancelledError:
            raise
        except Exception as e:                   # noqa: BLE001 - a reaction's failure is kept on it, never raised
            r["failed"] += 1
            r["error"] = message_of(e)
            self._say(f"reaction {r['id']}: {r['call']} failed: {r['error']}")
        else:
            if r["error"] and not r["error"].startswith("not heard:"):
                r["error"] = None
        finally:
            r["running"] = False

    # -- hearing -------------------------------------------------------------------------------------------------------

    def _locals(self):
        try:
            names = self._local() if self._local else ()
            return {n for n in names or () if isinstance(n, str)}
        except Exception as e:                   # noqa: BLE001
            self._say(f"reactions: local_sources failed: {message_of(e)}")
            return set()

    def _is_game(self, entry, local=None):
        source = split(entry)[0]
        return source not in (self._locals() if local is None else local)

    def _read_listeners(self):
        """listeners() as kept: {eid: [(entry, source, what, when)]}, only the hears that read"""
        try:
            given = self._listeners() if self._listeners else {}
        except Exception as e:                   # noqa: BLE001
            self._say(f"reactions: listeners failed: {message_of(e)}")
            return self._listening
        out = {}
        for eid, hears in (given or {}).items():
            kept = []
            for h in hears or ():
                parts = split(h.get("entry")) if isinstance(h, dict) else None
                when, why = V.when_problem(h.get("when")) if parts else (None, "no entry")
                if parts and not why:
                    kept.append((f"{parts[0]}:{parts[1]}", parts[0], parts[1], when))
            if kept and isinstance(eid, str):
                out[eid] = kept
        return out

    async def _rehear(self):
        """tells hear() the union of game entries (the reactions' and the listeners') when it changed. An entry the
        catalog (catalog()) says the game refuses (entry_refused) stays out: a reaction's row says why, a listener is
        told (refused(eid, [{entry, why}]) and a line). When the game refuses the union all the same (a source or a
        kind the catalog could not tell, or no catalog), the reactions' entries alone are told, then each listener's
        added in turn: one the game refuses is left out whole and told (one call more each, only then). A failure of
        the reactions' own entries is kept on their rows. A refusal that is no entry's (each try refused alike, naming
        none of the entries: the temporary apps all taken, the player not in the world yet) keeps nothing as
        refused: the rows say why, and the next refresh asks again"""
        async with self._lock:
            local = self._locals()
            self._listening = self._read_listeners()
            catalog = self._catalog_now()
            key = json.dumps(catalog, sort_keys=True)
            if key != self._mine_key:            # another catalog: what the game refused is asked again
                self._mine_refused, self._mine_key = {}, key
            ours = {r["hear"] for r in self._rows.values()}
            for entry in [e for e in self._mine_refused if e not in ours]:
                del self._mine_refused[entry]
            mine, bad = set(), {}                # the reactions' game entries; id -> why the game refuses its entry
            for r in self._rows.values():
                if self._is_game(r["hear"], local):
                    why = entry_refused(r["hear"], catalog) or self._mine_refused.get(r["hear"])
                    if why:
                        bad[r["id"]] = why
                    else:
                        mine.add(r["hear"])
            theirs, refused = {}, {}             # eid -> its game entries heard; eid -> [{entry, why}] left out
            for eid, hears in self._listening.items():
                for entry in dict.fromkeys(h[0] for h in hears if h[1] not in local):
                    why = entry_refused(entry, catalog)
                    if why:
                        refused.setdefault(eid, []).append(dict(entry=entry, why=why))
                    else:
                        theirs.setdefault(eid, set()).add(entry)
            cached = set()
            for eid in list(theirs):             # refused before as they are now: not asked again (slots)
                was = self._game_refused.get(eid)
                if was is not None and was[0] == key and was[1] == theirs[eid]:
                    refused.setdefault(eid, []).extend(copy.deepcopy(was[2]))
                    del theirs[eid]
                    cached.add(eid)
            for eid in [e for e in self._game_refused if e not in self._listening]:
                del self._game_refused[eid]
            for eid in [e for e in self._left_out if e not in self._listening]:
                del self._left_out[eid]          # its process ended: refused no more (a new one is told again)
            union = sorted(mine.union(*theirs.values()))
            if union != self._wanted or self._hear_error is not None:
                self._wanted, self._left_out = union, {}
                await self._tell_game(union, sorted(mine), theirs, key)
                for r in self._rows.values():    # (the reactions' entries it refused just now)
                    if r["id"] not in bad and r["hear"] in self._mine_refused and self._is_game(r["hear"], local):
                        bad[r["id"]] = self._mine_refused[r["hear"]]
            for eid, lost in self._left_out.items():
                if eid not in cached:
                    refused.setdefault(eid, []).extend(lost)
            self._tell_refused(refused)
            for r in self._rows.values():
                why = bad.get(r["id"]) or (self._hear_error if self._is_game(r["hear"], local) else None)
                if why:
                    r["error"] = f"not heard: {why}"
                elif r["error"] and r["error"].startswith("not heard:"):
                    r["error"] = None

    async def _tell_game(self, union, mine, theirs, key):
        """(under the lock) hear(union); refused: the reactions' own, then each of their entries in turn
        (_mine_refused: the reaction's row says not heard, the rest are heard), then each listener's in turn
        (_left_out). Refused alike each time, naming none of the entries asked: no entry's (_no_entrys)"""
        self._hear_error = None
        try:
            await maybe(self._hear(list(union)))
        except Exception as e:                   # noqa: BLE001
            why = message_of(e)
            self._say(f"reactions: hear {union} failed: {why}")
        else:
            self._heard = union
            return
        fails = [(list(union), why)]             # (what was asked, why it was refused) of each try
        heard, last_failed = [], False
        if mine:
            if theirs:
                try:
                    await maybe(self._hear(list(mine)))
                except Exception as e:           # noqa: BLE001
                    why, last_failed = message_of(e), True
                    fails.append((list(mine), why))
                    self._say(f"reactions: hear {mine} (the reactions' own) failed: {why}")
                else:
                    heard, last_failed = list(mine), False
            if not heard:                        # one of them is refused: each in turn, the others are heard
                if len(mine) == 1:
                    self._mine_refused[mine[0]], last_failed = why, True
                else:
                    for entry in mine:
                        more = heard + [entry]
                        try:
                            await maybe(self._hear(more))
                        except Exception as e:   # noqa: BLE001
                            self._mine_refused[entry], last_failed = message_of(e), True
                            fails.append((more, self._mine_refused[entry]))
                            self._say(f"reactions: the game refused {entry} (a reaction's): "
                                      f"{self._mine_refused[entry]}")
                        else:
                            heard, last_failed = more, False
        for eid in sorted(theirs):
            more = sorted(set(heard) | theirs[eid])
            if more == heard:
                continue
            try:
                await maybe(self._hear(more))
            except Exception as e:               # noqa: BLE001
                why, last_failed = message_of(e), True
                fails.append((more, why))
                self._left_out[eid] = [dict(entry=entry, why=f"the game refused {eid}'s hears: {why}")
                                       for entry in sorted(theirs[eid] - set(heard))]
                self._game_refused[eid] = (key, set(theirs[eid]), copy.deepcopy(self._left_out[eid]))
                self._say(f"reactions: the game refused {eid}'s hears {sorted(theirs[eid])}, left out: {why}")
            else:
                heard, last_failed = more, False
        if last_failed:                          # (the apps as the last call that went through left them)
            try:
                await maybe(self._hear(list(heard)))
            except Exception as e:               # noqa: BLE001
                self._say(f"reactions: hear {heard} failed: {message_of(e)}")
        self._heard = heard
        if not heard and self._no_entrys(fails):
            self._no_entry(fails[0][1], mine, theirs)
            return
        kept = [v for k, v in theirs.items() if k not in self._left_out]
        ok = [e for e in mine if e not in self._mine_refused]
        self._wanted = sorted(set(ok).union(*kept))     # what the next round asks for: those refused are out of it

    @staticmethod
    def _no_entrys(fails):
        """whether the tries were refused for no entry of theirs: each refused with the same words, which name none of
        the entries asked (WuxianKit names the entry it refuses: "<entry>: no source ...")"""
        return len({why for _, why in fails}) == 1 and not any(e in why for asked, why in fails for e in asked)

    def _no_entry(self, why, mine, theirs):
        """(under the lock) the game refused the hears as a whole: nothing is kept as refused (_mine_refused,
        _game_refused), the rows and the listeners are told why, and the next refresh asks again (_wanted None)"""
        for entry in mine:
            self._mine_refused.pop(entry, None)
        for eid in theirs:
            self._game_refused.pop(eid, None)
        self._left_out = {eid: [dict(entry=entry, why=f"the game refused the hears: {why}")
                                for entry in sorted(entries)] for eid, entries in theirs.items()}
        self._hear_error, self._wanted = why, None
        self._say(f"reactions: the game refused the hears as a whole (no entry's), asked again at the next change: "
                  f"{why}")

    def _tell_refused(self, refused):
        """refused(eid, [{entry, why}]) for each listener whose entries left out changed (also [] for one that has none
        any more), and a line to it for what it has now"""
        for eid in sorted(set(refused) | set(self._refused)):
            now = refused.get(eid, [])
            if now == self._refused.get(eid, []):
                continue
            if now:
                self._refused[eid] = now
            else:
                self._refused.pop(eid, None)
            if self._refused_to:
                try:
                    self._refused_to(eid, copy.deepcopy(now))
                except Exception as e:           # noqa: BLE001
                    self._say(f"reactions: refused failed: {message_of(e)}")
            if now and self._tell:
                try:
                    self._tell(eid, "the game does not hear " + "; ".join(f"{r['entry']} ({r['why']})" for r in now))
                except Exception:                # noqa: BLE001 - a line never breaks the hearing
                    pass

    def _catalog_now(self):
        try:
            return self._catalog() if self._catalog else None
        except Exception as e:                   # noqa: BLE001
            self._say(f"reactions: catalog failed: {message_of(e)}")
            return None

    async def hear_again(self) -> None:
        """the game's apps that hear are opened again with what is heard now (a UI reload, one that expired, the link
        back after a change it missed), in turn with the changes: under the same lock. When the game refused a
        listener's hears, the whole union is asked again instead (a reload may bring a source it lacked)"""
        async with self._lock:
            again = bool(self._game_refused or self._mine_refused or self._hear_error is not None)
            if again:
                self._game_refused.clear()
                self._mine_refused.clear()
                self._wanted = None
            elif self._heard:
                try:
                    await maybe(self._hear(list(self._heard)))
                except Exception as e:           # noqa: BLE001
                    self._say(f"reactions: hear {self._heard} again failed: {message_of(e)}")
        if again:
            await self._rehear()

    async def locked(self, fn):
        """await fn() under the lock of the hearing (nothing told to hear() meanwhile)"""
        async with self._lock:
            return await fn()

    def refused(self) -> dict:
        """{extension id: [{entry, why}]} of the listeners' entries the game does not hear"""
        return copy.deepcopy(self._refused)

    def _say(self, text):
        if self._note:
            try:
                self._note(text)
            except Exception:                    # noqa: BLE001 - a log line never breaks a reaction
                pass

    # -- checks --------------------------------------------------------------------------------------------------------

    def _new_id(self):
        while True:
            self._next += 1
            rid = f"r{self._next}"
            if rid not in self._rows:
                return rid

    async def _check(self, spec):
        if not isinstance(spec, dict):
            raise ReactionError(f"a reaction is an object such as {EXAMPLE}")
        extra = sorted(k for k in spec if k not in FIELDS)
        if extra:
            raise ReactionError(f"a reaction has no {', '.join(map(str, extra))}; its fields are {', '.join(FIELDS)} "
                                f"(hear and call are needed), such as {EXAMPLE}")
        out = {}

        rid = spec.get("id")
        if rid is not None and (not isinstance(rid, str) or not ID.match(rid)):
            raise ReactionError("id is up to 32 letters, digits, _ . or - (or leave it out: r1, r2, ... are given); "
                                "setting an id that is there replaces that reaction")
        out["id"] = rid

        owner = spec.get("owner")
        if owner is not None and not rules().app_id(owner):
            raise ReactionError("owner is an app id (lowercase letters, digits and _, at most 24, such as \"companion\"): "
                                "the reaction goes when that app stops; leave it out to keep it until reaction_clear")
        out["owner"] = owner

        hear = spec.get("hear")
        if isinstance(hear, list):
            raise ReactionError("hear is one entry (a string), not a list: set one reaction per source, such as "
                                "\"game:combat.start\"")
        parts = split(hear)
        if not parts and isinstance(hear, str) and hear.startswith(V.STATE_SOURCE + ":"):
            raise ReactionError(V.hear_problem(hear))
        if not parts:
            raise ReactionError("hear is one entry <source>:<what>, as an app's hear writes it: game:combat (a topic), "
                                "game:combat.start (a kind), game:* (all), route:step, chat:guild, bus:demo.* or a "
                                "source of an extension on this computer such as voice:said (what: lowercase letters, "
                                "digits, _ and dots, or *); the state tree by a path, state:ui.window.MailFrame")
        why = V.hear_problem(hear)
        if why:
            raise ReactionError(why)
        out["hear"] = f"{parts[0]}:{parts[1]}"

        out["when"] = self._check_when(spec.get("when"))

        cap = spec.get("call")
        if not isinstance(cap, str) or not CAP.match(cap):
            raise ReactionError("call is a capability id <extension>.<name>, such as \"voice.play\" or \"sense.bags\" "
                                "(the tool wk_voice_play is the capability voice.play)")
        try:
            kind = await maybe(self._kind_of(cap))
        except Exception as e:                   # noqa: BLE001
            raise ReactionError(f"could not tell what kind of capability {cap} is: {message_of(e)}") from None
        if kind is None:
            raise ReactionError(f"there is no capability {cap}: wk_docs lists the capabilities (the tool wk_a_b is the "
                                f"capability a.b); an extension on this computer has its capabilities once it was "
                                f"loaded (extension_load)")
        if kind in ("say", "do"):
            raise ReactionError(f"{cap} is a {kind} capability: it is a proposal the player approves, so a reaction "
                                f"cannot call it; a reaction calls see, keep or point capabilities only")
        if kind not in KINDS:
            raise ReactionError(f"{cap} is a {kind} capability; a reaction calls see, keep or point capabilities only")
        out["call"] = cap

        args = spec.get("args")
        if args is not None and not isinstance(args, dict):
            raise ReactionError("args is an object of the capability's arguments, such as {\"pool\": \"combat_start\"}")
        if args and len(repr(args)) > MAX_ARGS:
            raise ReactionError(f"args are at most about {MAX_ARGS} bytes; keep big things in the extension (a keep "
                                f"capability) and pass a name")
        out["args"] = copy.deepcopy(args) if args else None

        name = spec.get("item")
        if name is not None:
            if not isinstance(name, str) or not ARG.match(name):
                raise ReactionError("item is the name of an argument (letters, digits and _): the whole item heard "
                                    "goes as that argument, such as \"event\"")
            if args and name in args:
                raise ReactionError(f"item names the argument {name}, which args gives too: the item would replace it; "
                                    f"name another argument, or leave {name} out of args")
        out["item"] = name

        cooldown = spec.get("cooldown", DEFAULT_COOLDOWN)
        if cooldown is None:
            cooldown = DEFAULT_COOLDOWN
        if isinstance(cooldown, bool) or not isinstance(cooldown, (int, float)) or not 0 <= cooldown <= MAX_COOLDOWN:
            raise ReactionError(f"cooldown is seconds between two calls of this reaction, 0 to {MAX_COOLDOWN} "
                                f"(default {DEFAULT_COOLDOWN}; 0: every item that matches calls)")
        out["cooldown"] = cooldown

        out["activity"] = self._check_activity(spec.get("activity"))
        if out["activity"] and owner is None:
            raise ReactionError("activity is the activity of the owner app the reaction calls in: give an owner (the "
                                "app id, such as \"companion\"), or leave activity out")

        note = spec.get("note")
        if note is not None and (not isinstance(note, str) or len(note) > MAX_NOTE):
            raise ReactionError(f"note is a line of text (at most {MAX_NOTE} characters) saying what the reaction is for")
        out["note"] = " ".join(note.split()) if note else None
        return out

    @staticmethod
    def _check_activity(activity):
        """a spec's activity as kept: the activities it calls in, in the order of ACTIVITIES; None when it gives none"""
        if activity is None:
            return None
        values = [activity] if isinstance(activity, str) else activity
        if not isinstance(values, list) or not values \
                or not all(isinstance(v, str) and v in ACTIVITIES for v in values):
            raise ReactionError(f"activity is the owner app's activity the reaction calls in: one of "
                                f"{', '.join(ACTIVITIES)}, or a list of them, such as [\"normal\", \"lively\"] (not "
                                f"while the player chose quiet)")
        return [a for a in ACTIVITIES if a in values]

    @staticmethod
    def _check_when(when):
        """a spec's when as kept (validate.py's when_problem: the SDK's @ext.on checks the same); ReactionError"""
        clean, why = V.when_problem(when)
        if why:
            raise ReactionError(why)
        return clean

    @staticmethod
    def _row(r):
        return {k: copy.deepcopy(r[k]) for k in ("id", "owner", "hear", "when", "call", "args", "item", "cooldown",
                                                 "activity", "note", "fired", "failed", "last", "error")}
