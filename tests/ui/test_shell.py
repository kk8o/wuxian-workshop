"""The shell (wuxianworkshop/ui/shell.py) without opening a window: the WebView2 gate, the arguments, the fake backend,
and the closing / quit sequence against a stand-in window."""
import json
import os
import sys
import tempfile
import threading
import time
import types
import unittest
import urllib.request
from unittest.mock import Mock, call, patch

from wuxianworkshop.ui import shell, webview2


class StandInWindow:
    def __init__(self):
        self.calls = []

    def hide(self):
        self.calls.append("hide")

    def show(self):
        self.calls.append("show")

    def restore(self):
        self.calls.append("restore")

    def destroy(self):
        self.calls.append("destroy")

    def evaluate_js(self, script):
        self.calls.append(("js", script))

    def load_url(self, url):
        self.calls.append(("url", url))

    def load_html(self, html):
        self.calls.append(("html", html))


class StandInBackend:
    def __init__(self):
        self.stopped = False
        self.url = "http://127.0.0.1:1/"

    def stop(self):
        self.stopped = True


class Clock:
    """the shell's time in a test: sleep() moves it on at once"""

    def __init__(self):
        self.now = 0.0

    def time(self):
        return self.now

    def sleep(self, seconds):
        self.now += seconds


class WithoutWebView2(unittest.TestCase):
    def test_declined_install_exits(self):
        with patch.object(webview2, "missing", return_value=["webview2"]), \
                patch.object(webview2, "ensure", return_value=False) as ensure, \
                patch.object(shell, "start_backend") as backend:
            self.assertEqual(shell.run_app([]), shell.EXIT_NO_WEBVIEW2)
        ensure.assert_called_once_with(["webview2"])
        backend.assert_not_called()

    def test_installed_then_the_window_opens(self):
        with patch.object(webview2, "missing", return_value=["dotnet", "webview2"]), \
                patch.object(webview2, "ensure", return_value=True), \
                patch.object(shell, "running_instance", return_value=None), \
                patch.object(shell, "take_instance", return_value=None), \
                patch.object(shell, "start_backend", return_value=(StandInBackend(), "")), \
                patch.object(shell.Shell, "run", autospec=True, return_value=0) as run:
            self.assertEqual(shell.run_app([]), 0)
        run.assert_called_once()


class OldCrashes(unittest.TestCase):
    """WebView2's crash dumps under a stand-in user data folder (never the real one): older than CRASH_DAYS go"""

    def test_old_dumps_go(self):
        with tempfile.TemporaryDirectory() as tmp:
            pad = os.path.join(tmp, "EBWebView", "Crashpad")
            os.makedirs(os.path.join(pad, "reports"))
            old, new, other = (os.path.join(pad, "reports", "a.dmp"), os.path.join(pad, "reports", "b.dmp"),
                               os.path.join(tmp, "EBWebView", "Local State"))
            for f in (old, new, other):
                with open(f, "w") as fh:
                    fh.write("x")
            past = time.time() - 86400 * (shell.CRASH_DAYS + 1)
            os.utime(old, (past, past))
            os.utime(other, (past, past))                      # not in Crashpad: left alone
            self.assertEqual(shell.old_crashes_gone(tmp), 1)
            self.assertEqual((os.path.exists(old), os.path.exists(new), os.path.exists(other)), (False, True, True))
            self.assertEqual(shell.old_crashes_gone(os.path.join(tmp, "none")), 0)


class Arguments(unittest.TestCase):
    def test_defaults(self):
        ns = shell.parse_args([])
        self.assertEqual((ns.mode, ns.capture, ns.game, ns.fake, ns.debug, ns.background),
                         (None, None, None, None, False, False))          # None: what the 设置 page saved
        self.assertTrue(shell.parse_args(["--background"]).background)

    def test_fake(self):
        self.assertEqual(shell.parse_args(["--fake"]).fake, "auto")
        self.assertEqual(shell.parse_args(["--fake", "http://127.0.0.1:8765/"]).fake, "http://127.0.0.1:8765/")
        self.assertEqual(shell.parse_args(["--mode", "player", "--capture", "gdi"]).mode, "player")

    def test_remote_backend(self):
        remote = shell.RemoteBackend("http://127.0.0.1:8765")
        self.assertEqual((remote.url, remote.port), ("http://127.0.0.1:8765/", 8765))
        remote.stop()


