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
"""WuxianKit for Python: one file, standard library only (Python 3.10+). 无限工坊 puts it on the PYTHONPATH of the
local extensions it starts; other projects copy it.

A local extension (a folder with wuxian-extension.json that 无限工坊 starts and talks to over stdin / stdout) is an
Extension: capabilities, sources and options, the same model as a WuxianKit extension in the game, running on this
computer. The agent calls its capabilities as the tools wk_<extension>_<name>:

    from wuxiankit import Extension, ExtensionError

    ext = Extension()                                  # its id: $WUXIAN_EXTENSION, else the manifest's
    volume = ext.option("volume", kind="number", default=80, min=0, max=100, title="Volume")
    said = ext.source("said", title="Said a line", doc="Each line spoken: {text, seconds}.")

    @ext.point("say", title="Say a line", doc="Speaks text aloud; returns {seconds}.", args={"text": "string"})
    def say(text):
        seconds = speak(text, volume.get())
        said.emit({"text": text, "seconds": seconds})
        return {"seconds": seconds}

    ext.run(setup=load_model)                          # answers the workshop until it says shutdown

ExtensionTest runs an Extension the way the workshop would, over the same lines, for unit tests. The protocol (JSON-RPC
2.0, one object per line) is in the class docstring of Extension and in 无限工坊's extension_guide. What a declaration
may be (names, argument specs, options) is checked by the same text the workshop checks it with: the block between
the two "shared" marker lines below, a copy of the workshop's local/validate.py.

An AI app (a local voice companion, a chat helper, ...) reaches the player's game through 无限工坊's daemon, which runs
on this computer, and the WuxianKit addon in the game:

    from wuxiankit import Client

    kit = Client()                                     # finds the daemon (state/daemon.json) and its token
    kit.call("sense.character")                        # a capability: its result
    p = kit.propose([("chat.send", {"channel": "guild", "text": "hi"})], title="Say hi")
    kit.wait(p["id"])                                  # the proposal once it ended (done, declined, ...)
    kit.open("companion", minutes=120)                 # start a declared app (one that runs goes on)
    for wake in kit.app("companion"):
        ...                                            # {app, seq, reason, items, skipped, after, next, ...}

Client.app joins an app that runs; it never opens or declares one (Client.open starts a declared app; an app is
declared by a local extension's manifest, by an addon, or with kit.call("kit.app.declare", {...}); WuxianKit
ARCHITECTURE.md section 10). Its cursor is WuxianKit's item id: `since=N` goes on after item N (what was heard
meanwhile comes first, as one wake with reason "catchup"), without it the stream starts where the app's last wake
ended. The stream sends the heartbeat (kit.app.status) so the app is not taken for gone, long-polls its wakes, reads
the status again after a UI reload (kit.ready) or a restart of the daemon, catches up on what it may have missed
(kit.app.recent), leaves out items it gave already, and ends when the app does not run (any more) for any reason but
"replaced". It never raises while the daemon or the game is away: it waits and tries again (1, 2, 5, then every
10 s); `stream.state` tells why it waits.

A local extension can run an app of its own (one its manifest declares with "driver": "local") instead of an agent:
@ext.app(app_id) names the function that gets each wake. 无限工坊 keeps the app open while the extension runs and
hands it the wakes (Extension.app); ext.report(...) tells the game how a piece of its work stands (Extension.report).

A local extension hears the game while its process runs with @ext.on(entry, ...): an addon's events (bus:<topic>), the
game's sources (game:combat.start, chat:guild, route:step) and the sources of extensions on this computer come to the
function as they happen, without polling the game (each call into the game takes one of its mailbox slots: 16,384 a game process, 4,096 with an older WoWBridge):

    @ext.on("bus:mail.arrived")
    def arrived(item):                                 # {source, kind, topic?, data, time, ...}
        ...

wuxiankit.lab (a preview; the file wuxiankit_lab.py next to this one, loaded when first asked for) is the state layer
on this computer: a Mirror of the game's state tree fed by the source `state` (@ext.on("state:<path prefix>")), a
Machine with the meaning of the game's, an Executor's logic, and FakeGame for tests. Its own docstring says how.

Daemon: POST /api/call {addon, name, args, timeout_ms, most?} -> {addon, name, ok, result} (most: the most bytes the
answer may be, 16 MB when not given, which is also the most); GET /api/status -> {link: {state, ...}, ...}; POST /api/addon_events {addon,
topic, since, limit, wait} -> {events: [{id, t, addon, topic, data, dropped}], next, truncated, session}; errors
{"error": {"code", "message"}} with a 4xx / 5xx status. A workshop before 0.9.13 takes one topic (a name or a glob)
only; the client then asks with one glob that covers all of them and keeps the ones asked for.
"""
from __future__ import annotations

import collections
import fnmatch
import http.client
import inspect
import itertools
import json
import math
import os
import queue
import re
import socket
import sys
import threading
import time
import traceback
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, Callable, Iterable, Optional, Union

__version__ = "0.10.0"
__all__ = ["Client", "AppStream", "WuxianError", "daemon_json_path", "read_daemon_json", "cover_glob", "FINAL",
           "beat_rule", "Extension", "ExtensionError", "ExtensionTest", "Option", "Source", "check_args",
           "parse_spec", "check_description", "check_report", "driven_problem"]
LAB_MODULE = "wuxiankit_lab"           # wuxiankit.lab: the file of that name next to this one (a preview)


def __getattr__(name):
    """wuxiankit.lab, loaded when it is first asked for (`from wuxiankit import lab`): the module wuxiankit_lab, from
    the file next to this one (so both are of one version), else from the path. AttributeError when the file was not
    copied along with this one"""
    if name != "lab":
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    module = sys.modules.get(LAB_MODULE)
    if module is None:
        import importlib
        import importlib.util
        path = Path(__file__).resolve().with_name(LAB_MODULE + ".py")
        if path.is_file():
            spec = importlib.util.spec_from_file_location(LAB_MODULE, path)
            module = importlib.util.module_from_spec(spec)
            sys.modules[LAB_MODULE] = module
            try:
                spec.loader.exec_module(module)
            except BaseException:
                sys.modules.pop(LAB_MODULE, None)
                raise
        else:
            try:
                module = importlib.import_module(LAB_MODULE)
            except ImportError:
                raise AttributeError(f"wuxiankit.lab needs {LAB_MODULE}.py next to wuxiankit.py (it is in 无限工坊's "
                                     f"sdk/python): copy it along") from None
    globals()["lab"] = module
    sys.modules.setdefault(__name__ + ".lab", module)    # (so `import wuxiankit.lab` works from then on)
    return module


ADDON = "WuxianKit"
FINAL = frozenset({"done", "failed", "declined", "expired", "undone"})     # a proposal's end states
BACKOFF = (1.0, 2.0, 5.0, 10.0)        # seconds to wait after the 1st, 2nd, 3rd, 4th and later failure in a row
CALL_TIMEOUT_MS = 10000
ANSWER_WAIT = 3600                     # seconds a call's answer may take after its first part (16 MB is some 15
                                       # minutes; the daemon gives up by itself when nothing more comes)
SHORT_ANSWER = 256 * 1024              # bytes: an answer no longer than this (Client.call's most) comes within seconds
POLL_WAIT = 25.0                       # seconds one long-poll waits at most
ASK_EVERY = 60.0                       # wait(): seconds it waits for kit.proposal before it asks the game itself (not
                                       # while the link stands by: the MCP's wk_wait has it so, mcp/kit.py)
LEASE = 600                            # an app's lease when its status gives none
CATCHUP = 100                          # the items a catch-up asks kit.app.recent for: all an app keeps
STATUS_WAIT = 5.0                      # seconds the daemon's status may take (the heartbeat asks how the link is)


def beat_rule(lease) -> tuple:
    """(every, slack) of an app's heartbeat for its lease in seconds (LEASE when it gives none), as `wuxian listen`
    has it: kit.app.status every max(30, lease / 3) s while the link to the game is online; while it stands by (no
    session: a heartbeat would open one for itself alone) not before lease - max(90, lease / 3) s since the last one
    (slack; lease 600: every 200 s online, after 400 s standing by)"""
    lease = lease if isinstance(lease, (int, float)) and not isinstance(lease, bool) and lease > 0 else LEASE
    return max(30.0, lease / 3), lease - max(90.0, lease / 3)


CARRIES = (0, 10, 3)                   # the WuxianKit and WoWBridge from which the game keeps a run its local program
                                       # drives alive itself (WuxianKit's Run.lua Carried: driver "local" only)


def version_of(text) -> Optional[tuple]:
    """(major, minor, patch) of a version such as "0.10.4" (or "0.10.4-dev"); None for anything else"""
    if not isinstance(text, str):
        return None
    parts = text.split("-", 1)[0].split(".")
    if len(parts) < 3 or not all(p.isdigit() for p in parts[:3]):
        return None
    return tuple(int(p) for p in parts[:3])


def carried(status, app) -> bool:
    """whether an app needs no heartbeat while the link stands by: the game keeps its run alive itself. status: the
    daemon's (link.addon_version is WoWBridge's, kit.version WuxianKit's), app: the app's kit.app.status. Only an app
    a local extension's program drives (driver "local"), with both 0.10.3 or later; an agent's app would end at its
    lease without one. (The workshop's local/wakes.py has the same.)"""
    if not isinstance(status, dict) or not isinstance(app, dict):
        return False
    if app.get("driver") != "local" and app.get("by") != "local":
        return False
    link, kit = status.get("link"), status.get("kit")
    bridge = version_of(link.get("addon_version")) if isinstance(link, dict) else None
    kit = version_of(kit.get("version")) if isinstance(kit, dict) else None
    return bridge is not None and kit is not None and bridge >= CARRIES and kit >= CARRIES


def daemon_json_path(override: Union[str, os.PathLike, None] = None) -> Path:
    """where the daemon says where it listens: %WUXIAN_HOME%\\state\\daemon.json, else
    %LOCALAPPDATA%\\WuxianWorkshop\\state\\daemon.json (the workshop's paths.daemon_file())"""
    if override:
        return Path(override)
    home = os.environ.get("WUXIAN_HOME")
    if home:
        root = Path(home)
    else:
        local = os.environ.get("LOCALAPPDATA")
        root = (Path(local) if local else Path.home() / "AppData" / "Local") / "WuxianWorkshop"
    return root / "state" / "daemon.json"


def read_daemon_json(path: Union[str, os.PathLike]) -> Optional[dict]:
    """{port, token, url?, pid, started}; None when the file is not there, not JSON or without port and token"""
    try:
        info = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return info if isinstance(info, dict) and info.get("port") and info.get("token") else None


class WuxianError(Exception):
    """a request that did not work. reason: for people; code: the daemon's error code (link_down, call_failed,
    bad_request, ...) or one of the client's own: no_daemon (not running, not reachable, no whole HTTP answer),
    timeout, bad_answer, no_proposal; status: the HTTP status (0 when no answer came)"""

    def __init__(self, reason: str, code: str = "", status: int = 0):
        super().__init__(reason)
        self.reason, self.code, self.status = reason, code, status

    def __repr__(self):
        return f"WuxianError({self.reason!r}, {self.code!r}, {self.status})"


GLOB_CHARS = "*?["
CLASS_UNSAFE = set("]!^-\\[")


def cover_glob(topics: Iterable[str]) -> str:
    """one glob that matches every topic given (names or globs), for a daemon that takes one topic only: a character
    class for each place of the shortest literal start, then *. "app.x", "kit.app", "kit.ready" -> "[ak][ip][pt].[arx]*" """
    topics = list(topics)
    if len(topics) == 1:
        return topics[0]
    heads = [t[:min([t.index(c) for c in GLOB_CHARS if c in t] or [len(t)])] for t in topics]
    out = []
    for i in range(min((len(h) for h in heads), default=0)):
        chars = sorted({h[i] for h in heads})
        if CLASS_UNSAFE & set(chars):
            break
        out.append(chars[0] if len(chars) == 1 else "[" + "".join(chars) + "]")
    return "".join(out) + "*"


def _topic_list(topics: Union[str, Iterable[str]]) -> list[str]:
    out = [topics] if isinstance(topics, str) else [t for t in topics]
    if not out or not all(isinstance(t, str) and t.strip() for t in out):
        raise ValueError("topics: a topic or a list of topics (names or globs)")
    return out


