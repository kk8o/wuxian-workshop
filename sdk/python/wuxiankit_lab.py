# MIT License
#
# Copyright (c) 2026 kk8o
#
# Permission is hereby granted, free of charge, to any person obtaining a copy of this software and associated
# documentation files (the "Software"), to deal in the Software without restriction, including without limitation the
# rights to use, copy, modify, merge, publish, distribute, sublicense, and/or sell copies of the Software, and to permit
# persons to whom the Software is furnished to do so, subject to the following conditions:
#
# The above copyright notice and this permission notice shall be included in all copies or substantial portions of the
# Software.
#
# THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR IMPLIED, INCLUDING BUT NOT LIMITED TO THE
# WARRANTIES OF MERCHANTABILITY, FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE AUTHORS OR
# COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR
# OTHERWISE, ARISING FROM, OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE SOFTWARE.
"""wuxiankit.lab: WuxianKit's state layer on this computer. A PREVIEW: the game's side is behind WuxianKit's lab switch
and its capabilities are called lab.state.* and lab.sm.* until 0.11 names them kit.state.* and kit.sm.* (PREFIX below
is the one place that says so); names and shapes here may still change with it.

One file next to wuxiankit.py, standard library only (Python 3.10+), and it does not import wuxiankit: `from wuxiankit
import lab` (or `wuxiankit.lab`) loads it, `import wuxiankit_lab as lab` is the same module.

    from wuxiankit import Extension, lab

    ext = Extension()
    mirror = lab.state.follow(ext, ["sm.act.drive"])       # hears state:sm.act.drive, reads the game when it must
    mirror.get("sm.act.drive.phase")                       # "running"; nothing is asked of the game
    mirror.wait({"path": "sm.act.drive.phase", "among": ["done", "failed", "cancelled"]}, 30)

The game keeps what is so now in a state tree: cells by dotted path (sm.act.drive.phase), each change one record
{seq, t, by, cause?, path, to} (or gone: true, or note: data for something that happened; the records of one Patch
carry batch). What is here:

  state.Mirror    a read-only copy of some prefixes of the game's tree: feed(record) from whatever brings records (the
                  source `state` a local extension hears with @ext.on("state:<prefix>"), or the bus event kit.state),
                  resync() through the capabilities state.watch / get / changes; get, snapshot, on(prefix, fn),
                  when(cond, fn), wait(cond, timeout) are answered here. state.follow(ext or client, prefixes) wires
                  one up.
  state.Cond      the conditions of the state layer: leaves {path, eq | ne | has | among | match | gt | lt | near +
                  within | changed | note}, joined with all, any, none.
  state.Tree      a tree of this process's own (what a local machine writes to; the game in a test).
  sm.Machine      a state machine with the meaning of the game's: states with enter / exit / on / every / after / when
                  / activity, a mailbox handled one event at a time on its own thread, timers that end with their
                  state, generator activities, pause / resume / cancel, done / fail with the fixed reasons. Its cells
                  are in a Tree here, never in the game's tree.
  sm.Executor     aligns something that acts (keys held, pulses) with what a machine publishes: pub.keys and
                  pub.pulse.n; releases when keys is empty, the beat stands still, the machine no longer runs or the
                  game reloaded. Logic only: it calls your functions.
  FakeGame, FakeClock    for tests: the game's tree and its capabilities, with ExtensionTest or alone; time by hand.

Time is a Clock (time.monotonic()); every class takes clock=, and FakeClock makes tests exact and fast.

What it asks of the game (the names with PREFIX in front):
  state.watch {prefixes, seconds} -> {seq, epoch?} or the seq alone: keeps those prefixes recorded
  state.get {prefix} -> the branch as nested tables (nothing there: null); {path} -> the cell's value
  state.changes {since, prefixes, epoch?} -> {seq, epoch, items: [record], lost?, reset?}
  sm.list, sm.status, sm.pause, sm.cancel, sm.resume, sm.wait, sm.post (Game: one method each)
"""
from __future__ import annotations

import collections
import copy
import heapq
import inspect
import itertools
import json
import re
import sys
import threading
import time
import traceback
import types
import weakref
from typing import Any, Callable, Iterable, Optional

__all__ = ["PREFIX", "STATE_SOURCE", "STATE_EVENT", "REASONS", "PHASES", "ACTIVE", "FINAL", "MISSING", "NONE", "cap",
           "Clock", "FakeClock", "Cond", "Store", "Tree", "Mirror", "Game", "MachineView", "Machine", "MachineError",
           "Event", "Executor", "FakeGame", "GameDown", "Ticker", "Pump", "follow", "hear_entries", "wait", "wait_for",
           "state", "sm"]

PREFIX = "lab"                           # the capabilities' first part in the preview: lab.state.get; "kit" at 0.11
STATE_SOURCE = "state"                   # WuxianKit's source of records: the hear entry state:<path prefix>
STATE_EVENT = "kit.state"                # the bus event of records, for those who read Client.events
REASONS = ("done", "blocked", "lost", "manual", "preempted", "halted", "timeout", "cancelled", "declined", "expired",
           "replaced", "reload", "error")       # why a machine ended: end.reason; its own words go in end.detail
ACTIVE = ("waiting", "running", "paused")
FINAL = ("done", "failed", "cancelled")
PHASES = ACTIVE + FINAL
MACHINE_CELLS = ("run", "phase", "state", "end", "waiting", "parent", "beat")    # and pub.<key>, under sm.<ext>.<name>
RING = 1000                              # records a tree keeps (the game's ring)
BUDGET = 200                             # events a machine handles in one go
SILENCE = 3.0                            # seconds without a beat after which an executor lets go
LEASE = 60.0                             # seconds a mirror's watch lasts (renewed at half)
SYNC_LEASE = 10.0                        # the watch of one read when the mirror keeps no lease
VERIFY = 2.0                             # seconds between two checks of a gap that may be none
VERIFY_MAX = 10.0                        # ... at most, while the checks keep finding nothing
RETRY = (1.0, 2.0, 5.0, 10.0, 30.0, 60.0)       # seconds to wait after the 1st, 2nd, ... failed read in a row
TICK = 0.25                              # seconds between two ticks of follow()'s thread
ASK_WAIT = 20.0                          # seconds follow() lets one ext.call of the state layer take
EVENT_BYTES = 6000                       # the most one kit.state event carries; more: {epoch, seq, more: true}
READS = 3                                # times a whole read is tried while the game's records overflow under it


def cap(name: str) -> str:
    """the capability's id now: cap("state.get") is lab.state.get in the preview"""
    return f"{PREFIX}.{name}"


def _say(text: str) -> None:
    print(f"wuxiankit.lab: {text}", file=sys.stderr)


class _Sentinel:
    def __init__(self, name: str):
        self.name = name

    def __repr__(self):
        return self.name

    def __bool__(self):
        return False

    def __copy__(self):
        return self

    def __deepcopy__(self, memo):
        return self


MISSING = _Sentinel("MISSING")           # no value: the cell is not in the tree
NONE = _Sentinel("NONE")                 # in Tree.patch: delete this cell (the game's S.NONE)


# ---- time ------------------------------------------------------------------------------------------------------------

class Clock:
    """seconds that only go forward (time.monotonic()), and a wait on a condition the caller holds"""

    def now(self) -> float:
        return time.monotonic()

    def wait(self, cond: threading.Condition, timeout: Optional[float]) -> None:
        cond.wait(timeout)


class FakeClock(Clock):
    """time by hand, for tests: now() stands still until advance(seconds). Whoever waits on it is woken by advance and
    looks again by itself every POLL real seconds, so no real time is slept for a timer"""
    POLL = 0.02

    def __init__(self, start: float = 0.0):
        self._now = float(start)
        self._lock = threading.Lock()
        self._conds: "weakref.WeakSet" = weakref.WeakSet()

    def now(self) -> float:
        return self._now

    def advance(self, seconds: float) -> float:
        """time goes on by seconds; those who wait look again. The new now()"""
        with self._lock:
            self._now += max(0.0, float(seconds))
            conds = list(self._conds)
        for cond in conds:
            with cond:
                cond.notify_all()
        return self._now

    def wait(self, cond: threading.Condition, timeout: Optional[float]) -> None:
        if timeout is not None and timeout <= 0:
            return
        with self._lock:
            self._conds.add(cond)
        cond.wait(self.POLL)


# ---- paths and values ------------------------------------------------------------------------------------------------

SEGMENT = re.compile(r"[A-Za-z0-9_]+\Z")
PATH_HINT = "a path is names of letters, digits and _ joined by dots, such as sm.act.drive.phase"


def parts_of(path, what: str = "path") -> tuple:
    """a dotted path's parts; ValueError when it is none"""
    if not isinstance(path, str) or not path:
        raise ValueError(f"{what} {path!r}: {PATH_HINT}")
    parts = tuple(path.split("."))
    for part in parts:
        if not SEGMENT.match(part):
            raise ValueError(f"{what} {path!r}: {PATH_HINT}")
    return parts


def under(path: str, prefix: str) -> bool:
    """whether path is prefix or below it"""
    return path == prefix or path.startswith(prefix + ".")


def pick(value, parts: Iterable[str]):
    """the value at parts inside value (a digit steps into a list, 1 the first), or MISSING"""
    for part in parts:
        if isinstance(value, dict) and part in value:
            value = value[part]
        elif isinstance(value, list) and part.isdigit() and 1 <= int(part) <= len(value):
            value = value[int(part) - 1]
        else:
            return MISSING
    return value


def _empty(v) -> bool:
    return isinstance(v, (dict, list)) and not v


def same(a, b) -> bool:
    """equal as the game's values are: true is no 1, tables are compared deep, and an empty table is one whether it
    came as {} or []"""
    if a is MISSING or b is MISSING:
        return a is b
    if isinstance(a, bool) or isinstance(b, bool):
        return isinstance(a, bool) and isinstance(b, bool) and a == b
    if isinstance(a, dict) and isinstance(b, dict):
        return a.keys() == b.keys() and all(same(v, b[k]) for k, v in a.items())
    if isinstance(a, list) and isinstance(b, list):
        return len(a) == len(b) and all(same(x, y) for x, y in zip(a, b))
    if _empty(a) and _empty(b):
        return True
    if isinstance(a, (dict, list)) or isinstance(b, (dict, list)):
        return False
    return a == b


def matches(value, want) -> bool:
    """match: only the fields given are compared (a table inside the same way), a list by its first items"""
    if isinstance(want, dict):
        if not want:
            return isinstance(value, (dict, list))
        return isinstance(value, dict) and all(k in value and matches(value[k], w) for k, w in want.items())
    if isinstance(want, list):
        if not want:
            return isinstance(value, (dict, list))
        return isinstance(value, list) and len(value) >= len(want) and all(matches(v, w) for v, w in zip(value, want))
    return same(value, want)


def clone(value):
    """a copy of a value that nobody else holds"""
    return copy.deepcopy(value) if isinstance(value, (dict, list)) else value


def _number(v) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool) and v == v


def _whole(v) -> Optional[int]:
    """a seq as an int (JSON may bring 5.0), or None"""
    if isinstance(v, bool) or not isinstance(v, (int, float)) or v != v or v != int(v):
        return None
    return int(v)


def record_of(item) -> tuple:
    """(record, epoch, prev) of what a feed brought: a record itself, or an item heard from the source `state` whose
    data is the record; epoch and prev when the item or the record names them. (None, None, None): it is neither"""
    if not isinstance(item, dict):
        return None, None, None
    rec = item
    if not isinstance(item.get("path"), str) or "seq" not in item:
        rec = item.get("data")
        if not isinstance(rec, dict):
            return None, None, None
    seq = _whole(rec.get("seq"))
    if seq is None or not isinstance(rec.get("path"), str) or not rec["path"]:
        return None, None, None
    if type(rec["seq"]) is not int:
        rec = dict(rec, seq=seq)
    return rec, rec.get("epoch", item.get("epoch")), _whole(rec.get("prev", item.get("prev")))


# ---- conditions ------------------------------------------------------------------------------------------------------

JUDGES = ("eq", "ne", "has", "among", "match", "gt", "lt", "near", "changed", "note")
COND_HINT = ('a condition is a leaf {"path": "sm.act.drive.phase", "eq": "running"} (one of eq, ne, has, among, match, '
             'gt, lt, near with within, changed, note), or {"all": [...]}, {"any": [...]}, {"none": [...]} of '
             'conditions')


class _Leaf:
    __slots__ = ("path", "parts", "op", "arg", "within")

    def __init__(self, path, parts, op, arg, within):
        self.path, self.parts, self.op, self.arg, self.within = path, parts, op, arg, within

    def test(self, v) -> bool:
        op, arg = self.op, self.arg
        if op == "has":
            return (v is not MISSING) == arg
        if op == "ne":
            return v is MISSING or not same(v, arg)
        if v is MISSING:
            return False
        if op == "eq":
            return same(v, arg)
        if op == "among":
            return any(same(v, a) for a in arg)
        if op == "match":
            return matches(v, arg)
        if not _number(v):
            return False
        if op == "gt":
            return v > arg
        if op == "lt":
            return v < arg
        return abs(v - arg) <= self.within              # near


