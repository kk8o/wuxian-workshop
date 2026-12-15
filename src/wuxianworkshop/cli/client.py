"""The daemon's clients: state/daemon.json says where it listens, DaemonClient talks JSON over HTTP with the token
(standard library only, so `wuxian status` is quick), connect() starts the daemon detached when nothing answers: the
desktop program with its window hidden (`wuxian app --background`: its tray icon shows that it runs, and opening the
program later shows that window), or `wuxian serve` alone when there is no window to make (no pywebview / pystray, or
WUXIAN_HEADLESS=1).
Errors from the daemon come back as daemon.api.ApiError (status, code, message); no daemon at all is a ConnectionError,
DaemonGone when nothing listened at all (the request never reached a daemon).
"""
import importlib.util
import json
import os
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

from ..daemon.api import ApiError, read_daemon_json
from ..paths import logs_dir

START_TIMEOUT = 30.0         # the desktop program takes longer than `serve` to come up (WebView2, the tray)


START_WAIT = 200    # seconds a call of a local extension may wait for it to start (initialize: 180 s) on top of its own
LOAD_WAIT = 330     # seconds extension_load / extension_check may take: a start (180 s) and its tests (120 s)
PACK_WAIT = 180     # seconds a package may take: packing a folder, unpacking one (64 MB, 8000 files), a game addon
AGAIN = 180         # seconds more for an answer longer than one piece: the daemon has the rest poured, waits for
                    # the link while it is down (service.POUR_WAIT) and asks again for the segments that are missing
LOAD_MOST = 600     # seconds a load may take in the daemon however small its timeout_ms (service.MAX_TIMEOUT_MS: a big
                    # addon gets 5 s + 1 s per 2.5 KB), and its check and kept version before that
WHOLE_WAIT = 3600   # seconds a whole run's answer may take after its own result (16 MB is some 15 minutes; the daemon
                    # gives up by itself when nothing more comes)


class DaemonGone(ConnectionError):
    """the connection was refused: no daemon listens there (any more), so the request did nothing"""


class DaemonSlow(ConnectionError):
    """the daemon took the request but did not answer in time: it may still be doing it (not a daemon that is gone)"""


