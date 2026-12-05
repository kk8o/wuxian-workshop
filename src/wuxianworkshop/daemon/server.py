r"""The daemon: the local HTTP interface (the routes below) on 127.0.0.1, one instance per user.

    wuxian serve [--mode developer|player] [--capture gdi|wgc] [--game "<client folder>"] [--rate 0.05] [--ping-every 10]

start() runs it inside another program (the shell, `wuxian` without arguments) and returns a DaemonHandle; main() is
`wuxian serve`. One instance per user: the named mutex Local\WuxianWorkshop (a second start() raises AlreadyRunning).
The running one's address and token are in state/daemon.json (read_daemon_json), written once the port is bound and
removed on exit.
Threads: uvicorn with its asyncio loop on one thread (the Starlette app: the routes here, the MCP server at /mcp), the
Companion on the worker thread (companion.CompanionLoop); service.Service hands the requests across and holds the
Journal (the log ring, logs/debug.log).
Every /api/* request and /mcp needs `Authorization: Bearer <token>` (GET requests, SSE among them, may use ?token=), a
Host of 127.0.0.1:<port> or localhost:<port>, and no Origin header or the same origin; /api/session gives the token to
the page served at / (same checks, no token). Errors are {"error": {"code", "message"}} with a 4xx / 5xx status.
"""
import argparse
import asyncio
import contextlib
import importlib.util
import json
import os
import re
import secrets
import socket
import sys
import threading
import time
from urllib.parse import parse_qs

import uvicorn
from starlette.applications import Starlette
from starlette.datastructures import Headers
from starlette.responses import FileResponse, JSONResponse, PlainTextResponse, Response, StreamingResponse
from starlette.routing import Mount, Route
from starlette.staticfiles import NotModifiedResponse, StaticFiles

from .. import __version__
from ..core.game import addons_dir, is_client, isolated
from ..paths import daemon_file, logs_dir, settings_file, snaps_dir, ui_static_dir
from .api import ApiError, read_daemon_json, retry_shared  # noqa: F401  (read_daemon_json is this module's interface too)
from .companion import CompanionLoop, installed_at
from .instance import ERROR_ALREADY_EXISTS, MUTEX, SingleInstance, instance_mutex  # noqa: F401  (this module's too)
from .journal import Journal
from .service import Service

SNAP_NAME = re.compile(r"^[\w.-]+\.(png|jpg)\Z")
SNAP_TYPES = {"png": "image/png", "jpg": "image/jpeg"}
STATUS_EVERY = 2.0                 # seconds between the status events of /api/events, whether entries come or not
STARTUP_WAIT = 15.0
MCP_AFTER = 4.0                    # seconds the App's daemon waits to build its MCP server: the window and its page first
LOCAL_CHANGED = {"kind": "local"}         # what /api/events queues when the local extensions changed: `event: local`
LOCAL_GAP = 0.5               # seconds between two `event: local` of a stream at least: a burst of changes is one listing
                              # (each listing reads every extension's row)
UI_TYPES = {".html": "text/html", ".js": "text/javascript", ".css": "text/css", ".svg": "image/svg+xml",
            ".png": "image/png", ".ico": "image/x-icon", ".woff2": "font/woff2", ".txt": "text/plain"}


class AlreadyRunning(RuntimeError):
    """another daemon holds the mutex; info is its daemon.json (None when it has not written one yet)"""

    def __init__(self, info):
        super().__init__("the daemon is already running" + (f" at {info.get('url')} (pid {info.get('pid')})" if info else ""))
        self.info = info


class UiFiles(StaticFiles):
    """the page's files, revalidated on every load (their ETag / Last-Modified make that cheap): after an update of the
    program the window must not go on with the previous version's script or styles from the WebView2 cache. Their types
    come from UI_TYPES: mimetypes reads the Windows registry at its first use (40 ms on the server's loop, the page's
    other requests waiting), and a registry may say text/plain for .js. The page is the App's window and never a frame:
    a page of the web that drew it under its own buttons could have the player click 批准 without seeing it"""

    def file_response(self, full_path, stat_result, scope, status_code=200):
        response = FileResponse(full_path, status_code=status_code, stat_result=stat_result,
                                media_type=UI_TYPES.get(os.path.splitext(full_path)[1].lower()))
        if self.is_not_modified(response.headers, Headers(scope=scope)):
            response = NotModifiedResponse(response.headers)
        response.headers["Cache-Control"] = "no-cache"
        response.headers["X-Frame-Options"] = "DENY"
        response.headers["Content-Security-Policy"] = "frame-ancestors 'none'"
        return response


REPLACE_WAITS = (0.01, 0.02, 0.05, 0.1, 0.2, 0.5, 1.0)     # seconds between tries of a replace / delete a reader holds off


def write_daemon_json(info):
    """daemon.json replaced whole. A client that reads it just then (one waiting for this daemon to start reads it every
    few milliseconds) holds the replace off for a moment, so it is tried again (retry_shared). Tried once, such a write
    failed: the daemon's start with it, or after a failed MCP build daemon.json kept naming /mcp. One that fails for
    good takes its .tmp with it"""
    path = daemon_file()
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(info, indent=1), encoding="utf-8")
    try:
        retry_shared(lambda: os.replace(tmp, path), REPLACE_WAITS)
    except OSError:
        tmp.unlink(missing_ok=True)
        raise