class Cond:
    """a condition of the state layer, checked once when it is made (ValueError says what is wrong and how to write
    it). A leaf names a path and one judgement:

        {"path": "ui.window.MailFrame.open", "eq": True}       (also ("ui.window.MailFrame.open", {"eq": True}))
        eq, ne       equal, not equal (tables deep; no value is not equal to anything)
        has          True: there is a value; False: there is none
        among        one of a list of values
        match        a table: only the fields given are compared; a list: its first items
        gt, lt       numbers
        near, within a number within `within` of `near`
        changed      True: a write came to this cell (or below it, or changed this field of it) since the wait began
        note         True, or a table matched as match: a note came to this cell since the wait began

    and {"all": [...]}, {"any": [...]}, {"none": [...]} join conditions. The path may go on into a cell whose value
    is a table (sm.act.drive.end.reason). holds(get) judges it now: get(path) gives the value or MISSING (a nested
    dict will do); changed and note need the latches of a wait (begin(), saw(...)), which Store.when and wait keep"""

    def __init__(self, spec):
        if isinstance(spec, Cond):
            spec = spec.spec
        self.spec = spec
        self._leaves: list = []
        self._root = self._build(spec, "the condition")
        self.paths = tuple(dict.fromkeys(leaf.path for leaf in self._leaves))
        self._events = tuple(i for i, leaf in enumerate(self._leaves) if leaf.op in ("changed", "note"))
        self.latching = bool(self._events)

    @classmethod
    def of(cls, spec) -> "Cond":
        return spec if isinstance(spec, Cond) else cls(spec)

    def __repr__(self):
        return f"Cond({self.spec!r})"

    def _build(self, spec, where: str):
        if isinstance(spec, Cond):
            spec = spec.spec
        if isinstance(spec, (list, tuple)):
            if len(spec) == 2 and isinstance(spec[0], str) and isinstance(spec[1], dict):
                return self._leaf(spec[0], dict(spec[1]), where)
            raise ValueError(f'{where}: a list is no condition; join conditions with {{"all": [...]}}: {COND_HINT}')
        if not isinstance(spec, dict):
            raise ValueError(f"{where}: {spec!r} is no condition: {COND_HINT}")
        groups = [k for k in ("all", "any", "none") if k in spec]
        if groups:
            group = groups[0]
            if len(spec) != 1:
                raise ValueError(f"{where}: {group} stands alone in its object (it has "
                                 f"{', '.join(sorted(map(str, spec)))}): {COND_HINT}")
            kids = spec[group]
            if not isinstance(kids, (list, tuple)) or not kids:
                raise ValueError(f"{where}: {group} is a list of one condition or more: {COND_HINT}")
            return (group, tuple(self._build(k, f"{where}.{group}[{i}]") for i, k in enumerate(kids)))
        judge = dict(spec)
        path = MISSING
        for key in ("path", 1, "1"):
            if key in judge:
                path = judge.pop(key)
                break
        if path is MISSING:
            raise ValueError(f"{where}: a leaf names its path: {COND_HINT}")
        return self._leaf(path, judge, where)

    def _leaf(self, path, judge: dict, where: str):
        parts = parts_of(path, f"{where}: path")
        within = judge.pop("within", None)
        ops = list(judge)
        if len(ops) != 1 or ops[0] not in JUDGES:
            raise ValueError(f"{where}: {path} takes one judgement of {', '.join(JUDGES)} (it has "
                             f"{', '.join(map(str, ops)) or 'none'}): {COND_HINT}")
        op, arg = ops[0], judge[ops[0]]
        if op == "has" and not isinstance(arg, bool):
            raise ValueError(f"{where}: {path}: has is true (there is a value) or false (there is none)")
        if op == "changed" and arg is not True:
            raise ValueError(f"{where}: {path}: changed is true (a write came since the wait began)")
        if op == "note" and arg is not True and not isinstance(arg, dict):
            raise ValueError(f"{where}: {path}: note is true (any note) or a table the note's data is matched with")
        if op == "among" and (not isinstance(arg, (list, tuple)) or not arg):
            raise ValueError(f"{where}: {path}: among is a list of values, any of which holds")
        if op in ("gt", "lt", "near") and not _number(arg):
            raise ValueError(f"{where}: {path}: {op} is a number")
        if op == "near" and (not _number(within) or within < 0):
            raise ValueError(f'{where}: {path}: near comes with within, how far off it may be: {{"near": 1.57, '
                             f'"within": 0.05}}')
        if op != "near" and within is not None:
            raise ValueError(f"{where}: {path}: within belongs to near")
        if op == "among":
            arg = list(arg)
        self._leaves.append(_Leaf(path, parts, op, arg, within))
        return ("leaf", len(self._leaves) - 1)

    def touches(self, path: str) -> bool:
        """whether a record on path can change what this condition says"""
        return any(under(path, p) or under(p, path) for p in self.paths)

    def begin(self) -> list:
        """the latches of one wait: what changed and note leaves have seen since it began (nothing yet)"""
        return [False] * len(self._leaves)

    def saw(self, latches: list, rec: dict, before=MISSING, after=MISSING) -> None:
        """a record came during the wait: its changed and note leaves remember it. before, after: the cell's value
        before and after the record (for a changed leaf that names a field inside the cell)"""
        path = rec.get("path")
        for i in self._events:
            if latches[i]:
                continue
            leaf = self._leaves[i]
            if leaf.op == "note":
                if "note" in rec and path == leaf.path and (leaf.arg is True or matches(rec["note"], leaf.arg)):
                    latches[i] = True
            elif "note" not in rec:
                if under(path, leaf.path):
                    latches[i] = True
                elif under(leaf.path, path):
                    rest = leaf.parts[len(path.split(".")):]
                    latches[i] = not same(pick(before, rest), pick(after, rest))

    def holds(self, get, latches: Optional[list] = None) -> bool:
        """whether it holds now. get(path) -> the value or MISSING, or a nested dict to read from"""
        if isinstance(get, dict):
            root = get

            def get(path):
                return pick(root, path.split("."))
        return self._eval(self._root, get, latches)

    def _eval(self, node, get, latches) -> bool:
        kind = node[0]
        if kind == "all":
            return all(self._eval(k, get, latches) for k in node[1])
        if kind == "any":
            return any(self._eval(k, get, latches) for k in node[1])
        if kind == "none":
            return not any(self._eval(k, get, latches) for k in node[1])
        leaf = self._leaves[node[1]]
        if leaf.op in ("changed", "note"):
            return bool(latches and latches[node[1]])
        return leaf.test(get(leaf.path))


# ---- a tree: cells, records, those who listen ------------------------------------------------------------------------

class _Watch:
    """a condition someone waits for: judged under the store's lock each time a record may have changed it"""
    __slots__ = ("cond", "fn", "once", "read", "latches", "held", "result", "token")

    def __init__(self, cond: Cond, fn, once: bool, read=()):
        self.cond, self.fn, self.once, self.read = cond, fn, once, tuple(read)
        self.latches = cond.begin()
        self.held = False
        self.result: Optional[dict] = None
        self.token = 0

    def check(self, store: "Store", rec: Optional[dict] = None) -> None:
        ok = self.cond.holds(store._value, self.latches)
        if not ok:
            self.held = False
            return
        if self.held:
            return
        self.held = True
        result = {"ok": True, "seq": rec["seq"] if rec else store.seq}
        if rec:
            result["rec"] = rec
        if self.read:                                    # as they are at this moment: listeners hear of it later
            result["values"] = {p: (None if v is MISSING else clone(v))
                                for p, v in ((p, store._value(p)) for p in self.read)}
        if self.once:
            store._watches.pop(self.token, None)
        elif self.cond.latching:                         # the next write or note makes it hold again
            self.latches, self.held = self.cond.begin(), False
        if self.fn is None:                              # a wait() blocks for it
            self.result = result
            store._cv.notify_all()
        else:
            store._out.append((self.fn, (result,)))


class Store:
    """cells by dotted path and those who listen: what Tree (written here) and Mirror (a copy of the game's) share.

    A value is plain data (text, numbers, true / false, tables of them). Reading: get(path) (the path may go into a
    table), has(path), snapshot(prefix), seq_of(path), records(prefix). Listening: on(prefix, fn) gives fn(record)
    each record at or below prefix (or of a cell prefix lies in), in order; when(cond, fn) calls fn({ok, seq, rec?})
    when the condition comes to hold; wait(cond, timeout) blocks for it; on_sync(fn) tells of whole reads (a
    Mirror's); off(token) ends any of them. A change is in the tree before its listeners hear of it, and they hear the
    records one after another: by then the tree may be further on; the value of that moment is the record's `to`.
    Functions run on the thread that brought the record, outside the store's lock; what one raises goes to stderr"""

    def __init__(self, *, clock: Optional[Clock] = None, keep: int = RING):
        self.clock = clock or Clock()
        self._lock = threading.RLock()
        self._cv = threading.Condition(self._lock)
        self._root: dict = {}
        self._seqs: dict = {}                            # cell path -> the seq of the last write to it
        self._floor = 0                                  # writes up to this seq are in the tree already
        self.seq = 0                                     # the newest record's seq
        self.ready = True
        self._tokens = itertools.count(1)
        self._subs: dict = {}                            # token -> (prefix or None, fn)
        self._watches: dict = {}                         # token -> _Watch
        self._syncs: dict = {}                           # token -> fn(info)
        self._ticks: dict = {}                           # token -> fn()
        self._out: collections.deque = collections.deque()      # (fn, args) still to be told
        self._telling = False
        self._ring: collections.deque = collections.deque(maxlen=max(1, int(keep)))
        self._evicted = 0                                # the newest seq the ring let go of

    # ---- reading

    def _value(self, path: str):
        return pick(self._root, path.split("."))

    def get(self, path: str, default=None):
        """the value at path (a copy), default when there is none"""
        parts = parts_of(path)
        with self._lock:
            v = pick(self._root, parts)
            return default if v is MISSING else clone(v)

    def has(self, path: str) -> bool:
        parts = parts_of(path)
        with self._lock:
            return pick(self._root, parts) is not MISSING

    def snapshot(self, prefix: Optional[str] = None):
        """a copy of the branch at prefix as nested dicts (the whole tree without one); {} when nothing is there"""
        with self._lock:
            v = self._root if prefix is None else pick(self._root, parts_of(prefix))
            return {} if v is MISSING else clone(v)

    def seq_of(self, path: str) -> Optional[int]:
        """the seq of the last record that wrote the cell path; None when no record of it was seen"""
        with self._lock:
            return self._seqs.get(path)

    def records(self, prefix: Optional[str] = None, since: int = 0) -> list:
        """the records kept (the last RING) at or below prefix with a seq above since, oldest first"""
        with self._lock:
            return [dict(r) for r in self._ring
                    if r["seq"] > since and (prefix is None or under(r["path"], prefix))]

    def holds(self, cond) -> bool:
        """whether a condition holds now (its changed and note leaves do not: they need a wait)"""
        cond = Cond.of(cond)
        with self._lock:
            return cond.holds(self._value)

    # ---- listening

    def on(self, prefix: Optional[str], fn: Callable[[dict], Any]) -> int:
        """fn(record) for each record at or below prefix, and of a cell that prefix lies in (None: every record);
        the token for off()"""
        if prefix is not None:
            parts_of(prefix, "prefix")
        if not callable(fn):
            raise TypeError("on: fn(record) is a function")
        with self._lock:
            token = next(self._tokens)
            self._subs[token] = (prefix, fn)
        return token

    def on_sync(self, fn: Callable[[dict], Any]) -> int:
        """fn(info) after each read of the game (a Mirror's): {full, new, lost, reload, ended, epoch, seq}"""
        with self._lock:
            token = next(self._tokens)
            self._syncs[token] = fn
        return token

    def on_tick(self, fn: Callable[[], Any]) -> int:
        """fn() each time tick() is called (what needs time to pass: an executor's beat watch)"""
        with self._lock:
            token = next(self._tokens)
            self._ticks[token] = fn
        return token

    def off(self, token) -> None:
        with self._lock:
            for table in (self._subs, self._watches, self._syncs, self._ticks):
                table.pop(token, None)

    def when(self, cond, fn: Callable[[dict], Any], *, once: bool = True, read: Iterable[str] = ()) -> int:
        """fn({ok: True, seq, rec?}) when cond comes to hold: now when it holds already, else with the record that
        made it. once=False: each time it comes to hold again. read: paths whose values at that moment come along
        as values {path: value} (by the time fn runs the tree may be further on). The token for off()"""
        cond = Cond.of(cond)
        if not callable(fn):
            raise TypeError("when: fn(result) is a function")
        self._known(cond)
        watch = _Watch(cond, fn, once, read)
        with self._lock:
            watch.token = next(self._tokens)
            self._watches[watch.token] = watch
            watch.check(self)
        self._tell()
        return watch.token

    def wait(self, cond, timeout: Optional[float] = None, *, fail=None, read: Iterable[str] = ()) -> dict:
        """blocks until cond holds: {ok: True, seq, rec?} (rec: the record that made it hold; none when it held
        already). After timeout seconds of the clock: {ok: False, seq, timeout: True}. fail: another condition; when
        it comes to hold first: {ok: False, seq, failed: True, rec?}. read: paths whose values at that moment come
        along as values {path: value}. Judged here, nothing is asked of the game. Not on the thread that feeds this
        store when the record waited for is yet to come: it could not come"""
        cond = Cond.of(cond)
        failing = Cond.of(fail) if fail is not None else None
        self._known(cond)
        if failing is not None:
            self._known(failing)
        with self._cv:
            good = _Watch(cond, None, True, read)
            bad = _Watch(failing, None, True, read) if failing is not None else None
            for watch in (good, bad):
                if watch is not None:
                    watch.token = next(self._tokens)
                    self._watches[watch.token] = watch
            good.check(self)
            if bad is not None and good.result is None:
                bad.check(self)
            deadline = None if timeout is None else self.clock.now() + max(0.0, timeout)
            try:
                while good.result is None and (bad is None or bad.result is None):
                    left = None if deadline is None else deadline - self.clock.now()
                    if left is not None and left <= 0:
                        break
                    self.clock.wait(self._cv, left)
            finally:
                for watch in (good, bad):
                    if watch is not None:
                        self._watches.pop(watch.token, None)
            if good.result is not None:
                return good.result
            if bad is not None and bad.result is not None:
                return dict(bad.result, ok=False, failed=True)
            return {"ok": False, "seq": self.seq, "timeout": True}

    def tick(self) -> None:
        """what needs time to pass: calls the on_tick functions (a Mirror also looks after its reads)"""
        with self._lock:
            fns = list(self._ticks.values())
        for fn in fns:
            self._run(fn)

    def _known(self, cond: Cond) -> None:
        """a condition's paths are ones this store can have (a Mirror: below its prefixes)"""

    # ---- the tree itself (under the lock)

    def _put(self, parts: tuple, value) -> None:
        node = self._root
        for part in parts[:-1]:
            child = node.get(part)
            if not isinstance(child, dict):
                child = node[part] = {}
            node = child
        node[parts[-1]] = value

    def _remove(self, parts: tuple) -> None:
        trail, node = [], self._root
        for part in parts[:-1]:
            child = node.get(part) if isinstance(node, dict) else None
            if not isinstance(child, dict):
                return
            trail.append((node, part))
            node = child
        if isinstance(node, dict):
            node.pop(parts[-1], None)
        for parent, part in reversed(trail):             # a branch with no cell left is no branch
            if parent[part]:
                break
            del parent[part]

    def _keep(self, rec: dict) -> None:
        if len(self._ring) == self._ring.maxlen:
            self._evicted = self._ring[0]["seq"]
        self._ring.append(rec)

    def _apply(self, rec: dict) -> bool:
        """one record into the tree; False when a newer write of its cell is there already"""
        path, seq = rec["path"], rec["seq"]
        parts = tuple(path.split("."))
        note = "note" in rec
        if not note and seq <= self._seqs.get(path, self._floor):
            return False
        before = pick(self._root, parts)
        if note:
            after = before
        elif rec.get("gone") or "to" not in rec or rec["to"] is None:
            self._remove(parts)
            after = MISSING
        else:
            after = rec["to"]
            self._put(parts, clone(after))
        if not note:
            self._seqs[path] = seq
        if seq > self.seq:
            self.seq = seq
        self._keep(rec)
        self._notify(rec, before, after)
        return True

    def _notify(self, rec: dict, before, after) -> None:
        path = rec["path"]
        for watch in list(self._watches.values()):
            if watch.cond.latching:
                watch.cond.saw(watch.latches, rec, before, after)
                watch.check(self, rec)
            elif watch.cond.touches(path):
                watch.check(self, rec)
        for prefix, fn in list(self._subs.values()):
            if prefix is None or under(path, prefix) or under(prefix, path):
                self._out.append((fn, (rec,)))

    def _synced(self, info: dict) -> None:
        with self._lock:
            for fn in self._syncs.values():
                self._out.append((fn, (info,)))

    @staticmethod
    def _run(fn, *args) -> None:
        try:
            fn(*args)
        except Exception:
            _say(f"{getattr(fn, '__name__', 'a function')} failed:")
            traceback.print_exc(file=sys.stderr)

    def _tell(self) -> None:
        """tells the listeners what waits for them, in order; one thread at a time (another's is told by it too)"""
        with self._lock:
            if self._telling:
                return
            self._telling = True
        try:
            while True:
                with self._lock:
                    if not self._out:
                        self._telling = False
                        return
                    fn, args = self._out.popleft()
                self._run(fn, *args)
        except BaseException:
            with self._lock:
                self._telling = False
            raise