class Client:
    """the daemon of 无限工坊 on this computer. daemon_json: where its daemon.json is (default: daemon_json_path()).
    clock and sleep: time.time and time.sleep, replaced in tests"""

    def __init__(self, daemon_json: Union[str, os.PathLike, None] = None, *, clock: Callable[[], float] = time.time,
                 sleep: Callable[[float], None] = time.sleep, addon: str = ADDON):
        self.path = daemon_json_path(daemon_json)
        self.clock, self.sleep, self.addon = clock, sleep, addon
        self._info: Optional[dict] = None
        self.daemon: Optional[tuple] = None              # (pid, started) of the daemon last read: changes on a restart
        self.topic_mode: Optional[str] = None            # "list" or "glob" once known (reset on a daemon restart)

    # ---- the daemon

    def info(self) -> dict:
        """daemon.json as last read; read again after a failed connection or a 401"""
        if self._info is None:
            info = read_daemon_json(self.path)
            if info is None:
                raise WuxianError(f"无限工坊 is not running (no daemon.json at {self.path})", "no_daemon")
            ident = (info.get("pid"), info.get("started"))
            if self.daemon is not None and ident != self.daemon:
                self.topic_mode = None                   # another daemon: maybe another workshop version
            self.daemon, self._info = ident, info
        return self._info

    def forget(self) -> None:
        """read daemon.json again before the next request"""
        self._info = None

    def status(self) -> dict:
        """the daemon's status (GET /api/status): {link: {state: "online" | "standby" | ..., ...}, ...}; it asks
        nothing of the game"""
        return self.request("/api/status", None, STATUS_WAIT, method="GET")

    def link_state(self) -> Optional[str]:
        """how the link to the game is now, as the daemon's status says it ("online": a session is open, "standby":
        it opens one when something has to pass, ...); None when it cannot be read"""
        try:
            link = self.status().get("link")
        except WuxianError:
            return None
        state = link.get("state") if isinstance(link, dict) else None
        return state if isinstance(state, str) else None

    def request(self, path: str, body: Optional[dict], timeout: float, method: str = "POST") -> dict:
        """one POST (or GET, body None) to the daemon: its JSON answer, or WuxianError. A 401 reads daemon.json again
        and tries once more (the daemon restarted with another token)"""
        info = self.info()
        try:
            return self._post(info, path, body, timeout, method)
        except WuxianError as e:
            if e.status != 401:
                raise
            first = e
        try:                                             # _post forgot daemon.json: read it again
            fresh = self.info()
        except WuxianError:
            raise first from None
        if fresh.get("token") == info.get("token"):
            raise first
        return self._post(fresh, path, body, timeout, method)

    def _post(self, info: dict, path: str, body: Optional[dict], timeout: float, method: str = "POST") -> dict:
        base = (info.get("url") or f"http://127.0.0.1:{info['port']}/").rstrip("/")
        data = json.dumps(body).encode("utf-8") if body is not None else None
        req = urllib.request.Request(base + path, data=data, method=method, headers={
            "Authorization": f"Bearer {info['token']}", "Accept": "application/json",
            "Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                payload = resp.read()
        except urllib.error.HTTPError as e:
            code, message = "http_error", f"{e.code} {e.reason}"
            try:
                err = json.loads(e.read())["error"]
                code, message = str(err.get("code") or code), str(err.get("message") or message)
            except (ValueError, KeyError, TypeError, OSError, http.client.HTTPException):
                pass
            finally:
                e.close()
            if e.code == 401:
                self.forget()
            if code == "link_down":
                raise WuxianError("the game is not connected (not running, not in the world, or minimized)", code,
                                  e.code) from None
            raise WuxianError(message[:2000], code, e.code) from None
        except (socket.timeout, TimeoutError):
            raise WuxianError(f"the daemon did not answer in {timeout:.0f} s", "timeout") from None
        except (urllib.error.URLError, OSError) as e:
            self.forget()
            reason = getattr(e, "reason", e)
            if isinstance(reason, (socket.timeout, TimeoutError)):
                raise WuxianError(f"the daemon did not answer in {timeout:.0f} s", "timeout") from None
            raise WuxianError(f"无限工坊 is not running (nothing answers at {base}: {reason})", "no_daemon") from None
        except http.client.HTTPException as e:          # the answer broke off (IncompleteRead: the daemon ended while
            self.forget()                                # it wrote) or is no HTTP (BadStatusLine: another program has
            why = " ".join(f"{type(e).__name__}: {e}".split())[:200]       # the port of an old daemon.json)
            raise WuxianError(f"无限工坊 is not running (no whole answer at {base}: {why})", "no_daemon") from None
        try:
            answer = json.loads(payload) if payload else {}
        except ValueError:
            raise WuxianError("the daemon's answer is not JSON", "bad_answer") from None
        if not isinstance(answer, dict):
            raise WuxianError("the daemon's answer is not a JSON object", "bad_answer")
        return answer

    # ---- capabilities and proposals

    def call(self, name: str, args: Optional[dict] = None, *, timeout_ms: int = CALL_TIMEOUT_MS,
             most: Optional[int] = None) -> Any:
        """a WuxianKit capability in the game (`sense.character`, `chat.send`, ...; a local extension's is called with
        `wuxian wk` or its `wk_` tool, not from here): its result. A Send or Change answers with its
        proposal {id, state, steps}; _title, _ttl and _after in args set its title, ttl and earliest time. A capability
        that refused (bad args, an error in the game) is WuxianError code call_failed. The answer may be up to 16 MB;
        most: fewer bytes it may be at most (a longer one is an error of the call, and nothing of it is sent).
        timeout_ms is the time of the answer's first part: a long one comes in parts, for as long as they keep
        coming (so the wait here is long, unless most is 256 KB or less: such an answer comes within seconds)"""
        body: dict = {"addon": self.addon, "name": name, "timeout_ms": int(timeout_ms)}
        if args is not None:
            body["args"] = args
        if most is not None:
            body["most"] = int(most)
        long = most is None or most > SHORT_ANSWER
        return self.request("/api/call", body, timeout_ms / 1000 + (ANSWER_WAIT if long else 30)).get("result")

    def propose(self, steps: Iterable, title: Optional[str] = None, ttl: Optional[float] = None,
                after: Optional[float] = None) -> dict:
        """several Send / Change steps in one proposal the player confirms once (kit.propose). steps: {"cap", "args"}
        or (cap, args). ttl: seconds it waits for the player (10-600); after: a Unix time before which it may not run"""
        norm = []
        for s in steps:
            if isinstance(s, dict):
                norm.append({"cap": s.get("cap"), "args": s.get("args") or {}})
            else:
                cap, args = (list(s) + [None])[:2]
                norm.append({"cap": cap, "args": args or {}})
        body = {"steps": norm}
        for k, v in (("title", title), ("ttl", ttl), ("after", after)):
            if v is not None:
                body[k] = v
        return self.call("kit.propose", body, most=SHORT_ANSWER)

    def proposal(self, proposal_id: int) -> Optional[dict]:
        """a proposal as the game has it now; None when the game has no such one"""
        try:
            p = self.call("kit.proposal", {"id": proposal_id}, most=SHORT_ANSWER)
        except WuxianError as e:
            if e.code == "call_failed":
                return None
            raise
        return p if isinstance(p, dict) else None

    def wait(self, proposal_id: int, timeout: float = 120) -> dict:
        """the proposal once it ended (state done, failed, declined, expired or undone). After timeout seconds: the
        proposal as it is then, with timeout = True. Hears kit.proposal, which ends it; with none for ASK_EVERY s it
        asks the game (kit.proposal: an event may have been lost), not while the link stands by (each ask would open
        a session, and an event of the game comes up with the next one anyway), and at once when the game's UI session
        changed (a reload drops the proposals that have not run), as the MCP's wk_wait does.
        WuxianError code no_proposal: the game has no such proposal (a UI reload drops the ones that have not run),
        at the start or when it is asked again while waiting"""
        first = self.events("kit.proposal", since=-1, wait=0, limit=1)
        mark, session = first.get("next", -1), first.get("session")
        now = self.proposal(proposal_id)
        if now is None:
            raise WuxianError(f"no proposal #{proposal_id} in the game: it never ran and is gone", "no_proposal")
        deadline = self.clock() + max(0.0, float(timeout))
        asked = self.clock()
        while now.get("state") not in FINAL:
            left = deadline - self.clock()
            if left <= 0:
                return dict(now, timeout=True)
            t0 = self.clock()
            ans = self.events("kit.proposal", since=mark, wait=min(left, max(0.0, asked + ASK_EVERY - t0)))
            mark = ans.get("next", mark)
            said = ans.get("session")
            reloaded = said is not None and session is not None and said != session
            session = said if said is not None else session
            events = ans.get("events") or []
            mine = [e["data"] for e in events if isinstance(e.get("data"), dict)
                    and e["data"].get("id") == proposal_id]
            if mine:
                now = dict(now, **mine[-1])
                if now.get("state") in FINAL:
                    full = self.proposal(proposal_id)
                    return full if full and full.get("state") in FINAL else now
                continue
            if reloaded or not events and self.clock() - asked >= ASK_EVERY:
                asked = self.clock()                    # (standing by: looked again in ASK_EVERY s)
                if reloaded or self.link_state() != "standby":
                    fresh = self.proposal(proposal_id)  # nothing heard: an event may have been lost
                    if fresh is None:                   # dropped (a reload): no end will come, so not waited for
                        raise WuxianError(f"no proposal #{proposal_id} in the game any more: it did not run (a UI "
                                          f"reload drops the ones that have not run)", "no_proposal")
                    if fresh.get("state"):
                        now = fresh
                        if now["state"] in FINAL:
                            return now
            if not events and self.clock() - t0 < 0.5:  # nothing came, at once: do not spin
                self.sleep(min(1.0, max(0.0, deadline - self.clock())))
        return now

    # ---- events

    def events(self, topics: Union[str, Iterable[str]], since: int = -1, wait: float = POLL_WAIT,
               limit: int = 100) -> dict:
        """WuxianKit's events of these topics (a name or a glob, or a list of them) from id `since` on (-1: only the
        ones still to come), at most `limit`; with `wait` seconds and none there yet, it waits for the first one.
        {events: [{id, t, addon, topic, data, dropped}], next (the since of the next ask), truncated, session}"""
        wanted = _topic_list(topics)
        wait = max(0.0, min(float(wait), 300.0))
        body = {"addon": self.addon, "since": since, "limit": limit, "wait": wait}
        if len(wanted) == 1:
            ans = self.request("/api/addon_events", dict(body, topic=wanted[0]), wait + 30)
        else:
            ans = None
            if self.topic_mode != "glob":
                try:
                    ans = self.request("/api/addon_events", dict(body, topic=wanted), wait + 30)
                    self.topic_mode = "list"
                except WuxianError as e:
                    if not (e.status == 400 and e.code == "bad_request" and "topic" in e.reason):
                        raise
                    self.topic_mode = "glob"             # a workshop before lists: one glob, filtered here
            if ans is None:
                ans = self.request("/api/addon_events", dict(body, topic=cover_glob(wanted)), wait + 30)
        events = [e for e in ans.get("events") or [] if isinstance(e, dict)
                  and any(fnmatch.fnmatchcase(str(e.get("topic") or ""), t) for t in wanted)]
        return dict(ans, events=events)

    # ---- apps

    def open(self, app_id: str, minutes: Optional[float] = None, lease: Optional[float] = None) -> dict:
        """start a declared app (kit.app.open {app, minutes?, lease?}): its status {on, ends, lease, next, ...}. One
        that runs goes on (with the new minutes / lease when given). WuxianError code not_started: it cannot start now
        (the player blocked it, ...); code call_failed: no app of this id is declared"""
        args: dict = {"app": app_id}
        for k, v in (("minutes", minutes), ("lease", lease)):
            if v is not None:
                args[k] = v
        ans = self.call("kit.app.open", args, most=SHORT_ANSWER)
        ans = ans if isinstance(ans, dict) else {}
        if ans.get("on") is False:
            raise WuxianError(str(ans.get("blocked") or ans.get("why") or f"the app {app_id} did not start"),
                              "not_started")
        return ans

    def app(self, app_id: str, *, since: Optional[int] = None, wait: Optional[float] = None,
            yield_timeouts: bool = False) -> "AppStream":
        """the wakes of an AI app that runs (ARCHITECTURE.md section 10): {app, seq, reason, items, skipped, after,
        next, state?, pace?, quiet?, notes?}; a wake covers the items after < id <= next. It joins only: an app that
        does not run ends the stream at once (stream.ended tells why); Client.open starts one. since: the id of the
        last item you handled (a wake's next): what the app's wakes brought after it comes first, as one wake with
        reason "catchup"; None: from where its last wake ended (what it heard since and still gathers comes with its
        next wake). wait: seconds one next() blocks at most (None: until a wake); after it, next() gives None with
        yield_timeouts=True, else the iteration stops (the stream stays open: iterate again to go on)"""
        return AppStream(self, app_id, since=since, wait=wait, yield_timeouts=yield_timeouts)


def _id(v) -> Optional[int]:
    """an item id as the game's JSON gives it (12 or 12.0): 12; None for anything else"""
    if isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v):
        return None
    return int(v)


class AppStream:
    """the wakes of one app that runs; see Client.app. Attributes: cursor (the id of the last item given or passed
    over: pass it as since to go on later; None until the app's status was read, unless since was given); state
    ("connected" | "waiting", reason); ended (None while it listens; else why it ended: stopped, player, expired,
    left, extension, forgotten, closed, ...); status (the last kit.app.status answer)"""

    def __init__(self, client: Client, app_id: str, *, since: Optional[int] = None, wait: Optional[float] = None,
                 yield_timeouts: bool = False):
        self.client, self.id = client, app_id
        self.wait, self.yield_timeouts = wait, yield_timeouts
        self.topic = f"app.{app_id}"
        self.topics = [self.topic, "kit.app", "kit.ready"]
        self.state: tuple[str, str] = ("waiting", "not connected yet")
        self.ended: Optional[str] = None
        self.status: dict = {}
        self.cursor: Optional[int] = None if since is None else max(0, int(since))
        self._at = -1                                    # the place in the daemon's events (-1: not marked yet)
        self._daemon: Optional[tuple] = None
        self._joined = False                             # the status was read since the last doubt about the app
        self._missed = since is not None                 # wakes may have passed: catch up before the next poll
        self._sent: Optional[int] = None                 # where the app's wakes got (the status's sent)
        self._held: list = []                            # wakes that wait for a catch-up that failed
        self._beat_at = 0.0                              # when the next heartbeat is due
        self._beaten: Optional[float] = None             # when the last one went
        self._fails = 0
        self._retry_at = 0.0
        self._pending: collections.deque = collections.deque()

    # ---- iteration

    def __iter__(self):
        return self

    def __next__(self) -> Optional[dict]:
        wake = self.get(self.wait)
        if wake is None and not self._pending:
            if self.ended is not None or not self.yield_timeouts:
                raise StopIteration
        return wake

    def get(self, timeout: Optional[float] = None) -> Optional[dict]:
        """the next wake; None after timeout seconds (None: wait until one comes) or once the app ended (see ended)"""
        clock = self.client.clock
        deadline = None if timeout is None else clock() + max(0.0, float(timeout))
        while True:
            if self._pending:
                return self._pending.popleft()
            if self.ended is not None:
                return None
            left = None if deadline is None else deadline - clock()
            if left is not None and left <= 0:
                return None
            self._step(POLL_WAIT if left is None else min(left, POLL_WAIT))

    def close(self, stop: bool = False) -> None:
        """stop listening; stop=True also stops the app in the game (kit.app.stop)"""
        if stop:
            try:
                self.client.call("kit.app.stop", {"app": self.id}, most=SHORT_ANSWER)
            except WuxianError:
                pass
        if self.ended is None:
            self.ended = "closed"
        self._pending.clear()

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()

    # ---- one round

    def _step(self, budget: float) -> None:
        c = self.client
        now = c.clock()
        if now < self._retry_at:                         # backing off: sleep until then (or the budget is spent)
            c.sleep(max(0.0, min(budget, self._retry_at - now)))
            return
        fails = self._fails
        try:
            c.info()
            self._check_daemon()
            if self._at == -1:                           # mark the place first: no wake between status and poll is lost
                self._at = c.events(self.topics, since=-1, wait=0, limit=1).get("next", -1)
            if not self._joined or self._beat_due(c.clock()):
                self._join()                             # the heartbeat too
                if self.ended is not None:
                    return
            if self._missed:
                self._catch_up()
                self._missed = False
            if self._held:
                held, self._held = self._held, []
                for data in held:
                    self._wake(data)
                if self._held:                           # the catch-up failed again: _wake set the backoff
                    return
            if self._pending:
                return self._ok()
            ans = c.events(self.topics, since=self._at, wait=max(0.0, min(budget, self._beat_at - c.clock())))
        except WuxianError as e:
            return self._fail(e.reason)
        if self._check_daemon():                         # the answer came from another daemon: from the start
            return
        nxt = ans.get("next")
        if isinstance(nxt, int) and not isinstance(nxt, bool):
            self._at = nxt
        if ans.get("truncated"):                         # the daemon dropped events we did not read: where the app's
            self._missed, self._joined = True, False     # wakes got by now is in its status
        for ev in ans["events"]:
            self._take(ev)
            if self.ended is not None:
                break
        if self._fails == fails:
            self._ok()

    def _check_daemon(self) -> bool:
        """True when the daemon is another one than the last time: its event ids start again, so the stream asks from
        the next one to come, reads the app's status and catches up"""
        ident = self.client.daemon
        if self._daemon is not None and ident != self._daemon:
            self._daemon, self._at, self._joined, self._missed = ident, -1, False, True
            return True
        self._daemon = ident
        return False

    def _join(self) -> None:
        """read the app's status (which is its heartbeat as well): it runs, or the stream ends"""
        c = self.client
        self._joined = False
        try:
            ans = c.call("kit.app.status", {"app": self.id}, most=SHORT_ANSWER)
        except WuxianError as e:
            if e.code != "call_failed":
                raise
            self.ended = "stopped"                       # the game knows no app of this id
            return
        if not isinstance(ans, dict) or not ans:
            raise WuxianError("kit.app.status gave no status", "bad_answer")
        self.status = ans
        if not ans.get("on"):
            self.ended = str(ans.get("why") or "stopped")
            return
        self._beaten = c.clock()
        self._beat_at = self._beaten + self.beat_every
        nxt, self._sent = _id(ans.get("next")), _id(ans.get("sent"))
        if self.cursor is None:                          # a WuxianKit without sent: from its newest item on
            self.cursor = self._sent if self._sent is not None else nxt or 0
        elif nxt is not None and nxt < self.cursor:      # the app's items end before the cursor (another character,
            self.cursor = nxt                            # saved data that started again): every wake would be a repeat
        self._joined = True

    @property
    def beat_every(self) -> float:
        """seconds between heartbeats while the link is online: a third of the lease, at least 30 (beat_rule)"""
        return beat_rule(self.status.get("lease"))[0]

    def _beat_due(self, now: float) -> bool:
        """whether the heartbeat goes now: it is due (beat_every after the last), unless the link stands by and the
        lease has room until lease - max(90, lease / 3) s after the last one (beat_rule: then it moves there); while it
        stands by not at all when the game keeps the run alive itself (carried: an app a local program drives,
        WuxianKit and WoWBridge 0.10.3 on; looked at again every beat_every s). The daemon's status says how the link
        is; one that cannot be read: it goes as it is due"""
        if now < self._beat_at:
            return False
        slack = beat_rule(self.status.get("lease"))[1]
        if self._beaten is None:
            return True
        local = self.status.get("driver") == "local" or self.status.get("by") == "local"
        if not local and now - self._beaten >= slack:
            return True                                  # no room, and the game carries no agent's run
        try:
            daemon = self.client.status()
        except WuxianError:
            return True
        link = daemon.get("link") if isinstance(daemon, dict) else None
        word = link.get("state") if isinstance(link, dict) else None
        if word == "standby" and carried(daemon, self.status):
            self._beat_at = now + self.beat_every
            return False
        if now - self._beaten >= slack or word != "standby":
            return True
        self._beat_at = self._beaten + slack
        return False

    def _catch_up(self, upto: Optional[int] = None) -> None:
        """the items after the cursor that the app's wakes brought and that did not get here (kit.app.recent), as one
        wake with reason "catchup": up to `upto` (the `after` of the wake that showed the gap, which is given after
        it), else up to the status's sent; what the app heard later comes with a wake, when the app sends it. (A
        WuxianKit without sent: all it heard.)"""
        upto = self._sent if upto is None else upto
        if upto is not None and upto <= self.cursor:
            return
        try:
            res = self.client.call("kit.app.recent", {"app": self.id, "since": self.cursor, "limit": CATCHUP},
                                   most=SHORT_ANSWER)
        except WuxianError:
            self._joined = False                         # the status first, then this again
            raise
        res = res if isinstance(res, dict) else {}
        got = res.get("items") if isinstance(res.get("items"), list) else []
        ids = [(_id(it.get("id")), it) for it in got if isinstance(it, dict)]
        items = [it for n, it in ids if n is not None and n > self.cursor and (upto is None or n <= upto)]
        if items:
            newest = upto if upto is not None else max(_id(items[-1]["id"]), _id(res.get("next")) or 0)
            self._pending.append(dict(app=self.id, reason="catchup", items=items, skipped=0, after=self.cursor,
                                      next=newest))
            self.cursor = newest
        elif upto is not None:
            self.cursor = upto                           # the app keeps them no more: its wakes go on from there

    def _take(self, ev: dict) -> None:
        topic, data = ev.get("topic"), ev.get("data")
        if topic == "kit.ready":                         # a login or a UI reload: does the app still run?
            self._joined = False
            return
        if not isinstance(data, dict):
            return
        if topic == "kit.app" and data.get("app") == self.id:
            if data.get("on") is not False:              # opened again, or changed
                self._joined = False
            elif data.get("why") != "replaced":
                self.ended = str(data.get("why") or "stopped")
            return
        if topic == self.topic:
            self._wake(data)

    def _wake(self, data: dict) -> None:
        """one wake of the app: {..., items, skipped, after, next} covers the items after < id <= next. A gap before
        it (after is past the cursor) is caught up first, up to its after; it comes without the items given already,
        not at all when it only repeats. A wake that brings nothing (idle) comes as it is"""
        if self._held:                                   # in order, behind the ones that wait
            self._held.append(data)
            return
        nxt, after = _id(data.get("next")), _id(data.get("after"))
        if nxt is None or self.cursor is None:           # no cursor in it: as it is
            self._pending.append(data)
            return
        if after is not None and after > self.cursor:
            try:
                self._catch_up(after)
            except WuxianError as e:
                self._held.append(data)
                self._fail(e.reason)
                return
        items = data.get("items") if isinstance(data.get("items"), list) else []
        skipped = (_id(data.get("skipped")) or 0) > 0
        if (items or skipped) and nxt <= self.cursor:
            return                                       # given already
        cursor = self.cursor
        fresh = [it for it in items if not (isinstance(it, dict) and _id(it.get("id")) is not None
                                            and _id(it["id"]) <= cursor)]
        self.cursor = max(cursor, nxt)
        if items and not fresh and not skipped:
            return
        self._pending.append(data if len(fresh) == len(items) else dict(data, items=fresh))

    # ---- state and backoff

    def _ok(self) -> None:
        self._fails, self._retry_at = 0, 0.0
        if self.state[0] != "connected":
            self.state = ("connected", "")

    def _fail(self, reason: str) -> None:
        self._fails += 1
        self._retry_at = self.client.clock() + BACKOFF[min(self._fails, len(BACKOFF)) - 1]
        self.state = ("waiting", reason)


# ---- local extensions ------------------------------------------------------------------------------------------------

MANIFEST = "wuxian-extension.json"       # a local extension's manifest, in its folder
BAD_ARGS, NO_CAPABILITY, FAILED, BUSY, CANCELLED = -32602, -32601, 1, 2, 3     # a call's error codes
REASONS = {BAD_ARGS: "bad_args", NO_CAPABILITY: "no_capability", FAILED: "failed", BUSY: "busy",
           CANCELLED: "cancelled"}       # error.data.reason of each code
PARSE_ERROR, BAD_REQUEST = -32700, -32600
CALL_WAIT = 120.0                        # seconds ext.call waits for the workshop's answer
SHUTDOWN_GRACE = 3.0                     # seconds run() lets running calls finish after shutdown
HELD_EVENTS = 100                        # events kept until initialize is answered
HEAR_QUEUE = 600                         # items waiting for one @ext.on function at most (the workshop's minute)
HEARS_WORKSHOP = (0, 10, 4)              # the first 无限工坊 that hears for an extension's process (@ext.on)

# What a declaration may be and how a call's arguments are checked: the text 无限工坊 checks them with, copied from
# its src/wuxianworkshop/local/validate.py by scripts/sync_sdk_validate.py (a test compares the two). Change it there,
# never here.
# ---- shared: begin ---------------------------------------------------------------------------------------------------
CAP_NAME = re.compile(r"^[a-z][a-z0-9_]*(\.[a-z][a-z0-9_]*)*\Z")     # say, pool.list: dotted parts, a letter first each
CAP_NAME_MAX = 48
TOOL_NAME_MAX = 48                     # the agent's tool wk_<extension id>_<name, dots as _>
SOURCE_NAME = re.compile(r"^[a-z][a-z0-9_]{0,23}\Z")
OPTION_NAME = re.compile(r"^[a-z][a-z0-9_]{0,39}\Z")     # (rules().option_name: the kit's option.name)
ARG_NAME = re.compile(r"^[A-Za-z_][A-Za-z0-9_]{0,47}\Z")
KINDS = ("see", "keep", "point")       # Read, Store, Guide; say / do (proposals) come later
OPTION_KINDS = ("boolean", "text", "number", "choice")
TYPES = ("string", "number", "boolean", "table", "any")
TIMEOUT_DEFAULT, TIMEOUT_MOST = 30, 600      # seconds the workshop waits for a capability
TEXT_MOST = 200                        # bytes of a text option's value (the kit's option.text.bytes: it cuts more)
TITLE_MAX = 48                         # bytes, as WuxianKit takes a title
CAP_NAME_HINT = "lowercase letters, digits, _ and dots, a letter first in every part (say, pool.list)"
SOURCE_NAME_HINT = "lowercase letters, digits and _, a letter first, at most 24 characters (said)"
OPTION_NAME_HINT = "lowercase letters, digits and _, a letter first, at most 40 characters"
ARG_NAME_HINT = "letters, digits and _, no digit first, at most 48 characters"
SPEC_HINT = ("string number boolean table any; a|b for either; words that are no type names are the values it may "
             "take; a trailing ? makes it optional")

# WuxianKit's own rules for what the workshop hands it (an app's declaration, a local extension's options, a report, the
# list of local extensions), as its manifest's `limits` names them (flat dotted keys). The defaults are its one table
# (Core/Kit.lua ns.LIMITS), for a WuxianKit whose manifest has none; a manifest that gives limits overrides them key by
# key (use_limits), so the two cannot drift apart
LIMITS = {
    "name.bytes": 64,
    "extension.id": "[a-z][a-z0-9_]*",
    # (app.<id> are the apps' wakes; lab is the lab's own extension; state, sm and ui are the state tree's)
    "extension.reserved": ["app", "lab", "state", "sm", "ui"],
    "app.id": "[a-z][a-z0-9_]*", "app.id.bytes": 24,
    "app.reserved": ["help", "lang", "no", "yes"],          # (/wk's own words: the manifest fills them in)
    "app.title.bytes": 48, "app.hint.bytes": 120, "app.label.bytes": 24, "app.word.bytes": 32,
    "app.prompt": "[a-z0-9][a-z0-9_-]*", "app.prompt.bytes": 48,
    "app.hear.max": 16, "app.see.max": 8, "app.list.max": 16, "app.controls.max": 12,
    "app.option.max": 8, "app.option.choices.max": 8,
    "app.minutes": 120, "app.minutes.max": 720,
    "app.lease": 600, "app.lease.min": 60, "app.lease.max": 43200,
    "app.agent.max": 8, "app.local.max": 16, "app.temp.max": 4,
    # a local extension's options as kit.local.set takes them (an app declaration's own: app.option.*)
    "option.max": 16, "option.choices.max": 12, "option.step.positive": True,
    "option.kinds": ["boolean", "number", "choice", "text"],
    "option.name": "[a-z][a-z0-9_]*", "option.name.bytes": 40,
    "option.title.bytes": 60, "option.hint.bytes": 120, "option.unit.bytes": 24, "option.label.bytes": 24,
    "option.text.bytes": 200,
    "local.max": 32, "local.id": "[a-z][a-z0-9_]*", "local.id.bytes": 40, "local.list.max": 16,
    "local.addon.bytes": 64, "local.title.bytes": 60, "local.version.bytes": 24, "local.author.bytes": 40,
    "local.notes.bytes": 200,
    "report.key.bytes": 64, "report.step": "[a-z0-9_]+", "report.step.bytes": 24, "report.text.bytes": 200,
    "report.count.nonneg": True, "report.data.bytes": 4096, "report.kept": 8,
    "report.states": ["run", "done", "failed", "retry"],
}
PATTERNS = tuple(k for k, v in LIMITS.items() if isinstance(v, str))   # matched whole (re.fullmatch; Lua adds ^ $)


class Rules:
    """LIMITS with a manifest's limits over them: a key it does not know, or a value of another type (a pattern that
    does not compile), keeps the default"""

    def __init__(self, limits=None):
        merged = dict(LIMITS)
        for k, v in (limits.items() if isinstance(limits, dict) else ()):
            d = LIMITS.get(k)
            if isinstance(d, bool):
                ok = isinstance(v, bool)
            elif isinstance(d, int):
                ok = finite(v) and v == int(v) and v >= 0
                v = int(v) if ok else v
            elif isinstance(d, str):
                ok = isinstance(v, str)
            else:                                  # a list of words (Lua's empty table may come as {})
                v = [] if v == {} else v
                ok = isinstance(v, list) and all(isinstance(x, str) for x in v)
            if ok:
                merged[k] = v
        self.patterns = {}
        for k in PATTERNS:
            try:
                self.patterns[k] = re.compile(merged[k])
            except (re.error, TypeError):
                merged[k] = LIMITS[k]
                self.patterns[k] = re.compile(LIMITS[k])
        self.limits = merged
        self.reserved = frozenset(merged["app.reserved"])

    def __getitem__(self, key):
        return self.limits[key]

    def fits(self, key, value, most=None):
        """whether value is a text the pattern of limit `key` matches whole, of at most limit `most` bytes"""
        if not isinstance(value, str) or not self.patterns[key].fullmatch(value):
            return False
        return most is None or len(value.encode("utf-8")) <= self.limits[most]

    def app_id(self, value):
        """whether value is an app's id WuxianKit takes (its pattern and length, none of /wk's own words)"""
        return self.fits("app.id", value, "app.id.bytes") and value not in self.reserved

    def app_id_problem(self, value):
        if not self.fits("app.id", value, "app.id.bytes"):
            return f"{value!r} is not an app id"
        if value in self.reserved:
            return f"{value!r} is /wk's own word ({', '.join(sorted(self.reserved))}): no app's id"
        return None

    def report_step(self, value):
        return self.fits("report.step", value, "report.step.bytes")

    def option_name(self, value):
        return self.fits("option.name", value, "option.name.bytes")


APP_ID_HINT = "lowercase letters, digits and _, a letter first, at most 24 characters; not help, lang, yes or no"
RULES = Rules()


def rules():
    """the rules in force: the game's WuxianKit's as its manifest gave them last (use_limits), else LIMITS"""
    return RULES


def use_limits(limits):
    """the rules from a manifest's limits (None, or a manifest without them: the defaults); returns them"""
    global RULES
    RULES = Rules(limits)
    return RULES


def text_of(value, most=None):
    """a one-line text, stripped; None when it is no text (or longer than `most` bytes of UTF-8)"""
    if not isinstance(value, str) or not value.strip():
        return None
    value = " ".join(value.split())
    try:
        size = len(value.encode("utf-8"))
    except UnicodeEncodeError:             # half of a surrogate pair ("\ud800"): nothing that can be written or shown
        return None
    return value if most is None or size <= most else None


def finite(v):
    try:
        return isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v)
    except OverflowError:                  # an integer no float holds
        return False


