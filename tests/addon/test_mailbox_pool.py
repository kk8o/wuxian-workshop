"""The mailbox pool (0.10.4) end to end: WoWBridge's Lua under Lua 5.1 (tests/support/wowmock.py) against the real
companion (wuxianworkshop/transport/link.py). A game process the addon saw start reads Mailbox.POOL and says so (n=);
one that started under an older WoWBridge (no pool kept, files replaced and /reload) reads LEGACY, whatever lies in the
folder; the slots left count the smaller of the addon's pool and the app's (pool= in its WELCOME, none from an older
app); a saved next slot past the pool is full."""
import unittest
from unittest import mock

from tests.support.wowmock import Session, lupa
from wuxianworkshop.core import frame as F, mailbox
from wuxianworkshop.transport import link


@unittest.skipIf(lupa is None, "lupa (Lua 5.1 for Python) is not installed")
class Pool(unittest.TestCase):
    def start(self, db=None):
        s = Session(self, db=db)
        self.addCleanup(s.close)
        self.got = []
        s.comp = link.Companion(s.addons, clock=s.now, log=lambda text: None, ping_every=4, hb_every=5, hb_lazy=5,
                                on_debug=lambda kind, text: self.got.append((kind, text)))
        s.comp.new_process("P1-100")
        s.login()
        s.run(12)                                         # the login HELLO (no n= yet), then a PONG says it
        return s

    def said(self, s):
        """the HELLO and PONG frames the addon showed"""
        return [p.decode() for _, t, _, p in s.frames if t == F.TYPE_CONTROL and p[:5] in (b"HELLO", b"PONG;")]

    def lua(self, s, expr):
        return s.lua.eval(f"function(ns) return {expr} end")(s.ns)

    def test_a_new_process_reads_the_whole_pool(self):
        s = self.start()
        self.assertEqual(self.lua(s, "ns.Mailbox.Pool()"), mailbox.POOL)
        self.assertEqual(s.comp.pool, mailbox.POOL)
        said = [h for h in self.said(s) if ";n=" in h]
        self.assertTrue(said and all(f";n={mailbox.POOL}" in h for h in said), self.said(s))
        self.assertTrue(all(";n=" not in h for h in self.said(s) if ";p=?;" in h))   # not before proc.ttf is read
        self.assertEqual(self.lua(s, "WoWBridgeDB.mail.app"), mailbox.POOL)       # the WELCOME's pool=
        left = self.lua(s, "ns.Link.SlotsLeft()")
        self.assertEqual(left, mailbox.POOL - self.lua(s, "ns.Mailbox.Next()") + 1)
        s2 = s.reload()                                   # the same process: the pool stays
        s2.login()
        s2.run(8)
        self.assertEqual(self.lua(s2, "ns.Mailbox.Pool()"), mailbox.POOL)
        self.assertEqual(s2.comp.pool, mailbox.POOL)

    def test_a_process_begun_under_an_older_wowbridge_reads_the_old_pool(self):
        """WoWBridge replaced while the game ran and the UI reloaded: the process's stamp is the saved one and no pool was
        kept, so the client found only the old placeholders: 4,096"""
        s = self.start(db=b'{ mail = { next = 1, proc = "P1-100" } }')
        self.assertEqual(self.lua(s, "ns.Mailbox.Pool()"), mailbox.LEGACY_POOL)
        self.assertEqual(s.comp.pool, mailbox.LEGACY_POOL)
        self.assertTrue(any(f";n={mailbox.LEGACY_POOL}" in h for h in self.said(s)), self.said(s))
        self.assertEqual(self.lua(s, "ns.Link.SlotsLeft()"),
                         mailbox.LEGACY_POOL - self.lua(s, "ns.Mailbox.Next()") + 1)

    def test_past_the_pool_is_full(self):
        """a saved next slot past this process's pool: read to the end, the HELLO says so, the companion is full"""
        s = self.start(db=b'{ mail = { next = 4097, proc = "P1-100" } }')
        self.assertEqual(self.lua(s, "ns.Mailbox.Phase()"), b"full")
        self.assertEqual(self.lua(s, "ns.Link.SlotsLeft()"), 0)
        self.assertTrue(s.comp.full)
        self.assertTrue(any(t.startswith(f"mailbox full: all {mailbox.LEGACY_POOL} slots") for k, t in self.got
                            if k == "SLOTS"), self.got)

    def test_an_older_app_writes_the_old_pool(self):
        """an app before 0.10.4 says no pool= in its WELCOME: the addon counts the 4,096 slots it writes at most"""
        with mock.patch.object(link, "POOLED", 99):       # (this one no longer tells the addon its pool)
            s = self.start()
        self.assertEqual(self.lua(s, "ns.Mailbox.Pool()"), mailbox.POOL)
        self.assertEqual(self.lua(s, "ns.Mailbox.Usable()"), mailbox.LEGACY_POOL)
        self.assertEqual(self.lua(s, "ns.Link.SlotsLeft()"), mailbox.LEGACY_POOL - self.lua(s, "ns.Mailbox.Next()") + 1)


if __name__ == "__main__":
    unittest.main()
