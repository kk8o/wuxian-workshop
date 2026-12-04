"""The new_addon templates' WoWBridge stand-in (scaffold.py) for players without 无限工坊: every call of the handle that
WoWBridge 0.10.3 documents is there and does nothing harmful. Emit answers false, "unavailable" (nobody will read it:
nothing to send again), Listening false; with WoWBridge the same file gets the real handle and its answers."""
import tempfile
import unittest
from pathlib import Path

from tests.support.wowmock import Session, lupa, toc_files
from wuxianworkshop import scaffold


@unittest.skipIf(lupa is None, "lupa (Lua 5.1 for Python) is not installed")
class Stub(unittest.TestCase):
    def make(self, template):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        scaffold.create(Path(tmp.name), "Talker", template=template)
        return Path(tmp.name) / "Talker"

    def run_in(self, s, folder):
        load = s.lua.globals()[b"__load"]
        ns = s.lua.table()
        for f in toc_files(folder):
            fn, err = load((folder / f).read_bytes(), f"@Talker/{f}".encode())
            self.assertIsNone(err, f)
            fn(b"Talker", ns)
        return ns

    def test_without_wowbridge(self):
        for template in ("basic", "window"):
            s = Session(self, bridge=False)
            self.addCleanup(s.close)
            wb = self.run_in(s, self.make(template))[b"WB"]
            self.assertEqual(wb[b"Emit"](wb, b"x", None), (False, b"unavailable"), template)
            self.assertEqual(wb[b"Emit"](wb, b"x", s.lua.table(), s.lua.eval("{ keep = true }")), (False, b"unavailable"))
            self.assertIs(wb[b"Listening"](wb, b"x"), False)
            self.assertIs(wb[b"Listening"](wb), False)

    def test_with_wowbridge_the_handle_is_the_real_one(self):
        s = Session(self)
        self.addCleanup(s.close)
        wb = self.run_in(s, self.make("basic"))[b"WB"]
        ok, why = wb[b"Emit"](wb, b"x", None)
        self.assertIs(ok, True)
        self.assertIn(why, (b"sent", b"queued", b"muted"))
        self.assertIn(wb[b"Listening"](wb, b"x"), (True, False))
        g = s.lua.globals()[b"WoWBridge"]
        self.assertIn(g[b"Language"](), (b"zhCN", b"enUS"))
        self.assertGreater(g[b"Size"](s.lua.eval("{ a = 1 }")), 0)


if __name__ == "__main__":
    unittest.main()
