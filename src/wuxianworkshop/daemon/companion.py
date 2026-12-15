r"""The companion: reads WoWBridge frames off the screen and answers through the font mailbox.

    wuxian companion [--capture gdi|wgc] [--say TEXT ...] [--ping-every 10] [--duration 0] [--rate 0.05]
                     [--no-wait-restart] [--game "<client folder>"]

CompanionLoop is the screen loop around one transport.link.Companion: it finds the game window, reads the frame area,
feeds the frames to the Companion, polls the command files and ticks the link, in rounds (step()). run() repeats the
rounds until stop(); request() hands a callable from another thread to the loop's own thread, which runs it between
rounds (the daemon in server.py drives the loop that way: it owns the thread, the HTTP side only queues requests).
main() is the stand-alone `wuxian companion`, which does the same with the command files only.

Handshake, heartbeats, cumulative acknowledgements and pings are in transport/link.py. --capture gdi (the default) reads
the screen, so the game's top-left corner must stay uncovered; --capture wgc reads the window itself through Windows Graphics
Capture: it works when the window is covered (not when minimized), and Windows 10 draws a yellow border around the window
meanwhile. On every new game process the loop empties the mailbox slots used before and writes proc.ttf.
Its files are under %LOCALAPPDATA%\WuxianWorkshop (paths.py; WUXIAN_HOME replaces that root). --say texts go to the game
after the handshake (shown in the chat); so do lines appended to state\say.txt while it runs. A line appended to
state\command.txt goes to the addon as a command: "run <lua>" and "load <file>" have it run Lua (hot loading, no /reload),
"reload" puts up a button that reloads the UI when the user clicks it (this client lets only a click or key press reload).
"snap [x y w h]" is done here: a PNG of the game's client area (or that part of it) in snaps\. The addon's debug output
(Lua errors of any addon with their stack, print() output, Lua warnings, blocked actions, the results of run / load, the
reload button) and the snaps are appended to logs\debug.log.
Ctrl+C, --duration or creating state\companion.stop ends it and saves logs\link-<time>.json.
"""
import argparse
import ctypes
import ctypes.wintypes as wt
import json
import os
import queue
import re
import sys
import threading
import time
import traceback
from concurrent.futures import Future
from pathlib import Path

import numpy as np

from ..agent.debuglog import debug_writer
from ..agent.diag import parse_diag
from ..agent.snap import take_snap
from ..core import frame as F
from ..core.decode import decode
from ..core import mailbox as MB
from ..core.game import addons_dir, process_start, read_build_info
from ..core.locate import locate
from ..paths import logs_dir, state_dir
from ..transport import capture
from ..transport.capture import EmptyRegion, GdiReader, WgcSource, covered, grab_client
from ..transport.link import IDLE, Companion

if sys.stdout is not None:                                       # None in a detached process
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")   # Chinese text in logs, also when piped (cp936 otherwise)

ROI_SMALL, ROI_FULL = (600, 300), (1024, 640)   # the region read: every frame at 4 px cells fits; the WGC staging size
MISSES_BEFORE_FULL = 20                          # reads in a row without a frame before the whole window is searched
LOST_RATE = 0.2                                  # seconds between reads meanwhile (the usual rate again once one is found)
FULL_SEARCH_EVERY = 1.0                          # seconds between searches of the whole window while the frame is lost,
FULL_SEARCH_MAX = 8.0                            # doubled after every search that failed, up to this; back to the first
                                                 # once a frame is found or the window moved or was resized
MARGIN = 16                                      # pixels read around the frame's top-left corner once it is found
SETTLE = 0.5                                     # the window counts as moved / resized once its geometry held this long
WINDOW_POLL = 2.0                                # seconds between looks for the game window while there is none
WINDOW_SEARCH = 1.0                              # seconds between searches for it while it is there (the topmost of two)
WGC_STALE = 5.0                                  # seconds without a new WGC picture of a window that is not minimized
                                                 # before the capture starts again (the game draws all the time)
WGC_STALE_NOTE = f"WGC showed nothing new for {WGC_STALE:.0f} s: starting the capture again"
STANDBY_FROM = (0, 9, 14)                        # the WoWBridge that stands by (link features STANDBY)
DOORBELL_EVERY = 1.0                             # seconds between peeks (GDI) at the frame's place while standing by
DOORBELL_SCAN = 5.0                              # seconds between looks over the whole window while that place is not
DOORBELL_SCAN_KNOWN = 30.0                       # known, and once it is (the window resized, the frame moved meanwhile)
DOORBELL_FRESH = 60.0                            # seconds after the window changed (restored, moved, resized, a new
                                                 # process) in which the whole window is looked over every DOORBELL_SCAN s
                                                 # as when the place is not known: the frame may be elsewhere now, and a
                                                 # login HELLO shows 10 s only
WGC_KEEP = 3.0                                   # seconds the WGC capture of a session is kept after it ends: a session
                                                 # that comes at once goes on with it rather than start another (12-05:
                                                 # 160 of 1,202 sessions came within 2 s of the last, and a capture
                                                 # restarted 2,112 times in 62 h); Windows 10 shows its yellow border
                                                 # that much longer after each session
COVER_MIN = 3.0                                  # seconds the frame's place was covered by another window before it
                                                 # counts as seen again once it is not (Companion.window_back)
ROOM = (520, 136)                                # the room the addon keeps on the screen for its biggest frame (pixels;
                                                 # Frame.lua Room): it keeps the frame that far from the right and bottom
