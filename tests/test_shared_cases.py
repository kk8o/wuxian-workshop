"""The test cases 无限工坊 shares with WuxianKit (tests/fixtures/shared/cases.json, the same file in both repositories:
see its `about` for how to change it): app ids and the other id rules of the manifest's limits (local/validate.py
Rules), ## X-Wuxian-Requires (compat.parse_requires), a skills folder (the MCP server's skills_from), a local
extension's options and a report (validate.check_description, check_report) at the edges of the limits. WuxianKit
runs the same file through its Lua core and its packer (its tests/test_shared_cases.py)."""
import hashlib
import importlib
import json
import tempfile
import unittest
from pathlib import Path

from wuxianworkshop import compat as C
from wuxianworkshop.local import validate as V

CASES = Path(__file__).resolve().parent / "fixtures" / "shared" / "cases.json"
# the sha256 of the file with LF line endings (git may write it with CRLF): the same in both repositories' tests
SHA = "7693cc6ffcbb9d0417e10208c524ab5c445ef39c17f7b6b195c801bdeb4c2e35"


def expand(v):
    """the file's values with {"$text": [[piece, times], ...]} as the text they make"""
    if isinstance(v, dict):
        if set(v) == {"$text"}:
            return "".join(piece * times for piece, times in v["$text"])
        return {k: expand(x) for k, x in v.items()}
    if isinstance(v, list):
        return [expand(x) for x in v]
    return v


def load():
    return expand(json.loads(CASES.read_text(encoding="utf-8")))


def skills_from():
    """the MCP server's reader of a skills folder, wherever it lives now"""
    for name in ("wuxianworkshop.mcp.kit_skills", "wuxianworkshop.mcp.kit_docs", "wuxianworkshop.mcp.kit"):
        try:
            mod = importlib.import_module(name)
        except ImportError:
            continue
        if hasattr(mod, "skills_from"):
            return mod.skills_from
    raise AssertionError("no skills_from in wuxianworkshop.mcp")


class TheFile(unittest.TestCase):
    def test_it_is_the_pinned_one(self):
        got = hashlib.sha256(CASES.read_bytes().replace(b"\r\n", b"\n")).hexdigest()
        self.assertEqual(got, SHA, "tests/fixtures/shared/cases.json changed: copy it to WuxianKit's tests/fixtures/"
                                   "shared/ too and put its new sha256 in both repositories' test_shared_cases.py")


class Cases(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.cases = load()

    def test_ids(self):
        r = V.Rules()
        for group in self.cases["ids"]:
            rule = group["rule"]
            for text, want in [(t, True) for t in group["ok"]] + [(t, False) for t in group["no"]]:
                if rule == "app.id":
                    got = r.app_id(text)
                else:
                    most = f"{rule}.bytes" if f"{rule}.bytes" in V.LIMITS else None
                    reserved = V.LIMITS.get(rule.rsplit(".", 1)[0] + ".reserved") or []
                    got = r.fits(rule, text, most) and text not in reserved
                self.assertEqual(got, want, (rule, text))

    def test_requires(self):
        for case in self.cases["requires"]:
            got = {k.lower(): v for k, v in C.parse_requires(case["text"]).items()}
            self.assertEqual(got, case["needs"], repr(case["text"]))

    def test_skills(self):
        read = skills_from()
        for case in self.cases["skills"]:
            with tempfile.TemporaryDirectory() as d:
                for name, text in case["files"].items():
                    (Path(d) / name).write_bytes(text.encode("utf-8"))
                got = [dict(name=s["name"], title=s["title"], description=s["description"]) for s in read(d)]
            self.assertEqual(got, case["skills"], case["why"])

    def test_options(self):
        for case in self.cases["options"]:
            _, problems = V.check_description("demo", {"protocol": V.PROTOCOL, "options": case["options"]})
            self.assertEqual(not V.errors_in(problems), case["ok"], (case["why"], problems))

    def test_reports(self):
        for case in self.cases["reports"]:
            report, why = V.check_report(case["report"])
            self.assertEqual(report is not None, case["ok"], (case["why"], why))


if __name__ == "__main__":
    unittest.main()