class FakeBackend(unittest.TestCase):
    def test_fake_api_in_this_process(self):
        handle = shell.start_fake()
        try:
            self.assertTrue(handle.url.startswith("http://127.0.0.1:"))
            with urllib.request.urlopen(handle.url + "api/session", timeout=5) as resp:
                self.assertEqual(json.load(resp)["token"], handle.token)
        finally:
            handle.stop()

    def test_fake_url_is_remote(self):
        self.assertIsInstance(shell.start_fake("http://127.0.0.1:8765/"), shell.RemoteBackend)

    def test_no_daemon_json_means_no_running_instance(self):
        with patch("wuxianworkshop.daemon.api.read_daemon_json", return_value=None):
            self.assertIsNone(shell.running_instance())
        self.assertIsNone(shell.running_instance({"port": 1, "token": "x"}))      # nothing listens on port 1

    def test_already_running_instance_is_shown(self):
        info = {"port": 4321, "token": "t"}
        with patch.object(webview2, "missing", return_value=[]), \
                patch.object(shell, "start_backend", side_effect=shell.AlreadyRunning(info)), \
                patch.object(shell, "running_instance", return_value=(info, True)) as found:
            self.assertEqual(shell.run_app(["--fake"]), 0)
        found.assert_called_once_with(info, show=True)


class RunningDaemon(unittest.TestCase):
    """a daemon is already running when the program starts"""

    info = {"port": 4321, "token": "t", "url": "http://127.0.0.1:4321/"}

    def run_app(self, argv, found):
        with patch.object(webview2, "missing", return_value=[]), \
                patch.object(shell, "running_instance", return_value=found) as self.look, \
                patch.object(shell, "start_backend") as start, \
                patch.object(shell.Shell, "run", autospec=True, return_value=7) as run:
            code = shell.run_app(argv)
        return code, start, run

    def test_its_window_was_shown(self):
        code, start, run = self.run_app([], (self.info, True))
        self.assertEqual(code, 0)
        start.assert_not_called()
        run.assert_not_called()
        self.look.assert_called_once_with(show=True)

    def test_without_a_window_this_one_shows_its_page(self):
        """`wuxian serve` runs: double-clicking the program must still bring up a window, on that daemon's page"""
        code, start, run = self.run_app([], (self.info, False))
        self.assertEqual(code, 7)
        start.assert_not_called()
        backend = run.call_args[0][0].backend
        self.assertIsInstance(backend, shell.AttachedBackend)
        self.assertEqual((backend.url, backend.port, backend.token), ("http://127.0.0.1:4321/", 4321, "t"))

    def test_background_start_has_nothing_to_do(self):
        for shown in (True, False):
            code, start, run = self.run_app(["--background"], (self.info, shown))
            self.assertEqual(code, 0)
            run.assert_not_called()
            self.look.assert_called_once_with(show=False)            # not asked to show: its window may be hidden

    def test_background_start_does_not_ask_for_the_window(self):
        """a --background start only asks whether the daemon answers (GET /api/status): a POST /api/show would bring up
        the window of a program that a client started with --background a moment earlier"""
        handle = shell.start_fake()
        try:
            info = {"port": handle.port, "token": handle.token}

            def shows():
                return [e for e in list(handle.fake.logs) if e["text"].startswith("show:")]
            self.assertEqual(shell.running_instance(info, show=False), (info, False))
            self.assertEqual(shows(), [])
            self.assertEqual(shell.running_instance(info), (info, True))
            self.assertEqual(len(shows()), 1)
            self.assertIsNone(shell.running_instance({"port": 1, "token": "x"}, show=False))   # nothing listens
        finally:
            handle.stop()

    def test_background_start_without_webview2_runs_the_daemon_alone(self):
        with patch.object(webview2, "missing", return_value=["webview2"]), \
                patch.object(webview2, "ensure") as ensure, \
                patch.object(shell, "run_headless", return_value=0) as headless:
            self.assertEqual(shell.run_app(["--background", "--capture", "gdi"]), 0)
        ensure.assert_not_called()                                   # no dialog for a client's start
        self.assertEqual(headless.call_args[0][0].capture, "gdi")

    def test_attached_backend_against_the_fake_api(self):
        handle = shell.start_fake()
        try:
            info = {"port": handle.port, "token": handle.token}
            deadline = time.time() + 30          # its first answer may take longer than a request waits (2 s) on a busy
            while shell._request(info, "GET", "/api/status") is None and time.time() < deadline:   # CI runner
                time.sleep(0.1)
            self.assertEqual(shell.running_instance(info), (info, True))         # the fake says its window showed
            attached = shell.AttachedBackend(info)
            self.assertTrue(attached.alive())
            attached.stop()                                                     # 退出: POST /api/quit
            self.assertTrue(any(e["text"] == "quit requested" for e in list(handle.fake.logs)))
            self.assertFalse(shell.AttachedBackend({"port": 1, "token": "x"}).alive())
        finally:
            handle.stop()

    def test_window_closes_when_the_attached_daemon_stops(self):
        app = shell.Shell(StandInBackend(), shell.parse_args([]))
        app.window = StandInWindow()
        looks = iter([False, False, True, False, False, False])   # a slow answer between misses starts the count again
        app.backend.alive = lambda: next(looks)
        app.watch_backend(every=0.01, misses=3)
        self.assertTrue(app.quitting)
        self.assertEqual(app.window.calls, ["destroy"])
        self.assertEqual(next(looks, "all looked"), "all looked")
        app.shutdown()
        self.assertFalse(app.backend.stopped)                     # gone by itself: not asked to quit (it may be slow)


