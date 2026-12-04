"""Mailbox slots end to end (12-05, 0.10.3): the real Link.lua, Mailbox.lua and API.lua with link.py's Companion. A
session that may end idle is acknowledged lazily and once before its idle end, and ends on time; what came after that
ack is acknowledged with the BYE, so nothing goes up again in the next session; a session soon after the last lingers."""
import unittest

from tests.addon import test_standby as TS
from tests.support.wowmock import lupa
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


if __name__ == "__main__":
    unittest.main()