def tool_name(eid, name):
    """the agent's tool of the capability `name` of the extension `eid`"""
    return f"wk_{eid}_{name.replace('.', '_')}"


def cap_name_problem(name, eid=None):
    """why `name` is no capability name (None: it is one); with the extension's id, also that its tool name fits"""
    if not isinstance(name, str) or not CAP_NAME.match(name) or len(name) > CAP_NAME_MAX:
        return f"{name!r} is no capability name"
    if isinstance(eid, str) and len(tool_name(eid, name)) > TOOL_NAME_MAX:
        return (f"{name!r} is too long a capability name: its tool {tool_name(eid, name)} has more than {TOOL_NAME_MAX} "
                "characters")
    return None


def parse_spec(text):
    """an argument's spec, as WuxianKit writes them: "string", "number", "boolean", "table" (a JSON object or array) or
    "any", several of those ("string|number"), or else the strings it may be ("fast|slow"); a "?" after it makes it
    optional. -> {text, optional, types: [...]} or {text, optional, enum: [...]}; ValueError for a bad spec"""
    if not isinstance(text, str) or not text.strip() or text == "?":
        raise ValueError(f"an argument's spec is a string such as \"string\" or \"number?\", not {text!r}")
    optional = text.endswith("?")
    parts = (text[:-1] if optional else text).split("|")
    if any(not p or p.strip() != p for p in parts):
        raise ValueError(f"{text!r}: the parts between | are names, without spaces, none empty")
    if all(p in TYPES for p in parts):
        return {"text": text, "optional": optional, "types": parts}
    return {"text": text, "optional": optional, "enum": parts}


def arg_problem(spec):
    """why an argument's spec cannot be read (None: it can), and a warning (or None)"""
    try:
        parsed = parse_spec(spec)
    except ValueError as e:
        return str(e), None
    if "enum" in parsed and any(p in TYPES for p in parsed["enum"]):
        return None, (f"{spec!r} mixes types and words: it is read as an enumeration of the strings "
                      f"{', '.join(parsed['enum'])}")
    return None, None


def json_type(v):
    if v is None:
        return "null"
    if isinstance(v, bool):
        return "boolean"
    if isinstance(v, (int, float)):
        return "number"
    if isinstance(v, str):
        return "string"
    if isinstance(v, (dict, list)):
        return "table"
    return type(v).__name__


def args_text(specs):
    return ", ".join(f"{n} ({s['text']})" for n, s in sorted(specs.items())) or "no arguments"


def args_problem(cap_id, specs, args):
    """what a call brought, checked against the capability's parsed specs ({name: parse_spec(...)}) the way WuxianKit
    checks them -> (a copy of the declared ones that came, None), or (None, why not): a missing one, a wrong type, a
    string not among the choices, one that is not declared. null counts as left out"""
    if args is None:
        args = {}
    if not isinstance(args, dict):
        return None, f"{cap_id}: args is a JSON object"
    out = {}
    for name, spec in specs.items():
        v = args.get(name)
        if v is None:
            if not spec["optional"]:
                return None, f"{cap_id}: {name} is missing ({spec['text']})"
            continue
        got = json_type(v)
        if "types" in spec:
            if "any" not in spec["types"] and got not in spec["types"]:
                return None, f"{cap_id}: {name} is a {' or '.join(spec['types'])}, not a {got}"
        elif not isinstance(v, str) or v not in spec["enum"]:
            return None, (f"{cap_id}: {name} is one of {'|'.join(spec['enum'])}, not "
                          f"{json.dumps(v, ensure_ascii=False, default=str)}")
        out[name] = v
    for name, v in args.items():
        if name not in specs and v is not None:
            return None, f"{cap_id}: no argument {name} (it takes {args_text(specs)})"
    return out, None


def timeout_problem(timeout):
    """why `timeout` is not the seconds a capability may take (None: it is)"""
    if not finite(timeout) or not 0 < timeout <= TIMEOUT_MOST:
        return f"timeout is seconds, more than 0 and at most {TIMEOUT_MOST}"
    return None


DEFAULTS = {"boolean": lambda o: False, "text": lambda o: "", "number": lambda o: o.get("min", 0),
            "choice": lambda o: o["choices"][0]["value"] if o.get("choices") else None}


def value_problem(opt, value):
    """why value is not one the option takes (None: it is); opt = {kind, min?, max?, choices?: [{value}]}"""
    kind = opt["kind"]
    if kind == "boolean":
        return None if isinstance(value, bool) else "true or false"
    if kind == "text":
        if not isinstance(value, str):
            return "a text"
        most = rules()["option.text.bytes"]
        return None if len(value.encode("utf-8", "replace")) <= most else f"at most {most} bytes"
    if kind == "number":
        if not finite(value):
            return "a number"
        if "min" in opt and value < opt["min"] or "max" in opt and value > opt["max"]:
            return f"a number from {opt.get('min', '-inf')} to {opt.get('max', 'inf')}"
        return None
    values = [c["value"] for c in opt.get("choices") or []]
    return None if value in values and not isinstance(value, bool) else "one of " + ", ".join(map(repr, values))


# --- hearing: a hear entry "<source>:<what>" and its when, as the reactions (local/reactions.py) and an extension's
# hears (the SDK's @ext.on) write them, and whether they hear an item

HEAR_SOURCE = re.compile(r"^[a-z][a-z0-9_]{0,23}\Z")                   # game, route, chat, bus, an extension's id
HEAR_WHAT = re.compile(r"^(\*|[a-z0-9_]+(\.[a-z0-9_]+)*(\.\*)?)\Z")     # a topic, a kind, a channel, <prefix>.* or *
WHEN_PATH = re.compile(r"^[A-Za-z0-9_]+(\.[A-Za-z0-9_]+){0,7}\Z")
WHEN_MOST = 8                          # conditions of one when
WHEN_VALUES = 16                       # values of one condition's list
HEARS_MOST = 16                        # the hears of one extension's description
HEAR_HINT = ("one entry <source>:<what>: game:combat (a topic), game:combat.start (a kind), game:* (all), route:step, "
             "chat:guild, bus:mail.arrived, bus:mail.* (a prefix) or a source of an extension on this computer such as "
             "voice:said (what: lowercase letters, digits, _ and dots, or *); the state tree by a path, "
             "state:ui.window.MailFrame (its segments as the tree writes them, capitals too)")
# the state tree's source (the lab module state's, a preview): heard by a path prefix, state:ui.window.MailFrame: that
# path and all under it. A path is segments of letters, digits and _ joined by dots, their case as the tree writes it
# (a frame's name: MailFrame), at most STATE_SEGMENTS of them and STATE_PATH_BYTES bytes. A trailing .* says the same
# and is left off; there is no state:* (the whole tree is heard by its branches: state:ui, state:sm)
STATE_SOURCE = "state"
STATE_SEGMENTS = 8
STATE_PATH_BYTES = 120
STATE_PATH = re.compile(r"^[A-Za-z0-9_]+(\.[A-Za-z0-9_]+){0,%d}\Z" % (STATE_SEGMENTS - 1))
STATE_HINT = ("the state source is heard by a path of the state tree, which hears that path and all under it: "
              f"segments of letters, digits and _ joined by dots, written as the tree writes them (capitals too), at "
              f"most {STATE_SEGMENTS} segments and {STATE_PATH_BYTES} bytes, such as state:ui.window.MailFrame or "
              f"state:sm.mail.collect (a trailing .* means the same; not *: hear a branch, state:ui)")
WHEN_HINT = ("when is an object of conditions on the item heard, each a dotted path into it and the value it must "
             "have, or a list of values (any of them): {\"data.unit.classification\": [\"elite\", \"rareelite\"], "
             "\"kind\": \"combat.start\"}; all must hold")


def state_prefix(what):
    """the path a state: entry hears by, as kept (a trailing .* left off: the path hears all under it anyway), or
    None when what is no path of the state tree"""
    if not isinstance(what, str):
        return None
    path = what[:-2] if what.endswith(".*") else what
    return path if STATE_PATH.match(path) and len(path) <= STATE_PATH_BYTES else None


def state_under(prefix, path):
    """whether a path of the state tree is `prefix` or lies under it: by whole segments, their case as written
    (ui.window hears ui.window.MailFrame, not ui.windows nor ui.Window)"""
    return isinstance(path, str) and (path == prefix or path.startswith(prefix + "."))


def state_paths(item):
    """the paths an item of the state source may say its record's path in: its path, its data's path, its topic,
    and its kind (with or without the source's prefix)"""
    data = item.get("data")
    names = [item.get("path"), data.get("path") if isinstance(data, dict) else None, item.get("topic"), item.get("kind")]
    names = [n for n in names if isinstance(n, str) and n]
    return names + [n[len(STATE_SOURCE) + 1:] for n in names if n.startswith(STATE_SOURCE + ".")]


def hear_split(entry):
    """a hear entry's (source, what), or None. Of the state source what is a path of the state tree as kept
    (state_prefix: capitals as written, a trailing .* left off); of any other, lowercase names joined by dots, with
    .* after a prefix, or *"""
    if not isinstance(entry, str) or ":" not in entry:
        return None
    source, what = entry.split(":", 1)
    if source == STATE_SOURCE:
        path = state_prefix(what)
        return (source, path) if path else None
    return (source, what) if HEAR_SOURCE.match(source) and what and HEAR_WHAT.match(what) else None


BUS_OWN = ("kit", "app")               # the bus topics no app hears: WuxianKit's own (kit.*), the apps' wakes (app.*)


def hear_problem(entry):
    """why WuxianKit would refuse a hear entry whatever runs in the game, or None: its shape (hear_split), and the
    bus's own rules (WuxianKit's Builtins.lua): a topic or a prefix that starts with a letter, never * nor kit.* or
    app.*. What a source of the game takes besides (game's topics and kinds, chat's channels) only the game knows"""
    parts = hear_split(entry)
    if not parts:
        if isinstance(entry, str) and entry.startswith(STATE_SOURCE + ":"):
            return f"{entry[:80]!r} is no path of the state tree: {STATE_HINT}"
        return f"{entry!r} is no hear entry"
    source, what = parts
    if source == "bus" and (what == "*" or not re.match(r"[a-z]", what)):
        return f"{entry}: the bus is heard by a topic such as mail.arrived or a prefix such as mail.* (not *)"
    if source == "bus" and what.split(".", 1)[0] in BUS_OWN:
        return f"{entry}: an app cannot hear the bus's kit.* or app.* topics (WuxianKit's own and the apps' wakes)"
    return None


def hear_matches(what, source, item):
    """whether hear entry <source>:<what> hears item: * hears all of the source; else what is the item's topic, kind,
    kind without the source's prefix (route.step: step; voice.said: said) or chat channel; <prefix>.* hears what starts
    with <prefix>. Of the state source what is a path: it hears an item whose record is of that path or of one under
    it (state_under: whole segments, case as written; state_paths: where the item says the path)."""
    if not isinstance(item, dict) or item.get("source") != source:
        return False
    if source == STATE_SOURCE:
        prefix = state_prefix(what)
        return prefix is not None and any(state_under(prefix, p) for p in state_paths(item))
    if what == "*":
        return True
    names = set()
    for key in ("topic", "kind", "channel"):
        value = item.get(key)
        if isinstance(value, str) and value:
            names.add(value)
            if value.startswith(source + "."):
                names.add(value[len(source) + 1:])
    if what.endswith(".*"):
        prefix = what[:-1]                     # "demo." of "demo.*"
        return any(n.startswith(prefix) for n in names)
    return what in names