class LostTheRace(unittest.TestCase):
    """another start took the mutex a moment earlier and answers only once it listens (2026-10-08: `wuxian status`
    started `app --background` half a second after the program; it asked once, too early, and stayed as a hidden error
    page that kept files in dist open after `wuxian quit`). Such a start opens no window first (take_instance finds the
    mutex taken): the old way, the winner waited for windowless"""

    info = {"port": 4321, "token": "t", "url": "http://127.0.0.1:4321/"}

    def run_app(self, argv, answers, error=None):
        """answers: running_instance()'s, the first one for the look before start_backend"""
        clock = Clock()
        with patch.object(webview2, "missing", return_value=[]), \
                patch.object(shell, "time", clock), \
                patch.object(shell, "take_instance", return_value=None), \
                patch.object(shell, "start_backend", side_effect=error or shell.AlreadyRunning(None)), \
                patch.object(shell, "running_instance", side_effect=answers) as found, \
                patch.object(shell.Shell, "run", autospec=True, return_value=7) as run:
            code = shell.run_app(argv)
        return code, found, run, clock

    def test_the_program_waits_for_the_winner(self):
        """daemon.json is written once the winner listens: the one there when the mutex was found taken (here what a
        killed daemon left) is tried once, then daemon.json is read again"""
        stale = {"port": 1, "token": "old"}
        code, found, run, clock = self.run_app([], [None, None, None, (self.info, True)],
                                               error=shell.AlreadyRunning(stale))
        self.assertEqual(code, 0)                                     # its window was shown
        run.assert_not_called()                                       # no window here, not even for a moment
        self.assertEqual(found.call_args_list, [call(show=True), call(stale, show=True), call(None, show=True),
                                                call(None, show=True)])
        self.assertLess(clock.now, shell.WINNER_WAIT)

    def test_the_program_shows_the_winners_page_when_it_has_no_window(self):
        with patch.object(shell.AttachedBackend, "claim", return_value=True):
            code, found, run, clock = self.run_app([], [None, (self.info, False)])
        self.assertEqual(code, 7)
        self.assertIsInstance(run.call_args[0][0].backend, shell.AttachedBackend)

    def test_background_start_hands_over_to_the_winner(self):
        code, found, run, clock = self.run_app(["--background"], [None, None, (self.info, False)])
        self.assertEqual(code, 0)
        run.assert_not_called()
        self.assertEqual(found.call_count, 3)
        self.assertEqual({c.kwargs["show"] for c in found.call_args_list}, {False})      # its window stays hidden

    def test_background_start_without_an_answer_exits(self):
        """no hidden error page: the client that started it waits for a daemon and reports that none came up"""
        with self.assertLogs(shell.log, "INFO") as logs:
            code, found, run, clock = self.run_app(["--background"], lambda info=None, show=True: None)
        self.assertEqual(code, 1)
        run.assert_not_called()
        self.assertGreaterEqual(clock.now, shell.WINNER_WAIT)          # it waited for the winner first
        self.assertIn("ERROR", [r.levelname for r in logs.records])

    def test_the_program_shows_the_note_when_the_winner_hangs(self):
        with self.assertLogs(shell.log, "ERROR"):
            code, found, run, clock = self.run_app([], lambda info=None, show=True: None)
        self.assertEqual(code, 7)
        app = run.call_args[0][0]
        self.assertIsNone(app.backend)
        self.assertTrue(app.note)
        self.assertGreaterEqual(clock.now, shell.WINNER_WAIT)

    def test_a_background_start_that_cannot_start_the_daemon(self):
        """no error page in a hidden window: a background start exits"""
        with self.assertLogs(shell.log, "ERROR"):
            code, found, run, clock = self.run_app(["--background"], [None], error=RuntimeError("the HTTP server did not start"))
        self.assertEqual(code, 1)
        run.assert_not_called()


