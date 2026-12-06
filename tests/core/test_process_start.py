"""process_start: the start time of a running process only. One that has exited still opens, and tells its times, while
a handle to it is held (12-06: the launcher's, it seems): it must not count as running"""
import os
import subprocess
import sys
import time
import unittest

from wuxianworkshop.core.game import process_start


@unittest.skipUnless(sys.platform == "win32", "Windows processes")
class ProcessStart(unittest.TestCase):
    def test_a_running_process(self):
        self.assertAlmostEqual(process_start(os.getpid()), time.time(), delta=24 * 3600)

    def test_one_that_exited_while_a_handle_to_it_is_held(self):
        p = subprocess.Popen([sys.executable, "-c", "pass"])
        p.wait()                                    # Popen keeps its handle: the process object stays
        self.assertIsNone(process_start(p.pid))

    def test_none_with_that_pid(self):
        self.assertIsNone(process_start(0x7FFFFFF0))


if __name__ == "__main__":
    unittest.main()
