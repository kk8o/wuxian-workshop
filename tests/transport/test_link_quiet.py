"""The quiet topics on the Companion alone (12-05): "quiet <list> <ms>" goes with every "here", in the first packet of
each session and in the next packet after the set changed; a set that narrowed while standing by goes at once (with a
"here"), one that widened waits for the next packet. It is no request: it stamps nothing and opens no session."""
import tempfile
import unittest
from pathlib import Path

from wuxianworkshop.core import frame as F, mailbox as MB
from wuxianworkshop.transport import link

HELLO = b"HELLO;v=0.10.3;s=9;k=%d;m=1;p=P1-1;f=6;j=0"


class Quiet(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addons = Path(self.tmp.name)
        (self.addons / "WoWBridge").mkdir()
        MB.install(self.addons, pool=256)
        self.t = 100.0
        self.quiet = ("guide.*", "kit.dropped", "kit.extension")
        self.c = link.Companion(self.addons, clock=lambda: self.t, log=lambda text: None)
        self.c.standby = True
        self.c.quiet_now = lambda: self.quiet
        self.c.new_process("P1-1")
        self.c.quiet_ok = True                          # (a HELLO of this process said QUIET before)

    def tearDown(self):
        self.tmp.cleanup()

    def records(self, slot):
        return [(kind, data) for kind, data in MB.read_slot(self.addons, slot)["records"]]

    def said(self, slot):
        """the quiet list a slot says, or None"""
        for kind, data in self.records(slot):
            if kind == MB.COMMAND and data.startswith(b"quiet "):
                return data.split(b" ")[1].decode()
        return None

    def test_every_here_says_them(self):
        self.c.tick()                                   # "here" first
        self.assertTrue(self.records(1)[0][1].startswith(b"here "))
        self.assertEqual(self.said(1), "guide.*,kit.dropped,kit.extension")
        self.t += 10
        self.c.tick()
        self.assertEqual(self.c.slot, 2)                # nothing more until PRESENCE_EVERY
        self.t += link.PRESENCE_EVERY
        self.c.tick()
        self.assertEqual(self.c.slot, 3)
        self.assertTrue(self.records(2)[0][1].startswith(b"here "))
        self.assertEqual(self.said(2), "guide.*,kit.dropped,kit.extension")

    def test_none_said_without_the_daemons_set(self):
        self.c.quiet_now = None
        self.c.tick()
        self.assertEqual([d.split(b" ")[0] for _, d in self.records(1)], [b"here"])

    def test_an_empty_set_is_a_dash(self):
        self.quiet = ()
        self.c.tick()
        self.assertEqual(self.said(1), "-")

    def test_the_opening_packet_says_them(self):
        self.c.tick()
        self.c.command("ping 1")                        # not a request: nothing opens
        self.c.tick()
        self.assertEqual(self.c.slot, 2)
        self.c.outbox.clear()
        self.c.say("hello")
        self.assertTrue(self.c.open("a call"))
        words = [d.split(b" ")[0] for k, d in self.records(2) if k == MB.COMMAND]
        self.assertEqual(words, [b"at", b"quiet"])
        self.assertEqual(self.said(2), "guide.*,kit.dropped,kit.extension")
        self.assertEqual([k for k, _ in self.records(2)][-1], MB.TEXT)

    def test_quiet_alone_opens_nothing(self):
        self.assertFalse(link.Companion._request((MB.COMMAND, b"quiet guide.* 1")))
        self.c.tick()
        self.quiet = ("guide.*",)                       # narrowed while standing by: a packet, but no opening
        self.c.tick()
        self.assertIsNone(self.c.opening)
        self.assertFalse(self.c.session)
        self.assertNotIn(b"at", [d.split(b" ")[0] for _, d in self.records(2)])

    def welcomed(self):
        """the doorbell's session, its first packet written (the WELCOME); the slot of that packet"""
        self.c.tick()                                   # "here" in slot 1
        self.c.on_frame(F.TYPE_CONTROL, 9, 1, HELLO % 2)
        self.assertTrue(self.c.session)
        self.t += 1
        self.c.tick()
        first = self.c.slot - 1
        self.assertIn(MB.WELCOME, [k for k, _ in self.records(first)])
        return first

    def test_the_first_packet_of_a_session_says_them(self):
        first = self.welcomed()
        self.assertEqual(self.said(first), "guide.*,kit.dropped,kit.extension")
        self.c.on_frame(F.TYPE_CONTROL, 9, 2, b"HB;n=1;k=%d;m=1;l=0;q=0" % (first + 1))
        self.c.command("ping 9")
        self.t += 1
        self.c.tick()
        self.assertEqual(self.c.slot, first + 2)
        self.assertIsNone(self.said(first + 1))         # not again in the same session

    def test_a_change_in_a_session_goes_with_the_next_packet(self):
        first = self.welcomed()
        self.c.on_frame(F.TYPE_CONTROL, 9, 2, b"HB;n=1;k=%d;m=1;l=0;q=0" % (first + 1))
        self.quiet = ("kit.dropped", "kit.extension")   # narrowed: a session is on, no packet of its own
        self.c.tick()
        self.assertEqual(self.c.slot, first + 1)
        self.c.command("ping 9")
        self.t += 1
        self.c.tick()
        self.assertEqual(self.said(first + 1), "kit.dropped,kit.extension")

    def test_narrowing_while_standing_by_says_them_at_once(self):
        self.c.tick()                                   # "here" in slot 1
        self.t += 5
        self.quiet = ("kit.dropped", "kit.extension")   # someone waits for guide.change
        self.c.tick()
        self.assertEqual(self.c.slot, 3)
        words = [d.split(b" ")[0] for _, d in self.records(2)]
        self.assertEqual(words, [b"here", b"quiet"])    # a "here" ends the addon's doorbell backoff
        self.assertEqual(self.said(2), "kit.dropped,kit.extension")
        self.assertIsNone(self.c.opening)
        self.t += 1
        self.c.tick()
        self.assertEqual(self.c.slot, 3)                # once

    def test_widening_waits_for_the_next_packet(self):
        self.quiet = ("kit.dropped",)
        self.c.tick()                                   # "here" in slot 1
        self.t += 5
        self.quiet = ("guide.*", "kit.dropped", "kit.extension")   # the listener went (its grace too)
        self.c.tick()
        self.assertEqual(self.c.slot, 2)                # nothing written for it
        self.t += link.PRESENCE_EVERY
        self.c.tick()
        self.assertEqual(self.said(2), "guide.*,kit.dropped,kit.extension")

    def test_widening_then_narrowing_back_writes_nothing(self):
        self.c.tick()
        self.quiet = ("guide.*", "kit.dropped", "kit.extension", "x.y")
        self.c.tick()
        self.quiet = ("guide.*", "kit.dropped", "kit.extension")   # as the game holds them: nothing narrower
        self.c.tick()
        self.assertEqual(self.c.slot, 2)

    def test_narrowing_while_a_session_opens_waits_for_it(self):
        self.c.tick()
        self.c.say("hi")
        self.assertTrue(self.c.open("a call"))
        self.quiet = ()
        self.c.tick()
        self.assertEqual(self.c.slot, 3)                # the opening's packet only

    def test_an_older_addon_hears_none(self):
        self.c.tick()
        self.c.on_frame(F.TYPE_CONTROL, 9, 1, b"HELLO;v=0.9.13;s=9;k=2;m=1;p=P1-1;f=4;j=0")
        self.assertTrue(self.c.legacy)
        self.quiet = ()
        self.t += 1
        self.c.tick()
        self.assertGreater(self.c.slot, 2)
        self.assertIsNone(self.said(self.c.slot - 1))

    def test_a_new_game_process_hears_them_again(self):
        self.c.tick()
        self.c.new_process("P2-2")
        self.assertIsNone(self.c.quiet_told)
        self.assertFalse(self.c.quiet_ok)               # what the new process's addon takes: not known yet
        self.c.quiet_ok = True
        self.c.tick()
        self.assertEqual(self.said(1), "guide.*,kit.dropped,kit.extension")

    def test_an_addon_that_stands_by_without_quiet_hears_none(self):
        """WoWBridge 0.9.14 to 0.10.2 (f=5) stand by but note "quiet" as an unknown command and count it as a request:
        not told until a HELLO or PONG says QUIET (f=6), and then at once"""
        self.c.new_process("P2-2")
        self.c.tick()
        self.assertEqual([d.split(b" ")[0] for _, d in self.records(1)], [b"here"])
        self.c.on_frame(F.TYPE_CONTROL, 9, 1, b"HELLO;v=0.10.2;s=9;k=2;m=1;p=P2-2;f=5;j=0")
        self.assertFalse(self.c.quiet_ok or self.c.legacy)
        self.t += link.PRESENCE_EVERY
        self.c.tick()
        self.assertTrue(all(self.said(n) is None for n in range(1, self.c.slot)))
        self.c.on_frame(F.TYPE_CONTROL, 9, 2, b"PONG;id=1;k=3;f=6;v=0.10.3")
        self.assertTrue(self.c.quiet_ok and self.c.quiet_due)

    def test_a_failing_set_keeps_the_last(self):
        self.c.tick()
        def broken():
            raise RuntimeError("no")
        self.c.quiet_now = broken
        self.t += link.PRESENCE_EVERY
        self.c.tick()
        self.assertEqual(self.said(2), "guide.*,kit.dropped,kit.extension")

    def test_a_lost_slot_does_not_send_an_old_set_again(self):
        self.c.tick()
        lost = self.c._resend(self.records(1))
        self.assertEqual([d.split(b" ")[0] for _, d in lost], [b"here"])
        self.assertTrue(self.c.quiet_due)

    def test_the_report_says_them(self):
        self.c.tick()
        self.assertEqual(self.c.report()["quiet"], dict(now=list(self.quiet), told=list(self.quiet)))


if __name__ == "__main__":
    unittest.main()