class StandInLock:
    def __init__(self):
        self.released = False

    def release(self):
        self.released = True


class WindowFirst(unittest.TestCase):
    """a start with a window that took the daemon's mutex opens the window before its daemon, which starts while
    WebView2 does (Starting)"""

    def window_up(self, result=None, error=None):
        """run_app as far as Shell.run (a stand-in that only records the Shell), then the window: start(), arrive()"""
        seen, lock = {}, StandInLock()

        def run(app):
            seen["app"] = app
            return 0
        with patch.object(webview2, "missing", return_value=[]), \
                patch.object(shell, "running_instance", return_value=None), \
                patch.object(shell, "take_instance", return_value=lock), \
                patch.object(shell, "start_backend", return_value=result, side_effect=error) as start, \
                patch.object(shell.Shell, "run", autospec=True, side_effect=run):
            self.assertEqual(shell.run_app([]), 0)
            app = seen["app"]
            self.assertIsInstance(app.backend, shell.Starting)
            start.assert_not_called()                                # not before the window has loaded .NET
            app.window = StandInWindow()
            app.backend.start()                                      # on_before_show
            arrived = app.arrive(app.backend)
        self.assertIs(start.call_args[0][1], lock)                  # the daemon gets the mutex taken for it
        return app, arrived

    def test_the_page_comes_once_the_daemon_listens(self):
        backend = StandInBackend()
        app, arrived = self.window_up(result=(backend, ""))
        self.assertTrue(arrived)
        self.assertIs(app.backend, backend)
        self.assertEqual(app.window.calls, [("url", backend.url)])

    def test_a_daemon_that_cannot_start(self):
        """the error page, also when WebView2 is not up yet: it loads the window's html then, which is set too"""
        with self.assertLogs(shell.log, "ERROR"):
            app, arrived = self.window_up(error=RuntimeError("the HTTP server did not start"))
        self.assertFalse(arrived)
        self.assertEqual(app.window.calls, [("html", app.window.html)])
        self.assertIn("the HTTP server did not start", app.window.html)

    def test_a_start_that_stops_short(self):
        """what start_or_join lets through (a SystemExit) is shown, not taken for another start's daemon"""
        with self.assertLogs(shell.log, "ERROR"):
            app, arrived = self.window_up(error=SystemExit(3))
        self.assertFalse(arrived)
        self.assertNotIn("destroy", app.window.calls)
        self.assertIn("SystemExit", app.window.html)

    def test_its_hooks_even_when_the_page_does_not_load(self):
        backend = StandInBackend()
        backend.on_show = None
        with patch.object(StandInWindow, "load_url", side_effect=RuntimeError("WebView2 has gone")), \
                self.assertLogs(shell.log, "ERROR"):
            app, arrived = self.window_up(result=(backend, ""))
        self.assertTrue(arrived)                                     # after_start hooks on_show / on_quit then
        self.assertIs(app.backend, backend)

    def test_quit_before_the_page(self):
        """退出 while the daemon starts: the tray icon goes at once, the daemon once it has started; no page loads"""
        backend = StandInBackend()
        app = shell.Shell(shell.Starting(shell.parse_args([])), shell.parse_args([]))
        app.window = StandInWindow()
        app.tray = Mock()
        gate = threading.Event()

        def slow(args, lock=None):
            gate.wait(5)
            return backend, ""
        with patch.object(shell, "start_backend", side_effect=slow):
            app.backend.start()
            app.quit()
            stopping = threading.Thread(target=app.shutdown)
            stopping.start()
            for _ in range(100):                                     # shutdown() waits for the daemon ...
                if app.tray.stop.called:
                    break
                time.sleep(0.01)
            app.tray.stop.assert_called()                            # ... the icon went first
            gate.set()
            stopping.join(5)
        self.assertTrue(backend.stopped)
        self.assertFalse(app.arrive(app.backend))
        self.assertEqual(app.window.calls, ["destroy"])

    def test_a_window_that_never_came_up(self):
        starting = shell.Starting(shell.parse_args([]))
        starting.stop()                                              # never started: nothing to wait for ...
        self.assertTrue(starting.done.is_set())                      # ... and arrive() waits no more either