class Tree(Store):
    """a state tree of this process: set / delete / note / patch write cells and make the records, as the game's tree
    does (a write of the value that is there already is nothing). What a local Machine writes to; FakeGame's tree.
    epoch: its session (the game's is the time it loaded)"""

    def __init__(self, *, clock: Optional[Clock] = None, keep: int = RING, epoch: Optional[int] = None):
        super().__init__(clock=clock, keep=keep)
        self.epoch = int(time.time()) if epoch is None else epoch

    def set(self, path: str, value, by: Optional[str] = None, cause: Optional[int] = None) -> Optional[dict]:
        """writes one cell: its record, or None when the value was there already"""
        recs = self._write([(path, value)], by, cause, False)
        return recs[0] if recs else None

    def delete(self, path: str, by: Optional[str] = None, cause: Optional[int] = None) -> Optional[dict]:
        """the cell is gone: its record, or None when there was none"""
        recs = self._write([(path, NONE)], by, cause, False)
        return recs[0] if recs else None

    def patch(self, values: dict, by: Optional[str] = None, cause: Optional[int] = None) -> list:
        """several cells at once ({path: value or NONE}): their records, with batch = the first one's seq"""
        return self._write(list(values.items()), by, cause, True)

    def note(self, path: str, data=True, by: Optional[str] = None, cause: Optional[int] = None) -> dict:
        """something happened at a cell (its value stays): the record"""
        parts_of(path)
        json.dumps(data, allow_nan=False)
        with self._lock:
            rec = self._record(path, by, cause)
            rec["note"] = clone(data)
            self._apply(rec)
        self._tell()
        return dict(rec)

    def _record(self, path: str, by, cause) -> dict:
        rec = {"seq": self.seq + 1, "t": round(self.clock.now(), 3), "by": by, "path": path}
        if cause is not None:
            rec["cause"] = cause
        return rec

    def _write(self, pairs: list, by, cause, batch: bool) -> list:
        for path, value in pairs:
            parts_of(path)
            if value is not NONE:
                json.dumps(value, allow_nan=False)       # plain data only (TypeError / ValueError says what is not)
        out = []
        with self._lock:
            first = None
            for path, value in pairs:
                now = pick(self._root, path.split("."))
                if value is NONE or value is None:
                    if now is MISSING:
                        continue
                elif now is not MISSING and same(now, value):
                    continue
                rec = self._record(path, by, cause)
                if value is NONE or value is None:
                    rec["gone"] = True
                else:
                    rec["to"] = clone(value)
                if batch:
                    first = rec["seq"] if first is None else first
                    rec["batch"] = first
                self._seqs.pop(path, None)               # (a seq of its own: always newer)
                self._apply(rec)
                out.append(dict(rec))
        self._tell()
        return out

    def changes(self, since: int = 0, prefixes: Optional[Iterable[str]] = None) -> dict:
        """the records after since (at or below prefixes): {seq, epoch, items, lost?}; lost: some of them are no
        longer kept"""
        wanted = list(prefixes) if prefixes else None
        with self._lock:
            items = [dict(r) for r in self._ring if r["seq"] > since
                     and (wanted is None or any(under(r["path"], p) for p in wanted))]
            out = {"seq": self.seq, "epoch": self.epoch, "items": items}
            if since < self._evicted:
                out["lost"] = True
            return out

    def clear(self, epoch: Optional[int] = None) -> None:
        """a new session, as after the game's reload: nothing in the tree, seq from 1 again, another epoch. No
        record tells of it"""
        with self._lock:
            self._root, self._seqs, self._floor, self.seq, self._evicted = {}, {}, 0, 0, 0
            self._ring.clear()
            self.epoch = self.epoch + 1 if epoch is None else epoch


# ---- the game's capabilities by name ---------------------------------------------------------------------------------

class Game:
    """the state layer's capabilities, one method each: the one place their names are made (PREFIX). call(name, args)
    is whatever reaches the game: ext.call, Client.call. Each returns the capability's answer as it came"""

    def __init__(self, call: Callable[[str, dict], Any]):
        self.call = call

    def _ask(self, name: str, **args):
        return self.call(cap(name), {k: v for k, v in args.items() if v is not None})

    def get(self, path: Optional[str] = None, *, prefix: Optional[str] = None, depth: Optional[int] = None):
        """a cell's value ({path}) or a branch ({prefix, depth?})"""
        return self._ask("state.get", path=path, prefix=prefix, depth=depth)

    def changes(self, since: Optional[int] = None, prefixes: Optional[Iterable[str]] = None,
                epoch=None) -> dict:
        return self._ask("state.changes", since=since, prefixes=list(prefixes) if prefixes else None, epoch=epoch)

    def watch(self, prefixes: Iterable[str], seconds: float):
        return self._ask("state.watch", prefixes=list(prefixes), seconds=seconds)

    def wait(self, until, timeout: Optional[float] = None, since: Optional[int] = None, fail=None):
        """the game's own wait (its answer, or {wait, seq} and later the event kit.state.waited); a Mirror's wait
        asks nothing"""
        return self._ask("state.wait", until=until, timeout=timeout, since=since, fail=fail)

    def machines(self):
        return self._ask("sm.list")

    def status(self, machine: str):
        return self._ask("sm.status", machine=machine)

    def pause(self, machine: str):
        return self._ask("sm.pause", machine=machine)

    def cancel(self, machine: str):
        return self._ask("sm.cancel", machine=machine)

    def resume(self, machine: str):
        """(a Do capability: it answers with a proposal the player confirms)"""
        return self._ask("sm.resume", machine=machine)

    def wait_end(self, machine: str, run: Optional[int] = None, timeout: Optional[float] = None):
        return self._ask("sm.wait", machine=machine, run=run, timeout=timeout)

    def post(self, machine: str, run: int, event: str, data=None):
        """an event into a machine's mailbox in the game: the one way down (what this computer reports back)"""
        return self._ask("sm.post", machine=machine, run=run, event=event, data=data)


def _seq_in(answer) -> Optional[int]:
    return _whole(answer.get("seq")) if isinstance(answer, dict) else _whole(answer)


def _epoch_in(answer):
    return answer.get("epoch") if isinstance(answer, dict) else None


# ---- the mirror ------------------------------------------------------------------------------------------------------

