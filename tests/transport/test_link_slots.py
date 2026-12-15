"""Mailbox slots on the Companion alone (12-05, 0.10.3): a session that may end idle is acknowledged lazily and once
ACK_BEFORE s before its idle end (not every 2 s); a BYE with an ack owed gets one packet with it; a session that began
soon after the last one's idle end lingers (idle=LINGER); openings for a session always back off while none is
answered; slot_rate is the last hour's, and the agent hears when the slots left last only a few hours at it."""
import tempfile
import unittest
import unittest.mock
from pathlib import Path

from wuxianworkshop.core import frame as F, mailbox as MB
from wuxianworkshop.transport import link

HELLO = b"HELLO;v=0.10.3;s=9;k=%d;m=1;p=P1-1;f=6;j=0;o=0,0"
HELLO7 = b"HELLO;v=0.10.4;s=9;k=%d;m=1;p=P1-1;f=7;j=0;o=0,0;n=%d"     # (0.10.4) with its pool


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
        self.assertEqual(c.pool, MB.LEGACY_POOL)        # no addon said its pool yet
        self.assertAlmostEqual(hours, (c.pool - c.slot + 1) * link.PRESENCE_EVERY / 3600)
        c.on_frame(F.TYPE_CONTROL, 9, 1, HELLO7 % (c.slot, MB.POOL), 0, 1)
        self.assertAlmostEqual(c.slots_hours(self.t), (MB.POOL - c.slot + 1) * link.PRESENCE_EVERY / 3600)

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


