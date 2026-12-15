"""debug.log (paths.logs_dir): the addon's debug output and the companion's notes for the agent, one entry per message.

The file stays open between entries (they come from the asyncio loop and the screen-reading thread: a lock keeps them
whole) and each entry is written through at once, so a reader sees it as soon as it is logged. Past MAX_BYTES the file
becomes debug.log.1 (debug.log.1 becomes .2, and so on; KEEP older files, the oldest goes) and a new debug.log begins:
a reader that follows the file should open debug.log again when it shrinks, and read debug.log.1 first for the older
entries. close() lets the file go; an entry written after it opens the file for that entry only.

Secrets stay out of it (redact): what the game answers a call, an event's line, an extension's note may carry a token
(12-05: a local extension's `info` answered its upload token, written here 64 times); the values of fields named token,
secret, password, *_token, *_key and the like are written as REDACTED, here and in the daemon's log ring: JSON fields,
Lua table fields (a table `run` answers: name = "value", ["name"] = "value"), a URL's query parameters (also
URL-encoded), a header's line, also escaped any number of times (a RUN result's \\"name\\": \\"value\\", a string of
JSON in it) and cut short; a value that is a table or an array goes whole; a name in a colour code (|cff..token|r) counts.
"""
import os
import re
import threading
import time

MAX_BYTES = 10 * 1024 * 1024      # debug.log's size before it is rotated to debug.log.1
KEEP = 3                          # older files kept: debug.log.1 .. debug.log.3
RETRY_ROTATE = 1024 * 1024        # bytes to write before trying again when the rename failed (another process has it)
REDACTED = "REDACTED"

# names whose values are secrets, as a field of JSON (lower case, - as _; also written together: sessionkey); a bare
# "key" and a camel *Key (hotKey, sortKey) only for a long value (a report's key, a key binding's key are words worth
# reading in a log; an API key is long)
SECRET_NAMES = {"token", "secret", "password", "passwd", "passphrase", "apikey", "api_key", "accesskey", "access_key",
                "secretkey", "secret_key", "privatekey", "private_key", "authorization", "cookie", "set_cookie",
                "session_key", "app_key", "client_key", "secret_access_key"}
_TOGETHER = {n.replace("_", "") for n in SECRET_NAMES}
SECRET_ENDS = ("_token", "_secret", "_password", "_passwd", "_key", "token", "secret", "password", "passwd")
SECRET_CAMEL = re.compile(r"[a-z0-9](?:Token|Secret|Password)$")
KEY_CAMEL = re.compile(r"[a-z0-9]Key$")
KEY_LONG = 20
_HINT = re.compile(r"token|secret|pass|key|auth|cookie", re.I)
# A field's name and what follows it up to its value, wherever it stands: "name": (JSON), name = and ["name"] = (Lua),
# name=value (a URL's query, an environment's line), name: value (a header), name := and "name" =>; the quotes and the
# bracket after the name escaped any number of times or not (a RUN result's \"name\":, a string of JSON in it:
# \\\"name\\\":). Only a secret name's value is read (_value); other fields are not skipped over, so whatever their
# values hold (a string of JSON, a backslash at their end, a line of Lua) is looked at as any text is. A name is never
# begun inside another (a run of name characters is tried once, from its start: linear time); one right after an escape
# (\n, \t, \r: a line break in a JSON string; Lua's \013, \124c...), a WoW colour code (|cffffd100token, |rtoken) or a
# URL's %XX (%22token%22%3A, ?x%3Dtoken%3D) is also taken without it (_names); the colour's end |r may stand after the
# name or the separator, URL-encoded quotes and separators count as such
_NAME = re.compile(r'(?<![A-Za-z0-9_-])(?P<name>[A-Za-z0-9_-]+)(?P<close>(?:\\*["\']|\]|\|r|\\124r|%22)*)(?P<ws>[ \t]*)'
                   r'(?P<sep>:=|=>|:|=(?!=)|%3[AaDd])(?P<cr>(?:\|r|\\124r)?)(?P<ws2>[ \t]*)')
_PREFIX = {"\\": re.compile(r"124c[0-9A-Fa-f]{8}|124r|\d{1,3}|[ntr]"), "|": re.compile(r"c[0-9A-Fa-f]{8}|r"),
           "%": re.compile(r"[0-9A-Fa-f]{2}")}