class Mirror(Store):
    """a read-only copy of the game's state tree at and below prefixes.

    It is fed and it reads; how the records come is not its business:
      feed(item)         one record, or an item heard from the source `state` whose data is one (epoch, prev: on the
                         item, the record, or given by name). Records of other prefixes are left out, one that came
                         before is dropped, in whatever order they come the newest write of a cell stays.
      feed_event(data)   what the bus event kit.state carries: {epoch, items}, or {epoch, seq, more: true}
      resync(full=False) asks the game what it missed (state.changes since the last seq it is sure of); a whole read
                         (state.watch, state.get of each prefix, state.changes) the first time, when the game says
                         lost or reset, and when its epoch changed
      tick()             every quarter second or so (follow() does it): the first read and its retries, the watch's
                         renewal, the check of gaps that may be none, the on_tick functions
    call(name, args): what asks the game (ext.call); without one it is a copy fed by hand, nothing is ever read.

    Gaps. A seq counts the whole tree, so the records of some prefixes skip numbers by nature. A record whose `prev`
    (the seq of the record the game sent before it on this feed) was never seen here is a gap for sure: the mirror
    reads at once. Without prev a jump may be a gap: the mirror asks state.changes, at most every `verify` seconds
    (longer, up to verify_max, while it keeps finding nothing). more, lost, another epoch: read at once.

    The game reloaded (epoch changed): every machine in the copy that had not ended ends here, phase failed, end
    {reason: "reload"} (records with reload: true), then the copy is read anew (records with resync: true for what
    differs; so after any whole read) and on_sync gets {reload: True, ended: [names]}.

    ready: the first read is done; stale: the last read failed (error says why; tick tries again); epoch; seq.
    lease: seconds each state.watch asks for (renewed at half; 0: only around a whole read). usable: fn() -> whether
    the game can be asked at all now (follow(): the extension has answered initialize); while it says no, nothing is
    asked and nothing counts as failed"""

    def __init__(self, prefixes: Iterable[str], call: Optional[Callable[[str, dict], Any]] = None, *,
                 clock: Optional[Clock] = None, lease: float = LEASE, verify: float = VERIFY,
                 verify_max: float = VERIFY_MAX, keep: int = RING, usable: Optional[Callable[[], bool]] = None):
        super().__init__(clock=clock, keep=keep)
        if isinstance(prefixes, str):
            prefixes = [prefixes]
        wanted = []
        for p in prefixes:
            parts_of(p, "prefix")
            if p not in wanted:
                wanted.append(p)
        if not wanted:
            raise ValueError('Mirror: name the prefixes to copy, such as ["sm.act.drive"]')
        self.prefixes = tuple(p for p in wanted if not any(p != q and under(p, q) for q in wanted))
        self.game = Game(call) if call is not None else None
        self.usable = usable
        self.lease = max(0.0, float(lease or 0))
        self.verify, self.verify_max = max(0.0, float(verify)), max(float(verify), float(verify_max))
        self.epoch = None
        self.ready = call is None
        self.stale = False
        self.error: Optional[str] = None
        self.gaps = 0                                    # jumps and gaps seen
        self.reads = 0                                   # whole reads done
        self.ticker: Optional["Ticker"] = None           # follow() sets them
        self.pump: Optional["Pump"] = None
        self._sync = threading.Lock()                    # one read of the game at a time
        self._cells: set = set()                         # the paths records wrote: these are cells, for sure
        self._seen: dict = {}                            # seq -> (path, t) of the records fed
        self._seen_order: collections.deque = collections.deque()
        self._sure = 0                                   # every record up to this seq is here
        self._doubt = False                              # a jump that may be a gap
        self._verify_at = 0.0
        self._verify_wait = self.verify
        self._lease_at = 0.0
        self._retry_at = 0.0
        self._retries = 0

    def _known(self, cond: Cond) -> None:
        for path in cond.paths:
            if not self._mine(path):
                raise ValueError(f"{path} is not in this mirror (it copies {', '.join(self.prefixes)}): mirror its "
                                 f"prefix too, or the condition can never hold")

    def _mine(self, path: str) -> bool:
        return any(under(path, p) or under(p, path) for p in self.prefixes)

    def use_clock(self, clock: Clock) -> None:
        """another clock (a test's FakeClock): what was due by the old one is due now"""
        with self._lock:
            self.clock = clock
            self._verify_at = self._lease_at = self._retry_at = 0.0

    # ---- what the feed brings

    def feed(self, item, *, epoch=None, prev: Optional[int] = None) -> bool:
        """one record or heard item; True when it changed the copy or was a note (False: not a record, another
        prefix, here already, or older than what is here)"""
        rec, e, p = record_of(item)
        if rec is None:
            _say(f"Mirror.feed: no record in {item!r:.120}")
            return False
        if not any(under(rec["path"], q) for q in self.prefixes):
            return False
        epoch = e if epoch is None else epoch
        prev = p if prev is None else prev
        fresh = False                                    # the game was read because of this very record
        if self.game is not None and not self.ready:
            self._maintain()
            if not self.ready:
                return False
            fresh = True
        if epoch is not None and self.epoch is not None and epoch != self.epoch:
            if self.game is None:
                self._reloaded_by_hand(epoch)
            else:
                self._ask_soon()                         # (the read finds the other epoch and reads everything)
                self._maintain()
                fresh = True
        elif epoch is not None and self.epoch is None and self.game is None:
            self.epoch = epoch
        with self._lock:
            applied = self._take(rec, prev, fresh)
        self._tell()
        self._maintain()
        return applied

    def _fits(self, rec: dict) -> bool:
        """whether a write is what the copy has in that cell now"""
        if "note" in rec:
            return False
        now = pick(self._root, rec["path"].split("."))
        return now is MISSING if rec.get("gone") or rec.get("to") is None else same(now, rec["to"])

    def _ask_soon(self) -> None:
        """something was missed for sure: the next _maintain asks the game (when it is not waiting to try again)"""
        with self._lock:
            self._doubt, self._verify_wait, self._verify_at = True, self.verify, 0.0

    def _remember(self, seq: int, key: tuple) -> None:
        self._cells.add(key[0])
        self._seen[seq] = key
        self._seen_order.append(seq)
        while len(self._seen_order) > 2 * RING:
            self._seen.pop(self._seen_order.popleft(), None)

    def _take(self, rec: dict, prev: Optional[int], fresh: bool = False) -> bool:
        """one record into the copy (under the lock): whether it changed it or was a note"""
        seq, key = rec["seq"], (rec["path"], rec.get("t"))
        known = self._seen.get(seq)
        if known == key:
            return False                                 # the same record again
        if known is not None:                            # another record with that seq: the game counts anew
            if self.game is not None:
                self._ask_soon()
            return False
        if seq <= self._floor:                           # the whole read had it already (it was on its way), unless
            if self.game is not None and not fresh and not self._fits(rec):     # the game counts anew: a doubt
                self._doubt = True
            return False
        if seq == self._sure + 1:
            self._sure = seq                             # nothing can lie between
        elif prev is not None:
            if prev > self._sure and prev not in self._seen:
                self.gaps += 1                           # the record before it never came: a gap for sure
                if self.game is not None:
                    self._ask_soon()
        elif seq > self._sure:
            if not self._doubt:
                self.gaps += 1
            self._doubt = self.game is not None          # a jump: a gap, or records of other prefixes
        self._remember(seq, key)
        return self._apply(rec) or "note" in rec

    def feed_event(self, event) -> None:
        """the data of one kit.state event (or the event as Client.events gives it)"""
        data = event
        if isinstance(event, dict) and isinstance(event.get("data"), dict) and "items" not in event \
                and "more" not in event:
            data = event["data"]
        if not isinstance(data, dict):
            return
        epoch = data.get("epoch")
        if data.get("more"):                             # too much for one event: read it by seq
            if self.game is not None:
                self._ask_soon()
                self._maintain()
            return
        for item in data.get("items") or ():
            self.feed(item, epoch=epoch)

    def _reloaded_by_hand(self, epoch) -> None:
        """a copy fed by hand hears of another epoch: its machines end, and nothing of the old session stays"""
        with self._lock:
            ended = self._end_machines()
            self._install({}, 0)
            self._forget()
            self.seq, self.epoch = 0, epoch
            self._synced({"full": True, "new": 0, "lost": False, "reload": True, "ended": ended, "epoch": epoch,
                          "seq": 0})
        self._tell()

    def _forget(self) -> None:
        self._seen.clear()
        self._seen_order.clear()
        self._seqs.clear()
        self._sure, self._doubt = 0, False

    # ---- reading the game

    def resync(self, full: bool = False) -> bool:
        """asks the game what was missed (a whole read when full, or when it must be one); True when it answered.
        False: it did not (error says why, stale is True, tick tries again)"""
        if self.game is None:
            return True
        with self._sync:
            ok = self._read(full)
        self._tell()
        return ok

    def _read(self, full: bool, anew: bool = False) -> bool:
        try:
            info = self._read_all(anew=anew) if full or not self.ready else self._catch_up()
        except Exception as e:
            self._failed(e)
            return False
        if self.error is not None:
            _say(f"mirror of {', '.join(self.prefixes)}: reads the game again")
        self.error, self.stale, self._retries = None, False, 0
        self._verify_wait = self.verify if info["new"] or info["full"] else min(
            self.verify_max, max(self.verify, self._verify_wait * 2))
        self._verify_at = self.clock.now() + self._verify_wait
        self._synced(info)
        return True

    def _failed(self, e: Exception) -> None:
        text = f"{type(e).__name__}: {e}"
        if text != self.error:
            _say(f"mirror of {', '.join(self.prefixes)}: the game did not answer ({text}); trying again")
        reason = getattr(e, "reason", None)
        wait = 0.0 if reason == "starting" else RETRY[min(self._retries, len(RETRY) - 1)]
        self.error, self.stale = text, True
        self._retries += 1
        self._retry_at = self.clock.now() + wait

    def _catch_up(self) -> dict:
        args = {"since": self._sure, "prefixes": self.prefixes}
        if self.epoch is not None:
            args["epoch"] = self.epoch
        c = self.game.changes(**args)
        if not isinstance(c, dict):
            raise ValueError(f"{cap('state.changes')} answered {c!r:.80}, not {{seq, epoch, items}}")
        if c.get("epoch") is not None and self.epoch is not None and c["epoch"] != self.epoch:
            return self._read_all()
        if c.get("reset") or c.get("lost"):
            seq = _seq_in(c)                             # (a seq behind ours: the game counts anew, epoch or not)
            return self._read_all(lost=True, anew=bool(c.get("reset")) and seq is not None and seq < self._sure)
        with self._lock:
            new = self._items(c)
        return {"full": False, "new": new, "lost": False, "reload": False, "ended": [], "epoch": self.epoch,
                "seq": self.seq}

    def _items(self, c: dict) -> int:
        """the items of a changes answer into the copy (under the lock): how many were new"""
        new = 0
        for item in c.get("items") or ():
            rec, _, _ = record_of(item)
            if rec is None or not any(under(rec["path"], q) for q in self.prefixes):
                continue
            seq = rec["seq"]
            if seq in self._seen or seq <= self._floor:
                continue
            self._remember(seq, (rec["path"], rec.get("t")))
            if self._apply(rec) or "note" in rec:
                new += 1
        seq = _seq_in(c)
        if seq is not None:
            self._sure = max(self._sure, seq)
            self.seq = max(self.seq, seq)
        self._doubt = False
        return new

    def _read_all(self, lost: bool = False, anew: bool = False) -> dict:
        """a whole read: watch (the seq it starts from), each prefix, then the records since. anew: the caller knows
        the game counts anew (a reload), whether or not the answers name another epoch"""
        game, c, s0, branches = self.game, None, None, {}
        for _ in range(READS):
            s0 = _seq_in(game.watch(self.prefixes, self.lease or SYNC_LEASE))
            if s0 is None:
                raise ValueError(f"{cap('state.watch')} did not answer the tree's seq")
            branches = {p: game.get(prefix=p) for p in self.prefixes}
            c = game.changes(since=s0, prefixes=self.prefixes)
            if not isinstance(c, dict):
                raise ValueError(f"{cap('state.changes')} answered {c!r:.80}, not {{seq, epoch, items}}")
            if not (c.get("lost") or c.get("reset")):
                break
        else:
            raise RuntimeError(f"the game's records overflowed {READS} times while {', '.join(self.prefixes)} was read")
        epoch = c.get("epoch")
        with self._lock:
            reload = anew or (self.epoch is not None and epoch is not None and epoch != self.epoch)
            ended = self._end_machines() if reload else []
            if reload:
                self.seq = 0
            self._install(branches, s0)
            self._forget()
            self.epoch = epoch if epoch is not None else self.epoch
            self._sure = s0
            self.seq = max(self.seq, s0)
            new = self._items(c)
            self.ready = True
            self.reads += 1
            self._lease_at = self.clock.now() + (self.lease / 2 if self.lease else 0)
        return {"full": True, "new": new, "lost": lost, "reload": reload, "ended": ended, "epoch": self.epoch,
                "seq": self.seq}

    def _end_machines(self) -> list:
        """(under the lock) each machine of the copy that had not ended, ended by the reload: their names"""
        ended = []
        sm_branch = self._root.get("sm")
        for ext, names in sorted(sm_branch.items()) if isinstance(sm_branch, dict) else ():
            for name, node in sorted(names.items()) if isinstance(names, dict) else ():
                if not isinstance(node, dict) or node.get("phase") not in ACTIVE:
                    continue
                base = f"sm.{ext}.{name}"
                for path, value in ((base + ".phase", "failed"), (base + ".end", {"reason": "reload"})):
                    parts = tuple(path.split("."))
                    before = pick(self._root, parts)
                    rec = {"seq": self.seq, "t": None, "by": "reload", "path": path, "to": value, "reload": True}
                    self._put(parts, clone(value))
                    self._keep(rec)
                    self._notify(rec, before, value)
                ended.append(f"{ext}.{name}")
        return ended

    def _install(self, branches: dict, seq: int) -> None:
        """(under the lock) the copy becomes what a whole read gave; what differs is told as records with resync"""
        found = []
        for prefix in self.prefixes:
            parts = tuple(prefix.split("."))
            old = pick(self._root, parts)
            new = branches.get(prefix, MISSING)
            new = MISSING if new is None else new
            self._diff(prefix, old, new, found, seq)
            if new is MISSING:
                self._remove(parts)
            else:
                self._put(parts, clone(new))
        self._seqs.clear()
        self._floor = seq
        for rec, before, after in found:
            self._keep(rec)
            self._notify(rec, before, after)

    def _is_cell(self, path: str) -> bool:
        """whether path is a cell for sure: a record wrote it, or it is one of a machine's (sm.<ext>.<name>.phase,
        ....pub.<key>)"""
        if path in self._cells:
            return True
        parts = path.split(".")
        return parts[0] == "sm" and ((len(parts) == 4 and parts[3] in MACHINE_CELLS)
                                     or (len(parts) == 5 and parts[3] == "pub"))

    def _diff(self, path: str, old, new, out: list, seq: int) -> None:
        if same(old, new):
            return
        was, now = ({} if old is MISSING else old), ({} if new is MISSING else new)
        if isinstance(was, dict) and isinstance(now, dict) and not self._is_cell(path):
            told = len(out)                              # a branch (or a table nobody saw written): what is in it
            for key in sorted(set(was) | set(now), key=str):
                self._diff(f"{path}.{key}", was.get(key, MISSING), now.get(key, MISSING), out, seq)
            if len(out) > told:
                return
        rec = {"seq": seq, "t": None, "by": "resync", "path": path, "resync": True}
        if new is MISSING:
            rec["gone"] = True
        else:
            rec["to"] = clone(new)
        out.append((rec, old, new))

    # ---- time

    def tick(self) -> None:
        self._maintain()
        super().tick()

    def _maintain(self) -> None:
        """what is due: the first read and its retries, the watch, a check of a gap that may be none"""
        if self.game is None or (self.usable is not None and not self.usable()) \
                or not self._sync.acquire(blocking=False):
            return
        try:
            now = self.clock.now()
            if not self.ready or self.stale:
                if now >= self._retry_at:
                    self._read(False)
            else:
                if self.lease and now >= self._lease_at:
                    self._renew(now)
                if self._doubt and not self.stale and now >= self._verify_at:
                    self._read(False)
        finally:
            self._sync.release()
        self._tell()

    def _renew(self, now: float) -> None:
        try:
            answer = self.game.watch(self.prefixes, self.lease)
        except Exception as e:
            self._failed(e)
            return
        self._lease_at = now + self.lease / 2
        seq, epoch = _seq_in(answer), _epoch_in(answer)
        if (epoch is not None and self.epoch is not None and epoch != self.epoch) or \
                (seq is not None and seq < self._sure):  # another session: the game counts from 1 again
            self._read(True, anew=True)
        elif epoch is None:
            self._doubt = True                           # (it did not say: the next check asks with our epoch)

    # ---- machines in the copy

    def machines(self) -> list:
        """the machines in the copy, "<extension>.<name>" each"""
        with self._lock:
            sm_branch = self._root.get("sm")
            return [f"{ext}.{name}" for ext, names in sorted(sm_branch.items()) if isinstance(names, dict)
                    for name, node in sorted(names.items()) if isinstance(node, dict) and "phase" in node] \
                if isinstance(sm_branch, dict) else []

    def machine(self, name: str) -> "MachineView":
        return MachineView(self, name)

    def close(self) -> None:
        """ends what follow() started for it (its thread, its long-poll)"""
        for part in (self.ticker, self.pump):
            if part is not None:
                part.stop()


class MachineView:
    """one machine's cells in a store, read as fields: run, phase, state, end, waiting, beat, pub(key). name:
    "<extension>.<name>" (or the whole path sm.<extension>.<name>)"""

    def __init__(self, store: Store, name: str):
        self.store = store
        self.path = name if name.startswith("sm.") else f"sm.{name}"
        parts_of(self.path, "machine")
        self.name = self.path[3:]

    def _cell(self, cell: str, default=None):
        return self.store.get(f"{self.path}.{cell}", default)

    run = property(lambda self: self._cell("run"))
    phase = property(lambda self: self._cell("phase"))
    state = property(lambda self: self._cell("state"))
    end = property(lambda self: self._cell("end"))
    waiting = property(lambda self: self._cell("waiting"))
    beat = property(lambda self: self._cell("beat"))
    running = property(lambda self: self._cell("phase") == "running")
    final = property(lambda self: self._cell("phase") in FINAL)

    def pub(self, key: str, default=None):
        """what the machine published under key (pub.<key>)"""
        return self._cell(f"pub.{key}", default)

    def wait_end(self, run: Optional[int] = None, timeout: Optional[float] = None) -> dict:
        """blocks until the machine (its run `run`, when given) ended: {ok: True, run, phase, reason, detail?,
        result?}; {ok: False, timeout: True} after timeout seconds; {ok: False, replaced: True, run} when another run
        took its place"""
        cells = {name: f"{self.path}.{name}" for name in ("run", "phase", "end")}
        cond: dict = {"path": cells["phase"], "among": list(FINAL)}
        fail = None
        if run is not None:
            cond = {"all": [{"path": cells["run"], "eq": run}, cond]}
            fail = {"path": cells["run"], "gt": run}
        got = self.store.wait({"all": [cond, {"path": cells["end"], "has": True}]}, timeout, fail=fail,
                              read=cells.values())      # (as they were then: a reload's end is gone a moment later)
        if got.get("timeout"):
            return {"ok": False, "run": self.run, "timeout": True}
        was = got["values"]
        if not got["ok"]:
            return {"ok": False, "run": was[cells["run"]], "replaced": True}
        end = was[cells["end"]]
        return dict(end if isinstance(end, dict) else {}, ok=True, run=was[cells["run"]], phase=was[cells["phase"]])


# ---- a machine of this process ---------------------------------------------------------------------------------------

class MachineError(Exception):
    """what a machine refuses: reason is "busy" (it runs already), "closed", or "error" """

    def __init__(self, message: str, reason: str = "error"):
        super().__init__(message)
        self.message, self.reason = message, reason


class Event:
    """one event of a machine's mailbox: name, data (ev["key"] and ev.get("key") read a dict's fields), run, cause
    (the seq of the record that brought it about, when there is one)"""
    __slots__ = ("name", "data", "run", "cause", "kind", "scope")

    def __init__(self, name: str, data=None, run: Optional[int] = None, cause: Optional[int] = None,
                 kind: str = "user", scope=None):
        self.name, self.data, self.run, self.cause, self.kind, self.scope = name, data, run, cause, kind, scope

    def get(self, key, default=None):
        return self.data.get(key, default) if isinstance(self.data, dict) else default

    def __getitem__(self, key):
        return self.data[key]

    def __repr__(self):
        return f"Event({self.name!r}, {self.data!r}, run={self.run})"