MISSING = object()


def pick(item, path):
    """the value at a dotted path of item (a digit steps into a list, 1 the first), or MISSING"""
    value = item
    for part in path.split("."):
        if isinstance(value, dict) and part in value:
            value = value[part]
        elif isinstance(value, list) and part.isdigit() and 1 <= int(part) <= len(value):
            value = value[int(part) - 1]
        else:
            return MISSING
    return value


def same(a, b):
    """equal as JSON values are (true is no 1)"""
    if isinstance(a, bool) or isinstance(b, bool):
        return isinstance(a, bool) and isinstance(b, bool) and a == b
    return a == b


def holds(when, item):
    """whether every condition of when holds for item"""
    for path, want in (when or {}).items():
        value = pick(item, path)
        if value is MISSING:
            return False
        if isinstance(want, list):
            if not any(same(value, w) for w in want):
                return False
        elif not same(value, want):
            return False
    return True


def scalar(value):
    return value is None or isinstance(value, (str, bool, int, float))


def when_problem(when):
    """(when as kept, None) or (None, why it is wrong): when is None or an object of WHEN_MOST conditions at most, a
    dotted path each and a value (text, number, true / false, null) or a list of 1 to WHEN_VALUES of them. An empty
    one is kept as None"""
    if when is None:
        return None, None
    if not isinstance(when, dict):
        return None, WHEN_HINT
    if len(when) > WHEN_MOST:
        return None, f"when has at most {WHEN_MOST} conditions"
    out = {}
    for path, want in when.items():
        if not isinstance(path, str) or not WHEN_PATH.match(path):
            return None, (f"{path!r} is no path: {WHEN_HINT}. A path is names (and list positions from 1) joined by "
                          f"dots, starting from the item: data.<field>, kind, topic, source")
        if isinstance(want, list):
            if not want or len(want) > WHEN_VALUES or not all(scalar(w) for w in want):
                return None, (f"when.{path}: a list is 1 to {WHEN_VALUES} values (text, numbers, true / false or "
                              f"null), any of which holds")
            out[path] = list(want)
        elif scalar(want):
            out[path] = want
        else:
            return None, (f"when.{path} is a value (text, a number, true / false or null) or a list of them, not an "
                          f"object: name the field inside with a longer path")
    return out or None, None


def check_hears(raw, out, where="initialize: hears"):
    """an extension's hears as the workshop keeps them, [{entry, when?}] (each entry and when once, in their order),
    or None when it gives none; a bad one is an error in out"""
    if raw is None:
        return None
    if not isinstance(raw, list):
        out.append(problem("error", where, "hears is a list of what the extension hears while it runs",
                           '[{"entry": "bus:mail.arrived"}, {"entry": "game:combat.start", "when": {...}}] (the '
                           "SDK's @ext.on writes it)"))
        return None
    hears, seen = [], set()
    for i, h in enumerate(raw):
        at = f"{where}[{i}]"
        if not isinstance(h, dict):
            out.append(problem("error", at, "a hear is a JSON object {entry, when?}", '{"entry": "bus:mail.arrived"}'))
            continue
        extra = sorted(str(k) for k in h if k not in ("entry", "when"))
        if extra:
            out.append(problem("error", at, f"a hear has no {', '.join(extra)}", "its fields are entry and when"))
            continue
        why = hear_problem(h.get("entry"))
        if why:
            out.append(problem("error", at, f"entry {why}", HEAR_HINT))
            continue
        parts = hear_split(h.get("entry"))
        when, why = when_problem(h.get("when"))
        if why:
            out.append(problem("error", at, why, 'such as {"data.unit.classification": ["elite", "rareelite"]}'))
            continue
        entry = f"{parts[0]}:{parts[1]}"
        key = json.dumps([entry, when], sort_keys=True)
        if key in seen:
            continue
        seen.add(key)
        hears.append(dict(entry=entry, **({"when": when} if when else {})))
    if len(hears) > HEARS_MOST:
        out.append(problem("error", where, f"at most {HEARS_MOST} hears (it gave {len(hears)})",
                           "hear a wider entry (bus:mail.* rather than each topic) and tell them apart in the "
                           "function"))
        return None
    return hears or None


# --- the description: initialize's answer. Every finding is a problem {level: "error" | "warning", where, message, hint}

PROTOCOL = 2                           # the protocol version a description is written in
LATER_KINDS = ("say", "do")            # proposals: a later step


def problem(level, where, message, hint=""):
    return dict(level=level, where=where, message=message, hint=hint)


def errors_in(problems):
    return [p for p in problems if p["level"] == "error"]


def check_description(eid, answer):
    """(description or None, problems) of an extension's answer to initialize: {capabilities: [{id, name, kind,
    title, doc, args, timeout}], sources: [{name, title, doc}], options: [opt], apps: [the ids of the apps its
    program drives], hears?: [{entry, when?}] (what it hears while it runs: check_hears; only when it gives some)}"""
    out = []
    where = "initialize"
    if not isinstance(answer, dict):
        return None, [problem("error", where, "initialize must answer a JSON object",
                              "{protocol: 2, capabilities: [...], sources: [...], options: [...], apps: [...]}")]
    if answer.get("protocol") != PROTOCOL or isinstance(answer.get("protocol"), bool):
        out.append(problem("error", f"{where}: protocol",
                           f"protocol {answer.get('protocol')!r}: this 无限工坊 speaks {PROTOCOL}",
                           f"answer protocol {PROTOCOL} (the Python library that comes with this 无限工坊 does)"))
    caps, names = [], set()
    raw_caps = answer.get("capabilities", [])
    if not isinstance(raw_caps, list):
        out.append(problem("error", f"{where}: capabilities", "capabilities is a list", "[{name, kind, title, doc, args}]"))
        raw_caps = []
    for i, c in enumerate(raw_caps):
        cap = check_capability(eid, c, i, names, out)
        if cap is not None:
            caps.append(cap)
            names.add(cap["name"])
    sources, snames = [], set()
    raw_sources = answer.get("sources", [])
    if not isinstance(raw_sources, list):
        out.append(problem("error", f"{where}: sources", "sources is a list", "[{name, title, doc}]"))
        raw_sources = []
    for i, s in enumerate(raw_sources):
        src = check_source(eid, s, i, snames, out)
        if src is not None:
            sources.append(src)
            snames.add(src["name"])
    options, onames = [], set()
    raw_opts = answer.get("options", [])
    if not isinstance(raw_opts, list):
        out.append(problem("error", f"{where}: options", "options is a list", "[{name, kind, title, default}]"))
        raw_opts = []
    if len(raw_opts) > rules()["option.max"]:
        out.append(problem("error", f"{where}: options", f"at most {rules()['option.max']} options (it gave "
                                                          f"{len(raw_opts)}): WuxianKit's window keeps no more",
                           "fold some into one choice, or keep them in a file of the extension"))
    for i, o in enumerate(raw_opts):
        opt = check_option(o, i, onames, out)
        if opt is not None:
            options.append(opt)
            onames.add(opt["name"])
    apps = []
    raw_apps = answer.get("apps", [])
    if not isinstance(raw_apps, list):
        out.append(problem("error", f"{where}: apps", "apps is a list of app ids",
                           '["cocreate"]: the apps of the manifest with "driver": "local", which this program drives'))
        raw_apps = []
    for a in raw_apps:
        why = rules().app_id_problem(a)
        if why:
            out.append(problem("error", f"{where}: apps", why, APP_ID_HINT))
        elif a in apps:
            out.append(problem("error", f"{where}: apps", f"the app {a} is named twice", "once each"))
        else:
            apps.append(a)
    desc = dict(capabilities=caps, sources=sources, options=options, apps=apps)
    hears = check_hears(answer.get("hears"), out, f"{where}: hears")
    if hears:
        desc["hears"] = hears
    return (None if errors_in(out) else desc), out


def check_capability(eid, c, i, names, out):
    at = f"capability {i + 1}"
    if not isinstance(c, dict):
        out.append(problem("error", at, "a capability is a JSON object", "{name, kind, title, doc, args}"))
        return None
    name = c.get("name")
    why = cap_name_problem(name, eid)
    if why:
        out.append(problem("error", at, why, CAP_NAME_HINT + f"; its tool wk_{eid}_<name> has at most {TOOL_NAME_MAX} "
                                                              "characters"))
        return None
    at = f"capability {eid}.{name}"
    if name in names:
        out.append(problem("error", at, "declared twice", "one entry per capability"))
        return None
    same = sorted(n for n in names if tool_name(eid, n) == tool_name(eid, name))
    if same:
        out.append(problem("error", at, f"its tool {tool_name(eid, name)} is also {eid}.{same[0]}'s",
                           "a tool's name has _ for the dots, so a.b and a_b are one tool: rename one of them"))
        return None
    kind = c.get("kind")
    if kind in LATER_KINDS:
        out.append(problem("error", at, f"kind {kind} (bad_capability): say and do are proposals the player confirms, "
                                        "not available to local extensions yet",
                           "see: reads; keep: stores on this computer; point: shows or tells the player something"))
        return None
    if kind not in KINDS:
        out.append(problem("error", at, f"kind {kind!r} (bad_capability)",
                           "see (reads, changes nothing), keep (stores on this computer) or point (shows or tells the "
                           "player something)"))
        return None
    title = text_of(c.get("title") if c.get("title") is not None else name, TITLE_MAX)
    if title is None:
        out.append(problem("error", at, "its title is some text of at most 48 bytes", "\"说一句\""))
        return None
    doc = c.get("doc") if isinstance(c.get("doc"), str) else ""
    if not doc.strip():
        out.append(problem("warning", at, "it has no doc",
                           "the agent picks tools by their docs: say what it does, what it answers, when to use it"))
    args = c.get("args") or {}
    if not isinstance(args, dict):
        out.append(problem("error", f"{at}: args", "args is an object, name -> spec", '{"text": "string", "n": "number?"}'))
        return None
    for aname, spec in args.items():
        if not ARG_NAME.match(aname):
            out.append(problem("error", f"{at}: args.{aname}", "not an argument name", ARG_NAME_HINT))
            return None
        bad, warn = arg_problem(spec)
        if bad:
            out.append(problem("error", f"{at}: args.{aname}", bad, SPEC_HINT))
            return None
        if warn:
            out.append(problem("warning", f"{at}: args.{aname}", warn, "write either types or words"))
    timeout = c.get("timeout", TIMEOUT_DEFAULT)
    if timeout is None:
        timeout = TIMEOUT_DEFAULT
    why = timeout_problem(timeout)
    if why:
        out.append(problem("error", f"{at}: timeout", why,
                           "answer within 30 s; split long work into a capability that starts it and a source that "
                           "tells when it is done"))
        return None
    return dict(id=f"{eid}.{name}", name=name, kind=kind, title=title, doc=doc.strip(), args=dict(args),
                timeout=timeout)


def check_source(eid, s, i, names, out):
    at = f"source {i + 1}"
    if not isinstance(s, dict) or not isinstance(s.get("name"), str) or not SOURCE_NAME.match(s["name"]):
        out.append(problem("error", at, f"{(s or {}).get('name') if isinstance(s, dict) else s!r} is no source name",
                           SOURCE_NAME_HINT))
        return None
    at = f"source {eid}:{s['name']}"
    if s["name"] in names:
        out.append(problem("error", at, "declared twice", "one entry per source"))
        return None
    title = text_of(s.get("title") if s.get("title") is not None else s["name"], TITLE_MAX)
    if title is None:
        out.append(problem("error", at, "its title is some text of at most 48 bytes", "\"说完一句\""))
        return None
    doc = s.get("doc") if isinstance(s.get("doc"), str) else ""
    if not doc.strip():
        out.append(problem("warning", at, "it has no doc", "say what an item of it means and what its data holds"))
    return dict(name=s["name"], title=title, doc=doc.strip())


def check_option(o, i, names, out):
    at = f"option {i + 1}"
    if not isinstance(o, dict) or not rules().option_name(o.get("name")):
        out.append(problem("error", at, "an option needs a name", OPTION_NAME_HINT))
        return None
    name = o["name"]
    at = f"option {name}"
    if name in names:
        out.append(problem("error", at, "declared twice", "one entry per option"))
        return None
    kind = o.get("kind", "boolean")
    if kind not in OPTION_KINDS:
        out.append(problem("error", at, f"kind {kind!r}", "boolean, text, number or choice"))
        return None
    most = rules()["option.title.bytes"]
    title = text_of(o.get("title") if o.get("title") is not None else name, most)
    if title is None:
        out.append(problem("error", at, f"its title is some text of at most {most} bytes", "\"音量\""))
        return None
    opt = dict(name=name, kind=kind, title=title)
    if isinstance(o.get("hint"), str) and o["hint"].strip():
        opt["hint"] = o["hint"].strip()
    if kind == "number":
        for k in ("min", "max", "step"):
            if o.get(k) is not None:
                if not finite(o[k]):
                    out.append(problem("error", f"{at}: {k}", f"{k} is a number", "such as 0, 100, 1"))
                    return None
                opt[k] = o[k]
        if "step" in opt and opt["step"] <= 0 and rules()["option.step.positive"]:
            out.append(problem("error", f"{at}: step", "step is a number more than 0", "such as 1, or 0.5"))
            return None
        if "min" in opt and "max" in opt and opt["min"] > opt["max"]:
            out.append(problem("error", at, "min is more than max", "swap them"))
            return None
        if isinstance(o.get("unit"), str) and o["unit"].strip():
            opt["unit"] = o["unit"].strip()
    if kind == "choice":
        choices = o.get("choices")
        if not isinstance(choices, list) or not choices:
            out.append(problem("error", f"{at}: choices", "a choice option lists its choices",
                               '[{"value": "fast", "label": "快"}, {"value": "slow", "label": "慢"}]'))
            return None
        kept = []
        for ch in choices:
            if not isinstance(ch, dict) or not (isinstance(ch.get("value"), str) or finite(ch.get("value"))):
                out.append(problem("error", f"{at}: choices", "each choice is {value, label}", "value a text or a number"))
                return None
            kept.append(dict(value=ch["value"], label=text_of(ch.get("label"), rules()["option.label.bytes"])
                             or str(ch["value"])))
        if len(kept) > rules()["option.choices.max"]:
            out.append(problem("error", f"{at}: choices", f"at most {rules()['option.choices.max']} choices (it gave "
                                                          f"{len(kept)}): WuxianKit's window shows no more",
                               "a number option, or fewer choices"))
            return None
        opt["choices"] = kept
    default = o.get("default", DEFAULTS[kind](opt))
    why = value_problem(opt, default)
    if why:
        out.append(problem("error", f"{at}: default", why, "the default must be a value the option takes"))
        return None
    opt["default"] = default
    return opt


# --- a report: what an extension's program tells the game of a piece of its work (its notification report)

REPORT_STATES = ("run", "done", "failed", "retry")
REPORT_FIELDS = ("app", "key", "state", "step", "text", "done", "total", "retry", "data")
REPORT_KEY_MAX, REPORT_TEXT_MAX = LIMITS["report.key.bytes"], LIMITS["report.text.bytes"]   # (defaults: rules())
REPORT_DATA_MAX = LIMITS["report.data.bytes"]   # bytes of data as WoWBridge writes it (default: rules())
CONTROL_CHARS = re.compile(r"[\x00-\x1f\x7f]")
WIRE_ESCAPED = re.compile(r'[\x00-\x1f"\\]')     # what WoWBridge's JSON writes as \u00XX: six bytes each


def wire_size(v):
    """the bytes of v as WoWBridge's Json.lua writes it, which is how WuxianKit measures a report's data
    (report.data.bytes): compact, a quote, a backslash and a control character six bytes each, a whole number as its
    digits (up to 2^53), another as %.14g, one that is not finite as null. (WuxianKit cuts a text of a report's data to
    500 bytes and drops what is deeper than 6 levels before it measures; this does not: it may refuse what WuxianKit
    would cut, never take what it refuses.) TypeError for what is no JSON value"""
    if v is None:
        return 4
    if isinstance(v, bool):
        return 4 if v else 5
    if isinstance(v, (int, float)):
        if not finite(v):
            return 4
        if v == int(v) and abs(v) <= 2 ** 53:
            return len("%.0f" % v)
        return len("%.14g" % v)
    if isinstance(v, str):
        return len(v.encode("utf-8")) + 2 + 5 * len(WIRE_ESCAPED.findall(v))
    if isinstance(v, (list, tuple)):
        return max(2, 1 + sum(wire_size(x) + 1 for x in v))
    if isinstance(v, dict):
        return 2 if not v else 1 + sum(wire_size(str(k)) + wire_size(x) + 2 for k, x in v.items())
    raise TypeError(f"no JSON value: {type(v).__name__}")


def check_report(report):
    """(the report as it is passed on, None), or (None, why it is none): {app, key, state, step?, text?, done?,
    total?, retry?, data?}. app: an app id; key: the name of the piece of work, a text of at most report.key.bytes
    without control characters; state: one of REPORT_STATES; step: the app's own name of the step (report.step); text:
    one line of plain text of at most report.text.bytes (its spaces run together; an empty one counts as not given);
    done, total: numbers, not negative (report.count.nonneg); retry: a Unix time; data: an object of at most
    REPORT_DATA_MAX bytes as WoWBridge writes it (wire_size). What is None counts as not given and is left out. The
    limits are rules()'s"""
    r = rules()
    if not isinstance(report, dict):
        return None, "a report is a JSON object {app, key, state, ...}"
    extra = sorted(str(k) for k in report if k not in REPORT_FIELDS)
    if extra:
        return None, f"a report has no {', '.join(extra)}; its fields are {', '.join(REPORT_FIELDS)}"
    app, key, state = report.get("app"), report.get("key"), report.get("state")
    if not r.app_id(app):
        return None, f"app {app!r} is not an app id"
    try:
        size = len(key.encode("utf-8")) if isinstance(key, str) else 0
    except UnicodeEncodeError:
        size = 0
    if not size or size > r["report.key.bytes"] or CONTROL_CHARS.search(key) or key != key.strip():
        return None, (f"key {key!r}: the name of the piece of work, a text of 1 to {r['report.key.bytes']} bytes "
                      f"without control characters or spaces around it")
    if not isinstance(state, str) or state not in r["report.states"]:
        return None, f"state {state!r}: one of {', '.join(r['report.states'])}"
    out = dict(app=app, key=key, state=state)
    step = report.get("step")
    if step is not None:
        if not r.report_step(step):
            return None, (f"step {step!r}: lowercase letters, digits and _, at most {r['report.step.bytes']} "
                          f"characters")
        out["step"] = step
    text = report.get("text")
    if text is not None:
        if not isinstance(text, str):
            return None, "text: one line of plain text"
        if text.strip():
            line = text_of(text, r["report.text.bytes"])
            if line is None or CONTROL_CHARS.search(line):
                return None, (f"text: one line of plain text of at most {r['report.text.bytes']} bytes, no control "
                              f"characters")
            out["text"] = line
    for name in ("done", "total", "retry"):
        v = report.get(name)
        if v is not None:
            if not finite(v):
                return None, f"{name} {v!r}: a number"
            if name != "retry" and v < 0 and r["report.count.nonneg"]:
                return None, f"{name} {v!r}: a number, not negative"
            out[name] = v
    data = report.get("data")
    if data is not None:
        try:
            json.dumps(data, allow_nan=False)      # (JSON, every number finite: else ValueError)
            size = wire_size(data) if isinstance(data, dict) else None
        except (TypeError, ValueError, RecursionError):
            size = None
        if size is None or size > r["report.data.bytes"]:
            return None, f"data: a JSON object of at most {r['report.data.bytes']} bytes"
        out["data"] = data
    return out, None


