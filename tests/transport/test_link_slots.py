"""Mailbox slots on the Companion alone (12-05, 0.10.3): a session that may end idle is acknowledged lazily and once
ACK_BEFORE s before its idle end (not every 2 s); a BYE with an ack owed gets one packet with it; a session that began
soon after the last one's idle end lingers (idle=LINGER); openings for a session always back off while none is
answered; slot_rate is the last hour's, and the agent hears when the slots left last only a few hours at it."""
import tempfile
import unittest
from pathlib import Path

from wuxianworkshop.core import frame as F, mailbox as MB
from wuxianworkshop.transport import link

HELLO = b"HELLO;v=0.10.3;s=9;k=%d;m=1;p=P1-1;f=6;j=0;o=0,0"


class Slots(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addons = Path(self.tmp.name)
        (self.addons / "WoWBridge").mkdir()
        MB.install(self.addons, pool=256)
        self.t = 100.0
        self.got = []
        self.c = link.Companion(self.addons, clock=lambda: self.t, log=lambda text: None, ping_every=1e9,
                                on_debug=lambda kind, text: self.got.append((kind, text)))
        self.c.standby = True
        self.c.new_process("P1-1")
        self.c.tick()                                   # "here"
        self.msg = 0

    def tearDown(self):
        self.tmp.cleanup()

    def frame(self, ftype, msg, payload):
        self.c.on_frame(ftype, 9, msg, payload, 0, 1)

    def ring(self):
        """the doorbell: the addon's HELLO, the WELCOME goes, the addon goes online"""
        self.frame(F.TYPE_CONTROL, 1, HELLO % self.c.slot)
        self.wait(0.5)                                  # (the WELCOME waits send_every after the last packet)
        self.welcomed = self.c.slot - 1

    def beat(self):
        self.frame(F.TYPE_CONTROL, 2, b"HB;n=1;k=%d" % self.c.slot)

    def send(self, body=b"\x05{}"):
        """one message of the addon's own (an event)"""
        self.msg += 1
        self.frame(F.TYPE_DATA, self.msg, body)

    def wait(self, seconds, step=0.25):
        end = self.t + seconds
        while self.t < end - 1e-9:
            self.t = round(self.t + step, 3)
            self.beat()
            self.c.tick()

    def welcome(self, slot):
        return [d for k, d in MB.read_slot(self.addons, slot)["records"] if k == MB.WELCOME]

    def bye(self, why="idle"):
        self.frame(F.TYPE_CONTROL, 3, b"BYE;why=%s;k=%d;m=%d" % (why.encode(), self.c.slot, self.msg + 1))

    def test_a_session_that_may_end_is_acknowledged_once_before_its_end(self):
        self.ring()
        start = self.c.slot
        for _ in range(8):                              # a stream of events, one every half second
            self.send()
            self.wait(0.5)
        self.assertEqual(self.c.slot, start)            # no ack meanwhile (it was one every 2 s)
        self.wait(link.IDLE - link.ACK_BEFORE + 0.25)
        self.assertEqual(self.c.slot, start + 1)        # quiet: the ack, in time for the addon's idle end
        self.assertEqual(MB.read_slot(self.addons, start)["ack"], 8)
        self.frame(F.TYPE_DATA, 9, b"\x01OUT a print")  # a print after it: no ack of its own ...
        self.msg = 9
        self.wait(3)
        self.assertEqual(self.c.slot, start + 1)
        self.bye()                                      # ... the BYE takes it
        self.assertEqual(self.c.slot, start + 2)
        self.assertEqual(MB.read_slot(self.addons, start + 1)["ack"], 9)
        self.assertFalse(self.c.session)

    def test_a_long_stream_is_acknowledged_lazily(self):
        self.ring()
        start = self.c.slot
        for _ in range(60):                             # 30 s of events, two a second
            self.send()
            self.wait(0.5)
        self.assertLessEqual(self.c.slot - start, 4)    # an ack every ack_lazy (10 s), not every 2 s

    def test_a_bye_with_nothing_owed_costs_no_packet(self):
        self.ring()
        self.send()
        self.wait(link.IDLE)
        n = self.c.slot
        self.bye()
        self.assertEqual(self.c.slot, n)

    def test_an_always_session_is_not_hurried(self):
        self.c.settings(True, link.IDLE)
        self.ring()
        start = self.c.slot
        self.send()
        self.wait(5)
        self.assertEqual(self.c.slot, start)            # ack_lazy as ever

    def test_a_session_soon_after_the_last_lingers(self):
        self.ring()
        self.assertIn(b";idle=3", self.welcome(self.welcomed)[0])
        self.send()
        self.wait(3)
        self.bye()
        self.t += 8                                     # the addon rings again 8 s later
        self.ring()
        self.assertIn(b";idle=10", self.welcome(self.welcomed)[0])
        self.send()
        self.wait(link.LINGER - link.ACK_BEFORE + 0.5)
        self.bye()
        self.t += link.REOPEN + 1                       # a while later: the usual idle again
        self.ring()
        self.assertIn(b";idle=3", self.welcome(self.welcomed)[0])

    def test_a_session_after_a_hide_does_not_linger(self):
        self.ring()
        self.send()
        self.bye("hide")
        self.t += 5
        self.ring()
        self.assertIn(b";idle=3", self.welcome(self.welcomed)[0])

    def test_a_longer_idle_of_the_settings_stays(self):
        self.c.settings(False, 300.0)
        self.ring()
        self.send()
        self.wait(1)
        self.bye()
        self.t += 2
        self.ring()
        self.assertIn(b";idle=300", self.welcome(self.welcomed)[0])

    def test_openings_for_always_back_off_while_none_is_answered(self):
        self.c.settings(True, link.IDLE)
        opened = []
        for _ in range(int(4000 / 5)):                  # the game on its character screen for 4,000 s
            self.t += 5
            self.c.tick()
            if self.c.opening is not None and self.c.opening not in opened:
                opened.append(self.c.opening)
        gaps = [round(b - a) for a, b in zip(opened, opened[1:])]
        self.assertEqual(gaps[:3], [60, 60, 120])       # ALWAYS_AGAIN, then doubling
        self.assertLessEqual(len(opened), 10)           # 4,000 s at one a minute were 60
        self.assertLessEqual(max(gaps), link.ALWAYS_MAX + 10)
        self.frame(F.TYPE_CONTROL, 1, HELLO % self.c.slot)   # the player in the world: answered
        self.assertEqual(self.c.unanswered, 0)

    def test_the_rate_is_the_last_hours(self):
        c = self.c
        self.assertAlmostEqual(c.slot_rate(self.t), 1 / link.PRESENCE_EVERY)   # standing by: the "here" packets'
        for _ in range(120):                            # a burst: 120 packets in 2 minutes ...
            c.present()
            self.t += 1
        self.assertAlmostEqual(c.slot_rate(self.t) * 3600, 121 * 3600 / link.RATE_MIN, delta=1)   # ... not 3,600 an hour
        self.t += 2 * 3600
        self.assertAlmostEqual(c.slot_rate(self.t), 1 / link.PRESENCE_EVERY)   # an hour on: gone from the rate
        hours = c.slots_hours(self.t)
        self.assertAlmostEqual(hours, (MB.POOL - c.slot + 1) * link.PRESENCE_EVERY / 3600)

    def test_the_agent_hears_when_the_slots_last_a_few_hours(self):
        c = self.c
        c.slot = 3000                                   # 1,097 left
        for _ in range(int(link.RATE_TRUST[0] / 2)):    # 600 an hour for ten minutes: 1.8 h left
            c.present()
            self.t += 6
        slots = [text for kind, text in self.got if kind == "SLOTS"]
        self.assertEqual(len(slots), 1, slots)          # 4 h (not yet 1 h, nor 400 left)
        self.assertIn("the last hour's rate", slots[0])
        self.assertRegex(slots[0], r"^mailbox: \d+ slots left in this game process \(about 1\.\d h at 10\.\d packets a minute")


if __name__ == "__main__":
    unittest.main()