class DaemonClient:
    def __init__(self, info, timeout=30.0):
        self.info, self.timeout = info, timeout
        self.base = info.get("url", f"http://127.0.0.1:{info['port']}/").rstrip("/")
        self.token = info["token"]

    def request(self, method, path, body=None, params=None, timeout=None, raw=False, headers=None):
        """one request; the JSON answer as a dict (bytes with raw=True), ApiError for an error answer"""
        url = self.base + path + ("?" + urllib.parse.urlencode(params) if params else "")
        data = json.dumps(body).encode("utf-8") if body is not None else None
        headers = {"Authorization": f"Bearer {self.token}", "Accept": "application/json", **(headers or {})}
        if data is not None:
            headers["Content-Type"] = "application/json"
        req = urllib.request.Request(url, data=data, method=method, headers=headers)
        try:
            with urllib.request.urlopen(req, timeout=timeout or self.timeout) as resp:
                payload = resp.read()
        except urllib.error.HTTPError as e:
            payload = e.read()
            try:
                err = json.loads(payload)["error"]
                extra = {k: v for k, v in err.items() if k not in ("code", "message")}
                raise ApiError(e.code, err.get("code", "error"), err.get("message", str(e)), **extra) from None
            except (ValueError, KeyError, TypeError):
                raise ApiError(e.code, "http_error", f"{e.code} {e.reason}: {payload[:200]!r}") from None
        except (urllib.error.URLError, OSError) as e:
            reason = getattr(e, "reason", e)
            if isinstance(reason, TimeoutError):
                raise DaemonSlow(f"the daemon at {self.base} did not answer {method} {path} within "
                                 f"{timeout or self.timeout:.0f} s: it may still be at it (`wuxian logs`)") from None
            kind = DaemonGone if isinstance(reason, ConnectionRefusedError) else ConnectionError
            raise kind(f"cannot reach the daemon at {self.base}: {reason}") from None
        if raw:
            return payload
        return json.loads(payload) if payload else {}

    def get(self, path, **params):
        return self.request("GET", path, params={k: v for k, v in params.items() if v is not None})

    def post(self, path, timeout=None, **body):
        return self.request("POST", path, body=body, timeout=timeout)

    def get_bytes(self, path):
        return self.request("GET", path, raw=True)

    # the endpoints

    def status(self):
        return self.get("/api/status")

    def link(self, action, wait=0.0):
        return self.post("/api/link", action=action, wait=wait)

    def run(self, code, timeout_ms=10000, addon=None, whole=False):
        if whole:                    # the rest comes for as long as it keeps coming (service.run_whole)
            return self.post("/api/run", code=code, timeout_ms=timeout_ms, addon=addon, whole=True,
                             timeout=timeout_ms / 1000 + WHOLE_WAIT)
        return self.post("/api/run", code=code, timeout_ms=timeout_ms, addon=addon, timeout=timeout_ms / 1000 + 10)

    def load(self, target, mode=None, reset=True, timeout_ms=30000, check=True):
        # the daemon gives a big addon the time it takes (up to LOAD_MOST), whatever timeout_ms says: wait as long
        return self.post("/api/load", target=target, mode=mode, reset=reset, timeout_ms=timeout_ms, check=check,
                         timeout=max(timeout_ms / 1000, LOAD_MOST) + 60)

    def try_(self, code=None, slash=None, seconds=2, addon=None, snap=False, frame=None, events=None, timeout_ms=10000,
             snap_format=None):
        # snap_format: said only when given (a daemon before it reads no such field and answers a PNG)
        return self.post("/api/try", code=code, slash=slash, seconds=seconds, addon=addon, snap=snap, frame=frame,
                         events=events, timeout_ms=timeout_ms, timeout=seconds + timeout_ms / 1000 + 120,
                         **({"snap_format": snap_format} if snap_format else {}))

    def check(self, target, live=True):
        return self.post("/api/check", target=target, live=live, timeout=60)

    def watch(self, action="list", target=None):
        return self.post("/api/watch", action=action, target=target)

    def snap(self, region=None, max_width=1280, format=None):
        return self.post("/api/snap", region=region, max_width=max_width, **({"format": format} if format else {}))

    def trace(self, seconds=10, events=None, max_events=200, args=6):
        return self.post("/api/trace", seconds=seconds, events=events, max_events=max_events, args=args,
                         timeout=seconds + 120 + AGAIN)

    def inspect(self, target=None, mouse=False, depth=1, snap=False, snap_format=None):
        return self.post("/api/inspect", target=target, mouse=mouse, depth=depth, snap=snap, timeout=60 + AGAIN,
                         **({"snap_format": snap_format} if snap_format else {}))

    def api_scan(self, part, names=None):
        return self.post("/api/api_scan", part=part, names=names, timeout=180 + AGAIN)

    def verify(self, names, members=False):
        return self.post("/api/verify", names=names, members=members, timeout=60 + AGAIN)

    def addon_events(self, addon=None, topic=None, since=0, limit=100, wait=0):
        # topic: a name or a glob, or a list of them; a list of one goes as that one (a daemon before 0.9.13 reads no list)
        if isinstance(topic, (list, tuple)):
            topic = topic[0] if len(topic) == 1 else list(topic)
        return self.post("/api/addon_events", addon=addon, topic=topic, since=since, limit=limit, wait=wait,
                         timeout=wait + 30)

    def call_exposed(self, addon, name, args=None, timeout_ms=10000, shared=False, most=None):
        # shared: an ask of WuxianKit's view (daemon/kitcache.py), said only then; most: the bytes the answer may be
        # (not said: 16 MB, the most there is). timeout_ms is for the call's own result: the rest of a long answer
        # comes for as long as it keeps coming (service.call_exposed), so this waits as long as for a whole run,
        # unless most keeps the answer to what comes within seconds (256 KB: the MCP tool's)
        long = most is None or most > 256 * 1024
        return self.post("/api/call", addon=addon, name=name, args=args, timeout_ms=timeout_ms,
                         timeout=timeout_ms / 1000 + (WHOLE_WAIT if long else 30 + AGAIN),
                         **({"shared": True} if shared else {}), **({} if most is None else {"most": most}))

    def respond(self, request, data=None, timeout_ms=10000):
        return self.post("/api/respond", request=request, data=data, timeout_ms=timeout_ms, timeout=timeout_ms / 1000 + 30)

    def addon_api(self, addon=None, brief=False, shared=False):
        # shared: an ask of WuxianKit's view (daemon/kitcache.py), said only then (a daemon before it reads no such field)
        return self.post("/api/addon_api", addon=addon, timeout=60 + AGAIN, **({"brief": True} if brief else {}),
                         **({"shared": True} if shared else {}))

    def history(self, addon=None, vid=None, against="now"):
        return self.get("/api/history", addon=addon, id=vid, against=against)

    def checkpoint(self, addon, note=""):
        return self.post("/api/history", action="checkpoint", addon=addon, note=note, timeout=120)

    def restore(self, addon, vid):
        return self.post("/api/history", action="restore", addon=addon, id=vid, timeout=120)

    def reload(self, reason=""):
        return self.post("/api/reload", reason=reason)

    def say(self, text):
        return self.post("/api/say", text=text)

    def logs(self, since=0, limit=200, kinds=None, tail=False):
        return self.get("/api/logs", since=since, limit=limit, kinds=kinds, tail=1 if tail else None)

    def doctor(self, game_dir=None):
        return self.get("/api/doctor", game_dir=game_dir)

    def fix(self, fix, game_dir=None):
        return self.post("/api/fix", fix=fix, game_dir=game_dir, timeout=200)

    def addons(self, game_dir=None):
        return self.get("/api/addons", game_dir=game_dir)

    def errors(self, addon=None, limit=100, game_dir=None):
        return self.get("/api/errors", addon=addon, limit=limit, game_dir=game_dir)

    def install(self, game_dir=None, clean=True, mode=None):
        return self.post("/api/install", game_dir=game_dir, clean=clean, mode=mode, timeout=200)

    def settings(self, update=None):
        return self.post("/api/settings", **update) if update else self.get("/api/settings")

    def quit(self):
        return self.post("/api/quit")

    def new_addon(self, name, title=None, notes="", template="basic"):
        return self.post("/api/new_addon", name=name, title=title, notes=notes, template=template)

    # the local extensions (local/host.py): a start may wait for initialize (180 s), a load for that and the tests

    def local_extensions(self):
        return self.get("/api/local")

    def extension_add(self, path, replace=False):   # a folder, a manifest or a package (.zip); post(path=...) is the route
        body = dict(path=path, replace=True) if replace else dict(path=path)    # replace: over the version there
        return self.request("POST", "/api/local/add", body=body, timeout=PACK_WAIT)

    def extension_summary(self, id=None, path=None):
        body = {k: v for k, v in (("id", id), ("path", path)) if v is not None}
        return self.request("POST", "/api/local/summary", body=body, timeout=PACK_WAIT)

    def extension_remove(self, id):
        return self.post("/api/local/remove", id=id, timeout=60)

    def extension_load(self, id):
        return self.post("/api/local/load", id=id, timeout=LOAD_WAIT)

    def extension_stop(self, id):
        return self.post("/api/local/stop", id=id, timeout=60)

    def extension_wait(self, id, seconds=120):
        wait = seconds if isinstance(seconds, (int, float)) and not isinstance(seconds, bool) else 0
        return self.post("/api/local/wait", id=id, seconds=seconds, timeout=max(0, min(wait, 600)) + 60)

    def extension_set(self, id, enabled=None, options=None):
        return self.post("/api/local/set", id=id, enabled=enabled, options=options, timeout=60)

    def extension_check(self, id):
        return self.post("/api/local/check", id=id, timeout=LOAD_WAIT)

    def new_extension(self, id, title=None, folder=None, addon=None, where=None):
        more = {"addon": addon} if addon else {}       # said only when given (a daemon before it reads no such field)
        if where:
            more["where"] = where
        return self.post("/api/local/new", id=id, title=title, folder=folder, timeout=60, **more)

    def extension_pack(self, id, to=None):
        return self.post("/api/local/pack", id=id, timeout=PACK_WAIT, **({"to": to} if to else {}))

    def extension_install(self, id, replace=None):       # replace: [{folder, there}], the folders in AddOns to replace
        return self.post("/api/local/install", id=id, timeout=PACK_WAIT, **({"replace": replace} if replace else {}))

    def extension_logs(self, id, since=0, limit=200):
        return self.get("/api/local/logs", id=id, since=since, limit=limit)

    def kit_table(self, etag=None, refresh=False):
        """the daemon's shared WuxianKit table (mcp/kit_shared.py); None while it is still `etag` (304). refresh: the
        daemon's view asks the game first"""
        try:
            return self.request("GET", "/api/kit/table", params={"refresh": 1} if refresh else None,
                                headers={"If-None-Match": f'"{etag}"'} if etag else None)
        except ApiError as e:
            if e.status == 304:
                return None
            raise

    def kit_docs(self, extension=None, skill=None, arguments=None):
        return self.post("/api/kit/docs", extension=extension, skill=skill, arguments=arguments)

    def kit_prompt(self, name, arguments=None):
        return self.post("/api/kit/prompt", name=name, arguments=arguments)

    def local_manifest(self):
        return self.get("/api/local/manifest")

    def local_call(self, cap, args=None, timeout_ms=None, caller=None):
        wait = 600 + START_WAIT        # the daemon times the call out itself: timeout_ms when given, else the capability's own
        return self.post("/api/local/call", cap=cap, args=args, timeout_ms=timeout_ms, caller=caller, timeout=wait)

    def reactions(self):
        return self.get("/api/reactions")

    def reaction_set(self, spec):
        return self.request("POST", "/api/reactions/set", body=spec, timeout=60)

    def reaction_clear(self, id=None, owner=None):
        return self.post("/api/reactions/clear", id=id, owner=owner)

    def update(self, action=None, background=False):
        if action is None:
            return self.get("/api/update")
        return self.post("/api/update", action=action, background=background, timeout=60)

    def events(self, since=0, kinds=None, timeout=60.0):
        """the SSE stream /api/events as (event, data) pairs; the daemon sends a status every 2 s, so a silence
        longer than timeout means it is gone"""
        params = dict(token=self.token, since=since)
        if kinds:
            params["kinds"] = kinds
        req = urllib.request.Request(f"{self.base}/api/events?{urllib.parse.urlencode(params)}",
                                     headers={"Accept": "text/event-stream"})
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                event, data = None, []
                for raw in resp:
                    line = raw.decode("utf-8", "replace").rstrip("\r\n")
                    if not line:
                        if data:
                            yield event or "message", json.loads("\n".join(data))
                        event, data = None, []
                        continue
                    if line.startswith(":"):
                        continue
                    field, _, value = line.partition(":")
                    value = value[1:] if value.startswith(" ") else value
                    if field == "event":
                        event = value
                    elif field == "data":
                        data.append(value)
        except urllib.error.HTTPError as e:
            raise ApiError(e.code, "http_error", f"{e.code} {e.reason}") from None
        except (urllib.error.URLError, OSError) as e:
            raise ConnectionError(f"the event stream from {self.base} ended: {getattr(e, 'reason', e)}") from None