# a quoted value's opening quote with the backslashes that escape it (as many as the text around it is escaped), after
# a string's prefix (Python's b'...')
_OPEN = re.compile(r'[bBrRuU]{0,2}(?P<bs>\\*)(?P<q>["\'])')
_STOP = {'"': re.compile(r'["\n]'), "'": re.compile(r"['\n]")}
# what may follow a value's closing quote; anything else (a letter, a digit) says the quote was no value's opening one
# but the closing one of the string the name stands in (a value that ends "...?access_token=", "token:"), and what
# follows it the next field's value: the name is no field
_AFTER = frozenset(" \t\r\n,;:)}]>&|.\\…/\"'")
_LONG = re.compile(r'\[(=*)\[')                     # Lua's long string: [[value]], [==[value]==]
_STRUCT = re.compile(r'[{}\[\]"\']')
# a value with no quote: name=value (no space: a URL's query, a value that is a URL with its own query ends at its "?";
# url=https://h/x?token=... is looked at again from there), "name": 123 (JSON's number, null), name: value (a header's,
# to the line's end), name:value (no space: also to the line's end, but not a method's call token:Get())
_BARE_EQ = re.compile(r'[^\s&"\';?\\]+')
_BARE_PCT = re.compile(r'(?:[^\s&"\';?\\%]|%(?!2[026Cc]|3[Ff]))+')
_BARE_JSON = re.compile(r'[^\s,}\]"\'\\{\[][^\s,}\]"\'\\]*')
_BARE_LINE = re.compile(r'[^\r\n"\'\\]*[^\s"\'\\]')
_CALL = re.compile(r'[A-Za-z_][A-Za-z0-9_]*\(')


def rotated(path, n=1):
    """the nth older file of a debug.log: debug.log.1 (n 1) .. debug.log.<KEEP>"""
    return path.with_name(f"{path.name}.{n}")


def secret_name(name, value=""):
    """whether a field of this name (with this value) holds a secret"""
    low = name.lower().replace("-", "_")
    if (low in SECRET_NAMES or low.replace("_", "") in _TOGETHER or low.endswith(SECRET_ENDS)
            or SECRET_CAMEL.search(name)):
        return True
    return (low == "key" or bool(KEY_CAMEL.search(name))) and len(value) >= KEY_LONG


def _ones(n):
    """the number of 1 bits at the low end of n: how many times a quote after a run of n backslashes is escaped"""
    return (n ^ (n + 1)).bit_length() - 1


def _quoted(text, start, quote, level):
    r"""(end, cut, after) of a quoted value that begins at start, its quote escaped level times. A quote after k
    backslashes is escaped _ones(k) times (k = 2^L - 1: escaped L times; a backslash in the value before it adds
    2^(L+1)): the value ends at the first that is escaped no more than its opening quote (as many times: its closing
    quote, which is preceded by 2^L - 1 of the run, after: the place after that quote; fewer: the string around it
    ends, after None), never at one of the value's own. No such quote before a line break that is not escaped (Lua's %q
    writes \ and a line break), or before the text ends: cut short, the value runs to there (after None)"""
    pos = start
    while True:
        s = _STOP[quote].search(text, pos)
        if s is None:
            return len(text), True, None
        i = s.start()
        j = i - 1 if text[i] == "\n" and i > start and text[i - 1] == "\r" else i
        k = 0
        while j - k > start and text[j - k - 1] == "\\":
            k += 1
        if text[i] == "\n":
            if not k:
                return j, True, None
        elif _ones(k) <= level:
            return i - (2 ** _ones(k) - 1), False, i + 1 if _ones(k) == level else None
        pos = i + 1


def _struct(text, at):
    """(end, cut) of a table or array that begins at at ({ or [): to the bracket that closes it (those in quoted strings
    not counted); none: cut, to where the string around it ends (a quote escaped fewer times than the first in it) or
    the text ends"""
    depth, pos, level = 0, at, None
    while True:
        s = _STRUCT.search(text, pos)
        if s is None:
            return len(text), True
        i = s.start()
        c = text[i]
        if c in "{[":
            depth += 1
            pos = i + 1
            continue
        if c in "}]":
            depth -= 1
            if not depth:
                return i + 1, False
            pos = i + 1
            continue
        k = 0
        while i - k > at and text[i - k - 1] == "\\":
            k += 1
        here = _ones(k)
        if level is None:
            level = here
        elif here < level:
            return i - (2 ** here - 1), True
        end, cut, after = _quoted(text, i + 1, c, here)
        if after is not None:
            pos = after
        elif not cut:
            return end, True                                  # the string around it ends
        elif end >= len(text):
            return len(text), True
        else:
            pos = end + 1                                     # (a quote with no end on its line: on from the next)


def _value(text, m, tables=False):
    """(start, end, cut, table) of the value after a name's match, None when there is none to read (a Lua expression, a
    method's call: token:Get(), an empty table; a quote that closes the string the name stands in: _AFTER). A table or
    array ({...}, [...], JSON's, Lua's, Python's) only when tables: the whole of it, brackets and all (table True)"""
    at = m.end()
    sep, close = m["sep"], m["close"]
    if text.startswith("%22", at):                                    # URL-encoded quotes
        end = text.find("%22", at + 3)
        return (at + 3, len(text), True, False) if end < 0 else (at + 3, end, False, False)
    o = _OPEN.match(text, at)
    if o:
        end, cut, after = _quoted(text, o.end(), o["q"], _ones(len(o["bs"])))
        if after is not None and after < len(text) and text[after] not in _AFTER:
            return None
        return o.end(), end, cut, False
    if text.startswith(("{", "["), at) and (sep == ":" or not _LONG.match(text, at)):
        if not tables:
            return None
        end, cut = _struct(text, at)
        if not text[at + 1:end if cut else end - 1].strip():
            return None                                               # {} [ ]: nothing in it
        return at, end, cut, True
    o = _LONG.match(text, at)
    if o:
        end = text.find("]" + o[1] + "]", o.end())
        return (o.end(), len(text), True, False) if end < 0 else (o.end(), end, False, False)
    if sep[0] == "%":
        bare = _BARE_PCT
    elif sep == "=" and not (close or m["ws"] or m["ws2"]):
        bare = _BARE_EQ
    elif sep == ":" and close:
        bare = _BARE_JSON
    elif sep == ":" and (m["ws2"] or not m["ws"] and not _CALL.match(text, at)):
        bare = _BARE_LINE
    else:
        return None
    b = bare.match(text, at)
    return (at, b.end(), b[0].endswith("…"), False) if b else None   # (… a text cut there)


