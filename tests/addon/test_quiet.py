"""Quiet topics (the app's "quiet <topics> <ms>"): the real Link.lua and API.lua under Lua 5.1 with transport/link.py's
Companion. Standing by, an event on a topic the app said nobody listens to waits and does not ring the doorbell (each
session costs a mailbox slot); one on any other topic rings as ever, and the quiet ones go up with it. A quiet said
longer than QUIET_TTL ago counts as none, as does an app that never says one: every event rings then."""
import unittest

from tests.support.wowmock import Session, lupa
from wuxianworkshop.core import mailbox as MB
from wuxianworkshop.transport import link

QUIET_TTL = 1800


@unittest.skipIf(lupa is None, "lupa not installed")
class Quiet(unittest.TestCase):
    def start(self):
        """a standing-by companion and the addon logged in, standing by (as test_standby.StandBy.start)"""
        self.got = []
        s = Session(self, db=b'{ appNew = true, link = "standby" }')
        comp = link.Companion(s.addons, clock=s.now, log=lambda *_: None, ping_every=4, hb_every=5, hb_lazy=5,
                              on_debug=lambda kind, text: self.got.append((kind, text)))
        comp.standby = True
        comp.settings(False, 300.0)
        s.comp = comp
        comp.new_process("P1-100")
        s.login()
        s.run(6)
        return s, comp

    def say(self, s, comp, text):
        """the app's "quiet" in a packet of its own, as it writes one standing by (no stamp: no session)"""
        comp._direct([(MB.COMMAND, f"quiet {text} {int(s.now() * 1000)}".encode())], s.now())
        s.run(2)

    def emit(self, s, topic):
        s.lua.execute(f"WoWBridge.Bind('Kit'):Emit('{topic}', {{ n = 1 }})".encode())

    def state(self, s):
        return s.ns[b"Link"][b"State"]().decode()

    def quiet(self, s):
        q = s.lua.globals()[b"WoWBridgeDB"][b"quiet"]
        if q is None:
            return None
        return [p.decode() for p in q[b"list"].values()]

    def events(self):
        return [text for kind, text in self.got if kind == "EVENT"]

    def assertStandsBy(self, s, comp):
        self.assertEqual(self.state(s), "standby")
        self.assertFalse(comp.session)
        self.assertFalse(s.ns[b"Frame"][b"IsShown"]())

    def test_quiet_is_kept_as_a_list_and_dash_is_none(self):
        s, comp = self.start()
        try:
            self.assertIsNone(self.quiet(s))
            self.say(s, comp, "guide.*,kit.dropped,kit.extension")
            self.assertEqual(self.quiet(s), ["guide.*", "kit.dropped", "kit.extension"])
            at = s.lua.eval(b"WoWBridgeDB.quiet.at")
            self.assertLessEqual(abs(at - s.lua.eval(b"time()")), 3)
            self.assertStandsBy(s, comp)                        # the app's say: no session, nothing busy
            self.say(s, comp, "-")
            self.assertEqual(self.quiet(s), [])
            comp._direct([(MB.COMMAND, b"quiet")], s.now())     # nothing said: the last one stays
            s.run(2)
            self.assertEqual(self.quiet(s), [])
            self.assertStandsBy(s, comp)
        finally:
            s.close()

    def test_a_quiet_topic_waits_and_a_loud_one_rings_and_takes_it_up(self):
        s, comp = self.start()
        try:
            self.say(s, comp, "guide.*,kit.dropped")
            self.emit(s, "guide.change")                        # a prefix
            self.emit(s, "kit.dropped")                         # a whole topic
            s.run(4)
            self.assertStandsBy(s, comp)
            self.assertEqual(s.ns[b"EventsWaiting"](), 2)       # kept, not dropped
            self.assertEqual(self.events(), [])
            self.emit(s, "kit.dropped.more")                    # "kit.dropped" is no prefix: this one rings
            s.run(4)
            self.assertTrue(comp.session)
            self.assertEqual(self.state(s), "online")
            events = self.events()
            for topic in ("guide.change", "kit.dropped", "kit.dropped.more"):
                self.assertTrue(any(f'"t":"{topic}"' in e for e in events), (topic, events))
            self.assertEqual(s.ns[b"EventsWaiting"](), 0)
        finally:
            s.close()

    def test_dash_lets_every_topic_ring(self):
        s, comp = self.start()
        try:
            self.say(s, comp, "guide.*")
            self.say(s, comp, "-")                              # somebody listens now
            self.emit(s, "guide.change")
            s.run(4)
            self.assertTrue(comp.session)
            self.assertTrue(any('"guide.change"' in e for e in self.events()), self.got)
        finally:
            s.close()

    def test_a_narrower_quiet_rings_for_what_waits(self):
        """the app writes a quiet without a topic it listens to now: what waits on that topic rings at once"""
        s, comp = self.start()
        try:
            self.say(s, comp, "guide.*,kit.dropped")
            self.emit(s, "guide.change")
            s.run(4)
            self.assertStandsBy(s, comp)
            self.say(s, comp, "kit.dropped")
            s.run(3)
            self.assertTrue(comp.session)
            self.assertTrue(any('"guide.change"' in e for e in self.events()), self.got)
        finally:
            s.close()

    def test_an_old_quiet_counts_as_none(self):
        s, comp = self.start()
        try:
            self.say(s, comp, "guide.*")
            self.emit(s, "guide.change")
            s.run(4)
            self.assertStandsBy(s, comp)
            s.lua.execute(f"WoWBridgeDB.quiet.at = time() - {QUIET_TTL - 30}".encode())
            s.run(2)
            self.assertStandsBy(s, comp)                        # not yet
            s.lua.execute(f"WoWBridgeDB.quiet.at = time() - {QUIET_TTL}".encode())
            s.run(3)
            self.assertTrue(comp.session)                       # the app that said it is gone: it rings
            self.assertTrue(any('"guide.change"' in e for e in self.events()), self.got)
        finally:
            s.close()

    def test_an_app_that_never_says_quiet_rings_as_before(self):
        s, comp = self.start()
        try:
            s.lua.execute(b"WoWBridgeDB.quiet = nil")
            self.emit(s, "guide.change")
            s.run(4)
            self.assertTrue(comp.session)
            self.assertEqual(self.state(s), "online")
            self.assertTrue(any('"guide.change"' in e for e in self.events()), self.got)
        finally:
            s.close()

    def test_quiet_is_kept_across_a_reload(self):
        s, comp = self.start()
        try:
            self.say(s, comp, "guide.*")
            s2 = s.reload()
            s2.login()
            s2.run(4)
            self.assertEqual(self.quiet(s2), ["guide.*"])
            self.emit(s2, "guide.change")
            s2.run(4)
            self.assertStandsBy(s2, comp)
            self.emit(s2, "kit.ready")
            s2.run(4)
            self.assertTrue(comp.session)
        finally:
            s.close()

    def test_the_app_tells_the_addon_once_it_said_it_takes_them(self):
        """the whole way: the companion says nothing of them until the addon's HELLO says QUIET (f=6); then the next
        packet carries them, and from then on what nobody listens to waits"""
        s, comp = self.start()
        try:
            comp.quiet_now = lambda: ("guide.*", "kit.dropped")
            self.assertFalse(comp.quiet_ok)                     # this process said nothing yet
            self.emit(s, "kit.ready")                           # loud: a session, its HELLO says f=6
            s.run(8)
            self.assertTrue(comp.quiet_ok)
            self.assertEqual(self.quiet(s), ["guide.*", "kit.dropped"])
            s.run(320)                                          # the session ends (idle: 300 s here)
            self.assertStandsBy(s, comp)
            self.emit(s, "guide.change")
            s.run(4)
            self.assertStandsBy(s, comp)                        # waits for the next session
        finally:
            s.close()

    def test_events_ringing_counts_only_the_loud_ones(self):
        s, comp = self.start()
        try:
            self.emit(s, "a.one")                               # standing by: both wait (no tick has rung yet)
            self.emit(s, "b.two")
            ns = s.ns
            muted = s.lua.eval(b"function(t) return t == 'a.one' end")
            self.assertEqual(ns[b"EventsWaiting"](), 2)
            self.assertEqual(ns[b"EventsRinging"](muted), 1)
            self.assertEqual(ns[b"EventsRinging"](), 2)
        finally:
            s.close()


if __name__ == "__main__":
    unittest.main()
