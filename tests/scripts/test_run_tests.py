"""scripts/run_tests.py over a made-up checkout (a copy of the script, a package and test modules written here): a run
that tested nothing is no pass. A worker that ends before it reports (its package does not import) fails the run and
names its log; modules no worker was left to run fail it too; a run that ran no test fails; a module past its time limit
is stopped with the processes it started, fails the run, and the rest still run, also while other workers answer all the
time."""
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
PASSES = "import unittest\n\n\nclass T(unittest.TestCase):\n    def test_ok(self):\n        pass\n"
FAILS = "import unittest\n\n\nclass T(unittest.TestCase):\n    def test_fail(self):\n        self.fail('seen')\n"
HANGS = "import time\nimport unittest\n\n\nclass T(unittest.TestCase):\n    def test_hang(self):\n        time.sleep(120)\n"
# a module that starts a process (as a test starts a daemon) and hangs: the process writes a byte to `beat` every 0.1 s
HANGS_WITH_CHILD = """import subprocess
import sys
import time
import unittest

BEAT = "import sys, time\\nwith open(sys.argv[1], 'ab', buffering=0) as f:\\n    for _ in range(1200):\\n        f.write(b'x')\\n        time.sleep(0.1)\\n"


class T(unittest.TestCase):
    def test_hang(self):
        subprocess.Popen([sys.executable, "-c", BEAT, {beat!r}], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                         stderr=subprocess.DEVNULL)
        time.sleep(120)
"""
# a test that leaves a thread that is no daemon: its worker does not end when told to stop after its last module
LEAVES_A_THREAD = ("import threading\nimport time\nimport unittest\n\n\nclass T(unittest.TestCase):\n"
                   "    def test_ok(self):\n        threading.Thread(target=time.sleep, args=(300,)).start()\n")
QUICK = "import time\nimport unittest\n\n\nclass T(unittest.TestCase):\n    def test_ok(self):\n        time.sleep(0.3)\n"
# a module that ends a little past a limit of 0.2 s, well before the run looks at the time again (it does every second):
# its result is the first thing the run hears of it; large, so that it runs first
LATE = ("import time\nimport unittest\n\n\nclass T(unittest.TestCase):\n    def test_late(self):\n        time.sleep(0.4)\n"
        + "#" * 4000 + "\n")