def remove_daemon_json(pid):
    """our daemon.json, not one a later instance wrote; a client reading it just then holds the delete off for a moment
    (left there, it named a daemon that had exited)"""
    info = read_daemon_json()
    if info is not None and info.get("pid") == pid:
        try:
            retry_shared(lambda: daemon_file().unlink(missing_ok=True), REPLACE_WAITS)
        except OSError:
            pass


class Access:
    """the checks on /api/* and /mcp: Host, Origin, the token"""

    def __init__(self, token, host="127.0.0.1"):
        self.token, self.host, self.port = token, host, None
        self.hosts = self.origins = frozenset()

    def bind(self, port):
        self.port = port
        self.hosts = frozenset({f"{self.host}:{port}", f"localhost:{port}"})
        self.origins = frozenset(f"http://{h}" for h in self.hosts)

    def check(self, scope):
        """None when the request may pass, else (status, code, message)"""
        headers = Headers(scope=scope)
        if headers.get("host", "") not in self.hosts:
            return 403, "bad_host", f"the Host header must be {self.host}:{self.port} or localhost:{self.port}"
        origin = headers.get("origin")
        if origin and origin.rstrip("/") not in self.origins:
            return 403, "bad_origin", "requests from another origin are not accepted"
        if scope["path"] == "/api/session":
            return None
        token = None
        auth = headers.get("authorization", "")
        if auth[:7].lower() == "bearer ":
            token = auth[7:].strip()
        elif scope["type"] == "websocket" or scope.get("method") == "GET":
            token = (parse_qs(scope.get("query_string", b"").decode("latin-1")).get("token") or [None])[0]
        if not token or not secrets.compare_digest(token, self.token):
            return 401, "unauthorized", "Authorization: Bearer <token> is needed (the token is in state/daemon.json)"
        return None


class Guard:
    """ASGI middleware: Access.check on /api/* and /mcp; the page at / and its files pass"""

    def __init__(self, app, access):
        self.app, self.access = app, access

    async def __call__(self, scope, receive, send):
        path = scope.get("path", "")
        if scope["type"] not in ("http", "websocket") or not (path.startswith("/api/") or path == "/mcp"):
            return await self.app(scope, receive, send)
        denied = self.access.check(scope)
        if denied is None:
            return await self.app(scope, receive, send)
        status, code, message = denied
        if scope["type"] == "websocket":
            return await send({"type": "websocket.close", "code": 1008})
        headers = {"WWW-Authenticate": "Bearer"} if status == 401 else None
        await JSONResponse({"error": {"code": code, "message": message}}, status_code=status, headers=headers)(scope, receive, send)


def sse(event, data):
    return f"event: {event}\ndata: {json.dumps(data, ensure_ascii=False)}\n\n"


def mcp_off():
    """why the daemon has no MCP server (the mcp package is not installed), None when it has one"""
    try:
        return None if importlib.util.find_spec("mcp") is not None else "MCP is off: No module named 'mcp'"
    except (ImportError, ValueError) as e:
        return f"MCP is off: {e}"


class LazyMcp:
    """the MCP server at /mcp, built once the daemon listens: importing the mcp package (the pydantic models of two
    protocol versions) took 1.2 s of the daemon's 1.6 s start, and the App's window waited for it to load its page.
    start() builds it on a thread of its own, after a while or at the first request; run(), the lifespan's task,
    keeps its session manager going on the server's loop. A request waits until it runs. on_off() when the build
    fails (a broken mcp package): the daemon stops naming /mcp"""

    def __init__(self, service, on_off=None):
        self.service, self.on_off = service, on_off
        self.mcp = self.endpoint = self.error = self.loop = None
        self.wanted = threading.Event()               # a request has come: build now
        self.built = asyncio.Event()                  # these three on the server's loop: build() has ended, well or not
        self.ready = asyncio.Event()                  # the session manager runs, or never will
        self.stopping = asyncio.Event()

    def start(self, after):
        def build_later():
            self.wanted.wait(after)
            self.build()
        threading.Thread(target=build_later, name="wuxian-mcp", daemon=True).start()

    def build(self):
        try:
            from mcp.server.streamable_http_manager import StreamableHTTPASGIApp
            from mcp.server.transport_security import TransportSecuritySettings
            from ..mcp.server import build_server
            mcp = build_server(self.service)
            mcp.streamable_http_app(streamable_http_path="/mcp",       # makes the session manager; Guard does Host / Origin
                                    transport_security=TransportSecuritySettings(enable_dns_rebinding_protection=False))
            self.mcp, self.endpoint = mcp, StreamableHTTPASGIApp(mcp.session_manager)
            self.service.local_mcp = mcp           # its connections and tools count in the 扩展 page's Agent 接入
        except Exception as e:                     # a broken mcp package among others: the daemon goes on without it
            self.error = f"MCP is off: {e}"
            self.service.journal.add("INFO", self.error)
        finally:                                   # also after what no except takes (a SystemExit in an import)
            if self.endpoint is None and self.error is None:
                self.error = "MCP is off: its build did not finish"
            try:
                self.loop.call_soon_threadsafe(self.built.set)
            except RuntimeError:                   # the loop has closed: the daemon stopped meanwhile
                pass
            if self.endpoint is None and self.on_off is not None:
                self.on_off()

    async def run(self):
        try:
            await self.built.wait()
            if self.endpoint is not None and not self.stopping.is_set():
                async with self.mcp.session_manager.run():
                    self.ready.set()
                    await self.stopping.wait()
        finally:
            self.ready.set()

    async def __call__(self, scope, receive, send):
        self.wanted.set()
        await self.ready.wait()
        if self.endpoint is None or self.stopping.is_set():
            message = self.error or "the daemon is stopping"
            return await JSONResponse({"error": {"code": "mcp_off", "message": message}}, status_code=503)(scope, receive, send)
        await self.endpoint(scope, receive, send)