# --- the lab (preview): WuxianKit's preview modules (state, sm), off until the player switches them on in the game
# (/wk, its settings; neither the workshop nor an agent can). An extension says which it uses and the lowest version
# of each: "lab": {"state": 1, "sm": 1} in a local extension's manifest, ## X-Wuxian-Lab: state 1, sm 1 in a game
# addon's .toc. A module's capabilities are lab.<module>.<name> while it is a preview (kit.<module>.* once it
# graduates), and the hear source state:<path prefix> is the module state's

LAB_ID = re.compile(r"^[a-z][a-z0-9_]*\Z")       # a module's id
LAB_ID_MAX = 24                                  # characters
LAB_MOST = 16                                    # modules one extension declares at most
LAB_VERSION_MOST = 999999
LAB_FIELD = "X-Wuxian-Lab"                       # the .toc's field
LAB_PREFIX = "lab"                               # lab.<module>.<name>: a module's capability
LAB_HEARS = {"state": "state"}                   # a hear source that is a module's -> the module
LAB_LIST = "kit.lab.list"                        # WuxianKit's read of its modules
LAB_ROWS_MOST = 64                               # modules of kit.lab.list kept at most
LAB_SPACE = " \t\n\v\f\r"                        # what parts the words of a .toc item: ASCII, as Lua's %s
LAB_HINT = ('{"state": 1, "sm": 1}: module id -> the lowest version of it the extension works with, a whole number '
            'from 1; an id is lowercase letters, digits and _, a letter first (a preview: the player switches the '
            'modules on in the game, /wk, its settings)')


def lab_version(v):
    """whether v is a module's version: a whole number from 1"""
    return isinstance(v, int) and not isinstance(v, bool) and 1 <= v <= LAB_VERSION_MOST


def check_lab(raw, out, where="lab"):
    """a manifest's lab as kept: {module id: lowest version}, by id; {} when it gives none. A bad one is an error in
    out, and left out"""
    if raw is None:
        return {}
    if not isinstance(raw, dict):
        out.append(problem("error", where, "lab is the lab modules the extension uses, an object", LAB_HINT))
        return {}
    if len(raw) > LAB_MOST:
        out.append(problem("error", where, f"at most {LAB_MOST} lab modules (it gave {len(raw)})",
                           "name only the modules it uses"))
        return {}
    kept = {}
    for name in sorted(raw, key=str):
        version = raw[name]
        if not isinstance(name, str) or not LAB_ID.match(name) or len(name) > LAB_ID_MAX:
            out.append(problem("error", f"{where}.{name}", f"{name!r} is no lab module's id", LAB_HINT))
        elif not lab_version(version):
            out.append(problem("error", f"{where}.{name}", f"{version!r} is no version of a lab module",
                               f"a whole number from 1, not in quotes: \"{name}\": 1"))
        else:
            kept[name] = version
    return kept


def parse_lab(text):
    """a .toc's X-Wuxian-Lab ("state 1, sm 1") -> {module id: lowest version}; the items that do not parse are left
    out, a module given twice keeps the higher version"""
    out = {}
    for item in str(text or "").split(","):
        words = [w for w in re.split(f"[{LAB_SPACE}]+", item.strip(LAB_SPACE)) if w]
        if len(words) != 2 or not LAB_ID.match(words[0]) or len(words[0]) > LAB_ID_MAX \
                or not re.match(r"^[0-9]{1,6}\Z", words[1]) or int(words[1]) < 1:
            continue
        out[words[0]] = max(out.get(words[0], 0), int(words[1]))
    return out


def lab_module(cap):
    """the lab module a capability id is of (lab.state.get: state), or None"""
    parts = cap.split(".") if isinstance(cap, str) else []
    return parts[1] if len(parts) >= 3 and parts[0] == LAB_PREFIX and LAB_ID.match(parts[1]) else None


def lab_hear_module(entry):
    """the lab module a hear entry's source is of (state:ui.auction: state), or None"""
    if not isinstance(entry, str) or ":" not in entry:
        return None
    return LAB_HEARS.get(entry.split(":", 1)[0])


def lab_text(value, most):
    """(lab_modules) a text of the game's as kept: one line, cut to `most` characters; "" when it is no text"""
    return " ".join(value.split())[:most] if isinstance(value, str) else ""


def lab_modules(answer):
    """kit.lab.list's answer as kept: [{id, version, status, title, why, users, decide_by, on, pending_off, needs}], a
    row for each module with an id (version: a whole number from 1, else None; on and pending_off: true or false;
    users and needs: lists of texts; the rest texts, "" when not given), at most LAB_ROWS_MOST. None when the answer
    is no list (an empty Lua table comes as {}: none)"""
    if answer == {}:
        answer = []
    if not isinstance(answer, list):
        return None
    out, seen = [], set()
    for row in answer:
        mid = row.get("id") if isinstance(row, dict) else None
        if not isinstance(mid, str) or not LAB_ID.match(mid) or len(mid) > LAB_ID_MAX or mid in seen:
            continue
        seen.add(mid)
        version = row.get("version")
        if isinstance(version, float) and version == int(version):
            version = int(version)
        words = {k: [lab_text(x, 64) for x in row.get(k) if isinstance(x, str) and x.strip()][:LAB_MOST]
                 if isinstance(row.get(k), list) else [] for k in ("users", "needs")}
        out.append(dict(id=mid, version=version if lab_version(version) else None,
                        status=lab_text(row.get("status"), 24), title=lab_text(row.get("title"), 60),
                        why=lab_text(row.get("why"), 240), users=words["users"],
                        decide_by=lab_text(row.get("decide_by"), 24), on=row.get("on") is True,
                        pending_off=row.get("pending_off") is True, needs=words["needs"]))
        if len(out) >= LAB_ROWS_MOST:
            break
    return out


def lab_unmet(declared, modules):
    """what of the lab modules an extension declares ({id: lowest version}) the game does not give now: [{id, needs,
    has, why}], by id; why "absent" (its WuxianKit has no such module), "off" (the player has not switched it on) or
    "old" (it is on, in a version below needs); has: the module's version there, None when it has none. modules:
    lab_modules()'s rows; None (not known: the game was not asked, or its WuxianKit has no lab): nothing is unmet"""
    if modules is None:
        return []
    rows = {r["id"]: r for r in modules if isinstance(r, dict) and isinstance(r.get("id"), str)}
    out = []
    for mid in sorted(declared or {}):
        needs, row = declared[mid], rows.get(mid)
        has = row.get("version") if row else None
        why = "absent" if row is None else "off" if not row.get("on") else \
            "old" if lab_version(has) and has < needs else None
        if why:
            out.append(dict(id=mid, needs=needs, has=has, why=why))
    return out


def lab_unmet_text(u):
    """one of lab_unmet's rows in words, "needs the lab module ..." (English: agents read it)"""
    name = f"needs the lab module {u['id']} {u['needs']}"
    if u.get("why") == "absent":
        return f"{name}, which the game's WuxianKit does not have"
    if u.get("why") == "old":
        return f"{name}; the game's WuxianKit has version {u.get('has')} of it"
    return f"{name}, which is off: only the player switches a lab module on, in the game (/wk, the page 实验室)"
# ---- shared: end -----------------------------------------------------------------------------------------------------


class ExtensionError(Exception):
    """raise ExtensionError("why") in a capability: the call fails with code 1 (failed) and the message, which the agent
    reads, so say what went wrong and what to do. ExtensionError(message, BAD_ARGS) says the arguments were wrong.
    ext.call raises it when the capability it called failed: code is that error's code (-32602 bad arguments, -32601
    no such capability, 1 failed, 2 busy, 3 cancelled), reason the workshop's word for it (error.data.reason: timeout,
    down, starting, failed, bad_args, no_capability, busy, paused, cancelled, not_allowed, needs_approval, loop), cap
    the capability's id"""

    def __init__(self, message: str, code: int = FAILED, cap: Optional[str] = None, reason: Optional[str] = None):
        super().__init__(message)
        self.message, self.code, self.cap = str(message), code, cap
        self.reason = reason or REASONS.get(code, "failed")

    def __repr__(self):
        return f"ExtensionError({self.message!r}, {self.code!r}, {self.cap!r}, {self.reason!r})"


def check_args(cap_id: str, specs: dict, args) -> dict:
    """what a call brought, checked against the capability's parsed specs ({name: parse_spec(...)}) the way WuxianKit
    checks them: a copy of the declared ones that came (null counts as left out). ExtensionError code -32602 for a
    missing one, a wrong type, a string not among the choices, or one that is not declared"""
    out, why = args_problem(cap_id, specs, args)
    if why:
        raise ExtensionError(why, BAD_ARGS)
    return out


def hears_in(workshop) -> Optional[bool]:
    """whether a 无限工坊 of that version (initialize's workshop, "0.10.4") hears for an extension's process (@ext.on):
    True or False, None when the version does not read (ExtensionTest's "test", none given)"""
    m = re.match(r"(\d{1,6})\.(\d{1,6})\.(\d{1,6})", workshop) if isinstance(workshop, str) else None
    return None if m is None else tuple(int(n) for n in m.groups()) >= HEARS_WORKSHOP


def driven_problem(manifest: dict, apps: list, eid: Optional[str] = None) -> Optional[dict]:
    """the error of an extension whose program and manifest do not agree on the apps it drives (the manifest's apps
    with driver "local" against `apps`, the ids initialize answers; neither may have one the other lacks), or None.
    无限工坊 does not start such an extension. The same check and words as the workshop's local/manifest.py
    driven_problem (tests/sdk/test_validate_sync.py holds the two together)"""
    want = [a["app"] for a in (manifest or {}).get("apps") or [] if isinstance(a, dict) and a.get("driver") == "local"]
    have = list(apps or [])
    silent = [a for a in want if a not in have]
    unknown = [a for a in have if a not in want]
    if not silent and not unknown:
        return None
    eid, parts, hints = (manifest or {}).get("id") or eid, [], []
    if silent:
        parts.append(f"its manifest gives it the app {', '.join(silent)} to drive (driver \"local\"), which its "
                     f"program does not name (initialize's apps: {', '.join(have) or 'none'})")
        hints.append(f"@ext.app(\"{silent[0]}\") on the function that gets its wakes")
    if unknown:
        parts.append(f"its program drives the app {', '.join(unknown)}, which its manifest does not declare with "
                     f"driver \"local\" (it has: {', '.join(want) or 'none'})")
        hints.append(f'{{"app": "{unknown[0]}", "driver": "local", ...}} in the manifest\'s apps')
    return problem("error", "initialize: apps", f"{eid}: " + "; ".join(parts), "; or ".join(hints))


def _first_paragraph(doc: Optional[str]) -> str:
    return " ".join((inspect.cleandoc(doc or "").split("\n\n") or [""])[0].split())


def _declared(problems: list) -> None:
    """a declaration's problems, as the shared checks found them: ValueError for the first error (warnings pass: the
    workshop's extension_check and ExtensionTest.check_description show them)"""
    for p in errors_in(problems):
        raise ValueError(f"{p['where']}: {p['message']}" + (f" ({p['hint']})" if p["hint"] else ""))


def _writable(where: str, desc: dict) -> None:
    """ValueError when a declaration cannot go to the workshop as JSON in UTF-8 (most often a lone surrogate, which only
    an escape such as "\\ud800" makes, in a title or doc): said where it is declared, not at initialize"""
    try:
        _line(desc)
    except Exception as e:                               # (UnicodeEncodeError is a ValueError, but says less)
        raise ValueError(f"{where}: not JSON in UTF-8 ({type(e).__name__}: {e}); is there a lone surrogate such as "
                         f"\\ud800 in its title or doc?") from None


def _line(msg: dict) -> bytes:
    """a message as the line that goes: TypeError, ValueError (NaN; UnicodeEncodeError: a lone surrogate) or
    RecursionError when it is none"""
    return (json.dumps(msg, ensure_ascii=False, separators=(",", ":"), allow_nan=False) + "\n").encode("utf-8")


def _utf8(text: str) -> str:
    """text that UTF-8 can write: a lone surrogate as \\udxxx"""
    return text.encode("utf-8", "backslashreplace").decode("utf-8")


def _error_of(code: int, message: str, reason: Optional[str] = None) -> dict:
    return {"code": code, "message": message, "data": {"reason": reason or REASONS.get(code, "failed")}}


def _raise(err, cap: Optional[str] = None):
    """an answer's error {code, message, data: {reason}} as an ExtensionError"""
    if not isinstance(err, dict):
        err = {"message": str(err)}
    code = err.get("code")
    code = code if isinstance(code, int) and not isinstance(code, bool) else FAILED
    data = err.get("data")
    reason = data.get("reason") if isinstance(data, dict) and isinstance(data.get("reason"), str) else None
    raise ExtensionError(str(err.get("message") or "failed"), code, cap, reason)


class Option:
    """a setting the player changes in 无限工坊's App (the extension's row on the Extensions page). get() is its value now:
    the workshop sends the values at initialize and again whenever the player changes one"""

    def __init__(self, ext: "Extension", name: str, desc: dict):
        self.ext, self.name, self.desc = ext, name, desc

    @property
    def default(self):
        return self.desc["default"]

    def get(self):
        with self.ext._lock:
            return self.ext._values.get(self.name, self.desc["default"])

    value = property(get)

    def __repr__(self):
        return f"Option({self.name!r}, {self.get()!r})"


class Source:
    """a stream of items that reactions hear as "<extension>:<name>" (an app's hear takes the game's sources only: a
    reaction, the app's own in the manifest or one the agent set, is what acts on a local source); each item's kind is
    "<extension>.<name>". emit(data) sends one (data: a JSON object), from any thread; data that is no JSON in UTF-8
    (NaN, a set, a lone surrogate) is TypeError or ValueError at once"""

    def __init__(self, ext: "Extension", name: str, desc: dict):
        self.ext, self.name, self.desc = ext, name, desc

    def emit(self, data: dict) -> None:
        self.ext._emit(self.name, data)

    def __repr__(self):
        return f"Source({self.name!r})"