_TOC_VERSION = re.compile(r"(?m)^## Version:\s*(\d+)\.(\d+)\.(\d+)")


def stands_by(addons):
    """whether the WoWBridge installed in this AddOns folder stands by until woken (0.9.14 on): its .toc's version. The
    running game may still have an older one loaded (files replaced without a /reload): its HELLO says so then
    (Companion.legacy)"""
    try:
        text = (Path(addons) / "WoWBridge" / "WoWBridge.toc").read_text(encoding="utf-8", errors="replace")
    except OSError:
        return False
    m = _TOC_VERSION.search(text)
    return bool(m) and tuple(int(x) for x in m.groups()) >= STANDBY_FROM


def log(*a):
    print(time.strftime("%H:%M:%S"), *a, flush=True)


def new_lines(path, pos):
    """whole lines appended to a text file since byte pos: (lines, new pos). A line still being written (no newline
    yet) waits for the next look, from where it starts; a file made shorter (emptied, written anew) is read from its
    start"""
    try:
        size = path.stat().st_size
    except OSError:
        return [], pos
    if size < pos:
        pos = 0
    if size == pos:
        return [], pos
    with path.open("rb") as fh:
        fh.seek(pos)
        new = fh.read()
    end = new.rfind(b"\n") + 1
    if end == 0:
        return [], pos
    text = new[:end].decode("utf-8", "replace")
    return [line.strip() for line in text.splitlines() if line.strip()], pos + end


def exe_version(path):
    """the file version of an exe ("1.60.1.70235"; the game's build is the last number), or None"""
    try:
        ver = ctypes.windll.version
        size = ver.GetFileVersionInfoSizeW(str(path), None)
        if not size:
            return None
        buf = ctypes.create_string_buffer(size)
        if not ver.GetFileVersionInfoW(str(path), 0, size, buf):
            return None
        p, n = ctypes.c_void_p(), wt.UINT()
        if not ver.VerQueryValueW(buf, "\\", ctypes.byref(p), ctypes.byref(n)) or not p.value:
            return None
        info = (ctypes.c_uint32 * 4).from_address(p.value)      # VS_FIXEDFILEINFO: signature, struct version, MS, LS
        return f"{info[2] >> 16}.{info[2] & 0xFFFF}.{info[3] >> 16}.{info[3] & 0xFFFF}"
    except (OSError, AttributeError, ValueError):
        return None


def installed_at():
    """when `wuxian install` last added files the running game cannot know about (state/install.json): a game started
    before that is waited out; 0 when never, or when that install only changed files or .toc headers (a game running
    then works on; older records without the flag count as such an install)"""
    try:
        record = json.loads((state_dir() / "install.json").read_text(encoding="utf-8"))
        return record["time"] if record.get("restart_for_link", record.get("restart_required", True)) else 0
    except (OSError, ValueError, KeyError, AttributeError):
        return 0


