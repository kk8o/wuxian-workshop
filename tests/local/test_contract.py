"""The checks of an extension's calls before they run (local/contract.py): each finding and what must not be one, the
words when the table of capabilities is not whole, and what extension_load says changed. Extension folders of their own
in a temporary folder; the game's WuxianKit manifest is a dict given here, never the daemon's or the game's."""
import json
import os
import tempfile
import time
import unittest
from pathlib import Path

from wuxianworkshop.local import contract as CT
from wuxianworkshop.local import manifest as M

from .util import HostCase

# A small mail collector: its game half declares cmd as an enumeration, the program sends a word it lacks and polls
# the state every 0.3 s while collecting.
MINI_LUA = '''local Kit = WuxianKit
local ext = Kit:Extension("mini_game", { title = "mini", version = "0.1.0" })

-- the state in one call
ext:See("state", {
\ttitle = "state",
\tdoc = "Returns {box, count, phase}.",
\trun = function(self) return { phase = "idle" } end,
})

ext:Keep("cmd", {
\ttitle = "cmd", doc = "Sends a control command: {cmd: go|pause|stop}.",
\targs = { cmd = "go|pause|stop" },
\trun = function(self, args) self.db.cmd = args.cmd end,
})

ext:Keep("take", {
\targs = { box = "number", slot = "number", ["count"] = "number?" },
\trun = function(self, args) end,
})

ext:Event("emptied", { doc = "the mailbox is empty", data = { count = "number" } })
'''

MINI_MAIN = '''import threading
import time

from wuxiankit import Extension

ext = Extension()
POLL = 1.5


def _loop():
    while True:
        st = ext.call("mini_game.state", timeout=4) or {}
        time.sleep(0.3 if st.get("phase") == "collecting" else POLL)


@ext.keep("resume")
def resume():
    ext.call("mini_game.cmd", {"cmd": "resume"}, timeout=3)
    return {"ok": True}


@ext.keep("take")
def take(box, slot):
    return ext.call("mini_game.take", {"box": box, "slot": slot})


if __name__ == "__main__":
    ext.run(lambda: threading.Thread(target=_loop, daemon=True).start())
'''

TOC = "## Interface: 120001\n## Title: {name}\n## X-WuxianKit-Extension: {eid}\nMini.lua\n"


def kit(*exts, **more):
    """a WuxianKit manifest of these extensions: (id, {cap name: args}, [event topics]) or (id, {name: (kind, args)})"""
    out = []
    for eid, caps, *events in exts:
        rows = []
        for name, spec in caps.items():
            kind, args = spec if isinstance(spec, tuple) else ("keep", spec)
            rows.append(dict(id=f"{eid}.{name}", kind=kind, args=args, doc="", title=name))
        out.append(dict(id=eid, addon="WuxianX", state="on", capabilities=rows,
                        events=[dict(topic=f"{eid}.{t}") for t in (events[0] if events else [])]))
    return dict(revision="r1", protocol=1, extensions=out, **more)


class Folder(unittest.TestCase):
    """an extension folder of its own: write() its files, manifest() its manifest as check_manifest reads it"""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.folder = Path(self.tmp.name) / "mini"
        self.folder.mkdir()
        self.addCleanup(self.tmp.cleanup)

    def write(self, rel, text):
        path = self.folder / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
        return path

    def manifest(self, addons=None, **fields):
        d = dict(id="mini", title="mini", version="0.1.0", run=["python", "main.py"], **fields)
        if addons:
            d["addons"] = addons
        self.write(M.MANIFEST, json.dumps(d))
        self.write("AGENT.md", "# mini\n")
        m, problems = M.check_manifest(self.folder)
        self.assertIsNotNone(m, problems)
        return m

    def sample(self, lua=MINI_LUA):
        self.write("main.py", MINI_MAIN)
        self.write("addons/WuxianMini/Mini.lua", lua)
        self.write("addons/WuxianMini/WuxianMini.toc", TOC.format(name="WuxianMini", eid="mini_game"))
        return self.manifest(addons=["WuxianMini"])

    def found(self, m, described=None, **kw):
        return CT.problems(m, described, **kw)

    def at(self, problems, word):
        return [p for p in problems if word in p["where"]]


class MiniSample(Folder):
    def test_resume_and_the_poll_are_caught(self):
        found = self.found(self.sample())
        self.assertTrue(all(p["level"] == "warning" for p in found), found)
        resume = self.at(found, "main.py:18: mini_game.cmd")
        self.assertEqual(len(resume), 1, found)
        self.assertIn('cmd is one of go|pause|stop, not "resume"', resume[0]["message"])
        self.assertIn("addons/WuxianMini/Mini.lua:11", resume[0]["message"])
        self.assertIn("bad_args", resume[0]["message"])
        poll = self.at(found, ": poll")
        self.assertEqual(len(poll), 1, found)
        self.assertEqual(poll[0]["where"], "main.py:11: poll")
        self.assertIn("mini_game.state", poll[0]["message"])
        self.assertIn("waits 0.3 s a round (line 13)", poll[0]["message"])
        self.assertIn("16384", poll[0]["message"])
        self.assertIn("about 82 minutes", poll[0]["message"])
        self.assertIn('@ext.on("bus:mini_game.<topic>")', poll[0]["hint"])
        self.assertIn("self:Emit", poll[0]["hint"])
        self.assertEqual(len(found), 2, found)            # take and state are called right: nothing of them

    def test_against_the_game_table_when_the_game_half_is_another_addon(self):
        self.write("main.py", MINI_MAIN)
        m = self.manifest()
        table = kit(("mini_game", {"state": ("see", []), "cmd": {"cmd": "go|pause|stop"},
                                    "take": {"box": "number", "slot": "number"}}))
        found = self.found(m, kit=table, online=True)
        self.assertEqual([p["where"] for p in found], ["main.py:18: mini_game.cmd", "main.py:11: poll"], found)
        self.assertNotIn("Mini.lua", found[0]["message"])

    def test_offline_says_what_was_not_checked(self):
        self.write("main.py", MINI_MAIN)
        m = self.manifest()
        found = self.found(m, kit=None, online=False)
        calls = self.at(found, "calls")
        self.assertEqual(len(calls), 1, found)
        self.assertEqual(calls[0]["message"],
                         "not checked: the game is not online, so mini_game.cmd, mini_game.state, mini_game.take "
                         "were compared with no table at all; whether they exist and take these arguments is not known")
        self.assertIn("start the game", calls[0]["hint"])
        self.assertFalse([p for p in found if "no capability" in p["message"]], found)
        self.assertEqual(len(self.at(found, ": poll")), 1)   # a poll is one with or without the table

    def test_offline_with_the_saved_table_still_checks_what_it_has(self):
        self.write("main.py", MINI_MAIN)
        m = self.manifest()
        table = kit(("mini_game", {"cmd": {"cmd": "go|pause|stop"}}))
        found = self.found(m, kit=table, online=False)
        self.assertEqual(len(self.at(found, "mini_game.cmd")), 1, found)          # resume, from the saved table
        calls = self.at(found, "calls")
        self.assertEqual(len(calls), 1, found)
        self.assertIn("mini_game.state, mini_game.take were compared only with the WuxianKit table saved when "
                      "the game was last online", calls[0]["message"])

    def test_no_table_while_online(self):
        self.write("main.py", MINI_MAIN)
        found = self.found(self.manifest(), kit=None, online=True)
        self.assertIn("not checked: the game's WuxianKit table is not known yet", self.at(found, "calls")[0]["message"])


