"""One error capture (0.10.3): !WuxianWorkshop's handler and event frame are the only ones; WoWBridge listens to them
(WuxianWorkshopCapture.Listen) instead of hooking the handler and the events again. The player's collection, the debug
window and the app get the same error with the same stack, taken once and trimmed of the handlers' own lines. Without
!WuxianWorkshop, WoWBridge hooks them itself, the stack trimmed alike. ns.Try reports an error with the erring
function's stack (xpcall), not the reporting line's (pcall, then the handler)."""
import unittest

from tests.support.wowmock import Session, lupa

# the stack as the client gives it to a handler: the handlers' own lines and the C call into them first
RAW = (b"[Interface/AddOns/WoWBridge/Debug.lua]:150: in function <Interface/AddOns/WoWBridge/Debug.lua:148>\n"
       b"[C]: ?\n"
       b"[Interface/AddOns/!WuxianWorkshop/Core.lua]:262: in function <Interface/AddOns/!WuxianWorkshop/Core.lua:250>\n"
       b"[C]: ?\n"
       b"[Interface/AddOns/Foo/Foo.lua]:3: in function `Broken'\n"
       b"[Interface/AddOns/Foo/Foo.lua]:9: in main chunk\n")
TRIMMED = ("[Interface/AddOns/Foo/Foo.lua]:3: in function `Broken'\n"
           "[Interface/AddOns/Foo/Foo.lua]:9: in main chunk\n")

WATCH = rb"""
local ns = ...
__seen = {}
local add = ns.Console.Add
ns.Console.Add = function(kind, text, detail, ...)
	if kind == "ERR" or kind == "WARN" or kind == "BLOCKED" then
		__seen[#__seen + 1] = { kind = kind, text = text, detail = detail }
	end
	return add(kind, text, detail, ...)
end
__sets = 0
local set = seterrorhandler
seterrorhandler = function(f) __sets = __sets + 1 return set(f) end
"""


@unittest.skipIf(lupa is None, "lupa not installed")
class Capture(unittest.TestCase):
    def session(self, early):
        s = Session(self, early=True if early else None)
        self.addCleanup(s.close)
        s.login()
        s.run(1)
        s.lua.execute(WATCH, s.ns)
        s.lua.globals()[b"__stack"] = RAW
        return s

    def seen(self, s):
        t = s.lua.globals()[b"__seen"]
        return [{k.decode(): (v.decode() if isinstance(v, bytes) else v) for k, v in t[i].items()}
                for i in range(1, len(t) + 1)]

    def test_one_capture_for_all(self):
        s = self.session(early=True)
        g = s.lua.globals()
        self.assertIsNotNone(g[b"WuxianWorkshopCapture"])
        g[b"__error"](b"Interface/AddOns/Foo/Foo.lua:3: attempt to call a nil value")
        (seen,) = self.seen(s)
        self.assertEqual(seen["detail"], TRIMMED)                           # the debug window's (and the app's)
        entry = next(iter(g[b"WuxianWorkshopDB"][b"errors"].values()))
        self.assertEqual(entry[b"stack"].decode(), TRIMMED)                 # the player's collection: the same
        self.assertEqual(len(g[b"__errors"]), 1)                            # the client's own handler: once
        g[b"__fire"](b"LUA_WARNING", 0, b"a warning")
        g[b"__fire"](b"ADDON_ACTION_BLOCKED", b"Foo", b"CastSpellByName()")
        kinds = [e["kind"] for e in self.seen(s)]
        self.assertEqual(kinds, ["ERR", "WARN", "BLOCKED"])                 # once each: no event frame of WoWBridge's
        stats = s.ns[b"Debug"][b"stats"]
        self.assertEqual((stats[b"errors"], stats[b"warnings"], stats[b"blocked"]), (1, 1, 1))

    def test_without_the_platform_addon_the_same_stack(self):
        s = self.session(early=False)
        g = s.lua.globals()
        self.assertIsNone(g[b"WuxianWorkshopCapture"])
        g[b"__error"](b"Interface/AddOns/Foo/Foo.lua:3: attempt to call a nil value")
        (seen,) = self.seen(s)
        self.assertEqual(seen["detail"], TRIMMED)
        g[b"__fire"](b"LUA_WARNING", 0, b"a warning")
        self.assertEqual([e["kind"] for e in self.seen(s)], ["ERR", "WARN"])

    def test_a_hot_load_of_debug_hooks_nothing_twice(self):
        s = self.session(early=True)
        s.load_addon("WoWBridge", ["Debug.lua"], ns=s.ns)
        g = s.lua.globals()
        self.assertEqual(g[b"__sets"], 0)
        g[b"__error"](b"Interface/AddOns/Foo/Foo.lua:3: once")
        self.assertEqual(len(self.seen(s)), 1)

    def test_try_reports_with_the_erring_functions_stack(self):
        s = self.session(early=True)
        g = s.lua.globals()
        ok, err = s.lua.eval(b"(function(ns) return ns.Try(function(a) error('boom ' .. a, 0) end, 'x') end)")(s.ns)
        self.assertEqual((ok, err), (False, b"boom x"))
        (seen,) = self.seen(s)
        self.assertEqual((seen["text"], seen["detail"]), ("boom x", TRIMMED))
        self.assertEqual(len(g[b"__errors"]), 1)
        ok, a, b = s.lua.eval(b"(function(ns) return ns.Try(function(x, y) return x + y, 'fine' end, 1, 2) end)")(s.ns)
        self.assertEqual((ok, a, b), (True, 3, b"fine"))


if __name__ == "__main__":
    unittest.main()