def start_daemon(case, window):
    """a daemon in this process for one test (case): the program's, its window not up yet (window=True, no on_show), or
    one without a window (`wuxian serve`); a test home and mutex, never the user's daemon"""
    from wuxianworkshop.daemon import server
    from wuxianworkshop.daemon.companion import CompanionLoop
    tmp = tempfile.TemporaryDirectory()
    case.addCleanup(tmp.cleanup)
    env = patch.dict(os.environ, {"WUXIAN_HOME": tmp.name, "WUXIAN_MUTEX": rf"Local\WuxianWorkshopShell{os.getpid()}"})
    env.start()
    case.addCleanup(env.stop)
    handle = server.start(worker_factory=lambda on_debug, log: CompanionLoop(
        None, find_window=lambda: None, files=False, on_debug=on_debug, log=log), window=window)
    case.addCleanup(handle.stop)
    return handle


class WindowComingUp(unittest.TestCase):
    """the program's daemon listens (daemon.json is written) seconds before its window is up: pywebview runs after_start,
    which sets on_show, while it makes the window. A second start in that gap (the program opened twice, or opened while
    a client's `app --background` starts) must open no second window and tray icon on that daemon's page; a --background
    start must not bring up a window that is hidden on purpose"""

    def test_the_program_tells_its_daemon_that_a_window_comes(self):
        from wuxianworkshop.daemon import server
        with patch.object(server, "start", return_value="handle") as start:
            self.assertEqual(shell.start_backend(shell.parse_args(["--background"])), ("handle", ""))
        self.assertIs(start.call_args.kwargs["window"], True)

    def start_daemon(self):
        return start_daemon(self, window=True)

    def run_app(self, argv, handle):
        with patch.object(webview2, "missing", return_value=[]), \
                patch.object(handle, "show", wraps=handle.show) as asked, \
                patch.object(shell.Shell, "run", autospec=True, return_value=7) as run:
            code = shell.run_app(argv)
        return code, asked, run

    def test_a_second_start_before_the_window_is_up(self):
        handle = self.start_daemon()
        code, asked, run = self.run_app([], handle)
        self.assertEqual(code, 0)                                    # handed over ...
        run.assert_not_called()                                      # ... no second window
        asked.assert_called()
        shown = threading.Event()
        handle.on_show = shown.set                                   # the window is up: it shows, as asked
        self.assertTrue(shown.wait(5))

    def test_a_background_start_leaves_the_window_hidden(self):
        handle = self.start_daemon()
        shown = threading.Event()
        handle.on_show = shown.set                                   # the window is up, hidden
        code, asked, run = self.run_app(["--background"], handle)
        self.assertEqual(code, 0)
        run.assert_not_called()
        asked.assert_not_called()                                    # only asked whether it answers
        self.assertFalse(shown.is_set())


