"""How often WoWBridge looks at its mailbox (12-05, 0.10.3): every 0.05 s in a session, every 0.1 s standing by with an
app there (a stamped packet is read in about a second, STAMP_TTL is 8 s), every 0.5 s with none ("bye" said, or nothing
heard): only "here" can come then. A meter showing the stock font keeps its failed calibration until the font it was set
to is surely in. The same packets come through, with about a third of the measuring."""
import unittest

from tests.support.wowmock import Session, lupa
from wuxianworkshop.transport import link

COUNT = rb"""
local R = getmetatable(UIParent)
__calls = {}
for _, name in ipairs({ "GetStringWidth", "SetFont" }) do
	local f = R[name]
	R[name] = function(self, ...)
		__calls[name] = (__calls[name] or 0) + 1
		return f(self, ...)
	end
end
"""

# the mailbox as it was before: looked at every tick, a failed calibration measured again at each look
OLD = {
    "Link.lua": lambda src: src.replace(b"if now - mailLast < MailGap() - 0.001 then return end",
                                        b"if false then return end"),
    "FontProbe.lua": lambda src: src.replace(b"(cal[2] or not fs.wbLand or now < fs.wbLand)", b"cal[2]"),
}


@unittest.skipIf(lupa is None, "lupa not installed")
class Cadence(unittest.TestCase):
    def start(self, old=False):
        s = Session(self, db=b'{ appNew = true, link = "standby" }', patch=OLD if old else None)
        self.addCleanup(s.close)
        s.lua.execute(COUNT)
        self.got = []
        comp = link.Companion(s.addons, clock=s.now, log=lambda *_: None, ping_every=4, hb_every=5, hb_lazy=5,
                              on_debug=lambda kind, text: self.got.append((kind, text)))
        comp.standby = True
        comp.settings(False, link.IDLE)
        s.comp = comp
        comp.new_process("P1-100")
        s.login()
        s.run(6)
        return s, comp

    def L(self, s, name):
        return s.ns[b"Link"][name.encode()]()

    def calls(self, s):
        c = s.lua.globals()[b"__calls"]
        return int(c[b"GetStringWidth"] or 0)

    def test_the_gap_follows_the_state(self):
        s, comp = self.start()
        self.assertEqual((self.L(s, "State"), self.L(s, "MailGap")), (b"standby", 0.1))
        comp.code(b"return 1", "=run", "-")
        s.run(2.5)
        self.assertEqual((self.L(s, "State"), self.L(s, "MailGap")), (b"online", 0.05))
        s.run(link.IDLE + 3)
        self.assertEqual(self.L(s, "State"), b"standby")
        comp.farewell()                                 # the app quits: only its "here" can come now
        s.run(3)
        self.assertEqual(self.L(s, "MailGap"), 0.5)
        comp.present()
        s.run(3)                                        # read within 3 s, and the gap is back
        self.assertEqual(self.L(s, "MailGap"), 0.1)

    def test_standing_by_measures_a_fraction_and_misses_nothing(self):
        took = {}
        for old in (True, False):
            s, comp = self.start(old)
            n0 = self.calls(s)
            s.run(30)                                   # standing by, the app there
            took[old] = self.calls(s) - n0
            comp.code(b"return 6 * 7", "=run", "-")
            s.run(4)                                    # answered in 4 s (the stamp holds 8)
            self.assertTrue(any(kind == "RUN" and "42" in text for kind, text in self.got), (old, self.got))
            self.assertEqual(self.L(s, "State"), b"online")
        self.assertLess(took[False], took[True] / 2.5, took)   # (on the mock: about 2,900 against 7,660 in 30 s)


if __name__ == "__main__":
    unittest.main()
