"""The probes' Lua (agent/probes.py) under Lua 5.1 with stand-ins for the client's frames: the JSON the game answers
with, a trace of fired events (the chattiest counted only, unknown names reported, restricted ones refused before they
reach the game), frames described with their rectangles in client pixels, and the frames under the mouse."""
import unittest

try:
    import lupa.lua51 as lupa
except ImportError:      # pragma: no cover
    lupa = None

from wuxianworkshop.agent import probes as P

STUB = r"""
__now = 100
function GetTime() return __now end
function GetPhysicalScreenSize() return 1920, 1080 end
KNOWN = nil                                    -- nil: every event name is known
SECURE = {}                                    -- globals the game's own code set (issecurevariable)
function issecurevariable(t, name) return t == _G and SECURE[name] == true end
local Frame = {}
Frame.__index = Frame
function CreateFrame(kind, name)
	local f = setmetatable({ events = {} }, Frame)
	if name then _G[name] = f end
	return f
end
function Frame:RegisterEvent(e)
	if KNOWN and not KNOWN[e] then error("Attempt to register unknown event \"" .. e .. "\"") end
	self.events[e] = true
end
function Frame:UnregisterAllEvents() self.events = {} end
function Frame:SetScript(k, fn) self[k] = fn end
function fire(e, ...)
	local f = _G.WuxianWorkshopTrace
	if f.events[e] and f.OnEvent then f.OnEvent(f, e, ...) end
end

-- the UI for inspect: frames (strata, children, scripts) and regions (a draw layer, text or texture)
local Base = {}
function Base.GetObjectType(self) return self.otype end
function Base.IsShown(self) return self.shown ~= false end
function Base.IsVisible(self) return self.shown ~= false and (self.parent == nil or self.parent:IsVisible()) end
function Base.GetAlpha(self) return self.alpha or 1 end
function Base.GetWidth(self) return self.w end
function Base.GetHeight(self) return self.h end
function Base.GetRect(self) if not self.l then return nil end return self.l, self.b, self.w, self.h end
function Base.GetEffectiveScale(self) return self.scale or 1 end
function Base.GetParent(self) return self.parent end
function Base.GetName(self) return self.name end
function Base.GetDebugName(self) return self.name or ((self.parent and self.parent:GetDebugName() or "?") .. ".anon") end
function Base.GetNumPoints(self) return #(self.points or {}) end
function Base.GetPoint(self, i) local p = self.points[i] return p[1], p[2], p[3], p[4], p[5] end
function Base.IsForbidden(self) return self.forbidden == true end
local FrameM = { __index = function(t, k) return rawget(FrameMethods, k) or Base[k] end }
FrameMethods = {
	GetFrameStrata = function(self) return "MEDIUM" end,
	GetFrameLevel = function(self) return 5 end,
	IsMouseEnabled = function(self) return true end,
	IsProtected = function(self) return false end,
	HasScript = function(self, h) return h ~= "OnValueChanged" end,
	GetScript = function(self, h) return self.scripts and self.scripts[h] end,
	GetChildren = function(self) return unpack(self.kids or {}) end,
	GetRegions = function(self) return unpack(self.regions or {}) end,
}
local TextM = { __index = function(t, k)
	if k == "GetDrawLayer" then return function() return "ARTWORK" end end
	if k == "GetText" then return function(self) return self.text end end
	return Base[k]
end }
-- a Line is placed by its two ends: it has GetNumPoints and GetPoint (the region base's), and the client raises on them
local LineM = { __index = function(t, k)
	if k == "GetNumPoints" or k == "GetPoint" then
		return function() error("Line:" .. k .. "(): Wrong object type for function") end
	end
	if k == "GetStartPoint" then return function(self) return unpack(self.from) end end
	if k == "GetEndPoint" then return function(self) return unpack(self.to) end end
	if k == "GetDrawLayer" then return function() return "ARTWORK", 0 end end
	return Base[k]
end }
function NewFrame(t) t.otype = t.otype or "Frame" return setmetatable(t, FrameM) end
function NewText(t) t.otype = "FontString" return setmetatable(t, TextM) end
function NewLine(t) t.otype = "Line" return setmetatable(t, LineM) end
"""


