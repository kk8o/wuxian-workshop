-- 无限工坊's colours, as the App and wuxianwow.com have them (app.css :root; ink: text on gold): one file, the same byte
-- for byte in WoWBridge (Palette.lua) and WuxianKit (Core\UI\Palette.lua), each .toc loading it before its Skin. The
-- newest copy loaded is the one in force: it sets _G.WuxianPalette only when none is there or the one there has a lower
-- version. Each Skin takes its colours from it by name and keeps its own value of each (for an older palette without
-- one); a colour only one addon uses stays in that addon's Skin (WoWBridge: rest; WuxianKit: skySoft, amber).
-- hex: "rrggbb" by name. A change: here, version raised, the file copied to the other repository and its new sha256
-- put in both tests (无限工坊 tests/addon/test_palette.py, WuxianKit tests/test_palette.py).
local VERSION = 1

local there = _G.WuxianPalette
if type(there) == "table" and type(there.version) == "number" and there.version >= VERSION then return end

_G.WuxianPalette = {
	version = VERSION,
	hex = { panel = "23242a", panel2 = "2b2f37", field = "1b1c21", line = "35363d", fg = "e8e4d8", muted = "9c9ea6",
		gold = "d8a85a", goldL = "f1c97a", goldD = "8a6424", goldSoft = "3a3120", sky = "7fb3e0", ok = "6fcf97",
		bad = "f28b82", ink = "1b1c21" },
}
