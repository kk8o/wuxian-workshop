"""debug.log (paths.logs_dir): the addon's debug output and the companion's notes for the agent, one entry per message.

The file stays open between entries (they come from the asyncio loop and the screen-reading thread: a lock keeps them
whole) and each entry is written through at once, so a reader sees it as soon as it is logged. Past MAX_BYTES the file
becomes debug.log.1 (debug.log.1 becomes .2, and so on; KEEP older files, the oldest goes) and a new debug.log begins:
a reader that follows the file should open debug.log again when it shrinks, and read debug.log.1 first for the older
entries. close() lets the file go; an entry written after it opens the file for that entry only.

Secrets stay out of it (redact): what the game answers a call, an event's line, an extension's note may carry a token
(12-05: a local extension's `info` answered its upload token, written here 64 times); the values of fields named token,
secret, password, *_token, *_key and the like are written as REDACTED, here and in the daemon's log ring: JSON fields,
Lua table fields (a table `run` answers: name = "value", ["name"] = "value"), a URL's query parameters, a header's
line, also escaped any number of times (a RUN result's \\"name\\": \\"value\\", a string of JSON in it) and cut short.
"""
import os
import re
import threading
import time

MAX_BYTES = 10 * 1024 * 1024      # debug.log's size before it is rotated to debug.log.1
KEEP = 3                          # older files kept: debug.log.1 .. debug.log.3
RETRY_ROTATE = 1024 * 1024        # bytes to write before trying again when the rename failed (another process has it)
REDACTED = "REDACTED"

# names whose values are secrets, as a field of JSON (lower case, - as _); a bare "key" only for a long value (a report's
# key, a key binding's key are words worth reading in a log; an API key is long)
SECRET_NAMES = {"token", "secret", "password", "passwd", "passphrase", "apikey", "api_key", "accesskey", "access_key",
                "secretkey", "secret_key", "privatekey", "private_key", "authorization", "cookie", "session_key"}
SECRET_ENDS = ("_token", "_secret", "_password", "_passwd", "_key")
SECRET_CAMEL = re.compile(r"[a-z0-9](?:Token|Secret|Password)$")
KEY_LONG = 20
_HINT = re.compile(r"token|secret|pass|key|auth|cookie", re.I)
# A field's name and what follows it up to its value, wherever it stands: "name": (JSON), name = and ["name"] = (Lua),
# name=value (a URL's query, an environment's line), name: value (a header), name := and "name" =>; the quotes and the
# bracket after the name escaped any number of times or not (a RUN result's \"name\":, a string of JSON in it:
# \\\"name\\\":). Only a secret name's value is read (_value); other fields are not skipped over, so whatever their
# values hold (a string of JSON, a backslash at their end, a line of Lua) is looked at as any text is. A name is never
# begun inside another (a run of name characters is tried once, from its start: linear time); one right after an escape
# \n, \t, \r (a line break in a JSON string) is also taken without that letter (_names)
_NAME = re.compile(r'(?<![A-Za-z0-9_-])(?P<name>[A-Za-z0-9_-]+)(?P<close>(?:\\*["\']|\])*)(?P<ws>[ \t]*)'
                   r'(?P<sep>:=|=>|:|=(?!=))(?P<ws2>[ \t]*)')
# a quoted value's opening quote with the backslashes that escape it (as many as the text around it is escaped)
_OPEN = re.compile(r'(?P<bs>\\*)(?P<q>["\'])')
_STOP = {'"': re.compile(r'["\n]'), "'": re.compile(r"['\n]")}
_LONG = re.compile(r'\[(=*)\[')                     # Lua's long string: [[value]], [==[value]==]
# a value with no quote: name=value (no space: a URL's query, a value that is a URL with its own query ends at its "?";
# url=https://h/x?token=... is looked at again from there), "name": 123 (JSON's number, null), name: value (a header's,
# to the line's end)
_BARE_EQ = re.compile(r'[^\s&"\';?\\]+')
_BARE_JSON = re.compile(r'[^\s,}\]"\'\\]+')
_BARE_LINE = re.compile(r'[^\r\n"\'\\]*[^\s"\'\\]')


def rotated(path, n=1):
    """the nth older file of a debug.log: debug.log.1 (n 1) .. debug.log.<KEEP>"""
    return path.with_name(f"{path.name}.{n}")


def secret_name(name, value=""):
    """whether a field of this name (with this value) holds a secret"""
    low = name.lower().replace("-", "_")
    if low in SECRET_NAMES or low.endswith(SECRET_ENDS) or SECRET_CAMEL.search(name):
        return True
    return low == "key" and len(value) >= KEY_LONG


def _ones(n):
    """the number of 1 bits at the low end of n: how many times a quote after a run of n backslashes is escaped"""
    return (n ^ (n + 1)).bit_length() - 1


def _quoted(text, start, quote, level):
    r"""(end, cut) of a quoted value that begins at start, its quote escaped level times. A quote after k backslashes is
    escaped _ones(k) times (k = 2^L - 1: escaped L times; a backslash in the value before it adds 2^(L+1)): the value
    ends at the first that is escaped no more than its opening quote (as many times: its closing quote, which is
    preceded by 2^L - 1 of the run; fewer: the string around it ends), never at one of the value's own. No such quote
    before a line break that is not escaped (Lua's %q writes \ and a line break), or before the text ends: cut short,
    the value runs to there"""
    pos = start
    while True:
        s = _STOP[quote].search(text, pos)
        if s is None:
            return len(text), True
        i = s.start()
        j = i - 1 if text[i] == "\n" and i > start and text[i - 1] == "\r" else i
        k = 0
        while j - k > start and text[j - k - 1] == "\\":
            k += 1
        if text[i] == "\n":
            if not k:
                return j, True
        elif _ones(k) <= level:
            return i - (2 ** _ones(k) - 1), False
        pos = i + 1


def _value(text, m):
    """(start, end, cut) of the value after a name's match, None when there is none to read (a Lua expression, a table,
    a method's call: token:Get())"""
    at = m.end()
    o = _OPEN.match(text, at)
    if o:
        return (o.end(),) + _quoted(text, o.end(), o["q"], _ones(len(o["bs"])))
    o = _LONG.match(text, at)
    if o:
        end = text.find("]" + o[1] + "]", o.end())
        return (o.end(), len(text), True) if end < 0 else (o.end(), end, False)
    sep, close = m["sep"], m["close"]
    if sep == "=" and not (close or m["ws"] or m["ws2"]):
        bare = _BARE_EQ
    elif sep == ":" and close:
        bare = _BARE_JSON
    elif sep == ":" and m["ws2"]:
        bare = _BARE_LINE
    else:
        return None
    b = bare.match(text, at)
    return (at, b.end(), b[0].endswith("…")) if b else None          # (… a text cut there)


def _names(text, m):
    """the names a match may stand for: its own; after a backslash and n, t or r (a line break or tab escaped in a
    string) also the rest"""
    name = m["name"]
    if len(name) > 1 and name[0] in "ntr" and m.start() and text[m.start() - 1] == "\\":
        return name, name[1:]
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
        span = _value(text, m)
        if span is None:
            continue
        start, end, cut = span
        value = text[start:end]
        if not value:
            continue
        if cut:                                       # a bare key's length is not known; one already redacted, then cut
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