class CompanionLoop:
    """the screen loop around one Companion; see the module docstring. addons may be None when the client folder is
    not known yet (no game window, no default folder): the Companion is made when the window appears"""

    def __init__(self, addons, *, capture="gdi", rate=0.05, ping_every=10.0, wait_restart=True, installed=0,
                 files=True, log=log, on_debug=None, find_window=capture.find_window, link=True, echo_debug=True):
        self.addons, self.rate, self.log, self.on_debug, self.ping_every = addons, rate, log, on_debug, ping_every
        self.echo_debug = echo_debug                # False: the Companion's debug output goes to on_debug only
        self.capture_wanted = self.capture = capture      # asked for / in use: WGC falls back to GDI when it fails
        self.wait_restart, self.installed, self.files, self.link = wait_restart, installed, files, link
        self.find_window = find_window
        self.searched = 0.0                          # time.monotonic() of the last find_window
        self.before_load = None                     # the daemon's hook for its Companion (see AgentCommands)
        self.on_session = None                       # the daemon's: (session, its newest job) for a new session's HELLO
        self.on_pour = None                          # the daemon's: (session, key, i, m, bytes) for a segment of a pour
        self.on_up = None                            # the daemon's: (session) once it can be told things (again)
        self.on_open_failed = None                   # the daemon's: (text) when the game did not answer an opening
        self.on_bye = None                           # the daemon's: (why) when the player ended the session
        self.on_game_gone = None                     # the daemon's: () when the game process exited or another runs
        self.quiet_now = None                        # the daemon's: () -> the quiet topics now (daemon/quiet.py)
        self.always, self.idle = False, IDLE         # the daemon's settings: a session always; the addon's idle time
        self.by = ()                                 # ... and the titles of the apps that keep it always
        self.bell_file = state_dir() / "doorbell.json"
        self.bell = self._load_bell()                # the frame's place in client pixels (x, y) for the doorbell, or None
        self.bell_last = self.bell_scan = 0.0        # time.monotonic() of the last peek and the last look over the window
        self.bell_fresh = 0.0                        # ... until when the window counts as just changed (DOORBELL_FRESH)
        self.covered_since = None                    # since when another window covers the frame's place (standing by)
        self.in_session = False                      # the last round read a session (the place is kept when it ends)
        self.session_end = None                      # time.monotonic() when the last session ended (WGC_KEEP)
        self.frame_at = None                         # where in the client area a frame was last found (its corner)
        self.comp = None
        if addons is not None:
            self._make_companion(Path(addons))
        self.requests = queue.Queue()
        self.wake = threading.Event()               # set by request() and stop(): a waiting round ends early
        self.stopping = threading.Event()
        self.win = None                              # the game window as of the last look, None when there is none
        self.blocked = None                          # why the screen is not read: "restart" (files the running game
                                                     # does not know), "player" (player mode), None
        self.win_start = None                        # when its process started (Unix seconds)
        self.build = self.version = None             # the game's build number and file version, from the exe
        self.pid = None                              # the game process the Companion knows: (pid, start)
        self.said = set()
        self.wgc, self.wgc_seq, self.wgc_failed = None, 0, None   # wgc_failed: the window WGC refused (GDI for it)
        self.wgc_fresh = None                        # when WGC last showed a new picture (or started)
        self.roi, self.misses = ROI_SMALL, 0
        self.roi_at, self.last_search = (0, 0), 0.0  # where the region read starts (the player may move the frame)
        self.search_fails = 0                        # searches of the whole window in a row that found no frame
        self.gdi = GdiReader()                       # the GDI objects of the frame area's reads, kept on this thread
        self.same = None                             # the last frame decoded: (what was read, its box, its pixels)
        self.last_key, self.pitch = None, None
        self.geom = self.moving_since = self.last_move = self.relock_from = None
        self.failed_since, self.minimized_since = 0, None
        self.changes = []
        self.loops, self.busy, self.worst, self.bad = 0, 0.0, 0.0, 0
        self.unchanged = 0                           # reads that showed the last frame decoded again: not decoded
        self.started = time.time()
        state = state_dir()
        self.say_file, self.command_file = state / "say.txt", state / "command.txt"
        self.say_pos = self.say_file.stat().st_size if self.say_file.exists() else 0
        self.command_pos = self.command_file.stat().st_size if self.command_file.exists() else 0

    # --- the Companion ---------------------------------------------------------------------------------------------

    def _make_companion(self, addons):
        self.addons = addons
        self.comp = Companion(addons, log=self.log, ping_every=self.ping_every, on_debug=self.on_debug,
                              echo_debug=self.echo_debug)
        self.comp.before_load = self._before_load
        self.comp.on_client = self._on_client
        self.comp.on_session = self._on_session
        self.comp.on_pour = self._on_pour
        self.comp.on_up = self._on_up
        self.comp.on_open_failed = self._on_open_failed
        self.comp.on_bye = self._on_bye
        self.comp.on_place = self._on_place
        self.comp.quiet_now = self._quiet_now
        self.comp.settings(self.always, self.idle, self.by)
        self.comp.standby = stands_by(addons)

    def _on_open_failed(self, text):
        if self.on_open_failed is not None:
            self.on_open_failed(text)

    def _on_bye(self, why):
        if self.on_bye is not None:
            self.on_bye(why)

    def _quiet_now(self):
        return self.quiet_now() if self.quiet_now is not None else None

    def link_settings(self, always, idle, by=()):
        """(any thread) the daemon's settings: a session always, or one the addon ends after idle s with nothing passing;
        by: the titles of the apps that keep it always (the addon's panel names them). The Companion takes them on the
        loop's thread (step)"""
        self.always, self.idle, self.by = always, idle, tuple(by)

    def snap_source(self):
        """(worker thread) the WGC capture a snap reads, and whether it was started for it (then the caller stops it):
        the session's; standing by none runs (GDI would picture whatever covers the game), so one is started for this
        picture alone (Windows shows its border meanwhile). (None, False) when WGC is not in use or cannot start"""
        if self.wgc is not None:
            return self.wgc, False
        if self.capture != "wgc" or self.win is None:
            return None, False
        try:
            return WgcSource(self.win.hwnd, *ROI_FULL), True
        except Exception as e:
            self.log(f"WGC for a snap unavailable ({e}): GDI, anything over the game is in the picture")
            return None, False

    # --- the doorbell ----------------------------------------------------------------------------------------------

    def _load_bell(self):
        try:
            d = json.loads(self.bell_file.read_text(encoding="utf-8"))
            return int(d["x"]), int(d["y"])
        except (OSError, ValueError, KeyError, TypeError):
            return None

    def _keep_bell(self, x, y, why):
        """the frame's place (client pixels) for the doorbell, kept in state/doorbell.json"""
        place = (max(0, int(x)), max(0, int(y)))
        if place == self.bell:
            return
        self.bell = place
        self.log(f"doorbell at ({place[0]},{place[1]}) of the client area ({why})")
        try:
            self.bell_file.write_text(json.dumps(dict(x=place[0], y=place[1])), encoding="utf-8")
        except OSError as e:
            self.log(f"could not keep the doorbell's place: {e}")

    def _on_place(self, x, y, pw, ph):
        """a HELLO said where the frame is, in the game's physical pixels: the client area's when they are its size"""
        win = self.win
        if win is not None and pw and ph and win.w and win.h:
            x, y = x * win.w / pw, y * win.h / ph
        self._keep_bell(round(x), round(y), "the HELLO says")

    def _bell_at(self, win):
        """where a peek starts: MARGIN above and left of the frame's place (the default (0, 0) when not known), kept as
        the addon keeps the frame: on the screen with room for its biggest frame (a smaller window moved it)"""
        x, y = self.bell or (0, 0)
        x = min(x, max(0, win.w - ROOM[0]))
        y = min(y, max(0, win.h - ROOM[1]))
        return max(0, x - MARGIN), max(0, y - MARGIN)

    def _doorbell(self, win, comp):
        """standing by: no session, so no capture (WGC stopped: no border). A peek with GDI at the frame's place every
        DOORBELL_EVERY s (a frame there is the addon ringing: on_frame takes it as a session), and a look over the
        whole window every DOORBELL_SCAN s while the place is not known (DOORBELL_SCAN_KNOWN once it is)"""
        now = time.monotonic()
        if self.wgc is not None and (self.session_end is None or now - self.session_end >= WGC_KEEP):
            self.wgc.stop()
            self.wgc = None
            self.log("no session: only the doorbell is read (GDI, at the frame's place)")
        if now - self.bell_scan >= (DOORBELL_SCAN_KNOWN if self.bell and now >= self.bell_fresh else DOORBELL_SCAN):
            self.bell_scan = now
            self.search_fails, self.last_search = 0, 0.0
            self.frame_at = None
            self._search(win)                       # found: frame_at is the frame's corner
            if self.search_fails == 0 and self.frame_at is not None:
                self._keep_bell(*self.frame_at, "found on the screen")
                self.bell_last = 0.0                # peek there now
        if now - self.bell_last >= DOORBELL_EVERY:
            self.bell_last = now
            at = self._bell_at(win)
            self._cover(win, comp, at, now)
            t0 = time.perf_counter()
            try:
                img = grab_client(win, *ROI_SMALL, *at, reader=self.gdi)
            except OSError:
                img = None
            if img is not None:
                self.roi_at = at
                self._frame(win, img, ROI_SMALL, t0)
        if not comp.session:
            self.same, self.misses = None, 0
            self.gdi.close()

    def _cover(self, win, comp, at, now):
        """whether another window covers the frame's place: once it has for COVER_MIN s and does no more, the window
        counts as seen again (Companion.window_back: what waits in the game rings at once, not after its backoff)"""
        x, y = at
        if covered(win, x + MARGIN + 4, y + MARGIN + 4):
            if self.covered_since is None:
                self.covered_since = now
        elif self.covered_since is not None:
            if now - self.covered_since >= COVER_MIN:
                comp.window_back(f"the frame's place uncovered after {now - self.covered_since:.0f} s")
            self.covered_since = None

    def _on_up(self, sid):
        if self.on_up is not None:
            self.on_up(sid)

    def _on_session(self, sid, last_job):
        if self.on_session is not None:
            self.on_session(sid, last_job)

    def _on_pour(self, sid, key, i, m, data):
        if self.on_pour is not None:
            self.on_pour(sid, key, i, m, data)

    def _on_client(self, version, interface):
        """the game's own version and ## Interface (WoWBridge's HELLO): kept, the installer writes it into the tocs"""
        from ..installer.addons import remember_client
        if remember_client(version, interface):
            self.log(f"the game reports client {version} with Interface {interface}")

    def _before_load(self, addon, path):
        if self.before_load is not None:
            return self.before_load(addon, path)
        return None

    def companion(self):
        """the Companion, or a RuntimeError while the client folder is still unknown"""
        if self.comp is None:
            raise RuntimeError("the game folder is not known yet (no game window, no default folder): "
                               "start the game or pass --game")
        return self.comp

    # --- requests from other threads -------------------------------------------------------------------------------

    def request(self, fn, *args):
        """run fn(*args) on the loop's thread between rounds; the Future gets the result or the exception"""
        fut = Future()
        self.requests.put((fn, args, fut))
        self.wake.set()
        return fut

    def _serve_requests(self, limit=64):
        for _ in range(limit):
            try:
                fn, args, fut = self.requests.get_nowait()
            except queue.Empty:
                return
            if not fut.set_running_or_notify_cancel():
                continue
            try:
                fut.set_result(fn(*args))
            except BaseException as e:               # the caller gets it; the loop goes on
                fut.set_exception(e)

    def _wait(self, seconds):
        """the pause between rounds, cut short by a request or stop()"""
        if seconds > 0:
            self.wake.wait(seconds)
        self.wake.clear()

    def stop(self):
        self.stopping.set()
        self.wake.set()

    # --- the rounds ------------------------------------------------------------------------------------------------

    def _once(self, msg):
        if msg not in self.said:
            self.said.add(msg)
            self.log(msg)

    def _tick(self):
        if self.comp is not None and self.link:           # player mode: the link is off, no packet is written
            self.comp.tick()

    def _window(self):
        """the game window this round: the one found before, looked at again, between searches of the desktop at most
        every WINDOW_SEARCH (a search asks every top-level window's process: 2.3 ms with 600 windows, and the rounds
        come 20 times a second); one that has gone is searched for at once. A stand-in find_window is asked every round"""
        now = time.monotonic()
        if self.find_window is capture.find_window and self.win is not None and now - self.searched < WINDOW_SEARCH:
            win = capture.look_again(self.win)
            if win is not None:
                return win
        self.searched = now
        return self.find_window()

    def step(self):
        """one round: requests, the window, the command files, one read of the frame area, the link's clock"""
        self._serve_requests()
        if self.comp is not None and (self.comp.always, self.comp.idle, self.comp.by) != (self.always, self.idle, self.by):
            self.comp.settings(self.always, self.idle, self.by)
        win = self._window()
        if win is None:
            if self.win is not None:
                self.log("the game window is gone")
                self.said.discard("waiting for the game window")
            self.win = None                             # self.pid stays: the same process back is not a new one
            self.gdi.close()
            self.same = None
            self._gone()
            self._once("waiting for the game window")
            self._tick()
            self._wait(WINDOW_POLL)
            return
        start = process_start(win.pid) or 0
        if win.pid != (self.win.pid if self.win else None):
            # the launcher's .build.info has the real version ("1.60.1.70235"); the exe's version resource holds 16-bit
            # fields, too small for the build number, so it is only the fallback
            info = read_build_info(Path(win.exe).parent) if win.exe else None
            self.version = (info or {}).get("version") or (exe_version(win.exe) if win.exe else None)
            self.build = int(self.version.rsplit(".", 1)[-1]) if self.version else None
            self.win_start = start
        self.win = win
        if self.wait_restart and start < self.installed:
            self.blocked = "restart"
            self._once("the game was started before the install: fully exit and restart it")
            self._tick()
            self._wait(WINDOW_POLL)
            return
        if win.exe:
            running = Path(win.exe).parent / "Interface" / "AddOns"
            if self.comp is None:
                self._make_companion(running)
                self.log(f"game folder: {self.addons.parent.parent}")
            elif os.path.normcase(str(running)) != os.path.normcase(str(self.addons)):
                # the game runs from another folder than the one the loop started with (a moved or a new client, also
                # one without Interface\AddOns yet): the link only works through the running game's mailbox, and the
                # program's addons go there
                self.log(f"the game runs from {running.parent.parent}, not {self.addons.parent.parent}: following it")
                self._make_companion(running)
                self.pid = None
        if not self.link:                             # player mode: the window is followed, the screen is not read
            self.blocked = "player"
            self._wait(WINDOW_POLL)
            return
        if not MB.mail_dir(self.addons).is_dir():
            # WoWBridge is not in this client (a new client folder): no mailbox to write; Service.sync_addons brings it
            # along once the game is closed, and the game started after that connects
            self.blocked = "missing"
            self._once(f"WoWBridge is not installed in {self.addons.parent.parent}: "
                       "the program installs it once the game is closed")
            self._wait(WINDOW_POLL)
            return
        self.blocked = None
        comp = self.comp
        if (win.pid, int(start)) != self.pid:          # the start time too: Windows may give a new process the same pid
            # (a window right after the last process's, with no round without one between: another client that ran
            # beside it. Its addon may have read the slots already, so they are not emptied here: new_process goes on
            # after them for one that ran OLD_PROCESS s and more, and starts over for a younger one)
            comp.standby = stands_by(self.addons)      # what the game loaded at its start (an install comes before it)
            comp.new_process(f"P{win.pid}-{int(start)}", age=time.time() - start if start else None)
            self.pid = (win.pid, int(start))           # only once that worked: a failure is tried again next round
            self._game_gone()                          # what ran in the last process (its apps) does not run here
            self.geom = None
            self._window_changed()
        now = time.time()
        comp.hidden = bool(win.minimized)                   # (no session opens meanwhile: Companion.can_open)
        if win.minimized:                                   # nothing is drawn: no geometry to follow
            if self.minimized_since is None:
                self.minimized_since = now
                self.log("window minimized")
            comp.tick()
            self._wait(self.rate)
            return
        if self.minimized_since is not None:
            self.log(f"window restored after {now - self.minimized_since:.1f} s minimized")
            self.minimized_since, self.moving_since, self.relock_from, self.failed_since, self.geom = None, None, now, 0, None
            self._window_changed()
            if self.wgc is not None:
                # a capture that ran while the window was minimized may show nothing new after it comes back (on
                # 1.60.1.70790 / Windows 10 the link stayed down until a resize or a new capture): a new one, below
                self.wgc.stop()
                self.wgc = None
            self.changes.append(dict(at=round(now, 3), client=[win.w, win.h], origin=[win.x, win.y], dpi=win.dpi,
                                     changing=0, restored=True, relock=None, failed=0))
            comp.window_back("the window restored")
        g = (win.x, win.y, win.w, win.h, win.dpi)
        if self.geom is not None and g != self.geom:        # E2: moved, resized, another monitor or mode
            self.moving_since = self.moving_since or now
            self.last_move = now
            self._window_changed()
        self.geom = g
        if self.moving_since is not None and now - self.last_move >= SETTLE:
            self.log(f"window settled: client {win.w}x{win.h} at ({win.x},{win.y}), DPI {win.dpi}, "
                     f"after {now - self.moving_since:.1f} s of changes")
            self.changes.append(dict(at=round(now, 3), client=[win.w, win.h], origin=[win.x, win.y], dpi=win.dpi,
                                     changing=round(now - self.moving_since, 2), relock=None, failed=0))
            self.moving_since, self.relock_from, self.failed_since = None, now, 0
        if self.files:
            self._file_commands(win)
        if comp.standing_by() and not comp.session:
            if self.in_session:                     # a session just ended: the doorbell is where its frames were
                self.in_session = False
                self.session_end = time.monotonic()
                if self.frame_at is not None:
                    self._keep_bell(*self.frame_at, "where the session's frames were")
            self._doorbell(win, comp)
            comp.tick()
            self._wait(self.rate)
            return
        if not self.in_session:                     # a session begins: an opening's first read goes to the doorbell's
            self.in_session, self.frame_at = True, None     # place (a doorbell's found the frame already)
            if self.wgc is not None:                # the last one's capture, kept (WGC_KEEP): nothing new was read
                self.wgc_fresh = now                # from it meanwhile, which is no stall
            if comp.standing_by() and comp.opening is not None and self.bell is not None:
                self.roi_at = self._bell_at(win)
        if self.capture != self.capture_wanted:          # the settings changed, or a new window after a WGC failure
            if self.capture_wanted == "gdi" or self.wgc_failed != win.hwnd:
                self.capture = self.capture_wanted
        if self.capture == "wgc" and (self.wgc is None or self.wgc.hwnd != win.hwnd or self.wgc.closed):
            if self.wgc is not None:
                self.wgc.stop()
            try:
                self.wgc, self.wgc_seq, self.wgc_fresh = WgcSource(win.hwnd, *ROI_FULL), 0, now
                self.log(f"WGC capture of window {win.hwnd} started")
            except Exception as e:                  # an old Windows, no graphics device, or the capture refused
                self.log(f"WGC unavailable ({e}); reading the screen with GDI instead")
                self.capture, self.wgc, self.wgc_failed = "gdi", None, win.hwnd
        elif self.capture == "gdi" and self.wgc is not None:    # switched to GDI (settings)
            self.wgc.stop()
            self.wgc = None
        if self.wgc is not None:
            self.gdi.close()
        t0 = time.perf_counter()
        if self.misses >= MISSES_BEFORE_FULL and time.time() - self.last_search >= self._search_every():
            self._search(win)                       # the frame was moved (WoWBridge's /wb unlock), or is not up yet
        region = self.roi
        self._keep_inside(win)
        if self.wgc is not None:
            try:
                seq, img = self.wgc.read(*region, *self.roi_at)
            except OSError as e:                    # the window went away, or the graphics device was reset
                self._once(f"WGC read failed ({e}); starting the capture again")
                self.wgc.stop()
                self.wgc = None
                comp.tick()
                self._wait(0.5)
                return
            if img is None or seq == self.wgc_seq:  # the window has shown nothing new since the last read
                if self.wgc_fresh is not None and now - self.wgc_fresh >= WGC_STALE:
                    self._once(WGC_STALE_NOTE)          # said again only after new pictures came
                    self.wgc.stop()
                    self.wgc = None
                comp.tick()
                self._wait(self._rate())
                return
            self.said.discard(WGC_STALE_NOTE)
            self.wgc_seq, self.wgc_fresh = seq, now
        else:
            try:
                img = grab_client(win, *region, *self.roi_at, reader=self.gdi)
            except EmptyRegion:                     # nothing of the client area there: a read without a frame
                self.misses += 1
                comp.tick()
                self._wait(self._rate())
                return
            except OSError as e:                    # a UAC prompt, the lock screen or Ctrl+Alt+Del: no screen to read
                self._once(f"screen capture failed ({e}); retrying (a UAC prompt or the lock screen hides the desktop)")
                comp.tick()
                self._wait(0.5)
                return
            self.said.discard(next((m for m in self.said if m.startswith("screen capture failed")), None))
        self._frame(win, img, region, t0)
        comp.tick()
        self._wait(max(0.0, self._rate() - (time.perf_counter() - t0)))

    def _rate(self):
        """seconds between reads: LOST_RATE once MISSES_BEFORE_FULL reads in a row found no frame (the addon is off,
        the link too, or the frame is somewhere else: a search finds it), the rate asked for otherwise"""
        if self.comp is not None and self.comp.opening is not None:
            return self.rate                        # an opening: the frame comes any moment
        return max(self.rate, LOST_RATE) if self.misses >= MISSES_BEFORE_FULL else self.rate

    def _search_every(self):
        """seconds between searches of the whole window: FULL_SEARCH_EVERY, doubled for every failed one after the
        first (1, 1, 2, 4, 8, 8 ... s), at most FULL_SEARCH_MAX"""
        return min(FULL_SEARCH_MAX, FULL_SEARCH_EVERY * 2 ** max(0, self.search_fails - 1))

    def _keep_inside(self, win):
        """the region read starts inside the client area: a window made smaller may leave it past the right or bottom
        edge, where nothing can be read (the reads failed, and no search of the whole window followed). It moves in to
        the edge's last region, where the addon keeps the frame then (on the screen, ROOM from the edges)"""
        x, y = self.roi_at
        if x >= win.w:
            x = max(0, win.w - self.roi[0])
        if y >= win.h:
            y = max(0, win.h - self.roi[1])
        if (x, y) != self.roi_at:
            self.log(f"the region read at ({self.roi_at[0]},{self.roi_at[1]}) is outside the {win.w}x{win.h} client "
                     f"area: reading from ({x},{y})")
            self.roi_at = (x, y)

    def _window_changed(self):
        """the window moved, was resized, restored or is a new one: the frame is searched for at the first interval
        again, and a frame decoded before is not taken as still up; the doorbell looks over the whole window often for a
        while (DOORBELL_FRESH)"""
        self.search_fails = 0
        self.same = None
        self.bell_fresh = time.monotonic() + DOORBELL_FRESH

    def _gone(self):
        """no game window: when the process the Companion knew has exited too (not just its window, which may come
        back), its unread slots are emptied and what waited for it is dropped (Companion.game_gone)"""
        if self.pid is None or self.comp is None or not self.link or not self.pid[1]:   # start unknown: cannot tell
            return
        pid, start = self.pid
        now = process_start(pid)
        if now is not None and int(now) == start:     # still running
            return
        self.pid = None
        try:
            self.comp.game_gone()
        except OSError as e:
            self.log(f"the game has exited; its mailbox slots could not be emptied: {e}")
        self._game_gone()

    def _game_gone(self):
        if self.on_game_gone is not None:
            self.on_game_gone()

    def _file_commands(self, win):
        """lines appended to state/say.txt and state/command.txt"""
        comp = self.comp
        lines, self.say_pos = new_lines(self.say_file, self.say_pos)
        for line in lines:
            comp.say(line)
            self.log(f"say: {line}")
        lines, self.command_pos = new_lines(self.command_file, self.command_pos)
        for line in lines:
            self.log(f"command: {line}")
            if line.split()[0] == "snap":
                wgc, started = self.snap_source()
                try:
                    text = take_snap(line, win, wgc)
                finally:
                    if started:
                        wgc.stop()
                comp.note(f"snap: {text}")
                if comp.on_debug:
                    comp.on_debug("SNAP", text)
            else:
                comp.command(line)

    def _search(self, win):
        """the whole client area, for a frame that is not where it was read: found, the region read starts at its
        corner (less MARGIN); the frame finder takes 15 ms on a 1920 x 1001 window"""
        self.last_search = time.time()
        try:
            full = self.wgc.snapshot(timeout=0.5) if self.wgc is not None else grab_client(win)
        except OSError:
            return
        lk = locate(full) if full is not None else None
        if lk is None:
            self.search_fails += 1
            return
        self.search_fails = 0
        self.frame_at = (int(lk.ox - lk.px), int(lk.oy - lk.py))      # the frame's corner in the client area
        at = (max(0, int(lk.ox - lk.px) - MARGIN), max(0, int(lk.oy - lk.py) - MARGIN))   # the quiet zone's corner
        if at != self.roi_at:
            self.log(f"frame found at ({int(lk.ox - lk.px)},{int(lk.oy - lk.py)}) of the client area: reading from there")
            self.roi_at = at
        self.misses = 0

    def _follow(self, lk):
        """the region read starts MARGIN above and left of the frame, wherever in the region it was found: a frame
        dragged within the region would otherwise leave the biggest ones (a long message's parts) partly outside it"""
        at = (max(0, self.roi_at[0] + int(lk.ox - lk.px) - MARGIN), max(0, self.roi_at[1] + int(lk.oy - lk.py) - MARGIN))
        if abs(at[0] - self.roi_at[0]) > MARGIN // 2 or abs(at[1] - self.roi_at[1]) > MARGIN // 2:
            self.roi_at = at

    def _read_key(self, win, img, region):
        """what a read was of: the same window and process, capture, region and place; a frame decoded from one read
        is only taken as still up in a read of the same"""
        return win.hwnd, win.pid, self.capture, self.wgc is not None, tuple(region), self.roi_at, img.shape

    def _unchanged(self, key, img):
        """the frame decoded last is still up: this read is of the same and its box (quiet zone included) holds the
        same pixels. The addon flips the toggle cell on every frame it draws, so a new frame changes the box. Not while
        the window moves or the frame is to be locked again after a change (that is logged on the next decode)"""
        same = self.same
        if same is None:
            return False
        if same[0] != key or self.relock_from is not None or self.moving_since is not None:
            self.same = None
            return False
        y0, y1, x0, x1 = same[1]
        return np.array_equal(img[y0:y1, x0:x1], same[2])

    def _remember(self, key, img, lk):
        """keep the box of the frame just decoded (the quiet zone around it), to tell when the next reads show it again"""
        h, w = img.shape[:2]
        x0, y0 = max(0, int(np.floor(lk.ox - lk.px))), max(0, int(np.floor(lk.oy - lk.py)))
        x1 = min(w, int(np.ceil(lk.ox + (lk.W + 1) * lk.px)))
        y1 = min(h, int(np.ceil(lk.oy + (lk.H + 1) * lk.py)))
        self.same = (key, (y0, y1, x0, x1), img[y0:y1, x0:x1].copy()) if x1 > x0 and y1 > y0 else None

    def _frame(self, win, img, region, t0):
        """one image of the frame area: the frame decoded last still up is not decoded again; otherwise locate,
        decode, hand a new frame to the Companion"""
        comp = self.comp
        read = self._read_key(win, img, region)
        if self._unchanged(read, img):
            dt = time.perf_counter() - t0
            self.loops, self.busy, self.worst = self.loops + 1, self.busy + dt, max(self.worst, dt)
            self.misses, self.search_fails, self.unchanged = 0, 0, self.unchanged + 1
            return
        lk = locate(img)
        dec = decode(img, lk) if lk is not None else None
        dt = time.perf_counter() - t0
        self.loops, self.busy, self.worst = self.loops + 1, self.busy + dt, max(self.worst, dt)
        self.misses = 0 if lk is not None else self.misses + 1
        self.same = None
        if lk is not None:
            self.search_fails = 0
            self.frame_at = (self.roi_at[0] + int(lk.ox - lk.px), self.roi_at[1] + int(lk.oy - lk.py))
            self._follow(lk)
        if dec is None:
            return
        if not dec.ok:
            self.bad += 1
            self.failed_since += 1
            return
        now = time.time()
        if self.relock_from is not None:
            self.changes[-1].update(relock=round(now - self.relock_from, 3), failed=self.failed_since,
                                    pitch=[round(lk.px, 3), round(lk.py, 3)], frame_origin=[round(lk.ox, 1), round(lk.oy, 1)])
            self.log(f"re-locked {now - self.relock_from:.2f} s after the window settled: pitch {lk.px:.3f}x{lk.py:.3f}, "
                     f"origin ({lk.ox:.1f},{lk.oy:.1f}), {self.failed_since} reads not decoded meanwhile")
            self.relock_from = None
        if self.pitch is not None and abs(lk.px - self.pitch) > 0.01 and self.moving_since is None:
            self.log(f"frame pitch now {lk.px:.3f} px (was {self.pitch:.3f})")   # while settled; mid-drag DWM stretches
        self.pitch = lk.px
        if self.moving_since is None:
            self._remember(read, img, lk)
        h = dec.header
        key = (h["session"], h["type"], h["msg"], h["part"])
        if key == self.last_key:                  # the same frame stays up for several reads
            return
        self.last_key = key
        if h["type"] == F.TYPE_PROBE:             # a probe frame (/wb diag): one line of diagnostics
            d = parse_diag(dec.payload)
            self.log(f"probe frame: client {win.w}x{win.h}, game reports physical {d.get('pw')}x{d.get('ph')} window "
                     f"{d.get('gw')} UI scale {d.get('es')}; pitch {lk.px:.3f}")
        comp.on_frame(h["type"], h["session"], h["msg"], dec.payload, h["part"], h["parts"])

    def run(self, stop_when=None):
        """rounds until stop() (or stop_when() says so); a round that fails is logged, the next one goes on"""
        self.log("capture: " + ("Windows Graphics Capture of the game window (works when covered; Windows 10 shows a yellow border)"
                                if self.capture == "wgc" else "GDI from the screen (keep the game's top-left corner uncovered)"))
        try:
            while not self.stopping.is_set() and not (stop_when is not None and stop_when()):
                try:
                    self.step()
                except Exception:
                    self.log("loop error: " + traceback.format_exc().rstrip())
                    self._wait(0.5)
        finally:
            if self.comp is not None and self.link and self.win is not None:
                try:
                    self.comp.farewell()            # "bye": an addon that stands by ends the session going on
                except Exception as e:
                    self.log(f"could not say bye: {e!r}")
            if self.wgc is not None:
                self.wgc.stop()
                self.wgc = None
            self.gdi.close()                        # on this thread, which made them
            self._serve_requests()                  # nobody waits forever on a request made at the very end

    # --- what the daemon shows -------------------------------------------------------------------------------------

    def game_status(self):
        """the game window as of the last look, for /api/status"""
        win = self.win
        if win is None:
            return dict(found=False, pid=None, build=None, version=None, client=None, start=None, minimized=None, exe=None)
        return dict(found=True, pid=win.pid, build=self.build, version=self.version, client=dict(w=win.w, h=win.h),
                    start=self.win_start, minimized=win.minimized, exe=win.exe)

    def report(self):
        """the link report (transport.link.Companion.report) with the host's numbers, for logs/link-<time>.json"""
        rep = self.comp.report() if self.comp is not None else dict(stats=dict(packets=0, first_slot=None, last_slot=None,
                                                                             data=0, dups=0), ping=dict(n=0, avg=None, p95=None, max=None))
        rep["window_changes"] = self.changes
        rep["capture"] = self.capture
        rep["host"] = dict(seconds=round(time.time() - self.started, 1), reads=self.loops,
                           read_ms_avg=round(self.busy / max(self.loops, 1) * 1000, 1), read_ms_max=round(self.worst * 1000, 1),
                           not_decoded=self.bad, unchanged=self.unchanged)
        return rep


