"""debug.log (paths.logs_dir): the addon's debug output and the companion's notes for the agent, one entry per message.

The file stays open between entries (they come from the asyncio loop and the screen-reading thread: a lock keeps them
whole) and each entry is written through at once, so a reader sees it as soon as it is logged. Past MAX_BYTES the file
becomes debug.log.1 (debug.log.1 becomes .2, and so on; KEEP older files, the oldest goes) and a new debug.log begins:
a reader that follows the file should open debug.log again when it shrinks, and read debug.log.1 first for the older
entries. close() lets the file go; an entry written after it opens the file for that entry only.

Secrets stay out of it (redact): what the game answers a call, an event's line, an extension's note may carry a token
(12-05: a local extension's `info` answered its upload token, written here 64 times); the values of JSON fields named
token, secret, password, *_token, *_key and the like are written as REDACTED, here and in the daemon's log ring.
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
# "name": "value" in JSON, also as it sits in a quoted value of a RUN result (every quote escaped: \"name\": \"value\")
_FIELD = re.compile(r'(?P<q>\\*")(?P<name>[A-Za-z0-9_.-]{1,64})(?P=q)(?P<sep>\s*:\s*)(?P=q)(?P<value>[^"]*?)(?P=q)')
# the same with no closing quote before the line ends: a text cut short in the value (a line cut at its length)
_OPEN = re.compile(r'(?P<q>\\*")(?P<name>[A-Za-z0-9_.-]{1,64})(?P=q)(?P<sep>\s*:\s*)(?P=q)(?P<value>[^"\n]+)$', re.M)
_QUERY = re.compile(r"(?i)(?P<head>[?&;\s](?:access_token|token|api_?key|secret|password)=)(?P<value>[^\s&\"';]+)")


def rotated(path, n=1):
    """the nth older file of a debug.log: debug.log.1 (n 1) .. debug.log.<KEEP>"""
    return path.with_name(f"{path.name}.{n}")


def secret_name(name, value=""):
    """whether a field of this name (with this value) holds a secret"""
    low = name.lower().replace("-", "_")
    if low in SECRET_NAMES or low.endswith(SECRET_ENDS) or SECRET_CAMEL.search(name):
        return True
    return low == "key" and len(value) >= KEY_LONG


def _field(m):
    if not m["value"] or not secret_name(m["name"], m["value"]):
        return m[0]
    q = m["q"]
    return f"{q}{m['name']}{q}{m['sep']}{q}{REDACTED}{q}"


def _open_field(m):
    if not secret_name(m["name"], "x" * KEY_LONG) or REDACTED.startswith(m["value"].rstrip("…")):
        return m[0]                     # (cut short, a bare key's length is not known; one already redacted, then cut)
    q = m["q"]
    return f"{q}{m['name']}{q}{m['sep']}{q}{REDACTED}"


def redact(text):
    """text with the values of secret fields replaced by REDACTED (JSON fields, plain or as escaped in a RUN result's
    value, also one cut short with no closing quote before the line ends, and token=... in a URL's query). A text that
    is shortened is redacted first: a cut can fall in a value, and part of a secret is still one"""
    if not isinstance(text, str) or not _HINT.search(text):
        return text
    text = _OPEN.sub(_open_field, _FIELD.sub(_field, text))
    return _QUERY.sub(lambda m: m["head"] + REDACTED, text)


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