class Extension:
    """a local extension: declare options, sources and capabilities, then run(). Capabilities run in worker threads, at
    most `workers` at once (a call beyond that is refused with 2 busy), so a slow one does not hold up the others;
    guard shared state with a lock of your own. folder: where wuxian-extension.json is (default: the current folder,
    which is the extension's folder when the workshop starts it). A declaration the workshop would refuse (a bad name,
    spec, timeout, option, one option more than option.max) raises ValueError at once: the checks are the workshop's
    own. What only the whole program shows, the apps of @ext.app against the manifest's apps with driver "local" (the
    workshop starts the extension only when they are the same), ExtensionTest checks (initialize, check_description).

    The protocol, version 2 (what run() speaks on stdin / stdout; stderr is the log). JSON-RPC 2.0, UTF-8, one object
    per line.
      workshop -> extension, requests:
        initialize {protocol: {min, max}, workshop, id, options: {name: value}}
          -> {protocol: 2, capabilities: [{name, kind, title, doc, args, timeout?}], sources: [{name, title, doc}],
              options: [{name, kind, title, default, hint?, choices?, min?, max?, step?, unit?}],
              apps: [the ids of the apps this program drives: those of @ext.app],
              hears?: [{entry, when?}] (what its @ext.on functions hear, at most 16; left out when it hears nothing)}
          (2 is not within min..max: an error, and the extension exits with 1)
        call {name, args, caller: {by, id?, app?, chain?}, deadline_ms?} -> any JSON | error
          caller.by: "agent" (a tool call), "extension" (id called it with ext.call), "workshop" (a reaction, or the
          note of a wake of the app `app`), "player" (the player clicked a control of the app `app`); caller.chain: how
          the call came about, oldest first ("reaction:<id>", "wake:<app>", "ext:<id>"; the workshop refuses a fifth
          hop with the reason loop); deadline_ms: how long the workshop still waits
        wake {app, wake} -> {} once the function of @ext.app(app) returned (the workshop sends the next wake of
          that app only then, and waits as long as it takes); wake: {app, seq, reason, items, skipped, after, next,
          status?, state?, notes?}
        ping {} -> {} (within 5 s, or the workshop takes the extension for hung; run() answers it by itself)
        shutdown {} -> {}, then the extension exits
      workshop -> extension, notifications:
        options {options: {name: value}} (all of them, after the player changed one)
        cancel {id} (the workshop no longer waits for the call `id`: ext.cancelled() turns True; its answer is dropped)
        heard {entry, item} (an item one of its hears matched, while the process runs: once per item, entry the first
          hear that matched; no cooldown, at most 600 a minute; each @ext.on function whose entries and when hear the
          item gets it)
        link {state: "up", session} (the game can be told things again: a login, a UI reload, the window back, a
          session opened while the link stood by; session: the UI session or None; the on_link functions get it. A
          workshop before 0.10.4 tells none)
      extension -> workshop, notifications: event {source: name, data: {...}}; report {app, key, state, step?, text?,
        done?, total?, retry?, data?} (ext.report: how a piece of the work of an app it drives stands)
      extension -> workshop, request: call {cap: "<capability id>", args, chain?} -> its result | error
        (chain: caller.chain of the call being served, unchanged; ext.call sends it by itself)
      an error: {code, message, data: {reason}}; code -32602 bad_args, -32601 no_capability, 1 failed, 2 busy,
        3 cancelled; from the workshop, reason is one of timeout, down, starting, failed, bad_args, no_capability, busy,
        paused, cancelled, not_allowed, needs_approval, loop"""

    def __init__(self, id: Optional[str] = None, *, folder: Union[str, os.PathLike, None] = None, workers: int = 8):
        self.folder = Path(folder) if folder is not None else Path.cwd()
        try:
            manifest = json.loads((self.folder / MANIFEST).read_text(encoding="utf-8-sig"))
        except (OSError, ValueError):
            manifest = None
        self.manifest: dict = manifest if isinstance(manifest, dict) else {}
        mid = self.manifest.get("id")
        self.id: Optional[str] = id or os.environ.get("WUXIAN_EXTENSION") or (mid if isinstance(mid, str) else None)
        title = self.manifest.get("title")
        self.title: Optional[str] = title if isinstance(title, str) else self.id
        self.workshop: Optional[str] = None              # the workshop's version, from initialize
        self.workers = max(1, int(workers))
        self._caps: dict = {}
        self._sources: dict = {}
        self._options: dict = {}
        self._values: dict = {}
        self._on_options: list = []
        self._on_link: list = []
        self._lock = threading.RLock()                   # values, pending calls, running jobs
        self._wlock = threading.Lock()                   # one line at a time on stdout
        self._write: Optional[Callable[[bytes], None]] = None
        self._ready = False                              # initialize answered
        self._held: list = []                            # events before that
        self._setup: Optional[Callable[[], Any]] = None
        self._set_up = False
        self._reader: Optional[int] = None               # the thread that reads stdin (ext.call there would hang)
        self._ids = itertools.count(1)
        self._pending: dict = {}                         # ext.call id -> [threading.Event, answer, the job it is for]
        self._slots = threading.BoundedSemaphore(self.workers)
        self._running: dict = {}                         # the workshop's call id -> its job {id, cancel, deadline, caller}
        self._jobs = 0
        self._jobs_cond = threading.Condition()
        self._local = threading.local()
        self._apps: dict = {}                            # app id -> the function its wakes go to (@ext.app)
        self._app_queues: dict = {}                      # app id -> the wakes that wait for its thread (_wake)
        self._ons: list = []                             # @ext.on: {fn, name, entries: [(entry, source, what)], when}
        self._on_queues: dict = {}                       # index in _ons -> the items that wait for its thread (_heard)

    # ---- declarations

    def option(self, name: str, *, kind: str = "boolean", default=None, title: Optional[str] = None,
               hint: Optional[str] = None, choices=None, min: Optional[float] = None, max: Optional[float] = None,
               step: Optional[float] = None, unit: Optional[str] = None) -> Option:
        """a setting the player changes in 无限工坊: kind boolean, text, number (min, max, step, unit) or choice (choices:
        a list of values, of (value, label) pairs or of {value, label}, or a {value: label} dict). default: False, "",
        min or 0, or the first choice when not given"""
        o: dict = {"name": name, "kind": kind}
        for k, v in (("title", title), ("hint", hint), ("min", min), ("max", max), ("step", step), ("unit", unit),
                     ("default", default)):
            if v is not None:
                o[k] = v
        if choices is not None:
            if isinstance(choices, dict):
                choices = list(choices.items())
            norm = []
            for c in choices:
                if isinstance(c, dict):
                    norm.append({"value": c.get("value"), "label": str(c.get("label", c.get("value")))})
                elif isinstance(c, (tuple, list)) and len(c) == 2:
                    norm.append({"value": c[0], "label": str(c[1])})
                else:
                    norm.append({"value": c, "label": str(c)})
            o["choices"] = norm
        out: list = []
        desc = check_option(o, len(self._options), set(self._options), out)
        _declared(out)
        _writable(f"option {name}", desc)
        most = rules()["option.max"]
        if len(self._options) >= most:                   # (check_description: initialize would be refused)
            raise ValueError(f"option {name}: at most {most} options (WuxianKit's window keeps no more): fold some "
                             f"into one choice, or keep them in a file of the extension")
        opt = Option(self, name, desc)
        self._options[name] = opt
        return opt

    def source(self, name: str, *, title: Optional[str] = None, doc: str = "") -> Source:
        """a stream of items reactions hear as "<extension>:<name>". doc: for the agent, what an item means and its
        fields"""
        out: list = []
        desc = check_source(self.id or "?", {"name": name, "title": title, "doc": doc}, len(self._sources),
                            set(self._sources), out)
        _declared(out)
        _writable(f"source {name}", desc)
        src = Source(self, name, desc)
        self._sources[name] = src
        return src

    def see(self, name=None, *, title: Optional[str] = None, doc: Optional[str] = None, args: Optional[dict] = None,
            timeout: Optional[float] = None):
        """@ext.see("name", title=..., doc=..., args={...}): a Read capability, which answers at once and changes
        nothing. The function gets the arguments by name (optional ones left out when not given: give them a default)
        and returns any JSON. doc (default: the function's docstring): one English sentence for the agent, starting
        with a verb. timeout: seconds the workshop waits (default 30, at most 600)"""
        return self._decorator("see", name, title, doc, args, timeout)

    def keep(self, name=None, *, title: Optional[str] = None, doc: Optional[str] = None, args: Optional[dict] = None,
             timeout: Optional[float] = None):
        """@ext.keep(...): a Store capability, which keeps or deletes data on this computer (as ext.see)"""
        return self._decorator("keep", name, title, doc, args, timeout)

    def point(self, name=None, *, title: Optional[str] = None, doc: Optional[str] = None, args: Optional[dict] = None,
              timeout: Optional[float] = None):
        """@ext.point(...): a Guide capability, which shows or plays the player something and changes nothing else (as
        ext.see)"""
        return self._decorator("point", name, title, doc, args, timeout)

    def _decorator(self, kind, name, title, doc, args, timeout):
        if callable(name):                               # @ext.see without parentheses
            fn = name
            self._add(kind, fn.__name__, fn, title, doc, args, timeout)
            return fn

        def deco(fn):
            self._add(kind, name or fn.__name__, fn, title, doc, args, timeout)
            return fn
        return deco

    def _add(self, kind, name, fn, title, doc, args, timeout):
        if args is not None and not isinstance(args, dict):
            raise ValueError(f"capability {name!r}: args is a dict, name -> spec")
        args = dict(args or {})
        for a in args:
            if not isinstance(a, str):
                raise ValueError(f"capability {name!r}: the argument name {a!r} is not a string")
        told = {"name": name, "kind": kind, "title": title, "args": args,
                "doc": doc if doc is not None else _first_paragraph(fn.__doc__)}
        if timeout is not None:
            told["timeout"] = timeout
        out: list = []
        cap = check_capability(self.id or "?", told, len(self._caps), set(self._caps), out)
        _declared(out)
        specs = {a: parse_spec(text) for a, text in args.items()}
        try:
            params = inspect.signature(fn).parameters
        except (TypeError, ValueError):
            params = None
        if params is not None:                           # the function and args must agree: found now, not at a call
            named = {p.name: p for p in params.values()
                     if p.kind in (p.POSITIONAL_OR_KEYWORD, p.KEYWORD_ONLY)}
            more = any(p.kind == p.VAR_KEYWORD for p in params.values())
            for a, spec in specs.items():
                if a not in named and not more:
                    raise TypeError(f"capability {name}: {fn.__name__}() has no parameter {a}")
                if spec["optional"] and a in named and named[a].default is inspect.Parameter.empty:
                    raise TypeError(f"capability {name}: {a} is optional, so {fn.__name__}() needs a default for it")
            for p in params.values():
                if p.default is inspect.Parameter.empty and p.name not in specs and p.kind in (
                        p.POSITIONAL_OR_KEYWORD, p.KEYWORD_ONLY, p.POSITIONAL_ONLY):
                    raise TypeError(f"capability {name}: {fn.__name__}() needs {p.name}, which args does not declare")
        desc = {"name": name, "kind": kind, "title": cap["title"], "doc": cap["doc"], "args": args}
        if timeout is not None:
            desc["timeout"] = timeout
        _writable(f"capability {name}", desc)
        self._caps[name] = {"desc": desc, "specs": specs, "fn": fn}

    def on_options(self, fn: Callable[[dict], Any]) -> Callable[[dict], Any]:
        """fn(values) after the player changed the options (values: all of them, by name); usable as a decorator.
        Not called at initialize: read them with opt.get() in setup"""
        self._on_options.append(fn)
        return fn

    def on_link(self, fn: Callable[[dict], Any]) -> Callable[[dict], Any]:
        """fn(info) when the workshop says the game can be told things again (the notification link): info {state:
        "up", session: the UI session or None}; usable as a decorator. It comes with every session the link opens
        while it stands by, so ask the game on it only for what was given up (lab.state.follow's mirror does: one
        that waits AWAY_IDLE asks again). A workshop before 0.10.4 never says so"""
        self._on_link.append(fn)
        return fn

    def app(self, app_id: str) -> Callable[[Callable[[dict], Any]], Callable[[dict], Any]]:
        """the app app_id (one of the manifest's apps, with "driver": "local") is run by this extension's program,
        not by an agent: the decorated fn(wake) gets each of its wakes, one after another.

            @ext.app("cocreate")
            def wake(w):        # {app, seq, reason, items, skipped, after, next, state?, notes?}
                ...

        The program only names the app; 无限工坊 runs it. While this extension runs and the game is online it keeps
        the app open in the game (its heartbeat too) and sends each of its wakes here; fn gets them in a thread of
        the app's own, and the next one comes when fn returned. Besides WuxianKit's wakes: one with reason "open" (no
        items; status: the app's status) each time the workshop opened the app, and "catchup" with the items that
        came while nothing read them (the workshop keeps where the wakes got: a wake fn did not return from before
        the process ended comes again at the next start). What fn raises goes to the log and the next wake comes
        all the same. The player's stop holds until they start the app again on its card, across UI reloads and
        logins too; any other end (its lease, an extension it needs) and the workshop opens it again. Nothing to open,
        keep or stop here: an extension that drives an app starts with 无限工坊 (its manifest needs no start) and the
        app stops when its process does.
        ExtensionTest(ext).wake(app_id, ...) hands fn a wake in a test"""
        if not rules().app_id(app_id):
            raise ValueError(f"app {app_id!r}: {APP_ID_HINT} (an app id of the manifest)")
        if app_id in self._apps:
            raise ValueError(f"app {app_id}: it has a function already")
        declared = [a for a in self.manifest.get("apps") or [] if isinstance(a, dict) and a.get("app") == app_id]
        if self.manifest and not (declared and declared[0].get("driver") == "local"):
            print(f"wuxiankit: @ext.app({app_id!r}): the manifest has no app {app_id} with \"driver\": \"local\" "
                  f"(the workshop does not start an extension whose program and manifest name other apps)",
                  file=sys.stderr)

        def deco(fn: Callable[[dict], Any]) -> Callable[[dict], Any]:
            if not callable(fn):
                raise TypeError(f"app {app_id}: @ext.app decorates a function fn(wake)")
            self._apps[app_id] = fn
            return fn
        return deco

    def on(self, *entries: str,
           when: Optional[dict] = None) -> Callable[[Callable[[dict], Any]], Callable[[dict], Any]]:
        """the decorated fn(item) hears what the entries hear while this extension runs: no reaction to set, nothing
        to poll. An entry is written as a reaction's hear: "bus:mail.arrived" (an event of an addon in the game),
        "bus:mail.*" (a prefix), "game:combat.start" (a kind), "game:combat" (a topic), "chat:guild", "route:step", or
        "<a local extension's id>:<source>" (its items); when: conditions on the item, as a reaction's when
        ({"data.unit.classification": ["elite", "rareelite"]}).

            @ext.on("bus:mail.arrived", "bus:mail.full")
            def arrived(item):  # {source, kind, topic?, data, time, ...}, as a reaction gets it
                ...

        initialize tells the workshop the hears (describe(): hears [{entry, when?}], at most HEARS_MOST different
        ones). While the process runs, 无限工坊 hears them in the game (the reactions' app) and on this computer and
        sends each item that matches (the notification heard {entry, item}); fn gets the items in a thread of its
        own, one after another in the order they came (different functions run side by side). What it returns is
        dropped; what it raises goes to the log and the next item comes all the same. No cooldown: every item comes,
        up to 600 a minute for the whole extension (more are dropped and counted: local_extensions shows heard
        {count, dropped}). Nothing is kept while the process does not run, and nothing comes again: read the state
        once at the start (ext.call), then follow the items: with "start": "workshop" in the manifest the process
        runs, and hears, whenever 无限工坊 does. A 无限工坊 older than 0.10.4 (HEARS_WORKSHOP) sends nothing: the
        process says so in its log at initialize. ValueError for an entry or a when the workshop would refuse.
        ExtensionTest(ext).hear(entry, data) hands fn an item in a test"""
        parsed = []
        for entry in entries:
            why = hear_problem(entry)
            if why:
                raise ValueError(f"on: {why}: {HEAR_HINT}")
            parts = hear_split(entry)
            parsed.append((f"{parts[0]}:{parts[1]}", parts[0], parts[1]))
        if not parsed:
            raise ValueError(f"on: name what it hears, such as ext.on(\"bus:mail.arrived\"): {HEAR_HINT}")
        clean, why = when_problem(when)
        if why:
            raise ValueError(f"on: {why}")
        had = {json.dumps([h["entry"], h.get("when")], sort_keys=True) for h in self._hear_list()}
        if len(had | {json.dumps([e, clean], sort_keys=True) for e, _, _ in parsed}) > HEARS_MOST:
            raise ValueError(f"on: at most {HEARS_MOST} different hears (entry and when) in one extension: hear a "
                             f"wider entry (bus:mail.*) and tell the items apart in the function")

        def deco(fn: Callable[[dict], Any]) -> Callable[[dict], Any]:
            if not callable(fn):
                raise TypeError("on: @ext.on decorates a function fn(item)")
            self._ons.append({"fn": fn, "name": getattr(fn, "__name__", "fn"), "entries": parsed, "when": clean})
            return fn
        return deco

    def _hear_list(self) -> list:
        """the hears of the @ext.on functions, each entry and when once, in their order: [{entry, when?}]"""
        out, seen = [], set()
        for h in self._ons:
            for entry, _, _ in h["entries"]:
                key = json.dumps([entry, h["when"]], sort_keys=True)
                if key not in seen:
                    seen.add(key)
                    out.append(dict(entry=entry, **({"when": dict(h["when"])} if h["when"] else {})))
        return out

    def _hearing(self, item) -> list:
        """the indexes in _ons of the functions that hear item: one of their entries matches it and their when holds"""
        if not isinstance(item, dict):
            return []
        return [i for i, h in enumerate(self._ons)
                if any(hear_matches(what, source, item) for _, source, what in h["entries"]) and holds(h["when"], item)]

    def report(self, app: str, key: str, state: str, *, step: Optional[str] = None, text: Optional[str] = None,
               done: Optional[float] = None, total: Optional[float] = None, retry: Optional[float] = None,
               data: Optional[dict] = None) -> None:
        """tells the game how a piece of the work of an app this extension drives stands (its card shows the text;
        the addon that belongs to the extension hears it with ext:OnReport). app: an app of @ext.app; key: the name
        of the piece of work (at most 64 bytes, such as "1794938824:Horde"): a new report of the same key takes the
        place of the one before; state: "run", "done", "failed" or "retry"; step: the app's own name of the step
        (lowercase letters, digits and _, at most 24); text: one line of plain text for the player (at most 200
        bytes); done, total: numbers (how far it is); retry: the Unix time it tries again (with state "retry");
        data: a small object for the addon (at most 2,048 bytes as JSON). 无限工坊 passes it on while the game is
        online; else it keeps the newest of each key (16 keys of an app) and gives them once the game is back,
        marked late. From any thread; before initialize is answered it is held, as events are. ValueError for a
        report that is none (the workshop would drop it)"""
        told, why = check_report({"app": app, "key": key, "state": state, "step": step, "text": text, "done": done,
                                  "total": total, "retry": retry, "data": data})
        if why:
            raise ValueError(f"report: {why}")
        if app not in self._apps:
            raise ValueError(f"report: this extension drives no app {app!r} (@ext.app; it drives: "
                             f"{', '.join(sorted(self._apps)) or 'none'})")
        msg = {"jsonrpc": "2.0", "method": "report", "params": told}
        _line(msg)                                       # (a lone surrogate: ValueError here, as for emit)
        with self._lock:
            if not self._ready:
                if len(self._held) < HELD_EVENTS:
                    self._held.append(msg)
                return
        self._send(msg)

    def describe(self) -> dict:
        """what initialize answers: {protocol, capabilities, sources, options, apps, hears?} (hears: those of @ext.on,
        only when it has some)"""
        desc = {"protocol": PROTOCOL,
                "capabilities": [dict(c["desc"], args=dict(c["desc"]["args"])) for c in self._caps.values()],
                "sources": [dict(s.desc) for s in self._sources.values()],
                "options": [dict(o.desc) for o in self._options.values()],
                "apps": list(self._apps)}
        hears = self._hear_list()
        if hears:
            desc["hears"] = hears
        return desc

    @property
    def options(self) -> dict:
        """every option's value now, by name"""
        with self._lock:
            return {n: self._values.get(n, o.desc["default"]) for n, o in self._options.items()}

    @property
    def data(self) -> Path:
        """the folder for what this extension keeps (what it learned, a cache, a database), made when it is asked for.
        The workshop names it in WUXIAN_EXTENSION_DATA: <its home>\\state\\extensions\\<id>\\data, outside the
        extension's folder, so an update of the extension (which replaces that folder) leaves it alone and a package
        of the extension does not carry it. Without the variable (run by hand, a test) it is the same place, worked out
        from WUXIAN_HOME as daemon_json_path does; an extension with no id has none (ValueError). A test that must
        not write there sets WUXIAN_EXTENSION_DATA to a folder of its own"""
        given = os.environ.get("WUXIAN_EXTENSION_DATA")
        if given:
            path = Path(given)
        elif isinstance(self.id, str) and re.fullmatch(r"[a-z][a-z0-9_]{0,23}", self.id):
            path = daemon_json_path().parent / "extensions" / self.id / "data"
        else:
            raise ValueError(f"data: the extension has no id to keep a folder under ({self.id!r}): run it in its "
                             f"folder (wuxian-extension.json), or set WUXIAN_EXTENSION or WUXIAN_EXTENSION_DATA")
        path.mkdir(parents=True, exist_ok=True)
        return path

    # ---- in a capability (on the thread that runs it)

    @property
    def caller(self) -> Optional[dict]:
        """who called this capability: {by, id?, app?, chain?}; None outside one. by: "agent" (a tool call),
        "extension" (the extension `id`, with ext.call), "workshop" (a reaction, or a wake's note for the app `app`),
        "player" (a control of the app `app` that the player clicked). chain: how the call came about, oldest first"""
        job = getattr(self._local, "job", None)
        return job["caller"] if job else None

    def cancelled(self) -> bool:
        """True once the workshop no longer waits for this call (it took too long there, or whoever asked is gone):
        stop the work and return. Whatever the capability then returns, the call answers 3 cancelled. Ask it between
        the steps of long work; False outside a capability"""
        job = getattr(self._local, "job", None)
        return bool(job and job["cancel"].is_set())

    def remaining(self) -> Optional[float]:
        """seconds the workshop still waits for this call (0.0 once the time is up); None when it named no deadline,
        and outside a capability"""
        job = getattr(self._local, "job", None)
        if not job or job["deadline"] is None:
            return None
        return max(0.0, job["deadline"] - time.monotonic())

    # ---- calling other capabilities

    def call(self, cap: str, args: Optional[dict] = None, *, timeout: float = CALL_WAIT,
             chain: Optional[list] = None) -> Any:
        """another capability, through the workshop: one in the game ("sense.bags") or of a local extension
        ("voice.say"); Read, Store and Guide only. Waits for its result; ExtensionError when it failed: code, message
        and reason as the workshop gave them (see ExtensionError), or the reason "timeout" after `timeout` seconds,
        "cancelled" when the call this capability serves was cancelled meanwhile, "starting" before initialize is
        answered, "down" outside a running extension. Inside a capability it passes on the chain of the call being
        served (caller.chain), which is how the workshop stops loops; from a thread of your own that works for a call,
        pass chain=ext.caller.get("chain") yourself. Call it from a capability, a thread of your own or on_options,
        not from setup"""
        if self._write is None:
            raise ExtensionError("ext.call works while the extension runs", FAILED, cap, "down")
        if not self._ready:
            raise ExtensionError("ext.call works after initialize is answered (not in setup)", FAILED, cap, "starting")
        if threading.get_ident() == self._reader:
            raise ExtensionError("ext.call cannot run on the thread that reads the workshop's messages", FAILED, cap)
        job = getattr(self._local, "job", None)
        if chain is None and job and job["caller"]:
            chain = job["caller"].get("chain")
        params: dict = {"cap": cap, "args": args if args is not None else {}}
        if isinstance(chain, (list, tuple)) and chain:
            params["chain"] = list(chain)
        with self._lock:
            mid = next(self._ids)
            slot = [threading.Event(), None, job]
            self._pending[mid] = slot
        try:
            # (args that are no JSON in UTF-8 raise here, to the caller: nothing waits for an answer)
            self._put(_line({"jsonrpc": "2.0", "id": mid, "method": "call", "params": params}))
            if not slot[0].wait(timeout):
                raise ExtensionError(f"{cap}: no answer from the workshop in {timeout:g} s", FAILED, cap, "timeout")
        finally:
            with self._lock:
                self._pending.pop(mid, None)
        answer = slot[1] or {}
        if answer.get("error") is not None:
            _raise(answer["error"], cap)
        return answer.get("result")

    # ---- running

    def run(self, setup: Optional[Callable[[], Any]] = None) -> None:
        """answers the workshop on stdin / stdout until it says shutdown or closes stdin, then returns (put clean-up
        after it). setup() runs once, at initialize, before the answer: load models, open files. First thing, run()
        keeps a copy of file descriptor 1 for the protocol and points 1 at stderr (os.dup / os.dup2, Windows too), and
        sys.stdout at sys.stderr: print(), C libraries writing to fd 1 and child processes all go to the log. Output
        before run() (a library imported at the top of the module) cannot be caught: import such libraries in setup.
        A setup that raises, or a workshop that speaks another protocol, fails initialize and the process exits with 1"""
        proto_in, proto_out = _take_stdio()

        def write(line: bytes) -> None:
            proto_out.write(line)
            proto_out.flush()

        self._attach(write, setup)
        if self._serve(proto_in, write):
            sys.exit(1)

    def _attach(self, write: Callable[[bytes], None], setup: Optional[Callable[[], Any]] = None) -> None:
        with self._lock:
            self._write, self._ready, self._held, self._set_up = write, False, [], False
            if setup is not None:
                self._setup = setup

    def _serve(self, lines: Iterable[bytes], write: Callable[[bytes], None], grace: float = SHUTDOWN_GRACE) -> bool:
        """answer the workshop's lines (attached to `write` before) until shutdown or their end; True when initialize
        failed. What still runs then is told to stop (cancel) and given `grace` seconds"""
        self._reader = threading.get_ident()
        failed = False
        try:
            for raw in lines:
                raw = raw.strip()
                if not raw:
                    continue
                try:
                    msg = json.loads(raw.decode("utf-8"))
                except (ValueError, UnicodeDecodeError) as e:
                    self._error(None, PARSE_ERROR, f"not a JSON line: {e}")
                    continue
                end = self._receive(msg)
                if end:
                    failed = end == "failed"
                    break
        except KeyboardInterrupt:
            pass
        finally:
            with self._lock:
                running = list(self._running)
            for rid in running:
                self._cancel(rid)
            self._stop_apps()
            self._stop_hears()
            self._settle(grace)
            self._detach(write)
            self._reader = None
        return failed

    def _detach(self, write: Optional[Callable[[bytes], None]] = None) -> None:
        with self._lock:
            if write is not None and self._write is not write:
                return                                   # attached to another one meanwhile
            self._write, self._ready = None, False
            pending, self._pending = self._pending, {}
        for slot in pending.values():                    # ext.call still waiting: the workshop is gone
            slot[1] = {"error": _error_of(FAILED, "the workshop stopped talking to this extension", "down")}
            slot[0].set()

    def _send(self, msg: dict) -> None:
        """one message to the workshop. One that is no JSON in UTF-8 is not sent and said in the log: the thread that
        sends it (the reader too) goes on (what an extension hands over is checked where it hands it over); an answer
        goes as an error (code 1) in its place, so the request is not left waiting"""
        try:
            line = _line(msg)
        except Exception as e:                           # (TypeError, ValueError, a lone surrogate, RecursionError)
            print(f"wuxiankit: a message to the workshop ({msg.get('method') or 'an answer'}) is not JSON and was "
                  f"dropped: {type(e).__name__}: {e}", file=sys.stderr)
            if "result" in msg and msg.get("id") is not None:
                self._error(msg["id"], FAILED, f"the answer is not JSON in UTF-8: {type(e).__name__}: {e}")
            return
        self._put(line)

    def _put(self, line: bytes) -> None:
        with self._wlock:
            write = self._write
            if write is None:
                return
            try:
                write(line)
            except (OSError, ValueError):                # the workshop closed the pipe
                pass

    def _error(self, mid, code: int, message: str, reason: Optional[str] = None) -> None:
        if code not in REASONS and code not in (PARSE_ERROR, BAD_REQUEST):
            code = FAILED                                # the protocol has these codes only
        message = _utf8(str(message))                    # (an exception's text may hold a lone surrogate)
        reason = _utf8(reason) if isinstance(reason, str) else reason
        self._send({"jsonrpc": "2.0", "id": mid, "error": _error_of(code, message, reason)})

    def _emit(self, source: str, data: dict) -> None:
        if not isinstance(data, dict):
            raise TypeError(f"source {source}: emit takes a dict (a JSON object)")
        msg = {"jsonrpc": "2.0", "method": "event", "params": {"source": source, "data": data}}
        _line(msg)                                       # not JSON in UTF-8: the emitter hears it now, not the workshop
        with self._lock:
            if not self._ready:
                if len(self._held) < HELD_EVENTS:
                    self._held.append(msg)
                return
        self._send(msg)

    def _receive(self, msg) -> Optional[str]:
        """one message from the workshop; "stop" after shutdown, "failed" after a failed initialize"""
        if not isinstance(msg, dict):
            self._error(None, BAD_REQUEST, "a message is a JSON object")
            return None
        method, mid = msg.get("method"), msg.get("id")
        if method is None:                               # an answer to ext.call
            with self._lock:
                slot = self._pending.get(mid)
            if slot is not None:
                slot[1] = msg
                slot[0].set()
            return None
        params = msg.get("params")
        params = params if isinstance(params, dict) else {}
        if method == "initialize":
            return self._initialize(mid, params)
        if method == "call":
            self._call(mid, params)
        elif method == "wake":
            self._wake(mid, params)
        elif method == "heard" and "id" not in msg:
            self._heard(params)
        elif method == "link" and "id" not in msg:
            for fn in list(self._on_link):
                self._spawn(self._run_hook, fn, params, "on_link")
        elif method == "cancel":
            self._cancel(params.get("id"))
        elif method == "ping":
            if "id" in msg:
                self._send({"jsonrpc": "2.0", "id": mid, "result": {}})
        elif method == "options":
            self._set_values(params.get("options"))
            values = self.options
            for fn in list(self._on_options):
                self._spawn(self._run_hook, fn, values)
        elif method == "shutdown":
            self._send({"jsonrpc": "2.0", "id": mid, "result": {}})
            return "stop"
        elif "id" in msg:
            self._error(mid, NO_CAPABILITY, f"no method {method}")
        return None

    def _set_values(self, values) -> None:
        with self._lock:
            self._values = {n: v for n, v in (values or {}).items() if n in self._options} \
                if isinstance(values, dict) else {}

    def _initialize(self, mid, params: dict) -> Optional[str]:
        asked = params.get("protocol")
        low, high = (asked.get("min"), asked.get("max")) if isinstance(asked, dict) else (asked, asked)
        if not (finite(low) and finite(high) and low <= PROTOCOL <= high):
            self._error(mid, FAILED, f"this extension speaks protocol {PROTOCOL} (wuxiankit {__version__}), the workshop "
                                     f"{json.dumps(asked, default=str)}: update whichever is older")
            return "failed"
        if isinstance(params.get("id"), str) and params["id"]:
            self.id = params["id"]
        self.workshop = params.get("workshop")
        if self._ons and hears_in(self.workshop) is False:
            print(f"wuxiankit: this 无限工坊 ({self.workshop}) does not know @ext.on, so the events it hears never "
                  f"come: update 无限工坊 ({'.'.join(map(str, HEARS_WORKSHOP))} or later)", file=sys.stderr, flush=True)
        self._set_values(params.get("options"))
        if self._setup is not None and not self._set_up:
            try:
                self._setup()
            except Exception as e:
                traceback.print_exc(file=sys.stderr)
                self._error(mid, FAILED, f"setup failed: {type(e).__name__}: {e}")
                return "failed"
            self._set_up = True
        answer = {"jsonrpc": "2.0", "id": mid, "result": self.describe()}
        try:
            _line(answer)
        except Exception as e:                           # (what is declared is checked then: this is a last net)
            self._error(mid, FAILED, f"its description is not JSON in UTF-8: {type(e).__name__}: {e}")
            return "failed"
        self._send(answer)
        with self._lock:
            self._ready, held, self._held = True, self._held, []
        for m in held:
            self._send(m)
        return None

    # ---- the apps it drives

    def _wake(self, mid, params: dict) -> None:
        """the workshop's request wake {app, wake}: to the thread of that app, which hands it to its function and
        answers {} once that returned (one wake of an app at a time, in the order they came)"""
        app_id, wake = params.get("app"), params.get("wake")
        fn = self._apps.get(app_id) if isinstance(app_id, str) else None
        if fn is None:
            self._error(mid, NO_CAPABILITY, f"this extension drives no app {app_id!r} (@ext.app names the function "
                                            f"that gets its wakes; it drives: {', '.join(sorted(self._apps)) or 'none'})")
            return
        if not isinstance(wake, dict):
            self._error(mid, BAD_ARGS, "wake: the wake, an object {app, seq, reason, items, skipped, after, next}")
            return
        with self._lock:
            waiting = self._app_queues.get(app_id)
            if waiting is None:
                waiting = self._app_queues[app_id] = queue.Queue()
                threading.Thread(target=self._run_app, args=(app_id, fn, waiting), daemon=True,
                                 name=f"wuxiankit-app-{app_id}").start()
        with self._jobs_cond:
            self._jobs += 1                              # (until it is answered: settle and shutdown wait for it)
        waiting.put((mid, wake))

    def _run_app(self, app_id: str, fn: Callable[[dict], Any], waiting: "queue.Queue") -> None:
        """(the thread of one driven app) each wake to fn, one after another; what fn raises goes to the log and the
        wake is answered all the same"""
        while True:
            job = waiting.get()
            if job is None:
                return
            mid, wake = job
            try:
                fn(wake)
            except BaseException:                        # (SystemExit too: the thread goes on with the next wake)
                print(f"wuxiankit: app {app_id}: the wake ({wake.get('reason')}) failed:", file=sys.stderr)
                traceback.print_exc(file=sys.stderr)
            finally:
                with self._jobs_cond:
                    self._jobs -= 1
                    self._jobs_cond.notify_all()
            self._send({"jsonrpc": "2.0", "id": mid, "result": {}})

    def _stop_apps(self) -> None:
        """the threads of the driven apps end after the wake they are in; wakes still waiting are not answered (the
        workshop gives their items again at the next start)"""
        with self._lock:
            queues, self._app_queues = list(self._app_queues.values()), {}
        dropped = 0
        for waiting in queues:
            try:
                while True:
                    if waiting.get_nowait() is not None:
                        dropped += 1
            except queue.Empty:
                pass
            waiting.put(None)
        if dropped:
            with self._jobs_cond:
                self._jobs -= dropped
                self._jobs_cond.notify_all()

    # ---- what it hears (@ext.on)

    def _heard(self, params: dict) -> None:
        """the workshop's notification heard {entry, item}: the item to the thread of each @ext.on function that hears
        it (an entry of its matches the item and its when holds), which hands the items to it one after another"""
        item = params.get("item")
        if not isinstance(item, dict):
            print(f"wuxiankit: heard {params.get('entry')!r} without an item: dropped", file=sys.stderr)
            return
        hearing = self._hearing(item)
        for i in hearing:
            h, mine = self._ons[i], item if len(hearing) == 1 else json.loads(json.dumps(item))   # (each its own)
            with self._lock:
                waiting = self._on_queues.get(i)
                if waiting is None:
                    waiting = self._on_queues[i] = queue.Queue(HEAR_QUEUE)
                    waiting.dropped = 0
                    threading.Thread(target=self._run_on, args=(h, waiting), daemon=True,
                                     name=f"wuxiankit-on-{h['name']}").start()
            with self._jobs_cond:
                self._jobs += 1                          # (until fn returned: settle waits for it)
            try:
                waiting.put_nowait(mine)
            except queue.Full:
                with self._jobs_cond:
                    self._jobs -= 1
                    self._jobs_cond.notify_all()
                waiting.dropped += 1
                if waiting.dropped == 1 or waiting.dropped % 100 == 0:
                    print(f"wuxiankit: on {h['name']}: {waiting.dropped} item(s) dropped, {HEAR_QUEUE} wait already "
                          f"(the function is slower than what it hears)", file=sys.stderr)

    def _run_on(self, h: dict, waiting: "queue.Queue") -> None:
        """(the thread of one @ext.on function) each item to it, one after another; what it raises goes to the log"""
        while True:
            item = waiting.get()
            if item is None:
                return
            try:
                h["fn"](item)
            except BaseException:                        # (SystemExit too: the thread goes on with the next item)
                what = item.get("kind") or item.get("topic") or item.get("channel") or item.get("source")
                print(f"wuxiankit: on {h['name']}: the item {what!r} failed:", file=sys.stderr)
                traceback.print_exc(file=sys.stderr)
            finally:
                with self._jobs_cond:
                    self._jobs -= 1
                    self._jobs_cond.notify_all()

    def _stop_hears(self) -> None:
        """the threads of the @ext.on functions end after the item they are in; the items still waiting are dropped
        (the workshop sends nothing again)"""
        with self._lock:
            queues, self._on_queues = list(self._on_queues.values()), {}
        dropped = 0
        for waiting in queues:
            try:
                while True:
                    if waiting.get_nowait() is not None:
                        dropped += 1
            except queue.Empty:
                pass
            waiting.put(None)
        if dropped:
            with self._jobs_cond:
                self._jobs -= dropped
                self._jobs_cond.notify_all()

    def _call(self, mid, params: dict) -> None:
        name = params.get("name")
        cap = self._caps.get(name) if isinstance(name, str) else None
        if cap is None and isinstance(name, str) and self.id and name.startswith(self.id + "."):
            cap = self._caps.get(name[len(self.id) + 1:])
        if cap is None:
            self._error(mid, NO_CAPABILITY, f"no capability {self.id}.{name} (it has: "
                                            f"{', '.join(sorted(self._caps)) or 'none'})")
            return
        cid = f"{self.id}.{cap['desc']['name']}"
        args, why = args_problem(cid, cap["specs"], params.get("args"))
        if why:
            self._error(mid, BAD_ARGS, why)
            return
        if not self._slots.acquire(blocking=False):      # never wait in line: the workshop decides what to do
            self._error(mid, BUSY, f"{cid}: {self.id} runs {self.workers} calls already; try again in a moment")
            return
        caller, ms = params.get("caller"), params.get("deadline_ms")
        job = {"id": mid, "cancel": threading.Event(), "caller": caller if isinstance(caller, dict) else None,
               "deadline": time.monotonic() + max(0.0, ms) / 1000 if finite(ms) else None}
        with self._lock:
            self._running[mid] = job
        self._spawn(self._run_cap, job, cid, cap, args)

    def _cancel(self, rid) -> None:
        """the workshop no longer waits for the call `rid`: its capability can see it, an ext.call it waits in ends"""
        try:
            with self._lock:
                job = self._running.get(rid)
                if job is None:
                    return
                job["cancel"].set()
                waiting = [slot for slot in self._pending.values() if slot[2] is job]
        except TypeError:                                # an id that is no id
            return
        for slot in waiting:
            slot[1] = {"error": _error_of(CANCELLED, "the call this one was made for was cancelled")}
            slot[0].set()

    def _run_cap(self, job: dict, cid: str, cap: dict, args: dict) -> None:
        mid, error, result = job["id"], None, None
        self._local.job = job
        try:
            result = cap["fn"](**args)
        except ExtensionError as e:
            if e.cap is not None:                        # from an ext.call inside: this capability failed
                error = (FAILED, f"{e.cap}: {e.message}", None)
            else:
                error = (e.code, e.message, e.reason)
        except BaseException as e:                       # SystemExit too (sys.exit in a library: in this thread it
            print(f"{cid} failed:", file=sys.stderr)     # ends nothing but the call, which is answered)
            traceback.print_exc(file=sys.stderr)
            error = (FAILED, f"{type(e).__name__}: {e}", None)
        finally:
            self._local.job = None
            with self._lock:
                if self._running.get(mid) is job:
                    del self._running[mid]
            self._slots.release()
        if job["cancel"].is_set():
            self._error(mid, CANCELLED, f"{cid}: cancelled")
        elif error is not None:
            self._error(mid, *error)
        else:
            try:
                line = _line({"jsonrpc": "2.0", "id": mid, "result": result})
            except Exception as e:                       # (a set, NaN, a lone surrogate; RecursionError: too deep)
                self._error(mid, FAILED, f"{cid}: the result is not JSON ({type(e).__name__}: {e})")
            else:
                self._put(line)

    @staticmethod
    def _run_hook(fn, values, what: str = "on_options") -> None:
        try:
            fn(values)
        except BaseException:
            print(f"{what} failed:", file=sys.stderr)
            traceback.print_exc(file=sys.stderr)

    def _spawn(self, fn, *args) -> None:
        with self._jobs_cond:
            self._jobs += 1

        def job():
            try:
                fn(*args)
            finally:
                with self._jobs_cond:
                    self._jobs -= 1
                    self._jobs_cond.notify_all()
        threading.Thread(target=job, daemon=True, name=f"wuxiankit-{fn.__name__}").start()

    def _settle(self, timeout: Optional[float] = None) -> bool:
        """True once no capability, on_options handler, wake of a driven app or item for an @ext.on function runs or
        waits (False after timeout seconds)"""
        with self._jobs_cond:
            return self._jobs_cond.wait_for(lambda: self._jobs == 0, timeout)