def main():
    ap = argparse.ArgumentParser(prog="wuxian companion", description=__doc__.split("\n")[0])
    ap.add_argument("--say", action="append", default=[], help="text to send after the handshake (repeatable)")
    ap.add_argument("--ping-every", type=float, default=10.0, help="seconds between pings (round-trip time)")
    ap.add_argument("--duration", type=float, default=0, help="stop after this many seconds (0 = until Ctrl+C)")
    ap.add_argument("--rate", type=float, default=0.05, help="seconds between screen reads")
    ap.add_argument("--capture", choices=("gdi", "wgc"), default="gdi",
                    help="gdi: the screen (the corner must be visible); wgc: the window itself, also when covered")
    ap.add_argument("--no-wait-restart", action="store_true", help="do not wait for the game to restart after the install")
    ap.add_argument("--game", help="client folder that holds Interface\\AddOns")
    args = ap.parse_args()
    state, logs = state_dir(), logs_dir()
    loop = CompanionLoop(addons_dir(args.game), capture=args.capture, rate=args.rate, ping_every=args.ping_every,
                         wait_restart=not args.no_wait_restart, installed=installed_at(),
                         on_debug=debug_writer(logs / "debug.log"))
    for text in args.say:
        loop.comp.say(text)
    stop_file = state / "companion.stop"
    if stop_file.exists():
        stop_file.unlink()
    deadline = time.time() + args.duration if args.duration else None
    try:
        loop.run(stop_when=lambda: (deadline is not None and time.time() >= deadline) or stop_file.exists())
    except KeyboardInterrupt:
        pass
    rep = loop.report()
    path = logs / f"link-{time.strftime('%Y%m%d-%H%M%S')}.json"
    path.write_text(json.dumps(rep, ensure_ascii=False, indent=1), encoding="utf-8")
    p = rep["ping"]
    log(f"{rep['stats']['packets']} packets written (slots {rep['stats']['first_slot']}-{rep['stats']['last_slot']}), "
        f"{rep['stats']['data']} messages read, {rep['stats']['dups']} shown again; ping n={p['n']} avg={p['avg']} "
        f"p95={p['p95']} max={p['max']}; saved {path}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
