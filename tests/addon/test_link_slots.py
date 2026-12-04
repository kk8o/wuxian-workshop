"""Mailbox slots end to end (12-05, 0.10.3): the real Link.lua, Mailbox.lua and API.lua with link.py's Companion. A
session that may end idle is acknowledged lazily and once before its idle end, and ends on time; what came after that
ack is acknowledged with the BYE, so nothing goes up again in the next session; a session soon after the last lingers. How long the slots left last is the last hour's pace."""
import unittest

from tests.addon import test_standby as TS
from tests.support.wowmock import Session, lupa
from wuxianworkshop.core import frame as F
from wuxianworkshop.transport import link


@unittest.skipIf(lupa is None, "lupa not installed")
class Slots(unittest.TestCase):
    def start(self, **kw):
        self.h = TS.StandBy("test_it_stands_by_and_a_call_opens_a_session_in_one_packet")   # its harness
        s, comp = self.h.start(**kw)
        self.addCleanup(s.close)
        return s, comp

    def state(self, s):
        return s.ns[b"Link"][b"State"]().decode()

    def test_a_doorbell_session_takes_few_slots_and_nothing_goes_up_twice(self):
        s, comp = self.start(idle=link.IDLE)
        n0 = comp.slot
        s.lua.execute(b"local h = WoWBridge.Bind('Bell') for i = 1, 6 do C_Timer.After(i * 0.6, function() "
                      b"h:Emit('rang', { n = i }) print('tick ' .. i) end) end")
        s.run(12)
        self.assertEqual(self.state(s), "standby")
        events = [text for kind, text in self.h.got if kind == "EVENT"]
        self.assertEqual(len(events), 6, self.h.got)
        self.assertLessEqual(comp.slot - n0, 4)         # the WELCOME, an ack before the end, the BYE's (was 5-6)
        queue = s.lua.eval(b"(function(ns) return ns.Link.Numbers().waiting end)")(s.ns)
        self.assertEqual(queue, 0)
        t0 = s.now()
        self.h.call(s, comp, "return 1")                # the next session: nothing of the last goes up again
        data = [msg for t, ftype, msg, _ in s.frames if ftype == F.TYPE_DATA and t >= t0]
        session = comp.sessions[comp.current]
        self.assertEqual(session.dups, 0)
        self.assertTrue(data)

    def test_a_session_soon_after_the_last_lingers(self):
        s, comp = self.start(idle=link.IDLE)
        self.h.call(s, comp, "return 1")
        s.run(6)
        self.assertEqual(self.state(s), "standby")
        self.h.call(s, comp, "return 2")                # within REOPEN s: this one waits LINGER s
        self.assertEqual(s.ns[b"Link"][b"P"][b"idle"], link.LINGER)
        s.run(link.LINGER - 3)
        self.assertEqual(self.state(s), "online")
        self.h.call(s, comp, "return 3", seconds=2)     # ... and takes the next call without a new opening
        self.assertEqual(self.state(s), "online")
        s.run(link.LINGER + 2)
        self.assertEqual(self.state(s), "standby")


@unittest.skipIf(lupa is None, "lupa not installed")
class Pace(unittest.TestCase):
    """the slots left as the addon says them: how long they last at the last hour's pace (not since the link started),
    in the chat when that is 4 h and 1 h (over 10 minutes of it at least), in /wb status and on the panel"""

    def setUp(self):
        s = self.s = Session(self)
        self.addCleanup(s.close)
        s.comp = link.Companion(s.addons, clock=s.now, log=lambda *_: None)
        s.comp.new_process("P1-100")
        s.login()
        s.run(8)
        s.comp_running = False                          # (the slots left are the test's from here)
        s.lua.execute(b"local ns = ... __left = 4000 local real = ns.Link.SlotsLeft "
                      b"ns.Link.SlotsLeft = function() return __left or real() end", s.ns)
        self.pace = s.ns[b"Link"][b"SlotsPace"]

    def left(self, n):
        self.s.lua.globals()[b"__left"] = n

    def warnings(self):
        return [line for line in self.s.chat().splitlines() if "app messages left" in line]

    def test_a_burst_warns_once_it_has_lasted(self):
        s = self.s
        for left in range(4000, 2999, -100):            # 1,000 in five minutes
            self.left(left)
            s.run(30, dt=0.5)
        self.assertLess(self.pace()[0], 1)
        self.assertEqual(self.warnings(), [])           # under ten minutes of it: not yet
        for left in range(2950, 2700, -50):
            self.left(left)
            s.run(60, dt=0.5)
        (line,) = self.warnings()                       # 4 h and 1 h in one
        self.assertRegex(line, r"2750 app messages left \(about 0\.\d h at the last hour's pace\): when they are gone")
        self.assertRegex(s.ns[b"Link"][b"Status"]().decode(), r"· 2750 \(about 0\.\d h at the last hour's pace\) app")

    def test_the_pace_is_the_last_hours(self):
        s = self.s
        self.left(3000)                                 # a busy start: 1,000 in the first ten minutes
        s.run(600, dt=2)
        for i in range(10):                             # then ten in two hours
            self.left(2990 - i)
            s.run(720, dt=2)
        hours, over = self.pace()
        self.assertGreater(hours, 200)                  # (since the link started: about 5 h)
        self.assertLessEqual(over, 3600 + 61)
        self.assertEqual(len(self.warnings()), 1)       # the busy start's, only


if __name__ == "__main__":
    unittest.main()