def _take_stdio():
    """(protocol in, protocol out) as binary files: the process's stdin and stdout, which then point elsewhere (stdin to
    nothing, stdout to stderr) so that nothing else can read the workshop's lines or write into them"""
    try:
        sys.stdout.flush()
        out_fd, in_fd = os.dup(1), os.dup(0)
        os.dup2(2, 1)
        null = os.open(os.devnull, os.O_RDONLY)
        os.dup2(null, 0)
        os.close(null)
        proto_in, proto_out = os.fdopen(in_fd, "rb"), os.fdopen(out_fd, "wb", buffering=0)
    except (OSError, AttributeError, ValueError):        # no real descriptors (an embedded interpreter, a test)
        proto_in, proto_out = sys.stdin.buffer, sys.stdout.buffer
    sys.stdout = sys.stderr
    return proto_in, proto_out


class _Lines:
    """the lines one side writes to the other in memory: put(bytes), iterated until close()"""

    def __init__(self):
        self._q: queue.Queue = queue.Queue()

    def put(self, line: bytes) -> None:
        self._q.put(line)

    def close(self) -> None:
        self._q.put(None)

    def __iter__(self):
        return self

    def __next__(self) -> bytes:
        line = self._q.get()
        if line is None:
            raise StopIteration
        return line