class Calls(Folder):
    TABLE = kit(("tune", {"cvar.get": ("see", {"name": "string"}), "cvar.set": ("do", {"name": "string",
                                                                                       "value": "string"}),
                          "pick": ("see", {"n": "number", "mode": "fast|slow?", "data": "table?", "x": "any?"})},
                 ["changed"]))

    def calls(self, body, **kw):
        self.write("main.py", "from wuxiankit import Extension as E\n\nkit = E()\n\n\ndef f(v):\n" + body)
        return self.found(self.manifest(), **dict(dict(kit=self.TABLE, online=True), **kw))

    def test_right_calls_say_nothing(self):
        found = self.calls('    kit.call("tune.cvar.get", {"name": "x"})\n'
                           '    kit.call("tune.pick", {"n": 1, "mode": "fast", "data": [1], "x": v})\n'
                           '    kit.call("tune.pick", {"n": v, "mode": None})\n'
                           '    kit.call("tune.pick", args)\n'                      # made elsewhere: not read
                           '    kit.call("tune.pick", {"n": 2, **v})\n'
                           '    kit.call(v, {"anything": 1})\n'
                           '    kit.call("tune.pick", args={"n": -1})\n'
                           '    other.call("tune.nope", {})\n')                     # not an Extension
        self.assertEqual(found, [])

    def test_wrong_arguments(self):
        found = self.calls('    kit.call("tune.pick", {"n": "1", "mode": "slowly", "extra": 2})\n'
                           '    kit.call("tune.pick", {"mode": f"{v}"})\n'
                           '    kit.call("tune.cvar.get")\n')
        messages = [p["message"] for p in found]
        self.assertIn("tune.pick: n is a number, not a string: the call is refused (bad_args)", messages)
        self.assertIn('tune.pick: mode is one of fast|slow, not "slowly": the call is refused (bad_args)', messages)
        self.assertIn("tune.pick takes no argument extra (it takes data (table?), mode (fast|slow?), n (number), "
                      "x (any?)): the call is refused (bad_args)", messages)
        self.assertIn("tune.pick: n is missing (number): the call is refused (bad_args)", messages)
        self.assertIn("tune.cvar.get: name is missing (string): the call is refused (bad_args)", messages)
        self.assertEqual(len(found), 5, found)            # an f-string is a string: not judged against the words
        self.assertEqual({p["where"].split(": ")[0] for p in found}, {"main.py:7", "main.py:8", "main.py:9"})

    def test_a_proposal_and_what_is_not_there(self):
        found = self.calls('    kit.call("tune.cvar.set", {"name": "a", "value": "1"})\n'
                           '    kit.call("tune.nope")\n'
                           '    kit.call("nobody.here", {})\n')
        self.assertIn("tune.cvar.set is a do capability (a proposal the player confirms): ext.call refuses it "
                      "(not_allowed)", found[0]["message"])
        self.assertIn("tune has no capability nope (the game's WuxianKit (online now); it has: cvar.get, cvar.set, "
                      "pick)", found[1]["message"])
        self.assertIn("no capability nobody.here: no extension nobody in the game's WuxianKit", found[2]["message"])
        self.assertEqual(len(found), 3, found)

    def test_local_extensions_and_itself(self):
        entries = [dict(id="voice", described=dict(capabilities=[dict(id="voice.say", kind="point",
                                                                         args={"text": "string"})])),
                   dict(id="later", described=None)]
        own = dict(capabilities=[dict(id="mini.echo", kind="see", args={"text": "string"})])
        self.write("main.py", "from wuxiankit import Extension\n\next = Extension()\n\n\ndef f(v):\n"
                              '    ext.call("voice.say", {"text": 1})\n'
                              '    ext.call("later.x", {})\n'
                              '    ext.call("mini.echo", {"text": "a", "more": 1})\n')
        found = CT.problems(self.manifest(), own, kit=self.TABLE, online=True, entries=entries)
        self.assertIn("voice.say: text is a string, not a number", found[0]["message"])
        self.assertIn("mini.echo takes no argument more", found[1]["message"])
        self.assertEqual(found[2]["where"], "calls")
        self.assertIn("not checked: the local extension later has not run yet", found[2]["message"])
        self.assertEqual(found[2]["hint"], "extension_load later once, then check this one again")
        self.assertEqual(len(found), 3, found)

    def test_tests_and_what_a_package_leaves_out_are_not_read(self):
        bad = 'from wuxiankit import Extension\next = Extension()\next.call("tune.nope")\n'
        self.write("tests/test_x.py", bad)
        self.write("venv/x.py", bad)
        self.write("models/x.py", bad)
        self.write("main.py", "print(1)\n")
        m = self.manifest(pack={"exclude": ["models/*"]})
        self.assertEqual(self.found(m, kit=self.TABLE, online=True), [])

    def test_a_file_that_does_not_parse_is_left_to_its_start(self):
        self.write("main.py", "def (:\n")
        self.assertEqual(self.found(self.manifest(), kit=self.TABLE, online=True), [])


