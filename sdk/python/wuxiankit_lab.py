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
    mirror = lab.state.follow(ext, ["sm.mail.collect"])    # hears state:sm.mail.collect, reads the game when it must
    mirror.get("sm.mail.collect.phase")                    # "running"; nothing is asked of the game
    mirror.wait({"path": "sm.mail.collect.phase", "among": ["done", "failed", "cancelled"]}, 30)

The game keeps what is so now in a state tree: cells by dotted path (sm.mail.collect.phase), each change one record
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

What it asks of the game (the names with PREFIX in front; WuxianKit's Core/State/Out.lua and Machine.lua answer):
  state.watch {prefixes, seconds, who} -> {seq, epoch, seconds}: keeps those prefixes recorded, a lease of this
    reader's own (seconds: what the game gave, 43200 at most; an older WuxianKit gives 600 and does not say)
  state.get {prefix} -> {tree, seq}: the branch as nested tables; {path} -> {value, seq}, or {none: true, seq}
  state.changes {since, prefixes, epoch?, limit?} -> {seq, epoch, items: [record], lost?, reset?, more?} (more: one
    page of about ANSWER_BYTES; seq is its last record's, read on from it). A value (to, note; state.get {path}'s)
    of more than ANSWER_BYTES comes as {cut: true, bytes}; state.get {prefix} gives it whole
  state.wait, sm.list, sm.status, sm.pause, sm.cancel, sm.resume, sm.wait, sm.post (Game: one method each)
An item heard from the source `state` is the record itself with what the core adds: {id, source, time, seq, t, by?,
cause?, path, to | gone | note, batch?, epoch, prev, cut?}; epoch is the UI session, prev the seq of the record that
hear entry gave before (0: its first). An empty Lua table comes over the link as [] whatever it was meant to be: here
{} and [] are the same empty table.
"""
from __future__ import annotations

import collections
import copy
import heapq
import os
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

__all__ = ["PREFIX", "STATE_SOURCE", "STATE_EVENT", "WAITED_EVENT", "REASONS", "PHASES", "ACTIVE", "FINAL", "MISSING",
           "NONE", "cap", "Clock", "FakeClock", "Cond", "Store", "Tree", "Mirror", "Game", "MachineView", "Machine",
           "MachineError", "Event", "Executor", "FakeGame", "GameDown", "GameRefused", "Ticker", "Pump", "follow",
           "hear_entries", "wait", "wait_for", "may_be_cut", "cut_mark", "item_as_sent", "value_in", "tree_in",
           "state", "sm"]

PREFIX = "lab"                           # the capabilities' first part in the preview: lab.state.get; "kit" at 0.11
STATE_SOURCE = "state"                   # WuxianKit's source of records: the hear entry state:<path prefix>
STATE_EVENT = "kit.state"                # the bus event of records, for those who read Client.events
WAITED_EVENT = "kit.state.waited"        # the bus event that ends a wait the game keeps (state.wait, sm.wait)
READY_EVENT = "kit.ready"                # WuxianKit is up (a login, a UI reload): a Pump hears it too
REASONS = ("done", "blocked", "lost", "manual", "preempted", "halted", "timeout", "cancelled", "declined", "expired",
           "replaced", "reload", "error")       # why a machine ended: end.reason; its own words go in end.detail
ACTIVE = ("waiting", "running", "paused")
FINAL = ("done", "failed", "cancelled")
PHASES = ACTIVE + FINAL
MACHINE_CELLS = ("run", "phase", "state", "end", "waiting", "parent", "beat")    # and pub.<key>, under sm.<ext>.<name>
RING = 1000                              # records a tree keeps (the game's ring)
BUDGET = 200                             # events a machine handles in one go
SILENCE = 3.0                            # seconds without a beat after which an executor lets go
LEASE = 43200.0                          # seconds a mirror's watch asks for: WuxianKit's longest (state.watch, 12 h)
OLD_LEASE = 600.0                        # ... the longest of a WuxianKit whose answer says no seconds (before 12 hours)
RENEW = 0.8                              # ... renewed once this much of what the game gave is gone
SYNC_LEASE = 10.0                        # the watch of one read when the mirror keeps no lease
VERIFY = 2.0                             # seconds between two checks of a gap that may be none
REREAD = 1.0                             # seconds at least between two reads of one cell whose records came cut
VERIFY_MAX = 10.0                        # ... at most, while the checks keep finding nothing
RETRY = (1.0, 2.0, 5.0, 10.0, 30.0, 60.0)       # seconds to wait after the 1st, 2nd, ... failed read in a row
AWAY_TRIES, AWAY_IDLE = len(RETRY), 900.0   # failed reads in a row (the RETRY steps, some 2 minutes) after which a
                                         # mirror asks only every AWAY_IDLE s while the link is not known to be online:
                                         # each ask of a game that stands by opens a session and takes a slot of its
                                         # mailbox (12-06: one every 60 s for as long as the game was away). A record
                                         # heard, kit.ready or the link back asks at once (as the workshop's drive)
LINK_LOOK = 10.0                         # seconds at least between two looks at the link (a Client's) while it waits
TICK = 0.25                              # seconds between two ticks of follow()'s thread
ASK_WAIT = 20.0                          # seconds follow() lets one ext.call of the state layer take
EVENT_BYTES = 6000                       # the most one kit.state event carries; more: {epoch, seq, more: true}
READS = 3                                # times a whole read is tried while the game's records overflow under it
ANSWER_BYTES = 192 * 1024                # about the most one answer of the game holds: state.changes pages (more), a
                                         # value of more goes as {cut: true, bytes} (WuxianKit's ns.ANSWER_BYTES)
PAGES = 64                               # pages of state.changes one read takes at most (the rest: at the next check)
WHO_BYTES = 40                           # the longest name a reader gives itself (state.watch's who)
ITEM_TEXT = 500                          # bytes the core leaves of a text in an item heard ("…" where it cut one)
ITEM_TEXT_SHORT = 120                    # ... in an item it had to make small (cut = true)
ITEM_BYTES = 1700                        # the most one item heard is on the wire; larger ones are made small
ITEM_DEPTH = 5                           # tables inside one another a heard record's value keeps (deeper ones go)
CUT_MARK = "…"                           # what the core ends a text with that it cut
WAIT_DEFAULT, WAIT_MOST = 10.0, 120.0    # seconds the game waits when none are given, and at most
WAIT_GRACE = 3.0                         # seconds after a wait's own time that its event may still be on its way
WAIT_PAGE = 5.0                          # seconds one read of the events waits (a reload shows between two reads)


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
PATH_HINT = "a path is names of letters, digits and _ joined by dots, such as sm.mail.collect.phase"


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


def machine_cell(path: str) -> bool:
    """whether path is one of a machine's cells: sm.<ext>.<name>.phase (MACHINE_CELLS), sm.<ext>.<name>.pub.<key>"""
    parts = path.split(".")
    return parts[0] == "sm" and ((len(parts) == 4 and parts[3] in MACHINE_CELLS)
                                 or (len(parts) == 5 and parts[3] == "pub"))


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


ENVELOPE = ("id", "source", "time", "epoch", "prev")    # what the core adds to a record when an app hears it as an item


def record_of(item) -> tuple:
    """(record, epoch, prev) of what a feed brought: a record itself, or an item heard from the source `state`, which
    is the record with the core's own fields beside it (ENVELOPE: they are left out of the record; cut stays, it says
    the value is not whole). A record inside the item's data is read too. epoch and prev when the item or the record
    names them. (None, None, None): it is neither"""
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
    epoch, prev = rec.get("epoch", item.get("epoch")), _whole(rec.get("prev", item.get("prev")))
    if type(rec["seq"]) is not int or any(k in rec for k in ENVELOPE):
        rec = {k: v for k, v in rec.items() if k not in ENVELOPE}
        rec["seq"] = seq
    return rec, epoch, prev


def _cut_in(value, depth: int = 1) -> bool:
    if isinstance(value, str):                           # (cut at a whole character: a few bytes short of 500, then "…")
        if value == "<table>":
            return True
        return value.endswith(CUT_MARK) and ITEM_TEXT - 4 <= len(value[:-1].encode("utf-8")) <= ITEM_TEXT
    if isinstance(value, dict):
        return depth >= ITEM_DEPTH or any(_cut_in(v, depth + 1) for v in value.values())
    if isinstance(value, list):
        return depth >= ITEM_DEPTH or any(_cut_in(v, depth + 1) for v in value)
    return False


def may_be_cut(rec: dict) -> bool:
    """whether a record that came as an item may not carry its whole value: the core says so (cut: an item of more
    than 1,700 bytes had its texts ended at 120 bytes and, still too large, lost its tables), or it shows what the
    core does to any item: a text of 500 bytes that ends in "…", tables as deep as it lets them be, a table an
    older WoWBridge wrote as "<table>"; or its value is the mark of one of more than ANSWER_BYTES ({cut: true,
    bytes}: cut_mark). Then read the cell with state.get (one of more than ANSWER_BYTES: with state.get {prefix})"""
    if rec.get("cut") or cut_mark(rec.get("to")) or cut_mark(rec.get("note")):
        return True
    return _cut_in(rec.get("to")) or _cut_in(rec.get("note"))


def cut_mark(value) -> bool:
    """whether a value is what WuxianKit hands out in place of one of more than ANSWER_BYTES: {cut: true, bytes}
    (state.changes' to and note, state.get {path}'s value; state.get {prefix} gives such a value whole)"""
    return isinstance(value, dict) and len(value) == 2 and value.get("cut") is True and _number(value.get("bytes"))


def _cut_text(text: str, most: int) -> str:
    raw = text.encode("utf-8")
    return text if len(raw) <= most else raw[:most].decode("utf-8", "ignore") + CUT_MARK


def _small(value, depth: int, text: int):
    """a value as the core copies it into an item: texts of at most `text` bytes, tables six levels deep"""
    if isinstance(value, str):
        return _cut_text(value, text)
    if isinstance(value, dict):
        if depth > ITEM_DEPTH + 1:
            return None
        return {k: s for k, s in ((k, _small(v, depth + 1, text)) for k, v in value.items()) if s is not None}
    if isinstance(value, list):
        if depth > ITEM_DEPTH + 1:
            return None
        return [s for s in (_small(v, depth + 1, text) for v in value) if s is not None]
    return value


def item_as_sent(item: dict) -> dict:
    """an item as WuxianKit's core lets it go to an app (Digest.lua's Small and Fit): its texts end at 500 bytes;
    one of more than 1,700 bytes on the wire has them end at 120, then loses the tables in it, and says cut = true"""
    def size(v):
        return len(json.dumps(v, ensure_ascii=False, separators=(",", ":")).encode("utf-8"))
    out = _small(item, 1, ITEM_TEXT)
    if size(out) <= ITEM_BYTES:
        return out
    out = _small(item, 1, ITEM_TEXT_SHORT)
    if size(out) > ITEM_BYTES - 12:
        out = {k: v for k, v in out.items() if not isinstance(v, (dict, list))}
    out["cut"] = True
    return out


def value_in(answer, default=None):
    """a cell's value out of what state.get {path} answered ({value, seq}; {none: true, seq}: default)"""
    if not isinstance(answer, dict) or answer.get("none") or "value" not in answer or answer["value"] is None:
        return default
    return answer["value"]


def tree_in(answer):
    """the branch out of what state.get {prefix} answered ({tree, seq}), as it came: nested tables, the value of a
    cell when the prefix names one, [] for a branch with nothing in it (an empty Lua table), None when there is no
    tree in the answer"""
    return answer.get("tree") if isinstance(answer, dict) else None


# ---- conditions ------------------------------------------------------------------------------------------------------

JUDGES = ("eq", "ne", "has", "among", "match", "gt", "lt", "near", "changed", "note")
COND_HINT = ('a condition is a leaf {"path": "sm.mail.collect.phase", "eq": "running"} (one of eq, ne, has, among, '
             'match, gt, lt, near with within, changed, note), or {"all": [...]}, {"any": [...]} of conditions, or '
             '{"none": condition}')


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

    and {"all": [...]}, {"any": [...]} join conditions, {"none": cond} holds while cond does not (a list: while none
    of them does). The path may go on into a cell whose value is a table (sm.mail.collect.end.reason). holds(get)
    judges it now: get(path) gives the value or MISSING (a nested dict will do); changed and note need the latches
    of a wait (begin(), saw(...)), which Store.when and wait keep. Cond.wire(spec): the same condition as the game's
    capabilities take it (state.wait's until and fail)"""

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
            if group == "none" and (isinstance(kids, dict) or (isinstance(kids, (list, tuple)) and len(kids) == 2
                                                               and isinstance(kids[0], str))):
                kids = [kids]                            # one condition, as the game writes it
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

    @classmethod
    def wire(cls, spec):
        """a condition as the game's capabilities take it (JSON): every leaf {"path": ..., <test>: ...}, none with
        the one condition it denies. ValueError when it is none"""
        cond = cls.of(spec)

        def out(node):
            if node[0] == "leaf":
                leaf = cond._leaves[node[1]]
                test = {"path": leaf.path, leaf.op: leaf.arg}
                if leaf.op == "near":
                    test["within"] = leaf.within
                return test
            kids = [out(k) for k in node[1]]
            if node[0] == "none":
                return {"none": kids[0] if len(kids) == 1 else {"any": kids}}
            return {node[0]: kids}
        return out(cond._root)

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
        self._marks: dict = {}                           # cell path -> the batch of that write (batch_of)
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

    def batch_of(self, path: str) -> Optional[int]:
        """the batch of the last record that wrote the cell path (the seq of the batch's first record; of a single
        write its own seq): two cells with the same one were written together. None when no record of it was seen"""
        with self._lock:
            return self._marks.get(path)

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
        if not note and seq <= self._seqs.get(path, self._floor_at(path)):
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
            self._marks[path] = _whole(rec.get("batch")) or seq
        if seq > self.seq:
            self.seq = seq
        self._keep(rec)
        self._notify(rec, before, after)
        return True

    def _floor_at(self, path: str) -> int:
        """the seq up to which the writes of the cell path are in the tree without their records"""
        return self._floor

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
            self._root, self._seqs, self._marks, self._floor, self.seq, self._evicted = {}, {}, {}, 0, 0, 0
            self._ring.clear()
            self.epoch = self.epoch + 1 if epoch is None else epoch


# ---- the game's capabilities by name ---------------------------------------------------------------------------------

class Game:
    """the state layer's capabilities, one method each: the one place their names are made (PREFIX). call(name, args)
    is whatever reaches the game: ext.call, Client.call. Each returns the capability's answer as it came; wait and
    wait_end see a wait of the game's through to its end.

    events(topics, since, wait) -> {events, next, session?}: Client.events, the way the bus event kit.state.waited is
    read (Game.of(client) gives it). WuxianKit sends that event only while someone listens for it, so a wait listens
    first and asks then. Without events (a local extension's process hears no bus event) wait and wait_end refuse
    (RuntimeError) rather than ask the game again and again: each call uses one of the game's mailbox slots, and they
    do not come back until it restarts. There a Mirror answers: mirror.wait(cond), mirror.machine(name).wait_end(),
    on this computer, from the records it hears. clock: a test's"""

    def __init__(self, call: Callable[[str, dict], Any], events: Optional[Callable[..., dict]] = None, *,
                 clock: Optional[Clock] = None):
        self.call, self.events = call, events
        self.clock = clock or Clock()

    @classmethod
    def of(cls, peer, **options) -> "Game":
        """the Game of an Extension (asked with ext.call) or of a Client (Client.call; its events end the waits)"""
        if isinstance(peer, Game):
            return peer
        if not callable(getattr(peer, "call", None)):
            raise TypeError("Game.of: peer is an Extension or a Client (something with call(name, args))")
        if callable(getattr(peer, "events", None)):
            return cls(lambda name, args: peer.call(name, args),
                       lambda topics, since, wait: peer.events(topics, since=since, wait=wait), **options)
        if callable(getattr(peer, "on", None)):
            return cls(lambda name, args: peer.call(name, args, timeout=ASK_WAIT), **options)
        return cls(lambda name, args: peer.call(name, args), **options)

    def _ask(self, name: str, **args):
        return self.call(cap(name), {k: v for k, v in args.items() if v is not None})

    def get(self, path: Optional[str] = None, *, prefix: Optional[str] = None, depth: Optional[int] = None):
        """state.get as it answers: of a cell ({path}) {value, seq}, or {none: true, seq} when it has no value; of a
        branch ({prefix, depth?}; "": the whole tree) {tree, seq}. seq: where state.changes goes on from. cell() and
        branch() give the value and the tree alone"""
        return self._ask("state.get", path=path, prefix=prefix, depth=depth)

    def cell(self, path: str, default=None):
        """a cell's value now (default when it has none)"""
        return value_in(self.get(path), default)

    def branch(self, prefix: str = "", depth: Optional[int] = None) -> dict:
        """the cells at and under prefix now as nested dicts ({}: nothing there)"""
        tree = tree_in(self.get(prefix=prefix, depth=depth))
        return tree if isinstance(tree, dict) else {}

    def changes(self, since: Optional[int] = None, prefixes: Optional[Iterable[str]] = None,
                epoch=None) -> dict:
        """{seq, epoch, items, lost?, reset?}: the records after since at or under prefixes (lost: how many more
        changed and are not kept; reset: since or epoch was of another UI session, these are from 0)"""
        return self._ask("state.changes", since=since, prefixes=list(prefixes) if prefixes else None, epoch=epoch)

    def watch(self, prefixes: Iterable[str], seconds: Optional[float] = None, who: Optional[str] = None):
        """{seq, epoch, seconds}: the prefixes stay recorded for seconds (120 when not given, 43200 at most, 0: no
        longer; seconds: what the game gave. An older WuxianKit gives 600 at most and answers no seconds). who:
        this reader's own name (letters, digits, _ . : -, 40 bytes), the same each time: its lease is its own then;
        without one every reader that comes through 无限工坊 shares one lease, and giving it back takes it from all"""
        return self._ask("state.watch", prefixes=list(prefixes), seconds=seconds, who=who)

    def wait(self, until, timeout: Optional[float] = None, since: Optional[int] = None, fail=None,
             who: Optional[str] = None, *, block: bool = True):
        """the game's own wait for a condition (state.wait), seen through to its end: {ok: True, seq, rec?, lost?}
        it holds (rec: the record that made it; lost: records after since were not kept, judged as things are);
        {ok: False, seq, timeout: True} after timeout seconds (10 when not given; the game waits 120 at most, a
        longer one is asked again); {ok: False, seq, rec?} when fail held first; {ok: False, reload: True} when the
        game reloaded its UI (that ends its waits without a word). since: a seq read before acting, the records
        after it count too. A condition that does not read is the call's error, in the game's words.
        block=False: the capability's answer as it came: the same when it ended as it was asked, else {wait, seq,
        epoch} and its end is the bus event kit.state.waited {wait, ok, seq, epoch, ...}, which is sent only while
        someone listens for it. Without events (an extension's Game) block=True is a RuntimeError: a Mirror's wait
        asks nothing of the game, use it (mirror.wait), or block=False"""
        args = dict(until=Cond.wire(until), since=since, fail=None if fail is None else Cond.wire(fail), who=who)
        if not block:
            return self._ask("state.wait", timeout=timeout, **args)
        return self._through("state.wait", args, timeout)

    def machines(self):
        """[{machine, title, doc, args, start?, beat?, accepts, states, run?, phase?, state?, reason?, detail?}]"""
        return self._ask("sm.list")

    def status(self, machine: str):
        """{machine, seq, run?, phase?, state?, end?, waiting?, parent?, beat?, pub?}: its cells now"""
        return self._ask("sm.status", machine=machine)

    def pause(self, machine: str, run: Optional[int] = None):
        """at once: {run, phase}. An error when it does not run (or run is not its current run)"""
        return self._ask("sm.pause", machine=machine, run=run)

    def cancel(self, machine: str, run: Optional[int] = None):
        """at once: {run, phase}"""
        return self._ask("sm.cancel", machine=machine, run=run)

    def resume(self, machine: str, run: Optional[int] = None):
        """(a Change capability: it answers with a proposal the player confirms; its step answers {run, phase})"""
        return self._ask("sm.resume", machine=machine, run=run)

    def wait_end(self, machine: str, run: Optional[int] = None, timeout: Optional[float] = None, *,
                 block: bool = True):
        """waits for a machine's run to end (sm.wait; run not given: its current run), seen through to its end:
        {ok: True, machine, run, phase, reason, detail?, result?} (a run that another took the place of ended
        cancelled, replaced); {ok: False, machine, run, timeout: True} after timeout seconds (10 when not given);
        {ok: False, reload: True} when the game reloaded its UI. A machine that has not run, a run that is over and
        not kept: the call's error. block=False: the capability's answer as it came ({ended: true, ...} at once, else
        {wait, seq, epoch} and the bus event kit.state.waited). Without events block=True is a RuntimeError: use a
        Mirror's machine(name).wait_end(), which asks nothing of the game"""
        if not block:
            return self._ask("sm.wait", machine=machine, run=run, timeout=timeout)
        self._hears("wait_end", "mirror.machine(name).wait_end()")
        if run is None:                                  # (the run it is about is the one of this moment)
            status = self.status(machine)
            run = _whole(status.get("run")) if isinstance(status, dict) else None
        return self._through("sm.wait", dict(machine=machine, run=run), timeout)

    def post(self, machine: str, run: int, event: str, data=None):
        """an event into a machine's mailbox in the game: the one way down (what this computer reports back):
        {run, phase}. Only halted and what the machine accepts; an error when run is not its current run"""
        return self._ask("sm.post", machine=machine, run=run, event=event, data=data)

    # ---- a wait seen through

    @staticmethod
    def _pending(answer) -> bool:
        return isinstance(answer, dict) and "wait" in answer and "ok" not in answer and "ended" not in answer

    @staticmethod
    def _ended(answer) -> dict:
        """a wait's end as wait and wait_end give it: the answer of one that ended as it was asked, or the event's
        data"""
        if not isinstance(answer, dict):
            return {"ok": False, "answer": answer}
        out = {k: v for k, v in answer.items() if k not in ("wait", "ended")}
        out["ok"] = bool(answer.get("ok", answer.get("ended")))
        return out

    def _epoch_at(self, seq) -> Any:
        """the UI session a wait was begun in when its answer names none (a WuxianKit before {wait, seq, epoch}): what
        state.changes says right after it"""
        try:
            return _epoch_in(self._ask("state.changes", since=seq))
        except Exception:
            return None

    def _hears(self, what: str, instead: str, cause: Optional[Exception] = None) -> None:
        """a wait that cannot hear its end is refused: asking again and again would use up the game's mailbox"""
        if self.events is not None and cause is None:
            return
        why = f" ({type(cause).__name__}: {cause})" if cause is not None else " (an extension hears no bus event)"
        raise RuntimeError(f"Game.{what}: {WAITED_EVENT} cannot be heard here{why}, and asking the game again and "
                           f"again would use up its mailbox. Follow the cells with a Mirror and use {instead}: it is "
                           f"answered on this computer; or block=False")

    def _through(self, name: str, args: dict, timeout: Optional[float]) -> dict:
        what, instead = (("wait", "mirror.wait(cond)") if name == "state.wait"
                         else ("wait_end", "mirror.machine(name).wait_end()"))
        self._hears(what, instead)
        total = WAIT_DEFAULT if timeout is None else max(0.0, float(timeout))
        deadline = self.clock.now() + total
        try:                                             # listening comes first: the end is sent to one who listens
            page = self.events(WAITED_EVENT, -1, 0)
            cursor, session = page.get("next"), page.get("session")
        except Exception as e:
            self._hears(what, instead, e)
        if cursor is None:
            self._hears(what, instead, ValueError(f"{WAITED_EVENT}: the events answered no cursor (next)"))
        since = args.get("since")
        while True:
            left = max(0.0, deadline - self.clock.now())
            answer = self._ask(name, **dict(args, since=since, timeout=min(left, WAIT_MOST)))
            if not self._pending(answer):
                return self._ended(answer)
            seq = _seq_in(answer)
            if since is None and "until" in args:
                since = seq                              # what comes between two asks counts with the next one
            if left <= 0:
                return {"ok": False, "seq": seq, "timeout": True}
            epoch = answer["epoch"] if answer.get("epoch") is not None else self._epoch_at(seq)
            wait_id = _whole(answer.get("wait"))
            end, got = self.clock.now() + min(left, WAIT_MOST) + WAIT_GRACE, None
            while got is None and self.clock.now() < end:
                page = self.events(WAITED_EVENT, cursor, max(0.0, min(end - self.clock.now(), WAIT_PAGE)))
                cursor = page.get("next", cursor)
                if session is not None and page.get("session") not in (None, session):
                    return {"ok": False, "seq": seq, "reload": True}
                for ev in page.get("events") or ():
                    data = ev.get("data") if isinstance(ev, dict) else None
                    if not isinstance(data, dict):
                        continue
                    if epoch is not None and data.get("epoch") not in (None, epoch):
                        return {"ok": False, "seq": seq, "reload": True, "epoch": data["epoch"]}
                    if _whole(data.get("wait")) == wait_id:
                        got = data
                        break
            if got is None:                              # its end did not come (lost on the way): asked how it is
                continue
            if got.get("timeout") and deadline - self.clock.now() > 0.05:
                continue                                 # the game's longest wait is over, this one is not
            return self._ended(got)


WHO = re.compile(r"[A-Za-z0-9_.:-]+\Z")
_MIRRORS = itertools.count(1)


def who_name(who) -> str:
    """a reader's name as state.watch takes it (who); ValueError when it is none"""
    if not isinstance(who, str) or not WHO.match(who) or len(who) > WHO_BYTES:
        raise ValueError(f"who {who!r}: a name of letters, digits, _ . : - of at most {WHO_BYTES} bytes")
    return who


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

    Gaps. A seq counts the whole tree, so the records of some prefixes skip numbers by nature. An item heard from the
    source `state` says what came before it: prev, the seq of the record its hear entry gave before (0: its first).
    A prev that was never seen here is a gap for sure: the mirror reads state.changes before it takes the record, so
    the copy goes through what it missed in order. That is exact while the game counts by this mirror's own entry;
    when the workshop merged it into a wider one (another listener hears above it) prev may name a record of a cell
    this mirror does not copy: such a read finds nothing, and the next ones come no more often than `verify`
    seconds (up to verify_max while they keep finding nothing). A feed that names no prev (the bus event kit.state,
    records fed by hand): a jump may be a gap, checked the same sparing way. more, lost, another epoch: read at
    once. The renewal of the watch reads nothing more (each call takes one of the game's mailbox slots): what the
    records' prev cannot show (a last record that nothing followed) waits for the next record of that entry. A
    read of state.changes goes on page after page while the game says more (each page one call).

    A record whose value may not be whole (the core ends an item's long texts with "…", drops its deep tables, and
    says cut = true of an item it had to make small; a value of more than ANSWER_BYTES comes as {cut: true, bytes},
    in state.changes too: may_be_cut, cut_mark) is not taken as it came: its cell is marked, and the next tick reads
    it with state.get (with state.get {prefix} when {path} gives it cut too; one read however many such records came;
    one cell at most every `reread` seconds); then the record is told with that value and reread: True. A whole
    record of the cell that comes first takes its place. Notes are told as they came.

    The game reloaded (epoch changed): every machine in the copy that had not ended ends here, phase failed, end
    {reason: "reload"} (records with reload: true), then the copy is read anew (records with resync: true for what
    differs; so after any whole read) and on_sync gets {reload: True, ended: [names]}.

    ready: the first read is done; stale: the last read failed (error says why; tick tries again: after 1, 2, 5, 10,
    30, 60 s, and after AWAY_TRIES in a row only every AWAY_IDLE s while the link is not known to be online, at once
    when a record comes, a kit.ready, or the link is back); epoch; seq.
    lease: seconds each state.watch asks for (LEASE, 12 hours; 0: only around a whole read). The game answers what it
    gives (seconds: WuxianKit's longest, 43200), renewed at RENEW of that; an older WuxianKit says no seconds and
    gives OLD_LEASE (600) at most: renewed as for that (granted: the seconds of the last watch). link: fn() -> the
    link's state ("online", "standby", "offline"; None: not known), as follow() gives a Client's. who: the name its
    watch goes by in the game, so that the lease is this mirror's own (letters, digits, _ . : -, at most 40 bytes;
    when not given "mirror.<process id>.<n>", and follow() gives "<extension id>.<n>"): pass one of your own to
    share a lease on purpose, or to keep it over a restart. The lease is not given back when the mirror closes: it
    runs out. usable: fn() -> whether the game can be asked at all now (follow(): the extension has answered
    initialize); while it says no, nothing is asked and nothing counts as failed. close(): nothing is fed, read or
    renewed any more (what follow() hears for it is dropped)"""

    def __init__(self, prefixes: Iterable[str], call: Optional[Callable[[str, dict], Any]] = None, *,
                 clock: Optional[Clock] = None, lease: float = LEASE, verify: float = VERIFY,
                 verify_max: float = VERIFY_MAX, keep: int = RING, usable: Optional[Callable[[], bool]] = None,
                 who: Optional[str] = None, reread: float = REREAD,
                 link: Optional[Callable[[], Optional[str]]] = None):
        super().__init__(clock=clock, keep=keep)
        if isinstance(prefixes, str):
            prefixes = [prefixes]
        wanted = []
        for p in prefixes:
            parts_of(p, "prefix")
            if p not in wanted:
                wanted.append(p)
        if not wanted:
            raise ValueError('Mirror: name the prefixes to copy, such as ["sm.mail.collect"]')
        self.prefixes = tuple(p for p in wanted if not any(p != q and under(p, q) for q in wanted))
        self.game = Game(call) if call is not None else None
        self.usable = usable
        self.who = who_name(who) if who is not None else who_name(f"mirror.{os.getpid()}.{next(_MIRRORS)}")
        self.lease = max(0.0, float(lease or 0))
        self.granted = 0.0                               # the seconds the game gave the last watch (0: none yet)
        self.link = link
        self.verify, self.verify_max = max(0.0, float(verify)), max(float(verify), float(verify_max))
        self.epoch = None
        self.ready = call is None
        self.stale = False
        self.error: Optional[str] = None
        self.gaps = 0                                    # jumps and gaps seen
        self.reads = 0                                   # whole reads done
        self.rereads = 0                                 # cells read because their record's value was not whole
        self.ticker: Optional["Ticker"] = None           # follow() sets them
        self.pump: Optional["Pump"] = None
        self._sync = threading.Lock()                    # one read of the game at a time
        self._cells: set = set()                         # the paths records wrote: these are cells, for sure
        self._seen: dict = {}                            # seq -> (path, t) of the records fed
        self._seen_order: collections.deque = collections.deque()
        self._sure = 0                                   # every record up to this seq is here
        self._floors: dict = {}                          # prefix -> the seq its branch was read at (a whole read)
        self._alarms = 0                                 # reads for a gap by prev, in a row, that found nothing
        self._alarmed: Optional[int] = None              # the next read is for such a gap: before this seq
        self._doubt = False                              # a jump that may be a gap
        self._verify_at = 0.0
        self._verify_wait = self.verify
        self._lease_at = 0.0
        self._retry_at = 0.0
        self._retries = 0
        self.idle = False                                # AWAY_TRIES reads failed in a row: asked every AWAY_IDLE s
        self._link_at = 0.0                              # when the link was looked at last while idle
        self._retry_epoch = None                        # the epoch a reload's record cut the wait to retry short for
        self.reread = max(0.0, float(reread))
        self._dirty: dict = {}                           # path -> the newest record of it that came cut (to read)
        self._read_at: dict = {}                         # path -> when the game was last asked for that cell
        self._read_fails: dict = {}                      # path -> its reads that failed in a row (RETRY: its wait)
        self._closed = False

    def _known(self, cond: Cond) -> None:
        for path in cond.paths:
            if not self._mine(path):
                raise ValueError(f"{path} is not in this mirror (it copies {', '.join(self.prefixes)}): mirror its "
                                 f"prefix too, or the condition can never hold")

    def _mine(self, path: str) -> bool:
        return any(under(path, p) or under(p, path) for p in self.prefixes)

    def _floor_at(self, path: str) -> int:
        for prefix, seq in self._floors.items():
            if under(path, prefix) or under(prefix, path):
                return seq
        return self._floor

    def use_clock(self, clock: Clock) -> None:
        """another clock (a test's FakeClock): what was due by the old one is due now"""
        with self._lock:
            self.clock = clock
            self._verify_at = self._lease_at = self._retry_at = self._link_at = 0.0
            self._read_at.clear()

    # ---- what the feed brings

    def feed(self, item, *, epoch=None, prev: Optional[int] = None) -> bool:
        """one record or heard item; True when it changed the copy or was a note (False: not a record, another
        prefix, here already, or older than what is here). An item whose prev shows that records before it are
        missing is taken after they were read from the game (it may come with them: False then, it is here)"""
        if self._closed:
            return False
        rec, e, p = record_of(item)
        if rec is None:
            _say(f"Mirror.feed: no record in {item!r:.120}")
            return False
        if not any(under(rec["path"], q) for q in self.prefixes):
            return False
        if self.idle:                                    # the game writes: it is there again
            self.wake()
        epoch = e if epoch is None else epoch
        prev = p if prev is None else prev
        fresh = False                                   # the game was read because of this very record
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
                with self._lock:
                    if epoch != self._retry_epoch:       # the game is back, reloaded: no waiting out a retry
                        self._retry_epoch, self._retry_at, self._retries = epoch, 0.0, 0
                self._maintain()
                fresh = True
        elif epoch is not None and self.epoch is None and self.game is None:
            self.epoch = epoch
        elif self.game is not None and not fresh and self._behind(rec, prev):
            self._gap(rec["seq"])                        # what came before it is read first: the copy stays in order
            self._maintain()
            with self._lock:
                if self._seen.get(rec["seq"]) == (rec["path"], rec.get("t")):
                    return False                         # (that read brought this very record, whole)
        with self._lock:
            old = (self._seen.get(rec["seq"]) == (rec["path"], rec.get("t"))
                   or rec["seq"] <= self._seqs.get(rec["path"], self._floor_at(rec["path"])))
        cut = not old and "note" not in rec and may_be_cut(rec)  # (not one that is here, or older than what is)
        if cut and self.game is None:
            rec, cut = self._reread(rec), False          # (a copy fed by hand takes it as it came)
            if rec is None:
                return False
        with self._lock:
            applied = self._take(rec, prev, fresh, cut)
        self._tell()
        self._maintain()
        return applied

    def _behind(self, rec: dict, prev: Optional[int]) -> bool:
        """whether the record its feed gave before this one never came here (prev says so)"""
        with self._lock:
            return (prev is not None and prev > self._sure and prev not in self._seen
                    and rec["seq"] not in self._seen and rec["seq"] > self._floor_at(rec["path"]))

    def _gap(self, seq: int) -> None:
        """a gap by prev before the record seq: read now, unless the reads for the last such gaps found nothing (the
        game counts by a wider entry than this mirror's: then no more often than the checks of a doubt)"""
        with self._lock:
            self.gaps += 1
            self._doubt = True
            self._alarmed = seq if self._alarmed is None else max(self._alarmed, seq)
            if not self._alarms:
                self._verify_wait, self._verify_at = self.verify, 0.0

    def _reread(self, rec: dict) -> Optional[dict]:
        """a write whose value may not be whole: the record with the cell's value as state.get reads it now (reread:
        True). A copy fed by hand takes it as it came (one that lost its value altogether is left out); None when
        the cell could not be read: it stays marked, and is read again after the RETRY step of its own failed reads
        in a row (a whole read that works meanwhile does not shorten it). After the last step the record is taken as
        it came (a value of more than the game answers: its mark {cut, bytes}), and the cell is read no more for it.
        state.get {path} failing also makes the copy stale (the game may be away); state.get {prefix} failing after
        it answered does not"""
        if self.game is None:
            return rec if "to" in rec or rec.get("gone") else None
        whole = False                                    # state.get {path} answered: the game is there
        try:
            if self.usable is not None and not self.usable():
                raise GameDown("the game cannot be asked now", "starting")
            answer = self.game.get(rec["path"])
            if not isinstance(answer, dict) or not ("value" in answer or answer.get("none")):
                raise ValueError(f"{cap('state.get')} answered {answer!r:.80}, not {{value, seq}}")
            value = value_in(answer, MISSING)
            if cut_mark(value):                          # more than ANSWER_BYTES, cut for state.get {path} too: the
                whole = True                             # branch read gives it whole
                answer = self.game.get(prefix=rec["path"])
                if not isinstance(answer, dict) or not ("tree" in answer or "seq" in answer):
                    raise ValueError(f"{cap('state.get')} answered {answer!r:.80}, not {{tree, seq}}")
                value = self._branch(rec["path"], tree_in(answer))
        except Exception as e:
            path = rec["path"]
            starting = getattr(e, "reason", None) == "starting"     # (not asked: no try counts)
            fails = self._read_fails.get(path, 0) + (0 if starting else 1)
            if fails > len(RETRY) and ("to" in rec or rec.get("gone")):
                _say(f"mirror of {', '.join(self.prefixes)}: {path} came cut and could not be read {fails - 1} times "
                     f"in a row ({type(e).__name__}: {e}): kept as it came, not read again for this record")
                self._read_fails.pop(path, None)
                return {k: v for k, v in rec.items() if k != "cut"}
            _say(f"mirror of {', '.join(self.prefixes)}: {path} came cut and could not be read "
                 f"({type(e).__name__}: {e})")
            self._read_fails[path] = fails
            if fails:                                    # its own wait, from when it was asked (_read_marked)
                self._read_at[path] = self.clock.now() + RETRY[min(fails, len(RETRY)) - 1] - self.reread
            if not whole:
                self._failed(e)
            return None
        self._read_fails.pop(rec["path"], None)
        out = {k: v for k, v in rec.items() if k not in ("to", "gone", "cut")}
        if value is MISSING:
            out["gone"] = True
        else:
            out["to"] = value
        out["reread"] = True
        self.rereads += 1
        return out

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

    def _take(self, rec: dict, prev: Optional[int], fresh: bool = False, cut: bool = False) -> bool:
        """one record into the copy (under the lock): whether it changed it or was a note. cut: its value may not be
        whole; it is counted as come, and its cell is marked to be read (False: it changed nothing yet)"""
        seq, key = rec["seq"], (rec["path"], rec.get("t"))
        known = self._seen.get(seq)
        if known == key:
            return False                                 # the same record again
        if known is not None:                            # another record with that seq: the game counts anew
            if self.game is not None:
                self._ask_soon()
            return False
        if seq <= self._floor_at(rec["path"]):           # the whole read had it already (it was on its way), unless
            if self.game is not None and not fresh and not self._fits(rec):     # the game counts anew: a doubt
                self._doubt = True
            return False
        if seq == self._sure + 1:
            self._sure = seq                             # nothing can lie between
        elif prev is not None:
            if prev > self._sure and prev not in self._seen:
                if self.game is None:
                    self.gaps += 1                       # the record before it never came: a gap for sure
                else:
                    self._doubt = True                   # (feed counted it and could not read then: a check does)
            elif prev == 0 and self.game is not None:
                self._doubt = True                       # its entry's first (heard anew): what lies before? one check
        elif seq > self._sure:
            if not self._doubt:
                self.gaps += 1
            self._doubt = self.game is not None          # a jump: a gap, or records of other prefixes
        self._remember(seq, key)
        if cut:
            self._mark(rec)
            return False
        self._unmark(rec)
        return self._apply(rec) or "note" in rec

    def _mark(self, rec: dict) -> None:
        """(under the lock) a record whose value is not whole: its cell is read at the next tick (_read_marked)"""
        if rec["seq"] > self._seqs.get(rec["path"], self._floor_at(rec["path"])):
            marked = self._dirty.get(rec["path"])
            if marked is None or rec["seq"] > marked["seq"]:
                self._dirty[rec["path"]] = rec           # (one read for them all: the newest is the one to tell)

    def _unmark(self, rec: dict) -> None:
        """(under the lock) a whole record of a marked cell, as new or newer: no need to read the cell"""
        marked = self._dirty.get(rec["path"])
        if marked is not None and "note" not in rec and rec["seq"] >= marked["seq"]:
            del self._dirty[rec["path"]]
            self._read_fails.pop(rec["path"], None)

    def _read_marked(self, now: float) -> None:
        """(under _sync) the cells whose records came cut, each read once (and not again within `reread` seconds)"""
        with self._lock:
            due = [rec for path, rec in self._dirty.items()
                   if path not in self._read_at or now - self._read_at[path] >= self.reread]
        for rec in due:
            if self.stale or self._closed:
                return
            self._read_at[rec["path"]] = now
            got = self._reread(rec)
            if got is None:
                return
            with self._lock:
                if self._dirty.get(rec["path"]) is not rec:
                    continue                             # a newer record came meanwhile: it is told, or read next
                del self._dirty[rec["path"]]
                self._apply(got)

    def feed_event(self, event) -> None:
        """the data of one kit.state event (or the event as Client.events gives it)"""
        if self._closed:
            return
        data = event
        if isinstance(event, dict) and isinstance(event.get("data"), dict) and "items" not in event \
                and "more" not in event:
            data = event["data"]
        if not isinstance(data, dict):
            return
        if self.idle:                                    # the game sends: it is there again
            self.wake()
        epoch = data.get("epoch")
        if data.get("more"):                            # too much for one event: read it by seq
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
        self._marks.clear()
        self._sure, self._doubt = 0, False

    # ---- reading the game

    def resync(self, full: bool = False) -> bool:
        """asks the game what was missed (a whole read when full, or when it must be one); True when it answered.
        False: it did not (error says why, stale is True, tick tries again)"""
        if self.game is None:
            return True
        if self._closed:
            return False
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
        self.error, self.stale, self._retries, self.idle = None, False, 0, False
        if self._alarmed is not None:                   # a read for a gap by prev: did it find what was missing?
            self._alarmed = None
            self._alarms = 0 if info["full"] or info.get("found") else self._alarms + 1
        info.pop("found", None)
        self._verify_wait = self.verify if info["new"] or info["full"] else min(
            self.verify_max, max(self.verify, self._verify_wait * 2))
        self._verify_at = self.clock.now() + self._verify_wait
        self._synced(info)
        return True

    def _failed(self, e: Exception) -> None:
        text = f"{type(e).__name__}: {e}"
        if text != self.error:
            _say(f"mirror of {', '.join(self.prefixes)}: the game did not answer ({text}); trying again")
        self.error, self.stale = text, True
        if getattr(e, "reason", None) == "starting":     # (the workshop is not asked yet: no try counts)
            self._retry_at = self.clock.now()
            return
        wait = RETRY[min(self._retries, len(RETRY) - 1)]
        self._retries += 1
        if self._retries >= AWAY_TRIES and self._link_word() != "online":
            if not self.idle:
                _say(f"mirror of {', '.join(self.prefixes)}: {self._retries} reads in a row failed: asked again when "
                     f"a record comes, after the next login or UI reload, when the link is back, or in "
                     f"{AWAY_IDLE:g} s")
            self.idle, wait = True, AWAY_IDLE
        self._retry_at = self.clock.now() + wait

    def _link_word(self) -> Optional[str]:
        """the link's state as `link` says it; None when there is none or it cannot say"""
        if self.link is None:
            return None
        try:
            word = self.link()
        except Exception:
            return None
        return word if isinstance(word, str) else None

    def wake(self) -> None:
        """the game is there again (a record came, a kit.ready, the link is back: a Client's link says so, an
        extension is told link): a mirror that waits AWAY_IDLE asks at its next tick, and from the first of the RETRY
        steps after that"""
        with self._lock:
            if self.idle:
                self.idle, self._retries, self._retry_at = False, 0, 0.0

    def heard_ready(self) -> None:
        """a kit.ready (a login or a UI reload; a Client's Pump hears it): wake(), and a copy that was read is checked
        at the next tick (another epoch: read anew, its machines end with reload). With a 12-hour watch the renewal
        would find a reload nothing else tells of only hours later; the session is open anyway after a reload"""
        self.wake()
        if self.game is not None and self.ready and not self._closed:
            self._ask_soon()

    def _pages(self, since: int, epoch=None) -> list:
        """state.changes after `since`, a page after another while the game says more (each page one call, from the
        last one's seq): the pages; the last says no more, lost, reset or another epoch, went no further, or is the
        PAGES-th"""
        pages = []
        while True:
            args = {"since": since, "prefixes": self.prefixes}
            if epoch is not None:
                args["epoch"] = epoch
            c = self.game.changes(**args)
            if not isinstance(c, dict):
                raise ValueError(f"{cap('state.changes')} answered {c!r:.80}, not {{seq, epoch, items}}")
            pages.append(c)
            seq = _seq_in(c)
            if not c.get("more") or c.get("lost") or c.get("reset") or len(pages) >= PAGES or seq is None \
                    or seq <= since or (epoch is not None and c.get("epoch") not in (None, epoch)):
                return pages
            since, epoch = seq, epoch if epoch is not None else c.get("epoch")

    def _catch_up(self) -> dict:
        new = found = 0
        pages = self._pages(self._sure, self.epoch)
        for c in pages:
            if c.get("epoch") is not None and self.epoch is not None and c["epoch"] != self.epoch:
                return self._read_all()
            if c.get("reset") or c.get("lost"):
                seq = _seq_in(c)                         # (a seq behind ours: the game counts anew, epoch or not)
                return self._read_all(lost=True, anew=bool(c.get("reset")) and seq is not None and seq < self._sure)
            with self._lock:
                n, f = self._items(c, self._alarmed)
            new, found = new + n, found + f
        if pages[-1].get("more"):                        # (the rest at the next check)
            with self._lock:
                self._doubt = True
        return {"full": False, "new": new, "lost": False, "reload": False, "ended": [], "epoch": self.epoch,
                "seq": self.seq, "found": found}

    def _items(self, c: dict, before: Optional[int] = None) -> tuple:
        """the items of a changes answer into the copy (under the lock): (how many changed it or were notes, how
        many had not come and are older than the record `before`: what a gap before it had hidden)"""
        new = found = 0
        for item in c.get("items") or ():
            rec, _, _ = record_of(item)
            if rec is None or not any(under(rec["path"], q) for q in self.prefixes):
                continue
            seq = rec["seq"]
            if seq in self._seen or seq <= self._floor_at(rec["path"]):
                continue
            if before is not None and seq < before:
                found += 1
            self._remember(seq, (rec["path"], rec.get("t")))
            if "note" not in rec and cut_mark(rec.get("to")):     # more than ANSWER_BYTES: its cell is read
                self._mark(rec)
                continue
            self._unmark(rec)
            if self._apply(rec) or "note" in rec:
                new += 1
        seq = _seq_in(c)
        if seq is not None:
            self._sure = max(self._sure, seq)
            self.seq = max(self.seq, seq)
        self._doubt = False
        return new, found

    def _read_all(self, lost: bool = False, anew: bool = False) -> dict:
        """a whole read: watch (the seq it starts from), each prefix, then the records since. anew: the caller knows
        the game counts anew (a reload), whether or not the answers name another epoch"""
        game, c, s0, branches, floors, watched = self.game, None, None, {}, {}, None
        for _ in range(READS):
            watched = game.watch(self.prefixes, self.lease or SYNC_LEASE, self.who)
            s0 = _seq_in(watched)
            if s0 is None:
                raise ValueError(f"{cap('state.watch')} did not answer the tree's seq")
            branches, floors = {}, {}
            for p in self.prefixes:
                answer = game.get(prefix=p)
                if not isinstance(answer, dict) or not ("tree" in answer or "seq" in answer):
                    raise ValueError(f"{cap('state.get')} answered {answer!r:.80}, not {{tree, seq}}")
                branches[p] = self._branch(p, tree_in(answer))
                floors[p] = max(s0, _seq_in(answer) or s0)       # (the branch is as of its own answer's seq)
            pages = self._pages(s0)
            c = pages[-1]
            if not (c.get("lost") or c.get("reset") or c.get("epoch") not in (None, pages[0].get("epoch"))):
                break
        else:
            raise RuntimeError(f"the game's records overflowed {READS} times while {', '.join(self.prefixes)} was read")
        epoch = pages[0].get("epoch")
        with self._lock:
            reload = anew or (self.epoch is not None and epoch is not None and epoch != self.epoch)
            ended = self._end_machines() if reload else []
            if reload:
                self.seq = 0
            self._install(branches, s0)
            self._forget()
            self._floors = floors
            self._dirty = {path: rec for path, rec in self._dirty.items() if rec["seq"] > self._floor_at(path)}
            self.epoch = epoch if epoch is not None else self.epoch
            self._sure = s0
            self.seq = max(self.seq, s0)
            new = sum(self._items(page)[0] for page in pages)
            if c.get("more"):
                self._doubt = True                       # (the rest at the next check)
            self.ready = True
            self.reads += 1
            if self.lease:
                self._lease_at = self.clock.now() + self._given(watched) * RENEW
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

    def _branch(self, prefix: str, tree):
        """what state.get {prefix} gave as the copy keeps it: MISSING when nothing is there (no tree, or the empty
        table of a branch without a cell that has a value: [] on the wire); the value when prefix names a cell"""
        if tree is None or (_empty(tree) and not self._is_cell(prefix)):
            return MISSING
        return tree

    def _install(self, branches: dict, seq: int) -> None:
        """(under the lock) the copy becomes what a whole read gave; what differs is told as records with resync"""
        found = []
        self._floors = {}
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
        self._marks.clear()
        self._floor = seq
        for rec, before, after in found:
            self._keep(rec)
            self._notify(rec, before, after)

    def _is_cell(self, path: str) -> bool:
        """whether path is a cell for sure: a record wrote it, or it is one of a machine's"""
        return path in self._cells or machine_cell(path)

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
        if self._closed:
            return
        self._maintain(marked=True)
        super().tick()

    def _maintain(self, marked: bool = False) -> None:
        """what is due: the first read and its retries, the watch, a check of a gap that may be none; marked (a
        tick's): the cells whose records came cut, so that those that came together are read once"""
        if self.game is None or self._closed or (self.usable is not None and not self.usable()) \
                or not self._sync.acquire(blocking=False):
            return
        try:
            now = self.clock.now()
            if self.idle and self.link is not None and now >= self._link_at:
                self._link_at = now + LINK_LOOK          # (a Client's status: not at every tick)
                if self._link_word() == "online":
                    self.wake()
            if not self.ready or self.stale:
                if now >= self._retry_at:
                    self._read(False)
            else:
                if self.lease and now >= self._lease_at:
                    self._renew(now)
                if self._doubt and not self.stale and now >= self._verify_at:
                    self._read(False)
            if marked and self._dirty and self.ready and not self.stale:
                self._read_marked(now)
        finally:
            self._sync.release()
        self._tell()

    def _renew(self, now: float) -> None:
        try:
            answer = self.game.watch(self.prefixes, self.lease, self.who)
        except Exception as e:
            self._failed(e)
            return
        self._lease_at = now + self._given(answer) * RENEW
        seq, epoch = _seq_in(answer), _epoch_in(answer)
        if (epoch is not None and self.epoch is not None and epoch != self.epoch) or \
                (seq is not None and seq < self._sure):  # another session: the game counts from 1 again
            self._read(True, anew=True)
        # else nothing more is read: a gap shows by the prev of the next record heard (or a jump, fed without prev)

    def _given(self, answer) -> float:
        """the seconds a watch's answer says the game gave (its seconds: WuxianKit's longest, 43200, at most); an older
        WuxianKit's answer says none and gave OLD_LEASE at most (renewed as before: every 480 s). Kept as granted"""
        seconds = answer.get("seconds") if isinstance(answer, dict) else None
        if _number(seconds) and seconds > 0:
            self.granted = float(seconds)
        else:
            self.granted = min(self.lease, OLD_LEASE)
        return self.granted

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
        """ends what follow() started for it (its thread, its long-poll), and the mirror itself: what is still fed to
        it (follow()'s ext.on stays with the extension) is dropped, nothing more is read or renewed"""
        self._closed = True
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

        {"initial": "taking",
         "beat": 1,                                        # seconds: the beat cell counts up while it runs
         "needs": {"when": cond, "timeout": 30},           # waits (phase waiting) until it holds; blocked after 30 s
         "states": {
           "taking": {
             "enter": fn(m, ev), "exit": fn(m, ev),        # clean up in exit: it runs however the state is left
             "every": {"peek": 0.1},                       # timers post events; only `on` says what an event does
             "after": {"give_up": 120},
             "when": {"full": cond},                       # posts the event each time the condition comes to hold
             "activity": gen(m, ev),                       # a generator: yield m.wait(1.0); m.wait_for(cond, 3)
             "on": {"peek": fn(m, ev),                     # an action
                    "sort": "sorting",                     # a transition
                    "taken": {"done": "taken"},            # ends: done (its detail), or {"fail": "<a reason>"}
                    "full": {"to": "sorting", "guard": fn(m, ev), "action": fn(m, ev)}},
             "states": {...}, "initial": "..."}}}          # one level of substates (named taking.side from outside)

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
            raise ValueError('Machine: states is a dict of one state or more: {"taking": {...}}')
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
                                 f'{{"peek": 0.1}} (the event\'s name is the key)')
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
                r.detail = h["done"]                     # {"done": "taken"}: the behaviour's own word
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
                        runs (pub.keys, e.g. {"F": True}; the names of a list count too)
        pulse(p)        a new pulse: pub.pulse {n, ...} whose n was not seen yet in this run (never the one that was
                        there when the executor came or that a whole read of the game brought: nobody knows how old
                        it is; nor one that arrives while it has let go). Each run counts anew: the first pulse of
                        a new run is a new one though it reads like the last run's
        release(why)    let go of everything: "empty" (pub.keys is empty or absent: {}, [] and no cell are the same),
                        "phase" (the machine no longer runs), "silent" (the beat cell did not change for `silence`
                        seconds while it runs: the link may be gone; it holds again when the beat moves), "reload"
                        (the game reloaded; called even when nothing was held), "closed"

    A run's cells come one record after another, phase before pub.* before run (the game writes a batch in the order
    of the paths), and what the last run published is still there when the next one's phase arrives. So pub.* count
    only once the run cell is of the batch that last wrote end (a run's first batch takes end away, its last sets
    it): until then nothing is pressed and no pulse is taken.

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
        self._run = None                                 # ... and the run it was of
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
        if rec.get("reload") or rec.get("resync"):
            with self._lock:
                if rec.get("reload") and self.held and not self._reloaded and not self._closed:
                    self._release("reload")              # once for a reload, however many cells tell of it
                    self._reloaded = True
                self._primed = False                     # what a whole read brought is of no known age: the pulse
        self.align()                                     # that is there now is not fired, the next one is

    def _synced(self, info: dict) -> None:
        with self._lock:
            if info.get("reload"):
                if not self._reloaded and not self._closed:
                    self._release("reload", force=True)
                self._reloaded = False
            if info.get("full"):
                self._primed = False
        self.align()

    def tick(self) -> None:
        self.align()

    def _settled(self, run) -> bool:
        """whether what is under pub is the run's that the run cell names: the run cell is there and no older than
        the last write of end (the same batch, or a later one; a store that keeps no batches: always)"""
        if run is None:
            return False
        batch_of = getattr(self.store, "batch_of", None)
        if batch_of is None:
            return True
        ended, began = batch_of(f"{self.path}.end"), batch_of(f"{self.path}.run")
        return ended is None or (began is not None and began >= ended)

    def align(self) -> None:
        """looks at the machine's cells now and calls what follows from them"""
        with self._lock:
            if self._closed:
                return
            ready = getattr(self.store, "ready", True)
            now = self.clock.now()
            running = ready and self.store.get(f"{self.path}.phase") == "running"
            run = self.store.get(f"{self.path}.run")
            settled = self._settled(run)
            beat = self.store.get(f"{self.path}.beat", MISSING)
            if not running:
                self._beat, self._beat_at, self._silent = beat, None, False
            elif self._beat_at is None or not same(beat, self._beat):
                self._beat, self._beat_at, self._silent = beat, now, False
            elif self.silence is not None and now - self._beat_at >= self.silence:
                self._silent = True
            live = running and settled and not self._silent
            want = self._keys_of(self.store.get(f"{self.path}.pub.keys")) if live else {}
            if want:
                if not self.held or want != self.keys:
                    self.held, self.keys, self.reason = True, want, None
                    self._call(self._on_keys, dict(want))
            elif self.held:
                self._release("silent" if running and self._silent else "empty" if running and settled else "phase")
            p = self.store.get(f"{self.path}.pub.pulse")
            n = p.get("n") if isinstance(p, dict) else None
            if not ready:
                return
            if not self._primed:
                self._primed, self._n, self._run = True, n, run
            elif not settled:
                pass                                     # between two runs: what is there may be the last run's
            else:
                if not same(run, self._run):
                    self._run, self._n = run, None       # a new run: none of its pulses was seen
                if n is None:
                    self._n = None
                elif not same(n, self._n):
                    self._n = n
                    if live:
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

def hear_entries(prefixes: Iterable[str]) -> list:
    """the hear entries that bring the records of these prefixes: state:<prefix>, each once, written as the tree
    writes the path (a frame's name keeps its capitals: state:ui.window.MailFrame)"""
    out = []
    for prefix in prefixes:
        entry = f"{STATE_SOURCE}:{'.'.join(parts_of(prefix, 'prefix'))}"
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
    that are no local extension. It hears kit.ready as well (a login or a UI reload: Mirror.heard_ready, the copy is
    checked at once). step() is one poll"""

    def __init__(self, client, mirror: Mirror, wait: float = 25.0):
        self.client, self.mirror, self.wait = client, mirror, wait
        self.since = -1
        self.session = None
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None

    def step(self) -> int:
        """one poll: the events it fed"""
        answer = self.client.events([STATE_EVENT, READY_EVENT], since=self.since, wait=self.wait)
        events = answer.get("events") or []
        for ev in events:
            if isinstance(ev, dict) and ev.get("topic") == READY_EVENT:
                self.mirror.heard_ready()                # a login or a reload: the copy is checked at once
                continue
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
    lease, verify, verify_max, who: an extension's mirrors are "<its id>.<n>" when none is given; link: a Client's
    link_state when none is given). mirror.close() ends the threads.

    Hearing the source keeps the branch recorded only while the workshop's app that hears for the extension runs
    in the game (no lease needed for it); the mirror's own watch covers the moments it does not (the start, the app
    opened again). It asks for 12 hours and is renewed by what the game gave (seconds; 600 from a WuxianKit or a
    WoWBridge that cannot say who listens). Past 600 s from a call WuxianKit records the branch for a long lease only
    while someone hears kit.state (a Client's Pump does; the workshop's hearing for an extension does not, its app
    records the branch itself): what it then did not record state.changes answers as lost, and the mirror reads the
    branch whole (watch, get, changes) when it next asks. With a WoWBridge that says who listens (0.10.3 on) that
    lease sends nothing up by itself: kit.state goes out only while someone reads that event"""
    if callable(getattr(peer, "events", None)) and callable(getattr(peer, "call", None)):
        if options.get("link") is None and callable(getattr(peer, "link_state", None)):
            options["link"] = peer.link_state            # (the daemon's status: whether the link is online)
        mirror = Mirror(prefixes, call=lambda name, args: peer.call(name, args), **options)
        mirror.pump = Pump(peer, mirror)
        if ticker:
            mirror.pump.start()
    elif callable(getattr(peer, "on", None)) and callable(getattr(peer, "call", None)):
        options.setdefault("usable", lambda: bool(getattr(peer, "_ready", True)))    # initialize is answered
        if options.get("who") is None and isinstance(getattr(peer, "id", None), str) and WHO.match(peer.id):
            options["who"] = f"{peer.id[:WHO_BYTES - 8]}.{next(_MIRRORS)}"    # its own lease, the same after a restart
        mirror = Mirror(prefixes, call=lambda name, args: peer.call(name, args, timeout=ASK_WAIT), **options)
        peer.on(*hear_entries(mirror.prefixes))(mirror.feed)
        if callable(getattr(peer, "on_link", None)):     # the workshop says the link is up (0.10.4 on): an extension
            peer.on_link(lambda info: mirror.wake())     # cannot ask its state, and its records may be hours away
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


class GameRefused(Exception):
    """what FakeGame raises for a call the game refuses (a machine that does not run, a run that is not the current
    one): reason "failed", the game's words as the message"""

    def __init__(self, message: str, reason: str = "failed"):
        super().__init__(message)
        self.message, self.reason = message, reason


def _wire_bytes(value) -> int:
    """about the bytes a value takes on the link"""
    return len(json.dumps(wired(value), ensure_ascii=False, separators=(",", ":"), default=str).encode("utf-8"))


def wired(value):
    """a value as it comes over the link: an empty table is [] whatever it was (Lua cannot tell which it meant)"""
    if isinstance(value, dict):
        return {k: wired(v) for k, v in value.items()} if value else []
    if isinstance(value, list):
        return [wired(v) for v in value]
    return value


class FakeGame:
    """the game's state tree and the state layer's capabilities, for tests: no game, no daemon. It answers and sends
    as WuxianKit does (Core/State/Out.lua, Machine.lua), so what passes here passes there.

        game = lab.FakeGame()                              # alone: game.call is a Mirror's call, game.feed(mirror)
        game = lab.FakeGame(ExtensionTest(main.ext))       # with an extension: answers its ext.call of lab.state.*
                                                           # and lab.sm.*, hands each record to what hears state:...
        game.set("sm.mail.collect.phase", "running")       # the game writes: a record (delete, note, patch likewise)
        game.begin("mail.collect", state="taking", beat=True, pub={"keys": {"F": True}})  # a run's first batch
        game.finish("mail.collect", "done", detail="taken", pub={"keys": {}})             # ... and its last
        game.machine("mail.collect", phase="paused")       # any cells of a machine, one batch
        game.beat("mail.collect")                          # its beat cell counts up
        game.lose(2)                                       # the next two records do not arrive (they stay readable)
        game.forget()                                      # the kept records are gone: changes answers lost
        game.reload()                                      # a UI reload: empty tree, seq from 1, another epoch
        game.down = True                                   # every call fails (reason down) until it is None again
        game.take(main.mirror)                             # the code's own mirror: no thread, the game's clock
        game.advance(1.0, step=0.1)                        # the clock (a FakeClock) moves; what was taken ticks
        game.calls, game.posts                             # [(capability, args)]; what lab.sm.post got

    As in the game: a batch's records are numbered in the order of their paths; an item heard is the record with id,
    source, time, epoch and prev beside it (prev: the seq its hear entry gave before; an extension's entries count
    as the game merges them: one that lies under another is that one's; a text over 500 bytes is cut, an item
    over 1,700 bytes loses its tables and says cut: item_as_sent); an empty table goes out as []; state.get
    answers {value, seq}, {none, seq} or {tree, seq}; state.changes answers a page of at most `limit` records
    (1,000 when not given) and about ANSWER_BYTES, more: true and seq its last record's when the rest did not fit;
    a value (to, note, state.get {path}'s) of more than cut_bytes (ANSWER_BYTES) goes as {cut: true, bytes},
    state.get {prefix} gives it whole; state.watch keeps a lease by who; a wait that does not end as it is asked
    answers {wait, seq, epoch} and ends with the bus event kit.state.waited, sent only while someone listens
    (listen(topic); a FakeGame given to Game as its events does) and gone without a word at a reload.
    page=n: state.changes answers at most n records a page (as when the game's ANSWER_BYTES are reached sooner);
    cut_bytes=n: the values of more than n bytes go cut (a test that needs no large value to see it).
    epochs=False, prevs=False: the items carry no epoch, no prev (a feed that names none: what a Mirror then does).
    old_watch=True: a WuxianKit before 12-hour watches (state.watch gives 600 s at most and its answer says no seconds).
    answer(cap, value or fn(args)) replaces a capability's answer. events has what the bus event kit.state would
    carry ({epoch, items}; over EVENT_BYTES: {epoch, seq, more: true}), bus every bus event as (topic, data);
    sink(fn) gets each item, event_sink(fn) each kit.state event's data"""

    CAPS = ("state.get", "state.changes", "state.watch", "state.wait", "sm.list", "sm.status", "sm.pause",
            "sm.cancel", "sm.resume", "sm.wait", "sm.post")
    WATCH, WATCH_MOST = 120.0, 43200.0                   # a watch's seconds: when not given, at most

    def __init__(self, test=None, *, clock: Optional[FakeClock] = None, epoch: int = 1, epochs: bool = True,
                 prevs: bool = True, old_watch: bool = False, page: Optional[int] = None,
                 cut_bytes: int = ANSWER_BYTES):
        self.clock = clock or FakeClock()
        self.tree = Tree(clock=self.clock, epoch=epoch)
        self.epochs, self.prevs = epochs, prevs
        self.page, self.cut_bytes = page, cut_bytes      # records of a state.changes page; a value that goes cut
        self.old_watch = old_watch                       # a WuxianKit before 12-hour watches: 600 s, no seconds said
        self.calls: list = []
        self.posts: list = []
        self.events: list = []
        self.bus: list = []                              # (topic, data) of every bus event sent
        self.lost: list = []                             # the records lose() kept back
        self.leases: dict = {}                           # who ("" for the shared one) -> {prefix: when it ends}
        self.listening: set = set()                      # the bus topics someone listens for (listen)
        self.down = None
        self.test = None
        self._answers: dict = {}
        self._sinks: list = []                           # [fn, prefixes or None, the seq sent to it last]
        self._event_sinks: list = []
        self._things: list = []
        self._skip = 0
        self._sent: dict = {}                            # hear entry -> the seq sent for it last (prev)
        self._ids = itertools.count(1)                   # the items' ids
        self._waitn = 0                                  # the last wait id given (from 1 in each UI session)
        self._waiting: dict = {}                         # wait id -> a wait under way
        self._proposals = itertools.count(1)
        self._calling = threading.local()                # .n: capabilities this thread is in the middle of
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
        """several cells as one batch; the records are numbered in the order of their paths, as the game's are"""
        recs = self.tree.patch(dict(sorted(values.items())), by, cause)
        for rec in recs:
            self._wrote(rec)
        return recs

    def _sent_on(self, rec: Optional[dict]) -> Optional[dict]:
        if rec is not None:
            self._wrote(rec)
        return rec

    def machine(self, name: str, by: str = "test", **cells) -> list:
        """writes cells of the machine sm.<name> in one batch: run=, phase=, state=, end=, beat=, waiting=, and
        pub={key: value} (None takes a cell away). begin() and finish() write a run's first and last batch as the
        game does"""
        values = {}
        for key, value in cells.items():
            if key == "pub":
                for k, v in (value or {}).items():
                    values[f"sm.{name}.pub.{k}"] = NONE if v is None else v
            else:
                values[f"sm.{name}.{key}"] = NONE if value is None else value
        return self.patch(values, by)

    def begin(self, name: str, state: Optional[str] = None, *, pub: Optional[dict] = None, beat: bool = False,
              waiting=None, by: str = "player") -> int:
        """a new run of the machine sm.<name> begins, in one batch as the game writes it: run counts one up, phase
        running (waiting when `waiting` names what it still needs), state, beat 0 (a machine with a heartbeat), and
        what the run before left (end, waiting, every pub.<key>) goes; pub: what its first state publishes. Its run"""
        node = self.tree.snapshot(f"sm.{name}")
        if node.get("phase") in ACTIVE:                  # (a restart: the run under way ends first, replaced)
            self.finish(name, "cancelled", "replaced", by="restart")
        run = (node.get("run") or 0) + 1
        values = {f"sm.{name}.{cell}": NONE for cell in ("end", "waiting", "state", "beat", "parent")}
        values.update({f"sm.{name}.pub.{k}": NONE for k in (node.get("pub") or {})})
        values[f"sm.{name}.run"] = run
        values[f"sm.{name}.phase"] = "waiting" if waiting else "running"
        if waiting:
            values[f"sm.{name}.waiting"] = waiting
        else:
            if state is not None:
                values[f"sm.{name}.state"] = state
            if beat:
                values[f"sm.{name}.beat"] = 0
            values.update({f"sm.{name}.pub.{k}": NONE if v is None else v for k, v in (pub or {}).items()})
        self.patch(values, by)
        return run

    def finish(self, name: str, phase: str = "done", reason: Optional[str] = None, detail: Optional[str] = None,
               result=None, *, pub: Optional[dict] = None, by: Optional[str] = None) -> list:
        """the machine's run ends, in one batch: phase (done, failed, cancelled), end {reason, detail?, result?}
        (reason: done, cancelled, or what is given), pub: what its exit publishes. The records"""
        reason = reason or {"done": "done", "cancelled": "cancelled"}.get(phase, "error")
        end = {"reason": reason}
        if detail is not None:
            end["detail"] = detail
        if result is not None:
            end["result"] = result
        return self.machine(name, by or reason, phase=phase, end=end, waiting=None, pub=pub)

    def beat(self, name: str) -> int:
        """the machine's beat cell counts one up: the new count"""
        n = (self.tree.get(f"sm.{name}.beat") or 0) + 1
        self.set(f"sm.{name}.beat", n, "beat")
        return n

    def reload(self) -> None:
        """the game reloaded its UI: nothing in the tree, seq from 1 again, another epoch; no record says so, the
        leases and the waits under way are gone without a word"""
        for wait in list(self._waiting.values()):
            self._drop(wait)
        self.tree.clear()
        self._sent = {}
        for sink in self._sinks:
            sink[2] = 0
        self.leases = {}
        self._waitn = 0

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

    def listen(self, topic: str, on: bool = True) -> None:
        """someone listens for a bus topic (or no longer): kit.state.waited is sent only while someone does"""
        (self.listening.add if on else self.listening.discard)(topic)

    def events_of(self, topics, since: int = -1, wait: float = 0.0) -> dict:
        """the bus events as Client.events gives them, for Game(game.call, game.events_of): {events: [{id, topic,
        data}], next}; asking is listening. With none there yet the clock goes on by `wait` seconds (in steps of
        TICK), as a long poll would let time pass"""
        wanted = [topics] if isinstance(topics, str) else list(topics)
        for topic in wanted:
            self.listen(topic)
        since = len(self.bus) if since is None or since < 0 else since

        def page():
            return [dict(id=i, topic=t, data=clone(d)) for i, (t, d) in enumerate(self.bus)
                    if i >= since and t in wanted]
        left = float(wait or 0)
        while not page() and left > 1e-9:
            step = min(TICK, left)
            self.advance(step)
            left -= step
        return {"events": page(), "next": len(self.bus), "session": self.epoch}

    def attach(self, test) -> None:
        """an ExtensionTest: its extension's ext.call of the state layer's capabilities is answered here, and every
        record goes to its @ext.on functions that hear state:<a prefix of the record's path>"""
        self.test = test
        for name in self.CAPS:
            test.answer(cap(name), lambda args, name=name: self.call(cap(name), args))

    def _item(self, rec: dict, prev: int) -> dict:
        item = dict(wired(rec), id=next(self._ids), source=STATE_SOURCE, time=int(time.time()))
        if self.epochs:
            item["epoch"] = self.epoch
        if self.prevs:
            item["prev"] = prev                          # the seq its hear entry gave before
        return item_as_sent(item)                        # (long texts cut, a large one without its tables)

    def _emit(self, topic: str, data: dict) -> None:
        self.bus.append((topic, wired(data)))

    def _wrote(self, rec: dict) -> None:
        path, seq = rec["path"], rec["seq"]
        lost = self._skip > 0
        if lost:
            self._skip -= 1
            self.lost.append(rec)
        else:
            data = {"epoch": self.epoch, "items": [wired(rec)]}
            if len(json.dumps(data)) > EVENT_BYTES:
                data = {"epoch": self.epoch, "seq": seq, "more": True}
            self.events.append(data)
            self._emit(STATE_EVENT, data)
            for fn in list(self._event_sinks):
                fn(clone(data))
        for sink in list(self._sinks):
            fn, prefixes, prev = sink
            if prefixes is None or any(under(path, p) for p in prefixes):
                sink[2] = seq
                if not lost:
                    fn(self._item(rec, prev))
        if self.test is not None and self.test.exited is None:
            heard = []
            for h in self.test.ext.describe().get("hears") or []:
                source, _, what = str(h.get("entry", "")).partition(":")
                what = what[:-2] if what.endswith(".*") else what
                if source == STATE_SOURCE and what and what not in heard:
                    heard.append(what)
            merged = [w for w in heard if not any(w != o and under(w, o) for o in heard)]     # as the game merges
            for what in merged:
                if under(path, what):
                    entry = f"{STATE_SOURCE}:{what}"
                    prev, self._sent[entry] = self._sent.get(entry, 0), seq
                    if lost:
                        pass
                    elif getattr(self._calling, "n", 0):         # written by a capability the extension called: the
                        self.test.notify("heard", dict(entry=entry, item=self._item(rec, prev)))    # item comes
                    else:                                        # after the answer, as from the workshop (settle())
                        self.test.hear(entry, item=self._item(rec, prev))
                    break
        self._judge()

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
        """a capability of the state layer by its id (lab.state.get): its answer, as the link brings it. GameDown
        while down; GameRefused for what the game refuses; LookupError for another capability"""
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
        self._calling.n = getattr(self._calling, "n", 0) + 1
        try:
            return json.loads(json.dumps(wired(fn(args))))
        finally:
            self._calling.n -= 1

    def asked(self, name: str) -> list:
        """the args of every call of the capability `name` (with or without the prefix) so far"""
        name = name if name.startswith(PREFIX + ".") else cap(name)
        return [a for n, a in self.calls if n == name]

    def _cap_state_get(self, a: dict):
        if (a.get("path") is None) == (a.get("prefix") is None):
            raise GameRefused("give path (a cell) or prefix (a branch), one of them")
        if a.get("path") is not None:
            value = self.tree.get(a["path"], MISSING)
            return {"none": True, "seq": self.seq} if value is MISSING else {"value": self._cut(value), "seq": self.seq}
        prefix = a["prefix"]
        if prefix == "":
            return {"tree": self.tree.snapshot(), "seq": self.seq}
        if not self.tree.has(prefix):                    # a cell without a value: no tree; a branch: an empty one
            return {"seq": self.seq} if machine_cell(prefix) else {"tree": {}, "seq": self.seq}
        return {"tree": self.tree.snapshot(prefix), "seq": self.seq}

    def _cap_state_changes(self, a: dict):
        since = a.get("since") or 0
        limit = a.get("limit")
        if limit is not None and (not _number(limit) or limit < 1):
            raise GameRefused("limit is a number of records, 1 to 1000")
        reset = (a.get("epoch") is not None and a["epoch"] != self.epoch) or since > self.seq
        out = self.tree.changes(0 if reset else since, a.get("prefixes"))
        if out.get("lost"):
            out["lost"] = 1                              # (how many more changed and are not kept: a count)
        most = min(RING, int(limit) if limit is not None else RING, self.page or RING)
        items, size = [], 0
        for rec in out["items"]:                         # a page as the game's ns.Pager counts it (one record always)
            for k in ("to", "note"):
                if k in rec:
                    rec[k] = self._cut(rec[k])
            n = _wire_bytes(rec)
            if items and (len(items) >= most or size + n > ANSWER_BYTES):
                out["more"], out["seq"] = True, items[-1]["seq"]
                break
            items.append(rec)
            size += n
        out["items"] = items
        if reset:
            out["reset"] = True
        return out

    def _cut(self, value):
        """a value as the game hands it out: {cut: true, bytes} when it alone is more than cut_bytes (Out.Cut)"""
        if not isinstance(value, (dict, list, str)):
            return value
        n = _wire_bytes(value)
        return {"cut": True, "bytes": n} if n > self.cut_bytes else value

    def _cap_state_watch(self, a: dict):
        seconds = a.get("seconds")
        most = OLD_LEASE if self.old_watch else self.WATCH_MOST
        seconds = self.WATCH if seconds is None else max(0.0, min(float(seconds), most))
        mine = self.leases.setdefault(a.get("who") or "", {})
        for prefix in a.get("prefixes") or ():
            if seconds > 0:
                mine[prefix] = self.clock.now() + seconds
            else:
                mine.pop(prefix, None)
        if self.old_watch:
            return {"seq": self.seq, "epoch": self.epoch}
        return {"seq": self.seq, "epoch": self.epoch, "seconds": seconds}

    def _seconds(self, a: dict) -> float:
        timeout = a.get("timeout")
        if timeout is not None and (not _number(timeout) or timeout < 0):
            raise GameRefused(f"timeout is seconds, 0 or more ({WAIT_DEFAULT:g} when not given, at most {WAIT_MOST:g})")
        return WAIT_DEFAULT if timeout is None else min(float(timeout), WAIT_MOST)

    def _cap_state_wait(self, a: dict):
        try:
            cond = Cond(a.get("until"))
        except ValueError as e:
            raise GameRefused(f"until: {e}") from None
        try:
            fail = Cond(a["fail"]) if a.get("fail") is not None else None
        except ValueError as e:
            raise GameRefused(f"fail: {e}") from None
        seconds = self._seconds(a)
        if self.tree.holds(cond):                        # (changed and note: only what comes from now on)
            return {"ok": True, "seq": self.seq}
        if fail is not None and self.tree.holds(fail):
            return {"ok": False, "seq": self.seq}
        return self._wait_for(cond, fail, seconds)

    def _wait_for(self, cond: Cond, fail: Optional[Cond], seconds: float, more=None) -> dict:
        """a wait under way: {wait, seq, epoch}; its end is the bus event kit.state.waited (more(): what a machine's
        wait adds to it, in place of the record)"""
        self._waitn += 1
        wait = {"id": self._waitn, "due": self.clock.now() + seconds, "tokens": []}
        self._waiting[wait["id"]] = wait

        def end(ok, res=None, timeout=False):
            if self._waiting.pop(wait["id"], None) is None:
                return
            self._drop(wait)
            data = {"wait": wait["id"], "ok": ok, "seq": self.seq, "epoch": self.epoch}
            if timeout:
                data["timeout"] = True
            if more is not None:
                data.update(more())
            elif res and res.get("rec"):
                data["rec"] = res["rec"]
            if WAITED_EVENT in self.listening:           # (as the game: nobody listens, nothing is sent)
                self._emit(WAITED_EVENT, data)
        wait["end"] = end
        wait["tokens"].append(self.tree.when(cond, lambda res: end(True, res)))
        if fail is not None and wait["id"] in self._waiting:
            wait["tokens"].append(self.tree.when(fail, lambda res: end(False, res)))
        return {"wait": wait["id"], "seq": self.seq, "epoch": self.epoch}

    def _drop(self, wait: dict) -> None:
        self._waiting.pop(wait["id"], None)
        for token in wait["tokens"]:
            self.tree.off(token)

    def _judge(self) -> None:
        """the waits whose time is up end with timeout"""
        now = self.clock.now()
        for wait in sorted(self._waiting.values(), key=lambda w: w["id"]):
            if now >= wait["due"]:
                wait["end"](False, None, True)

    def _machines(self) -> list:
        sm_branch = self.tree.snapshot("sm")
        return [(f"{ext}.{name}", node) for ext, names in sorted(sm_branch.items()) if isinstance(names, dict)
                for name, node in sorted(names.items()) if isinstance(node, dict)]

    def _machine(self, a: dict) -> tuple:
        name = a.get("machine")
        node = self.tree.snapshot(f"sm.{name}") if isinstance(name, str) and name else {}
        if not isinstance(node, dict) or "run" not in node:
            raise GameRefused(f"no machine {name} ({cap('sm.list')} lists them)")
        return name, node

    def _running(self, a: dict) -> tuple:
        name, node = self._machine(a)
        if node.get("phase") not in ACTIVE:
            raise GameRefused(f"{name} is not running")
        if a.get("run") is not None and a["run"] != node["run"]:
            raise GameRefused(f"run {a['run']} of {name} is not its current run ({node['run']})")
        return name, node

    @staticmethod
    def _info(name: str, node: dict) -> dict:
        end = node.get("end") if isinstance(node.get("end"), dict) else {}
        return dict({k: end[k] for k in ("reason", "detail", "result") if k in end}, machine=name, run=node["run"],
                    phase=node.get("phase"))

    def _cap_sm_list(self, a: dict):
        out = []
        for name, node in self._machines():
            end = node.get("end") if isinstance(node.get("end"), dict) else {}
            row = {"machine": name, "title": name.split(".")[-1], "doc": "", "args": {}, "accepts": [], "states": [],
                   "run": node.get("run"), "phase": node.get("phase"), "state": node.get("state"),
                   "reason": end.get("reason"), "detail": end.get("detail")}
            out.append({k: v for k, v in row.items() if v is not None})
        return out

    def _cap_sm_status(self, a: dict):
        name = a.get("machine")
        node = self.tree.snapshot(f"sm.{name}") if isinstance(name, str) and name else {}
        return dict(node if isinstance(node, dict) else {}, machine=name, seq=self.seq)

    def _cap_sm_pause(self, a: dict):
        name, node = self._running(a)
        if node["phase"] != "paused":
            self.machine(name, "pause", phase="paused")
        return {"run": node["run"], "phase": "paused"}

    def _cap_sm_cancel(self, a: dict):
        name, node = self._running(a)
        self.finish(name, "cancelled", detail="agent", by="cancel")
        return {"run": node["run"], "phase": "cancelled"}

    def _cap_sm_resume(self, a: dict):
        """(a proposal in the game; here it runs at once, as one whose category the player lets go without asking)"""
        name, node = self._running(a)
        if node["phase"] != "paused":
            raise GameRefused(f"{name} is not paused")
        self.machine(name, "resume", phase="running")
        return {"id": next(self._proposals), "state": "done", "auto": True, "source": "agent",
                "steps": [{"cap": cap("sm.resume"), "args": a, "result": {"run": node["run"], "phase": "running"}}]}

    def _cap_sm_wait(self, a: dict):
        name, node = self._machine(a)
        run = a.get("run")
        if run is None:
            run = node["run"]
        elif run > node["run"]:
            raise GameRefused(f"{name} has no run {run} yet")
        elif run < node["run"]:
            raise GameRefused(f"run {run} of {name} is over and not kept (its current run is {node['run']})")
        if node.get("phase") in FINAL:
            return dict(self._info(name, node), ended=True)
        seconds = self._seconds(a)
        path = f"sm.{name}"

        def more():
            now = self.tree.snapshot(path)
            if now.get("run") == run and now.get("phase") in FINAL:
                return self._info(name, now)
            return {"machine": name, "run": run}
        return self._wait_for(Cond({"all": [{"path": f"{path}.run", "eq": run},
                                            {"path": f"{path}.phase", "among": list(FINAL)}]}),
                              Cond({"path": f"{path}.run", "ne": run}), seconds, more)

    def _cap_sm_post(self, a: dict):
        name, node = self._running(a)
        self.posts.append(a)
        return {"run": node["run"], "phase": node["phase"]}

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
        """the waits whose time is up end, machines handle what is due, mirrors and executors tick, machines handle
        what that brought"""
        self._judge()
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
                              hear_entries=hear_entries, record_of=record_of, may_be_cut=may_be_cut,
                              cut_mark=cut_mark,
                              value_in=value_in, tree_in=tree_in, same=same, matches=matches, pick=pick,
                              MISSING=MISSING, NONE=NONE, SOURCE=STATE_SOURCE, EVENT=STATE_EVENT,
                              WAITED=WAITED_EVENT)
sm = types.SimpleNamespace(Machine=Machine, MachineError=MachineError, MachineView=MachineView, Event=Event,
                           Executor=Executor, wait=wait, wait_for=wait_for, REASONS=REASONS, PHASES=PHASES,
                           ACTIVE=ACTIVE, FINAL=FINAL, BUDGET=BUDGET, SILENCE=SILENCE)
