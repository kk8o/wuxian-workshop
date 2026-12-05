"""WuxianKit's rules in one place (local/validate.py LIMITS, Rules): the defaults are its Core/Kit.lua ns.LIMITS, a
manifest's limits (I2, dotted keys) override them key by key, and the manifest's own extensions (builtin / official)
replace the built-in list once a manifest says them; everything that checks an app id, an option, a report or an
app's declaration reads them."""
import unittest

from wuxianworkshop.local import manifest as M
from wuxianworkshop.local import validate as V


class Defaults(unittest.TestCase):
    def tearDown(self):
        M.use_kit(None)

    def test_as_wuxiankit_has_them(self):
        r = V.Rules()
        self.assertEqual((r["app.hear.max"], r["app.see.max"], r["app.label.bytes"]), (16, 8, 24))   # Decl.lua
        self.assertEqual((r["option.max"], r["option.choices.max"], r["option.step.positive"]), (16, 12, True))
        self.assertEqual((r["report.key.bytes"], r["report.text.bytes"], r["report.count.nonneg"]), (64, 200, True))
        self.assertEqual(r["local.max"], 32)                                           # Builtins.lua LOCAL_MOST
        self.assertEqual(sorted(r["app.reserved"]), ["help", "lang", "no", "yes"])     # /wk's own words
        for good in ("a", "guild", "my_app2", "a" * 24):
            self.assertTrue(r.app_id(good), good)
        for bad in ("", "1a", "A", "a-b", "a" * 25, "a\n", None, 3, "help", "yes", "no", "lang"):
            self.assertFalse(r.app_id(bad), bad)
        self.assertTrue(r.report_step("step_2"))
        self.assertFalse(r.report_step("Step"))

    def test_the_ids_no_extension_can_have(self):
        """extension.reserved as WuxianKit's table has it (Core/Kit.lua): app (the apps' wakes), lab (the lab's own
        extension) and the state tree's branches state, sm and ui; a manifest that lists them is the one that counts"""
        self.assertEqual(V.Rules()["extension.reserved"], ["app", "lab", "state", "sm", "ui"])
        for eid in ("app", "lab", "state", "sm", "ui"):
            problem = M.id_problem(eid)
            self.assertIsNotNone(problem, eid)
            self.assertIn("lab, state, sm, ui are reserved", problem["hint"])
        self.assertIsNone(M.id_problem("states"))
        M.use_kit({"extensions": [], "limits": {"extension.reserved": ["app", "plan"]}})     # another WuxianKit's list
        self.assertIsNone(M.id_problem("ui"))
        self.assertIsNotNone(M.id_problem("plan"))

    def test_limits_override_and_bad_ones_keep_the_default(self):
        r = V.Rules({"app.hear.max": 20, "app.id": "^[a-z]{1,4}$", "app.reserved": ["stop"], "option.max": 8.0,
                     "report.step": "(", "local.max": "many", "app.see.max": -1, "unknown.key": 3,
                     "option.step.positive": 1})
        self.assertEqual((r["app.hear.max"], r["option.max"]), (20, 8))
        self.assertTrue(r.app_id("help"))                             # the manifest's reserved words only
        self.assertFalse(r.app_id("stop"))
        self.assertFalse(r.app_id("abcde"))
        self.assertEqual((r["report.step"], r["local.max"], r["app.see.max"]), (V.LIMITS["report.step"], 32, 8))
        self.assertIs(r["option.step.positive"], True)
        self.assertNotIn("unknown.key", r.limits)

    def test_use_kit_sets_them_for_every_check(self):
        M.use_kit({"extensions": [], "limits": {"report.key.bytes": 4}})
        self.assertEqual(V.check_report({"app": "a", "key": "abcde", "state": "run"})[0], None)
        M.use_kit(None)
        self.assertIsNotNone(V.check_report({"app": "a", "key": "abcde", "state": "run"})[0])