class ExtensionTest:
    """an Extension run the way the workshop runs it, for unit tests: no process, but the same peer: every message
    crosses as a line of JSON bytes, read by the loop run() reads stdin with. answers: what the extension's ext.call
    gets, by capability id, a value or fn(args) (raise ExtensionError in it for an error; any other exception is an
    error of the call too, code 1); a capability without one fails with -32601. The game's state layer in a test:
    wuxiankit.lab's FakeGame(t) answers lab.state.* / lab.sm.* and hands its records to what hears state:<prefix>.

        t = ExtensionTest(main.ext, setup=main.setup, options={"volume": 50}, answers={"sense.bags": {"free": 3}})
        t.call("say", {"text": "hi"})                  # its result; ExtensionError(message, code) when it failed
        t.call("say", {"text": "hi"}, caller={"by": "player", "app": "companion"}, deadline_ms=3000)
        t.next_event("said")                           # {source, data}; t.events has them all
        t.calls                                        # [{cap, args, chain?}] the extension called
        t.set_options({"volume": 20})                  # waits for its on_options handlers
        rid = t.start("long")                          # a call that goes on: t.cancel(rid), then t.result(rid)
        t.check_description()                          # the problems the workshop would find in its description
        t.wake("cocreate", items=[{"id": 7, "source": "cocreate", "kind": "snapshot"}])   # to its @ext.app function
        t.hear("bus:mail.arrived", {"node": 3})        # an item to its @ext.on functions: what they returned
        t.reports                                      # [{app, key, state, ...}] it told with ext.report, in order
        t.close()                                      # or: with ExtensionTest(...) as t:

    exited: None while the extension answers; 0 once its loop ended (shutdown, close), 1 after a failed initialize"""

    def __init__(self, ext: Extension, *, setup: Optional[Callable[[], Any]] = None, options: Optional[dict] = None,
                 answers: Optional[dict] = None, id: Optional[str] = None, timeout: float = 10.0):
        self.ext, self.timeout = ext, timeout
        self.id = id or ext.id or "test"
        self.options = dict(options or {})
        self.answers: dict = dict(answers or {})
        self.events: list = []                           # {source, data}, in order
        self.calls: list = []                            # {cap, args, chain?} the extension called
        self.reports: list = []                          # {app, key, state, ...} it told with ext.report, in order
        self.described: Optional[dict] = None            # the initialize answer
        self.exited: Optional[int] = None
        self._next_event = 0
        self._wakes = 0                                  # wake(): the seq of the last one
        self._answers: dict = {}
        self._read_all = False                           # every line the extension wrote was read
        self._cond = threading.Condition()
        self._ids = itertools.count(1)
        self._in = _Lines()                              # workshop -> extension
        self._out = _Lines()                             # extension -> workshop
        self._write = self._out.put
        ext._attach(self._write, setup)
        self._serving = threading.Thread(target=self._serve, daemon=True, name="wuxiankit-test-extension")
        self._thread = threading.Thread(target=self._workshop, daemon=True, name="wuxiankit-test-workshop")
        self._serving.start()
        self._thread.start()

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()

    # ---- the two ends

    def _serve(self) -> None:
        failed = True
        try:
            failed = self.ext._serve(self._in, self._write, grace=0)
        finally:
            with self._cond:
                self.exited = 1 if failed else 0
                self._cond.notify_all()
            self._out.close()

    def _workshop(self) -> None:
        for line in self._out:
            msg = json.loads(line.decode("utf-8"))
            method = msg.get("method")
            if method is None:
                with self._cond:
                    self._answers[msg.get("id")] = msg
                    self._cond.notify_all()
            elif method == "event":
                with self._cond:
                    self.events.append(msg.get("params"))
                    self._cond.notify_all()
            elif method == "report":
                with self._cond:
                    self.reports.append(msg.get("params"))
                    self._cond.notify_all()
            elif method == "call":
                self._answer(msg)
        with self._cond:
            self._read_all = True
            self._cond.notify_all()

    def _answer(self, msg: dict) -> None:
        p = msg.get("params") or {}
        cap, args = p.get("cap"), p.get("args") or {}
        with self._cond:
            self.calls.append(dict({"cap": cap, "args": args}, **({"chain": p["chain"]} if "chain" in p else {})))
        out = {"jsonrpc": "2.0", "id": msg.get("id")}
        if cap not in self.answers:
            out["error"] = _error_of(NO_CAPABILITY, f"no capability {cap} (ExtensionTest: give its answer in answers= "
                                                    f"or with answer())")
        else:
            a = self.answers[cap]
            try:
                out["result"] = a(args) if callable(a) else a
            except ExtensionError as e:
                out["error"] = _error_of(e.code, e.message, e.reason)
            except Exception as e:                       # (wuxiankit.lab's FakeGame: GameDown has the reason down)
                reason = getattr(e, "reason", None)
                out["error"] = _error_of(FAILED, f"{type(e).__name__}: {e}",
                                         reason if isinstance(reason, str) else None)
        self._in.put(_line(out))

    def answer(self, cap: str, value) -> None:
        """what the extension's ext.call(cap) gets from now on: a value or fn(args)"""
        self.answers[cap] = value

    def _await(self, mid, what: str, timeout: Optional[float] = None) -> dict:
        wait = self.timeout if timeout is None else timeout
        with self._cond:
            self._cond.wait_for(lambda: mid in self._answers or self._read_all, wait)
            if mid in self._answers:
                return self._answers.pop(mid)
            if self._read_all:
                raise AssertionError(f"{what}: the extension ended (exit code {self.exited}) without an answer")
            raise AssertionError(f"{what}: no answer in {wait:g} s")

    # ---- requests

    def post(self, method: str, params: Optional[dict] = None) -> int:
        """one request as the workshop sends it, not waited for: its id (for result)"""
        mid = next(self._ids)
        self._in.put(_line({"jsonrpc": "2.0", "id": mid, "method": method, "params": params or {}}))
        return mid

    def send(self, method: str, params: Optional[dict] = None, timeout: Optional[float] = None) -> dict:
        """one request as the workshop sends it; the extension's raw answer {jsonrpc, id, result | error}"""
        return self._await(self.post(method, params), method, timeout)

    def notify(self, method: str, params: Optional[dict] = None) -> None:
        """one notification as the workshop sends it"""
        self._in.put(_line({"jsonrpc": "2.0", "method": method, "params": params or {}}))

    def ping(self, timeout: Optional[float] = None) -> dict:
        """ping, as the workshop asks whether the extension still answers: {} (every line sent before was read by then)"""
        ans = self.send("ping", None, timeout)
        if "error" in ans:
            _raise(ans["error"])
        return ans.get("result")

    def initialize(self, options: Optional[dict] = None, protocol: Optional[dict] = None) -> dict:
        """initialize (call() does it first when it has not run): the extension's description; ExtensionError when
        setup failed or the protocol range (default: the one version this file speaks) leaves its version out"""
        if options is not None:
            self.options = dict(options)
        ans = self.send("initialize", {"protocol": protocol or {"min": PROTOCOL, "max": PROTOCOL}, "workshop": "test",
                                       "id": self.id, "options": self.options})
        if "error" in ans:
            _raise(ans["error"])
        self.described = ans["result"]
        wrong = self._driven()
        if wrong is not None:
            raise AssertionError(f"无限工坊 would not start this extension: {wrong['message']} ({wrong['hint']})")
        return self.described

    def _driven(self) -> Optional[dict]:
        """driven_problem of the apps initialize answered, against the extension's manifest (None without one)"""
        if not self.ext.manifest or not isinstance(self.described, dict):
            return None
        return driven_problem(self.ext.manifest, self.described.get("apps") or [], self.id)

    def check_description(self) -> list:
        """the problems [{level: "error" | "warning", where, message, hint}] the workshop finds in what initialize
        answered, and in the apps it answered against the manifest's (its extension_check lists the same); [] when
        there is none"""
        if self.described is None:
            try:
                self.initialize()
            except AssertionError:                       # (the apps: the problem below says it)
                pass
        problems = check_description(self.id, self.described)[1]
        wrong = self._driven()
        return problems + ([wrong] if wrong is not None else [])

    def start(self, name: str, args: Optional[dict] = None, *, caller: Optional[dict] = None,
              deadline_ms: Optional[float] = None) -> int:
        """a call that is not waited for: its id, for cancel(id) and result(id)"""
        if self.described is None:
            self.initialize()
        if name.startswith(self.id + "."):
            name = name[len(self.id) + 1:]
        params = {"name": name, "args": args if args is not None else {}, "caller": caller or {"by": "agent"}}
        if deadline_ms is not None:
            params["deadline_ms"] = deadline_ms
        return self.post("call", params)

    def cancel(self, rid: int) -> None:
        """cancel {id}, as the workshop sends it once it no longer waits for that call; back when the extension read
        it. result(rid) then raises ExtensionError code 3 as soon as the capability returned"""
        self.notify("cancel", {"id": rid})
        self.ping()

    def result(self, rid: int, timeout: Optional[float] = None) -> Any:
        """what the call `rid` answered: its result; ExtensionError(message, code) when it failed"""
        ans = self._await(rid, f"call {rid}", timeout)
        if "error" in ans:
            _raise(ans["error"])
        return ans.get("result")

    def call(self, name: str, args: Optional[dict] = None, *, caller: Optional[dict] = None,
             timeout: Optional[float] = None, deadline_ms: Optional[float] = None) -> Any:
        """a capability by its name (or full id): its result; ExtensionError(message, code) when it failed. caller:
        {by: "agent" | "extension" | "workshop" | "player", id?, app?, chain?} (default {by: "agent"})"""
        return self.result(self.start(name, args, caller=caller, deadline_ms=deadline_ms), timeout)

    def wake(self, app_id: str, data: Optional[dict] = None, **fields) -> Any:
        """a wake of the app app_id handed straight to its @ext.app function, in this thread: what it returns (what it
        raises comes out here). The wake is {app, seq, reason: "urgent", items: [], skipped: 0, after, next} with
        data and fields over it (next: the newest item's id, after: next minus the items): reason="open",
        status={...} is the wake after the workshop opened the app, reason="catchup" one for what was missed.
        Nothing is opened or asked of a daemon. initialize runs first when it has not; what the function told
        meanwhile (ext.report, a source's emit) is in reports and events when this returns. (The request itself, as
        the workshop sends it, is send("wake", {"app": ..., "wake": {...}}): it answers {} whatever the function
        did)"""
        fn = self.ext._apps.get(app_id)
        if fn is None:
            raise AssertionError(f"no @ext.app({app_id!r}) (it drives: {', '.join(sorted(self.ext._apps)) or 'none'})")
        if self.described is None:
            self.initialize()
        given = dict(data or {}, **fields)
        items = given.get("items") if isinstance(given.get("items"), list) else []
        ids = [_id(it.get("id")) for it in items if isinstance(it, dict)]
        ids = [i for i in ids if i is not None]
        nxt = max(ids) if ids else 0
        self._wakes += 1
        w = {"app": app_id, "seq": self._wakes, "reason": "urgent", "items": [], "skipped": 0,
             "after": max(0, nxt - len(items)), "next": nxt}
        w.update(given)
        try:
            return fn(w)
        finally:
            if self.exited is None:                      # every line it wrote meanwhile is read: reports, events
                self.ping()

    def hear(self, entry: str, data: Optional[dict] = None, *, item: Optional[dict] = None) -> list:
        """an item as 无限工坊 sends it while the extension runs (heard {entry, item}), handed straight to each @ext.on
        function that hears it, in this thread, in the order they were declared: what they return, a list (what one
        raises comes out here). The item is made from entry: {source, data (default {}), time} with topic and kind for
        game (game:combat.start: topic combat, kind combat.start), topic for bus, channel for chat, kind
        <source>.<what> for the rest (route:step: route.step; voice:said: voice.said); of the state tree's source it
        is a record of the cell at that path, data's fields its own (hear("state:sm.mail.collect.phase", {"seq": 7,
        "to": "running"}): {source, path, seq, to, time}); or give item (an entry with * needs one), which entry
        must hear. A function whose when does not hold is not called ([] when none is);
        AssertionError when no function's entries hear it at all. initialize runs first when it has not; what the
        functions told meanwhile (a source's emit) is in events when this returns. (The notification itself, as the
        workshop sends it: notify("heard", {"entry": ..., "item": {...}}), then settle())"""
        parts = hear_split(entry)
        if not parts:
            raise ValueError(f"hear: {entry!r} is no hear entry: {HEAR_HINT}")
        source, what = parts
        if item is None:
            if what == "*" or what.endswith(".*"):
                raise ValueError(f"hear: {entry} is a pattern: give the item it hears (item={{...}})")
            item = {"source": source}
            if source == "game":
                item.update(topic=what.split(".")[0], kind=what)
            elif source == "bus":
                item["topic"] = what
            elif source == "chat":
                item["channel"] = what
            elif source == STATE_SOURCE:                 # the state tree's: the record's fields are the item's own
                item.update(dict(data or {}), source=source, path=what)
            else:
                item["kind"] = f"{source}.{what}"
            if source != STATE_SOURCE:
                item["data"] = dict(data or {})
            item["time"] = round(time.time(), 3)
        else:
            item = json.loads(json.dumps(item))
            item.setdefault("source", source)
            if data is not None:
                item.setdefault("data", data)
            item.setdefault("time", round(time.time(), 3))
        if not hear_matches(what, source, item):
            raise AssertionError(f"hear: {entry} does not hear the item {item!r}")
        hearing = [h for h in self.ext._ons
                   if any(hear_matches(w, s, item) for _, s, w in h["entries"])]
        if not hearing:
            told = sorted({e for h in self.ext._ons for e, _, _ in h["entries"]})
            raise AssertionError(f"hear: no @ext.on function hears {entry} (they hear: {', '.join(told) or 'nothing'})")
        if self.described is None:
            self.initialize()
        out = []
        try:
            for h in hearing:
                if holds(h["when"], item):
                    out.append(h["fn"](json.loads(json.dumps(item))))
        finally:
            if self.exited is None:                      # every line it wrote meanwhile is read: events, calls
                self.ping()
        return out

    def set_options(self, options: dict) -> None:
        """the player changed the options (all of them): the options notification; waits for on_options"""
        if self.described is None:
            self.initialize()
        self.options = dict(options)
        self.notify("options", {"options": self.options})
        self.settle()

    def link_up(self, session: Optional[int] = None) -> None:
        """the workshop says the game can be told things again: the link notification; waits for on_link"""
        if self.described is None:
            self.initialize()
        self.notify("link", {"state": "up", "session": session})
        self.settle()

    def next_event(self, source: Optional[str] = None, timeout: Optional[float] = None) -> dict:
        """the next event (of this source) not given by next_event before, waiting for it; AssertionError after
        timeout seconds"""
        wait = self.timeout if timeout is None else timeout

        def find():
            for i in range(self._next_event, len(self.events)):
                if source is None or self.events[i].get("source") == source:
                    return i
            return None
        with self._cond:
            if not self._cond.wait_for(lambda: find() is not None, wait):
                raise AssertionError(f"no event{' from ' + source if source else ''} in {wait:g} s")
            i = find()
            self._next_event = i + 1
            return self.events[i]

    def settle(self, timeout: Optional[float] = None) -> None:
        """waits until the extension read every line sent so far and no capability, on_options handler or @ext.on
        function runs or has an item waiting"""
        wait = self.timeout if timeout is None else timeout
        if self.exited is None:
            self.ping(wait)
        if not self.ext._settle(wait):
            raise AssertionError(f"the extension is still busy after {wait:g} s")

    def shutdown(self) -> dict:
        """shutdown, as the workshop ends it: the answer"""
        ans = self.send("shutdown")
        self.close()
        return ans

    def close(self) -> None:
        self._in.close()                                 # stdin closed: the loop ends and detaches
        if threading.current_thread() is not self._serving:
            self._serving.join(self.timeout)