@unittest.skipUnless(sys.platform == "win32", "named kernel objects")
class OneAttachedWindow(unittest.TestCase):
    """`wuxian serve` runs, without a window of its own: the program's first start opens one on its page; a later start
    shows that one instead of opening another (and another tray icon), also while it is still opening"""

    info = {"port": 4321, "token": "t", "url": "http://127.0.0.1:4321/"}

    def setUp(self):
        name = patch.object(shell, "WINDOW_NAME", rf"Local\WuxianWorkshopWindowTest{os.getpid()}.")    # not the user's
        name.start()
        self.addCleanup(name.stop)

    def start(self):
        """a start that found the daemon running without a window"""
        return shell.join_running((self.info, False), shell.parse_args([]))

    def test_a_later_start_shows_the_window(self):
        shown, later = threading.Event(), []

        def window_up(app):                                          # the first start's window: after_start hooks
            app.backend.on_show = shown.set                          # on_show ...
            later.append(self.start())                               # ... and the program is opened again
            self.assertTrue(shown.wait(5))
            return 7
        with patch.object(shell.Shell, "run", autospec=True, side_effect=window_up) as run:
            self.assertEqual(self.start(), 7)
            self.assertEqual((later, run.call_count), ([0], 1))      # no second window
            run.side_effect, run.return_value = None, 8
            self.assertEqual(self.start(), 8)                        # that window has gone: a start opens its own

    def test_an_ask_while_the_window_opens_is_kept(self):
        shown, later = threading.Event(), []

        def window_up(app):
            later.append(self.start())                               # opened again before the first window is up
            app.backend.on_show = shown.set                          # now it is: it shows, as asked
            self.assertTrue(shown.wait(5))
            return 7
        with patch.object(shell.Shell, "run", autospec=True, side_effect=window_up) as run:
            self.assertEqual(self.start(), 7)
        self.assertEqual((later, run.call_count), ([0], 1))

    def test_a_window_mutex_it_may_not_open_is_another_window(self):
        """the window's mutex made by a start run as administrator (this one not, or the other way round): CreateMutexW
        gives no handle and ERROR_ACCESS_DENIED; that window is there, so this start opens none (as instance.py)"""
        import subprocess
        from tests.daemon.test_instance import HOLDER
        name = rf"Local\WuxianWorkshopWindowDenied{os.getpid()}"
        child = subprocess.Popen([sys.executable, "-I", "-c", HOLDER, name], stdin=subprocess.PIPE,
                                 stdout=subprocess.PIPE, text=True)
        try:
            self.assertEqual(child.stdout.readline().strip(), "held")
            signal = shell.WindowSignal(name)
            try:
                self.assertFalse(signal.take())
                self.assertIsNone(signal.mutex)
            finally:
                signal.close()
        finally:
            child.stdin.close()
            child.wait(10)
            child.stdout.close()

    def test_on_a_daemon_without_a_window(self):
        """the whole way: POST /api/show answers shown=false, the first start attaches, the second shows its window"""
        start_daemon(self, window=False)
        shown, later = threading.Event(), []

        def window_up(app):
            app.backend.on_show = shown.set
            later.append(shell.run_app([]))
            self.assertTrue(shown.wait(5))
            return 7
        with patch.object(webview2, "missing", return_value=[]), \
                patch.object(shell.Shell, "run", autospec=True, side_effect=window_up) as run:
            self.assertEqual(shell.run_app([]), 7)
        self.assertIsInstance(run.call_args[0][0].backend, shell.AttachedBackend)
        self.assertEqual((later, run.call_count), ([0], 1))