class Polls(Folder):
    def polls(self, body, entries=()):
        self.write("main.py", "import time\nimport threading\nfrom time import sleep\nimport wuxiankit as wk\n\n"
                              "ext = wk.Extension()\nstop = threading.Event()\nQUICK = 0.5\n\n\n" + body)
        return [p for p in CT.problems(self.manifest(), None, entries=entries) if p["where"].endswith(": poll")]

    def test_kinds_of_waits_are_polls(self):
        for wait in ("time.sleep(0.3)", "sleep(QUICK)", "stop.wait(1)", "stop.wait(timeout=QUICK * 2 - 0.1)",
                     "ext.sleep(0.2)", "q.get(timeout=0.1)", "q.get(True, 0.1)", "lock.acquire(timeout=0.1)",
                     "lock.acquire(True, QUICK)", "fut.result(0.1)", "fut.result(timeout=0.1)", "t.join(0.1)",
                     "t.join(timeout=QUICK)"):
            with self.subTest(wait=wait):
                found = self.polls(f"def run():\n    for i in range(1000):\n        ext.call('mail.state')\n"
                                   f"        {wait}\n")
                self.assertEqual(len(found), 1, found)
                self.assertEqual(found[0]["where"], "main.py:12: poll")

    def test_not_polls(self):
        cases = {
            "slow": "def run():\n    while True:\n        ext.call('mail.state')\n        time.sleep(2)\n",
            "unknown": "def run(t):\n    while True:\n        ext.call('mail.state')\n        time.sleep(t)\n",
            "a function only defined there": "def run():\n    while True:\n        def tick():\n"
                                              "            ext.call('mail.state')\n        time.sleep(0.1)\n",
            "itself": "def run():\n    while True:\n        ext.call('mini.state')\n        time.sleep(0.1)\n",
            "a local extension": "def run():\n    while True:\n        ext.call('voice.say')\n"
                                 "        time.sleep(0.1)\n",
            "no call": "def run():\n    while True:\n        time.sleep(0.1)\n",
            "over what it reads": "def run(names):\n    for name in names:\n        ext.call('mail.state')\n",
            "a queue says when": "def run(q):\n    while True:\n        item = q.get()\n"
                                 "        ext.call('mail.take', item)\n",
            "a queue that waits long": "def run(q):\n    while True:\n        item = q.get(timeout=5)\n"
                                       "        ext.call('mail.take', item)\n",
            "a default, not a time": "def run(d):\n    while True:\n        n = d.get('n', 0.1)\n"
                                     "        ext.call('mail.take', n)\n        time.sleep(3)\n",
            "an event with no time": "def run():\n    while True:\n        stop.wait()\n        ext.call('mail.state')\n",
            "an await": "async def run(q):\n    while True:\n        await q.get()\n        ext.call('mail.state')\n",
            "a generator": "def run():\n    while True:\n        yield ext.call('mail.state')\n",
            "a sleep in what it calls": "def nap(t):\n    time.sleep(t)\n\n\ndef run():\n    while True:\n"
                                        "        ext.call('mail.state')\n        nap(3)\n",
            "once": "def run():\n    while True:\n        return ext.call('mail.state')\n",
            "once, broken off": "def run():\n    while not ext.call('mail.state'):\n        break\n",
        }
        entries = [dict(id="voice", described=None)]
        for name, body in cases.items():
            with self.subTest(name):
                self.assertEqual(self.polls(body, entries), [])

    def test_loops_that_wait_nowhere_and_waits_in_the_condition(self):
        cases = {   # name: (body, line of the loop, what the message says of its pace)
            "no sleep": ("def run():\n    while True:\n        ext.call('mail.state')\n", 12,
                         "does not wait between rounds"),
            "the call in the condition": ("def run():\n    while not ext.call('mail.state').get('ready'):\n"
                                          "        pass\n", 12, "does not wait between rounds"),
            "the call in the condition, a sleep": ("def run():\n    while not ext.call('mail.state')['ready']:\n"
                                                   "        time.sleep(0.1)\n", 12, "waits 0.1 s a round (line 13)"),
            "the wait in the condition": ("def run():\n    while not stop.wait(0.2):\n        ext.call('mail.state')\n",
                                          12, "waits 0.2 s a round (line 12)"),
            "many known rounds": ("def run():\n    for i in range(100000):\n        ext.call('mail.state')\n", 12,
                                  "does not wait between rounds; it runs 100000 rounds, 100000 calls to the game"),
            "through a function": ("def read():\n    return ext.call('mail.state')\n\n\ndef run():\n"
                                   "    while True:\n        read()\n", 16, "does not wait between rounds"),
        }
        for name, (body, line, pace) in cases.items():
            with self.subTest(name):
                found = self.polls(body)
                self.assertEqual(len(found), 1, found)
                self.assertEqual(found[0]["where"], f"main.py:{line}: poll")
                self.assertIn(pace, found[0]["message"])
                if "does not wait" in pace:
                    self.assertIn("they are gone as fast as the game answers", found[0]["message"])
        self.assertEqual(self.polls("def run():\n    while not stop.wait(2):\n        ext.call('mail.state')\n"), [])
        self.assertEqual(self.polls("def run():\n    for i in range(200):\n        ext.call('mail.state')\n"), [])

    def test_through_a_function_it_calls(self):
        # a common way: the call is in a helper, the loop calls the helper and sleeps
        found = self.polls("def _state():\n    try:\n        return ext.call('mail.state', timeout=4) or {}\n"
                           "    except Exception:\n        return None\n\n\n"
                           "def _loop():\n    while True:\n        st = _state()\n        if st is None:\n"
                           "            time.sleep(1.0)\n            continue\n"
                           "        time.sleep(0.3 if st.get('phase') == 'collecting' else 1.5)\n")
        self.assertEqual(len(found), 1, found)
        self.assertEqual(found[0]["where"], "main.py:19: poll")
        self.assertIn("this loop calls _state() (line 20), which calls mail.state in the game, and waits 0.3 s a "
                      "round (line 24)", found[0]["message"])
        self.assertIn('@ext.on("bus:mail.<topic>")', found[0]["hint"])

    def test_through_a_method_and_directly(self):
        found = self.polls("class Reader:\n    def read(self):\n        return ext.call('mail.state')\n\n"
                           "    def run(self):\n        while True:\n            self.read()\n"
                           "            ext.call('mail.count')\n            stop.wait(0.5)\n")
        self.assertEqual(len(found), 1, found)
        self.assertIn("this loop calls mail.count in the game; and read() (line 17), which calls mail.state in the "
                      "game, and waits 0.5 s", found[0]["message"])
        self.assertIn("about 68 minutes", found[0]["message"])           # two calls a round

    def test_a_fixed_plan_is_no_poll(self):
        # a fixed plan: six steps, each a mark, a take, 2.2 s, a count
        head = ("TAKE_PLAN = [('letter', 300), ('letter', 600), ('letter', 900),\n"
                "            ('parcel', 600), ('money', 1000), ('money', 2000)]\n\n\n"
                "def _progress(busy, step=0):\n    ext.call('mail.progress', {'busy': busy, 'step': step})\n\n\n"
                "def _take(kind, hold):\n    ext.call('mail.mark')\n    time.sleep(WAIT)\n"
                "    return ext.call('mail.count')\n\n\n")
        loop = ("def _run():\n    for i, (kind, hold) in enumerate(TAKE_PLAN, 1):\n        _progress(True, i)\n"
                "        _take(kind, hold)\n        time.sleep(0.3)\n")
        self.assertEqual(self.polls("WAIT = 2.2\n" + head + loop), [])           # 2.5 s a round
        self.assertEqual(self.polls("WAIT = 0.1\n" + head + loop), [])           # 0.4 s, but 18 calls in all
        self.assertEqual(len(self.polls("WAIT = 0.1\n" + head + loop.replace("enumerate(TAKE_PLAN, 1)", "plan"))),
                         1)                                                        # rounds not known: a poll

    def test_known_rounds_count_the_calls_in_all(self):
        body = ("def run():\n    for i in range({n}):\n        ext.call('mail.state')\n        ext.call('mail.count')\n"
                "        time.sleep(0.1)\n")
        self.assertEqual(self.polls(body.format(n=100)), [])                     # 200 calls
        found = self.polls(body.format(n=150))
        self.assertEqual(len(found), 1, found)
        self.assertIn("waits 0.1 s a round (line 15); it runs 150 rounds, 300 calls to the game in all: ",
                      found[0]["message"])
        for it in ("(1, 2, 3)", "range(0, 300, 100)", "reversed([1, 2])"):
            with self.subTest(it):
                self.assertEqual(self.polls(body.replace("range({n})", it)), [])

    def test_the_sleeps_of_a_function_it_calls_count(self):
        body = ("def read():\n    if stop.is_set():\n        time.sleep(5)\n    time.sleep({s})\n"
                "    return ext.call('mail.state')\n\n\n"
                "def run():\n    while True:\n        read()\n        time.sleep(0.5)\n")
        found = self.polls(body.format(s=1.0))
        self.assertEqual(len(found), 1, found)
        self.assertIn("which calls mail.state in the game, and waits 1.5 s a round (lines 14, 21)",
                      found[0]["message"])
        self.assertEqual(self.polls(body.format(s=1.5)), [])                     # 2 s a round

    def test_one_level_only(self):
        cases = {
            "two levels": "def a():\n    return ext.call('mail.state')\n\n\ndef b():\n    return a()\n\n\n"
                          "def run():\n    while True:\n        b()\n        time.sleep(0.1)\n",
            "the function it is in": "def run():\n    ext.call('mail.state')\n    while True:\n        run()\n"
                                     "        time.sleep(0.1)\n",
            "a local extension's": "def say():\n    ext.call('voice.say')\n\n\ndef run():\n    while True:\n"
                                   "        say()\n        time.sleep(0.1)\n",
            "a method of another class": "class A:\n    def read(self):\n        return ext.call('mail.state')\n\n\n"
                                         "class B:\n    def read(self):\n        return 1\n\n"
                                         "    def run(self):\n        while True:\n            self.read()\n"
                                         "            time.sleep(0.1)\n",
            "slow": "def read():\n    return ext.call('mail.state')\n\n\ndef run():\n    while True:\n"
                    "        read()\n        time.sleep(5)\n",
        }
        for name, body in cases.items():
            with self.subTest(name):
                self.assertEqual(self.polls(body, [dict(id="voice", described=None)]), [])

    def test_a_nested_loop_says_it_once(self):
        found = self.polls("def run():\n    while True:\n        for i in range(3):\n"
                           "            ext.call('mail.state')\n            ext.call('mail.count')\n"
                           "            time.sleep(0.25)\n")
        self.assertEqual(len(found), 1, found)
        self.assertEqual(found[0]["where"], "main.py:12: poll")
        self.assertIn("mail.count, mail.state", found[0]["message"])
        self.assertIn("about 34 minutes", found[0]["message"])   # two calls a round of 0.25 s


