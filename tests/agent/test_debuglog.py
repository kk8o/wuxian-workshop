"""debug.log (agent/debuglog.py): the file stays open and every entry is written through, entries from several threads
stay whole, past its size the file becomes debug.log.1 (KEEP older files), a rename that fails does not lose entries,
close() lets the file go, and the values of secret fields are written as REDACTED."""
import json
import os
import re
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

from wuxianworkshop.agent import debuglog
from wuxianworkshop.agent.debuglog import REDACTED, DebugLog, debug_writer, redact, rotated

LINE = re.compile(r"^(\d\d:\d\d:\d\d \w+ .*|    .*)$")


def lines(path):
    return path.read_text(encoding="utf-8").splitlines() if path.exists() else []


class DebugLogFile(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = Path(self.tmp.name) / "debug.log"
        self.logs = []

    def tearDown(self):
        for log in self.logs:
            log.close()
        self.tmp.cleanup()

    def log(self, **kw):
        log = debug_writer(self.path, **kw)
        self.logs.append(log)
        return log

    def test_the_format_and_written_through(self):
        log = self.log()
        log("ERR", "boom\nline 2")
        self.assertRegex(self.path.read_text(encoding="utf-8"), r"^\d\d:\d\d:\d\d ERR boom\n    line 2\n$")
        log("INFO", "note")                                            # readable at once, the file still open
        self.assertEqual(lines(self.path)[-1][9:], "INFO note")
        self.assertEqual(self.path.read_bytes().count(os.linesep.encode()), 3)   # the platform's line ends, as before

    def test_text_utf8_cannot_take_writes_nothing(self):
        log = self.log()
        with self.assertRaises(ValueError):
            log("OUT", "half a pair \ud800")
        log("OUT", "你好")
        self.assertEqual([line[9:] for line in lines(self.path)], ["OUT 你好"])

    def test_rotates_to_keep_older_files(self):
        log = self.log(max_bytes=300)
        for i in range(40):
            log("OUT", f"entry {i:02d} " + "x" * 20)
        old = rotated(self.path)
        self.assertEqual(old.name, "debug.log.1")
        self.assertEqual(rotated(self.path, 3).name, "debug.log.3")
        self.assertEqual(debuglog.KEEP, 3)
        self.assertEqual(sorted(p.name for p in self.path.parent.iterdir()),
                         ["debug.log", "debug.log.1", "debug.log.2", "debug.log.3"])     # the oldest went
        self.assertLess(self.path.stat().st_size, 300)
        self.assertLessEqual(old.stat().st_size, 300 + 60)            # rotated after the entry that went past
        every = lines(rotated(self.path, 3)) + lines(rotated(self.path, 2)) + lines(old) + lines(self.path)
        self.assertTrue(all(LINE.match(line) for line in every))     # no entry cut in two
        self.assertEqual(every[-1][9:], "OUT entry 39 " + "x" * 20)  # the newest last, in order
        numbers = [int(line[19:21]) for line in every]
        self.assertEqual(numbers, list(range(numbers[0], 40)))
        self.assertGreater(numbers[0], 0)

    def test_a_file_already_past_the_size_rotates_on_the_first_entry(self):
        self.path.write_bytes(b"x" * 500)
        self.log(max_bytes=300)("INFO", "new")
        self.assertEqual(rotated(self.path).stat().st_size, 500 + len(f"00:00:00 INFO new{os.linesep}"))
        self.assertFalse(self.path.exists())                         # the next entry starts it
        self.logs[-1]("INFO", "next")
        self.assertEqual(len(lines(self.path)), 1)

    def test_a_rename_that_fails_loses_nothing(self):
        log = self.log(max_bytes=200)
        real = os.replace
        with mock.patch.object(debuglog, "RETRY_ROTATE", 100), \
                mock.patch.object(debuglog.os, "replace", side_effect=PermissionError("in use")) as replace:
            for i in range(20):
                log("OUT", f"entry {i:02d} " + "y" * 20)
        self.assertGreater(replace.call_count, 1)                     # tried again, not on every entry
        self.assertLess(replace.call_count, 20)
        self.assertEqual(len(lines(self.path)), 20)
        self.assertFalse(rotated(self.path).exists())
        with mock.patch.object(debuglog.os, "replace", side_effect=real):
            for i in range(20, 30):
                log("OUT", f"entry {i:02d} " + "y" * 20)
        self.assertTrue(rotated(self.path).exists())                 # once the rename works, it rotates
        numbers = [int(line[19:21]) for line in lines(rotated(self.path)) + lines(self.path)]
        self.assertEqual(numbers, list(range(numbers[0], 30)))

    def test_threads_keep_entries_whole(self):
        log = self.log(max_bytes=1 << 30)

        def write(n):
            for i in range(200):
                log("OUT", f"thread {n} entry {i}\nsecond line {n} {i}")
        threads = [threading.Thread(target=write, args=(n,)) for n in range(8)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        got = lines(self.path)
        self.assertEqual(len(got), 8 * 200 * 2)
        for first, second in zip(got[::2], got[1::2]):
            n, i = re.search(r"thread (\d) entry (\d+)$", first).groups()
            self.assertEqual(second, f"    second line {n} {i}")

    def test_close_lets_the_file_go(self):
        log = self.log()
        log("INFO", "one")
        log.close()
        moved = self.path.with_name("moved.log")
        os.replace(self.path, moved)                                  # Windows refuses this while a handle is open
        log("INFO", "after close")                                    # still written, the file opened for it alone
        os.replace(self.path, self.path.with_name("again.log"))
        self.assertEqual(lines(self.path.with_name("again.log"))[0][9:], "INFO after close")

    def test_secrets_are_not_written(self):
        log = self.log()
        log("RUN", '12 ok =call (90 B, 1.0 ms, 1 value): "{\\"token\\":\\"abcdef0123456789\\",\\"n\\":3}"')
        log("INFO", 'answer {"upload_token": "s3cr3t", "key": "progress", "Password": "hunter2"}')
        text = self.path.read_text(encoding="utf-8")
        for secret in ("abcdef0123456789", "s3cr3t", "hunter2"):
            self.assertNotIn(secret, text)
        self.assertIn('\\"n\\":3', text)
        self.assertIn('"key": "progress"', text)                     # a report's key is no secret

    def test_a_debuglog_is_what_debug_writer_gives(self):
        self.assertIsInstance(self.log(), DebugLog)
        self.assertEqual(self.logs[-1].max_bytes, debuglog.MAX_BYTES)
        self.assertEqual(debuglog.MAX_BYTES, 10 * 1024 * 1024)


class Redact(unittest.TestCase):
    def test_names(self):
        for name in ("token", "TOKEN", "secret", "password", "api_key", "apiKey", "upload_token", "accessToken",
                     "client-secret", "private_key", "Authorization"):
            self.assertEqual(redact(f'{{"{name}": "v1"}}'), f'{{"{name}": "{REDACTED}"}}', name)
        for name in ("tokens", "keyword", "monkey", "passes", "hotkey", "secretary"):
            self.assertEqual(redact(f'{{"{name}": "v1"}}'), f'{{"{name}": "v1"}}', name)

    def test_a_bare_key_only_when_long(self):
        self.assertEqual(redact('{"key":"F1"}'), '{"key":"F1"}')
        self.assertEqual(redact('{"key":"' + "k" * 32 + '"}'), '{"key":"' + REDACTED + '"}')

    def test_escaped_and_query(self):
        self.assertEqual(redact('"{\\"token\\":\\"t0k\\"}"'), '"{\\"token\\":\\"' + REDACTED + '\\"}"')
        self.assertEqual(redact("GET https://x.test/up?id=3&token=abc123 200"),
                         "GET https://x.test/up?id=3&token=" + REDACTED + " 200")
        self.assertEqual(redact("plain text, nothing here"), "plain text, nothing here")
        self.assertIsNone(redact(None))

    def test_a_value_cut_before_its_quote(self):
        """a text cut short (a log line at its length, a chunk of output) ends in a secret's value: no closing quote, still
        redacted; a bare key too, its length being unknown"""
        self.assertEqual(redact('{"x":"a","token":"SECRET-abc…'), '{"x":"a","token":"' + REDACTED)
        self.assertEqual(redact('out {"password": "hunter\nnext line'), 'out {"password": "' + REDACTED + '\nnext line')
        self.assertEqual(redact('"{\\"api_key\\":\\"abc123'), '"{\\"api_key\\":\\"' + REDACTED)
        self.assertEqual(redact('{"key":"abc'), '{"key":"' + REDACTED)
        for kept in ('{"note":"abc', '{"token":"', '{"tok', '{"x":"a","n":"b', '{"token":"REDA…', '{"token":…',
                     '"token":REDA…', "GET /up?token=REDAC…"):
            self.assertEqual(redact(kept), kept)


    def test_an_escaped_quote_in_a_value(self):
        """the value runs to its closing quote, past the quotes escaped in it (JSON \", and in a RUN result's value
        \\\" for those, \" for the closing one); a backslash at the end of a value does not hide its quote"""
        self.assertEqual(redact('{"token":"abc\\"SECRETTAIL","n":1}'), '{"token":"' + REDACTED + '","n":1}')
        self.assertEqual(redact('{"token":"abc\\\\","x":"y"}'), '{"token":"' + REDACTED + '","x":"y"}')
        self.assertEqual(redact('"{\\"token\\":\\"abc\\\\\\"TAIL\\",\\"x\\":\\"y\\"}"'),
                         '"{\\"token\\":\\"' + REDACTED + '\\",\\"x\\":\\"y\\"}"')
        self.assertEqual(redact('{"token":"abc\\"SEC'), '{"token":"' + REDACTED)              # cut short
        self.assertEqual(redact('{"note":"a\\"b","n":"c"}'), '{"note":"a\\"b","n":"c"}')

    def test_lua_tables(self):
        """a table as `run` answers it (Agent.lua's Dump: name = "value", ["name"] = "value"), plain and inside a RUN
        result's value (every quote escaped), also cut short"""
        self.assertEqual(redact('token = "SECRET6"'), 'token = "' + REDACTED + '"')
        self.assertEqual(redact('["api_key"] = "SECRET7",'), '["api_key"] = "' + REDACTED + '",')
        self.assertEqual(redact('{ uploadToken="S8", name = "Bob" }'), '{ uploadToken="' + REDACTED + '", name = "Bob" }')
        self.assertEqual(redact('cfg.password = "a\\"b"'), 'cfg.password = "' + REDACTED + '"')
        run = ('RUN ok ["{\n  name = \\"Bob\\",\n  token = \\"SECRET-1\\",\n  [\\"api_key\\"] = \\"SECRET-2\\",\n'
               '  [\\"x-api-key\\"] = \\"SECRET-3\\",\n  key = \\"F1\\"\n}"]')
        out = redact(run)
        self.assertNotIn("SECRET", out)
        self.assertIn('token = \\"' + REDACTED + '\\",', out)
        self.assertIn('[\\"api_key\\"] = \\"' + REDACTED + '\\",', out)
        self.assertIn('name = \\"Bob\\"', out)
        self.assertIn('key = \\"F1\\"', out)                                               # a key binding's key
        self.assertEqual(redact('RUN ok ["{\n  token = \\"SECRET-4'), 'RUN ok ["{\n  token = \\"' + REDACTED)
        for kept in ('key = "F1"', 'monkey = "x"', 'if token == "abc" then', 'tokens = "3"', 'token = 5'):
            self.assertEqual(redact(kept), kept)

    def test_query_names_as_fields(self):
        """a URL's query: the names that are secrets as a JSON field's are"""
        for name in ("token", "access_token", "refresh_token", "id_token", "client_secret", "api_key", "apikey",
                     "password", "x-api-key", "uploadToken"):
            self.assertEqual(redact(f"GET /up?{name}=SECRET1&x=1"), f"GET /up?{name}={REDACTED}&x=1", name)
            self.assertEqual(redact(f"GET /up?a=1&{name}=SECRET2"), f"GET /up?a=1&{name}={REDACTED}", name)
        self.assertEqual(redact("GET /up?key=" + "k" * 32), "GET /up?key=" + REDACTED)
        self.assertEqual(redact("url=https://h/x?access_token=SECRET4 next=/cb?state=1&id_token=S5"),
                         f"url=https://h/x?access_token={REDACTED} next=/cb?state=1&id_token={REDACTED}")
        for kept in ("GET /up?key=F1", "GET /up?keyword=abc&monkey=1", "GET /up?tokens=3"):
            self.assertEqual(redact(kept), kept)

    def test_what_stands_before_a_secret_field_does_not_matter(self):
        """a field before the secret one whose value ends with a backslash (a Windows folder: C:\\Games\\), holds escaped
        quotes, or is a whole string of JSON: the secret field after it is redacted all the same, in JSON and in Lua,
        plain and escaped once or twice (a RUN result, a string of JSON in one)"""
        before = {"dir": "C:\\Games\\", "note": 'say "hi"\\', "body": json.dumps({"a": "x\\"}), "n": 'q\\"'}
        cases = []
        for name, value in before.items():
            plain = json.dumps({name: value, "token": "SECRET-J"})
            cases += [plain, esc(plain), esc(esc(plain)), esc(esc(esc(plain)))]
            dump = "{\n  " + name + " = " + lua_q(value) + ",\n  token = " + lua_q("SECRET-L") + "\n}"
            cases += [dump, esc(dump), esc(esc(dump))]
        for text in cases:
            out = redact(text)
            self.assertNotIn("SECRET", out, text)
            self.assertIn(REDACTED, out, text)
        self.assertEqual(redact('"{\\"dir\\":\\"C:\\\\\\\\\\",\\"token\\":\\"S\\"}"'),
                         '"{\\"dir\\":\\"C:\\\\\\\\\\",\\"token\\":\\"' + REDACTED + '\\"}"')
        run = '"{\n  dir = \\"C:\\\\\\\\Games\\\\\\\\\\",\n  token = \\"SECRET-1\\"\n}"'
        self.assertEqual(redact(run), run.replace("SECRET-1", REDACTED))

    def test_a_secret_field_inside_another_fields_value(self):
        """a string of JSON or a line of Lua in a field that is no secret (a request's body, event data, a saved
        string): the fields in it are looked at too, at any depth of escaping, also pretty printed"""
        inner = json.dumps({"token": "SECRET-A", "user": "bob"})
        for text in (json.dumps({"body": inner}, separators=(",", ":")), esc(json.dumps({"body": inner})),
                     json.dumps({"text": json.dumps({"token": "SECRET-B"}, indent=1)}),
                     json.dumps({"outer": json.dumps({"mid": json.dumps({"api_key": "SECRET-C"})})}),
                     esc(json.dumps({"outer": json.dumps({"mid": json.dumps({"api_key": "SECRET-C"})})})),
                     'cfg = "' + inner.replace('"', '\\"') + '"', json.dumps({"msg": 'got { token = "SECRET-D" }'}),
                     json.dumps({"url": "https://h/x?a=1&access_token=SECRET-E"})):
            out = redact(text)
            self.assertNotIn("SECRET", out, text)
            if "bob" in text:
                self.assertIn("bob", out)
        self.assertEqual(redact(json.dumps({"body": inner}, separators=(",", ":"))),
                         '{"body":"{\\"token\\": \\"' + REDACTED + '\\", \\"user\\": \\"bob\\"}"}')

    def test_a_field_at_the_start_of_an_escaped_line(self):
        """event data goes to the log as JSON: a line break in a string is \\n, a tab \\t; the line after it begins with
        a field"""
        for text in ('loaded\ntoken = "SECRET1"', 'loaded\n  token = "SECRET2"', 'a\ttoken = "SECRET3"',
                     'loaded\n["api_key"] = "SECRET4"', 'GET\n?token=SECRET5', 'x\napi_key=SECRET6',
                     'loaded\r\ntoken = "SECRET7"', '{\n"token": "SECRET8"}', 'x\nrefresh_token=SECRET9'):
            data = json.dumps({"text": text}, ensure_ascii=False, separators=(",", ":"))
            for shown in (data, esc(data)):
                out = redact(shown)
                self.assertNotIn("SECRET", out, shown)
        self.assertEqual(redact('{"text":"loaded\\ntoken = \\"S1\\""}'),
                         '{"text":"loaded\\ntoken = \\"' + REDACTED + '\\""}')

    def test_other_forms(self):
        """a header's line, Lua's long string and single quotes, a JSON number, a name written as a command's option"""
        self.assertEqual(redact("Authorization: Bearer abc.def"), "Authorization: " + REDACTED)
        self.assertEqual(redact('{"Cookie": "a=1; b=2"}'), '{"Cookie": "' + REDACTED + '"}')
        self.assertEqual(redact("token = [[SECRET]] x"), "token = [[" + REDACTED + "]] x")
        self.assertEqual(redact("token = [==[SECRET]]"), "token = [==[" + REDACTED)
        self.assertEqual(redact("{'token': 'SECRET'}"), "{'token': '" + REDACTED + "'}")
        self.assertEqual(redact('{"pin_token": 123456, "n": 1}'), '{"pin_token": ' + REDACTED + ', "n": 1}')
        self.assertEqual(redact("run --token=SECRET next"), "run --token=" + REDACTED + " next")
        self.assertEqual(redact('{"token":"S1","api_key":"S2","x":"y","password":"S3"}'),
                         f'{{"token":"{REDACTED}","api_key":"{REDACTED}","x":"y","password":"{REDACTED}"}}')
        for kept in ('self.token:Hide()', 'token = nil', 'token = GetToken()', 'local t = { token = { } }',
                     '{"name":"Mine","path":"C:\\\\x\\\\","n":"y"}', 'title = "token holder"', 'max_tokens=4096',
                     'file = "Interface/AddOns/TokenFrame.lua"', 'Interface/AddOns/X/token.lua:12: oops'):
            self.assertEqual(redact(kept), kept)

    def test_a_cut_at_any_depth(self):
        """a text cut short in a secret value, escaped any number of times: the rest of it is redacted"""
        plain = json.dumps({"dir": "C:\\x\\", "token": "SECRET-CUT-LONG"})
        for text in (plain, esc(plain), esc(esc(plain))):
            for cut in range(text.index("SECRET") + 1, text.index("SECRET") + 12):
                out = redact(text[:cut] + "…")
                self.assertNotIn("SECRET"[:max(1, cut - text.index("SECRET"))] + "-", out)
                self.assertTrue(out.endswith(REDACTED), out)

    def test_long_runs_of_backslashes_take_no_time(self):
        """no regex goes back over a long run of backslashes from every place in it (it took seconds at 40,000)"""
        n = 40000
        texts = ["token " + "\\" * n + '"x', '{"token":"' + "\\" * n, '{"token":"' + "\\" * n + '"x',
                 'token = "' + "\\" * n, "[" + "\\" * n + '"token', "\\" * n + '"token":' + "\\" * n + '"v',
                 '"{\\"token\\":\\"' + "\\" * n + "x", "token = " * n, '"token":"' * n, 'token=\\"' * n,
                 "a-" * n + "token", "token" + " " * n + "=x", 'token = \\"' + '\\\\\\"' * n + "x",
                 ('token = "' + "x" * 50 + "\n") * (n // 10), "Authorization: " + " " * n, "token = [[" + "]" * n,
                 json.dumps({"body": json.dumps({"x": "\\" * n, "token": "s"})})]
        for text in texts:
            start = time.perf_counter()
            redact(text)
            self.assertLess(time.perf_counter() - start, 1.0, text[:20])


def esc(text):
    """text as a quoted string's value escapes it (a RUN result's value, a string of JSON): \\ and \" """
    return '"' + text.replace("\\", "\\\\").replace('"', '\\"') + '"'


def lua_q(text):
    """a string as Lua's %q writes it (Agent.lua's Dump)"""
    return '"' + text.replace("\\", "\\\\").replace('"', '\\"').replace("\n", "\\\n") + '"'

if __name__ == "__main__":
    unittest.main()