def make_app(service, access, handle, mcp=None):
    """the Starlette application: the routes of the API, SSE, the MCP endpoint (a LazyMcp), the page at /"""

    def api(fn):
        async def endpoint(request):
            try:
                result = await fn(request)
                # made here: a value JSON cannot carry (NaN, a lone surrogate) is an error said like any other
                return result if isinstance(result, Response) else JSONResponse(result)
            except ApiError as e:
                return JSONResponse(e.body(), status_code=e.status)
            except Exception as e:                   # a bug: say so instead of a bare 500
                service.journal.add("INFO", f"daemon error on {request.method} {request.url.path}: {e!r}")
                return JSONResponse({"error": {"code": "internal", "message": f"{type(e).__name__}: {e!r}"[:2000]}},
                                    status_code=500)
        return endpoint

    async def body_of(request):
        raw = await request.body()
        if not raw:
            return {}
        try:
            data = json.loads(raw)
        except ValueError:
            raise ApiError(400, "bad_json", "the request body must be JSON") from None
        if not isinstance(data, dict):
            raise ApiError(400, "bad_json", "the request body must be a JSON object")
        return data

    async def until_gone(request, coro):
        """coro's result (the request's body was read); cancelled when the client goes first: nobody waits for it"""
        async def gone():
            while (await request.receive()).get("type") != "http.disconnect":
                pass
        work, left = asyncio.ensure_future(coro), asyncio.ensure_future(gone())
        try:
            await asyncio.wait({work, left}, return_when=asyncio.FIRST_COMPLETED)
        except asyncio.CancelledError:
            work.cancel()
            raise
        finally:
            left.cancel()
        if not work.done():
            work.cancel()
            await asyncio.wait({work})
            raise ApiError(499, "cancelled", "the caller went before the answer")
        return work.result()

    def int_param(request, name, default):
        value = request.query_params.get(name)
        if value in (None, ""):
            return default
        try:
            return int(value)
        except ValueError:
            raise ApiError(400, "bad_request", f"{name}: an integer") from None

    @api
    async def status(request):
        return await service.status()

    @api
    async def link_(request):
        b = await body_of(request)
        return await service.link_action(b.get("action"), b.get("wait", 0.0))

    @api
    async def run(request):
        b = await body_of(request)
        whole = b.get("whole", False)
        if whole not in (True, False, None):
            raise ApiError(400, "bad_request", "whole: true (the whole first value, however long) or false")
        if whole:
            return await service.run_whole(b.get("code"), b.get("timeout_ms", 10000), b.get("addon"))
        return await service.run(b.get("code"), b.get("timeout_ms", 10000), b.get("addon"))

    @api
    async def load(request):
        b = await body_of(request)
        return await service.load(b.get("target"), b.get("mode"), b.get("reset", True), b.get("timeout_ms", 30000),
                                  b.get("check", True) is not False)

    @api
    async def watch(request):
        b = await body_of(request)
        return await service.watch(b.get("action", "list"), b.get("target"))

    @api
    async def snap(request):
        b = await body_of(request)
        return await service.snap(b.get("region"), b.get("max_width", 1280), b.get("format"))

    @api
    async def snaps(request):
        name = request.path_params["name"]
        path = snaps_dir() / name
        m = SNAP_NAME.match(name)
        if not m or not path.is_file():
            raise ApiError(404, "not_found", f"no snap named {name}")
        return FileResponse(str(path), media_type=SNAP_TYPES[m[1]])

    @api
    async def reload(request):
        b = await body_of(request)
        return await service.reload(b.get("reason", ""))

    @api
    async def say(request):
        b = await body_of(request)
        return await service.say(b.get("text"))

    def bool_param(request, name):
        return (request.query_params.get(name) or "").strip().lower() in ("1", "true", "yes", "on")

    @api
    async def logs(request):
        return await service.logs(int_param(request, "since", 0), int_param(request, "limit", 200),
                                  request.query_params.get("kinds"), bool_param(request, "tail"))

    @api
    async def events(request):
        """SSE: the log entries from ?since= on as `event: log`, the status every 2 s as `event: status`, and
        `event: local` {revision, extensions: [row]} whenever the local extensions changed (one added, removed, started,
        stopped, ended, or described anew)"""
        since = int_param(request, "since", 0)
        kinds = request.query_params.get("kinds")
        kinds = {k.strip().upper() for k in kinds.split(",") if k.strip()} if kinds else None
        loop = asyncio.get_running_loop()
        queue = asyncio.Queue(maxsize=1000)

        def push(entry):
            if kinds and entry is not LOCAL_CHANGED and entry["kind"] not in kinds:
                return
            if queue.full():                       # a slow reader loses its oldest entries, nobody else waits
                try:
                    queue.get_nowait()
                except asyncio.QueueEmpty:
                    pass
            queue.put_nowait(entry)

        unsubscribe = service.journal.subscribe(loop, push)
        unsubscribe_local = service.local.subscribe(loop, lambda: push(LOCAL_CHANGED))

        async def stream():
            last = since - 1
            try:
                yield "retry: 2000\n\n"
                entries, _, truncated = service.journal.since(since, limit=2000, kinds=kinds)
                if truncated:
                    yield sse("truncated", {"since": since})
                for e in entries:
                    last = e["id"]
                    yield sse("log", e)
                yield sse("status", await service.status())
                status_due = loop.time() + STATUS_EVERY
                local_owed, local_at = False, -LOCAL_GAP
                while True:
                    # the status goes every STATUS_EVERY seconds also while entries keep coming: a chatty addon must not
                    # leave the page's status bar behind
                    due = min(status_due, local_at + LOCAL_GAP) if local_owed else status_due
                    try:
                        entry = await asyncio.wait_for(queue.get(), max(0.0, due - loop.time()))
                    except asyncio.TimeoutError:
                        entry = None
                    if loop.time() >= status_due:
                        status_due = loop.time() + STATUS_EVERY
                        yield sse("status", await service.status())
                    while entry is not None:
                        if entry is LOCAL_CHANGED:
                            local_owed = True          # one listing for all of them, below
                        elif entry["id"] > last:       # not one the backlog above already carried
                            last = entry["id"]
                            yield sse("log", entry)
                        try:
                            entry = queue.get_nowait()
                        except asyncio.QueueEmpty:
                            break
                    if local_owed and loop.time() >= local_at + LOCAL_GAP:
                        local_owed, local_at = False, loop.time()
                        yield sse("local", await service.local_extensions())
            finally:
                unsubscribe()
                unsubscribe_local()

        return StreamingResponse(stream(), media_type="text/event-stream",
                                 headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})

    @api
    async def doctor(request):
        return await service.doctor(request.query_params.get("game_dir"))

    @api
    async def fix(request):
        b = await body_of(request)
        return await service.fix(b.get("fix"), b.get("game_dir"))

    @api
    async def addons(request):
        return await service.addons(request.query_params.get("game_dir") or None)

    @api
    async def made_(request):                        # the App's Agent 插件 (only the App removes: no MCP tool, no command)
        if request.method != "POST":
            return await service.made_addons()
        b = await body_of(request)
        action = b.get("action")
        if action == "remove":
            return await service.made_remove(b.get("addon"))
        if action == "restore":
            return await service.made_restore(b.get("id"))
        raise ApiError(400, "bad_request", 'action: "remove" or "restore"')

    @api
    async def errors(request):
        return await service.errors(request.query_params.get("addon") or None, int_param(request, "limit", 100),
                                    request.query_params.get("game_dir") or None)

    @api
    async def install(request):
        b = await body_of(request)
        return await service.install(b.get("game_dir"), b.get("clean", True), b.get("mode"))

    @api
    async def apidocs_(request):
        p = request.query_params
        return await service.apidocs(p.get("q"), p.get("kind"), int_param(request, "limit", 20), p.get("name"),
                                     p.get("manual") if "manual" in p else None, p.get("call"), p.get("lang"),
                                     "systems" in p, p.get("system"), int_param(request, "offset", 0))

    @api
    async def reveal(request):
        return await service.reveal((await body_of(request)).get("name"))

    @api
    async def new_addon(request):
        b = await body_of(request)
        return await service.new_addon(b.get("name"), b.get("title"), b.get("notes") or "", b.get("template") or "basic")

    @api
    async def update(request):
        if request.method != "POST":
            return await service.update()
        body = await body_of(request)
        action = body.get("action")
        if action != "apply":
            return await service.update(action)
        u = service.updater
        # the package is hashed first (some tens of MB); Update.exe then waits for this process to end
        if u is None or not await asyncio.to_thread(u.apply_on_exit, bool(body.get("background"))):
            raise ApiError(409, "not_ready", (u and u.status()["error"]) or "no downloaded update to apply")
        service.journal.add("INFO", "update: the program stops now; Velopack puts the new version in place and starts it")
        handle.request_stop(delay=0.5)
        return dict(u.status(), restarting=True)

    @api
    async def quit_(request):
        service.journal.add("INFO", "quit requested through the API")
        handle.request_stop()
        return {"bye": True}

    @api
    async def session(request):
        return {"token": access.token, "port": access.port, "url": handle.url, "mcp_url": handle.mcp_url,
                "version": __version__}

    @api
    async def show(request):
        return {"shown": handle.show()}

    @api
    async def settings(request):
        return await service.settings(await body_of(request) if request.method == "POST" else None)

    @api
    async def trace(request):
        b = await body_of(request)
        return await service.trace(b.get("seconds", 10), b.get("events"), b.get("max_events", 200), b.get("args", 6))

    @api
    async def inspect(request):
        b = await body_of(request)
        return await service.inspect(b.get("target"), bool(b.get("mouse")), b.get("depth", 1), bool(b.get("snap")),
                                     b.get("snap_format"))

    @api
    async def api_scan(request):
        b = await body_of(request)
        return await service.api_scan(b.get("part"), b.get("names"))

    @api
    async def verify(request):
        b = await body_of(request)
        return await service.verify(b.get("names"), b.get("members") is True)

    @api
    async def addon_events(request):
        b = await body_of(request)
        return await service.addon_events(b.get("addon"), b.get("topic"), b.get("since", 0), b.get("limit", 100),
                                          b.get("wait", 0))

    @api
    async def call_(request):
        b = await body_of(request)
        return await service.call_exposed(b.get("addon"), b.get("name"), b.get("args"), b.get("timeout_ms", 10000),
                                          shared=b.get("shared") is True, most=b.get("most"))

    @api
    async def respond(request):
        b = await body_of(request)
        return await service.respond(b.get("request"), b.get("data"), b.get("timeout_ms", 10000))

    @api
    async def addon_api(request):
        b = await body_of(request)
        return await service.addon_api(b.get("addon"), b.get("brief") is True, shared=b.get("shared") is True)

    @api
    async def agents_(request):
        if request.method != "POST":
            return await service.agents(server=request.query_params.get("server") or None)
        b = await body_of(request)
        return await service.agents(b.get("action"), b.get("host"), b.get("server"))

    @api
    async def try_(request):
        b = await body_of(request)
        return await service.try_(b.get("code"), b.get("slash"), b.get("seconds", 2), b.get("addon"), bool(b.get("snap")),
                                  b.get("frame"), b.get("events"), b.get("timeout_ms", 10000), b.get("snap_format"))

    @api
    async def check(request):
        b = await body_of(request)
        return await service.check(b.get("target"), b.get("live", True) is not False)

    @api
    async def extensions_(request):
        if request.method != "POST":
            return await service.extensions(request.query_params.get("refresh") in ("1", "true"))
        b = await body_of(request)
        return await service.extension(b.get("action"), b.get("id"))

    @api
    async def agent_access(request):
        return await service.agent_access(request.query_params.get("refresh") in ("1", "true"))

    @api
    async def kit_apps(request):
        return await service.kit_apps(request.query_params.get("refresh") in ("1", "true"))

    @api
    async def lab(request):
        """WuxianKit's lab modules for the 设置 page (daemon/lab.py): read only, there is no POST"""
        return await service.lab(request.query_params.get("refresh") in ("1", "true"))

    @api
    async def mcp_report(request):
        return service.mcp_report(await body_of(request))

    @api
    async def kit_table(request):
        """the shared WuxianKit table (mcp/kit_shared.py): 304 while If-None-Match names its etag"""
        etag = (request.headers.get("if-none-match") or "").strip().removeprefix("W/").strip('"') or None
        wire = await service.access.kit_table(etag, request.query_params.get("refresh") in ("1", "true"))
        if wire is None:
            return Response(status_code=304, headers={"ETag": f'"{etag}"'})
        return JSONResponse(wire, headers={"ETag": f'"{wire["etag"]}"'})

    @api
    async def kit_docs_(request):
        b = await body_of(request)
        return await service.access.kit_docs(b.get("extension"), b.get("skill"), b.get("arguments"))

    @api
    async def kit_prompt(request):
        b = await body_of(request)
        return await service.access.kit_prompt(b.get("name"), b.get("arguments"))

    @api
    async def local_(request):
        return await service.local_extensions()

    @api
    async def local_add(request):
        b = await body_of(request)
        return await service.extension_add(b.get("path"), b.get("replace") is True, b.get("sha256"))

    @api
    async def local_summary(request):                # GET ?id= / ?path= (the App's read) or POST {id?, path?}
        b = request.query_params if request.method == "GET" else await body_of(request)
        return await service.extension_summary(b.get("id"), b.get("path"))

    @api
    async def local_remove(request):
        return await service.extension_remove((await body_of(request)).get("id"))

    @api
    async def local_load(request):
        return await service.extension_load((await body_of(request)).get("id"))

    @api
    async def local_stop(request):
        return await service.extension_stop((await body_of(request)).get("id"))

    @api
    async def local_wait(request):
        b = await body_of(request)
        # a caller that goes (the connection closed) ends the wait
        return await until_gone(request, service.extension_wait(b.get("id"), b.get("seconds", 120)))

    @api
    async def local_set(request):
        b = await body_of(request)
        return await service.extension_set(b.get("id"), b.get("enabled"), b.get("options"))

    @api
    async def local_approve(request):
        b = await body_of(request)                   # fingerprint: what the page showed (the App always sends it)
        return await service.extension_approve(b.get("id"), b.get("fingerprint"))

    @api
    async def local_check(request):
        b = await body_of(request)
        return await service.extension_check(b.get("id") if b.get("id") is not None else b.get("path"))

    @api
    async def local_pack(request):
        b = await body_of(request)
        return await service.extension_pack(b.get("id"), b.get("to"))

    @api
    async def local_install(request):
        b = await body_of(request)                     # replace: [{folder, there}], the folders in AddOns to replace
        return await service.extension_install(b.get("id"), b.get("replace"))

    @api
    async def local_new(request):
        b = await body_of(request)
        return await service.new_extension(b.get("id"), b.get("title"), b.get("folder"), b.get("addon"),
                                           b.get("where"))

    @api
    async def local_logs(request):
        return await service.extension_logs(request.query_params.get("id"), int_param(request, "since", 0),
                                            int_param(request, "limit", 200))

    @api
    async def local_manifest(request):
        return await service.local_manifest()

    @api
    async def local_call(request):
        b = await body_of(request)
        # no timeout_ms: the capability's own; a caller that goes (the connection closed) cancels the call
        return await until_gone(request, service.local_call(b.get("cap"), b.get("args"), b.get("timeout_ms"),
                                                            b.get("caller")))

    @api
    async def reactions_(request):
        return await service.reactions()

    @api
    async def reaction_set(request):
        b = await body_of(request)
        return await service.reaction_set(b.get("spec") if "spec" in b else b)

    @api
    async def reaction_clear(request):
        b = await body_of(request)
        return await service.reaction_clear(b.get("id"), b.get("owner"))

    @api
    async def history_(request):
        if request.method != "POST":
            p = request.query_params
            return await service.history(p.get("addon") or None, p.get("id") or None, p.get("against") or "now")
        b = await body_of(request)
        action = b.get("action")
        if action == "checkpoint":
            return await service.checkpoint(b.get("addon"), b.get("note") or "")
        if action == "restore":
            return await service.restore(b.get("addon"), b.get("id"))
        if action == "forget":
            return await service.forget(b.get("addon"))
        raise ApiError(400, "bad_request", 'action: "checkpoint", "restore" or "forget"')

    routes = [
        Route("/api/status", status, methods=["GET"]),
        Route("/api/link", link_, methods=["POST"]),
        Route("/api/run", run, methods=["POST"]),
        Route("/api/load", load, methods=["POST"]),
        Route("/api/watch", watch, methods=["POST"]),
        Route("/api/snap", snap, methods=["POST"]),
        Route("/api/snaps/{name}", snaps, methods=["GET"]),
        Route("/api/reload", reload, methods=["POST"]),
        Route("/api/say", say, methods=["POST"]),
        Route("/api/logs", logs, methods=["GET"]),
        Route("/api/events", events, methods=["GET"]),
        Route("/api/doctor", doctor, methods=["GET"]),
        Route("/api/fix", fix, methods=["POST"]),
        Route("/api/addons", addons, methods=["GET"]),
        Route("/api/errors", errors, methods=["GET"]),
        Route("/api/made", made_, methods=["GET", "POST"]),
        Route("/api/install", install, methods=["POST"]),
        Route("/api/quit", quit_, methods=["POST"]),
        Route("/api/session", session, methods=["GET"]),
        Route("/api/show", show, methods=["POST"]),
        Route("/api/settings", settings, methods=["GET", "POST"]),
        Route("/api/update", update, methods=["GET", "POST"]),
        Route("/api/apidocs", apidocs_, methods=["GET"]),
        Route("/api/new_addon", new_addon, methods=["POST"]),
        Route("/api/reveal", reveal, methods=["POST"]),
        Route("/api/agents", agents_, methods=["GET", "POST"]),
        Route("/api/trace", trace, methods=["POST"]),
        Route("/api/inspect", inspect, methods=["POST"]),
        Route("/api/api_scan", api_scan, methods=["POST"]),
        Route("/api/verify", verify, methods=["POST"]),
        Route("/api/addon_events", addon_events, methods=["POST"]),
        Route("/api/call", call_, methods=["POST"]),
        Route("/api/addon_api", addon_api, methods=["POST"]),
        Route("/api/respond", respond, methods=["POST"]),
        Route("/api/history", history_, methods=["GET", "POST"]),
        Route("/api/extensions", extensions_, methods=["GET", "POST"]),
        Route("/api/agent_access", agent_access, methods=["GET"]),
        Route("/api/kit/apps", kit_apps, methods=["GET"]),
        Route("/api/lab", lab, methods=["GET"]),
        Route("/api/kit/table", kit_table, methods=["GET"]),
        Route("/api/kit/docs", kit_docs_, methods=["POST"]),
        Route("/api/kit/prompt", kit_prompt, methods=["POST"]),
        Route("/api/mcp/report", mcp_report, methods=["POST"]),
        Route("/api/check", check, methods=["POST"]),
        Route("/api/local", local_, methods=["GET"]),
        Route("/api/local/add", local_add, methods=["POST"]),
        Route("/api/local/remove", local_remove, methods=["POST"]),
        Route("/api/local/load", local_load, methods=["POST"]),
        Route("/api/local/stop", local_stop, methods=["POST"]),
        Route("/api/local/wait", local_wait, methods=["POST"]),
        Route("/api/local/set", local_set, methods=["POST"]),
        Route("/api/local/approve", local_approve, methods=["POST"]),
        Route("/api/local/check", local_check, methods=["POST"]),
        Route("/api/local/pack", local_pack, methods=["POST"]),
        Route("/api/local/summary", local_summary, methods=["GET", "POST"]),
        Route("/api/local/install", local_install, methods=["POST"]),
        Route("/api/local/new", local_new, methods=["POST"]),
        Route("/api/local/logs", local_logs, methods=["GET"]),
        Route("/api/local/manifest", local_manifest, methods=["GET"]),
        Route("/api/local/call", local_call, methods=["POST"]),
        Route("/api/reactions", reactions_, methods=["GET"]),
        Route("/api/reactions/set", reaction_set, methods=["POST"]),
        Route("/api/reactions/clear", reaction_clear, methods=["POST"]),
        Route("/api/try", try_, methods=["POST"]),
    ]
    if mcp is not None:
        routes.append(Route("/mcp", endpoint=mcp))
    static = ui_static_dir()
    if (static / "index.html").is_file():
        routes.append(Mount("/", app=UiFiles(directory=str(static), html=True), name="ui"))
    else:
        async def placeholder(request):
            return PlainTextResponse("无限工坊守护进程在运行。网页界面（ui/static/index.html）还没有打进包里；接口在 /api/*，MCP 在 /mcp。\n"
                                     "The WuxianWorkshop daemon is running; the web page is not bundled yet. "
                                     "API: /api/*, MCP: /mcp.\n")
        routes.append(Route("/", placeholder, methods=["GET"]))

    @contextlib.asynccontextmanager
    async def lifespan(app):
        handle.loop = asyncio.get_running_loop()
        if mcp is None:
            yield
            return
        mcp.loop = handle.loop
        task = asyncio.create_task(mcp.run())
        try:
            yield
        finally:
            mcp.stopping.set()
            mcp.built.set()                          # one still building: run() ends without it
            await task

    app = Starlette(routes=routes, lifespan=lifespan)
    return Guard(app, access)


