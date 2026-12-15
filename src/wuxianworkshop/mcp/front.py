"""The front of `wuxian mcp` on stdio: the process an agent starts, which runs the MCP server proper in a worker process
(`wuxian mcp --worker`) and puts a new worker in its place when the program's code changes, so that an agent's session
gets the new tools without being restarted.

The front knows the MCP wire only as far as it has to: JSON-RPC lines both ways, the ids of the requests under way, the
handshake-era `initialize` (and `notifications/initialized`) a new worker is given again, and the 2026-07-28
`subscriptions/listen` streams a new worker is asked to serve again. Everything else is passed on as it came. It imports
nothing but the standard library, so it rarely changes; when what it says to its worker changes, FRONT goes up and the
worker reports a front older than its own (server.freshness: only then does the session need a restart).

The swap. Every CHECK_EVERY seconds the front looks at the code (code_stamp: the package's *.py files, or the frozen
program's exe). Once it has changed and stayed so for one more look, and no request is under way (an open listen stream
does not count) and no request of the worker's waits for the client, the front starts a new worker and waits for it to
say it is ready (READY on its stderr, after the server is built: a worker whose code does not import or build never
gets there). The client's requests wait meanwhile (they stay in the pipe). The new worker gets the client's initialize
(with an id of the front's own; its answer is not passed on) and initialized — only a handshake that took: an
initialize the worker answered with an error is forgotten, and so is any initialize once the client sends a request in
the 2026-07-28 envelope (a client whose version probe timed out tries initialize, is refused and goes on in 2026-07-28;
given that initialize again, the new worker would serve the handshake era and refuse every request after it), and the open listen requests under their
own ids (their acknowledgements are not passed on); then the old worker's stdin is closed and the client hears that
the tools, resources and prompts changed: on each listen stream that asked for them (2026-07-28), or as notifications
(the handshake era). A new worker that fails leaves the old one in place: the failure is written to the front's state
(state.json: failed {stamp, at, error}) for the worker's reports, and it is tried again once the code changes again.

A worker that ends by itself (a crash) is replaced at once; the requests it had under way are answered with an error.
When the client closes the front's stdin, the worker's is closed too and the front ends with it.

The worker learns of its front from WUXIAN_MCP_FRONT ("<FRONT> <pid> <started>") and WUXIAN_MCP_DIR (a folder of the
front's: state.json, written by the front; presence.json, the worker's own state that its successor takes over:
mcp/presence.py). The folder is removed when the front ends."""
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

FRONT = 1                    # what a front and its worker say to each other: the env, READY, the folder's files
READY = "wuxian-mcp-worker ready"
ENV_FRONT, ENV_DIR = "WUXIAN_MCP_FRONT", "WUXIAN_MCP_DIR"
CHECK_EVERY = 2.0            # seconds between two looks at the code
START_WAIT = 90.0            # seconds a new worker may take to be ready (the first import of the mcp package is slow)
ANSWER_WAIT = 30.0           # seconds the new worker may take to answer the replayed initialize
QUIT_WAIT = 5.0              # seconds a worker whose stdin was closed may take to end before it is killed
PRIVATE = "wuxian-front:"    # the ids of the front's own requests (a string the clients' numbers never are)
LIST_CHANGES = (("toolsListChanged", "notifications/tools/list_changed"),
                ("resourcesListChanged", "notifications/resources/list_changed"),
                ("promptsListChanged", "notifications/prompts/list_changed"))
SUBSCRIPTION_ID = "io.modelcontextprotocol/subscriptionId"
CANCELLED = "notifications/cancelled"
LEFT = re.compile(r"^wuxian-mcp-(\d+)-[a-z0-9_]+$")   # a front's folder in the temp folder: its pid, mkdtemp's letters
LEFT_SLACK = 2.0             # seconds a process may seem to have started after its folder was made (two clocks' rounding)
MODERN = "2026-07-28"        # the protocol versions from this one on carry their envelope on every request
VERSION_META = "io.modelcontextprotocol/protocolVersion"   # the envelope's key in params._meta: only 2026-07-28 requests have it


def modern_envelope(msg):
    """whether a request carries the 2026-07-28 envelope (its protocol version in params._meta)"""
    meta = (msg.get("params") or {}).get("_meta") if isinstance(msg.get("params"), dict) else None
    return isinstance(meta, dict) and VERSION_META in meta


def package_root():
    return Path(__file__).resolve().parents[1]