def self_command():
    """how to start this program again: the frozen exe, or this interpreter with the package"""
    if getattr(sys, "frozen", False):
        return [sys.executable]
    return [sys.executable, "-m", "wuxianworkshop.cli.main"]


def background_command():
    """the sub-command that runs the daemon in the background: the desktop program with its window hidden, or `serve`
    when it cannot make a window"""
    if os.environ.get("WUXIAN_HEADLESS") != "1" and all(importlib.util.find_spec(m) for m in ("webview", "pystray")):
        return ["app", "--background"]
    return ["serve"]


CREATE_BREAKAWAY_FROM_JOB = 0x01000000
DAEMON_LOG_MAX = 5 * 1024 * 1024    # daemon.log's size past which a new daemon starts a new one (the old one: .1)


def daemon_log():
    """logs/daemon.log for a daemon about to start: past DAEMON_LOG_MAX it becomes daemon.log.1 first (the one before
    goes). A running daemon holds it open, so it is rotated only here; one that cannot be renamed is written on"""
    path = logs_dir() / "daemon.log"
    try:
        if path.stat().st_size > DAEMON_LOG_MAX:
            os.replace(path, path.with_name(path.name + ".1"))
    except OSError:                                  # none yet, or another daemon has it open
        pass
    return path


def spawn_daemon(args=()):
    """the daemon as a detached process (no console, survives this one); its output goes to logs/daemon.log.
    An MCP host may run `wuxian mcp` in a job object that kills every process in it when the host lets go of the
    server (the Python MCP SDK does: KILL_ON_JOB_CLOSE): the daemon asks to leave that job, so that it outlives the
    agent's session; a job that does not allow it keeps the daemon (it then stops with the server). Node hosts (Claude
    Code, Cursor) let grandchildren leave their job silently."""
    out = open(daemon_log(), "ab")
    flags = getattr(subprocess, "DETACHED_PROCESS", 0) | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
    command = self_command() + background_command() + list(args)
    try:
        if sys.platform == "win32":
            try:
                return subprocess.Popen(command, stdin=subprocess.DEVNULL, stdout=out, stderr=out, close_fds=True,
                                        creationflags=flags | CREATE_BREAKAWAY_FROM_JOB)
            except PermissionError:                  # in a job that does not allow breaking away
                pass
        return subprocess.Popen(command, stdin=subprocess.DEVNULL, stdout=out, stderr=out, creationflags=flags,
                                close_fds=True)
    finally:
        out.close()