def _names(text, m):
    """the names a match may stand for: its own; after what is no part of it (an escape: \\n, \\t, \\r, Lua's \\013,
    \\124c<colour>; a colour code |c<colour>, |r; a URL's %XX) also the rest"""
    name = m["name"]
    p = _PREFIX.get(text[m.start() - 1]) if m.start() else None
    x = p.match(name) if p else None
    if x and x.end() < len(name):
        return name, name[x.end():]
    return (name,)


def redact(text):
    """text with the values of secret fields replaced by REDACTED: JSON and Lua table fields, plain or escaped any
    number of times (a RUN result's value, a string of JSON in a field), also one cut short (no closing quote before the
    line or the text ends: a cut can fall in a value, and part of a secret is still one, so a text that is shortened
    is redacted first), token=... in a URL's query, a header's Authorization: ... A name and its separator are looked
    for everywhere, also inside other fields' values; then only the value after a secret one is read, by its form"""
    if not isinstance(text, str) or not _HINT.search(text):
        return text
    out, done, pos = [], 0, 0
    while True:
        m = _NAME.search(text, pos)
        if m is None:
            break
        pos = m.end()
        names = _names(text, m)
        if not any(secret_name(n, "x" * KEY_LONG) for n in names):
            continue                                  # (a bare key: its value's length decides)
        sure = any(secret_name(n) for n in names)     # (a key's table is no secret: not read)
        span = _value(text, m, sure)
        if span is None:
            continue
        start, end, cut, table = span
        value = text[start:end]
        if not value:
            continue
        if table:
            secret = True
        elif cut:                                     # a bare key's length is not known; one already redacted, then cut
            secret = not REDACTED.startswith(value.rstrip("…"))
        else:
            secret = any(secret_name(n, value) for n in names)
        if secret:
            out += [text[done:start], REDACTED]
            done = pos = end
    out.append(text[done:])
    return "".join(out)


class DebugLog:
    """on_debug for the companion and the journal's writer: write(kind, text) appends one entry, continuation lines
    indented; the text is UTF-8 with the platform's line ends, as a text file opened for appending writes it"""

    def __init__(self, path, max_bytes=MAX_BYTES):
        self.path, self.max_bytes = path, max_bytes
        self.lock = threading.Lock()
        self.fh, self.size, self.closed = None, 0, False
        self.rotate_at = max_bytes

    def __call__(self, kind, text):
        lines = redact(text).split("\n")
        entry = f"{time.strftime('%H:%M:%S')} {kind} {lines[0]}\n" + "".join(f"    {line}\n" for line in lines[1:])
        data = entry.replace("\n", os.linesep).encode("utf-8")      # a text that UTF-8 cannot take fails before writing
        with self.lock:
            if self.closed:
                with self.path.open("ab") as fh:
                    fh.write(data)
                return
            if self.fh is None:
                self.fh = open(self.path, "ab", buffering=0)          # unbuffered: every write reaches the file
                self.size = self.fh.seek(0, os.SEEK_END)
                self.rotate_at = max(self.max_bytes, 1)
            self.fh.write(data)
            self.size += len(data)
            if self.size >= self.rotate_at:
                self._rotate()

    def _rotate(self):
        self.fh.close()
        self.fh = None
        for n in range(KEEP - 1, 0, -1):       # .2 -> .3, .1 -> .2: the oldest goes
            try:
                if rotated(self.path, n).exists():
                    os.replace(rotated(self.path, n), rotated(self.path, n + 1))
            except OSError:
                pass
        try:
            os.replace(self.path, rotated(self.path))
        except OSError:                 # held open elsewhere (Windows): go on in this file, try again later
            self.fh = open(self.path, "ab", buffering=0)
            self.size = self.fh.seek(0, os.SEEK_END)
            self.rotate_at = self.size + RETRY_ROTATE

    def close(self):
        """let the file go (the daemon stops; a test removes the folder)"""
        with self.lock:
            self.closed = True
            if self.fh is not None:
                self.fh.close()
                self.fh = None


def debug_writer(path, max_bytes=MAX_BYTES):
    """on_debug for the companion: one entry per message, continuation lines indented (a DebugLog)"""
    return DebugLog(path, max_bytes)