def code_stamp():
    """what a worker started now would run: the package's Python files (how many, the newest change), or for a frozen
    program its exe (size and change)"""
    if getattr(sys, "frozen", False):
        try:
            st = os.stat(sys.executable)
            return "exe", st.st_size, st.st_mtime_ns
        except OSError:
            return None
    count, newest = 0, 0
    for path in package_root().rglob("*.py"):
        try:
            newest = max(newest, path.stat().st_mtime_ns)
            count += 1
        except OSError:
            pass
    return "py", count, newest


def worker_command(args=()):
    """the command of a worker: the frozen program, or this Python with the package as it is found now (-P: the agent's
    working folder is not put before it)"""
    if getattr(sys, "frozen", False):
        return [sys.executable, "mcp", "--worker", *args]
    return [sys.executable, "-P", "-m", "wuxianworkshop.cli.main", "mcp", "--worker", *args]


def parse(line):
    try:
        msg = json.loads(line)
    except (ValueError, UnicodeDecodeError):
        return None
    return msg if isinstance(msg, dict) else None


def is_request(msg):
    return isinstance(msg.get("method"), str) and "id" in msg and msg["id"] is not None


def is_answer(msg):
    return "method" not in msg and "id" in msg and ("result" in msg or "error" in msg)


def key(i):
    """a JSON-RPC id as a dict key (1 and "1" are not the same id)"""
    return json.dumps(i, sort_keys=True)


def encode(msg):
    return (json.dumps(msg, ensure_ascii=False, separators=(",", ":")) + "\n").encode("utf-8")


def sweep(root=None, own=None):
    """the folders that fronts which were killed left in the temp folder (wuxian-mcp-<pid>-...: their cleanup never
    ran, one folder each time): removed when no process has that pid, or one that started after the folder was made
    (the pid was given again). own: this front's pid, whose folder stays. How many were removed; never an error"""
    removed = 0
    try:
        from ..core.game import process_start
        own = os.getpid() if own is None else own
        for path in Path(root or tempfile.gettempdir()).iterdir():
            m = LEFT.match(path.name)
            if m is None or int(m.group(1)) == own or not path.is_dir():
                continue
            st = path.stat()
            started = process_start(int(m.group(1)))
            if started is not None and started <= getattr(st, "st_birthtime", st.st_ctime) + LEFT_SLACK:
                continue                             # its front may still run
            shutil.rmtree(path, ignore_errors=True)
            removed += not path.exists()
    except Exception:
        pass
    return removed


class Worker:
    """one `wuxian mcp --worker` process and the threads that read it"""

    def __init__(self, front, n):
        self.front, self.n = front, n
        self.retired = False
        self.ended = False                           # its stdout closed: the process is over
        self.ready = threading.Event()
        self.tail = []                               # its last stderr lines, for a failure's text
        self.proc = subprocess.Popen(front.command, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                     stderr=subprocess.PIPE, env=front.worker_env(), bufsize=0,
                                     creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))   # no console of its own
        self.started = time.time()
        threading.Thread(target=self.read_out, name=f"wuxian-front-out-{n}", daemon=True).start()
        threading.Thread(target=self.read_err, name=f"wuxian-front-err-{n}", daemon=True).start()

    def send(self, data):
        try:
            self.proc.stdin.write(data)
            self.proc.stdin.flush()
            return True
        except (OSError, ValueError):
            return False

    def read_out(self):
        for line in iter(self.proc.stdout.readline, b""):
            self.front.from_worker(self, line)
        self.ended = True
        self.front.worker_ended(self)

    def read_err(self):
        for line in iter(self.proc.stderr.readline, b""):
            text = line.decode("utf-8", "replace").rstrip("\r\n")
            if text.strip() == READY:
                self.ready.set()
                continue
            self.tail = (self.tail + [text])[-20:]
            self.front.err(line)

    def wait_ready(self, timeout):
        """True once it said READY; False when it ended or did not within timeout"""
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            if self.ready.wait(0.2):
                return True
            if self.proc.poll() is not None:
                return self.ready.is_set()
        return False

    def quit(self):
        """closes its stdin (the MCP server ends with it) and kills it if it is still there after QUIT_WAIT"""
        self.retired = True
        try:
            self.proc.stdin.close()
        except OSError:
            pass

        def later():
            try:
                self.proc.wait(QUIT_WAIT)
            except subprocess.TimeoutExpired:
                self.proc.kill()
        threading.Thread(target=later, name=f"wuxian-front-quit-{self.n}", daemon=True).start()

    def why(self):
        code = self.proc.poll()
        last = "\n".join(t for t in self.tail if t.strip())[-1500:]
        head = f"the new MCP worker ended with code {code}" if code is not None else "the new MCP worker did not get ready"
        return head + (f":\n{last}" if last else "")


