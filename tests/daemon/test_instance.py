"""daemon/instance.py: the single-instance mutex. W2-3: a mutex this process may not open (an App run as administrator
made it, this start is not) is another instance too, not "cannot tell": else two daemons ran side by side, writing one
daemon.json and one mailbox. Stood in for by a mutex whose DACL grants nobody anything, made by a child process; a name
of the test's own, never Local\\WuxianWorkshop."""
import os
import subprocess
import sys
import unittest

from wuxianworkshop.daemon.instance import SingleInstance

HOLDER = r"""
import ctypes, sys
from ctypes import wintypes
adv, k32 = ctypes.WinDLL("advapi32", use_last_error=True), ctypes.WinDLL("kernel32", use_last_error=True)
sd = ctypes.c_void_p()
assert adv.ConvertStringSecurityDescriptorToSecurityDescriptorW("D:", 1, ctypes.byref(sd), None)
class SA(ctypes.Structure):
    _fields_ = [("nLength", wintypes.DWORD), ("lpSecurityDescriptor", ctypes.c_void_p), ("bInheritHandle", wintypes.BOOL)]
sa = SA(ctypes.sizeof(SA), sd, False)
k32.CreateMutexW.restype = ctypes.c_void_p
k32.CreateMutexW.argtypes = (ctypes.c_void_p, ctypes.c_int, ctypes.c_wchar_p)
print("held" if k32.CreateMutexW(ctypes.byref(sa), 0, sys.argv[1]) else "failed", flush=True)
sys.stdin.read()
"""


@unittest.skipUnless(os.name == "nt", "a Windows named mutex")
class SingleInstanceMutex(unittest.TestCase):
    def name(self, what):
        return rf"Local\WuxianTestInstance{what}{os.getpid()}"

    def test_the_second_is_refused_and_the_first_lets_go(self):
        first, second = SingleInstance(self.name("Twice")), SingleInstance(self.name("Twice"))
        self.assertTrue(first.acquire())
        try:
            self.assertFalse(second.acquire())
        finally:
            first.release()
        self.assertTrue(second.acquire())
        second.release()

    def test_one_it_may_not_open_is_another_instance(self):
        name = self.name("Denied")
        child = subprocess.Popen([sys.executable, "-I", "-c", HOLDER, name], stdin=subprocess.PIPE,
                                 stdout=subprocess.PIPE, text=True)
        try:
            self.assertEqual(child.stdout.readline().strip(), "held")
            lock = SingleInstance(name)
            self.assertFalse(lock.acquire())                    # not "cannot tell: run"
            self.assertIsNone(lock.handle)
        finally:
            child.stdin.close()
            child.wait(10)
            child.stdout.close()


if __name__ == "__main__":
    unittest.main()
