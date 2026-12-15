"""The daemon's log: the last CAPACITY entries in a ring with monotonic ids, each appended to logs/debug.log as it comes
(the format of agent/debuglog.py, which keeps the file open and rotates it to debug.log.1 past 10 MB) and handed to
the subscribers (the SSE connections) through their asyncio loop, in id order also when threads add at once. The EVENT
entries have a ring of their own (EVENT_CAPACITY): an addon that emits a lot must not push the errors and the run results
out of the log.

An entry is {"id", "t", "kind", "text", "addon", "job"}: kind is one of api.LOG_KINDS (the addon's debug kinds, the
companion's notes as INFO), addon the first "Interface/AddOns/<name>/" in the text, job the id of a RUN result. An EVENT
(what an addon sent with WoWBridge's Emit or Request) also has "topic", "data" and "dropped", its addon being the one
that sent it; a request also "request" and "wait". Its JSON comes from the game, so it is read strictly: no NaN or
Infinity, no lone surrogates, no nesting deeper than Python takes, numbers in their ranges; an event that is not such
JSON stays an EVENT entry with its text only.
A text is kept and written with the values of secret fields (token, password, *_key, ...) as REDACTED
(agent/debuglog.py redact; an event's data before it is cut to SHOWN characters): the ring is the `logs` tool's and the
page's. An event's data is not: it is what the
agent and the apps listen for.
add() may be called from any thread; since() is what /api/logs returns.
"""
import bisect
import heapq
import json
import re
import threading
import time
from collections import deque

from ..agent.debuglog import debug_writer, redact
from .api import parse_run

CAPACITY = 5000
EVENT_CAPACITY = 3000
SHOWN = 300                   # characters of an event's data in its log line (the entry keeps the data whole)
NAME_MAX = 64                 # characters of an addon's name or a topic kept
REQUEST_ID = re.compile(r"^\d{1,5}\.\d{1,9}\Z")
_ADDON = re.compile(r"Interface[/\\]AddOns[/\\]([^/\\:\s]+)")


def addon_of(text):
    m = _ADDON.search(text)
    return m[1] if m else None


def _no_constant(name):
    raise ValueError(f"{name} is not JSON")


def strict_json(text):
    """JSON from the game as a value the API can send on, or ValueError: NaN / Infinity, lone surrogates and nesting
    past Python's recursion limit are refused"""
    try:
        value = json.loads(text, parse_constant=_no_constant)
        json.dumps(value, ensure_ascii=False).encode("utf-8")       # a lone surrogate fails here
    except RecursionError:
        raise ValueError("nested too deep") from None
    return value


def _whole(v, low, high):
    return v if isinstance(v, int) and not isinstance(v, bool) and low <= v <= high else None


def event_fields(text):
    """an addon's event (WoWBridge API.lua: {"a": addon, "t": topic, "d": data[, "x": dropped][, "r": request id,
    "w": seconds]}) as entry fields: addon, topic, data, dropped (events the addon's rate limit let go before this one),
    for a request its id and how long it waits (request, wait), and text, the topic and the data in one line for the
    log; None when the text is not such JSON"""
    try:
        env = strict_json(text)
    except ValueError:
        return None
    if not isinstance(env, dict) or not isinstance(env.get("t"), str) or not isinstance(env.get("a"), str):
        return None
    data = env.get("d")
    shown = redact(json.dumps(data, ensure_ascii=False, separators=(",", ":")))    # before the cut, which can fall in a value
    shown = shown if len(shown) <= SHOWN else shown[:SHOWN] + "…"
    dropped = _whole(env.get("x"), 0, 2 ** 31) or 0
    addon, topic = env["a"][:NAME_MAX], env["t"][:NAME_MAX]
    fields = dict(addon=addon, topic=topic, data=data, dropped=dropped,
                  text=f"{topic} {shown}" + (f" ({dropped} dropped before it)" if dropped else ""))
    if isinstance(env.get("r"), str) and REQUEST_ID.match(env["r"]):   # a request (Request): answered with `respond`
        wait = _whole(env.get("w"), 1, 600)
        fields.update(request=env["r"], wait=wait)
        fields["text"] += f" (request {env['r']}" + (f", answer within {wait} s)" if wait else ")")
    return fields


