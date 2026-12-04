"""The quiet topics: the events the game need not ring its doorbell for while the link stands by (WoWBridge Link.lua
Wanted). WuxianKit forwards guide.change, guide.ui, kit.dropped and kit.extension whether anyone listens or not
(12-03 to 12-05: 815 of some 1,120 sessions in 60 hours were the game's doorbell, most of them for these); each one
rang opens a session, a frame on the screen and a WGC capture, for an event nobody read then. A quiet event still
waits in the game's queue and goes up with the next session, whatever opens it.

The app tells the game which topics are quiet (transport/link.py: "quiet <list> <ms>", with every "here", in the first
packet of each session and in the next packet after the set changed); this module says what they are now: the base
less what someone listens to at the moment. The base is what WuxianKit's manifest says (I2, base_of: its `quiet`
topics and the events of its extensions marked quiet, those it forwards only while someone wants them); DEFAULT_QUIET
only while no manifest that says so is known (none yet, or a WuxianKit before it). Listening is an ask of the daemon's addon_events (the SDK's
Client.events, the MCP `events` tool, `wuxian events --follow`, the views' watches) whose topics may match a quiet
pattern; it lifts that pattern while it waits and GRACE seconds after it ends: a long poll asks again at once, and the
set must not narrow and widen between two asks (a narrowing while the link stands by writes a packet at once).

Not listening, so not here: the App's log page (it shows events as they come, but no one waits on them), WuxianKit's
guide.wait (it waits in the game), the apps' hear lists (their wakes come as app.<id> events, never quiet).

Thread use: listen() and its end on the asyncio loop, current() on the worker thread."""
import fnmatch
import threading
import time

KIT = "WuxianKit"
DEFAULT_QUIET = ("guide.*", "kit.dropped", "kit.extension")   # WuxianKit 0.10.2's, forwarded whether anyone listens
QUIET_MOST = 64             # patterns a manifest's base may have (the game's list goes in a packet)
GRACE = 30.0                # seconds a pattern stays lifted after the last ask that lifted it ended


def _tokens(glob):
    """an fnmatch glob as tokens: "*", "?", a "[...]" class (as a glob of one character) or a literal character. A "["
    without its "]" is a literal, as fnmatch has it"""
    out, i, n = [], 0, len(glob)
    while i < n:
        c = glob[i]
        if c in "*?":
            out.append(c)
            i += 1
            continue
        if c == "[":
            j = i + 1
            if j < n and glob[j] == "!":
                j += 1
            if j < n and glob[j] == "]":
                j += 1
            while j < n and glob[j] != "]":
                j += 1
            if j < n:
                out.append(glob[i:j + 1])
                i = j + 1
                continue
        out.append(("lit", c))
        i += 1
    return out


def _starts(glob, prefix):
    """whether glob matches some text that starts with prefix (the rest of it matching anything)"""
    toks = _tokens(glob)

    def close(states):
        more = set(states)
        for s in states:
            while s < len(toks) and toks[s] == "*":
                s += 1
                more.add(s)
        return more

    states = close({0})
    for ch in prefix:
        nxt = set()
        for s in states:
            if s >= len(toks):
                continue
            t = toks[s]
            if t == "*":
                nxt.add(s)
            elif t == "?" or (isinstance(t, tuple) and t[1] == ch) or (isinstance(t, str) and len(t) > 1
                                                                        and fnmatch.fnmatchcase(ch, t)):
                nxt.add(s + 1)
        states = close(nxt)
        if not states:
            return False
    return True


def overlaps(pattern, glob):
    """whether a quiet pattern (a whole topic, or a prefix ending in "*") and a listener's topic glob share a topic"""
    if pattern.endswith("*"):
        return _starts(glob, pattern[:-1])
    return fnmatch.fnmatchcase(pattern, glob)


def base_of(manifest):
    """the quiet topics WuxianKit's manifest says (its quiet list, then each extension's events with quiet true, in
    order, each once); None when it says none of it (a WuxianKit before I2, or no manifest)"""
    if not isinstance(manifest, dict) or not isinstance(manifest.get("quiet"), list):
        return None
    out = [t for t in manifest["quiet"] if isinstance(t, str) and t]
    for ext in manifest.get("extensions") or []:
        for ev in (ext.get("events") if isinstance(ext, dict) else None) or []:
            if isinstance(ev, dict) and ev.get("quiet") is True and isinstance(ev.get("topic"), str) and ev["topic"]:
                out.append(ev["topic"])
    return tuple(dict.fromkeys(out))[:QUIET_MOST]


def lifted_by(addon, topics, base=DEFAULT_QUIET):
    """the quiet patterns an ask of addon_events (addon: a name or a glob, None for any; topics: a list of names or
    globs, None for all) wants to hear at once. All of them for an ask of every topic, unless its addon cannot be
    WuxianKit (another addon's own events: the quiet topics are WuxianKit's); else those its topics overlap, whatever
    the addon (the game quiets by topic alone)"""
    if not topics:
        return set(base) if not addon or fnmatch.fnmatchcase(KIT, addon) else set()
    return {p for p in base if any(overlaps(p, t) for t in topics)}


class Quiet:
    """the quiet set now: listen() for each ask, current() for the link"""

    def __init__(self, base=DEFAULT_QUIET, grace=GRACE, clock=time.monotonic):
        self.base, self.grace, self.clock = tuple(base), grace, clock
        self.lock = threading.Lock()
        self.waiting = {}           # token -> the patterns that ask lifts
        self.until = {}             # pattern -> until when it stays lifted after the last ask that lifted it
        self.n = 0

    def use(self, base):
        """the base from now on (None: DEFAULT_QUIET); whether it changed. Asks that wait keep what they lifted"""
        base = tuple(DEFAULT_QUIET if base is None else base)
        with self.lock:
            if base == self.base:
                return False
            self.base = base
        return True

    def listen(self, addon, topics):
        """an ask of these events starts; returns what to call when it ends. One that lifts nothing costs nothing"""
        lifted = lifted_by(addon, topics, self.base)
        if not lifted:
            return lambda: None
        with self.lock:
            self.n += 1
            token = self.n
            self.waiting[token] = lifted

        def end():
            with self.lock:
                gone = self.waiting.pop(token, None)
                if gone:
                    until = self.clock() + self.grace
                    for p in gone:
                        self.until[p] = max(self.until.get(p, 0.0), until)
        return end

    def current(self):
        """the patterns quiet now, in the base's order"""
        now = self.clock()
        with self.lock:
            self.until = {p: t for p, t in self.until.items() if t > now}
            lifted = set(self.until)
            for ps in self.waiting.values():
                lifted |= ps
            base = self.base
        return tuple(p for p in base if p not in lifted)

    def listening(self):
        """(status, tests) the patterns lifted now, and how many asks wait"""
        quiet = self.current()
        with self.lock:
            return dict(quiet=list(quiet), lifted=[p for p in self.base if p not in quiet], asks=len(self.waiting))