class Front:
    """the front: run() serves stdin until the client closes it. command: the worker's; stamp: code_stamp; out / err:
    where the client's stdout and stderr are (binary)"""

    def __init__(self, command=None, stamp=code_stamp, out=None, err=None, check_every=CHECK_EVERY,
                 start_wait=START_WAIT):
        self.command = command or worker_command()
        self.stamp, self.check_every, self.start_wait = stamp, check_every, start_wait
        self.out = out or sys.stdout.buffer
        self.errout = err or sys.stderr.buffer
        self.pid, self.started = os.getpid(), time.time()
        self.dir = Path(tempfile.mkdtemp(prefix=f"wuxian-mcp-{self.pid}-"))
        self.out_lock, self.err_lock = threading.Lock(), threading.Lock()
        self.swap_lock = threading.Lock()            # held while a message goes to the worker, and through a swap
        self.lock = threading.Lock()                 # the bookkeeping below
        self.under_way = {}                          # key(id) -> id: the client's requests the worker has not answered
        self.listens = {}                            # key(id) -> the listen request (2026-07-28 streams that stay open)
        self.waits = set()                           # key(id): the worker's requests the client has not answered
        self.init = self.inited = None               # the client's initialize request, and its initialized notification
        self.modern = False                          # the client sent a request in the 2026-07-28 envelope: no handshake to replay
        self.private = {}                            # key(id) -> [Event, answer]: the front's own requests to a worker
        self.acks = set()                            # key(subscription id): acknowledgements not to pass on
        self.n, self.swaps, self.failed = 0, 0, None
        self.loaded = self.seen = None               # the stamp the worker runs, and the last one looked at
        self.worker = None
        self.closing = threading.Event()

    # ------------------------------------------------------------------ the worker's side

    def worker_env(self):
        env = dict(os.environ)
        env[ENV_FRONT] = f"{FRONT} {self.pid} {round(self.started)}"
        env[ENV_DIR] = str(self.dir)
        env.setdefault("PYTHONIOENCODING", "utf-8")
        return env

    def write_state(self):
        state = dict(front=FRONT, pid=self.pid, started=round(self.started), swaps=self.swaps, failed=self.failed,
                     worker=self.worker.proc.pid if self.worker else None)
        tmp = self.dir / "state.json.tmp"
        try:
            tmp.write_text(json.dumps(state), encoding="utf-8")
            os.replace(tmp, self.dir / "state.json")
        except OSError:
            pass

    def err(self, line):
        with self.err_lock:
            try:
                self.errout.write(line)
                self.errout.flush()
            except (OSError, ValueError):
                pass

    def note(self, text):
        self.err(f"wuxian mcp front: {text}\n".encode("utf-8"))

    def to_client(self, data):
        with self.out_lock:
            try:
                self.out.write(data)
                self.out.flush()
            except (OSError, ValueError):
                self.closing.set()

    def from_worker(self, worker, line):
        msg = parse(line)
        if worker is not self.worker:                # one being started, or one replaced: only its answers to the
            if msg is not None and is_answer(msg):   # front's own requests count
                self.private_answer(msg)
            return
        if msg is not None:
            if is_answer(msg):
                k = key(msg["id"])
                if self.private_answer(msg):
                    return
                with self.lock:
                    self.under_way.pop(k, None)
                    self.listens.pop(k, None)        # a listen stream the worker ended
                    if "error" in msg and self.init is not None and key(self.init.get("id")) == k:
                        self.init = self.inited = None   # a refused initialize: no handshake took
            elif is_request(msg):
                with self.lock:
                    self.waits.add(key(msg["id"]))
            elif msg.get("method") == CANCELLED:     # it gave its own request up: the client answers it no more
                with self.lock:
                    self.waits.discard(key((msg.get("params") or {}).get("requestId")))
            elif msg.get("method") == "notifications/subscriptions/acknowledged":
                sid = ((msg.get("params") or {}).get("_meta") or {}).get(SUBSCRIPTION_ID)
                with self.lock:
                    if key(sid) in self.acks:
                        self.acks.discard(key(sid))
                        return
        self.to_client(line if line.endswith(b"\n") else line + b"\n")

    def private_answer(self, msg):
        k = key(msg.get("id"))
        with self.lock:
            slot = self.private.get(k)
        if slot is None:
            return False
        slot[1] = msg
        slot[0].set()
        return True

    def worker_ended(self, worker):
        if worker.retired or self.closing.is_set() or worker is not self.worker:
            return
        threading.Thread(target=self.crashed, args=(worker,), name="wuxian-front-crash", daemon=True).start()

    def crashed(self, worker):
        """the worker ended by itself: what it had under way is answered with an error, and a new one takes its place"""
        with self.swap_lock:
            if worker is not self.worker or self.closing.is_set():
                return
            worker.retired = True
            with self.lock:
                lost, self.under_way = list(self.under_way.values()), {}
                self.waits.clear()
            self.note(f"the MCP worker {worker.proc.pid} ended (code {worker.proc.poll()}); starting another")
            for i in lost:
                self.to_client(encode({"jsonrpc": "2.0", "id": i, "error": {
                    "code": -32603, "message": "the 无限工坊 MCP worker process ended during this call: call again"}}))
            if not self.replace(reason="crash"):
                self.note("no MCP worker could be started: the front ends")
                self.closing.set()
                self.cleanup()
                os._exit(1)                          # the main thread waits on stdin, which nothing else ends

    # ------------------------------------------------------------------ the client's side

    def from_client(self, line):
        msg = parse(line)
        with self.swap_lock:
            if msg is not None:
                self.track(msg, line)
            worker = self.worker
            if worker is not None and not worker.send(line if line.endswith(b"\n") else line + b"\n"):
                pass                                 # it ended: crashed() answers what was under way

    def track(self, msg, line):
        method = msg.get("method")
        with self.lock:
            if is_request(msg):
                k = key(msg["id"])
                if method == "initialize":
                    if not self.modern:
                        self.init = msg
                elif modern_envelope(msg):           # the session is 2026-07-28: an initialize it tried before is no
                    self.modern = True               # handshake a new worker should be given
                    self.init = self.inited = None
                if method == "subscriptions/listen":
                    self.listens[k] = msg
                else:
                    self.under_way[k] = msg["id"]
            elif is_answer(msg):
                self.waits.discard(key(msg["id"]))
            elif method == "notifications/initialized":
                if not self.modern:
                    self.inited = msg
            elif method == CANCELLED:
                # a cancelled request is answered no more (the MCP package 2.x drops its result), so it is not under
                # way from here on: left there, one interrupted call would hold every later swap back
                rid = (msg.get("params") or {}).get("requestId")
                self.listens.pop(key(rid), None)
                self.under_way.pop(key(rid), None)

    def idle(self):
        with self.lock:
            return not self.under_way and not self.waits

    # ------------------------------------------------------------------ swaps

    def start_worker(self):
        self.n += 1
        return Worker(self, self.n)

    def ask(self, worker, msg, timeout):
        """sends one of the front's own requests to a worker being started; its answer, or None"""
        k = key(msg["id"])
        slot = [threading.Event(), None]
        with self.lock:
            self.private[k] = slot
        try:
            if not worker.send(encode(msg)):
                return None
            end = time.monotonic() + timeout
            while time.monotonic() < end and worker.proc.poll() is None:
                if slot[0].wait(0.2):
                    return slot[1]
            return slot[1]
        finally:
            with self.lock:
                self.private.pop(k, None)

    def replace(self, reason="code"):
        """(under swap_lock) a new worker in the old one's place, given what the client set up; False when it fails
        (the old one stays). The client hears that the lists changed"""
        stamp = self.stamp()
        try:
            new = self.start_worker()
        except OSError as e:
            self.failed = dict(stamp=list(stamp) if stamp else None, at=round(time.time()), error=str(e))
            self.write_state()
            return False
        if not new.wait_ready(self.start_wait):
            return self.give_up(new, stamp)
        with self.lock:
            init, inited, listens = self.init, self.inited, list(self.listens.values())
        if init is not None:
            answer = self.ask(new, dict(init, id=f"{PRIVATE}init-{new.n}"), ANSWER_WAIT)
            if answer is None or "error" in answer:
                return self.give_up(new, stamp, None if answer is None else f"initialize: {answer.get('error')}")
            if inited is not None:
                new.send(encode(inited))
        with self.lock:
            for msg in listens:
                self.acks.add(key(msg["id"]))
        for msg in listens:
            new.send(encode(msg))
        old, self.worker = self.worker, new
        if new.ended:                                # it ended once it was ready, before it was the worker: its
            self.worker = old                        # reader told worker_ended of a process that was nobody's yet, so
            return self.give_up(new, stamp)          # no other was started for it. The old one stays
        self.loaded, self.failed = stamp, None
        if old is not None:
            old.quit()
            self.swaps += 1
            self.note(f"the MCP worker {old.proc.pid} was replaced by {new.proc.pid} ({reason})")
        self.write_state()
        if old is not None:
            self.tell(init, listens)
        return True

    def give_up(self, new, stamp, why=None):
        why = why or new.why()
        new.quit()
        self.failed = dict(stamp=list(stamp) if stamp else None, at=round(time.time()), error=why)
        self.write_state()
        self.note(f"the new code is not taken: {why}")
        return False

    def tell(self, init, listens):
        """the client hears that the tools, resources and prompts may have changed"""
        handshake = init is not None and str((init.get("params") or {}).get("protocolVersion") or "") < MODERN
        if handshake:
            for _, method in LIST_CHANGES:
                self.to_client(encode({"jsonrpc": "2.0", "method": method}))
        for msg in listens:
            wanted = (msg.get("params") or {}).get("notifications") or {}
            for flag, method in LIST_CHANGES:
                if wanted.get(flag):
                    self.to_client(encode({"jsonrpc": "2.0", "method": method,
                                           "params": {"_meta": {SUBSCRIPTION_ID: msg["id"]}}}))

    def look(self):
        """one look at the code: a change that stayed for two looks is taken once nothing is under way"""
        now = self.stamp()
        settled, self.seen = now == self.seen, now
        if now is None or now == self.loaded or not settled:
            return
        if self.failed is not None and self.failed.get("stamp") == list(now):
            return                                   # this very code failed already
        if not self.idle():
            return
        with self.swap_lock:
            if self.idle() and not self.closing.is_set():
                self.replace()

    def watch(self):
        while not self.closing.wait(self.check_every):
            try:
                self.look()
            except Exception as e:                   # never the front's end
                self.note(f"the code could not be looked at: {e!r}")

    # ------------------------------------------------------------------ run

    def run(self, stdin=None):
        stdin = stdin or sys.stdin.buffer
        self.loaded = self.seen = self.stamp()
        first = self.start_worker()
        if not first.wait_ready(self.start_wait):
            self.note(first.why())
            first.quit()
            self.cleanup()
            return first.proc.poll() or 1
        self.worker = first
        if first.ended:                              # (over between READY and here: nobody was told)
            self.note(first.why())
            self.cleanup()
            return first.proc.poll() or 1
        self.write_state()
        threading.Thread(target=self.watch, name="wuxian-front-watch", daemon=True).start()
        threading.Thread(target=sweep, kwargs=dict(own=self.pid), name="wuxian-front-sweep", daemon=True).start()
        try:
            for line in iter(stdin.readline, b""):
                if self.closing.is_set():
                    break
                self.from_client(line)
        finally:
            self.closing.set()
            with self.swap_lock:
                worker = self.worker
            if worker is not None:
                worker.quit()
                try:
                    worker.proc.wait(QUIT_WAIT + 1)
                except subprocess.TimeoutExpired:
                    pass
            self.cleanup()
        return 0

    def cleanup(self):
        shutil.rmtree(self.dir, ignore_errors=True)