class _Sleep:
    __slots__ = ("seconds",)

    def __init__(self, seconds):
        self.seconds = seconds


class _Until:
    __slots__ = ("cond", "timeout")

    def __init__(self, cond, timeout):
        self.cond, self.timeout = cond, timeout


def wait(seconds: float) -> _Sleep:
    """in an activity: `yield wait(1.0)` goes on after that many seconds of the machine's clock"""
    if not _number(seconds) or seconds < 0:
        raise ValueError("wait: seconds is a number, 0 or more")
    return _Sleep(float(seconds))


def wait_for(cond, timeout: Optional[float] = None) -> _Until:
    """in an activity: `r = yield wait_for(cond, 3)` goes on when the condition holds in the machine's source: r is
    {ok: True, seq, rec?}, or {ok: False, timeout: True} after timeout seconds"""
    if timeout is not None and (not _number(timeout) or timeout < 0):
        raise ValueError("wait_for: timeout is seconds, 0 or more")
    return _Until(Cond.of(cond), timeout)


class _Timer:
    __slots__ = ("due", "n", "name", "kind", "scope", "run", "every", "data", "dead")

    def __init__(self, due, n, name, kind, scope, run, every=None, data=None):
        self.due, self.n, self.name, self.kind, self.scope, self.run = due, n, name, kind, scope, run
        self.every, self.data, self.dead = every, data, False

    def __lt__(self, other):
        return (self.due, self.n) < (other.due, other.n)


class _React:
    """what a state does on an event: a transition, an action, an end"""
    __slots__ = ("to", "guard", "action", "end", "detail", "result")

    def __init__(self, to=None, guard=None, action=None, end=None, detail=None, result=None):
        self.to, self.guard, self.action, self.end, self.detail, self.result = to, guard, action, end, detail, result


class _State:
    __slots__ = ("path", "parent", "enter", "exit", "on", "every", "after", "when", "activity", "initial", "chain")

    def __init__(self, path, parent):
        self.path, self.parent = path, parent
        self.enter = self.exit = self.activity = self.initial = None
        self.on, self.every, self.after, self.when, self.chain = {}, {}, {}, {}, ()


MACHINE_KEYS = ("name", "title", "doc", "args", "needs", "beat", "initial", "states", "on_manual", "pause", "resume")
STATE_KEYS = ("title", "doc", "enter", "exit", "on", "every", "after", "when", "activity", "initial", "states")
REACT_KEYS = ("to", "guard", "action", "done", "fail", "detail", "result")
OUTER = ("pause", "resume", "cancel")
NAME = re.compile(r"[A-Za-z0-9_]+\Z")