class Pool(unittest.TestCase):
    """the pool (0.10.4): the addon says how many slots its game process reads (n=), the companion writes no further
    than that and its own MB.POOL; an older addon reads LEGACY_POOL; its WELCOME says the program's pool= (POOLED)"""

    setUp, tearDown, frame, beat, wait = Slots.setUp, Slots.tearDown, Slots.frame, Slots.beat, Slots.wait

    def hello(self, k, features=7, n=None, sid=9):
        text = f"HELLO;v=0.10.4;s={sid};k={k};m=1;p=P1-1;f={features};j=0;o=0,0" + (f";n={n}" if n is not None else "")
        self.c.on_frame(F.TYPE_CONTROL, sid, 1, text.encode(), 0, 1)

    def slots(self):
        return [text for kind, text in self.got if kind == "SLOTS"]

    def welcomes(self):
        return [d for k, d in self.c.outbox if k == MB.WELCOME]

    def test_the_addon_says_its_pool(self):
        c = self.c
        self.assertEqual(c.pool, MB.LEGACY_POOL)        # nobody said: an older addon's
        self.hello(c.slot)                              # POOLED, before it read proc.ttf: no n= yet, nothing changes
        self.assertEqual(c.pool, MB.LEGACY_POOL)
        (welcome,) = self.welcomes()
        self.assertIn(b";pool=%d" % MB.POOL, welcome)   # the most this program writes
        self.hello(c.slot, n=MB.POOL)
        self.assertEqual(c.pool, MB.POOL)
        self.hello(c.slot, n=1 << 20)                   # more than this program has: its own
        self.assertEqual(c.pool, MB.POOL)
        self.hello(c.slot, n=0)                         # nonsense: left as it was
        self.assertEqual(c.pool, MB.POOL)
        self.hello(c.slot, n=8192)                      # a smaller one (some other version): that
        self.assertEqual(c.pool, 8192)
        self.hello(c.slot, features=6, sid=10)          # an older WoWBridge: no n=, and not POOLED
        self.assertEqual(c.pool, MB.LEGACY_POOL)
        (welcome,) = self.welcomes()
        self.assertIn(b";pool=%d" % MB.POOL, welcome)   # said all the same: an older addon reads past it
        c.on_frame(F.TYPE_CONTROL, 11, 1, b"PONG;id=1;k=%d;f=7;v=0.10.4;n=16384" % c.slot, 0, 1)
        self.assertEqual(c.pool, MB.POOL)               # a PONG says it too (a session seen without its HELLO)

    def test_a_session_seen_without_its_hello_is_told_the_pool(self):
        """this program started again while a session was on: its first frame is a heartbeat, its features are not known
        yet, and its WELCOME says pool= all the same (an addon with POOLED that hears none counts LEGACY_POOL: past slot
        4,096 its panel said that no slot is left)"""
        self.c.outbox = [r for r in self.c.outbox if r[0] != MB.WELCOME]
        self.c.on_frame(F.TYPE_CONTROL, 12, 1, b"HB;n=1;k=%d;m=1" % self.c.slot, 0, 1)
        (welcome,) = self.welcomes()
        self.assertIn(b";pool=%d" % MB.POOL, welcome)

    def test_full_follows_the_pool(self):
        c = self.c
        self.hello(MB.LEGACY_POOL + 1, features=6)      # an older addon past its last slot: full
        self.wait(0.5)
        self.assertTrue(c.full)
        self.assertTrue(self.slots()[-1].startswith(f"mailbox full: all {MB.LEGACY_POOL} slots"), self.slots())
        self.hello(MB.LEGACY_POOL + 1, n=MB.POOL)       # the same slot of a process with the larger pool: not full
        self.assertFalse(c.full)
        left = MB.POOL - MB.LEGACY_POOL
        self.assertEqual(self.slots()[-1], f"mailbox: {left} slots left in this game process (the addon reads "
                                           f"{MB.POOL}): not full")
        c.say("past the old pool")
        self.wait(0.5)
        self.assertIsNotNone(MB.read_slot(self.addons, MB.LEGACY_POOL + 1))
        self.assertGreater(c.slot, MB.LEGACY_POOL + 1)
        self.assertAlmostEqual(c.slots_hours(self.t), (MB.POOL - c.slot + 1) / c.slot_rate(self.t) / 3600)
        self.hello(c.slot, features=6, sid=10)          # an older one loaded again (files put back, /reload): full now
        self.assertTrue(c.full)
        self.assertTrue(self.slots()[-1].startswith(f"mailbox full: all {MB.LEGACY_POOL} slots"), self.slots())
        self.assertFalse(c.can_open())

    def test_a_program_started_again_goes_on_past_the_old_pool(self):
        """the same game process, the program started again: a slot past LEGACY_POOL that holds a packet was written by
        a program that heard the addon's pool, so it goes on there; below it, LEGACY_POOL until the addon says"""
        mail = MB.mail_dir(self.addons)
        (mail / "05000.ttf").write_bytes(b"x")
        c = link.Companion(self.addons, clock=lambda: self.t, log=lambda text: None, ping_every=1e9)
        c.standby = True
        c.new_process("P1-1")
        self.assertEqual((c.slot, c.pool, c.full), (5001, MB.POOL, False))
        (mail / "05000.ttf").write_bytes(b"")
        (mail / "00100.ttf").write_bytes(b"x")
        c = link.Companion(self.addons, clock=lambda: self.t, log=lambda text: None, ping_every=1e9)
        c.standby = True
        c.new_process("P1-1")
        self.assertEqual((c.slot, c.pool), (101, MB.LEGACY_POOL))

    def test_a_program_started_again_at_the_old_pools_last_slot(self):
        """the last slot of the old pool holds a packet: taken as LEGACY_POOL this program was full at once (it wrote no
        "here", so the addon that stood by never said its pool); it goes on past it, and an older addon's HELLO says full"""
        mail = MB.mail_dir(self.addons)
        (mail / f"{MB.LEGACY_POOL:05d}.ttf").write_bytes(b"x")
        c = self.c = link.Companion(self.addons, clock=lambda: self.t, log=lambda text: None, ping_every=1e9)
        c.standby = True
        c.new_process("P1-1")
        self.assertEqual((c.slot, c.pool, c.full), (MB.LEGACY_POOL + 1, MB.POOL, False))
        self.hello(c.slot, features=6)                  # an older addon after all: it reads no further
        self.assertEqual(c.pool, MB.LEGACY_POOL)
        self.assertTrue(c.full)

    def test_a_program_started_again_with_the_pool_used_up(self):
        """the same game process, the program started again after its last slot was written: full at once, before any
        HELLO (an addon that stands by may show none for long). No session opens, status says no standby, the agent hears
        it once, and a request fails saying so (not "the game did not answer"), with no packet written"""
        mail = MB.mail_dir(self.addons)
        (mail / f"{MB.POOL:05d}.ttf").write_bytes(b"x")
        got, failed = [], []
        c = link.Companion(self.addons, clock=lambda: self.t, log=lambda text: None, ping_every=1e9,
                           on_debug=lambda kind, text: got.append((kind, text)))
        c.standby = True
        c.on_open_failed = failed.append
        c.new_process("P1-1")
        self.assertEqual((c.slot, c.pool, c.full), (MB.POOL + 1, MB.POOL, True))
        self.assertFalse(c.can_open())
        self.assertNotEqual(c.link_state(), "standby")
        slots = [text for kind, text in got if kind == "SLOTS"]
        self.assertEqual(len(slots), 1)
        self.assertTrue(slots[0].startswith(f"mailbox full: all {MB.POOL} slots"), slots)
        c.say("hello")
        for _ in range(4):
            self.t += 0.5
            c.tick()
        self.assertEqual(c.stats["packets"], 0)
        self.assertEqual(len(failed), 1, failed)
        self.assertIn("mailbox full", failed[0])
        self.assertNotIn("did not answer", failed[0])
        self.assertEqual([r for r in c.outbox if r[0] == MB.TEXT], [])
        self.assertEqual(len([text for kind, text in got if kind == "SLOTS"]), 1)    # said once

    def test_a_slot_that_cannot_be_written_is_no_silent_game(self):
        """an opening whose packet cannot be written (the game holds the file): the request fails saying so, not as
        "the game did not answer" """
        failed = []
        self.c.on_open_failed = failed.append
        self.c.say("hello")
        with unittest.mock.patch.object(MB, "write_slot", side_effect=PermissionError("in use")):
            self.c.tick()
        self.assertEqual(len(failed), 1, failed)
        self.assertIn("could not be written", failed[0])
        self.assertNotIn("did not answer", failed[0])

    def test_the_mailbox_files(self):
        """install makes what is missing and says which; reset and last_written read the folder once"""
        mail = MB.mail_dir(self.addons)
        self.assertEqual(MB.install(self.addons, pool=260), ["00257.ttf", "00258.ttf", "00259.ttf", "00260.ttf"])
        self.assertEqual(MB.install(self.addons, pool=260), [])
        for k in (3, 77, 259):
            (mail / f"{k:05d}.ttf").write_bytes(b"x")
        (mail / "00300.ttf.tmp").write_bytes(b"x")      # not a slot
        self.assertEqual(MB.last_written(self.addons), 259)
        self.assertEqual(MB.reset(self.addons), 3 + 1)  # (and slot 1, the setUp's "here")
        self.assertEqual(MB.last_written(self.addons), 0)
        self.assertEqual((mail / "00077.ttf").read_bytes(), b"")


if __name__ == "__main__":
    unittest.main()