class ClosingAndQuitting(unittest.TestCase):
    def setUp(self):
        self.app = shell.Shell(StandInBackend(), shell.parse_args([]))
        self.app.window = StandInWindow()

    def test_closing_hides_until_quit(self):
        self.assertIs(self.app.on_closing(), False)                    # cancel the close ...
        self.assertEqual(self.app.window.calls, ["hide"])              # ... and hide instead
        self.app.quit()                                                # the tray's 退出: flag, then destroy
        self.assertTrue(self.app.quitting)
        self.assertEqual(self.app.window.calls[-1], "destroy")
        self.assertIs(self.app.on_closing(), True)                     # now the window may really close
        self.app.quit()                                                # a second 退出 does nothing more
        self.assertEqual(self.app.window.calls.count("destroy"), 1)

    def test_the_page_is_told_before_the_window_hides(self):
        """WebView2 learns that a hidden window's page is not seen only through its control, and WinForms passes on a
        change it can see only: the control is hidden while the window still shows, and shown before the window is"""
        window = self.app.window

        class Control:
            def __setattr__(self, name, value):
                window.calls.append((name, value))
        window.native = types.SimpleNamespace(browser=types.SimpleNamespace(webview=Control()))
        with patch.object(shell, "on_ui_thread", lambda form, fn: fn()):
            self.app.on_closing()
            self.app.show()
        self.assertEqual(window.calls, [("Visible", False), "hide", ("Visible", True), "show", "restore", ("Visible", True)])

    def test_windows_ending_the_session_lets_the_window_close(self):
        """pywebview's handler cancels every close (on_closing hides); a close by Windows' shutdown or Task Manager
        is let through, the user's ✕ is not"""
        class Form:
            def __init__(self):
                self.handlers = []

            @property
            def FormClosing(self):
                return self

            @FormClosing.setter
            def FormClosing(self, value):
                pass

            def __iadd__(self, handler):
                self.handlers.append(handler)
                return self

        form = Form()
        self.app.let_windows_end(form)
        user = types.SimpleNamespace(CloseReason="UserClosing", Cancel=True)
        form.handlers[0](form, user)
        self.assertEqual((user.Cancel, self.app.quitting), (True, False))
        ending = types.SimpleNamespace(CloseReason="WindowsShutDown", Cancel=True)
        form.handlers[0](form, ending)
        self.assertEqual((ending.Cancel, self.app.quitting), (False, True))
        self.assertIs(self.app.on_closing(), True)

    def test_shutdown_stops_backend(self):
        self.app.shutdown()
        self.assertTrue(self.app.backend.stopped)
        self.assertTrue(self.app.quitting)

    def test_tray_callbacks(self):
        self.app.show()
        self.app.open_settings()
        calls = self.app.window.calls
        self.assertEqual(calls[:2], ["show", "restore"])
        self.assertEqual(calls[-1], ("js", "window.wx && wx.go('settings')"))