class Machine:
    """a state machine of this process, with the meaning of the game's (ext:Machine). spec:

        {"initial": "walking",
         "beat": 1,                                        # seconds: the beat cell counts up while it runs
         "needs": {"when": cond, "timeout": 30},           # waits (phase waiting) until it holds; blocked after 30 s
         "states": {
           "walking": {
             "enter": fn(m, ev), "exit": fn(m, ev),        # clean up in exit: it runs however the state is left
             "every": {"steer": 0.1},                      # timers post events; only `on` says what an event does
             "after": {"give_up": 120},
             "when": {"stuck": cond},                      # posts the event each time the condition comes to hold
             "activity": gen(m, ev),                       # a generator: yield m.wait(1.0); m.wait_for(cond, 3)
             "on": {"steer": fn(m, ev),                    # an action
                    "turn": "turning",                     # a transition
                    "arrived": {"done": "arrived"},        # ends: done (its detail), or {"fail": "<a reason>"}
                    "stuck": {"to": "turning", "guard": fn(m, ev), "action": fn(m, ev)}},
             "states": {...}, "initial": "..."}}}          # one level of substates (named walking.side from outside)

    start(args) -> run begins a run (MachineError "busy" while one is active; restart=True ends that one with reason
    replaced). Everything then happens on the machine's own thread, one event at a time: handlers never run side by
    side, other threads only post(event, data), pause(), resume(), cancel(). An event of a run that is over is dropped
    (a line in notes). One transition: guard, exit actions (inner first), the action, enter actions (outer first),
    the state cell written (by = the event's name), then the new state's timers, whens and activity start. Leaving a
    state ends its every, after, when and activity (an event of theirs still in the mailbox is dropped). While
    paused, timers stand still and only resume / cancel are handled; the rest waits in the mailbox. After BUDGET (200)
    events in one go the machine lets go for a moment (stats["overruns"]).

    In a handler (m is the machine): m.data (a dict of the run, empty at its start), m.args, m.run, m.state,
    m.post(event, data), m.publish(key, value) (the cell pub.<key>), m.done(result=None, detail=None),
    m.fail(reason, detail=None) (reason one of REASONS), m.get(path) (reads the source), m.wait / m.wait_for (in an
    activity). A handler or activity that raises ends the run: failed, reason error, the error as detail.

    Its cells are in m.tree (a Tree of its own unless tree= shares one) under sm.<ext>.<name>: run, phase, state,
    end {reason, detail?, result?}, waiting, beat, pub.<key>; m.log() gives their records {seq, t, by, cause?, path,
    to}. Conditions (when, wait_for, needs) read source= (default: its tree): give a Mirror to react to the game.
    Nothing of it is written to the game's tree"""

    def __init__(self, spec: dict, *, name: Optional[str] = None, ext: str = "local", tree: Optional[Tree] = None,
                 source: Optional[Store] = None, clock: Optional[Clock] = None, budget: int = BUDGET,
                 log: Optional[Callable[[str], Any]] = None):
        if not isinstance(spec, dict):
            raise ValueError("Machine: spec is a dict {initial, states: {...}}")
        self.spec = spec
        self.name = name or spec.get("name") or "machine"
        for word, what in ((self.name, "name"), (ext, "ext")):
            if not isinstance(word, str) or not NAME.match(word):
                raise ValueError(f"Machine: {what} {word!r} is letters, digits and _")
        self.path = f"sm.{ext}.{self.name}"
        self.tree = tree if tree is not None else Tree(clock=clock)
        self.clock = clock or self.tree.clock
        self.source = source if source is not None else self.tree
        self.budget = max(1, int(budget))
        self._log = log if log is not None else _say
        self._states: dict = {}
        self._compile(spec)
        for cond in [c for _, c in self._needs] + [c for st in self._states.values() for c in st.when.values()]:
            self.source._known(cond)                     # (a Mirror: ValueError for a path it does not copy)
        self.run = 0
        self.phase: Optional[str] = None
        self.state: Optional[str] = None
        self.end: Optional[dict] = None
        self.data: dict = {}
        self.args: dict = {}
        self.stats = {"events": 0, "stale": 0, "ignored": 0, "overruns": 0}
        self.notes: collections.deque = collections.deque(maxlen=200)
        self._cv = threading.Condition()                 # the mailbox, the timers, the flags below
        self._control: collections.deque = collections.deque()
        self._mail: collections.deque = collections.deque()
        self._heap: list = []
        self._frozen: list = []                          # (timer, seconds left) while paused
        self._count = itertools.count(1)
        self._runs = 0                                   # run numbers given out
        self._starting = 0                               # starts not yet handled
        self._busy = False
        self._closed = False
        self._thread: Optional[threading.Thread] = None
        self._scopes: list = []                          # the active states, outer first: (path, scope)
        self._live: set = set()
        self._run_scope = None
        self._whens: dict = {}                           # scope -> the source's tokens
        self._acts: dict = {}                            # scope -> its activity (a generator)
        self._await: dict = {}                           # scope -> {ticket, token, timer}: what the activity waits for
        self._pubs: set = set()
        self._beat = 0
        self._end_req: Optional[tuple] = None
        self._need_token = None

    # ---- the spec

    def _compile(self, spec: dict) -> None:
        extra = sorted(str(k) for k in spec if k not in MACHINE_KEYS)
        if "confirm" in extra:
            raise ValueError("Machine: confirm is the game's (a proposal the player answers): a machine here has none")
        if extra:
            raise ValueError(f"Machine: the spec has no {', '.join(extra)} (it takes {', '.join(MACHINE_KEYS)})")
        states = spec.get("states")
        if not isinstance(states, dict) or not states:
            raise ValueError('Machine: states is a dict of one state or more: {"walking": {...}}')
        for name, s in states.items():
            self._state(name, s, None)
        self._initial = self._leaf_of(spec.get("initial"), None, "initial")
        for st in self._states.values():
            st.on = {ev: self._react(st, ev, h) for ev, h in st.on.items()}
        beat = spec.get("beat")
        if beat is not None and (not _number(beat) or beat <= 0):
            raise ValueError("Machine: beat is seconds, more than 0")
        self._beat_every = beat
        if spec.get("on_manual", "pause") not in ("pause", "cancel", "ignore"):
            raise ValueError("Machine: on_manual is pause, cancel or ignore")
        for hook in ("pause", "resume"):
            if spec.get(hook) is not None and not callable(spec[hook]):
                raise ValueError(f"Machine: {hook} is a function fn(m)")
        needs = spec.get("needs")
        self._needs: list = []                           # (what it says in the waiting cell, Cond)
        self._needs_timeout = None
        if needs is not None:
            if not isinstance(needs, dict) or any(k not in ("when", "machines", "timeout") for k in needs):
                raise ValueError("Machine: needs is {when: a condition, machines: {\"<ext>.<name>\": \"done\"}, "
                                 "timeout: seconds} (claims are the game's)")
            if needs.get("when") is not None:
                self._needs.append(({"when": needs["when"]}, Cond(needs["when"])))
            for other, phase in (needs.get("machines") or {}).items():
                if phase not in PHASES:
                    raise ValueError(f"Machine: needs.machines.{other}: {phase!r} is no phase ({', '.join(PHASES)})")
                self._needs.append(({"machine": other, "phase": phase},
                                    Cond({"path": f"sm.{other}.phase", "eq": phase})))
            timeout = needs.get("timeout")
            if timeout is not None and (not _number(timeout) or timeout < 0):
                raise ValueError("Machine: needs.timeout is seconds")
            self._needs_timeout = timeout

    def _state(self, name, s, parent: Optional[_State]) -> None:
        if not isinstance(name, str) or not NAME.match(name):
            raise ValueError(f"Machine: a state's name is letters, digits and _ ({name!r})")
        path = f"{parent.path}.{name}" if parent else name
        if not isinstance(s, dict):
            raise ValueError(f"Machine: state {path} is a dict (enter, exit, on, every, after, when, activity)")
        extra = sorted(str(k) for k in s if k not in STATE_KEYS)
        if "confirm" in extra:
            raise ValueError(f"Machine: state {path}: confirm is the game's (a proposal): a machine here has none")
        if extra:
            raise ValueError(f"Machine: state {path} has no {', '.join(extra)} (it takes {', '.join(STATE_KEYS)})")
        st = self._states[path] = _State(path, parent)
        st.chain = (parent.chain if parent else ()) + (path,)
        for key in ("enter", "exit", "activity"):
            fn = s.get(key)
            if fn is not None and not callable(fn):
                raise ValueError(f"Machine: state {path}: {key} is a function fn(m, ev)")
            setattr(st, key, fn)
        for key in ("every", "after"):
            timers = s.get(key) or {}
            if not isinstance(timers, dict) or any(not isinstance(ev, str) or not _number(sec) or sec < 0
                                                   or (key == "every" and sec <= 0) for ev, sec in timers.items()):
                raise ValueError(f"Machine: state {path}: {key} is {{event: seconds}}, such as "
                                 f'{{"steer": 0.1}} (the event\'s name is the key)')
            setattr(st, key, dict(timers))
        whens = s.get("when") or {}
        if not isinstance(whens, dict):
            raise ValueError(f"Machine: state {path}: when is {{event: a condition}}")
        st.when = {ev: Cond(c) for ev, c in whens.items()}
        on = s.get("on") or {}
        if not isinstance(on, dict):
            raise ValueError(f"Machine: state {path}: on is {{event: what it does}}")
        st.on = dict(on)
        subs = s.get("states")
        if subs is not None:
            if parent is not None:
                raise ValueError(f"Machine: state {path}: substates go one level deep only")
            if not isinstance(subs, dict) or not subs:
                raise ValueError(f"Machine: state {path}: states is a dict of one substate or more")
            for sub, ss in subs.items():
                self._state(sub, ss, st)
            st.initial = s.get("initial")
            if not isinstance(st.initial, str) or f"{path}.{st.initial}" not in self._states:
                raise ValueError(f"Machine: state {path}: initial names one of its substates "
                                 f"({', '.join(subs)})")
        elif s.get("initial") is not None:
            raise ValueError(f"Machine: state {path}: initial goes with states")

    def _leaf_of(self, target, at: Optional[_State], where: str) -> str:
        """the state a target names, seen from the state `at`: a sibling substate first, then a top state or a whole
        path; a state with substates means its initial one"""
        found = None
        if isinstance(target, str):
            if at is not None and at.parent is not None and f"{at.parent.path}.{target}" in self._states:
                found = f"{at.parent.path}.{target}"
            elif at is not None and f"{at.path}.{target}" in self._states:
                found = f"{at.path}.{target}"
            elif target in self._states:
                found = target
        if found is None:
            raise ValueError(f"Machine: {where}: {target!r} is no state (it has {', '.join(sorted(self._states))})")
        st = self._states[found]
        return f"{found}.{st.initial}" if st.initial else found

    def _react(self, st: _State, ev, h) -> _React:
        where = f"state {st.path}: on.{ev}"
        if not isinstance(ev, str) or not ev:
            raise ValueError(f"Machine: state {st.path}: an event's name is text")
        if ev in OUTER:
            raise ValueError(f"Machine: {where}: pause, resume and cancel are the machine's own")
        if isinstance(h, str):
            return _React(to=self._leaf_of(h, st, where))
        if callable(h):
            return _React(action=h)
        if not isinstance(h, dict) or any(k not in REACT_KEYS for k in h):
            raise ValueError(f"Machine: {where} is a state's name, a function fn(m, ev) or "
                             f"{{to, guard, action, done, fail, detail, result}}")
        for key in ("guard", "action"):
            if h.get(key) is not None and not callable(h[key]):
                raise ValueError(f"Machine: {where}: {key} is a function fn(m, ev)")
        if sum(k in h for k in ("to", "done", "fail")) > 1:
            raise ValueError(f"Machine: {where}: one of to, done and fail")
        r = _React(guard=h.get("guard"), action=h.get("action"), detail=h.get("detail"), result=h.get("result"))
        if "to" in h:
            r.to = self._leaf_of(h["to"], st, where)
        elif "done" in h:
            r.end = ("done", "done")
            if isinstance(h["done"], str) and r.detail is None:
                r.detail = h["done"]                     # {"done": "arrived"}: the behaviour's own word
            elif h["done"] is not True and not isinstance(h["done"], str) and r.result is None:
                r.result = h["done"]
        elif "fail" in h:
            if h["fail"] not in REASONS or h["fail"] == "done":
                raise ValueError(f"Machine: {where}: fail is a reason of {', '.join(REASONS[1:])} ({h['fail']!r} is "
                                 f"none; the behaviour's own words go in detail)")
            r.end = ("failed", h["fail"])
        return r

    # ---- from any thread

    def start(self, args: Optional[dict] = None, *, restart: bool = False, by: str = "start") -> int:
        """begins a run: its number. MachineError (reason busy) while a run is active, unless restart=True: that one
        ends first, cancelled with the reason replaced"""
        with self._cv:
            if self._closed:
                raise MachineError(f"{self.path} is closed", "closed")
            active = self._starting > 0 or self.phase in ACTIVE
            if active and not restart:
                raise MachineError(f"{self.path} is running (run {self._runs}): cancel it, or start with "
                                   f"restart=True", "busy")
            if active:
                self._control.append(Event("cancel", "replaced", self._runs, kind="control"))
            self._runs += 1
            self._starting += 1
            self._control.append(Event("start", {"args": dict(args or {}), "by": by}, self._runs, kind="control"))
            if self._thread is None:
                self._thread = threading.Thread(target=self._loop, daemon=True, name=f"wuxiankit-lab-{self.name}")
                self._thread.start()
            self._cv.notify_all()
            return self._runs

    def post(self, event: str, data=None, *, run: Optional[int] = None, cause: Optional[int] = None) -> None:
        """an event into the mailbox, for the run `run` (default: the one now). From any thread"""
        if not isinstance(event, str) or not event:
            raise ValueError("post: an event's name is text")
        if event in OUTER:
            getattr(self, event)()
            return
        if run is None:                                  # a start not yet handled counts: the run it begins
            run = self.run if threading.current_thread() is self._thread else self._runs
        self._put(Event(event, data, run, cause))

    def pause(self) -> None:
        self._ctl("pause")

    def resume(self) -> None:
        self._ctl("resume")

    def cancel(self, reason: str = "cancelled") -> None:
        """ends the run: phase cancelled, end.reason cancelled (or replaced)"""
        if reason not in ("cancelled", "replaced"):
            raise ValueError("cancel: the reason is cancelled or replaced")
        self._ctl("cancel", reason)

    def done(self, result=None, detail: Optional[str] = None) -> None:
        """the run ends well (phase done, reason done) once the handler it is called in returns"""
        self._ask_end("done", "done", detail, result)

    def fail(self, reason: str, detail: Optional[str] = None) -> None:
        """the run ends failed with a reason of REASONS; the behaviour's own words go in detail"""
        if reason not in REASONS or reason == "done":
            raise ValueError(f"fail: {reason!r} is no reason ({', '.join(REASONS[1:])}); the behaviour's own words "
                             f"go in detail")
        self._ask_end("failed", reason, detail, None)

    def publish(self, key: str, value) -> None:
        """writes the cell pub.<key> (None: takes it away): what it shows of itself, what an executor aligns to"""
        if not isinstance(key, str) or not NAME.match(key):
            raise ValueError(f"publish: a key is letters, digits and _ ({key!r})")
        self._pubs.add(key)
        self.tree.set(f"{self.path}.pub.{key}", NONE if value is None else value, by="publish")

    def get(self, path: str, default=None):
        """a value of the source the machine's conditions read"""
        return self.source.get(path, default)

    wait = staticmethod(wait)
    wait_for = staticmethod(wait_for)

    def log(self, since: int = 0) -> list:
        """the records of its cells still kept, oldest first: {seq, t, by, cause?, path, to} (gone, batch)"""
        return self.tree.records(self.path, since)

    def view(self) -> MachineView:
        return MachineView(self.tree, self.path)

    def wait_end(self, run: Optional[int] = None, timeout: Optional[float] = None) -> dict:
        """blocks until the run ended (MachineView.wait_end): {ok, run, phase, reason, detail?, result?}"""
        return self.view().wait_end(self._runs if run is None else run, timeout)

    def settle(self, timeout: float = 5.0) -> bool:
        """waits (real seconds at most) until the machine has nothing to do now: no event waits that it would handle,
        no timer is due. For tests with a FakeClock; False when it is still busy"""
        end = time.monotonic() + timeout
        with self._cv:
            while self._thread is not None and (self._busy or self._ready()):
                left = end - time.monotonic()
                if left <= 0:
                    return False
                self._cv.wait(min(left, 0.02))
        return True

    def use_clock(self, clock: Clock) -> None:
        """another clock (a test's FakeClock), while no run is active"""
        with self._cv:
            if self._starting or self.phase in ACTIVE:
                raise MachineError(f"{self.path}: the clock cannot change during a run", "busy")
            self.clock = clock
            self._cv.notify_all()

    def close(self, timeout: float = 5.0) -> None:
        """cancels the run when one is active and ends the machine's thread"""
        thread = self._thread
        if thread is None:
            self._closed = True
            return
        if threading.current_thread() is not thread:
            if self._starting or self.phase in ACTIVE:
                self.cancel()
                self.settle(timeout)
        with self._cv:
            self._closed = True
            self._cv.notify_all()
        if threading.current_thread() is not thread:
            thread.join(timeout)

    # ---- the mailbox

    def _note(self, text: str) -> None:
        self.notes.append(text)
        self._log(f"{self.path}: {text}")

    def _put(self, ev: Event) -> None:
        with self._cv:
            if self._thread is None or self._closed:
                self.stats["stale"] += 1
                self.notes.append(f"{ev.name}: dropped, the machine does not run")
                return
            self._mail.append(ev)
            self._cv.notify_all()

    def _ctl(self, name: str, data=None, run: Optional[int] = None) -> None:
        with self._cv:
            if self._thread is None or self._closed:
                return
            self._control.append(Event(name, data, self._runs if run is None else run, kind="control"))
            self._cv.notify_all()

    def _ask_end(self, phase: str, reason: str, detail, result) -> None:
        if threading.current_thread() is self._thread:
            if self._end_req is None:
                self._end_req = (phase, reason, detail, result)
        else:
            self._ctl("end", (phase, reason, detail, result))

    def _ready(self) -> bool:
        """(holding _cv) whether there is something to handle now"""
        if self._control:
            return True
        if self.phase == "paused":
            return False
        return bool(self._mail) or (bool(self._heap) and self._heap[0].due <= self.clock.now())

    def _loop(self) -> None:
        while True:
            with self._cv:
                while not self._closed and not self._ready():
                    left = None
                    if self._heap and self.phase != "paused":
                        left = max(0.0, self._heap[0].due - self.clock.now())
                    self.clock.wait(self._cv, left)
                if self._closed:
                    return
                self._busy = True
            try:
                self._drain()
            except Exception:                            # (never the machine's thread: a bug here, not a handler's)
                self._note("the machine's loop failed:")
                traceback.print_exc(file=sys.stderr)
            finally:
                with self._cv:
                    self._busy = False
                    self._cv.notify_all()

    def _drain(self) -> None:
        for _ in range(self.budget):
            ev = self._next()
            if ev is None:
                return
            self._handle(ev)
        with self._cv:
            more = self._ready()
        if more:                                         # two machines posting to each other must not hold the thread
            self.stats["overruns"] += 1
            self._note(f"{self.budget} events in one go: the rest waits for the next one")
            time.sleep(0)

    def _next(self) -> Optional[Event]:
        with self._cv:
            now = self.clock.now()
            while self.phase != "paused" and self._heap and self._heap[0].due <= now:
                t = heapq.heappop(self._heap)
                if t.dead:
                    continue
                self._mail.append(Event(t.name, t.data, t.run, kind=t.kind, scope=t.scope))
                if t.every:
                    t.due += t.every                     # from when it was due, not from now
                    if t.due <= now:
                        t.due = now + t.every            # several periods behind: one catches up
                    heapq.heappush(self._heap, t)
            if self._control:
                return self._control.popleft()
            if self.phase == "paused" or not self._mail:
                return None
            return self._mail.popleft()

    def _timer(self, seconds: float, name: str, kind: str, scope, every: Optional[float] = None, data=None) -> _Timer:
        with self._cv:
            t = _Timer(self.clock.now() + seconds, next(self._count), name, kind, scope, self.run, every, data)
            heapq.heappush(self._heap, t)
            self._cv.notify_all()
            return t

    # ---- handling one event (the machine's thread)

    def _handle(self, ev: Event) -> None:
        self.stats["events"] += 1
        if ev.kind == "control":
            self._outer(ev)
        elif ev.run != self.run or self.phase != "running":
            self.stats["stale"] += 1
            self._note(f"{ev.name}: dropped, it is for run {ev.run} and run {self.run} is "
                       f"{self.phase or 'not started'}")
            return
        elif ev.scope is not None and ev.scope not in self._live:
            return                                       # of a state that was left meanwhile
        elif ev.kind == "beat":
            self._beat += 1
            self.tree.set(f"{self.path}.beat", self._beat, by="beat")
        elif ev.kind == "resume":
            ticket, value = ev.data
            waiting = self._await.get(ev.scope)
            if waiting is not None and waiting["ticket"] == ticket:
                self._wake(ev.scope)
                self._advance(ev.scope, value)
        else:
            self._dispatch(ev)
        req, self._end_req = self._end_req, None
        if req is not None and self.phase in ACTIVE:
            self._finish(*req, by=ev.name)

    def _outer(self, ev: Event) -> None:
        name = ev.name
        if name == "start":
            with self._cv:
                self._starting -= 1
            if self.phase in ACTIVE:                     # (the cancel before it did not end it: never)
                self._finish("cancelled", "replaced", None, None, by="start")
            self._begin(ev.run, ev.data["args"], ev.data["by"])
        elif ev.run != self.run or self.phase not in ACTIVE:
            return
        elif name == "pause":
            if self.phase == "running":
                self._pause()
        elif name == "resume":
            if self.phase == "paused":
                self._resume()
        elif name == "cancel":
            self._finish("cancelled", ev.data or "cancelled", None, None, by="cancel")
        elif name == "end":
            self._finish(*ev.data, by="end")
        elif name == "go":
            if self.phase == "waiting":
                self._go("needs")
        elif name == "blocked":
            if self.phase == "waiting":
                self._finish("failed", "blocked", f"what it needs did not come in {self._needs_timeout:g} s", None,
                             by="needs")

    def _write(self, cells: dict, by: Optional[str], cause: Optional[int] = None) -> None:
        self.tree.patch({f"{self.path}.{k}": v for k, v in cells.items()}, by, cause)

    def _begin(self, run: int, args: dict, by: str) -> None:
        self.run, self.args, self.data, self.end, self.state = run, args, {}, None, None
        self._end_req, self._beat = None, 0
        self._run_scope = object()
        self._live = {self._run_scope}
        lacking = [what for what, cond in self._needs if not self.source.holds(cond)]
        self.phase = "waiting" if lacking else "running"
        cells = {"run": run, "phase": self.phase, "state": NONE, "end": NONE,
                 "waiting": lacking if lacking else NONE, "beat": 0 if self._beat_every else NONE}
        cells.update({f"pub.{k}": NONE for k in self._pubs})
        self._pubs = set()
        self._write(cells, by)
        if not lacking:
            self._enter_first(by)
            return
        whole = Cond({"all": [cond.spec for _, cond in self._needs]})
        self._need_token = self.source.when(whole, lambda res, run=run: self._ctl("go", None, run))
        if self._needs_timeout is not None:
            self._timer(self._needs_timeout, "blocked", "control", self._run_scope)

    def _go(self, by: str) -> None:
        self._drop_needs()
        self.phase = "running"
        self._write({"phase": "running", "waiting": NONE}, by)
        self._enter_first(by)

    def _drop_needs(self) -> None:
        if self._need_token is not None:
            self.source.off(self._need_token)
            self._need_token = None
        with self._cv:
            for t in self._heap:
                if t.kind == "control" and t.name == "blocked":
                    t.dead = True

    def _enter_first(self, by: str) -> None:
        ev = Event("start", self.args, self.run)
        if self._beat_every:
            self._timer(self._beat_every, "beat", "beat", self._run_scope, every=self._beat_every)
        self._move(self._states[self._initial].chain, 0, ev, None, by)

    def _pause(self) -> None:
        now = self.clock.now()
        with self._cv:
            self._frozen = [(t, max(0.0, t.due - now)) for t in self._heap if not t.dead]
            self._heap = []
        self.phase = "paused"
        if self.spec.get("pause"):
            self._safe(self.spec["pause"], None, "pause")
        self._write({"phase": "paused"}, "pause")

    def _resume(self) -> None:
        now = self.clock.now()
        with self._cv:
            for t, left in self._frozen:
                t.due = now + left
                heapq.heappush(self._heap, t)
            self._frozen = []
        self.phase = "running"
        if self.spec.get("resume"):
            self._safe(self.spec["resume"], None, "resume")
        self._write({"phase": "running"}, "resume")

    def _finish(self, phase: str, reason: str, detail, result, by: Optional[str] = None) -> None:
        """the run ends: the active states are left (inner first, their exit actions run), then phase and end"""
        ev = Event(by or reason, None, self.run)
        for path, scope in reversed(self._scopes):
            self._leave(path, scope, ev)
        self._scopes = []
        self._end_req = None
        self._drop_needs()
        with self._cv:
            self._heap, self._frozen = [], []
            self._mail = collections.deque(e for e in self._mail if e.run != self.run)
        self._live = set()
        end: dict = {"reason": reason}
        if detail is not None:
            end["detail"] = detail
        if result is not None:
            end["result"] = result
        self.phase, self.end = phase, end
        self._write({"phase": phase, "end": end, "waiting": NONE}, by or reason)

    def _safe(self, fn, ev: Optional[Event], what: str):
        """a handler's answer; one that raises ends the run with the reason error"""
        try:
            return fn(self) if ev is None else fn(self, ev)
        except Exception as e:
            self._note(f"{what} failed: {type(e).__name__}: {e}")
            traceback.print_exc(file=sys.stderr)
            if self._end_req is None or self._end_req[1] != "error":
                self._end_req = ("failed", "error", f"{what}: {type(e).__name__}: {e}", None)
            return None

    def _failing(self) -> bool:
        return self._end_req is not None and self._end_req[1] == "error"

    def _dispatch(self, ev: Event) -> None:
        for path, _ in reversed(self._scopes):
            react = self._states[path].on.get(ev.name)
            if react is not None:
                self._do(react, ev, path)
                return
        if ev.name == "halted":
            self._end_req = ("failed", "halted", ev.get("detail"), None)
        elif ev.name == "preempted":
            self._pause()
        elif ev.name == "manual":
            what = self.spec.get("on_manual", "pause")
            if what == "pause":
                self._pause()
            elif what == "cancel":
                self._end_req = ("cancelled", "manual", None, None)
        else:
            self.stats["ignored"] += 1

    def _do(self, react: _React, ev: Event, path: str) -> None:
        where = f"{path}: on.{ev.name}"
        if react.guard is not None and not self._safe(react.guard, ev, f"{where}: guard"):
            return
        if react.to is not None:
            target = self._states[react.to].chain
            current = [p for p, _ in self._scopes]
            keep = 0
            while keep < len(current) and keep < len(target) and current[keep] == target[keep]:
                keep += 1
            if keep == len(target):
                keep -= 1                                # the state it is in: left and entered again
            self._move(target, keep, ev, react.action, ev.name, where)
            return
        if react.action is not None:
            self._safe(react.action, ev, where)
        if react.end is not None and self._end_req is None:
            self._end_req = (react.end[0], react.end[1], react.detail, react.result)

    def _move(self, target: tuple, keep: int, ev: Event, action, by: str, where: str = "start") -> None:
        """one transition: leave down to `keep` states (inner first), the action, enter the rest of target (outer
        first), write the state cell, then start what the entered states have"""
        for path, scope in reversed(self._scopes[keep:]):
            self._leave(path, scope, ev)
        del self._scopes[keep:]
        if self._failing():
            return
        if action is not None:
            self._safe(action, ev, where)
            if self._failing():
                return
        entered = []
        for path in target[keep:]:
            scope = object()
            self._scopes.append((path, scope))
            self._live.add(scope)
            entered.append((path, scope))
            st = self._states[path]
            if st.enter is not None:
                self._safe(st.enter, ev, f"{path}: enter")
                if self._failing():
                    break
        self.state = target[-1]
        if self._failing():
            return
        self._write({"state": self.state}, by, ev.cause)
        for path, scope in entered:
            self._arm(path, scope, ev)

    def _leave(self, path: str, scope, ev: Event) -> None:
        self._live.discard(scope)
        with self._cv:
            for t in self._heap:
                if t.scope is scope:
                    t.dead = True
        for token in self._whens.pop(scope, ()):
            self.source.off(token)
        self._wake(scope)                                # what its activity waited for
        gen = self._acts.pop(scope, None)
        if gen is not None:
            try:
                gen.close()                              # no code of it runs on (but a finally would: clean up in exit)
            except Exception:
                self._note(f"{path}: the activity did not end cleanly")
        st = self._states[path]
        if st.exit is not None:
            failing = self._end_req
            self._safe(st.exit, ev, f"{path}: exit")
            if failing is not None:
                self._end_req = failing                  # what ended the run stays the reason

    def _arm(self, path: str, scope, ev: Event) -> None:
        if scope not in self._live:
            return
        st, run = self._states[path], self.run
        for name, seconds in st.after.items():
            self._timer(seconds, name, "timer", scope)
        for name, seconds in st.every.items():
            self._timer(seconds, name, "timer", scope, every=seconds)
        for name, cond in st.when.items():
            token = self.source.when(
                cond, lambda res, name=name, scope=scope, run=run: self._put(
                    Event(name, res, run, res.get("seq"), "when", scope)), once=False)
            self._whens.setdefault(scope, []).append(token)
        if st.activity is not None:
            gen = self._safe(st.activity, ev, f"{path}: activity")
            if inspect.isgenerator(gen):
                self._acts[scope] = gen
                self._advance(scope, None, first=True)

    def _wake(self, scope) -> None:
        """what an activity waited for came: the other thing it waited for (the condition, the timeout) is dropped"""
        waiting = self._await.pop(scope, None)
        if not waiting:
            return
        if waiting.get("token") is not None:
            self.source.off(waiting["token"])
        if waiting.get("timer") is not None:
            waiting["timer"].dead = True

    def _advance(self, scope, value, first: bool = False) -> None:
        gen = self._acts.get(scope)
        if gen is None:
            return
        path = next((p for p, s in self._scopes if s is scope), "?")
        try:
            asked = next(gen) if first else gen.send(value)
        except StopIteration:
            self._acts.pop(scope, None)
            return
        except Exception as e:
            self._acts.pop(scope, None)
            self._note(f"{path}: activity failed: {type(e).__name__}: {e}")
            traceback.print_exc(file=sys.stderr)
            self._end_req = ("failed", "error", f"{path}: activity: {type(e).__name__}: {e}", None)
            return
        ticket, run = next(self._count), self.run
        waiting = self._await[scope] = {"ticket": ticket, "token": None, "timer": None}
        if isinstance(asked, _Sleep):
            waiting["timer"] = self._timer(asked.seconds, "activity", "resume", scope, data=(ticket, None))
        elif isinstance(asked, _Until):
            if asked.timeout is not None:
                waiting["timer"] = self._timer(asked.timeout, "activity", "resume", scope,
                                               data=(ticket, {"ok": False, "timeout": True}))
            try:
                waiting["token"] = self.source.when(
                    asked.cond, lambda res: self._put(Event("activity", (ticket, res), run, res.get("seq"),
                                                            "resume", scope)))
            except ValueError as e:                      # a path the source does not have
                self._wake(scope)
                self._acts.pop(scope, None)
                gen.close()
                self._end_req = ("failed", "error", f"{path}: activity: {e}", None)
        else:
            self._await.pop(scope, None)
            self._acts.pop(scope, None)
            gen.close()
            self._end_req = ("failed", "error", f"{path}: an activity yields m.wait(seconds) or "
                                                f"m.wait_for(cond, seconds), not {asked!r:.60}", None)