class Hears(Folder):
    def hears(self, described=None, source="", **kw):
        self.write("main.py", "from wuxiankit import Extension\next = Extension()\n" + source)
        return [p for p in CT.problems(self.sample_lua(), described, **kw) if "bus:" in p["where"]]

    def sample_lua(self):
        self.write("addons/WuxianMini/Mini.lua", MINI_LUA)
        self.write("addons/WuxianMini/WuxianMini.toc", TOC.format(name="WuxianMini", eid="mini_game"))
        return self.manifest(addons=["WuxianMini"])

    def test_a_misspelt_topic(self):
        found = self.hears(dict(capabilities=[], hears=[dict(entry="bus:mini_game.emptid"),
                                                         dict(entry="bus:mini_game.emptied", when="x")]))
        self.assertEqual(len(found), 1, found)
        self.assertEqual(found[0]["where"], "initialize: hears: bus:mini_game.emptid")
        self.assertIn("mini_game declares no event mini_game.emptid (its addons/ Lua; it has: mini_game.emptied)",
                      found[0]["message"])

    def test_from_the_source_and_the_game(self):
        table = kit(("tune", {}, ["changed"]))
        found = self.hears(None, '@ext.on("bus:tune.chnged")\ndef heard(item):\n    pass\n\n\n'
                                 '@ext.on("bus:tune.changed")\ndef also(item):\n    pass\n\n\n'
                                 'ext.on("bus:nobody.x")\next.on("game:combat.start")\n', kit=table, online=True)
        self.assertEqual([p["where"] for p in found], ["main.py:3: bus:tune.chnged"], found)
        self.assertIn("(the game's WuxianKit; it has: tune.changed)", found[0]["message"])

    def test_a_prefix(self):
        found = self.hears(dict(capabilities=[], hears=[dict(entry="bus:mini_game.*"),
                                                         dict(entry="bus:mini_game.emptied.*")]))
        self.assertEqual([p["where"] for p in found], ["initialize: hears: bus:mini_game.emptied.*"], found)
        self.assertIn("mini_game declares no event that starts with mini_game.emptied. (its addons/ Lua; it has: "
                      "mini_game.emptied): a misspelt prefix is never heard", found[0]["message"])
        table = kit(("tune", {}, ["changed", "saved"]))
        found = self.hears(None, '@ext.on("bus:tune.*")\ndef heard(item):\n    pass\n\n\n'
                                 'ext.on("bus:tun.*")\n', kit=table, online=True)
        self.assertEqual(found, [])                       # (tun: no table of it, nothing to say)
        found = self.hears(None, 'ext.on("bus:tune.chang.*")\n', kit=table, online=True)
        self.assertEqual(len(found), 1, found)
        self.assertIn("tune declares no event that starts with tune.chang.", found[0]["message"])

    def test_no_hears_no_finding(self):
        self.assertEqual(self.hears(dict(capabilities=[])), [])
        self.assertEqual(self.hears(None), [])

    def test_an_emit_counts_as_a_topic(self):
        m = self.sample_lua()
        lua = MINI_LUA + '\next:On("MAIL_INBOX_UPDATE", function(self) self:Emit("updated", {}) end)\n'
        self.write("addons/WuxianMini/Mini.lua", lua)
        found = [p for p in CT.problems(m,
                                        dict(capabilities=[], hears=[dict(entry="bus:mini_game.updated")]))
                 if "bus:" in p["where"]]
        self.assertEqual(found, [])


class EnumWarning(Folder):
    def test_a_bare_string_command(self):
        lua = MINI_LUA.replace('args = { cmd = "go|pause|stop" }', 'args = { cmd = "string", name = "string", '
                                                                     'take_mode = "string?" }')
        self.write("main.py", "print(1)\n")
        self.write("addons/WuxianMini/Mini.lua", lua)
        self.write("addons/WuxianMini/WuxianMini.toc", TOC.format(name="WuxianMini", eid="mini_game"))
        found = CT.problems(self.manifest(addons=["WuxianMini"]))
        self.assertEqual([p["where"] for p in found], ["addons/WuxianMini/Mini.lua:11: mini_game.cmd args.cmd",
                                                       "addons/WuxianMini/Mini.lua:11: mini_game.cmd args.take_mode"])
        self.assertIn('write the words it takes as an enumeration (cmd = "go|pause|stop")', found[0]["hint"])
        self.assertIn('(take_mode = "go|pause|stop?")', found[1]["hint"])

    def test_the_games_table_at_the_call(self):
        self.write("main.py", 'from wuxiankit import Extension\next = Extension()\n'
                              'ext.call("mail.cmd", {"cmd": "resume"})\n'
                              'ext.call("mail.cmd", {"cmd": "pause"})\n'
                              'ext.call("mail.mode", {"mode": "x"})\n'
                              'ext.call("mail.load", {"name": "x"})\n'
                              'ext.call("mail.pick", {"op": "a"})\n')
        table = kit(("mail", {"cmd": {"cmd": "string"}, "mode": {"mode": "string?"}, "load": {"name": "string"},
                              "pick": {"op": "a|b"}}))
        rows = table["extensions"][0]["capabilities"]
        rows[0]["doc"] = "Sends a control command to the in-game collector: {cmd: stop|pause|resume}. At once."
        rows[1]["doc"] = "Sets how it takes: one|all."
        found = CT.problems(self.manifest(), kit=table, online=True)
        self.assertEqual([p["where"] for p in found],
                         ["main.py:3: mail.cmd args.cmd", "main.py:5: mail.mode args.mode"])
        self.assertEqual(found[0]["message"], 'mail.cmd: cmd is a bare "string" in the game\'s table: it takes any '
                                              'word, and a word the code does not handle silently does nothing (its '
                                              'doc names stop, pause, resume)')
        self.assertIn('its author should declare cmd as an enumeration ("stop|pause|resume")', found[0]["hint"])
        self.assertIn("(its doc names one, all)", found[1]["message"])
        self.assertIn('("one|all?")', found[1]["hint"])
        rows[0]["doc"] = "Sends a command."
        found = CT.problems(self.manifest(), kit=table, online=True)
        self.assertTrue(found[0]["message"].endswith("silently does nothing"), found[0])
        self.assertIn('("go|pause|stop")', found[0]["hint"])

    def test_doc_words(self):
        self.assertEqual(CT.doc_words('{"cmd": "a|b"} and x|y', "cmd"), ["a", "b"])
        self.assertEqual(CT.doc_words("mode = fast | slow", "mode"), ["fast", "slow"])
        self.assertEqual(CT.doc_words("one of x|y", "cmd"), ["x", "y"])
        self.assertEqual(CT.doc_words("nothing here", "cmd"), [])
        self.assertEqual(CT.doc_words(None, "cmd"), [])

    def test_lua_read(self):
        self.write("addons/A/A.lua", '--[[ ext:See("commented", {}) ]]\nlocal L = {}\n'
                                     'local ext = WuxianKit:Extension("a", {})\n'
                                     '-- ext:Keep("gone", {})\n'
                                     'ext:See("s", SPEC)\next:Keep("k", { args = { ["n"] = "number", t = "table?" }, '
                                     'run = function() local x = { args = 1 } end })\n'
                                     'frame:Point("TOPLEFT", 0, 0)\n')
        self.write("addons/A/B.lua", 'ext:Point("p", { doc = [[long]] .. "x" })\n')
        known, decls = CT.lua_known(self.folder, ["A"])
        self.assertEqual(set(known), {"a"})
        caps = known["a"].caps
        self.assertEqual(sorted(caps), ["a.k", "a.p", "a.s"])
        self.assertIsNone(caps["a.s"]["args"])
        self.assertEqual(caps["a.k"]["args"], {"n": "number", "t": "table?"})
        self.assertEqual((caps["a.p"]["kind"], caps["a.p"]["args"], caps["a.p"]["at"]),
                         ("point", {}, "addons/A/B.lua:1"))
        self.assertEqual(caps["a.k"]["at"], "addons/A/A.lua:6")


