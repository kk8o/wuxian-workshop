"""The mock client draws frames (tests/support/wowmock.py): each step of its time (__run(dt), what Session.run takes) is
one frame, and the OnUpdate of every frame that shows runs once in it with the seconds since the one before, as in
the game. An addon that keeps its own time off OnUpdate (WuxianKit's state layer: one hidden-unless-needed frame for
all its timers) runs here without a ticker standing in. A frame that is hidden, or whose parent is, gets none."""
import unittest

from tests.support.wowmock import Session, lupa


@unittest.skipIf(lupa is None, "lupa not installed")
class Frames(unittest.TestCase):
    def setUp(self):
        self.s = Session(self, bridge=False)
        self.addCleanup(self.s.close)
        self.s.lua.execute(b"""
            __ticks, __order = {}, {}
            local function make(name, parent)
                local f = CreateFrame("Frame", name, parent)
                f:SetScript("OnUpdate", function(self, elapsed)
                    __ticks[name] = (__ticks[name] or 0) + elapsed
                    __order[#__order + 1] = name
                end)
                return f
            end
            __a = make("a")
            __b = make("b")
            __c = make("c", __b)
        """)

    def ticks(self):
        got = self.s.lua.globals()[b"__ticks"]
        return {k.decode(): round(v, 3) for k, v in got.items()}

    def test_a_frame_that_shows_runs_once_a_step(self):
        s = self.s
        s.run(1.0)                                                # 20 steps of 0.05 s
        self.assertEqual(self.ticks(), {"a": 1.0, "b": 1.0, "c": 1.0})
        order = [name.decode() for name in s.lua.globals()[b"__order"].values()]
        self.assertEqual(order[:6], ["a", "b", "c", "a", "b", "c"])       # each frame: in the order they were set
        s.lua.execute(b"__b:Hide()")
        s.run(0.5, dt=0.25)
        self.assertEqual(self.ticks(), {"a": 1.5, "b": 1.0, "c": 1.0})    # hidden: none; its child neither
        s.lua.execute(b"__b:Show() __a:SetScript('OnUpdate', nil)")
        s.run(0.25, dt=0.25)
        self.assertEqual(self.ticks(), {"a": 1.5, "b": 1.25, "c": 1.25})

    def test_a_timer_due_in_the_step_runs_before_its_frame(self):
        """C_Timer's callbacks of a step come first, then the frame is drawn: what a timer shows is updated at once"""
        s = self.s
        s.lua.execute(b"__b:Hide() C_Timer.After(0.02, function() __order[#__order + 1] = 'timer' __b:Show() end)")
        s.run(0.05)
        order = [name.decode() for name in s.lua.globals()[b"__order"].values()]
        self.assertEqual(order, ["timer", "a", "b", "c"])
        self.assertTrue(s.lua.eval(b"__a:GetScript('OnUpdate') ~= nil"))


if __name__ == "__main__":
    unittest.main()