class RunTests(unittest.TestCase):
    def checkout(self, package, tests):
        """a checkout with scripts/run_tests.py, src/wuxianworkshop/__init__.py and tests/<name>.py"""
        root = Path(tempfile.mkdtemp(prefix="wuxian-runtests-"))
        self.addCleanup(shutil.rmtree, root, True)
        (root / "scripts").mkdir()
        shutil.copy(ROOT / "scripts" / "run_tests.py", root / "scripts" / "run_tests.py")
        (root / "src" / "wuxianworkshop").mkdir(parents=True)
        (root / "src" / "wuxianworkshop" / "__init__.py").write_text(package, encoding="utf-8")
        (root / "tests").mkdir()
        (root / "tests" / "__init__.py").write_text("", encoding="utf-8")
        for name, text in tests.items():
            (root / "tests" / f"{name}.py").write_text(text, encoding="utf-8")
        return root

    def run_in(self, root, *args):
        env = {k: v for k, v in os.environ.items() if k not in ("PYTHONPATH", "WUXIAN_HOME")}
        p = subprocess.run([sys.executable, "-I", str(root / "scripts" / "run_tests.py"), "-q", *args], cwd=root, env=env,
                           capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=120)
        logs = re.search(r"^worker output: (.+)$", p.stdout, re.M)
        if logs:
            self.addCleanup(shutil.rmtree, logs[1].strip(), True)
        return p.returncode, p.stdout

    def test_a_package_that_does_not_import_fails_the_run(self):
        root = self.checkout('__version__ = "1.0" +\n', {"test_a": FAILS, "test_b": PASSES})
        code, out = self.run_in(root, "-j", "2")
        self.assertEqual(code, 2, out)
        self.assertNotRegex(out, r"(?m)^OK")
        self.assertIn("ended before it started", out)
        self.assertRegex(out, r"worker-\d\.log")
        self.assertIn("not run", out)                                  # the modules no worker was left for

    def test_a_run_of_no_test_fails(self):
        root = self.checkout("", {"test_empty": "import unittest\n"})
        code, out = self.run_in(root)
        self.assertEqual(code, 1, out)
        self.assertIn("no test ran", out)
        root = self.checkout("", {"test_a": PASSES})
        code, out = self.run_in(root)
        self.assertEqual(code, 0, out)
        self.assertRegex(out, r"(?m)^OK$")

    def test_a_module_past_its_limit_is_stopped(self):
        root = self.checkout("", {"test_hang": HANGS, "test_a": PASSES})
        code, out = self.run_in(root, "-j", "1", "--limit", "3")
        self.assertEqual(code, 2, out)
        self.assertIn("tests.test_hang took more than 3 s", out)
        self.assertIn("Ran 1 tests", out)                               # the other module still ran

    def test_a_module_past_its_limit_is_stopped_with_the_processes_it_started(self):
        beat = Path(tempfile.mkdtemp(prefix="wuxian-runtests-beat-")) / "beat"
        self.addCleanup(shutil.rmtree, beat.parent, True)
        root = self.checkout("", {"test_hang": HANGS_WITH_CHILD.format(beat=str(beat)), "test_a": PASSES})
        code, out = self.run_in(root, "-j", "1", "--limit", "3")
        self.assertEqual(code, 2, out)
        self.assertTrue(beat.is_file(), out)                            # the process ran
        size = beat.stat().st_size
        time.sleep(1.5)
        self.assertEqual(beat.stat().st_size, size, "the process the module started still runs")

    def test_a_worker_that_does_not_end_when_told_to_stop_is_stopped(self):
        """a test left a thread that is no daemon running: past the grace after its last module the worker is ended,
        the summary is printed, and that is no failure (it is said)"""
        root = self.checkout("", {"test_a": LEAVES_A_THREAD, "test_b": PASSES})
        start = time.monotonic()
        code, out = self.run_in(root, "-j", "1", "--grace", "2")
        self.assertLess(time.monotonic() - start, 60, out)
        self.assertEqual(code, 0, out)
        self.assertIn("Ran 2 tests", out)
        self.assertRegex(out, r"(?m)^OK$")
        self.assertIn("did not end 2 s after it was told to stop", out)

    def test_a_worker_that_does_not_start_is_stopped(self):
        """a worker that never reports (its package's import hangs) is ended past the grace and fails the run"""
        root = self.checkout("import time\ntime.sleep(300)\n", {"test_a": PASSES})
        start = time.monotonic()
        code, out = self.run_in(root, "-j", "1", "--grace", "2")
        self.assertLess(time.monotonic() - start, 60, out)
        self.assertEqual(code, 2, out)
        self.assertIn("did not start within 2 s", out)
        self.assertNotRegex(out, r"(?m)^OK")

    def test_the_limit_holds_while_other_workers_answer(self):
        """one worker hangs while another answers every 0.3 s for about 9 s: the hung one is stopped at its limit, and
        a new worker (worker-3) takes over part of the rest"""
        tests = {f"test_q{i:02d}": QUICK for i in range(30)}
        tests["test_hang"] = HANGS
        root = self.checkout("", tests)
        code, out = self.run_in(root, "-j", "2", "--limit", "2")
        self.assertEqual(code, 2, out)
        self.assertIn("tests.test_hang took more than 2 s", out)
        self.assertIn("Ran 30 tests", out)
        logs = Path(re.search(r"^worker output: (.+)$", out, re.M)[1].strip())
        self.assertTrue((logs / "worker-3.log").exists(), sorted(p.name for p in logs.iterdir()))

    def test_a_result_that_comes_in_past_the_limit_counts(self):
        """a module whose result comes in when it is already past its limit is no timeout: the run goes on with the same
        worker, no worker that was stopped is given a module, and the summary is printed (it crashed sending the next
        module to the worker it had just stopped)"""
        root = self.checkout("", {"test_late": LATE, "test_b": PASSES, "test_c": PASSES})
        for _ in range(2):
            code, out = self.run_in(root, "-j", "1", "--limit", "0.2")
            self.assertEqual(code, 0, out)
            self.assertIn("Ran 3 tests", out)
            self.assertNotIn("Traceback", out)
            self.assertRegex(out, r"(?m)^OK$")


if __name__ == "__main__":
    unittest.main()