class DaemonHandle:
    """the running daemon, for the program that started it (the shell): where it listens, how to stop it.
    on_show: called (on its own thread) for POST /api/show, the shell shows its window; window: that window is coming
    (the shell sets on_show once the daemon listens and its page is on the way), so a request before then is kept for
    it; on_quit: called once the daemon has stopped, from the API or stop()."""

    def __init__(self, service, lock, token, mode, host="127.0.0.1", port=0, window=False):
        self.service, self.lock, self.token, self.mode = service, lock, token, mode
        self.host, self.port, self.pid = host, port, os.getpid()
        self.window = window
        self._on_show = None
        self._show_kept = False
        self._show_lock = threading.Lock()
        self.on_quit = None
        self.access = Access(token, host)
        self.server = self.thread = self.loop = self.mcp = None
        self.error = None
        self.started = time.time()
        self._finished = threading.Event()
        self._cleanup_lock = threading.Lock()
        self._cleaned = False

    @property
    def url(self):
        return f"http://{self.host}:{self.port}/"

    @property
    def mcp_url(self):
        on = self.mcp is not None and self.mcp.error is None        # still to be built, or built: not failed
        return f"http://{self.host}:{self.port}/mcp" if on else None

    def _mcp_off(self):
        """(the MCP build's thread) /mcp could not be built: it is named nowhere from now on, daemon.json too. Written
        outside the cleanup lock (a write a reader holds off may wait seconds, and a quit would wait with it); a daemon
        that stopped meanwhile has its daemon.json removed again"""
        with self._cleanup_lock:
            if self._cleaned:                        # stopped meanwhile: no daemon.json to write again
                return
            self.service.mcp_url = None
            info = self.info()
        write_daemon_json(info)
        with self._cleanup_lock:
            stopped = self._cleaned
        if stopped:
            remove_daemon_json(self.pid)

    @property
    def running(self):
        return self.thread is not None and self.thread.is_alive()

    def info(self):
        """what daemon.json holds"""
        return dict(pid=self.pid, port=self.port, token=self.token, version=__version__, started=round(self.started, 3),
                    mode=self.mode, url=self.url, mcp_url=self.mcp_url)

    def _start(self):
        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        sock.bind((self.host, self.port))
        self.port = sock.getsockname()[1]
        self.access.bind(self.port)
        off = mcp_off()
        if off:
            self.service.journal.add("INFO", off)
        self.mcp = None if off else LazyMcp(self.service, on_off=self._mcp_off)
        self.service.url, self.service.mcp_url, self.service.mcp_lazy = self.url, self.mcp_url, self.mcp
        app = make_app(self.service, self.access, self, mcp=self.mcp)
        config = uvicorn.Config(app, host=self.host, port=self.port, log_config=None, log_level="warning", access_log=False,
                                lifespan="on", loop="asyncio", timeout_graceful_shutdown=3)
        self.server = uvicorn.Server(config)
        self.thread = threading.Thread(target=self._serve, args=(sock,), name="wuxian-http", daemon=True)
        self.thread.start()
        deadline = time.time() + STARTUP_WAIT
        while not self.server.started and self.thread.is_alive() and time.time() < deadline:
            time.sleep(0.02)
        if not self.server.started:
            self.server.should_exit = True
            self._cleanup()
            raise RuntimeError(f"the HTTP server did not start: {self.error!r}")
        write_daemon_json(self.info())
        self.service.loop = self.loop          # the lifespan set it: the local side's work from the game's events goes there
        self.service.start()
        if self.mcp is not None:
            self.mcp.start(MCP_AFTER if self.window else 0)

    def _serve(self, sock):
        try:
            self.server.run(sockets=[sock])      # uvicorn's own asyncio loop lives on this thread
        except BaseException as e:               # SystemExit on a lifespan failure, among others
            self.error = e
        finally:
            self._cleanup()

    def _cleanup(self):
        with self._cleanup_lock:
            if self._cleaned:
                return
            self._cleaned = True
        self.service.close()
        remove_daemon_json(self.pid)
        self.lock.release()
        self._finished.set()
        if self.on_quit is not None:
            try:
                self.on_quit()
            except Exception:
                pass

    def request_stop(self, delay=0.2):
        """stop a moment from now (the quit response goes out first); from the server's own thread"""
        def exit_():
            self.server.should_exit = True
        if self.loop is not None:
            self.loop.call_later(delay, exit_)
        else:
            exit_()

    def stop(self, timeout=10.0):
        """stop the server and the companion; True when everything has ended within timeout"""
        if self.server is not None:
            self.server.should_exit = True
        if self.thread is not None:
            self.thread.join(timeout)
        self._cleanup()
        return not self.running

    def wait(self, timeout=None):
        """block until the daemon has stopped (Ctrl+C in the main thread gets through); True once it has"""
        return self._finished.wait(timeout)

    @property
    def on_show(self):
        return self._on_show

    @on_show.setter
    def on_show(self, callback):
        """the shell hooks on its window: a show asked for before is made now (pywebview's show() waits for the window)"""
        with self._show_lock:
            self._on_show, kept = callback, self._show_kept
            self._show_kept = kept and callback is None
        if kept and callback is not None:
            threading.Thread(target=callback, name="wuxian-show", daemon=True).start()

    def show(self):
        """POST /api/show: the shell's on_show on its own thread; while the shell's window is still coming (window, no
        on_show yet) the request is kept for it; False when no window comes (`wuxian serve`)"""
        with self._show_lock:
            callback = self._on_show
            if callback is None:
                self._show_kept = self.window
                return self.window
        threading.Thread(target=callback, name="wuxian-show", daemon=True).start()
        return True