def front_of(environ=None):
    """(the worker) its front: {version, pid, started, dir}, or None when it runs without one"""
    environ = os.environ if environ is None else environ
    parts = str(environ.get(ENV_FRONT) or "").split()
    if len(parts) != 3 or not all(p.isdigit() for p in parts):
        return None
    return dict(version=int(parts[0]), pid=int(parts[1]), started=int(parts[2]), dir=environ.get(ENV_DIR) or None)


def front_state(front):
    """(the worker) what its front wrote: {swaps, failed, ...}, or {}"""
    if not front or not front.get("dir"):
        return {}
    try:
        state = json.loads((Path(front["dir"]) / "state.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return state if isinstance(state, dict) else {}


def ready():
    """(the worker) tells its front that the server is built and serves stdin now"""
    if front_of() is not None:
        print(READY, file=sys.stderr, flush=True)


def main(argv=None):
    """`wuxian mcp [--worker | --direct] [--no-start] [--log FILE]`: the front, unless --worker (the MCP server proper,
    under a front) or --direct (the MCP server proper alone, as before there were fronts)"""
    argv = list(sys.argv[1:] if argv is None else argv)
    if "--worker" in argv or "--direct" in argv:
        from . import server
        return server.main([a for a in argv if a not in ("--worker", "--direct")])
    if "-h" in argv or "--help" in argv:
        from . import server
        return server.main(argv)
    return Front(command=worker_command(argv)).run()