# ---- an executor's logic ---------------------------------------------------------------------------------------------

class Executor:
    """aligns something that acts with what a machine publishes, by state, not by events: a record that was lost or
    late does no harm, the next look is right again. store: a Mirror of sm.<ext>.<name> (or the Tree of a local
    machine); machine: "<ext>.<name>".

        keys(held)      the keys that should be down now, {name: True}: called when that set changes while the machine
                        runs (pub.keys, e.g. {"W": True})
        pulse(p)        a new pulse: pub.pulse {n, ...} whose n was not seen yet (never the one that was there when
                        the executor came, nor one that arrives while it has let go)
        release(why)    let go of everything: "empty" (pub.keys is empty or absent), "phase" (the machine no longer
                        runs), "silent" (the beat cell did not change for `silence` seconds while it runs: the link
                        may be gone; it holds again when the beat moves), "reload" (the game reloaded; called even
                        when nothing was held), "closed"

    tick() must be called a few times a second for the beat watch (a store's tick() does: on_tick). A machine that
    holds keys must declare a beat well under `silence`; silence=None: no beat watch. The functions run under the
    executor's lock, in order; it is logic only, it presses nothing"""

    def __init__(self, store: Store, machine: str, *, keys: Optional[Callable[[dict], Any]] = None,
                 pulse: Optional[Callable[[dict], Any]] = None, release: Optional[Callable[[str], Any]] = None,
                 silence: Optional[float] = SILENCE, clock: Optional[Clock] = None):
        self.store = store
        self.path = machine if machine.startswith("sm.") else f"sm.{machine}"
        parts_of(self.path, "machine")
        store._known(Cond({"path": f"{self.path}.phase", "has": True}))    # (a Mirror: it must copy the machine)
        self.clock = clock or store.clock
        self.silence = silence
        self._on_keys, self._on_pulse, self._on_release = keys, pulse, release
        self._lock = threading.RLock()
        self.held = False
        self.keys: dict = {}
        self.reason: Optional[str] = None                # why it let go last
        self._n = None                                   # the pulse seen last
        self._primed = False
        self._beat = MISSING
        self._beat_at: Optional[float] = None
        self._silent = False
        self._reloaded = False
        self._closed = False
        self._tokens = [store.on(self.path, self._changed), store.on_sync(self._synced), store.on_tick(self.tick)]
        self.align()

    @staticmethod
    def _keys_of(value) -> dict:
        if isinstance(value, dict):
            return {str(k): True for k, v in value.items() if v}
        if isinstance(value, (list, tuple)):
            return {k: True for k in value if isinstance(k, str)}
        return {}

    def _call(self, fn, arg) -> None:
        if fn is not None:
            Store._run(fn, arg)

    def _release(self, why: str, force: bool = False) -> None:
        if self.held or force:
            self.held, self.keys, self.reason = False, {}, why
            self._call(self._on_release, why)

    def _changed(self, rec: dict) -> None:
        if rec.get("reload"):
            with self._lock:
                if self.held and not self._closed:
                    self._release("reload")
                    self._reloaded = True
        self.align()

    def _synced(self, info: dict) -> None:
        if info.get("reload"):
            with self._lock:
                if not self._reloaded and not self._closed:
                    self._release("reload", force=True)
                self._reloaded = False
        self.align()

    def tick(self) -> None:
        self.align()

    def align(self) -> None:
        """looks at the machine's cells now and calls what follows from them"""
        with self._lock:
            if self._closed:
                return
            ready = getattr(self.store, "ready", True)
            now = self.clock.now()
            running = ready and self.store.get(f"{self.path}.phase") == "running"
            beat = self.store.get(f"{self.path}.beat", MISSING)
            if not running:
                self._beat, self._beat_at, self._silent = beat, None, False
            elif self._beat_at is None or not same(beat, self._beat):
                self._beat, self._beat_at, self._silent = beat, now, False
            elif self.silence is not None and now - self._beat_at >= self.silence:
                self._silent = True
            want = self._keys_of(self.store.get(f"{self.path}.pub.keys")) if running and not self._silent else {}
            if want:
                if not self.held or want != self.keys:
                    self.held, self.keys, self.reason = True, want, None
                    self._call(self._on_keys, dict(want))
            elif self.held:
                self._release("silent" if running and self._silent else "empty" if running else "phase")
            p = self.store.get(f"{self.path}.pub.pulse")
            n = p.get("n") if isinstance(p, dict) else None
            if not ready:
                return
            if not self._primed:
                self._primed, self._n = True, n
            elif n is None:
                self._n = None
            elif not same(n, self._n):
                self._n = n
                if running and not self._silent:
                    self._call(self._on_pulse, dict(p))

    def close(self) -> None:
        """stops following; lets go ("closed") when something was held"""
        with self._lock:
            if self._closed:
                return
            self._release("closed")
            self._closed = True
        for token in self._tokens:
            self.store.off(token)


# ---- wiring: an extension or a client feeds a mirror -----------------------------------------------------------------

HEAR_PART = re.compile(r"[a-z0-9_]+\Z")


def hear_entries(prefixes: Iterable[str]) -> list:
    """the hear entries that bring the records of these prefixes: state:<prefix>, each once. A hear entry is written
    in lowercase, so a prefix is cut before its first part that is not (ui.window.MailFrame: state:ui.window; the
    mirror leaves the rest out)"""
    out = []
    for prefix in prefixes:
        kept = []
        for part in parts_of(prefix, "prefix"):
            if not HEAR_PART.match(part):
                break
            kept.append(part)
        if not kept:
            raise ValueError(f"prefix {prefix!r}: its first part must be lowercase to be heard (ui, sm, an "
                             f"extension's id)")
        entry = f"{STATE_SOURCE}:{'.'.join(kept)}"
        if entry not in out:
            out.append(entry)
    return out


class Ticker:
    """a thread that calls functions every `period` real seconds (a mirror's tick)"""

    def __init__(self, period: float = TICK):
        self.period = max(0.01, float(period))
        self._fns: list = []
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None

    def add(self, fn: Callable[[], Any]) -> None:
        self._fns.append(fn)

    def start(self) -> None:
        if self._thread is None:
            self._stop.clear()
            self._thread = threading.Thread(target=self._loop, daemon=True, name="wuxiankit-lab-tick")
            self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        thread, self._thread = self._thread, None
        if thread is not None and thread is not threading.current_thread():
            thread.join(2.0)

    def _loop(self) -> None:
        while not self._stop.wait(self.period):
            for fn in list(self._fns):
                Store._run(fn)


class Pump:
    """feeds a mirror from the bus event kit.state, read with Client.events (a long-poll in a thread): for programs
    that are no local extension. step() is one poll"""

    def __init__(self, client, mirror: Mirror, wait: float = 25.0):
        self.client, self.mirror, self.wait = client, mirror, wait
        self.since = -1
        self.session = None
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None

    def step(self) -> int:
        """one poll: the events it fed"""
        answer = self.client.events(STATE_EVENT, since=self.since, wait=self.wait)
        events = answer.get("events") or []
        for ev in events:
            self.mirror.feed_event(ev.get("data") if isinstance(ev, dict) else None)
        self.since = answer.get("next", self.since)
        session, before = answer.get("session"), self.session
        self.session = session
        if answer.get("truncated") or any(isinstance(ev, dict) and ev.get("dropped") for ev in events) \
                or (before is not None and session != before):
            self.mirror.resync()                         # events were left out, or the daemon is another one
        return len(events)

    def start(self) -> None:
        if self._thread is None:
            self._stop.clear()
            self._thread = threading.Thread(target=self._loop, daemon=True, name="wuxiankit-lab-pump")
            self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        self._thread = None

    def _loop(self) -> None:
        failed = 0
        while not self._stop.is_set():
            try:
                self.step()
                failed = 0
            except Exception as e:
                if not failed:
                    _say(f"kit.state: {type(e).__name__}: {e}; trying again")
                failed += 1
                self._stop.wait(RETRY[min(failed - 1, 3)])