class Changed(Folder):
    def setUp(self):
        super().setUp()
        self.root = Path(self.tmp.name) / "state"
        self.write("main.py", "print(1)\n")
        self.write("data/a.txt", "a")
        self.write("__pycache__/x.pyc", "x")
        self.m = self.manifest()

    def caps(self, **docs):
        return {f"mini.{n}": dict(kind="see", doc=d, args={}) for n, d in docs.items()}

    def test_first_none_then_what_changed(self):
        self.assertIsNone(CT.changed(self.root, "mini", self.folder, self.m, self.caps(a="A", b="B")))
        self.assertTrue((self.root / "extensions" / "mini" / CT.SNAPSHOT).is_file())
        same = CT.changed(self.root, "mini", self.folder, self.m, self.caps(a="A", b="B"))
        self.assertEqual(same["files"], dict(added=[], removed=[], modified=[]))
        self.assertEqual(same["capabilities"], dict(added=[], removed=[], changed=[]))
        self.assertNotIn("counts", same)
        self.write("main.py", "print(2)\n")
        self.write("new.py", "x")
        (self.folder / "data" / "a.txt").unlink()
        self.write("__pycache__/y.pyc", "y")                     # left out as a package leaves it out
        caps = self.caps(a="A again", c="C")
        caps["mini.a"]["args"] = {"n": "number"}
        out = CT.changed(self.root, "mini", self.folder, self.m, caps)
        self.assertEqual(out["files"], dict(added=["new.py"], removed=["data/a.txt"], modified=["main.py"]))
        self.assertEqual(out["capabilities"], dict(added=["mini.c"], removed=["mini.b"],
                                                   changed=[dict(id="mini.a", what=["doc", "args"])]))
        self.assertRegex(out["since"], r"^\d{4}-\d\d-\d\d \d\d:\d\d:\d\d$")

    def test_a_file_touched_but_the_same_is_not_modified(self):
        CT.changed(self.root, "mini", self.folder, self.m, None)
        path = self.folder / "main.py"
        os.utime(path, (time.time() + 100, time.time() + 100))
        out = CT.changed(self.root, "mini", self.folder, self.m, None)
        self.assertEqual(out["files"]["modified"], [])
        self.assertIsNone(out["capabilities"])               # none known either time

    def test_registered_then_loaded(self):
        CT.changed(self.root, "mini", self.folder, self.m, self.caps(old="O"))   # (another one of the id, before)
        CT.remember(self.root, "mini", self.folder, self.m, added=True)         # (added: no description yet)
        self.assertIsNone(CT.read_snapshot(self.root, "mini")["capabilities"])
        out = CT.changed(self.root, "mini", self.folder, self.m, self.caps(a="A"))
        self.assertIsNone(out["capabilities"])                        # nothing to compare with
        out = CT.changed(self.root, "mini", self.folder, self.m, self.caps(a="A"), before_caps=None)
        self.assertEqual(out["capabilities"]["added"], [])            # the last load's are kept
        CT.remember(self.root, "mini", self.folder, self.m)
        out = CT.changed(self.root, "mini", self.folder, self.m, None, before_caps=self.caps(z="Z"))
        self.assertIsNone(out["capabilities"])                        # the start failed: not known now

    def test_many_are_cut_and_counted(self):
        CT.changed(self.root, "mini", self.folder, self.m, self.caps())
        for i in range(25):
            self.write(f"many/f{i:02}.txt", str(i))
        out = CT.changed(self.root, "mini", self.folder, self.m, self.caps(**{f"c{i:02}": "" for i in range(22)}))
        self.assertEqual(len(out["files"]["added"]), CT.LIST_MOST)
        self.assertEqual(out["files"]["added"][0], "many/f00.txt")
        self.assertEqual(out["counts"], {"files.added": 25, "capabilities.added": 22})
        self.assertEqual(len(out["capabilities"]["added"]), CT.LIST_MOST)


class OnTheHost(HostCase):
    """extension_check and extension_load with real processes of the fixture: the calls are checked, the load says what
    changed (the host has no game: offline, no table)"""

    def test_check_and_load(self):
        row, folder = self.add()
        (folder / "poller.py").write_text("import time\nfrom wuxiankit import Extension\next = Extension()\n\n\n"
                                          "def loop():\n    while True:\n        ext.call('mail.state')\n"
                                          "        time.sleep(0.3)\n", encoding="utf-8")
        found = self.host.check("fx")["problems"]
        self.assertEqual([p["where"] for p in found if p["where"] in ("calls", "poller.py:7: poll")],
                         ["calls", "poller.py:7: poll"], found)
        self.assertIn("not checked: the game is not online, so mail.state", self.at(found, "calls"))
        first = self.host.load_("fx")
        self.assertEqual(first["changed"]["files"], dict(added=["poller.py"], removed=[], modified=[]))   # since added
        self.assertIsNone(first["changed"]["capabilities"])
        self.assertIn("poller.py:7: poll", [p["where"] for p in first["check"]["problems"]])
        (folder / "poller.py").unlink()
        (folder / "AGENT.md").write_text("# fx again\n", encoding="utf-8")
        again = self.host.load_("fx")
        self.assertEqual(again["changed"]["files"], dict(added=[], removed=["poller.py"], modified=["AGENT.md"]))
        self.assertEqual(again["changed"]["capabilities"], dict(added=[], removed=[], changed=[]))
        self.assertNotIn("poller.py:7: poll", [p["where"] for p in again["check"]["problems"]])

    def test_the_table_the_host_is_given(self):
        self.host.kit_manifest = lambda: kit(("mail", {"state": ("see", {"n": "number"})}))
        self.host.game_side = lambda: dict(online=True, extensions={})
        row, folder = self.add()
        (folder / "caller.py").write_text("from wuxiankit import Extension\next = Extension()\n"
                                          "ext.call('mail.state', {})\n", encoding="utf-8")
        found = self.host.check("fx")["problems"]
        self.assertIn("mail.state: n is missing (number): the call is refused (bad_args)",
                      [p["message"] for p in found])

    def test_removed_and_added_again_is_compared_with_itself(self):
        row, folder = self.add()
        self.host.load_("fx")
        snapshot = self.host.root / "extensions" / "fx" / CT.SNAPSHOT
        self.assertIsNotNone(CT.read_snapshot(self.host.root, "fx")["capabilities"])
        self.host.remove("fx")
        self.assertFalse(snapshot.exists())
        other = self.root / "ext" / "fx2"
        from .util import make_extension
        make_extension(other, "fx")
        (other / "more.py").write_text("print(1)\n", encoding="utf-8")
        self.host.add(str(other))
        self.assertIsNone(CT.read_snapshot(self.host.root, "fx")["capabilities"])
        first = self.host.load_("fx")
        self.assertEqual(first["changed"]["files"], dict(added=[], removed=[], modified=[]))   # itself when added
        self.assertIsNone(first["changed"]["capabilities"])

    @staticmethod
    def at(problems, where):
        return next(p["message"] for p in problems if p["where"] == where)