class PageFolders(unittest.TestCase):
    """PageApi.open_folder opens only the folders the 扩展 page shows (the extensions' home, a listed extension's folder,
    the packages folder), as the daemon lists them at that moment; PageApi.pick_file is the dialog for a package"""

    @classmethod
    def setUpClass(cls):
        cls.handle = shell.start_fake()
        cls.addClassCleanup(cls.handle.stop)
        cls.home = cls.handle.fake.local_listing()["home"]

    def setUp(self):
        self.window = Mock()
        self.api = shell.PageApi(types.SimpleNamespace(backend=self.handle, window=self.window))
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)

    def open(self, path, there=True, api=None):
        with patch.object(shell.os.path, "isdir", return_value=there), \
                patch.object(shell.os, "startfile", create=True) as start, \
                patch.dict(os.environ, {"WUXIAN_HOME": self.tmp.name}):
            return (api or self.api).open_folder(path), [c.args[0] for c in start.call_args_list]

    def test_the_folders_the_page_shows(self):
        relay = "D:\\Projects\\relay"                                    # a linked one: its folder is elsewhere
        for path in (self.home, self.home + "\\voice", relay, os.path.join(self.tmp.name, "packages")):
            self.assertEqual(self.open(path), (True, [shell.folder_key(path)]), path)
        self.assertEqual(self.open(self.home.upper() + "\\"), (True, [shell.folder_key(self.home)]))
        self.assertEqual(self.open(self.home + "\\voice\\..\\notes"), (True, [shell.folder_key(self.home + "\\notes")]))

    def test_nothing_else(self):
        for path in (self.home + "\\voice\\logs", self.home + "\\nope", os.path.dirname(self.home), "C:\\", "C:\\Windows",
                     self.home + "\\voice\\..\\..", self.tmp.name, os.path.join(self.tmp.name, "packages", "x"),
                     "voice", "", "  ", None, 5, ["C:\\"], "\\\\server\\share", "https://wuxianwow.com/",
                     self.home + "\\voice\\main.py"):
            self.assertEqual(self.open(path), (False, []), path)

    def test_a_folder_that_is_not_there(self):
        self.assertEqual(self.open(self.home, there=False), (False, []))

    def test_one_no_longer_listed(self):
        fake = self.handle.fake
        row = fake.local_action("add", {"path": "D:\\Work\\gone"})
        self.assertEqual(self.open("D:\\Work\\gone"), (True, [shell.folder_key("D:\\Work\\gone")]))
        fake.local_action("remove", {"id": row["id"]})
        self.assertEqual(self.open("D:\\Work\\gone"), (False, []))

    def test_a_backend_that_cannot_say(self):
        for backend in (None, StandInBackend(), shell.RemoteBackend(self.handle.url),
                        types.SimpleNamespace(port=self.handle.port, token="wrong"),
                        types.SimpleNamespace(port=1, token=self.handle.token)):
            api = shell.PageApi(types.SimpleNamespace(backend=backend, window=self.window))
            self.assertEqual(self.open(self.home, api=api), (False, []), backend)

    def test_pick_file(self):
        webview = types.SimpleNamespace(FileDialog=types.SimpleNamespace(OPEN=10, FOLDER=20))
        with patch.dict(sys.modules, {"webview": webview}):
            self.window.create_file_dialog.return_value = ("D:\\Downloads\\herald-0.2.0.zip",)
            self.assertEqual(self.api.pick_file("zip"), "D:\\Downloads\\herald-0.2.0.zip")
            self.assertEqual(self.api.pick_file(), "D:\\Downloads\\herald-0.2.0.zip")
            (kind,), more = self.window.create_file_dialog.call_args
            self.assertEqual((kind, more["allow_multiple"]), (10, False))
            self.assertEqual(len(more["file_types"]), 1)
            self.assertTrue(more["file_types"][0].endswith(" (*.zip)"))
            self.window.create_file_dialog.return_value = None           # cancelled
            self.assertEqual(self.api.pick_file("zip"), "")
            self.window.create_file_dialog.reset_mock()
            for kind in ("exe", "", None, 5, ["zip"]):                   # no other kind: no dialog
                self.assertEqual(self.api.pick_file(kind), "")
            api = shell.PageApi(types.SimpleNamespace(backend=self.handle, window=None))
            self.assertEqual(api.pick_file("zip"), "")
            self.window.create_file_dialog.assert_not_called()

    def test_what_the_page_can_call(self):
        public = sorted(n for n in dir(shell.PageApi) if not n.startswith("_"))
        self.assertEqual(public, ["open_folder", "open_url", "pick_file", "pick_folder"])


if __name__ == "__main__":
    unittest.main()