def follow(peer, prefixes: Iterable[str], *, ticker: bool = True, tick: float = TICK, **options) -> Mirror:
    """a Mirror of prefixes that keeps itself up to date.

    peer an Extension: its records come from the source `state` (@ext.on("state:<prefix>") is declared here, so call
    it before ext.run()), the game is asked with ext.call. peer a Client: the records come from the bus event
    kit.state (a long-poll thread), the game is asked with Client.call. A thread calls mirror.tick() every `tick`
    seconds; ticker=False: nothing runs by itself (tests: call tick(), a Pump's step()). options: Mirror's (clock,
    lease, verify, verify_max). mirror.close() ends the threads"""
    if callable(getattr(peer, "events", None)) and callable(getattr(peer, "call", None)):
        mirror = Mirror(prefixes, call=lambda name, args: peer.call(name, args), **options)
        mirror.pump = Pump(peer, mirror)
        if ticker:
            mirror.pump.start()
    elif callable(getattr(peer, "on", None)) and callable(getattr(peer, "call", None)):
        options.setdefault("usable", lambda: bool(getattr(peer, "_ready", True)))    # initialize is answered
        mirror = Mirror(prefixes, call=lambda name, args: peer.call(name, args, timeout=ASK_WAIT), **options)
        peer.on(*hear_entries(mirror.prefixes))(mirror.feed)
    else:
        raise TypeError("follow: peer is an Extension (it hears state:<prefix>) or a Client (it reads kit.state)")
    if ticker:
        mirror.ticker = Ticker(tick)
        mirror.ticker.add(mirror.tick)
        mirror.ticker.start()
    return mirror


# ---- the game in a test ----------------------------------------------------------------------------------------------

class GameDown(Exception):
    """what FakeGame raises for a call while it is down: reason "down", as the workshop says the game is away"""

    def __init__(self, message: str = "the game is away", reason: str = "down"):
        super().__init__(message)
        self.message, self.reason = message, reason


class FakeGame:
    """the game's state tree and the state layer's capabilities, for tests: no game, no daemon.

        game = lab.FakeGame()                              # alone: game.call is a Mirror's call, game.feed(mirror)
        game = lab.FakeGame(ExtensionTest(main.ext))       # with an extension: answers its ext.call of lab.state.*
                                                           # and lab.sm.*, hands each record to what hears state:...
        game.set("sm.act.drive.phase", "running")          # the game writes: a record (delete, note, patch likewise)
        game.machine("act.drive", run=1, phase="running", pub={"keys": {"W": True}})    # a machine's cells, one batch
        game.beat("act.drive")                             # its beat cell counts up
        game.lose(2)                                       # the next two records do not arrive (they stay readable)
        game.forget()                                      # the kept records are gone: changes answers lost
        game.reload()                                      # a UI reload: empty tree, seq from 1, another epoch
        game.down = True                                   # every call fails (reason down) until it is None again
        game.take(main.mirror)                             # the code's own mirror: no thread, the game's clock
        game.advance(1.0, step=0.1)                        # the clock (a FakeClock) moves; what was taken ticks
        game.calls, game.posts                             # [(capability, args)]; what lab.sm.post got

    epochs=True: each item carries the epoch; prevs=True: each carries prev (the seq sent before it). Both are off,
    as a game that sends the bare records. answer(cap, value or fn(args)) replaces a capability's answer. events has
    what the bus event kit.state would carry ({epoch, items}; over EVENT_BYTES: {epoch, seq, more: true}); sink(fn)
    gets each item, event_sink(fn) each event's data"""

    CAPS = ("state.get", "state.changes", "state.watch", "state.wait", "sm.list", "sm.status", "sm.pause",
            "sm.cancel", "sm.resume", "sm.wait", "sm.post")

    def __init__(self, test=None, *, clock: Optional[FakeClock] = None, epoch: int = 1, epochs: bool = False,
                 prevs: bool = False):
        self.clock = clock or FakeClock()
        self.tree = Tree(clock=self.clock, epoch=epoch)
        self.epochs, self.prevs = epochs, prevs
        self.calls: list = []
        self.posts: list = []
        self.events: list = []
        self.lost: list = []                             # the records lose() kept back
        self.leases: dict = {}                           # prefix -> the clock time its watch ends
        self.down = None
        self.test = None
        self._answers: dict = {}
        self._sinks: list = []                           # [fn, prefixes or None, the seq sent to it last]
        self._event_sinks: list = []
        self._things: list = []
        self._skip = 0
        self._sent: dict = {}                            # hear entry -> the seq sent for it last (prev)
        self._waits = itertools.count(1)
        if test is not None:
            self.attach(test)

    epoch = property(lambda self: self.tree.epoch)
    seq = property(lambda self: self.tree.seq)

    # ---- the game writes

    def set(self, path: str, value, by: str = "test", cause: Optional[int] = None):
        return self._sent_on(self.tree.set(path, value, by, cause))

    def delete(self, path: str, by: str = "test"):
        return self._sent_on(self.tree.delete(path, by))

    def note(self, path: str, data=True, by: str = "test"):
        return self._sent_on(self.tree.note(path, data, by))

    def patch(self, values: dict, by: str = "test", cause: Optional[int] = None) -> list:
        recs = self.tree.patch(values, by, cause)
        for rec in recs:
            self._wrote(rec)
        return recs

    def _sent_on(self, rec: Optional[dict]) -> Optional[dict]:
        if rec is not None:
            self._wrote(rec)
        return rec

    def machine(self, name: str, by: str = "test", **cells) -> list:
        """writes cells of the machine sm.<name> in one batch: run=, phase=, state=, end=, beat=, waiting=, and
        pub={key: value} (None takes a cell away)"""
        values = {}
        for key, value in cells.items():
            if key == "pub":
                for k, v in (value or {}).items():
                    values[f"sm.{name}.pub.{k}"] = NONE if v is None else v
            else:
                values[f"sm.{name}.{key}"] = NONE if value is None else value
        return self.patch(values, by)

    def beat(self, name: str) -> int:
        """the machine's beat cell counts one up: the new count"""
        n = (self.tree.get(f"sm.{name}.beat") or 0) + 1
        self.set(f"sm.{name}.beat", n, "beat")
        return n

    def reload(self) -> None:
        """the game reloaded its UI: nothing in the tree, seq from 1 again, another epoch; no record says so"""
        self.tree.clear()
        self._sent = {}
        for sink in self._sinks:
            sink[2] = 0
        self.leases = {}

    def lose(self, n: int = 1) -> None:
        self._skip += n

    def forget(self) -> None:
        """the records kept so far are gone (as when the ring overflowed): asking for them answers lost"""
        with self.tree._lock:
            self.tree._evicted = self.tree.seq
            self.tree._ring.clear()

    # ---- who gets the records

    def feed(self, mirror: Mirror) -> None:
        """each record at or below the mirror's prefixes goes to mirror.feed, as the source `state` would bring it"""
        self._sinks.append([mirror.feed, mirror.prefixes, 0])

    def sink(self, fn: Callable[[dict], Any], prefixes: Optional[Iterable[str]] = None) -> None:
        """fn(item) for each record (at or below prefixes)"""
        self._sinks.append([fn, tuple(prefixes) if prefixes else None, 0])

    def event_sink(self, fn: Callable[[dict], Any]) -> None:
        self._event_sinks.append(fn)

    def attach(self, test) -> None:
        """an ExtensionTest: its extension's ext.call of the state layer's capabilities is answered here, and every
        record goes to its @ext.on functions that hear state:<a prefix of the record's path>"""
        self.test = test
        for name in self.CAPS:
            test.answer(cap(name), lambda args, name=name: self.call(cap(name), args))

    def _item(self, rec: dict, prev: int) -> dict:
        item = {"source": STATE_SOURCE, "kind": STATE_SOURCE, "topic": rec["path"], "data": dict(rec),
                "time": round(time.time(), 3)}
        if self.epochs:
            item["epoch"] = self.epoch
        if self.prevs:
            item["prev"] = prev                          # the seq sent before it to the same listener
        return item

    def _wrote(self, rec: dict) -> None:
        path, seq = rec["path"], rec["seq"]
        lost = self._skip > 0
        if lost:
            self._skip -= 1
            self.lost.append(rec)
        else:
            data = {"epoch": self.epoch, "items": [dict(rec)]}
            if len(json.dumps(data)) > EVENT_BYTES:
                data = {"epoch": self.epoch, "seq": seq, "more": True}
            self.events.append(data)
            for fn in list(self._event_sinks):
                fn(clone(data))
        for sink in list(self._sinks):
            fn, prefixes, prev = sink
            if prefixes is None or any(under(path, p) for p in prefixes):
                sink[2] = seq
                if not lost:
                    fn(self._item(rec, prev))
        if self.test is None or self.test.exited is not None:
            return
        for h in self.test.ext.describe().get("hears") or []:
            entry = str(h.get("entry", ""))
            source, _, what = entry.partition(":")
            if source == STATE_SOURCE and (what == "*" or under(path, what[:-2] if what.endswith(".*") else what)):
                prev, self._sent[entry] = self._sent.get(entry, 0), seq
                if not lost:
                    self.test.hear(entry, item=self._item(rec, prev))
                break

    # ---- the capabilities

    def answer(self, name: str, value) -> None:
        """what the capability `name` (with or without the prefix) answers from now on: a value or fn(args); None:
        its own answer again"""
        name = name if name.startswith(PREFIX + ".") else cap(name)
        if value is None:
            self._answers.pop(name, None)
        else:
            self._answers[name] = value

    def call(self, name: str, args: Optional[dict] = None):
        """a capability of the state layer by its id (lab.state.get): its answer, as JSON brings it. GameDown while
        down; LookupError for another capability"""
        args = dict(args or {})
        self.calls.append((name, args))
        if self.down:
            raise self.down if isinstance(self.down, BaseException) else GameDown()
        if name in self._answers:
            a = self._answers[name]
            return json.loads(json.dumps(a(args) if callable(a) else a))
        short = name[len(PREFIX) + 1:] if name.startswith(PREFIX + ".") else ""
        fn = getattr(self, "_cap_" + short.replace(".", "_"), None) if short in self.CAPS else None
        if fn is None:
            raise LookupError(f"no capability {name} (FakeGame has {', '.join(cap(c) for c in self.CAPS)})")
        return json.loads(json.dumps(fn(args)))

    def asked(self, name: str) -> list:
        """the args of every call of the capability `name` (with or without the prefix) so far"""
        name = name if name.startswith(PREFIX + ".") else cap(name)
        return [a for n, a in self.calls if n == name]

    def _cap_state_get(self, a: dict):
        if a.get("path") is not None:
            return self.tree.get(a["path"])
        prefix = a.get("prefix")
        return self.tree.snapshot(prefix) if prefix is None or self.tree.has(prefix) else None

    def _cap_state_changes(self, a: dict):
        if a.get("epoch") is not None and a["epoch"] != self.epoch:
            return dict(self.tree.changes(0, a.get("prefixes")), reset=True)
        return self.tree.changes(a.get("since") or 0, a.get("prefixes"))

    def _cap_state_watch(self, a: dict):
        for prefix in a.get("prefixes") or ():
            self.leases[prefix] = self.clock.now() + float(a.get("seconds") or 0)
        return {"seq": self.seq, "epoch": self.epoch} if self.epochs else {"seq": self.seq}

    def _cap_state_wait(self, a: dict):
        if self.tree.holds(a.get("until")):
            return {"ok": True, "seq": self.seq}
        return {"wait": next(self._waits), "seq": self.seq}

    def _machines(self) -> list:
        sm_branch = self.tree.snapshot("sm")
        return [(f"{ext}.{name}", node) for ext, names in sorted(sm_branch.items()) if isinstance(names, dict)
                for name, node in sorted(names.items()) if isinstance(node, dict)]

    def _cap_sm_list(self, a: dict):
        return [{"machine": name, "run": node.get("run"), "phase": node.get("phase"), "state": node.get("state")}
                for name, node in self._machines()]

    def _cap_sm_status(self, a: dict):
        path = f"sm.{a.get('machine')}"
        return self.tree.snapshot(path) if self.tree.has(path) else None

    def _cap_sm_pause(self, a: dict):
        return {}

    _cap_sm_cancel = _cap_sm_resume = _cap_sm_pause

    def _cap_sm_wait(self, a: dict):
        node = self.tree.snapshot(f"sm.{a.get('machine')}")
        if node.get("phase") in FINAL and a.get("run") in (None, node.get("run")):
            return dict(node.get("end") or {}, ok=True, run=node.get("run"), phase=node.get("phase"))
        return {"ok": False, "timeout": True}

    def _cap_sm_post(self, a: dict):
        self.posts.append(a)
        return {}

    # ---- time

    def add(self, *things) -> None:
        """what advance() looks after: mirrors and executors (their tick()), machines (their settle())"""
        self._things.extend(things)

    def take(self, *things) -> None:
        """mirrors, machines and executors the code under test made for real use, taken over by the test: their
        threads of follow() end, they go by this game's clock, and advance() looks after them (add). A machine only
        between two runs"""
        for thing in things:
            for part in (getattr(thing, "ticker", None), getattr(thing, "pump", None)):
                if part is not None:
                    part.stop()
            if callable(getattr(thing, "use_clock", None)):
                thing.use_clock(self.clock)
            elif hasattr(thing, "clock"):
                thing.clock = self.clock
        self.add(*things)

    def settle(self) -> None:
        """machines handle what is due, mirrors and executors tick, machines handle what that brought"""
        machines = [t for t in self._things if callable(getattr(t, "settle", None))]
        for m in machines:
            m.settle()
        for t in self._things:
            if callable(getattr(t, "tick", None)):
                t.tick()
        for m in machines:
            m.settle()

    def advance(self, seconds: float, step: Optional[float] = None) -> None:
        """the clock moves on by seconds (in steps of `step`), settle() after each step"""
        left = float(seconds)
        while left > 1e-9:
            d = left if not step else min(float(step), left)
            self.clock.advance(d)
            left -= d
            self.settle()


# ---- the namespaces of the design: lab.state.Mirror, lab.sm.Machine --------------------------------------------------

state = types.SimpleNamespace(Mirror=Mirror, Tree=Tree, Store=Store, Cond=Cond, Game=Game, follow=follow,
                              hear_entries=hear_entries, record_of=record_of, same=same, matches=matches, pick=pick,
                              MISSING=MISSING, NONE=NONE, SOURCE=STATE_SOURCE, EVENT=STATE_EVENT)
sm = types.SimpleNamespace(Machine=Machine, MachineError=MachineError, MachineView=MachineView, Event=Event,
                           Executor=Executor, wait=wait, wait_for=wait_for, REASONS=REASONS, PHASES=PHASES,
                           ACTIVE=ACTIVE, FINAL=FINAL, BUDGET=BUDGET, SILENCE=SILENCE)