def probe(info, timeout=3.0):
    """a client of the daemon daemon.json describes, if it answers; else None"""
    if not info:
        return None
    client = DaemonClient(info)
    try:
        client.request("GET", "/api/status", timeout=timeout)
    except (ConnectionError, ApiError):
        return None
    return client


def reconnect(client, timeout=3.0):
    """the client to go on with after `client` could not reach its daemon or was refused (401): `client` itself when
    daemon.json still describes its daemon and that answers, a new client when another daemon runs now (after a
    restart: a new port and token, and a journal whose ids start again), None when none answers. It never starts one
    (`wuxian listen` waits with it for the daemon to come back)"""
    fresh = probe(read_daemon_json(), timeout)
    if fresh is None:
        return None
    return client if (fresh.base, fresh.token) == (client.base, client.token) else fresh


def connect(start=True, timeout=START_TIMEOUT, log=None, serve_args=()):
    """a client of the running daemon; with start, the daemon is started (detached) when none answers"""
    log = log or (lambda text: None)
    client = probe(read_daemon_json())
    if client is not None:
        return client
    if not start:
        raise ConnectionError("the daemon is not running (start it with `wuxian serve`, or `wuxian` for the window)")
    command = background_command()
    log(f"the daemon is not running: starting `wuxian {' '.join(command)}`")
    t0 = time.time()
    proc = spawn_daemon(serve_args)
    while time.time() - t0 < timeout:
        info = read_daemon_json()
        if info is not None and info.get("started", 0) >= t0 - 2:     # fresh, not left behind by a dead daemon
            client = probe(info)
            if client is not None:
                log(f"daemon up at {client.base} (pid {info.get('pid')})")
                return client
        if proc.poll() is not None:                                   # it ended: maybe another instance won the race
            client = probe(read_daemon_json())
            if client is not None:
                return client
            raise ConnectionError(f"`wuxian {' '.join(command)}` exited with code {proc.returncode} before it listened "
                                  f"(see {logs_dir() / 'daemon.log'})")
        time.sleep(0.15)
    raise ConnectionError(f"the daemon did not come up within {timeout:.0f} s (see {logs_dir() / 'daemon.log'})")