class Checks(unittest.TestCase):
    def test_reports(self):
        ok, why = V.check_report({"app": "a", "key": "k", "state": "run", "done": -1})
        self.assertIsNone(ok)
        self.assertIn("not negative", why)
        self.assertIsNotNone(V.check_report({"app": "a", "key": "k", "state": "run", "done": 0, "total": 3})[0])
        self.assertIsNotNone(V.check_report({"app": "a", "key": "k", "state": "retry", "retry": -5})[0])
        self.assertIsNone(V.check_report({"app": "help", "key": "k", "state": "run"})[0])

    def test_options(self):
        out = []
        self.assertIsNone(V.check_option({"name": "n", "kind": "number", "step": 0}, 0, set(), out))
        self.assertIn("step", out[-1]["where"])
        many = [{"value": f"v{i}"} for i in range(13)]
        self.assertIsNone(V.check_option({"name": "c", "kind": "choice", "choices": many}, 0, set(), out))
        self.assertIn("at most 12 choices", out[-1]["message"])
        desc, problems = V.check_description("x", {"protocol": 2, "options": [
            {"name": f"o{i}", "kind": "boolean"} for i in range(17)]})
        self.assertIsNone(desc)
        self.assertTrue(any("at most 16 options" in p["message"] for p in problems))
        desc, problems = V.check_description("x", {"protocol": 2, "apps": ["yes"]})
        self.assertIsNone(desc)

    def test_as_kit_lua_has_them(self):
        """the coop-core ns.LIMITS values: option names of 40, titles of 60, labels of 24, text of 200 bytes, report
        data of 4096; "app" is no extension's id"""
        out = []
        self.assertIsNotNone(V.check_option({"name": "n" * 40}, 0, set(), out))
        self.assertIsNone(V.check_option({"name": "n" * 41}, 0, set(), out))
        self.assertIsNotNone(V.check_option({"name": "t", "title": "音" * 20}, 0, set(), out))   # 60 bytes
        self.assertIsNone(V.check_option({"name": "t", "title": "音" * 21}, 0, set(), out))
        label = V.check_option({"name": "c", "kind": "choice", "choices": [{"value": 1, "label": "长" * 9}]}, 0, set(),
                               out)["choices"][0]["label"]
        self.assertEqual(label, "1")                                     # 27 bytes: no label of the kit's
        self.assertIsNone(V.value_problem({"kind": "text"}, "x" * 200))
        self.assertIsNotNone(V.value_problem({"kind": "text"}, "x" * 201))
        report = {"app": "a", "key": "k", "state": "run"}
        self.assertIsNotNone(V.check_report(dict(report, data={"a": "x" * 4080}))[0])
        self.assertIsNone(V.check_report(dict(report, data={"a": "x" * 4100}))[0])
        self.assertIsNone(V.check_report(dict(report, step="s" * 25))[0])
        self.assertIsNotNone(M.id_problem("app"))

    def test_apps_of_a_manifest(self):
        out = []
        kept = M.check_apps([{"app": "help"}, {"app": "ok", "hear": [f"chat:x{i}" for i in range(17)]},
                             {"app": "ok2", "see": [f"f{i}" for i in range(9)]},
                             {"app": "ok3", "controls": [{"cmd": "go", "label": "x" * 25}]},
                             {"app": "fine", "hear": ["chat:guild"]}], "apps", out)
        self.assertEqual([a["app"] for a in kept], ["fine"])
        self.assertEqual([p["where"] for p in M.errors_in(out)],
                         ["apps[0].app", "apps[1].hear", "apps[2].see", "apps[3].controls[0].label"])


class OwnExtensions(unittest.TestCase):
    def tearDown(self):
        M.use_kit(None)

    def test_from_the_manifest_once_it_says_them(self):
        self.assertEqual(M.kit_extensions(), M.KIT_EXTENSIONS)
        M.use_kit({"extensions": [{"id": "chat", "builtin": True}, {"id": "voice"}]})   # no official: an older kit
        self.assertEqual(M.kit_extensions(), M.KIT_EXTENSIONS)
        M.use_kit({"extensions": [{"id": "chat", "builtin": True, "official": False},
                                  {"id": "guides", "official": True}, {"id": "voice", "official": False}]})
        self.assertEqual(M.kit_extensions(), ("chat", "guides"))
        self.assertIsNotNone(M.id_problem("guides"))
        self.assertIsNone(M.id_problem("tune"))                       # not WuxianKit's own in that game
        self.assertIsNotNone(M.id_problem("wk"))


if __name__ == "__main__":
    unittest.main()
