"""scripts/run_tests.py over a made-up checkout (a copy of the script, a package and test modules written here): a run
that tested nothing is no pass. A worker that ends before it reports (its package does not import) fails the run and
names its log; modules no worker was left to run fail it too; a run that ran no test fails; a module past its time limit
is stopped, fails the run, and the rest still run."""
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
PASSES = "import unittest\n\n\nclass T(unittest.TestCase):\n    def test_ok(self):\n        pass\n"
FAILS = "import unittest\n\n\nclass T(unittest.TestCase):\n    def test_fail(self):\n        self.fail('seen')\n"
HANGS = "import time\nimport unittest\n\n\nclass T(unittest.TestCase):\n    def test_hang(self):\n        time.sleep(120)\n"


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


if __name__ == "__main__":
    unittest.main()
