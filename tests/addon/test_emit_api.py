"""WoWBridge's handle for addons, 0.10.3 (interface I1 of plan-coop-1205): ok, why = handle:Emit(topic, data[, opts]),
opts.keep, handle:Listening(topic), WoWBridge.Language(), WoWBridge.Size(data); an event on a quiet topic decided once
as it is emitted (the newest of an addon's on the topic waits, uncounted); the addons' state through a hot load of
WoWBridge. The real Link.lua and API.lua with transport/link.py's Companion."""
import json
import unittest

from tests.addon import test_quiet as TQ
from tests.support.wowmock import lupa


@unittest.skipIf(lupa is None, "lupa not installed")
class Emit(unittest.TestCase):
    def start(self):
        self.q = TQ.Quiet("test_dash_lets_every_topic_ring")   # its harness: standing by, an app that stands by
        s, comp = self.q.start()
        self.addCleanup(s.close)
        s.lua.execute(b"H = WoWBridge.Bind('Kit')")
        return s, comp

    def emit(self, s, topic, data="{ n = 1 }", opts="nil"):
        return tuple(x.decode() if isinstance(x, bytes) else x
                     for x in s.lua.eval(f"{{ H:Emit('{topic}', {data}, {opts}) }}".encode()).values())

    def events(self):
        return [json.loads(text) for kind, text in self.q.got if kind == "EVENT"]

    def online(self, s, comp):
        self.emit(s, "kit.ring")
        s.run(4)
        self.assertEqual(self.q.state(s), "online")

    def test_why(self):
        s, comp = self.start()
        self.q.say(s, comp, "guide.*")
        self.assertEqual(self.emit(s, "guide.change"), (True, "muted"))
        self.assertEqual(self.emit(s, "kit.ready"), (True, "queued"))    # standing by: it rings, and waits
        s.run(4)
        self.assertEqual(self.emit(s, "kit.now"), (True, "sent"))
        self.assertEqual(self.emit(s, "kit.big", "{ s = string.rep('x', 9000) }"), (True, "cut"))
        whys = [self.emit(s, "kit.flood") for _ in range(30)]
        self.assertEqual(whys.count((False, "rate")), 30 - 18, whys)     # BURST 20, two taken
        s.run(3)
        self.emit(s, "kit.after")
        s.run(3)
        after = [e for e in self.events() if e["t"] == "kit.after"][0]
        self.assertEqual(after.get("x"), 12)                             # what was dropped, counted on the next
        with self.assertRaises(Exception):
            s.lua.execute(b"H:Emit('kit.x', {}, 'keep')")

    def test_keep_holds_back_what_would_drop_and_sends_it_in_order(self):
        s, comp = self.start()
        self.online(s, comp)
        whys = [self.emit(s, "kit.many", f"{{ n = {i} }}", "{ keep = true }") for i in range(1, 41)]
        sent = whys.count((True, "sent"))
        self.assertEqual(sent, 20)                                       # BURST at once
        self.assertEqual(whys[sent:], [(True, "queued")] * (40 - sent))
        s.run(8)
        got = [e["d"]["n"] for e in self.events() if e["t"] == "kit.many"]
        self.assertEqual(got, list(range(1, 41)))                        # all, in order
        self.emit(s, "kit.after")
        s.run(3)
        after = [e for e in self.events() if e["t"] == "kit.after"][0]
        self.assertNotIn("x", after)                                     # held back is no drop (it said 21 before)

    def test_keep_holds_at_most_fifty(self):
        s, comp = self.start()
        self.online(s, comp)
        s.lua.execute(b"for i = 1, 90 do H:Emit('kit.many', { n = i }, { keep = true }) end")
        s.run(10)
        got = [e for e in self.events() if e["t"] == "kit.many"]
        self.assertEqual(len(got), 20 + 50)                              # BURST at once, KEPT held back
        self.assertEqual(got[20]["d"]["n"], 1 + 20 + 20)                 # the 20 oldest kept ones went for the newer
        self.assertEqual(got[20].get("x"), 20)

    def test_a_quiet_topic_waits_once_with_its_newest(self):
        s, comp = self.start()
        self.q.say(s, comp, "guide.*")
        for i in range(1, 6):
            self.assertEqual(self.emit(s, "guide.change", f"{{ n = {i} }}"), (True, "muted"))
        self.emit(s, "guide.other")
        self.assertEqual(s.ns[b"EventsWaiting"](), 2)                    # the newest of each topic
        self.assertEqual(s.ns[b"EventsRinging"](s.ns[b"Link"][b"Muted"]), 0)
        self.emit(s, "kit.ring")
        s.run(4)
        got = [(e["t"], e["d"].get("n"), e.get("x")) for e in self.events()]
        self.assertEqual(got, [("guide.change", 5, None), ("guide.other", 1, None), ("kit.ring", 1, None)])

    def test_listening(self):
        s, comp = self.start()
        listening = s.lua.eval(b"function(t) return H:Listening(t) end")
        self.assertTrue(listening(None))                                 # standing by, the app there
        self.assertTrue(listening(b"guide.change"))
        self.q.say(s, comp, "guide.*")
        self.assertFalse(listening(b"guide.change"))
        self.assertTrue(listening(b"kit.ready"))
        comp.farewell()                                                  # the app quits
        s.run(3)
        self.assertFalse(listening(None))
        self.assertFalse(listening(b"kit.ready"))
        s.slash("off")
        self.assertFalse(listening(None))

    def test_language_and_size(self):
        s, comp = self.start()
        WB = s.lua.globals()[b"WoWBridge"]
        self.assertEqual(WB[b"Language"](), b"enUS")
        s.slash("lang zh")
        self.assertEqual(WB[b"Language"](), b"zhCN")
        self.assertEqual(s.lua.eval(b"WoWBridge.Size({ a = 1 })"), len('{"a":1}'))
        self.assertEqual(s.lua.eval(b"WoWBridge.Size({ s = string.rep('x', 9000) })"), 9000 + len('{"s":""}'))

    def test_a_hot_load_keeps_the_handles_and_what_waits(self):
        s, comp = self.start()
        self.emit(s, "kit.waits")                                        # standing by: waits (rings meanwhile)
        s.lua.execute(b"ID = H:Request('kit.ask', { q = 1 }, function(r) GOT = r and r.a end, 60)")
        s.load_addon("WoWBridge", ["API.lua"], ns=s.ns)                  # WoWBridge loaded again
        self.assertTrue(s.lua.eval(b"H:Listening()"))                    # the old handle, the new method
        s.run(5)
        topics = [e["t"] for e in self.events()]
        self.assertIn("kit.waits", topics)
        self.assertIn("kit.ask", topics)
        reply = json.loads(s.lua.eval(b"WoWBridge.Reply(ID, { a = 7 })"))
        self.assertTrue(reply["ok"], reply)
        self.assertEqual(s.lua.eval(b"GOT"), 7)
        self.assertEqual(s.lua.eval(b"(H:Emit('kit.more', {}))"), True)   # an old caller's boolean


if __name__ == "__main__":
    unittest.main()