class Robust(Folder):
    """what an odd source does: never all the checks gone, never a check that hangs"""

    def test_a_deep_expression_and_numbers_too_big(self):
        terms = " + ".join(["1"] * 3000)
        self.write("main.py", "import time\nfrom wuxiankit import Extension\next = Extension()\n\n\n"
                              f"def big():\n    return {terms}\n\n\n"
                              "def run():\n    while True:\n        ext.call('mail.state')\n"
                              f"        time.sleep({terms} * 0)\n"
                              "        time.sleep(0.2)\n\n\n"
                              "def bounded():\n    for i in range(1e400):\n        ext.call('mail.a')\n"
                              "        time.sleep(0.1)\n"
                              "    for i in range(10 ** 400):\n        ext.call('mail.b')\n        time.sleep(0.1)\n"
                              f"    for i in range({10 ** 400}):\n        ext.call('mail.c')\n"
                              "        time.sleep(0.1)\n")
        found = CT.problems(self.manifest())
        polls = [p["where"] for p in found if p["where"].endswith(": poll")]
        self.assertEqual(polls, ["main.py:11: poll", "main.py:18: poll", "main.py:21: poll", "main.py:24: poll"],
                         found)                            # rounds not known: polls, as a while loop is
        self.assertFalse([p for p in found if "reading it failed" in p["message"]], found)

    def test_one_file_that_fails_leaves_the_others(self):
        body = ("import time\nfrom wuxiankit import Extension\next = Extension()\n\n\n"
                "def run():\n    while True:\n        ext.call('mail.state')\n        time.sleep(0.2)\n")
        self.write("a.py", body)
        self.write("b.py", body)
        real = CT.poll_problems

        def broken(src, *args):
            if src.rel == "a.py":
                raise RecursionError("maximum recursion depth exceeded")
            return real(src, *args)
        from unittest import mock
        with mock.patch.object(CT, "poll_problems", broken):
            found = CT.problems(self.manifest())
        self.assertEqual([p["where"] for p in found], ["calls", "a.py", "b.py:7: poll"], found)
        self.assertEqual(found[1]["message"], "not checked for its calls: reading it failed (RecursionError); the "
                                              "other files were checked")

    def test_unclosed_long_brackets_are_quick(self):
        for opener in ("[[", "--[[", "[==[", "--[=["):
            with self.subTest(opener):
                text = (opener + "\n") * (256 * 1024 // (len(opener) + 1))
                started = time.monotonic()
                toks = CT.lua_tokens(text)
                self.assertLess(time.monotonic() - started, 3.0)
                self.assertEqual(bool(toks), not opener.startswith("--"))    # (a comment: no tokens)
        toks = CT.lua_tokens('local s = [[ never closed\next:See("a", {})\nlocal t = [==[ok]==] --[[ c\n'
                             'x = "y"\n')
        self.assertIn(("str", "a", 2), toks)
        self.assertIn(("str", "ok", 3), toks)
        self.assertIn(("name", "x", 4), toks)                # an unclosed --[[ is a comment to the end of its line

    def test_a_check_that_takes_too_long_stops_and_says_so(self):
        self.write("main.py", MINI_MAIN)
        self.write("addons/WuxianMini/Mini.lua", MINI_LUA)
        self.write("addons/WuxianMini/WuxianMini.toc", TOC.format(name="WuxianMini", eid="mini_game"))
        m = self.manifest(addons=["WuxianMini"])
        found = CT.problems(m, seconds=1e-9)
        self.assertEqual(found[-1]["where"], "calls")
        self.assertTrue(found[-1]["message"].startswith("not finished: the checks of the calls took more than 1e-09 "
                                                        "s"), found)
        self.assertEqual(len(CT.problems(m)), 2)               # with time enough: resume and the poll


class GameAndLua(Folder):
    """the game's table and the extension's own Lua together: the game's while it is online, and one never says a
    capability is not there when its Lua declares names that are not written out"""

    LUA = ('local ext = WuxianKit:Extension("mini_game", {})\n'
           'ext:Keep("local_only", { args = { n = "string" } })\n'
           'ext:Keep("both", { args = { n = "string" } })\n')

    def setUp(self):
        super().setUp()
        self.write("addons/WuxianMini/WuxianMini.toc", TOC.format(name="WuxianMini", eid="mini_game"))

    def found(self, lua, calls, **kw):
        self.write("addons/WuxianMini/Mini.lua", lua)
        self.write("main.py", "from wuxiankit import Extension\next = Extension()\n" + calls)
        return CT.problems(self.manifest(addons=["WuxianMini"]), **kw)

    def test_both_tables(self):
        table = kit(("mini_game", {"game_only": {}, "both": {"n": "number"}}))
        calls = ('ext.call("mini_game.game_only")\next.call("mini_game.local_only", {"n": "a"})\n'
                 'ext.call("mini_game.both", {"n": "a"})\next.call("mini_game.none")\n')
        online = self.found(self.LUA, calls, kit=table, online=True)
        self.assertEqual(len(online), 2, online)
        self.assertTrue(online[0]["message"].startswith("mini_game.both: n is a number, not a string: "), online)
        self.assertIn("mini_game has no capability none (the game's WuxianKit (online now); it has: both, "
                      "game_only, local_only)", online[1]["message"])
        offline = self.found(self.LUA, calls, kit=table, online=False)
        self.assertEqual(len(offline), 1, offline)          # the Lua is the newer: n a string, as it is passed
        self.assertIn("mini_game has no capability none (this extension's addons/ Lua", offline[0]["message"])

    def test_names_not_written_out(self):
        lua = self.LUA + 'for _, name in ipairs({ "a", "b" }) do\n  ext:See(name, {})\nend\nlocal T = "t"\n' \
                         'ext:Event(T, {})\n'
        found = self.found(lua, 'ext.call("mini_game.a")\next.call("mini_game.both", {"n": 1})\n'
                                '@ext.on("bus:mini_game.t")\ndef heard(item):\n    pass\n')
        self.assertEqual([p["message"] for p in found], ["mini_game.both: n is a string, not a number (addons/"
                                                         "WuxianMini/Mini.lua:3): the call is refused (bad_args)"])
        found = self.found(self.LUA, 'ext.call("mini_game.a")\n@ext.on("bus:mini_game.t")\ndef heard(item):\n'
                                     '    pass\n')
        self.assertEqual(len(found), 2, found)              # all written out: both said
        known, _ = CT.lua_known(self.folder, ["WuxianMini"])
        self.assertFalse(known["mini_game"].dynamic)


LAB_GAME = [dict(id="state", version=1, on=True, pending_off=False), dict(id="sm", version=1, on=False, pending_off=False)]
LAB_TOC = "## Interface: 120001\n## Title: {name}\n## X-WuxianKit-Extension: {eid}\n{more}Core.lua\n"


class Lab(Folder):
    """the lab modules (a preview): what is a module's and not declared, in the program and in an addon's Lua, and the
    declared modules the game does not give now. Warnings all; each module once"""

    MAIN = ('from wuxiankit import Extension\next = Extension()\n\n\n'
            '@ext.on("state:ui.auction")\ndef changed(item):\n    pass\n\n\n'
            'def read():\n'
            '    ext.call("lab.state.get", {"path": "ui.auction"})\n'
            '    ext.call("lab.state.changes", {"since": 3})\n'
            '    return ext.call("lab.sm.list")\n')
    TABLE = kit(("kit", {"lab.list": ("see", {})}),
                ("lab", {"state.get": ("see", {"path": "string"}), "state.changes": ("see", {"since": "number?"}),
                         "sm.list": ("see", {})}))

    def lab(self, problems):
        return [p for p in problems if "lab" in p["message"] or "lab" in p["where"].lower()]

    def manifest(self, addons=None, **fields):
        fields.setdefault("requires", {"workshop": "0.10.4"})            # (what a lab extension writes: see below)
        return super().manifest(addons, **fields)

    def test_the_workshop_it_requires(self):
        """0.10.3 and older know no lab, take hear entries in lowercase only, have no wuxiankit.lab: the extension
        says it needs 0.10.4, or it is warned (once)"""
        self.write("main.py", self.MAIN)
        for requires in ({}, {"workshop": "0.10.3"}, {"kit": "0.10.0"}):
            found = self.found(self.manifest(lab={"state": 1, "sm": 1}, requires=requires), kit=self.TABLE,
                               online=True)
            self.assertEqual([p["where"] for p in found], ["wuxian-extension.json: requires.workshop"], found)
            self.assertEqual(found[0]["level"], "warning")
            self.assertIn("its manifest declares lab modules (a preview), but requires.workshop is", found[0]["message"])
            self.assertIn("无限工坊 before 0.10.4 does not know lab", found[0]["message"])
            self.assertIn('write "requires": {"workshop": "0.10.4"} in wuxian-extension.json', found[0]["hint"])
        for workshop in ("0.10.4", "0.11.0", "1.0"):
            self.assertEqual(self.found(self.manifest(lab={"state": 1, "sm": 1}, requires={"workshop": workshop}),
                                        kit=self.TABLE, online=True), [])
        self.write("main.py", 'from wuxiankit import Extension\next = Extension()\n\n\n'
                              '@ext.on("state:ui.window.MailFrame")\ndef mail(item):\n    pass\n\n\n'
                              '@ext.on("state:ui.auction")\ndef auction(item):\n    pass\n')
        found = self.found(self.manifest(requires={}))                    # a hear without lab: that warning too
        self.assertEqual([p["where"] for p in found], ["main.py:5: state:ui.window.MailFrame",
                                                       "wuxian-extension.json: requires.workshop"], found)
        self.assertIn("it hears state:ui.window.MailFrame (the lab module state, a preview)", found[1]["message"])
        self.write("main.py", "from wuxiankit import Extension\next = Extension()\n")
        self.assertEqual(self.found(self.manifest(requires={})), [])      # no lab at all: nothing to say

    def test_calls_and_hears_of_a_module_that_is_not_declared(self):
        self.write("main.py", self.MAIN)
        found = self.found(self.manifest(), kit=self.TABLE, online=True)
        self.assertTrue(all(p["level"] == "warning" for p in found), found)
        self.assertEqual([p["where"] for p in found], ["main.py:11: lab.state.get", "main.py:13: lab.sm.list"], found)
        self.assertEqual(found[0]["message"], "lab.state.get is a capability of the lab module state (a preview), "
                                              "which the manifest does not declare")
        self.assertIn('add "lab": {"state": 1} to wuxian-extension.json', found[0]["hint"])
        self.assertIn("only the player switches a lab module on, in the game", found[0]["hint"])
        self.assertIn("the lab module sm", found[1]["message"])           # state: said once, at its first call

    def test_declared_says_nothing(self):
        self.write("main.py", self.MAIN)
        self.assertEqual(self.found(self.manifest(lab={"state": 1, "sm": 1}), kit=self.TABLE, online=True), [])
        found = self.found(self.manifest(lab={"state": 1}), kit=self.TABLE, online=True)
        self.assertEqual([p["where"] for p in found], ["main.py:13: lab.sm.list"], found)

    def test_a_hear_alone(self):
        self.write("main.py", 'from wuxiankit import Extension\next = Extension()\n\n\n'
                              '@ext.on("state:ui.auction")\ndef changed(item):\n    pass\n\n\n'
                              '@ext.on("state:machine.*")\ndef also(item):\n    pass\n')
        found = self.found(self.manifest())
        self.assertEqual([p["where"] for p in found], ["main.py:5: state:ui.auction"], found)
        self.assertEqual(found[0]["message"], "state:ui.auction hears the state tree, which is the lab module state "
                                              "(a preview), which the manifest does not declare")
        described = dict(capabilities=[], hears=[dict(entry="state:ui.bags")])
        self.write("main.py", "from wuxiankit import Extension\next = Extension()\n")
        found = self.found(self.manifest(start="workshop"), described)
        self.assertEqual([p["where"] for p in found], ["initialize: hears: state:ui.bags"], found)
        self.assertEqual(self.found(self.manifest(start="workshop", lab={"state": 1}), described), [])

    def test_a_path_with_capitals_and_one_the_tree_cannot_have(self):
        self.write("main.py", 'from wuxiankit import Extension\next = Extension()\n\n\n'
                              '@ext.on("state:ui.window.MailFrame.open", "state:ui.window.AuctionHouseFrame.*")\n'
                              'def frames(item):\n    pass\n\n\n'
                              '@ext.on("state:ui.window.Mail-Frame")\ndef never(item):\n    pass\n')
        found = self.found(self.manifest(lab={"state": 1}))
        self.assertEqual([p["where"] for p in found], ["main.py:10: state:ui.window.Mail-Frame"], found)
        self.assertIn("'state:ui.window.Mail-Frame' is no path of the state tree", found[0]["message"])
        self.assertIn("state:ui.window.MailFrame", found[0]["hint"])
        found = self.found(self.manifest())                               # not declared: said of the first, once
        self.assertEqual([p["where"] for p in found], ["main.py:5: state:ui.window.MailFrame.open",
                                                       "main.py:10: state:ui.window.Mail-Frame"], found)
        self.assertIn("which the manifest does not declare", found[0]["message"])

    def test_a_hear_of_the_manifests_apps(self):
        apps = [{"app": "watch", "title": "观察", "prompt": "watch", "hear": ["game:combat", "state:ui.auction"],
                 "reactions": [{"hear": "state:machine.fish", "call": "mini.go"}]}]
        self.write("main.py", "from wuxiankit import Extension\next = Extension()\n")
        found = self.found(self.manifest(apps=apps))
        self.assertEqual([p["where"] for p in found], ["wuxian-extension.json: apps[0].hear: state:ui.auction"], found)
        self.assertEqual(self.found(self.manifest(apps=apps, lab={"state": 2})), [])

    def test_an_extension_on_this_computer_of_that_name_is_not_the_lab(self):
        self.write("main.py", 'from wuxiankit import Extension\next = Extension()\n\n\n'
                              '@ext.on("state:said")\ndef heard(item):\n    pass\n\n\n'
                              'def f():\n    return ext.call("lab.pool.list", {})\n')
        entries = [dict(id="state", described=dict(capabilities=[], sources=[dict(name="said")])),
                   dict(id="lab", described=dict(capabilities=[dict(id="lab.pool.list", kind="see", args={})]))]
        self.assertEqual(self.found(self.manifest(), entries=entries, kit=self.TABLE, online=True), [])
        found = self.found(self.manifest(), kit=self.TABLE, online=True)      # without them: the lab's
        self.assertEqual(len(found), 3, found)
        self.assertEqual(found[0]["where"], "main.py:11: lab.pool.list")
        self.assertIn("no capability lab.pool.list in the game's WuxianKit (online now): the lab module pool is off, "
                      "or has no capability list", found[1]["message"])
        self.assertEqual(found[2]["where"], "main.py:5: state:said")

    def test_the_arguments_are_checked_whichever_extension_lists_the_capability(self):
        self.write("main.py", 'from wuxiankit import Extension\next = Extension()\n'
                              'ext.call("lab.state.get", {"path": 5})\next.call("lab.state.get")\n')
        for table in (self.TABLE,
                      *(dict(revision="r", extensions=[dict(id=eid, state="on", capabilities=[
                          dict(id="lab.state.get", kind="see", args={"path": "string"})])])
                        for eid in ("kit", "lab.state", "state"))):
            found = self.found(self.manifest(lab={"state": 1}), kit=table, online=True)
            self.assertEqual([p["message"] for p in found],
                             ["lab.state.get: path is a string, not a number: the call is refused (bad_args)",
                              "lab.state.get: path is missing (string): the call is refused (bad_args)"], table)

    def test_a_module_that_is_off_has_no_capabilities(self):
        self.write("main.py", 'from wuxiankit import Extension\next = Extension()\next.call("lab.sm.list")\n')
        m = self.manifest(lab={"sm": 1})
        table = kit(("kit", {"lab.list": ("see", {})}))
        found = self.found(m, kit=table, online=True)                    # the game's modules are not known
        self.assertEqual([p["where"] for p in found], ["main.py:3: lab.sm.list"], found)
        self.assertIn("the lab module sm is off, or has no capability list: the call is refused (no_capability)",
                      found[0]["message"])
        self.assertIn("only the player switches a lab module on", found[0]["hint"])
        found = self.found(m, kit=table, online=True, lab=LAB_GAME)      # known: off, and the declaration says so too
        self.assertEqual([p["where"] for p in found], ["wuxian-extension.json: lab.sm", "main.py:3: lab.sm.list"], found)
        self.assertEqual(found[0]["message"], "mini needs the lab module sm 1, which is off: only the player switches "
                                              "a lab module on, in the game (/wk, the page 实验室) (the game's "
                                              "WuxianKit as it was last read)")
        self.assertIn("the lab module sm is off: the call", found[1]["message"])
        on = [dict(LAB_GAME[0]), dict(LAB_GAME[1], on=True)]
        found = self.found(m, kit=table, online=True, lab=on)
        self.assertIn("the lab module sm is on and has no capability list", found[0]["message"])
        found = self.found(m, kit=table, online=True, lab=[])
        self.assertEqual([p["where"] for p in found], ["wuxian-extension.json: lab.sm", "main.py:3: lab.sm.list"], found)
        self.assertIn("which the game's WuxianKit does not have", found[0]["message"])
        self.assertIn("the game's WuxianKit has no lab module sm", found[1]["message"])
        offline = self.found(m, kit=None, online=False)                  # not said missing: said not checked
        self.assertEqual([p["where"] for p in offline], ["calls"], offline)
        self.assertIn("not checked: the game is not online, so lab.sm.list", offline[0]["message"])

    def test_a_declared_module_older_than_needed(self):
        self.write("main.py", "from wuxiankit import Extension\next = Extension()\n")
        found = self.found(self.manifest(lab={"state": 2, "sm": 1}), lab=[dict(LAB_GAME[0]), dict(LAB_GAME[1], on=True)])
        self.assertEqual([(p["where"], p["message"]) for p in found],
                         [("wuxian-extension.json: lab.state", "mini needs the lab module state 2; the game's "
                                                               "WuxianKit has version 1 of it (the game's WuxianKit as "
                                                               "it was last read)")])
        self.assertEqual(self.found(self.manifest(lab={"state": 2, "sm": 1}), lab=None), [])

    def addon(self, lua, toc="", name="WuxianMini"):
        self.write(f"addons/{name}/Core.lua", lua)
        self.write(f"addons/{name}/{name}.toc", LAB_TOC.format(name=name, eid="mini_game", more=toc))

    def test_the_addons_lua_against_its_toc(self):
        lua = ('local Kit = WuxianKit\nlocal ext = Kit:Extension("mini_game", {})\n'
               '-- WuxianKit:Lab("plan") in a comment is no call\n'
               'local S = WuxianKit:Lab("state")\nlocal again = Kit:Lab("state")\n'
               'local SM = ns.Kit:Lab( "sm" )\nlocal other = Kit:Lab(name)\nif not S then return end\n')
        self.addon(lua)
        self.write("main.py", "from wuxiankit import Extension\next = Extension()\n")
        found = self.found(self.manifest(addons=["WuxianMini"]))
        self.assertEqual([p["where"] for p in found], ['addons/WuxianMini/Core.lua:4: Lab("state")',
                                                       'addons/WuxianMini/Core.lua:6: Lab("sm")'], found)
        self.assertEqual(found[0]["message"], "WuxianMini uses the lab module state (a preview), which its .toc does "
                                              "not declare")
        self.assertIn("write ## X-Wuxian-Lab: state 1 in WuxianMini's .toc", found[0]["hint"])
        self.assertIn("WuxianKit:Lab answers nil", found[0]["hint"])
        self.addon(lua, "## X-Wuxian-Lab: state 1\n")
        found = self.found(self.manifest(addons=["WuxianMini"]))
        self.assertEqual([p["where"] for p in found], ['addons/WuxianMini/Core.lua:6: Lab("sm")'], found)
        self.assertIn("which its .toc does not declare (it declares state 1)", found[0]["message"])
        self.assertIn("write ## X-Wuxian-Lab: state 1, sm 1 in", found[0]["hint"])
        self.addon(lua, "## X-Wuxian-Lab: sm 1, state 1\n")
        self.assertEqual(self.found(self.manifest(addons=["WuxianMini"])), [])
        self.assertEqual(self.found(self.manifest(addons=["WuxianMini"], lab={"state": 1})), [])

    def test_the_manifest_does_not_stand_in_for_the_toc(self):
        """WuxianKit reads the addon's .toc: the manifest's lab is the program's"""
        self.addon('local S = WuxianKit:Lab("state")\n')
        self.write("main.py", "from wuxiankit import Extension\next = Extension()\n")
        found = self.found(self.manifest(addons=["WuxianMini"], lab={"state": 1}))
        self.assertEqual([p["where"] for p in found], ['addons/WuxianMini/Core.lua:1: Lab("state")'], found)

    def test_one_in_the_game_only(self):
        self.addon('local ext = WuxianKit:Extension("mini", {})\nlocal S = WuxianKit:Lab("state")\n'
                   'local M = WuxianKit:Lab("sm")\n', "## X-Wuxian-Lab: sm 1\n")
        self.write(M.MANIFEST, json.dumps(dict(id="mini", title="mini", addons=["WuxianMini"])))
        self.write("addons/WuxianMini/AGENT.md", "# mini\n")
        self.write("addons/WuxianMini/WuxianMini.toc", LAB_TOC.format(name="WuxianMini", eid="mini",
                                                                       more="## X-Wuxian-Lab: sm 1\n"))
        m, problems = M.check_manifest(self.folder)
        self.assertEqual((m["where"], problems), ("game", []))
        found = CT.problems(m, lab=LAB_GAME)
        self.assertEqual([p["where"] for p in found], ['addons/WuxianMini/Core.lua:2: Lab("state")',
                                                       "addons/WuxianMini: X-Wuxian-Lab sm"], found)
        self.assertIn("mini needs the lab module sm 1, which is off", found[1]["message"])
        self.assertEqual(len(CT.problems(m)), 1)                          # the game's modules not known: only the Lua

    def test_it_still_stops_in_time(self):
        self.addon("\n".join(f'local m{i} = WuxianKit:Lab("m{i}")' for i in range(20000)) + "\n")
        self.write("main.py", self.MAIN)
        m = self.manifest(addons=["WuxianMini"])
        found = CT.problems(m, seconds=1e-9, lab=LAB_GAME)
        self.assertEqual(found[-1]["where"], "calls")
        self.assertTrue(found[-1]["message"].startswith("not finished: the checks of the calls took more than"), found)
        started = time.monotonic()
        found = CT.problems(m, lab=LAB_GAME)
        self.assertLess(time.monotonic() - started, CT.CHECK_SECONDS + 2)
        self.assertEqual(len([p for p in found if ": Lab(" in p["where"]]), 20000)


if __name__ == "__main__":
    unittest.main()
