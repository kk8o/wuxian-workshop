"""The colour palette WoWBridge shares with WuxianKit (addon/WoWBridge/Palette.lua, the same file as WuxianKit's
Core/UI/Palette.lua): pinned by its sha256 (change it in both repositories together, see the file's head), loaded before
Skin.lua, the newest version in force (_G.WuxianPalette), and Skin's colours as they were before the palette was shared:
each name from the palette, its own value when the palette has none, rest WoWBridge's own."""
import hashlib
import unittest

from tests.support.wowmock import ADDON, BRIDGE, Session, lupa

PALETTE = ADDON / "WoWBridge" / "Palette.lua"
# the sha256 of the file with LF line endings: the same in WuxianKit's tests/test_palette.py
SHA = "1b85a0e26c0c67163183b467ff02792b362af8209806c8d6a986c8d95643db77"
# WoWBridge's colours before the palette was shared (0.10.2): what it must still look like
LOOK = {"panel": "23242a", "panel2": "2b2f37", "field": "1b1c21", "line": "35363d", "fg": "e8e4d8", "muted": "9c9ea6",
        "gold": "d8a85a", "goldL": "f1c97a", "goldD": "8a6424", "goldSoft": "3a3120", "sky": "7fb3e0", "ok": "6fcf97",
        "bad": "f28b82", "ink": "1b1c21", "rest": "4f9a74"}


def hexes(s):
    return {k.decode(): v.decode() for k, v in s.ns[b"Skin"][b"HEX"].items()}


class TheFile(unittest.TestCase):
    def test_it_is_the_pinned_one(self):
        got = hashlib.sha256(PALETTE.read_bytes().replace(b"\r\n", b"\n")).hexdigest()
        self.assertEqual(got, SHA, "addon/WoWBridge/Palette.lua changed: raise its version, copy it to WuxianKit's "
                                   "Core/UI/Palette.lua and put its new sha256 in both repositories' test_palette.py")

    def test_the_toc_loads_it_before_the_skin(self):
        files = BRIDGE[1]
        self.assertLess(files.index("Palette.lua"), files.index("Skin.lua"))


@unittest.skipIf(lupa is None, "lupa (Lua 5.1 for Python) is not installed")
class Look(unittest.TestCase):
    def session(self, before=None):
        s = Session(self, early=(lambda lua: lua.execute(before.encode())) if before else None)
        self.addCleanup(s.close)
        return s

    def test_the_look_is_as_it_was(self):
        s = self.session()
        self.assertEqual(hexes(s), LOOK)
        c = s.ns[b"Skin"][b"C"][b"gold"]
        self.assertEqual([round(c[i] * 255) for i in (1, 2, 3)] + [c[4]], [0xd8, 0xa8, 0x5a, 1])
        pal = s.lua.globals()[b"WuxianPalette"]
        self.assertEqual(pal[b"version"], 1)
        for k, v in pal[b"hex"].items():                                 # every shared colour is one WoWBridge has
            self.assertEqual(LOOK[k.decode()], v.decode(), k)

    def test_a_newer_palette_is_kept_and_read(self):
        s = self.session("WuxianPalette = { version = 99, hex = { gold = 'ff0000', sky = 'nothex' } }")
        pal = s.lua.globals()[b"WuxianPalette"]
        self.assertEqual(pal[b"version"], 99)                            # not replaced by an older one
        got = hexes(s)
        self.assertEqual(got["gold"], "ff0000")                          # its colour
        self.assertEqual(got["sky"], LOOK["sky"])                        # one that is no colour: WoWBridge's own
        self.assertEqual(got["panel"], LOOK["panel"])                    # one it lacks: WoWBridge's own
        self.assertEqual(got["rest"], LOOK["rest"])

    def test_an_older_palette_is_replaced(self):
        s = self.session("WuxianPalette = { version = 0, hex = { gold = 'ff0000' } }")
        self.assertEqual(s.lua.globals()[b"WuxianPalette"][b"version"], 1)
        self.assertEqual(hexes(s), LOOK)


if __name__ == "__main__":
    unittest.main()