class Journal:
    def __init__(self, path=None, capacity=CAPACITY, clock=time.time, event_capacity=EVENT_CAPACITY):
        self.entries = deque(maxlen=capacity)
        self.events = deque(maxlen=event_capacity)
        self.lost = {False: 0, True: 0}       # the latest id each ring (events: True) let go
        self.next_id = 1
        self.lock = threading.Lock()
        self.write = debug_writer(path) if path is not None else None
        self.subscribers = {}                 # key -> (asyncio loop, callback(entry))
        self.clock = clock

    def add(self, kind, text, addon=None, job=None):
        """one entry; returns it. A RUN result's job id is taken from the text; an EVENT's JSON gives the entry its
        addon, topic, data and a readable text"""
        if job is None and kind == "RUN":
            res = parse_run(text)
            job = res["job"] if res else None
        event = event_fields(text) if kind == "EVENT" else None
        if event:
            addon, text = event["addon"], event.pop("text")
        text = redact(text)                   # the ring and debug.log; an event's data stays whole (its listeners')
        with self.lock:
            entry = dict(id=self.next_id, t=round(self.clock(), 3), kind=kind, text=text, addon=addon or addon_of(text), job=job)
            if event:
                entry.update(event)
            self.next_id += 1
            ring = self.events if kind == "EVENT" else self.entries
            if len(ring) == ring.maxlen:
                self.lost[kind == "EVENT"] = ring[0]["id"]
            ring.append(entry)
            # handed on under the lock, in id order: an entry another thread numbered later must not reach a subscriber
            # first (the SSE stream and the page drop an id not above the last one). call_soon_threadsafe only queues
            for loop, callback in self.subscribers.values():
                try:
                    loop.call_soon_threadsafe(callback, entry)
                except RuntimeError:          # the loop is closed: the connection is gone anyway
                    pass
        if self.write is not None:            # (outside the lock: a write waits for the disk)
            try:
                self.write(kind, text)
            except (OSError, ValueError):     # a full disk, or text the file cannot take
                pass
        return entry

    def since(self, since=0, limit=200, kinds=None, tail=False):
        """(entries with id >= since, at most limit, of these kinds; next = the id to ask for next time;
        truncated = entries before the oldest kept one were asked for). tail: the newest limit of them instead of the
        oldest, still in id order (next is then the journal's next id: there is nothing newer to read). Each ring is
        in id order: the first one asked for is found by bisection, and only what is returned is copied (a page
        polls this every second or so, and the rings hold 8,000 entries)"""
        kinds = set(kinds) if kinds else None
        rings = [e for e in (False, True) if kinds is None or (("EVENT" in kinds) if e else bool(kinds - {"EVENT"}))]
        with self.lock:
            picked = [self._pick(self.events if e else self.entries, since, limit, kinds, tail) for e in rings]
            lost = max([self.lost[e] for e in rings] or [0])
            next_id = self.next_id
        entries = picked[0] if len(picked) == 1 else list(heapq.merge(*picked, key=lambda e: e["id"]))
        truncated = bool(lost) and since <= lost
        if tail:
            return entries[-limit:] if limit > 0 else [], next_id, truncated
        if len(entries) > limit:
            out = entries[:limit]
            return out, (out[-1]["id"] + 1 if out else since), truncated   # more to come: resume after the last one
        return entries, next_id, truncated

    @staticmethod
    def _pick(ring, since, limit, kinds, tail):
        """(under the lock) of one ring, the entries a page of since() may take: from the first with id >= since at
        most limit + 1 (one more tells that more come), or with tail the last limit of them"""
        n = len(ring)
        start = bisect.bisect_left(ring, since, key=lambda e: e["id"])
        out = []
        if tail:
            i = n - 1
            while i >= start and len(out) < limit:
                e = ring[i]
                if not kinds or e["kind"] in kinds:
                    out.append(e)
                i -= 1
            out.reverse()
            return out
        i = start
        while i < n and len(out) <= limit:
            e = ring[i]
            if not kinds or e["kind"] in kinds:
                out.append(e)
            i += 1
        return out

    def close(self):
        """let debug.log go (the daemon stops); entries added later still reach it, each opening it for itself"""
        close = getattr(self.write, "close", None)
        if close is not None:
            close()

    def subscribe(self, loop, callback):
        """callback(entry) on that asyncio loop for every new entry; returns the function that ends it"""
        key = object()
        with self.lock:
            self.subscribers[key] = (loop, callback)

        def unsubscribe():
            with self.lock:
                self.subscribers.pop(key, None)
        return unsubscribe