def saved_settings():
    """state/settings.json as the 设置 page left it ({} when there is none)"""
    try:
        data = json.loads(settings_file().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def start(mode=None, capture=None, game_dir=None, *, rate=0.05, ping_every=10.0, wait_restart=True,
          worker_factory=None, mutex_name=None, host="127.0.0.1", port=0, window=False, lock=None,
          extension_approval=None):
    """the daemon in this process: the HTTP server on its thread, the companion on another; returns a DaemonHandle
    (port, token, url, mcp_url; stop(), wait()). AlreadyRunning when another instance holds the mutex.
    mode / capture / game_dir / extension_approval: None takes what the 设置 page saved (state/settings.json), else
    developer / wgc / ask (who approves a local extension's command: "ask" the player, "auto" the workshop).
    worker_factory(on_debug=, log=) replaces the CompanionLoop (tests: a loop without a screen).
    window: the program opens a window on the daemon's page once it listens (the shell): POST /api/show before that
    window has set on_show is kept for it (DaemonHandle.show). lock: the single-instance mutex, already taken (the shell
    takes it before it opens its window); else it is taken here."""
    saved = saved_settings()
    mode = mode or (saved.get("mode") if saved.get("mode") in ("developer", "player") else "developer")
    capture = capture or (saved.get("capture") if saved.get("capture") in ("gdi", "wgc") else "wgc")
    extension_approval = extension_approval or saved.get("extension_approval")    # not "auto": the Service asks
    saved_dir, gone = saved.get("game_dir") or None, None
    if saved_dir and not game_dir and not is_client(saved_dir):
        gone, saved_dir = saved_dir, None                  # moved, removed or left empty (a finished beta): the running game's
    game_dir = game_dir or saved_dir
    if lock is None:
        lock = SingleInstance(instance_mutex(mutex_name))
        if not lock.acquire():
            raise AlreadyRunning(read_daemon_json())
    try:
        journal = Journal(logs_dir() / "debug.log")
        if gone:
            journal.add("INFO", f"the saved game folder {gone} is not there any more: the running game's is taken")
        real = worker_factory is None                    # the game's own loop: its addons follow the program
        if worker_factory is None:
            try:
                addons = addons_dir(game_dir)
            except SystemExit as e:                      # no window, no default folder: the loop learns it later
                addons = None
                journal.add("INFO", f"game folder not known yet ({e}); it is taken from the game window when it appears")
            installed = installed_at()

            def worker_factory(on_debug, log):
                return CompanionLoop(addons, capture=capture, rate=rate, ping_every=ping_every, wait_restart=wait_restart,
                                     installed=installed, log=log, on_debug=on_debug, link=(mode == "developer"),
                                     echo_debug=False)      # the journal gets each debug message once, with its kind
        service = Service(worker_factory, journal=journal, mode=mode, game_dir=game_dir, sync_addons=real,
                          extension_approval=extension_approval)
        handle = DaemonHandle(service, lock, secrets.token_urlsafe(32), mode, host=host, port=port, window=window)
        handle._start()
    except BaseException:
        lock.release()
        raise
    journal.add("INFO", f"daemon {__version__} listening on {handle.url} (pid {os.getpid()}, mode {mode}, "
                        f"MCP {handle.mcp_url or 'off'})" + ("; an isolated test instance (WUXIAN_MUTEX): it does not "
                                                            "look for the game" if isolated() else ""))
    return handle


def main(argv=None):
    ap = argparse.ArgumentParser(prog="wuxian serve", description="run the daemon: the local API on 127.0.0.1, MCP at /mcp")
    ap.add_argument("--mode", choices=("developer", "player"), default=None,
                    help="developer: the WoWBridge link runs; player: only the game window is followed "
                         "(default: what the 设置 page saved, else developer)")
    ap.add_argument("--capture", choices=("gdi", "wgc"), default=None,
                    help="wgc: the window itself, also when covered; gdi: the screen (the corner must be visible) "
                         "(default: what the 设置 page saved, else wgc)")
    ap.add_argument("--game", help="client folder that holds Interface\\AddOns (default: the running game's, else _forever_; "
                                   "none in an isolated test instance, WUXIAN_MUTEX set)")
    ap.add_argument("--rate", type=float, default=0.05, help="seconds between screen reads")
    ap.add_argument("--ping-every", type=float, default=10.0, help="seconds between pings")
    ap.add_argument("--no-wait-restart", action="store_true", help="do not wait for the game to restart after an install")
    args = ap.parse_args(argv)
    try:
        handle = start(args.mode, args.capture, args.game, rate=args.rate, ping_every=args.ping_every,
                       wait_restart=not args.no_wait_restart)
    except AlreadyRunning as e:
        print(e, flush=True)
        return 0
    print(f"wuxian daemon {__version__}: {handle.url} (MCP: {handle.mcp_url or 'off'}), pid {os.getpid()}; "
          f"daemon.json: {daemon_file()}; Ctrl+C stops it", flush=True)
    try:
        while not handle.wait(0.5):
            pass
    except KeyboardInterrupt:
        print("stopping", flush=True)
    handle.stop()
    return 0


if __name__ == "__main__":
    sys.exit(main())
