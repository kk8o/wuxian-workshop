"""debug.log (paths.logs_dir): the addon's debug output and the companion's notes for the agent, one entry per message.

The file stays open between entries (they come from the asyncio loop and the screen-reading thread: a lock keeps them
whole) and each entry is written through at once, so a reader sees it as soon as it is logged. Past MAX_BYTES the file
becomes debug.log.1 (debug.log.1 becomes .2, and so on; KEEP older files, the oldest goes) and a new debug.log begins:
a reader that follows the file should open debug.log again when it shrinks, and read debug.log.1 first for the older
entries. close() lets the file go; an entry written after it opens the file for that entry only.

Secrets stay out of it (redact): what the game answers a call, an event's line, an extension's note may carry a token
(12-05: a local extension's `info` answered its upload token, written here 64 times); the values of fields named token,
secret, password, *_token, *_key and the like are written as REDACTED, here and in the daemon's log ring: JSON fields,
Lua table fields (a table `run` answers: name = "value", ["name"] = "value"), a URL's query parameters.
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
# A quote, plain or with the backslashes that escape it where the text sits in a quoted value (a RUN result's: \"name\":
# \"value\"); never begun inside a run of backslashes (a regex that does goes back over the run from every place in it)
_Q = r'(?P<q>(?P<bs>\\+)?")'
# the value's closing quote: the same quote; escaped once more it is a quote in the value (\" in JSON, \\\" escaped)
_END = r'(?(bs)(?<!\\))(?P=q)'
_VALUE = r'(?P<value>(?:\\[\s\S]|[^"\\])*?)' + _END
# no closing quote before the line ends: a text cut short in the value (a line cut at its length)
_CUT = r'(?P<value>(?:(?!' + _END + r')(?:\\[^\n]|[^"\\\n]))*\\*)$'
_NAMES = (
    r'(?<!\\)' + _Q + r'(?P<name>[A-Za-z0-9_.-]{1,64})(?P=q)(?P<sep>\s*:\s*)(?P=q)',       # JSON "name": "value"
    r'(?<![\w"\\])(?P<name>[A-Za-z_][A-Za-z0-9_]{0,63})(?P<sep>\s*=\s*)' + _Q,           # Lua name = "value"
    r'\[' + _Q + r'(?P<name>[A-Za-z0-9_.-]{1,64})(?P=q)\](?P<sep>\s*=\s*)(?P=q)',          # Lua ["name"] = "value"
)
_FIELDS = tuple(re.compile(n + _VALUE) for n in _NAMES)
_OPENS = tuple(re.compile(n + _CUT, re.M) for n in _NAMES)
# name=value in a URL's query (or after a space), the name a secret as a field's is; a value ends before a "?" (one
# that is a URL with its own query: url=https://h/x?token=... is looked at again from the "?")
_QUERY = re.compile(r"(?<![^?&;\s])(?P<name>[A-Za-z0-9_.-]{1,64})=(?P<value>[^\s&\"';?]+)")


def rotated(path, n=1):
    """the nth older file of a debug.log: debug.log.1 (n 1) .. debug.log.<KEEP>"""
    return path.with_name(f"{path.name}.{n}")


def secret_name(name, value=""):
    """whether a field of this name (with this value) holds a secret"""
    low = name.lower().replace("-", "_")
    if low in SECRET_NAMES or low.endswith(SECRET_ENDS) or SECRET_CAMEL.search(name):
        return True
    return low == "key" and len(value) >= KEY_LONG


def _swap(m):
    """the match with its value replaced by REDACTED"""
    start, end = m.span("value")
    return m[0][:start - m.start()] + REDACTED + m[0][end - m.start():]


def _field(m):
    if not m["value"] or not secret_name(m["name"], m["value"]):
        return m[0]
    return _swap(m)


def _open_field(m):
    if not secret_name(m["name"], "x" * KEY_LONG) or REDACTED.startswith(m["value"].rstrip("…")):
        return m[0]                     # (cut short, a bare key's length is not known; one already redacted, then cut)
    return _swap(m)


def redact(text):
    """text with the values of secret fields replaced by REDACTED (JSON and Lua table fields, plain or as escaped in a
    RUN result's value, also one cut short with no closing quote before the line ends, and token=... in a URL's query).
    A text that is shortened is redacted first: a cut can fall in a value, and part of a secret is still one"""
    if not isinstance(text, str) or not _HINT.search(text):
        return text
    for field in _FIELDS:
        text = field.sub(_field, text)
    for field in _OPENS:
        text = field.sub(_open_field, text)
    return _QUERY.sub(lambda m: _swap(m) if secret_name(m["name"], m["value"]) else m[0], text)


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