@unittest.skipIf(lupa is None, "lupa (Lua 5.1 for Python) is not installed")
class Probes(unittest.TestCase):
    def setUp(self):
        self.lua = lupa.LuaRuntime(unpack_returned_tuples=True)
        self.lua.execute(STUB)

    def run_chunk(self, chunk):
        return P.parse([self.lua.execute(chunk)])

    def test_json_from_lua(self):
        self.lua.execute("SECRET = {} function issecretvalue(v) return v == SECRET end")    # the client's, there first
        got = self.run_chunk(P.LUA_JSON + r"""
			return J({ n = 3, f = 1.5, big = 2^40, s = 'say "hi"\n', b = false, list = { 1, "两", true }, empty = {},
				hidden = SECRET, deep = { { { { { 1 } } } } } })
		""")
        self.assertEqual(got["n"], 3)
        self.assertEqual(got["f"], 1.5)
        self.assertEqual(got["big"], 2 ** 40)                          # past 32 bits: no %d overflow
        self.assertEqual(got["s"], 'say "hi"\n')
        self.assertIs(got["b"], False)
        self.assertEqual(got["list"], [1, "两", True])
        self.assertEqual(got["empty"], [])
        self.assertEqual(got["hidden"], "<secret>")
        self.assertEqual(got["deep"], [[["<table>"]]])                 # 4 levels, then cut

    def test_numbers_and_strings_json_cannot_hold_as_they_are(self):
        """a number that is not finite is null (the client prints 0/0 as -nan(ind), and there NaN equals every number,
        math.huge too: told by the text, not by comparing); %d only within 32 bits (the client's %d raises past them);
        every byte below 32, the quote and the backslash escaped"""
        self.lua.execute(r"""
			local format = string.format
			string.format = function(f, v, ...)            -- the client's %d: an error past 32 bits, NaN and inf too
				if f == "%d" and not (v > -2147483649 and v < 2147483648) then
					error("integer overflow attempting to store " .. tostring(v))
				end
				return format(f, v, ...)
			end
		""")
        got = self.run_chunk(P.LUA_JSON + r"""
			local nan, bytes = 0/0, {}
			for i = 0, 127 do bytes[#bytes + 1] = string.char(i) end
			return J({ nan, -nan, math.huge, -math.huge, 2^31, -2^31 - 1, 2^40 + 0.5, -0.0, 1/3, 12, table.concat(bytes),
				'两 \\ "' })
		""")
        self.assertEqual(got[:10], [None, None, None, None, 2 ** 31, -2 ** 31 - 1, 2 ** 40 + 0.5, 0, 0.3333, 12])
        self.assertEqual(got[10], "".join(map(chr, range(128))))
        self.assertEqual(got[11], '两 \\ "')

    def test_a_long_answer_keeps_its_rest_for_the_pour(self):
        """answer_chunk returns the first piece of an answer longer than PIECE with its line "1/<pieces>": it fits a RUN
        result (WoWBridge cuts one at 4000 bytes) and ends between two UTF-8 characters. The answer is kept in the game
        under its key, with where each piece ends, for the pour of the rest (Agent.lua), and let go 5 minutes on when
        nobody asked; one piece is all of a short answer and nothing is kept; an answer over MOST bytes is an error"""
        lua = lupa.LuaRuntime(encoding=None, unpack_returned_tuples=True)    # bytes: a cut character would show
        lua.execute(STUB.encode())

        def run(chunk):
            return lua.execute(chunk.encode())
        chunk = P.LUA_JSON + 'return J({ ("两"):rep(3000), "a, b (OnUnload ok)" })'
        answer = run(chunk)
        got = run(P.answer_chunk(chunk, "k1"))
        self.assertLessEqual(len(got), 4000)
        n, first = P.first_piece([got.decode("utf-8")])                 # whole characters: decodes strictly
        self.assertEqual((n, got.partition(b"\n")[0]), (3, b"1/3"))
        self.assertLess(len(first.encode()), P.PIECE)                   # P.PIECE would end inside a character
        kept = lua.eval(b"WuxianWorkshopAnswers.k1")
        self.assertEqual((kept[b"s"], len(kept[b"cuts"]), kept[b"cuts"][1]), (answer, 3, len(first.encode())))
        self.assertEqual(sorted(k.decode() for k in kept), ["at", "cuts", "s"])   # what Agent.lua's Pour reads
        self.assertEqual(run(P.answer_chunk(P.LUA_JSON + "return J({ 1, 2 })", "k2")), b"1/1\n[1,2]")
        self.assertIsNone(lua.eval(b"WuxianWorkshopAnswers.k2"))        # one piece: nothing kept
        run("__now = __now + 299")
        run(P.answer_chunk(chunk, "k3"))
        self.assertIsNotNone(lua.eval(b"WuxianWorkshopAnswers.k1"))
        run("__now = __now + 2")
        run(P.answer_chunk(chunk, "k4"))                                 # the next long answer lets the old ones go
        self.assertIsNone(lua.eval(b"WuxianWorkshopAnswers.k1"))        # never asked for: gone 5 minutes on
        self.assertIsNotNone(lua.eval(b"WuxianWorkshopAnswers.k3"))

        big = run(P.answer_chunk(f'return ("x"):rep({P.MOST + 1})', "k5")).decode()
        with self.assertRaises(ValueError) as cm:
            P.parse([P.first_piece([big])[1]])
        self.assertTrue(str(cm.exception).startswith("the answer is 257 KB, more than the 256 KB a probe brings back"))
        for odd in ([], [5], ["no line"], ["2/3\nx"], ["1/0\nx"], ["1/x\ny"]):
            with self.assertRaises(ValueError) as cm:
                P.first_piece(odd)
            self.assertIn("not the first piece of an answer", str(cm.exception))
        self.assertFalse(hasattr(P, "piece_chunk"))                      # the piece-by-piece way is gone

    def test_a_whole_value(self):
        """whole (run --whole): the code's first value as tostring makes it, up to WHOLE_MOST bytes, past that a Lua error
        (not a probe's JSON)"""
        lua = lupa.LuaRuntime(encoding=None, unpack_returned_tuples=True)
        lua.execute(STUB.encode())

        def run(chunk):
            return lua.execute(chunk.encode())
        self.assertEqual(run(P.answer_chunk("return 42, 43", "w0", whole=True)), b"1/1\n42")
        chunk = 'return ("两"):rep(3000)'
        self.assertEqual(run(P.answer_chunk(chunk, "w1", whole=True)).partition(b"\n")[0], b"1/3")
        self.assertEqual(lua.eval(b"WuxianWorkshopAnswers.w1.s"), "两".encode() * 3000)
        with self.assertRaises(lupa.LuaError) as cm:
            run(P.answer_chunk(f'return ("x"):rep({P.WHOLE_MOST + 1})', "w4", whole=True))
        self.assertIn("the value is 16385 KB, more than the 16384 KB a whole run brings back", str(cm.exception))

    def test_a_filtered_trace(self):
        self.lua.execute('KNOWN = { BAG_UPDATE = true, LOOT_OPENED = true, UNIT_AURA = true }')
        begun = self.run_chunk(P.trace_start("BAG_UPDATE, loot_opened, NOT_AN_EVENT", max_events=3))
        self.assertEqual((begun["tracing"], begun["unknown"]), (2, ["NOT_AN_EVENT"]))
        fire = self.lua.globals().fire
        self.lua.execute("__now = 100.25")
        fire("BAG_UPDATE", 0)
        fire("UNIT_AURA", "player")                                   # not asked for: not registered at all
        self.lua.execute("__now = 101.5")
        fire("LOOT_OPENED", False, "x" * 300, self.lua.eval("{}"))
        fire("BAG_UPDATE", 1)
        fire("BAG_UPDATE", 2)                                         # the fourth: past max_events
        self.lua.execute("__now = 103")
        res = P.trace_result(self.run_chunk(P.trace_stop()))
        self.assertEqual(res["seconds"], 3)
        self.assertEqual(res["kept"], 3)
        self.assertEqual(res["dropped"], 1)
        self.assertEqual(res["counts"], [dict(event="BAG_UPDATE", count=3), dict(event="LOOT_OPENED", count=1)])
        first, loot = res["events"][0], res["events"][1]
        self.assertEqual((first["t"], first["event"], first["args"], first["n"]), (0.25, "BAG_UPDATE", [0], 1))
        self.assertEqual(loot["args"][0], False)
        self.assertEqual(len(loot["args"][1]), 161)                  # cut to 160 characters and an ellipsis
        self.assertTrue(loot["args"][2].startswith("table: "))        # a table as its tostring
        self.assertEqual(self.lua.eval("next(WuxianWorkshopTrace.events)"), None)   # stopped: nothing registered

    def test_an_unfiltered_trace_counts_the_chatty_events_only(self):
        begun = self.run_chunk(P.trace_start())
        self.assertEqual(begun["tracing"], len(P.select_events(None)[0]))   # every event an addon may register
        fire = self.lua.globals().fire
        for _ in range(5):
            fire("UNIT_AURA", "player")
        fire("PLAYER_TARGET_CHANGED")
        res = P.trace_result(self.run_chunk(P.trace_stop()))
        self.assertEqual([e["event"] for e in res["events"]], ["PLAYER_TARGET_CHANGED"])
        self.assertEqual(res["counts"][0], dict(event="UNIT_AURA", count=5))

    def test_the_restricted_events_never_reach_the_game(self):
        events, quiet = P.select_events(None)
        self.assertNotIn("COMBAT_LOG_EVENT_UNFILTERED", events)
        self.assertNotIn("COMBAT_LOG_EVENT_INTERNAL_UNFILTERED", events)
        self.assertIn("BAG_UPDATE", events)
        self.assertIn("UNIT_AURA", quiet)
        self.assertNotIn("COMBAT_LOG_EVENT_UNFILTERED", P.select_events("COMBAT_*")[0])   # a glob leaves them out
        with self.assertRaises(ValueError) as cm:
            P.select_events("BAG_UPDATE, COMBAT_LOG_EVENT_UNFILTERED")
        self.assertIn("COMBAT_LOG_EVENT_UNFILTERED", str(cm.exception))
        with self.assertRaises(ValueError):
            P.select_events("NOTHING_LIKE_THIS_*")

    def test_inspect_a_frame(self):
        self.lua.execute(r"""
			UIParent = NewFrame({ name = "UIParent", l = 0, b = 0, w = 1920, h = 1080, scale = 768 / 1080 })
			MyAddonFrame = NewFrame({ name = "MyAddonFrame", parent = UIParent, l = 100, b = 600, w = 200, h = 100, scale = 768 / 1080,
				points = { { "CENTER", UIParent, "CENTER", 0, 40 } }, scripts = { OnShow = function() end, OnEvent = function() end } })
			local title = NewText({ parent = MyAddonFrame, text = "我的插件", w = 80, h = 14, l = 160, b = 680, scale = 768 / 1080,
				points = { { "TOP", MyAddonFrame, "TOP", 0, -6 } } })
			local close = NewFrame({ name = "MyAddonFrameClose", otype = "Button", parent = MyAddonFrame, shown = false, w = 20, h = 20 })
			MyAddonFrame.kids, MyAddonFrame.regions = { close }, { title }
		""")
        res = self.run_chunk(P.inspect("MyAddonFrame", depth=1))
        self.assertEqual(res["screen"], [1920, 1080])
        f = res["frames"][0]
        self.assertEqual((f["name"], f["type"], f["shown"], f["visible"]), ("MyAddonFrame", "Frame", True, True))
        self.assertEqual(f["rect"], [100, 380, 200, 100])             # client pixels from the top-left
        self.assertEqual(f["points"], [["CENTER", "UIParent", "CENTER", 0, 40]])
        self.assertEqual((f["strata"], f["level"], f["parent"]), ("MEDIUM", 5, "UIParent"))
        self.assertEqual(sorted(f["scripts"]), ["OnEvent", "OnShow"])
        self.assertEqual((f["children_count"], f["regions_count"]), (1, 1))
        close, title = f["children"][0], f["regions"][0]
        self.assertEqual((close["type"], close["shown"], close["visible"]), ("Button", False, False))
        self.assertIsNone(close.get("rect"))                          # never anchored: no rectangle
        self.assertEqual((title["type"], title["text"], title["layer"]), ("FontString", "我的插件", "ARTWORK"))

    def test_a_secret_place_is_said_not_computed(self):
        """seen in the game (ElvUI's player frame, depth 1): its health bar is set from UnitHealth, a secret value on
        this client, so the bar's fill has a secret rectangle; arithmetic on it raised and the whole inspect failed"""
        self.lua.execute(r"""
			SECRET = {}
			function issecretvalue(v) return v == SECRET end
			UIParent = NewFrame({ name = "UIParent", l = 0, b = 0, w = 1920, h = 1080, scale = 768 / 1080 })
			Bar = NewFrame({ name = "Bar", otype = "StatusBar", parent = UIParent, l = 100, b = 600, w = 200, h = 20, scale = 768 / 1080 })
			Bar.regions = { NewFrame({ otype = "Texture", parent = Bar, l = SECRET, b = SECRET, w = SECRET, h = SECRET }) }
		""")
        bar = self.run_chunk(P.inspect("Bar", depth=1))["frames"][0]
        self.assertEqual(bar["rect"], [100, 460, 200, 20])
        fill = bar["regions"][0]
        self.assertEqual((fill["rect"], fill["size"]), ("<secret>", ["<secret>", "<secret>"]))

    def test_a_line_is_placed_by_its_ends(self):
        """seen in the game (BGLite's main window, depth 1, client 1.60.1): a Line region has GetNumPoints and GetPoint,
        the region base's, but the client raises on them ("Wrong object type for function") and the whole inspect
        failed. A Line is placed by its two ends: they are its points, "start" and "end", beside what any region has"""
        self.lua.execute(r"""
			UIParent = NewFrame({ name = "UIParent", l = 0, b = 0, w = 1920, h = 1080, scale = 768 / 1080 })
			Main = NewFrame({ name = "Main", parent = UIParent, l = 100, b = 600, w = 400, h = 300, scale = 768 / 1080 })
			Rule = NewLine({ parent = Main, l = 101, b = 879, w = 398, h = 0, scale = 768 / 1080,
				from = { "TOPLEFT", Main, 1, -21 }, to = { "TOPRIGHT", Main, -1, -21 } })
			local title = NewText({ parent = Main, text = "战场", w = 80, h = 14, l = 260, b = 880, scale = 768 / 1080,
				points = { { "TOP", Main, "TOP", 0, -6 } } })
			Main.regions = { Rule, title }
		""")
        main = self.run_chunk(P.inspect("Main", depth=1))["frames"][0]
        rule, title = main["regions"]
        self.assertEqual((rule["type"], rule["name"], rule["parent"], rule["shown"], rule["visible"], rule["layer"]),
                         ("Line", "Main.anon", "Main", True, True, "ARTWORK"))
        self.assertEqual((rule["size"], rule["rect"]), ([398, 0], [101, 201, 398, 0]))
        self.assertEqual(rule["points"], [["start", "Main", "TOPLEFT", 1, -21], ["end", "Main", "TOPRIGHT", -1, -21]])
        self.assertEqual((title["text"], title["points"]), ("战场", [["TOP", "Main", "TOP", 0, -6]]))   # the one after it
        line = self.run_chunk(P.inspect("Rule"))["frames"][0]                 # a Line as the target
        self.assertEqual((line["type"], line["points"]), ("Line", rule["points"]))

    def test_a_call_refused_leaves_out_only_its_field(self):
        """a method the client refuses on some kind of object (as GetNumPoints on a Line) leaves out what it would give;
        the object's other fields, and the objects after it, are still described"""
        self.lua.execute(r"""
			local function refuse(self) error(self.otype .. ": Wrong object type for function") end
			UIParent = NewFrame({ name = "UIParent", l = 0, b = 0, w = 1920, h = 1080, scale = 768 / 1080 })
			Odd = NewFrame({ name = "Odd", otype = "Oddity", parent = UIParent, l = 10, b = 10, w = 30, h = 30,
				points = { { "CENTER", UIParent, "CENTER", 0, 0 } }, GetNumPoints = refuse, GetEffectiveScale = refuse,
				IsVisible = refuse, GetFrameLevel = refuse, IsMouseEnabled = refuse, HasScript = refuse,
				GetRegions = refuse })
			Odd.kids = { NewFrame({ name = "OddKid", parent = Odd, points = { { "TOP", Odd, "TOP", 0, 0 } },
				GetPoint = refuse }), NewFrame({ name = "Next", parent = Odd, points = { { "BOTTOM", Odd, "BOTTOM", 0, 0 } } }) }
		""")
        odd = self.run_chunk(P.inspect("Odd", depth=1))["frames"][0]
        self.assertEqual((odd["type"], odd["shown"], odd["size"], odd["strata"], odd["parent"]),
                         ("Oddity", True, [30, 30], "MEDIUM", "UIParent"))
        for refused in ("visible", "rect", "level", "mouse"):                # rect: no scale to put it in pixels
            self.assertNotIn(refused, odd)
        self.assertEqual((odd["points"], odd["scripts"], odd["children_count"], odd["regions_count"]), ([], [], 2, 0))
        kid, after = odd["children"]
        self.assertEqual((kid["name"], kid["points"]), ("OddKid", []))      # one point, and GetPoint refused
        self.assertEqual(after["points"], [["BOTTOM", "Odd", "BOTTOM", 0, 0]])

    def test_inspect_the_mouse_and_errors(self):
        self.lua.execute(r"""
			UIParent = NewFrame({ name = "UIParent" })
			local panel = NewFrame({ name = "BigPanel", parent = UIParent })
			local button = NewFrame({ otype = "Button", parent = panel, l = 10, b = 10, w = 50, h = 20 })
			local locked = NewFrame({ name = "Locked", forbidden = true })
			function GetMouseFoci() return { button, locked } end
		""")
        res = self.run_chunk(P.inspect(mouse=True))
        button, locked = res["frames"]
        self.assertEqual((button["type"], button["name"], button["parents"]), ("Button", "BigPanel.anon", ["BigPanel", "UIParent"]))
        self.assertEqual(locked["name"], "<forbidden>")
        with self.assertRaises(ValueError) as cm:
            self.run_chunk(P.inspect("NoSuchThing.window"))
        self.assertIn("target:", str(cm.exception))
        with self.assertRaises(ValueError):
            self.run_chunk(P.inspect("NoSuchFrame"))                 # nil
        with self.assertRaises(ValueError):
            P.inspect(None)

    def test_lua_strings_survive_any_text(self):
        """quoted with escapes: what long brackets got wrong ("[[" is an error in Lua 5.1, CR becomes LF) comes through"""
        for text in ("plain", "a]]b", "x]=]y]==]", "ends with ]", "]", "\nleading newline", "引号 \" 和 ' 都行",
                     "a[[b", "[[", "x\r\ny\rz", "nul \x00 del \x7f bell \x07", "back\\slash \\n", "1\x0012", "\\"):
            self.assertEqual(self.lua.execute("return " + P.lua_str(text)), text)
        with self.assertRaises(ValueError):
            P.lua_str("lone \ud800 surrogate")
        self.assertEqual(self.lua.execute("return (" + P.lua_value({"a[[": ["x\ry", 2 ** 53, -1.5, None, True]}) +
                                          ')["a[["][2]'), 2 ** 53)
        for bad in (2 ** 53 + 1, float("nan"), {"k": "\udfff"}, object()):
            with self.assertRaises(ValueError) as cm:
                P.lua_value(bad)
            self.assertTrue(str(cm.exception).startswith("args:"), cm.exception)

    def test_a_slash_command_runs_its_handler(self):
        """try's slash: the handler of SLASH_<KEY><n>, case-insensitive, with the rest of the line and the edit box"""
        self.lua.execute('SlashCmdList = { FOO = function(msg, box) return "got [" .. msg .. "]", box end } '
                         'SLASH_FOO1, SLASH_FOO2 = "/foo", "/Fo" DEFAULT_CHAT_FRAME = { editBox = "box" }')
        self.assertEqual(self.lua.execute(P.slash_call("/foo  show all  ")), ("got [show all]", "box"))
        self.assertEqual(self.lua.execute(P.slash_call("/FO")), ("got []", "box"))
        with self.assertRaises(lupa.LuaError) as cm:
            self.lua.execute(P.slash_call("/nothere x"))
        self.assertIn("no slash command /nothere", str(cm.exception))
        with self.assertRaises(ValueError):
            P.slash_call("foo")

    def test_a_slash_command_registered_while_loading(self):
        """seen in the game (BlinkHealthText's /bht, client 1.60.1): SlashCmdList is a front table over another (its
        metatable's __index), and the client moves the commands registered in the front one to the one behind: pairs
        saw none of them and try found no command. One registered since (a hot-loaded file) is in the front table and
        hides the one it replaced, from the chat's cache too; behind an __index function the cache, hash_SlashCmdList,
        still knows a command typed before; a loop of __index tables or a hidden metatable ends the search"""
        self.lua.execute(r"""
			DEFAULT_CHAT_FRAME = { editBox = "box" }
			LOADED = { BLINKHEALTH = function(msg, box) return "bht [" .. msg .. "]", box end,
				FOO = function(msg) return "old foo " .. msg end }
			SlashCmdList = setmetatable({}, { __index = LOADED })
			SLASH_BLINKHEALTH1, SLASH_FOO1 = "/bht", "/foo"
		""")
        self.assertEqual(self.lua.execute("local n = 0 for _ in pairs(SlashCmdList) do n = n + 1 end return n"), 0)
        self.assertEqual(self.lua.execute(P.slash_call("/bht move")), ("bht [move]", "box"))
        self.assertEqual(self.lua.execute(P.slash_call("/BHT")), ("bht []", "box"))
        self.lua.execute('hash_SlashCmdList = { ["/FOO"] = LOADED.FOO } '                   # typed before the hot load
                         'SlashCmdList.FOO = function(msg) return "new foo " .. msg end')   # in the front table
        self.assertEqual(self.lua.execute(P.slash_call("/foo x")), "new foo x")

        self.lua.execute('setmetatable(LOADED, { __index = SlashCmdList })')                # a loop
        with self.assertRaises(lupa.LuaError) as cm:
            self.lua.execute(P.slash_call("/nothere"))
        self.assertIn("no slash command /nothere", str(cm.exception))

        self.lua.execute(r"""
			local function baz(msg, box) return "baz [" .. msg .. "]", box end
			SlashCmdList = setmetatable({}, { __index = function(_, k) if k == "BAZ" then return baz end end })
			SLASH_BAZ1, hash_SlashCmdList = "/baz", { ["/BAZ"] = baz }
		""")
        self.assertEqual(self.lua.execute(P.slash_call("/baz hi")), ("baz [hi]", "box"))
        self.lua.execute('hash_SlashCmdList = nil '
                         'SlashCmdList = setmetatable({}, { __index = LOADED, __metatable = "hidden" })')
        with self.assertRaises(lupa.LuaError) as cm:
            self.lua.execute(P.slash_call("/bht"))
        self.assertIn("no slash command /bht", str(cm.exception))

    def test_a_slash_command_of_the_game_is_not_run(self):
        """try runs only a command an addon registered: one the game's own code named (SLASH_RANDOM2 = "/roll", secure:
        what it does other players may see) is refused before anything runs, also under an addon's alias of the game's
        key, under the game's name taken by an addon's key, and when only the chat's cache knows it; with no
        issecurevariable nothing runs"""
        self.lua.execute(r"""
			DEFAULT_CHAT_FRAME = { editBox = "box" }
			RAN = {}
			local function roll(msg) RAN[#RAN + 1] = "roll " .. msg end
			SlashCmdList = { RANDOM = roll, FOO = function(msg) RAN[#RAN + 1] = "foo " .. msg return "foo" end,
				MYROLL = function(msg) RAN[#RAN + 1] = "myroll " .. msg end }
			SLASH_RANDOM1, SLASH_RANDOM2, SLASH_FOO1 = "/random", "/roll", "/foo"
			SECURE.SLASH_RANDOM1, SECURE.SLASH_RANDOM2 = true, true
			SLASH_RANDOM3 = "/dice"                    -- an addon's alias of the game's command
			SLASH_MYROLL1 = "/ROLL"                    -- an addon's key under the game's name
			GAME_ROLL = roll
		""")
        for line in ("/roll 100", "/RANDOM", "/dice 6"):
            with self.assertRaises(lupa.LuaError) as cm:
                self.lua.execute(P.slash_call(line))
            self.assertIn("slash runs only a command an addon registered", str(cm.exception))
            self.assertIn(line.split()[0] + " is the game's own", str(cm.exception))
        self.assertEqual(self.lua.execute(P.slash_call("/foo x")), "foo")
        self.lua.execute('SlashCmdList = setmetatable({}, { __index = function() end }) '
                         'hash_SlashCmdList = { ["/ROLL"] = GAME_ROLL, ["/FOO"] = function() return "foo" end }')
        with self.assertRaises(lupa.LuaError) as cm:
            self.lua.execute(P.slash_call("/roll"))
        self.assertIn("is the game's own", str(cm.exception))
        self.assertEqual(self.lua.execute(P.slash_call("/foo")), "foo")
        self.assertEqual(list(self.lua.eval("RAN").values()), ["foo x"])
        self.lua.execute("issecurevariable = nil")
        with self.assertRaises(lupa.LuaError) as cm:
            self.lua.execute(P.slash_call("/foo"))
        self.assertIn("issecurevariable", str(cm.exception))

    def test_what_the_game_has(self):
        """api_scan, a part at a time: the C_ namespaces with their functions (and the loaded addons), the global
        functions, the Enum and Constants tables, the fields of the tables asked for; what an addon set (not secure)
        apart, with that addon"""
        self.lua.execute(r"""
			local theirs = {}
			function issecurevariable(t, k)
				local by = theirs[t] and theirs[t][k]
				if by then return false, by end
				return true
			end
			function GetBuildInfo() return "1.60.1", "70338", "Oct  9 2026", 16001 end
			C_AddOns = { GetNumAddOns = function() return 2 end, IsAddOnLoaded = function(i) return i == 1 end,
				GetAddOnInfo = function(i) return ({ "WoWBridge", "Other" })[i], "title" end }
			C_Garrison = { GetGarrisonInfo = function() end, GetFollowers = function() end, MAX = 3,
				Hooked = function() end }
			C_Shim, C_Empty = { Thing = function() end }, {}
			function ShimGlobal() end
			Enum = { GameRule = { UserAddonsDisabled = 1, MacrosDisabled = 2 }, Theirs = { A = 1 } }
			Constants = { LegacyConsts = { LEGACY_TREE_PROFESSIONS_ID = 1187, NAME = "x", T = {} } }
			theirs[_G] = { C_Shim = "Shims", ShimGlobal = "Shims" }
			theirs[C_Garrison] = { Hooked = "Hooks" }
			theirs[Enum] = { Theirs = "Enums" }
		""")
        ns = self.run_chunk(P.api_scan("namespaces"))
        self.assertEqual((ns["client"], ns["addons"]), ("1.60.1.70338", ["WoWBridge"]))
        self.assertEqual((ns["namespaces"]["C_Garrison"], ns["namespaces"]["C_Empty"]), (["GetFollowers", "GetGarrisonInfo"], []))
        self.assertNotIn("C_Shim", ns["namespaces"])
        self.assertEqual(ns["replaced"], {"C_Shim": "Shims", "C_Garrison.Hooked": "Hooks"})
        found = self.run_chunk(P.api_scan("globals"))
        self.assertTrue({"GetBuildInfo", "issecurevariable", "print"} <= set(found["globals"]))
        self.assertEqual((found["globals"], found["replaced"]["ShimGlobal"]), (sorted(found["globals"]), "Shims"))
        self.assertNotIn("ShimGlobal", found["globals"])
        tables = self.run_chunk(P.api_scan("tables"))
        self.assertEqual((tables["enums"], tables["constants"], tables["replaced"]),
                         (["GameRule"], ["LegacyConsts"], {"Enum.Theirs": "Enums"}))
        fields = self.run_chunk(P.api_scan("fields", ["Enum.GameRule", "Constants.LegacyConsts", "Enum.Missing"]))
        self.assertEqual(fields["fields"], {"Enum.GameRule": {"UserAddonsDisabled": 1, "MacrosDisabled": 2},
                                            "Constants.LegacyConsts": {"LEGACY_TREE_PROFESSIONS_ID": 1187, "NAME": "x"}})
        for part, names in (("everything", None), ("fields", None), ("fields", ["os.exit"]), ("fields", ["Enum.A B"])):
            with self.assertRaises(ValueError):
                P.api_scan(part, names)


if __name__ == "__main__":
    unittest.main()
