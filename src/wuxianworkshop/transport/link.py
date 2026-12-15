"""The companion's side of the link (v0.9.6): handshake, heartbeats, cumulative acknowledgements, fragments and pings.

on_frame() takes every new frame read off the screen, tick() runs on the clock and writes mailbox packets. The screen
loop is wuxianworkshop/daemon/companion.py; tests drive this class directly. The addon's side is addon/WoWBridge/Link.lua.
What an agent can have the addon do over the link (commands, run / load / watch) is the AgentCommands mixin in
wuxianworkshop/agent/commands.py, which Companion inherits; the interface of Companion is the union of both.

Control frames (frame type 2) carry "KIND;key=value;...":
    HELLO;v=<addon version>;s=<session>;k=<mailbox slot it reads next>;m=<oldest unacknowledged message id>;p=<proc>
          ...;gv=<the client's version, GetBuildInfo>;i=<its ## Interface> (addon 0.9.3 on: on_client() keeps them)
          ...;f=<link features>;j=<the newest agent job it ran> (0.9.6 on)
    HB;n=<counter>;k=..;m=..;l=<the id up to which every message has gone up at least once (0.9.6 on)>;q=<waiting>
    PONG;id=<ping id>;k=..;f=..;v=<addon version> (v: 0.9.9 on; it names the addon of a session seen without its HELLO)
HELLO and HB may add bad=<slot>[,<slot>..]: slots the addon skipped because their packet kept failing its checks; the
texts, commands and code written into them go out again. A data message is one frame or several (the frame header's
part / parts); it counts as received when every part is in. Message ids run 1..65535 and wrap; a session remembers the
last RECEIVED_MAX of them. Everything below an addon's oldest message (m=) has left its queue, so the ack moves past it.
Records the companion writes besides WELCOME / HEARTBEAT / TEXT / COMMAND: PARTS "<id>:<hex bitmap>" for a message still
missing parts (bit i of byte i // 8 = part i received; no bits: none of it came), so that the addon shows only the
missing parts again; CODE (agent/commands.py code) and, to an addon with link features DATA (f=2, 0.9.7), CALL: a data
call (agent/commands.py data_call).
To an addon with link features ZIP (f=3, 0.9.9) the CODE and CALL jobs that are worth it go compressed (agent/commands.py
_packed); a job the addon could not unpack ("could not be unpacked" in its RUN result) turns that off for the session.
Frames: the WELCOME says mode=3 (0.9.9 on): the addon draws data frames (w3 x h, bw3 x bh: 56 x 16, 128 x 32),
heartbeats (32 x 12) and PONGs with their cells laid along ∞ (core/frame.py inf_order), its HELLO in mode 1; an older
addon ignores mode 3 and the mode-3 widths and stays in mode 1.
Display time: a LAZY addon is told show_lazy (0.15 s) for each part of a long message; the first time the companion has
to ask again for something that went up while the link had been up a while (STEADY), it tells that session show_safe
(0.2 s) in a new WELCOME, for good. A /reload starts the next session at show_lazy again.
Acknowledgements: an addon before 0.9.6 shows a message again 4 s after it went up unless acknowledged, so the ack goes
out within ack_every (1 s) of a message coming. An addon with link features LAZY (f=1, 0.9.6) takes rto, a longer
window and pack=1 from its WELCOME: the companion then acknowledges ack_lazy seconds after the first message it has not
acknowledged came (while messages flow, a packet every ack_lazy seconds instead of every second: a game process has 4,096
mailbox slots), and asks at once (PARTS) for the messages it knows went up but misses, which the addon then shows again
at once: a message that is not a RUN result or RELOAD report goes up after every lower id, and HB l= says up to where
everything went up. A link test (TYPE_TEST) is acknowledged within ack_every: its latency is what it measures.
The cumulative ack cannot pass a message that has not come, so a LAZY addon is also told of the messages in whole past
it (PARTS with every bit, _sacks) before it would show them again; and a message asked for ASK_MAX times with nothing
more of it coming is given up (_give_up): the link goes on without it rather than wait on it for good.
Messages from addon 0.8 on start with a type byte: TYPE_TEXT (what the user sent with /wb send), TYPE_DEBUG ("ERR
<error>\n<stack>" for a Lua error of any addon, "OUT <lines>" print() output, "WARN <warning>", "BLOCKED <event> <addon>
<function>", "DROPPED <n> ..."; a text the addon reported before comes again as "<text>\n(<n> more times)"), TYPE_RUN
("<job> ok ..." / "<job> error ..." for a code() job), TYPE_RELOAD ("asked: ..." / "later: ..." for the reload button),
TYPE_TEST (the link tests: "BURST DONE ...", "LONG n=<bytes> crc=<crc32 hex>\n<body>" of /wb long, which is checked
against its body, "S <i> crc=<crc32 hex> <body>" of /wb stream along with the order of i, "STREAM DONE ..."),
TYPE_EVENT (an addon's event, WoWBridge API.lua: {"a": addon, "t": topic, "d": data[, "x": dropped]} as JSON) and, from
0.9.6, TYPE_BATCH: several small messages of one kind in one, each as its type (1 byte), length (2) and text. Debug, RUN
and RELOAD texts go to on_debug(kind, text) without WoW's colour and link escapes, kind being the debug word, "RUN" or
"RELOAD"; an event goes to on_debug("EVENT", <its JSON as it came>). Addons before 0.8 send the same texts untyped, with
the kind as a text prefix ("ERR ...", "RUN ...").
From 0.9.9, when the WELCOME says z=1 (squeeze), a message that takes two frames or more may come as TYPE_ZIP: blocks of
the message as the addon had it, its type byte first, mostly squeezed (core/squeeze.py); _split unpacks it.
From 0.9.13 an addon with link features POUR (f=4) answers the data call "pour" (daemon/service.py, the rest of a long
answer) with TYPE_POUR messages, one per segment: "<key> <i>/<m>\n" and the segment's bytes as they are (TYPE_ZIP when
long, as any message). They go to on_pour(session, key, i, m, bytes) undecoded, and are acknowledged within POUR_ACK
seconds rather than ack_lazy: the addon queues the next segments only while packets come (Link.lua POUR_QUIET).
From 0.9.14 an addon with link features STANDBY (f=5) stands by: a frame on the screen only in a session, while things
pass. Neither the daemon nor its callers open or end one: the link does. Records for the game that wait while there is
no session go at once in a packet stamped "at <ms>" (open: this PC's clock in ms; the addon opens a session for one
less than 8 s old, and drops what came later), and frames must come within OPEN_WAIT s, else the callers hear so
(on_open_failed) and the records are dropped. Every packet that carries requests is stamped while the addon stands by
(one written as its session ends opens the next). The addon's own data rings the doorbell: its HELLO shows at the
frame's place (o=x,y in the HELLO: place, on_place), and the daemon, which peeks there now and then (daemon/companion.py),
takes a frame seen while standing by as a session. The addon ends a session after the WELCOME's idle= s without
anything passing (IDLE: what passes is done; 0: never, always; with idle=0 the WELCOME of 0.10.0 also says who keeps
the session when apps do: by=<title>,<title> (the first BY_MOST of them, each BY_BYTES at most, cleaned of what the
record's own syntax and the game's text markup use) and byn=<how many hold it>; the addon's panel says so, an older
addon reads past them) and past a "hold <s>" (hold: the daemon listens s seconds
more for prints and errors, which do not ring), or when the player ends it, or on "rest <ms>" (rest: the app's 收起): a BYE control
frame ("BYE;why=idle|hide|off|rest"), on_bye. A session whose frames stopped for SESSION_LOST s is taken as over too (a
covered window: the BYE was not seen). The companion also writes "here <ms> <app>" (present: at the start, and every
PRESENCE_EVERY seconds while there is no session) and "bye <ms>" (farewell: it quits), whether frames come or not
(_direct). The game window seen again (window_back: restored, its frame's place uncovered) opens a session always at once
rather than at ALWAYS_AGAIN, and otherwise says "here" (at most every BACK_EVERY s): any packet ends the addon's doorbell
backoff, so what waits there rings now. Openings the game did not answer in a row are counted (unanswered: the status
says so from UNANSWERED_WARN on). Whether the addon stands by (standby) comes from outside (the daemon reads the installed WoWBridge's
version); a HELLO with less than STANDBY says it does not (legacy, until the game process ends).
Quiet topics (12-05): to an addon that stands by the companion also says "quiet <list> <ms>" (the event topics, whole
or a prefix ending in "*", comma-separated, "-" for none, that need not ring the doorbell: they wait in the game for the
next session; quiet_now() gives them, daemon/quiet.py) in every "here" packet, in the first packet of each session and
in the next packet after the set changed. A set that narrowed (someone listens to a topic that was quiet) while no
session is on goes at once, in a packet with a "here": any packet ends the doorbell's backoff, so what the game kept
rings now. The addon forgets a set it did not hear again within half an hour (it comes every PRESENCE_EVERY s).
Slots (12-05, 0.10.3): a session that may end idle is acknowledged lazily too (ack_lazy, PARTS at once as ever), and once
when it has been quiet till ACK_BEFORE s before the addon's idle end (one ack a quiet spell; what comes after it, prints,
waits for ack_lazy): the addon ends a session only once all of its own is acknowledged. A BYE with an ack still owed gets
one packet with it, so that nothing goes up again in the next session. A session that began within REOPEN s of the last
one's idle end is told idle=LINGER in its WELCOME (any addon that stands by takes it): bursts a few seconds apart share a
session rather than pay for one each. Openings for a session always back off from UNANSWERED_WARN unanswered ones on
(ALWAYS_AGAIN doubling, up to ALWAYS_MAX). slot_rate is the last hour's (RATE_SPAN); the agent hears when the slots left
last SLOT_HOURS at that rate, as well as at SLOT_WARN.
The pool (12-06, 0.10.4): an addon with link features POOLED (f=7) says in its HELLO and PONG how many slots it reads in
this game process (n=, once it has read proc.ttf: 16,384, or 4,096 for a process that started under an older WoWBridge:
the client found only the files there at its start); the companion writes no further than that or its own MB.POOL, the
smaller (pool), and an addon that says no n= and no POOLED reads MB.LEGACY_POOL. Every WELCOME says pool=<MB.POOL>, the
most this program writes, so that the panel of an addon with POOLED counts the slots both sides use (also in a session
seen without its HELLO, whose features are not known yet); an older addon reads past it, and an addon that hears no
pool= (an older app) counts LEGACY_POOL.
"""
import os
import re
import time
import zlib
from collections import deque

from ..agent.commands import AgentCommands, CODE_CHUNK  # noqa: F401  (CODE_CHUNK stays importable from here)
from ..core import frame as F
from ..core import mailbox as MB
from ..core import squeeze

VERSION = "0.10.4"
LEGACY_HB = 5.0                 # heartbeat for addons before 0.7.0: they go offline after 15 s without a packet
SLOT_WARN = (400, 100)          # mailbox slots left: tell the agent (debug.log) and the log
WRAP = 65535                    # message ids run 1..WRAP, then start over at 1
RECEIVED_MAX = 32768            # message ids a session remembers (half the ring: no id can come back that soon)
TYPE_TEXT, TYPE_DEBUG, TYPE_RUN, TYPE_RELOAD, TYPE_TEST, TYPE_EVENT, TYPE_BATCH, TYPE_ZIP, TYPE_POUR = range(9)
TYPE_BYTES = {bytes([t]) for t in range(9)}
URGENT_TYPES = (TYPE_RUN, TYPE_RELOAD)   # the addon shows these before the others: a later id may come before them
LAZY = 1                        # the link features (f=) from which the acks go lazily and PARTS ask at once (0.9.6)
DATA = 2                        # ... from which the addon takes CALL records: data calls (0.9.7)
ZIP = 3                         # ... from which it inflates compressed CODE and CALL jobs, and shows a reload's reason
                                # (0.9.9)
POUR = 4                        # ... from which it pours the rest of a long answer (the data call "pour", TYPE_POUR)
                                # (0.9.13)
STANDBY = 5                     # ... from which it stands by: a session only while things pass (a stamped packet opens
                                # one, its data rings the doorbell, idle= ends it); "here", "bye", "rest"; BYE frames
                                # (0.9.14)
QUIET = 6                       # ... from which it takes "quiet" (topics that wait for the next session rather than
                                # ring): an older one notes the command in its debug window as unknown, and counts it
                                # as a request (the session's idle time starts over), so it is not told
POOLED = 7                      # ... from which it says the slots it reads (n= in HELLO and PONG, once it knows) and
                                # takes the app's (pool= in a WELCOME) (0.10.4)
POUR_ACK = 4.0                  # seconds within which a segment of a pour is acknowledged
OPEN_WAIT = 12.0                # seconds after a stamped packet within which frames must come, else the opening failed:
                                # longer than the addon's STAMP_TTL (8 s, up to 9 by its whole-second clock) and the
                                # frames after it, so what rode with a failed opening never runs
SESSION_LOST = 15.0             # seconds without frames after which a session is taken as over (its BYE not seen)
REST_SETTLE = 3.0               # seconds after a rest in which the addon's frames are its last ones, not a doorbell
PRESENCE_EVERY = 600.0          # seconds between "here" packets while there is no session
OLD_PROCESS = 15.0              # seconds a game process ran before the app saw it, past which its addon may have read
                                # proc.ttf (the login screen comes first: an app that saw the start writes it before)
OLD_ROOM = 64                   # mailbox slots that must be left to go on after the last process's (with fewer, the
                                # mailbox starts over: an addon that read the old stamp waits higher up until its HELLO
                                # says where; with more, it is never emptied under an addon that reads on)
ACK_BEFORE = 1.5                # a session that may end idle is acknowledged this long before its idle end: the addon ends
                                # it only once all of its own is (Link.lua Quiet); else acks go lazily, as for an always-on
                                # one (12-05: an ack every 2 s while a session stood open was 41 % of the slots)
IDLE = 3.0                      # seconds after the last thing passed that the addon ends a session (what passes is done)
LINGER = 10.0                   # ... a session that began within REOPEN s of the last one's idle end (12-05: 566 of 1,202
REOPEN = 30.0                   # sessions came within 10 s of the last; each costs 5-6 slots and a capture start)
ALWAYS_AGAIN = 60.0             # seconds between openings while the settings want a session always and none comes ...
ALWAYS_MAX = 900.0              # ... doubling from UNANSWERED_WARN unanswered ones in a row on (the character screen), up to
SLOT_HOURS = (4.0, 1.0)         # hours left at the last hour's rate at which the agent is told, besides SLOT_WARN
RATE_SPAN = 3600.0              # seconds of packets the rate looks at (slot_rate) ...
RATE_MIN = 600.0                # ... at least this span, so that a burst does not read as the pace of an hour
RATE_TRUST = (600.0, 20)        # ... and the seconds and packets of this process before a rate warning trusts it
BACK_EVERY = 60.0               # seconds between the "here" packets the game window seen again writes (window_back)
UNANSWERED_WARN = 3             # openings the game did not answer in a row from which the status says so
BY_MOST = 2                     # titles of the apps that keep a session always that a WELCOME names (by=) ...
BY_BYTES = 24                   # ... and the bytes of each, at most (UTF-8, cut at a character)
APP_ID = f"{os.getpid():x}{int(time.time()) % 1000000:x}"   # this program run: a new one ends the session going on
SAY = (b"ping", b"here", b"bye", b"rest", b"at", b"hold", b"quiet")   # commands that are not requests (no stamp, no
                                                                     # session)
_POUR_HEAD = re.compile(rb"(\S{1,64}) (\d{1,6})/(\d{1,6})")
_BY_DROP = re.compile(r"[\x00-\x1f\x7f;,|]")   # in a title of by=: the WELCOME's and the list's separators, the game's
                                              # escape character, control characters


def by_title(title):
    """an app's title as a WELCOME's by= carries it: one line of plain text, BY_BYTES of UTF-8 at most"""
    text = " ".join(_BY_DROP.sub(" ", str(title)).split())
    return text.encode("utf-8")[:BY_BYTES].decode("utf-8", "ignore").strip()
UNPACK_FAILED = "could not be unpacked"   # in a RUN result: a compressed job did not come out whole in the game
STEADY = 10.0                   # seconds the link has been up (and the session online) before a frame asked for again
                                # counts against the short display time (a covered window, a loading screen and the
                                # first frames of a session miss frames whatever it is)
NACK_AGAIN = 5.0                # a message asked for is asked for again after this long while it is still missing
NACK_SPAN = 1024                # ids past the ack looked through for missing ones, at most
PARTS_MAX = 8                   # PARTS records in one packet, at most
SACK_AFTER = 5.0                # a message in whole past a gap in the ack is said in whole once the gap has lasted this
SACK_AGAIN = 15.0               # long (well within rto_lazy: before the addon would show it again), then this often
ASK_MAX = 12                    # asks for a message with no part more of it coming in between, before it is given up
WELCOME_AGAIN = 5.0             # a HELLO past the slot of its session's WELCOME gets one again, this long after it at most
SESSIONS_KEPT = 8               # sessions remembered (a /reload makes a new one)
NOTES_KEPT = 2000               # notes kept for the report
MESSAGES_KEPT = 50              # messages a session keeps for the report
WRITTEN_KEPT = 512              # written slots remembered (their records go out again when the addon skips one)


def parse_control(payload):
    """b"HB;n=3;k=17" -> ("HB", {"n": "3", "k": "17"})"""
    kind, _, rest = payload.decode("utf-8", "replace").partition(";")
    fields = {}
    for part in rest.split(";"):
        key, eq, value = part.partition("=")
        if eq:
            fields[key] = value
    return kind, fields


def _int(fields, key):
    v = fields.get(key, "")
    return int(v) if v.isdigit() else None


def _ints(fields, key):
    """a comma-separated list of numbers, e.g. bad=12,13"""
    return [int(v) for v in fields.get(key, "").split(",") if v.isdigit()]


def _version(text):
    """"0.8.0" -> (0, 8)"""
    return tuple(int(x) for x in re.findall(r"\d+", text)[:2])


def nxt(i):
    """the message id after i (0 = none yet)"""
    return i % WRAP + 1


def prev(i):
    """the message id before i (65535 before 1)"""
    return (i - 2) % WRAP + 1


def ahead(a, b):
    """id b comes after id a on the ring (by less than half of it)"""
    return 0 < (b - a) % WRAP < RECEIVED_MAX


def newer(a, b):
    """the later of two ids on the ring; a may be None"""
    return b if a is None or ahead(a, b) else a


def unbatch(body):
    """the messages of a TYPE_BATCH one: [(type, bytes)], each written as its type (1 byte), length (2) and text"""
    out, i = [], 0
    while i + 3 <= len(body):
        n = int.from_bytes(body[i + 1:i + 3], "big")
        out.append((body[i], body[i + 3:i + 3 + n]))
        i += 3 + n
    return out


DEBUG_KINDS = ("ERR", "OUT", "WARN", "BLOCKED", "DROPPED")
LEGACY_KINDS = DEBUG_KINDS + ("RUN", "RELOAD")   # untyped messages of addons before 0.8: the kind is the first word
DEBUG_LABELS = dict(ERR="lua error", OUT="print", WARN="lua warning", BLOCKED="blocked", DROPPED="dropped", RUN="run",
                    RELOAD="reload", INFO="debug")
RESEND = (MB.TEXT, MB.COMMAND, MB.CODE, MB.CALL, MB.WELCOME)   # sent again when the slot that carried them was lost
PING_FORGET = 60.0              # seconds after which an unanswered ping is forgotten
_LINKS = re.compile(r"\|H[^|]*\|h(.*?)\|h")
_ESCAPES = re.compile(r"\|c[0-9a-fA-F]{8}|\|r|\|T[^|]*\|t|\|A[^|]*\|a")
_REPEATS = re.compile(r"\n\((\d+) more times\)$")


def plain(text):
    """chat text without colour codes, textures and hyperlink wrappers ("|Hitem:..|h[Name]|h" -> "[Name]")"""
    return _ESCAPES.sub("", _LINKS.sub(r"\1", text)).replace("||", "|")


def bitmap(parts, got):
    b = bytearray((parts + 7) // 8)
    for i in got:
        b[i // 8] |= 1 << (i % 8)
    return b.hex()


def check_long(data):
    """None if the message is not a /wb long test, else (ok, detail)"""
    head, nl, body = data.partition(b"\n")
    if not head.startswith(b"LONG ") or not nl:
        return None
    f = dict(p.split(b"=", 1) for p in head[5:].split() if b"=" in p)
    want_n, want_crc = int(f.get(b"n", b"-1")), f.get(b"crc", b"").decode()
    crc = f"{zlib.crc32(body) & 0xFFFFFFFF:08x}"
    ok = len(data) == want_n and crc == want_crc
    return ok, f"{len(data)} of {want_n} bytes, crc {crc} {'=' if crc == want_crc else '!='} {want_crc}"


def check_stream(data):
    """None if the message is not a /wb stream one, else (i, ok)"""
    if not data.startswith(b"S "):
        return None
    parts = data.split(b" ", 3)
    if len(parts) < 4 or not parts[1].isdigit() or not parts[2].startswith(b"crc="):
        return None
    return int(parts[1]), f"{zlib.crc32(parts[3]) & 0xFFFFFFFF:08x}" == parts[2][4:].decode("ascii", "replace")


class Session:
    """one UI session of the addon (a new one after every /reload)"""

    def __init__(self, sid, hb=LEGACY_HB):
        self.sid = sid
        self.base = None          # the id before the first message we must see (HELLO / HB "m" - 1)
        self.received = set()     # complete messages, the last RECEIVED_MAX ...
        self.order = deque()      # ... in the order they came
        self.partial = {}         # id -> dict(parts, got={part: bytes}, last=time, reported=hex)
        self.ack = 0              # highest id received without gaps (in the order of the ring); 0 = none
        self.ack_sent = None
        self.welcomed = False
        self.welcomed_at = None   # when its WELCOME was put in the outbox ...
        self.welcome_slot = None  # ... and the slot that carried it
        self.hello_at = None
        self.online_at = None     # the first heartbeat after the WELCOME
        self.beats = 0
        self.dups = 0             # frames of messages already complete
        self.dup_parts = 0        # parts received twice
        self.messages = deque(maxlen=MESSAGES_KEPT)   # (time, id, bytes, parts, text), the last ones
        self.stream_last = 0      # the highest /wb stream number seen
        self.stream_seen = set()
        self.version = None       # the addon's, from its HELLO; None while this companion has seen none
        self.version_text = None  # ... as the HELLO says it ("0.8.0"); version is (major, minor) for comparisons
        self.typed = None         # its messages start with a type byte (addon 0.8 on); None = unknown, the byte decides
        self.hb = hb              # its heartbeat: the companion's own from addon 0.7.0 on (its HELLO says the version)
        self.features = 0         # its link features (f= of its HELLO or a PONG); 0: before 0.9.6, or not said yet
        self.newest = None        # the latest id received (ring order)
        self.top = None           # the latest id known to have gone up after every lower one (see the module docstring)
        self.nacked = {}          # id -> when a PARTS record last asked for it
        self.unacked_at = None    # when the ack first moved past the one last written
        self.ack_soon = False     # a link test came: acknowledged within ack_every
        self.pour_soon = False    # a segment of a pour came: acknowledged within POUR_ACK
        self.show = None          # the display time its WELCOME said (a LAZY addon): show_lazy, then show_safe for good
        self.zip_off = False      # a compressed job could not be unpacked: the next ones go as they are
        self.beyond = {}          # id -> (parts, since when): messages in whole past a gap in the ack (_sacks) ...
        self.sacked = {}          # ... -> when a PARTS record last said it is in whole
        self.tries = {}           # id -> (asks with no part more coming in between, parts in at the last ask): _give_up
        self.busy_at = None       # when the addon's own data last came (a part, or a message that is not a print or an
                                  # error): its idle time counts from there (ACK_BEFORE) ...
        self.quiet_for = None     # ... and the busy_at the last ack before the idle end went for (one a quiet spell)

    def remember(self, msg):
        self.received.add(msg)
        self.order.append(msg)
        if len(self.order) > RECEIVED_MAX:
            self.received.discard(self.order.popleft())

    def advance(self):
        if self.base is None:
            return
        if self.ack == 0:
            self.ack = self.base
        while nxt(self.ack) in self.received:
            self.ack = nxt(self.ack)

    def skip_to(self, last):
        """the addon's oldest message is the one after `last`: every id up to it has left its queue (acknowledged, or
        dropped from a queue nobody acknowledged), so the ack moves there and on"""
        if self.base is not None and ahead(self.ack, last):
            self.ack = last
            self.advance()

    def tidy(self):
        """partial messages, asks and the messages past a gap that the ack has passed are forgotten"""
        for msg in [m for m in self.partial if not ahead(self.ack, m)]:
            del self.partial[msg]
        for msg in [m for m in self.nacked if not ahead(self.ack, m)]:
            del self.nacked[msg]
        for msg in [m for m in self.beyond if not ahead(self.ack, m)]:
            del self.beyond[msg]
            self.sacked.pop(msg, None)
        for msg in [m for m in self.tries if not ahead(self.ack, m)]:
            del self.tries[msg]


class Companion(AgentCommands):
    def __init__(self, addons, clock=time.time, log=print, hb_every=15.0, ack_every=1.0, send_every=0.5,
                 ping_every=10.0, down_after=6.0, parts_after=1.5, stuck_after=3.0, welcome=None, on_debug=None,
                 reload_wait=600.0, echo_debug=True, hb_lazy=30.0, ack_lazy=10.0, rto_lazy=15, win_lazy=64, show_lazy=0.15,
                 show_safe=0.2, squeeze=True):
        self.addons, self.clock, self.log, self.on_debug = addons, clock, log, on_debug
        self.echo_debug = echo_debug  # False: what goes to on_debug is not also written to log (the daemon journals it once)
        self.squeeze = squeeze        # the WELCOME says z=1: long messages may come squeezed (TYPE_ZIP)
        self.hb_every, self.ack_every, self.send_every = hb_every, ack_every, send_every
        self.ping_every, self.down_after, self.parts_after, self.stuck_after = ping_every, down_after, parts_after, stuck_after
        # what a LAZY addon is told: measured in the game (1.60.1.70245, 30 fps in the background) frames shown for 0.25,
        # 0.2 and 0.15 s were all read (an 8,000-byte message in 1.3 / 1.1 / 1.0 s, nothing asked for again): a session
        # starts at show_lazy and goes to show_safe once a frame is missed (_missed); one missed is asked for at once
        self.hb_lazy, self.ack_lazy, self.rto_lazy, self.win_lazy = hb_lazy, ack_lazy, rto_lazy, win_lazy
        self.show_lazy, self.show_safe = show_lazy, show_safe
        self.up_since = None          # when the link last came up (frames visible)
        self.reload_wait = reload_wait
        # mode 3: data frames and heartbeats with their cells laid along ∞ (core/frame.py inf_order), each about as wide
        # as its ∞ (w3, bw3); an addon before 0.9.9 takes modes 0..2 only, stays in mode 1 and reads neither width
        self.welcome = welcome or dict(mode=3, w=64, h=16, bw=128, bh=32, w3=56, bw3=128, win=16, show=0.25)   # + hb
        self.slot = None              # the next slot to write: unknown until the addon says where it reads
        self.addon_slot = None        # the slot the addon reads next, as its last HELLO / HB / PONG said
        self.addon_slot_since = None  # ... since when it has said so
        self.addon_slot_seen = None   # ... and when it last said so (no control frames while data frames are up)
        self.written = {}             # slot -> the records written into it (put back in the outbox if the slot is lost)
        self.written_at = {}          # slot -> when
        self.written_as = {}          # slot -> (session, ack) it was written with: a rewind writes the same bytes again
        self.last_rewind = None
        self.sessions = {}
        self.current = None           # the session of the latest frame
        self.last_packet = None
        self.last_frame = None
        self.link_up = False
        self.outbox = []              # records for the next packet
        self.ping_id, self.pings, self.rtts, self.last_ping = 0, {}, [], None
        self.events = deque(maxlen=NOTES_KEPT)
        self.packet_times = deque(maxlen=MB.POOL)   # when the packets of this game process went out: slot_rate
        self.stats = dict(packets=0, bytes=0, frames=0, data=0, dups=0, parts=0, long_ok=0, long_bad=0, stream_ok=0,
                          stream_bad=0, stream_late=0, stream_missing=None,
                          first_slot=None, last_slot=None, records={name: 0 for name in MB.NAMES.values()},
                          debug=dict(err=0, out=0, warn=0, blocked=0, dropped=0, repeats=0, run=0, reload=0, info=0), events=0,
                          reloads=0, skipped=0, batches=0, asked=0, sacked=0, given_up=0, bad_parts=0,
                          dropped_records=0, squeezed=0, squeezed_from=0, squeezed_to=0, poured=0, poured_bytes=0)
        self.full = False
        self.pool = MB.LEGACY_POOL    # the slots this program writes in this game process: what its addon reads (n=)
                                      # and MB.POOL, the smaller; LEGACY_POOL until the addon says
        self.reload_sent = None       # (when, session) of the last "reload" command, until a new session shows up
        self.reload_later = False     # the player put it off (稍后): no button waits, a reload of their own is still told
        self.last_job = 0             # the AgentCommands state: the last code() job id ...
        self.slots_warned = set()
        self.watched, self.watch_pending, self.watch_checked = {}, {}, 0.0   # ... and path -> (mtime, addon); see watch()
        self.watch_jobs = {}          # ... path -> the job of its last load (a newer save takes its place while unsent)
        self.before_load = None       # (addon, path) -> None, before a watched file that was saved is loaded again
        self.on_client = None         # (client version, Interface) -> None, from a HELLO that says them
        self.on_session = None        # (session, the newest job it ran or None) -> None, for a new session's HELLO
        self.on_up = None             # (session) -> None: frames are visible and the session is welcomed, so it can
        self.up_told = None           # be told things (again); up_told: the session on_up was last called for
        self.on_pour = None           # (session, key, segment, segments, its bytes) -> None, for a segment of a pour
        self.client = None            # (client version, Interface) as the last HELLO said them
        # standing by (STANDBY, 0.9.14): see the module docstring
        self.standby = False          # the addon stands by (the daemon says so: the installed WoWBridge's version)
        self.legacy = False           # ... but a HELLO said it does not (an older one still loaded): till the process ends
        self.hidden = False           # the game window is minimized (the companion says so): nothing drawn, none opens
        self.session = False          # a session is on (frames seen and no BYE yet) or opening: the frames are read
        self.opening = None           # when a stamped packet opened one, until frames come or OPEN_WAIT runs out
        self.open_slot = None         # ... its slot
        self.stamped = None           # (slot, when) of the last stamped packet
        self.said_here = False        # "here" said in this game process (once at its start, also in a session)
        self.floor = 1                # the lowest slot this program may write in this game process
        self.resting = None           # when the app ended the session (rest): REST_SETTLE
        self.idle, self.always = IDLE, False   # the addon ends a session after idle s with nothing passing; always: never
        self.by = ()                  # the titles of the apps that keep it always (none: the settings do): the WELCOME's by=
        self.always_tried = None      # when the last opening for always went
        self.idle_end = None          # when the last session ended idle (the addon's BYE why=idle) ...
        self.linger = False           # ... and the session going on began within REOPEN s of it: idle=LINGER
        self.back_said = None         # when the window seen again last said "here" (window_back)
        self.unanswered = 0           # openings in a row the game did not answer (frames came: 0)
        self.on_open_failed = None    # (text) -> None: no frames came after an opening
        self.on_bye = None            # (why) -> None: the player ended the session ("hide") or turned the link off
        self.rested = None            # (when, why) the last session ended
        self.place = None             # (x, y, physical width, height): where the addon's frame is, as its HELLO said
        self.on_place = None          # (x, y, pw, ph) -> None: a HELLO said where the frame is
        self.quiet_now = None         # () -> the quiet topics now (a tuple), or None: none said (the daemon's, quiet.py)
        self.quiet = None             # the quiet topics as last asked
        self.quiet_told = None        # ... as the game was last told in this game process (None: not yet)
        self.quiet_due = False        # the next packet says them: a session began, or they changed
        self.quiet_ok = False         # the addon of this game process takes them (QUIET: a HELLO or PONG said so)

    def note(self, text, echo=True):
        self.events.append((round(self.clock(), 3), text))
        if echo:
            self.log(text)

    def _echo(self):
        """whether a note that also goes to on_debug is written to log as well"""
        return self.echo_debug or not self.on_debug

    def _forget(self):
        """what this companion knew of a game process that is gone, and the commands and code that waited for it (a
        later process must not run them); returns how many of those"""
        stale = [r for r in self.outbox if r[0] in (MB.CODE, MB.CALL, MB.COMMAND, MB.WELCOME)]
        self.outbox = [r for r in self.outbox if r[0] not in (MB.CODE, MB.CALL, MB.COMMAND, MB.WELCOME)]
        self.slot, self.addon_slot, self.sessions, self.current, self.full = None, None, {}, None, False
        self.pool = MB.LEGACY_POOL                  # the next process's addon says its own
        self.written, self.written_at, self.written_as, self.slots_warned = {}, {}, {}, set()
        self.packet_times.clear()                   # the rate is this process's
        self.pings, self.reload_sent, self.reload_later, self.watch_jobs = {}, None, False, {}
        self.legacy, self.session, self.opening, self.stamped, self.link_up = False, False, None, None, False
        self.said_here = False                      # "here" once at the start of each game process (also in a session)
        self.unanswered, self.back_said = 0, None
        self.quiet_told, self.quiet_due = None, True    # the quiet topics: this process has not heard them
        self.quiet_ok = False                           # ... nor said whether it takes them
        self.floor = 1                              # slots below were written by an earlier program in this process
        return len([r for r in stale if r[0] != MB.WELCOME])

    def new_process(self, stamp, age=None):
        """a game process this companion has not seen: the slots it wrote before are free again. For an addon that
        stands by, a stamp proc.ttf already holds is the same process with this program started again: the slots stay as
        they are and the writing goes on after the last one written (the addon read them all, or reads them first).
        age: seconds the process ran before this program saw it. Past OLD_PROCESS its addon may have read proc.ttf
        already, the last process's stamp, and waits after the slots of that one (standing by it shows nothing to say
        where): proc.ttf is kept and the writing goes on after them, as the addon does (one that reads elsewhere, an
        older app's process or another account's, says so in its login HELLO: floor 1, so the slots below are written
        again for it). Going on, the pool is taken as MB.POOL when LEGACY_POOL's last slot or one past it holds a packet (a program
        that heard the addon say so wrote it), else LEGACY_POOL, until the addon's next HELLO says; going on past the
        pool's last slot, the mailbox is full at once (the addon may show no HELLO for long)"""
        proc = MB.read_proc(self.addons)
        same = self.standby and proc == stamp
        top = MB.last_written(self.addons) if self.standby and proc is not None else 0
        # the last slot of the old pool counts too: nothing more is written after it for an addon that reads no
        # further, so with it taken as LEGACY_POOL this program was full at once, said no "here", and the addon
        # that stood by never said its pool
        pool = MB.POOL if top >= MB.LEGACY_POOL else MB.LEGACY_POOL
        old = (self.standby and not same and proc is not None and age is not None and age > OLD_PROCESS
               and top < pool - OLD_ROOM)
        dropped = self._forget()
        if same or old:
            self.slot, self.pool = top + 1, pool
            self.floor = 1 if old else self.slot
            self.note(f"game process {stamp} goes on: writing from mailbox slot {self.slot}" if same else
                      f"game process {stamp} ran {age:.0f} s before this program saw it: proc.ttf kept ({proc}), "
                      f"writing from mailbox slot {self.slot}, after the last process's")
            if self.slot > self.pool:
                self._slots_check(self.clock())
            return
        n = MB.reset(self.addons)
        MB.write_proc(self.addons, stamp)
        if self.standby:
            self.slot = 1          # its addon reads from slot 1 once it has read the new stamp (it shows no HELLO to say)
        self.note(f"game process {stamp}: {n} used mailbox slots emptied, proc.ttf written"
                  + (f", {dropped} commands / code parts for the last one dropped" if dropped else ""))

    def game_gone(self):
        """the game process has exited, and with it every font its client had cached: every used slot is emptied (a game
        started later, while no companion runs, must not read what this one never did) and proc.ttf says "?" (no known
        process: the next game's addon starts at slot 1, and takes the stamp a companion writes later as its own); the
        commands and code that waited for this game are dropped (texts wait for the next one)"""
        n = MB.reset(self.addons)
        MB.write_proc(self.addons, "?")
        dropped = self._forget()
        self.note(f"the game has exited: {n} used mailbox slots emptied"
                  + (f", {dropped} commands / code parts dropped" if dropped else ""))

    def say(self, text):
        """a text for the chat; one longer than a record takes goes in pieces (between UTF-8 characters)"""
        data = text.encode()
        while data:
            cut = min(len(data), MB.RECORD_MAX)
            while cut < len(data) and cut > 0 and (data[cut] & 0xC0) == 0x80:
                cut -= 1
            self.outbox.append((MB.TEXT, data[:cut]))
            data = data[cut:]

    def _tell(self, kind, text):
        """a note for the log that the agent also finds in debug.log"""
        self.note(text, self._echo())
        if self.on_debug:
            self.on_debug(kind, text)

    def _reload_note(self, text):
        self.note(text, self._echo())
        if self.on_debug:
            self.on_debug("RELOAD", text)

    def on_frame(self, ftype, sid, msg, payload, part=0, parts=1):
        now = self.clock()
        if self.standing_by() and not self.session:
            if ftype == F.TYPE_CONTROL and bytes(payload[:3]) == b"BYE":
                return                              # the BYE of a session already over, read again
            if self.resting is not None and 0 <= now - self.resting < REST_SETTLE:
                return                              # the last frames before the addon read the rest
            self.session, self.unanswered = True, 0     # the doorbell: the addon has something to send
            self.quiet_due = True                       # the session's first packet says the quiet topics
            self._began(now)
            self.note("the doorbell: a frame while standing by, a session")
        self.stats["frames"] += 1
        self.last_frame = now
        if not self.link_up:
            self.link_up, self.up_since = True, now
            self.note("link up: frames are visible")
        self.current = sid
        s = self.sessions.get(sid)
        if s is None:
            # a session first seen without its HELLO (this companion started while the addon ran on) is an addon from
            # 0.7 on, older ones are gone: the companion's own heartbeat. A HELLO from an older one lowers it. (With
            # LEGACY_HB here a restarted daemon wrote a packet every 5 s: 12 mailbox slots a minute instead of 4.)
            s = self.sessions[sid] = Session(sid, hb=self.hb_every)
            while len(self.sessions) > SESSIONS_KEPT:            # one per /reload: the oldest go
                del self.sessions[next(iter(self.sessions))]
        if ftype == F.TYPE_CONTROL:
            self._control(s, payload, now)
        elif ftype == F.TYPE_DATA:
            self._data(s, msg, bytes(payload), part, parts, now)

    def _control(self, s, payload, now):
        kind, f = parse_control(payload)
        k, m = _int(f, "k"), _int(f, "m")
        features = _int(f, "f") or 0
        if kind in ("HELLO", "PONG"):
            self._pool_said(f, features, now)
        if k is not None:
            if k != self.addon_slot:
                self.addon_slot, self.addon_slot_since = k, now
            self.addon_slot_seen = now
            if self.slot is None:
                self.slot = k
            elif k > self.slot:                     # nothing unread waits below the slot the addon reads
                self._skipped(range(self.slot, k), f"it reads slot {k}, the next to write was {self.slot}")
                self.slot = k
            elif self.floor <= k < self.slot and k not in self.written:
                self._start_over(s, k)              # (below floor: another program's, which the addon reads first;
                                                    # written again, the client's cached font would hide the new one)
            if self.full and self.slot <= self.pool:
                # full was the word of an addon that had not read this process's stamp yet (just after a restart of
                # the game it says the last process's slot, pool + 1); it reads a slot of the pool now: not full (12-05)
                self.full = False
                self.slots_warned = set()
                self._tell("SLOTS", f"mailbox: the addon reads slot {k}, {self.pool - self.slot + 1} slots left in "
                                    f"this game process: not full")
        bad = _ints(f, "bad")
        if bad:
            self._skipped(bad, "damaged, as its control frame says")
        if m is not None:
            if s.base is None:
                s.base = m - 1
                s.advance()
            else:
                s.skip_to(prev(m))
            s.tidy()
        shown = _int(f, "l")
        if shown is not None and s.base is not None and 0 < (shown - s.ack) % WRAP <= NACK_SPAN:
            s.top = newer(s.top, shown)
        if kind == "PONG" and s.version_text is None and f.get("v"):
            s.version_text = f["v"]                 # which addon, for status only (a session seen without its HELLO)
        if kind in ("HELLO", "PONG") and self.standby and not self.legacy and features < STANDBY:
            # an older addon loaded: on as ever (a PONG too: a session seen without its HELLO, after a restart)
            self.legacy, self.session, self.opening = True, True, None
            self.note(f"session {s.sid}: addon {f.get('v')} does not stand by: the link stays up (until the game restarts)")
        if kind in ("HELLO", "PONG") and (features >= QUIET) != self.quiet_ok:
            self.quiet_ok = features >= QUIET           # (the addon's word: a hot-loaded older one says less)
            self.quiet_due = self.quiet_due or self.quiet_ok
        if kind == "BYE":
            self._bye(s, f.get("why") or "hide", k, now)
            return
        if kind == "HELLO" and f.get("o"):
            self._place(f)
        if kind == "HELLO" and s.hello_at is None:
            s.hello_at = now
            s.version = _version(f.get("v", ""))
            s.version_text = f.get("v") or None
            s.features = features
            s.hb = self.hb_lazy if features >= LAZY else self.hb_every if s.version >= (0, 7) else LEGACY_HB
            s.typed = s.version >= (0, 8)
            gv, gi = f.get("gv") or None, _int(f, "i")
            client = f", client {gv} (Interface {gi})" if gv and gi else ""
            self.note(f"HELLO from session {s.sid}: addon {f.get('v')}{client}, reads slot {k}, next message {m}, proc {f.get('p')}")
            if gv and gi:
                self.client = (gv, gi)
                if self.on_client is not None:
                    try:
                        self.on_client(gv, gi)
                    except Exception as e:                # a full disk must not stop the link
                        self.note(f"could not keep client {gv}: {e}")
            if self.reload_sent and s.sid != self.reload_sent[1]:
                self.stats["reloads"] += 1
                self._reload_note(f"reload done: session {self.reload_sent[1]} -> {s.sid}, "
                                  f"{now - self.reload_sent[0]:.1f} s after the command"
                                  + (" (it had been put off)" if self.reload_later else ""))
                self.reload_sent, self.reload_later = None, False
            if self.on_session is not None:
                try:
                    self.on_session(s.sid, _int(f, "j"))
                except Exception as e:
                    self.note(f"new session {s.sid}: {e!r}")
        elif features > s.features:                 # a PONG says what it can do (a session seen without its HELLO)
            s.features = features
            if features >= LAZY:
                s.hb = self.hb_lazy
            if s.welcomed:
                self._welcome(s, now)               # what it can do from now on
        if kind == "HB" and not s.welcomed:
            self._welcome(s, now)                   # also after a companion restart: the addon may still be online
        elif kind == "HELLO" and (not s.welcomed or (k is not None and s.welcome_slot is not None and k > s.welcome_slot
                                                     and now - s.welcomed_at >= WELCOME_AGAIN)):
            self._welcome(s, now)                   # read past its WELCOME and still saying HELLO: offline, or a new
                                                    # UI session under the same id
        if kind == "HB":
            s.beats += 1
            if s.online_at is None:
                s.online_at = now                   # pings start; also for a session that was online before we started
                self.note(f"session {s.sid} online, {now - s.hello_at:.1f} s after its HELLO" if s.hello_at is not None
                          else f"session {s.sid} online (it was before this companion started)")
        elif kind == "PONG":
            sent = self.pings.pop(f.get("id"), None)
            if sent is not None:
                self.rtts.append(round(now - sent, 3))
                del self.rtts[:-500]
                self.note(f"ping {f.get('id')}: {now - sent:.2f} s round trip")

    def _pool_said(self, f, features, now):
        """n= of a HELLO or PONG: the slots its addon reads in this game process (POOLED), MB.POOL at most; an addon
        without POOLED that says none reads LEGACY_POOL, and one with it that says none has not read proc.ttf yet (its
        k= may still be the last process's): the pool stays as it is"""
        n = _int(f, "n")
        if n is None and features >= POOLED or n is not None and n < 1:
            return
        pool = min(n or MB.LEGACY_POOL, MB.POOL)
        if pool == self.pool:
            return
        self.pool = pool
        self.note(f"mailbox: the addon reads {pool} slots in this game process")
        if self.slot is None:
            return
        if self.full and self.slot <= pool:
            self.full, self.slots_warned = False, set()
            self._tell("SLOTS", f"mailbox: {pool - self.slot + 1} slots left in this game process (the addon reads "
                                f"{pool}): not full")
        elif not self.full and self.slot > pool:
            self._slots_check(now)

    # --- standing by (STANDBY) ---------------------------------------------------------------------------------------

    def standing_by(self):
        """whether the addon of this game process stands by: frames only in a session"""
        return self.standby and not self.legacy

    def can_open(self):
        """whether records for the game open a session by themselves: the addon stands by, the window is not minimized
        (nothing drawn: the request would run unseen, its result lost), and the mailbox takes them"""
        return (self.standing_by() and self.slot is not None and self.slot <= self.pool and not self.full
                and not self.hidden)

    def takes_requests(self):
        """whether a request reaches the game now: an addon that stands by takes it in a session going on or one it
        opens; any other (an older one, also one still loaded after the files were replaced) only while frames come"""
        if self.standing_by():
            return self.session or self.can_open()
        return self.link_up

    @staticmethod
    def _request(record):
        """whether a record asks the addon something (code, a call, a command, a text): what opens a session"""
        kind, data = record
        if kind in (MB.CODE, MB.CALL, MB.TEXT):
            return True
        return kind == MB.COMMAND and data.split(b" ", 1)[0] not in SAY

    @staticmethod
    def _hold(record):
        """whether a record is a "hold <s>" (it belongs to the request after it)"""
        return record[0] == MB.COMMAND and record[1].startswith(b"hold ")

    @classmethod
    def _stamps(cls, record):
        """whether a packet with this record goes stamped while the addon may end the session: a request, or a hold
        (its request may come in the next packet; the addon takes a hold only in a session)"""
        return cls._request(record) or cls._hold(record)

    @staticmethod
    def _kind(record):
        """a record for the log: its kind, and a command's word"""
        kind, data = record
        name = MB.NAMES.get(kind, f"kind {kind}").lower()
        return f"{name} {data.split(b' ', 1)[0].decode(errors='replace')[:16]}" if kind == MB.COMMAND else name

    def _stamp(self, now):
        return (MB.COMMAND, f"at {int(now * 1000)}".encode())

    def open(self, why="records wait"):
        """a session now: a packet stamped "at <ms>" goes at once with what waits in the outbox (as much as fits; a
        stamp alone when nothing waits: the app's 连上), and frames are read from now on. True when a session is on or
        opening, False when the addon does not stand by or the mailbox cannot be written"""
        now = self.clock()
        if self.session or self.opening is not None:
            return True
        if not self.can_open():
            return False
        self._drop_oversized()
        stamp = self._stamp(now)
        records, size = [stamp], MB.HEAD.size + 4 + 3 + len(stamp[1])
        self.quiet_due = True                       # the first packet of a session says the quiet topics
        quiet = self._quiet_record(now)
        if quiet is not None:
            records.append(quiet)
            size += 3 + len(quiet[1])
        while self.outbox and size + 3 + len(self.outbox[0][1]) <= MB.MAX_PACKET:
            size += 3 + len(self.outbox[0][1])
            records.append(self.outbox.pop(0))
        slot = self._direct(records, now)
        if slot is None:                            # no slot to write (full, or a file held open)
            self.outbox = [r for r in records[1:] if not self._quiet(r)] + self.outbox
            self.quiet_due = True
            self._open_failed(now, None, self._full_text() if self.full else
                              f"the request could not be written into mailbox slot {self.slot} (the game may hold the "
                              f"file open): nothing was sent, try again")
            return False
        self.session, self.opening, self.open_slot, self.stamped = True, now, slot, (slot, now)
        self._began(now)
        kinds = ", ".join(self._kind(r) for r in records[1:])
        self.note(f"opening a session ({why}): slot {slot}" + (f", with {kinds}" if kinds else ""))
        return True

    def rest(self, why="ended in the app"):
        """the session over now (the app's 收起): a "rest" packet (the addon shows its BYE and stands by), frames no
        longer taken"""
        now = self.clock()
        if not self.standing_by() or not self.session:
            return False
        if self.slot is not None and not self.full:
            self._direct([(MB.COMMAND, f"rest {int(now * 1000)}".encode())], now)
        self.resting, self.idle_end = now, None
        self._session_over(now, why)
        return True

    def _began(self, now):
        """a session begins (a doorbell, an opening): it lingers when the last one ended idle only a moment ago"""
        self.linger = self.idle_end is not None and 0 <= now - self.idle_end < REOPEN

    def _idle(self):
        """the idle= the WELCOME of the session going on says: 0 always, LINGER for one that came soon after the last"""
        if self.always:
            return 0
        return max(self.idle, LINGER) if self.linger else self.idle

    def _session_over(self, now, why):
        self.session, self.opening = False, None
        s = self.sessions.get(self.current)
        if s is not None:
            s.welcomed = False                      # the next session's HELLO gets a WELCOME: that puts it online
        if self.link_up:
            self.link_up, self.up_told = False, None
        self.rested = (now, why)
        self.note(f"session over ({why}): the link stands by")

    def _place(self, f):
        """where the frame is (o=x,y of a HELLO, with its pw and ph): kept for the doorbell"""
        try:
            x, y = (int(v) for v in f["o"].split(",", 1))
        except (ValueError, TypeError):
            return
        place = (x, y, _int(f, "pw") or 0, _int(f, "ph") or 0)
        if place != self.place:
            self.place = place
            if self.on_place is not None:
                try:
                    self.on_place(*place)
                except Exception as e:
                    self.note(f"could not keep the frame's place: {e!r}")

    def present(self):
        """ "here": this program runs (at its start, and every PRESENCE_EVERY s while there is no session), with the
        quiet topics (the addon forgets a set it does not hear again)"""
        now = self.clock()
        if self.standing_by() and self.slot is not None and not self.full:
            self.quiet_due = True
            quiet = self._quiet_record(now)
            here = (MB.COMMAND, f"here {int(now * 1000)} {APP_ID}".encode())
            if self._direct([here] + ([quiet] if quiet is not None else []), now) is None:
                self.quiet_due = True               # not written: the next packet says them
            self.said_here = True

    # --- quiet topics ------------------------------------------------------------------------------------------------

    @staticmethod
    def _quiet(record):
        """whether a record is a "quiet" one (said as the set is when it goes: never sent again as it was)"""
        return record[0] == MB.COMMAND and record[1].startswith(b"quiet ")

    def _quiet_ask(self):
        """the quiet topics now (kept in self.quiet), or None when nobody says them (no quiet_now: nothing is said)"""
        if self.quiet_now is None:
            return None
        try:
            q = self.quiet_now()
        except Exception as e:                      # the daemon's set must not stop the link: the last one holds
            self.note(f"the quiet topics could not be read: {e!r}")
            return self.quiet
        if q is None:
            return None
        self.quiet = tuple(q)
        return self.quiet

    def _quiet_record(self, now):
        """the "quiet" record for a packet going now when one is due (a session began, the set changed, a "here"),
        else None; taking it counts as telling the game (a packet that could not be written makes it due again)"""
        if not self.quiet_due or not self.standing_by() or not self.quiet_ok:
            return None
        q = self._quiet_ask()
        if q is None:
            return None
        self.quiet_due, self.quiet_told = False, q
        return (MB.COMMAND, f"quiet {','.join(q) or '-'} {int(now * 1000)}".encode())

    def _quiet_poll(self, now):
        """the quiet topics asked again each round: changed, the next packet says them; narrowed (someone listens to a
        topic the game holds back) while no session is on, a "here" says them at once, so what the game keeps of them
        rings now rather than with the next session"""
        if not self.standing_by() or not self.quiet_ok:
            return
        before = self.quiet
        q = self._quiet_ask()
        if q is None:
            return
        if q != before:
            self.quiet_due = True
        told = self.quiet_told
        if told is None or not set(told) - set(q):
            return
        if self.session or self.opening is not None or self.slot is None or self.full:
            return                                  # a session going on or opening hears it with its next packet
        self.note(f"quiet topics narrowed to {','.join(q) or '-'} while standing by: said now")
        self.present()

    def window_back(self, why):
        """the game window can be seen again (restored, the frame's place uncovered): with a session always wanted one
        opens now, not at ALWAYS_AGAIN; else a "here" (at most every BACK_EVERY s) tells the addon an app reads again,
        which ends its doorbell's backoff (Link.lua OnPacket): what waits there rings at once. Nothing while a session
        is on or none can open"""
        now = self.clock()
        if self.session or not self.can_open():
            return
        if self.always:
            self.always_tried = None                # _stand_by opens it
            self.note(f"{why}: a session always, opening it now")
            return
        if self.back_said is not None and now - self.back_said < BACK_EVERY:
            return
        self.back_said = now
        self.present()
        self.note(f"{why}: \"here\" said, so what waits in the game rings at once")

    def farewell(self):
        """ "bye": this program quits; a session going on ends"""
        now = self.clock()
        if self.standing_by() and self.slot is not None and not self.full:
            self._direct([(MB.COMMAND, f"bye {int(now * 1000)}".encode())], now)

    def _bye(self, s, why, k, now):
        """a BYE frame: the addon ended the session (why "idle"), the player did ("hide") or turned the link off ("off"),
        or the app's rest came ("rest"). A stamped packet the addon had not read yet (k: the slot it reads next) opens
        the next session: the frames are read on"""
        if not self.session:
            return
        if why != "off" and self.stamped is not None and k is not None and k <= self.stamped[0] \
                and now - self.stamped[1] < OPEN_WAIT:
            self.link_up, self.up_told = False, None
            self.opening, self.open_slot = self.stamped[1], self.stamped[0]
            self.quiet_due = True
            self.linger = True                      # the next session follows at once
            self.note(f"BYE ({why}) before the addon read slot {self.stamped[0]}: that opens the next session")
            return
        s = self.sessions.get(self.current)
        if s is not None and s.features >= LAZY and s.ack != s.ack_sent and self.slot is not None and not self.full:
            # an ack still owed (lazy, or what came after the last one): it goes now, so that the addon, which reads its
            # mailbox standing by, drops those messages rather than show them again in the next session
            if self._direct([(MB.HEARTBEAT, f"t={int(now * 1000)}".encode())], now) is not None:
                self.note(f"BYE ({why}): the ack {s.ack} it was owed went with it")
        self.idle_end = now if why == "idle" else None
        self._session_over(now, {"idle": "the addon's idle time", "rest": "ended in the app",
                                 "off": "the player turned the link off"}.get(why, "the player ended the session"))
        if why in ("hide", "off") and self.on_bye is not None:
            try:
                self.on_bye(why)
            except Exception as e:
                self.note(f"BYE: {e!r}")

    def _direct(self, records, now):
        """a packet written now, whether frames come or not (standing by: the addon reads its mailbox all the same);
        the slot it went into, or None"""
        if self.slot is None:
            return None
        if self.slot > self.pool:
            self._slots_check(now)                  # full: said once
            return None
        s = self.sessions.get(self.current)
        sid, ack = (s.sid, s.ack) if s is not None else (0, 0)
        try:
            n = MB.write_slot(self.addons, self.slot, sid, ack, records)
        except OSError as e:
            self.note(f"could not write mailbox slot {self.slot} ({e})")
            return None
        slot = self.slot
        self.written[slot], self.written_at[slot], self.written_as[slot] = records, now, (sid, ack)
        if s is not None:
            s.ack_sent, s.unacked_at = ack, None
        self.stats["packets"] += 1
        self.stats["bytes"] += n
        self.stats["first_slot"] = self.stats["first_slot"] or slot
        self.stats["last_slot"] = slot
        for t, _ in records:
            self.stats["records"][MB.NAMES.get(t, str(t))] += 1
        self.slot += 1
        self.last_packet = now
        self.packet_times.append(now)
        self._slots_check(now)
        return slot

    def _stand_by(self, now):
        """the session's comings and goings as the link sees them: an opening on its way (frames, or a failure), a
        session whose frames stopped, records that wait with no session (they open one), always, "here" now and then"""
        if not self.standing_by():
            return
        if not self.said_here and self.slot is not None:
            self.present()                          # "here" first: the addon learns the app stands by (and that a
                                                    # session going on is this program's now)
        if self.opening is not None:
            if self.link_up:
                self.note(f"session open: frames {now - self.opening:.2f} s after the stamped packet")
                self.opening, self.unanswered = None, 0
            elif now - self.opening >= OPEN_WAIT:
                self.unanswered += 1
                self._open_failed(now, f"no frames came within {OPEN_WAIT:.0f} s of the request"
                                  + (f"; {self.unanswered} in a row, the addon reads slot {self.addon_slot} as its last "
                                     f"frame said, the next written is {self.slot}" if self.unanswered > 1 else ""))
            return
        if self.session:
            if not self.link_up and now - (self.last_frame or 0) >= SESSION_LOST:
                self._session_over(now, f"no frames for {SESSION_LOST:.0f} s")
            return
        if any(self._request(r) for r in self.outbox):
            if self.full:                           # none opens again in this game process: what waits fails now
                self._open_failed(now, None, self._full_text())
            elif self.hidden:                       # none opens: what waits fails now (it would run when one does)
                self._open_failed(now, None, "the game window is minimized: nothing reaches it until the player brings "
                                             "it back")
            else:
                self.open()
        elif self.always and self.can_open() and (self.always_tried is None
                                                  or now - self.always_tried >= self._always_wait()):
            self.always_tried = now
            self.open("the settings want a session always")
        elif self.slot is not None and (self.last_packet is None or now - self.last_packet >= PRESENCE_EVERY):
            self.present()

    def _always_wait(self):
        """seconds between openings for a session always that none answers: ALWAYS_AGAIN, doubling from UNANSWERED_WARN
        in a row on, at most ALWAYS_MAX (each one a slot: a game on its character screen answers none)"""
        if self.unanswered < UNANSWERED_WARN:
            return ALWAYS_AGAIN
        return min(ALWAYS_MAX, ALWAYS_AGAIN * 2 ** (self.unanswered - UNANSWERED_WARN + 1))

    def _open_failed(self, now, why, text=None):
        """no frames after an opening: no session; what rode with it is not sent again (the addon drops it once the
        stamp is old), nor are the requests that waited behind it, and whoever waits on them hears so"""
        self.session, self.opening = False, None
        if self.open_slot in self.written:
            self.written[self.open_slot] = [r for r in self.written[self.open_slot]
                                            if not self._request(r) and not self._hold(r)]
        self.outbox = [r for r in self.outbox if not self._request(r) and not self._hold(r)]
        text = text or (f"the game did not answer ({why}): WoWBridge may be off (/wb on in the game), or the game is "
                        f"not in the world (the character screen, a loading screen); what was sent may still run there "
                        f"once it is")
        self.note(text)
        if self.on_open_failed is not None:
            try:
                self.on_open_failed(text)
            except Exception as e:
                self.note(f"opening failed: {e!r}")

    def _welcome(self, s, now):
        """the session's WELCOME at the head of the outbox (one waits at a time): frame sizes, mode, window, display time
        and heartbeat; for an addon with LAZY features also rto and pack, and its own window, display time and heartbeat"""
        s.welcomed, s.welcomed_at = True, now
        params = dict(self.welcome, hb=int(s.hb))
        if s.features >= LAZY:
            if s.show is None:
                s.show = self.show_lazy
            params.update(win=self.win_lazy, show=s.show, rto=self.rto_lazy, pack=1, **({"z": 1} if self.squeeze else {}))
        if s.features >= STANDBY:                   # the addon ends the session after so long with nothing passing
            params["idle"] = int(self._idle())
            names = [t for t in map(by_title, self.by) if t][:BY_MOST] if self.always else []
            if names:                               # (0.10.0) the apps that keep it: the addon's panel says who
                params.update(by=",".join(names), byn=len(self.by))
        # (0.10.4) the most this program writes: the addon's panel counts the slots of both sides. Said to every addon
        # (an older one reads past it): the features of a session seen without its HELLO (this program started again)
        # are not known yet, and an addon with POOLED that hears no pool= counts LEGACY_POOL, so past slot 4,096 it
        # said that none is left
        params["pool"] = MB.POOL
        text = f"v={VERSION};s={s.sid};" + ";".join(f"{a}={b}" for a, b in params.items())
        self.outbox = [r for r in self.outbox if r[0] != MB.WELCOME]
        self.outbox.insert(0, (MB.WELCOME, text.encode()))

    def _data(self, s, msg, payload, part, parts, now):
        if msg in s.received:
            s.dups += 1
            self.stats["dups"] += 1
            return
        if not 0 <= part < parts:
            self.stats["bad_parts"] += 1
            return
        p = s.partial.get(msg)
        if p is None or p["parts"] != parts:               # new, or another message under this id (one from before a wrap)
            p = s.partial[msg] = dict(parts=parts, got={}, last=now, first=now, reported=None)
        if part in p["got"]:
            s.dup_parts += 1
            return
        p["got"][part] = payload
        p["last"] = now
        self.stats["parts"] += 1
        if len(p["got"]) < p["parts"]:
            s.busy_at = now                                # (a part of a long one: its kind is not known yet)
            return
        del s.partial[msg]
        s.nacked.pop(msg, None)
        data = b"".join(p["got"][i] for i in range(p["parts"]))
        s.remember(msg)
        s.newest = newer(s.newest, msg)
        s.advance()
        if ahead(s.ack, msg):                              # in, but past a gap the cumulative ack cannot cross yet
            s.beyond[msg] = (p["parts"], now)
        s.tidy()
        if s.ack != s.ack_sent and s.unacked_at is None:
            s.unacked_at = now
        mtype, body = self._split(s, data)
        if mtype is not None and mtype not in URGENT_TYPES:
            s.top = newer(s.top, msg)                      # it went up after every lower id
        if mtype != TYPE_DEBUG and not (mtype == TYPE_BATCH and all(t == TYPE_DEBUG for t, _ in unbatch(body))):
            s.busy_at = now                                # the addon's own: its idle time starts over (prints do not)
        try:
            if mtype == TYPE_BATCH:
                self.stats["batches"] += 1
                for t, text in unbatch(body):
                    self._message(s, msg, t, text, p, now)
            else:
                self._message(s, msg, mtype, body, p, now)
        except Exception as e:                             # handed on wrong: said, and the link goes on
            self.note(f"message {msg} of session {s.sid} could not be handed on: {e!r}")

    def _message(self, s, msg, mtype, data, p, now):
        """one message (or one of a batch), handed on by its type"""
        self.stats["data"] += 1
        if mtype == TYPE_POUR:
            self._pour(s, msg, data, p, now)
            return
        text = data.decode("utf-8", "replace")
        s.messages.append((round(now, 3), msg, len(data), p["parts"], text))
        if mtype is None:                                   # an addon before 0.8: the kind is the first word
            kind = text.split(" ", 1)[0]
            if kind in LEGACY_KINDS:
                self._debug(kind, plain(text[len(kind) + 1:]).rstrip())
            else:
                self._test(s, msg, data, text, p, now)
        elif mtype == TYPE_DEBUG:
            kind, _, body = text.partition(" ")
            if kind in DEBUG_KINDS:
                self._debug(kind, plain(body).rstrip())
            else:
                self._debug("INFO", plain(text).rstrip())
        elif mtype == TYPE_RUN:
            if text.split(" ", 2)[1:2] == ["error"] and UNPACK_FAILED in text and not s.zip_off:
                s.zip_off = True
                self.note(f"session {s.sid}: a compressed job could not be unpacked in the game; its next jobs go uncompressed")
            self._debug("RUN", plain(text).rstrip())
        elif mtype == TYPE_RELOAD:
            if text.startswith("later:") and self.reload_sent:
                self.reload_later = True
            self._debug("RELOAD", plain(text).rstrip())
        elif mtype == TYPE_TEST:
            s.ack_soon = True
            self._test(s, msg, data, text, p, now)
        elif mtype == TYPE_EVENT:
            self.stats["events"] += 1
            if self.on_debug:
                self.on_debug("EVENT", text)
        else:
            extra = f", {p['parts']} parts" if p["parts"] > 1 else ""
            self.note(f"#{msg} ({len(data)} B{extra}): {text[:80]}")

    def _pour(self, s, msg, data, p, now):
        r"""a segment of a pour: "<key> <i>/<m>\n" and its bytes, handed to on_pour as they came"""
        head, nl, body = data.partition(b"\n")
        m = _POUR_HEAD.fullmatch(head)
        if not nl or not m or not 1 <= int(m[2]) <= int(m[3]):
            self.note(f"#{msg} of session {s.sid}: not a segment of a pour ({len(data)} B): {head[:80]!r}")
            return
        key, i, n = m[1].decode("ascii", "replace"), int(m[2]), int(m[3])
        s.messages.append((round(now, 3), msg, len(data), p["parts"], f"POUR {key} {i}/{n} ({len(body)} B)"))
        s.pour_soon = True
        self.stats["poured"] += 1
        self.stats["poured_bytes"] += len(body)
        if self.on_pour is not None:
            self.on_pour(s.sid, key, i, n, body)

    def _split(self, s, data):
        """(type, body) of a message: addon 0.8 on puts the type in the first byte, older ones send text (None); for a
        session whose HELLO this companion did not see, a leading control byte decides. A squeezed one (TYPE_ZIP) is
        unpacked first: the message inside has its own type byte; one that does not unpack comes as a warning"""
        typed = s.typed if s.typed is not None else data[:1] in TYPE_BYTES
        if typed and data[:1] == bytes([TYPE_ZIP]):
            try:
                inner = squeeze.unsqueeze(data[1:])
            except ValueError as e:
                self.note(f"session {s.sid}: a squeezed message of {len(data)} B did not unpack ({e})")
                return TYPE_DEBUG, f"WARN a squeezed message from the game did not unpack: {e}".encode()
            self.stats["squeezed"] += 1
            self.stats["squeezed_from"] += len(inner)
            self.stats["squeezed_to"] += len(data)
            data = inner
        if typed and data:
            return data[0], data[1:]
        return None, data

    def _test(self, s, msg, data, text, p, now):
        """the link tests (/wb burst, long, stream) and anything else that is only logged"""
        stream = check_stream(data)
        if stream is not None:
            i, ok = stream
            self.stats["stream_ok" if ok else "stream_bad"] += 1
            if i < s.stream_last:
                self.stats["stream_late"] += 1             # shown again after an outage: late, not lost
            s.stream_last = max(s.stream_last, i)
            s.stream_seen.add(i)
            if not ok:
                self.note(f"stream #{i} (message {msg}) DAMAGED: CRC mismatch, {len(data)} B, {p['parts']} parts")
            elif i % 50 == 0:
                self.note(f"stream #{i}: {self.stats['stream_ok']} ok, {self.stats['stream_bad']} damaged, "
                          f"{self.stats['stream_late']} arrived late")
            return
        if data.startswith(b"STREAM DONE n="):
            n = int(data[14:].split(b" ")[0])
            missing = sorted(set(range(1, n + 1)) - s.stream_seen)
            self.stats["stream_missing"] = len(missing)
            self.note(f"#{msg}: {data.decode()} | companion: {len(s.stream_seen)} of {n} received intact, "
                      f"{self.stats['stream_bad']} damaged, {self.stats['stream_late']} late, missing {missing[:10] or 'none'}")
            return
        long = check_long(data)
        if long is not None:
            self.stats["long_ok" if long[0] else "long_bad"] += 1
            self.note(f"#{msg} LONG {'ok' if long[0] else 'DAMAGED'}: {long[1]}, {p['parts']} parts in {now - p['first']:.1f} s")
        else:
            extra = f", {p['parts']} parts" if p["parts"] > 1 else ""
            self.note(f"#{msg} ({len(data)} B{extra}): {text[:80]}")

    def _debug(self, kind, body):
        repeat = _REPEATS.search(body)
        self.stats["debug"]["repeats" if repeat else kind.lower()] += 1
        label, echo = DEBUG_LABELS[kind], self._echo()
        if kind == "OUT":
            for line in body.split("\n"):
                self.note(f"[{label}] {line}", echo)
        else:
            self.note(f"[{label}] {body}", echo)
        if self.on_debug:
            self.on_debug(kind, body)

    def _parts_records(self, s, now, only_stale):
        """PARTS records for incomplete messages (oldest first); only_stale: just those quiet for parts_after seconds
        whose state was not reported yet"""
        out = []
        for msg in sorted(s.partial, key=lambda i: (i - s.ack) % WRAP)[:4]:
            p = s.partial[msg]
            bits = bitmap(p["parts"], p["got"])
            if only_stale and (now - p["last"] < self.parts_after or bits == p["reported"]):
                continue
            out.append((msg, bits))
        return out

    def _asks(self, s, now):
        """what a LAZY addon is asked for again (PARTS), at most every NACK_AGAIN seconds each: every id up to the latest
        known to have gone up that is not in (a partial one with the parts it has, one never seen with none), then the
        partial ones quiet for parts_after seconds (their last parts may be the lost ones)"""
        out, seen = [], set()
        span = (s.top - s.ack) % WRAP if s.base is not None and s.top is not None else 0
        if 0 < span <= NACK_SPAN:                   # top behind the ack (or far off): nothing is missing below it
            i = s.ack
            for _ in range(span):
                i = nxt(i)
                if i in s.received or now - s.nacked.get(i, -1e9) < NACK_AGAIN:
                    continue
                p = s.partial.get(i)
                out.append((i, bitmap(p["parts"], p["got"]) if p else ""))
                seen.add(i)
                if len(out) >= PARTS_MAX:
                    return out
        for msg, bits in self._parts_records(s, now, only_stale=True):
            if msg not in seen and now - s.nacked.get(msg, -1e9) >= NACK_AGAIN and len(out) < PARTS_MAX:
                out.append((msg, bits))
        return out

    def _sacks(self, s, now):
        """(id, every part's bit) for the messages in whole past a gap in the ack that has lasted SACK_AFTER seconds, at
        most every SACK_AGAIN seconds each: a LAZY addon then marks their parts in and shows them no more (PassAgain
        finds none). The cumulative ack cannot pass a message the addon has not shown yet, and without this it shows
        everything after it again every rto seconds; RUN results, which go first, could then fill the frame for good and
        keep that one message from ever going up (an addon before 0.9.9 got stuck so after a reload, with WuxianKit's
        answers coming in pieces). A gap that closes within SACK_AFTER (a RUN result that went before a print) costs
        no packet"""
        out = []
        for msg in sorted(s.beyond, key=lambda i: (i - s.ack) % WRAP):
            parts, since = s.beyond[msg]
            if now - since >= SACK_AFTER and now - s.sacked.get(msg, -1e9) >= SACK_AGAIN:
                out.append((msg, bitmap(parts, range(parts))))
                if len(out) >= PARTS_MAX:
                    break
        return out

    def _give_up(self, s, now):
        """the messages asked for ASK_MAX times with no part more of them coming in between (tick asks only while frames
        come), once the last ask has had its time: the link goes on without them. They count as in, the ack moves past
        them (soon: the addon then drops them) and a note says so; a RUN result among them never comes (the agent's call
        has timed out by then). One whose frames cannot be read (a big frame cut off at the screen's edge, say) would
        otherwise hold the ack, and be shown again, for good"""
        for msg, (n, _) in list(s.tries.items()):
            if n < ASK_MAX or now - s.nacked.get(msg, -1e9) < NACK_AGAIN or msg in s.received:
                continue
            p = s.partial.pop(msg, None)
            s.nacked.pop(msg, None)
            del s.tries[msg]
            s.remember(msg)
            s.advance()
            s.tidy()
            if s.ack != s.ack_sent and s.unacked_at is None:
                s.unacked_at = now
            s.ack_soon = True
            self.stats["given_up"] += 1
            have = f", {len(p['got'])} of its {p['parts']} parts in" if p else ", none of it in"
            self._tell("INFO", f"message {msg} of session {s.sid} given up after {n} asks with nothing more of it coming"
                               f"{have}: the link goes on without it")

    def _resend(self, records):
        """the records of slots the addon did not read that go out again: texts, commands, code and WELCOMEs, but not the
        pings (forgotten here): after an outage every heartbeat's ping would come back at once, each with the whole
        outage as its round trip, and the answers would hold up everything else the addon sends"""
        out = []
        for kind, data in records:
            if kind not in RESEND:
                continue
            if kind == MB.COMMAND and data.startswith(b"ping "):
                self.pings.pop(data[5:].decode("ascii", "replace"), None)
                continue
            if self._quiet((kind, data)):
                self.quiet_due = True               # not as it was: the next packet says the set as it is now
                continue
            out.append((kind, data))
        return out

    def _start_over(self, s, k):
        """the addon now reads from slot k, below every slot we wrote. At the first login in a new game process it
        reports the slot saved in the last process until it has read proc.ttf, then starts over at slot 1. Our slots
        from k up are unread: empty them (the addon would read them out of turn later), send their texts and commands
        again, and welcome the session again from slot k"""
        ahead_ = sorted(i for i in self.written if i >= k)
        lost = self._resend(r for i in ahead_ for r in self.written[i] if r[0] != MB.WELCOME)
        for i in ahead_:
            MB.clear_slot(self.addons, i)
            del self.written[i]
            self.written_at.pop(i, None)
            self.written_as.pop(i, None)
        self.note(f"the addon reads from slot {k} now, below the slots written so far: {len(ahead_)} unread slots emptied, "
                  f"writing from slot {k}, {len(lost)} texts / commands sent again")
        self.outbox = lost + self.outbox
        self.slot = k
        s.welcomed = False

    def _skipped(self, slots, why):
        """slots the addon went past without reading them: it names a slot whose packet kept failing its checks in its
        control frames (bad=), and the slot it reads may lie above the next one to write. The texts, commands and code
        those slots carried go out again, once (a slot sent again is forgotten here)"""
        lost, gone = [], []
        for i in slots:
            if i in self.written:
                lost += self._resend(self.written.pop(i))
                self.written_at.pop(i, None)
                self.written_as.pop(i, None)
                gone.append(i)
        if not gone:
            return
        self.stats["skipped"] += len(gone)
        self.note(f"the addon skipped slot{'s' if len(gone) > 1 else ''} {', '.join(map(str, gone))} ({why}): "
                  f"{len(lost)} texts / commands / code parts sent again")
        welcome = [r for r in lost if r[0] == MB.WELCOME][-1:]          # only the latest WELCOME is worth sending again
        lost = [r for r in lost if r[0] != MB.WELCOME]
        if welcome and not any(r[0] == MB.WELCOME for r in self.outbox):
            lost = welcome + lost
        self.outbox = lost + self.outbox
        self.last_rewind = self.clock()                 # the addon has just moved on: no rewind on top of this

    def _rewind(self, now):
        """the addon still waits on a slot stuck_after seconds after it got there and after we wrote it (reading one takes
        about a second): that slot was lost (emptied, say), so the slots from there are written again as they were: the
        same bytes, so that whatever the client has cached of them stays right; what waits goes into new slots after
        them. Only on a recent report: while data frames are up the addon shows few control frames, and an old slot
        number means nothing"""
        k = self.addon_slot
        w = self.written_at.get(k)
        if k is None or k >= self.slot or w is None or now - self.addon_slot_seen > 2.5:
            return
        if self.addon_slot_seen - max(w, self.addon_slot_since or w) < self.stuck_after:
            return                                      # it got there only lately, or its report predates the slot
        if self.last_rewind is not None and now - self.last_rewind < self.stuck_after:
            return
        again = [i for i in range(k, self.slot) if i in self.written and i in self.written_as]
        for i in again:
            sid, ack = self.written_as[i]
            MB.write_slot(self.addons, i, sid, ack, self.written[i])
        self.note(f"the addon still waits on slot {k} {now - w:.0f} s after it was written: writing again from slot {k} "
                  f"(up to {self.slot - 1}) as they were, {len(again)} slots")
        self.last_rewind = now

    def _drop_oversized(self):
        """a record no packet can carry would hold up everything behind it (and the empty packets written meanwhile use
        slots up): dropped and said"""
        for r in [r for r in self.outbox if len(r[1]) > MB.RECORD_MAX]:
            self.outbox.remove(r)
            self.stats["dropped_records"] += 1
            self._tell("RUN", f"a {MB.NAMES.get(r[0], r[0])} record of {len(r[1])} bytes was dropped: a mailbox packet "
                              f"carries {MB.RECORD_MAX} at most")

    def tick(self):
        now = self.clock()
        if self.reload_sent and now - self.reload_sent[0] > self.reload_wait:
            if not self.reload_later:                   # put off: the player answered, and the log says so
                self._reload_note(f"no reload {self.reload_wait:.0f} s after the command (the button was not clicked)")
            self.reload_sent, self.reload_later = None, False
        if self.link_up and now - self.last_frame > self.down_after:
            self.link_up, self.up_told = False, None
            self.note(f"link down: no frame for {self.down_after:.0f} s (covered, minimized, a loading screen, or the addon is off)")
        self._check_watch(now)
        self._quiet_poll(now)
        self._stand_by(now)
        s = self.sessions.get(self.current)
        if self.slot is None or s is None or not s.welcomed:
            return
        if not self.link_up:        # no frames: the addon is not reading now (the character screen, minimized, a long
            return                  # loading screen); packets written meanwhile would only use slots up and leave it a
                                    # backlog to read through when it is back. What waits goes out once frames come
        if self.up_told != self.current:
            self.up_told = self.current
            if self.on_up is not None:
                try:
                    self.on_up(self.current)
                except Exception as e:
                    self.note(f"link up, session {self.current}: {e!r}")
        self._rewind(now)
        self._drop_oversized()
        since = None if self.last_packet is None else now - self.last_packet
        if since is not None and since < 0:             # the clock was set back: count from now
            self.last_packet, since = now, 0.0
        free = since is None or since >= self.send_every
        if s.features >= LAZY:
            self._give_up(s, now)
            asks, sacks = self._asks(s, now), self._sacks(s, now)
            wait = self.ack_every if s.ack_soon else min(POUR_ACK, self.ack_lazy) if s.pour_soon else self.ack_lazy
            owed = s.ack != s.ack_sent and s.unacked_at is not None
            ack_due = owed and now - s.unacked_at >= wait
            ending = self._quiet_ack(s, now)
            ack_due = ack_due or (owed and ending)
            due = (free and (bool(self.outbox) or bool(asks) or bool(sacks) or ack_due)) or since is None or since >= s.hb
        else:
            asks, sacks, ending = self._parts_records(s, now, only_stale=False), [], False
            stale = self._parts_records(s, now, only_stale=True)
            due = (self.outbox and free) \
                or ((s.ack != s.ack_sent or stale) and (since is None or since >= self.ack_every)) \
                or since is None or since >= s.hb
        if not due:
            return
        if self.slot > self.pool:
            self._slots_check(now, s)               # full: said once
            return
        if s.online_at is not None and (self.last_ping is None or now - self.last_ping >= self.ping_every):
            self.pings = {i: t for i, t in self.pings.items() if now - t < PING_FORGET}
            self.ping_id += 1                       # rides along with a packet that is going out anyway
            self.last_ping = now
            self.pings[str(self.ping_id)] = now
            self.command(f"ping {self.ping_id}")
        records, size, asked, said = [], MB.HEAD.size + 4, [], []
        quiet = self._quiet_record(now)             # first in the packet: it is small, and the first of a session
        if quiet is not None:
            records.append(quiet)
            size += 3 + len(quiet[1])
        for msg, bits in asks:
            rec = (MB.PARTS, f"{msg}:{bits}".encode())
            if size + 3 + len(rec[1]) <= MB.MAX_PACKET:
                records.append(rec)
                size += 3 + len(rec[1])
                asked.append((msg, bits))
        for msg, bits in sacks:
            rec = (MB.PARTS, f"{msg}:{bits}".encode())
            if len(asked) + len(said) < PARTS_MAX and size + 3 + len(rec[1]) <= MB.MAX_PACKET:
                records.append(rec)
                size += 3 + len(rec[1])
                said.append(msg)
        stamp = self._stamp(now) if self.standing_by() and any(self._stamps(r) for r in self.outbox) else None
        if stamp is not None:                       # a request while the addon may end the session: it opens the next
            size += 3 + len(stamp[1])
        start = len(records)
        while self.outbox and size + 3 + len(self.outbox[0][1]) <= MB.MAX_PACKET:
            size += 3 + len(self.outbox[0][1])
            records.append(self.outbox.pop(0))
        if stamp is not None and any(self._stamps(r) for r in records[start:]):
            records.insert(start, stamp)
            self.stamped = (self.slot, now)
        if not records:
            records = [(MB.HEARTBEAT, f"t={int(now * 1000)}".encode())]
        try:
            n = MB.write_slot(self.addons, self.slot, s.sid, s.ack, records)
        except OSError as e:                        # held open past atomic_write's retries: the records wait for the next
            self.outbox = [r for r in records if r[0] not in (MB.HEARTBEAT, MB.PARTS) and not self._quiet(r)]                 + self.outbox
            self.quiet_due = self.quiet_due or quiet is not None
            self.last_packet = now
            self.note(f"could not write mailbox slot {self.slot} ({e}): its records wait for the next packet")
            return
        for msg, bits in asked:
            p = s.partial.get(msg)
            if p is not None:
                p["reported"] = bits
            s.nacked[msg] = now
            if s.features >= LAZY:                  # counted for _give_up: a part more since the last ask starts over
                n, before = s.tries.get(msg, (0, -1))
                got = len(p["got"]) if p is not None else 0
                s.tries[msg] = (n + 1 if got <= before else 1, got)
        self.stats["asked"] += len(asked) if s.features >= LAZY else 0
        for msg in said:
            s.sacked[msg] = now
        self.stats["sacked"] += len(said)
        if s.features >= LAZY and s.top is not None and any(not ahead(s.top, msg) for msg, _ in asked):
            self._missed(s, now)                    # a frame of a message that went up in whole was lost
        self.written[self.slot], self.written_at[self.slot] = records, now
        self.written_as[self.slot] = (s.sid, s.ack)
        if any(kind == MB.WELCOME for kind, _ in records):
            s.welcome_slot = self.slot
        s.ack_sent, s.unacked_at, s.ack_soon, s.pour_soon = s.ack, None, False, False
        if ending:
            s.quiet_for = s.busy_at                 # this quiet spell is acknowledged: prints after it wait
        self.stats["packets"] += 1
        self.stats["bytes"] += n
        self.stats["first_slot"] = self.stats["first_slot"] or self.slot
        self.stats["last_slot"] = self.slot
        for t, _ in records:
            self.stats["records"][MB.NAMES.get(t, str(t))] += 1
        self.slot += 1
        self.last_packet = now
        self.packet_times.append(now)
        self._prune_written()
        self._slots_check(now, s)

    def _slots_check(self, now, s=None):
        """after a packet: none left (the mailbox is full), or the agent told when SLOT_WARN slots are left, and when
        those left last SLOT_HOURS at the last hour's rate (once this process has packets enough to say: RATE_TRUST)"""
        left = self.pool - self.slot + 1
        if left <= 0:
            if not self.full:
                self.full = True
                self._tell("SLOTS", self._full_text())
            return
        rate = self.slot_rate(now, s)
        hours = left / rate / 3600
        times = tuple(self.packet_times)
        trusted = len(times) >= RATE_TRUST[1] and now - times[0] >= RATE_TRUST[0]
        due = {("left", n) for n in SLOT_WARN if left <= n}
        if trusted:
            due |= {("hours", h) for h in SLOT_HOURS if hours <= h}
        due -= self.slots_warned
        if due:
            self.slots_warned |= due
            self._tell("SLOTS", f"mailbox: {left} slots left in this game process (about {hours:.1f} h at "
                                f"{rate * 60:.1f} packets a minute, the last hour's rate); when they are gone, only a "
                                f"full restart of the game brings them back (the addon says so in the chat too)")

    def _full_text(self):
        return (f"mailbox full: all {self.pool} slots of this game process are used, nothing reaches the addon any more; "
                f"only a full restart of the game (not a /reload) makes them usable again")

    def _quiet_ack(self, s, now):
        """whether the session may end idle soon and the addon's own data have been quiet till ACK_BEFORE s before
        that, with no ack sent for this quiet spell yet: the ack goes now, so that the addon can end it on time"""
        if s.features < STANDBY or not self.standing_by() or s.busy_at is None or s.busy_at == s.quiet_for:
            return False
        idle = self._idle()
        return idle > 0 and now - s.busy_at >= max(0.5, idle - ACK_BEFORE)

    def slot_rate(self, now, s=None):
        """mailbox packets a second at the last hour's pace (RATE_SPAN of this game process, over RATE_MIN at least:
        a burst is not an hour's pace), at least the heartbeat's, or standing by the "here" packets' (the daemon's
        status asks from another thread: the times are copied first)"""
        s = s or self.sessions.get(self.current)
        floor = 1 / PRESENCE_EVERY if self.standing_by() else 1 / s.hb if s is not None else 1 / self.hb_every
        times = tuple(self.packet_times)
        recent = [t for t in times if 0 <= now - t <= RATE_SPAN]
        if len(recent) < 2:
            return floor
        return max(len(recent) / max(min(now - times[0], RATE_SPAN), RATE_MIN), floor)

    def slots_hours(self, now, s=None):
        """the hours the slots left last at slot_rate, or None while no slot is known (for the status)"""
        if self.slot is None:
            return None
        return max(0, self.pool - self.slot + 1) / self.slot_rate(now, s) / 3600

    def _prune_written(self):
        """slots the addon read long since: their records will not be needed again"""
        if len(self.written) <= WRITTEN_KEPT or self.addon_slot is None:
            return
        for i in sorted(self.written)[:len(self.written) - WRITTEN_KEPT]:
            if i < self.addon_slot - 64:
                del self.written[i]
                self.written_at.pop(i, None)
                self.written_as.pop(i, None)

    def _missed(self, s, now):
        """something that went up was asked for again: a session on the short display time goes to show_safe for good
        (a new WELCOME), unless the link or the session only just came up"""
        if s.show is None or s.show >= self.show_safe:
            return
        if self.up_since is None or now - self.up_since < STEADY or s.online_at is None or now - s.online_at < STEADY:
            return
        s.show = self.show_safe
        self.note(f"session {s.sid}: a frame shown {self.show_lazy} s was missed; frames stay up {self.show_safe} s from now on")
        self._welcome(s, now)

    def hold(self, seconds):
        """the daemon listens `seconds` more for what the game prints (try's window): the addon keeps the session that
        long (prints and errors do not ring the doorbell). Goes with the next packet, before the request it is for"""
        if self.standing_by() and seconds > 0:
            self.outbox.append((MB.COMMAND, f"hold {min(600, int(seconds + 0.999))}".encode()))

    def settings(self, always, idle=IDLE, by=()):
        """the daemon's settings: a session that never ends idle (always), or ends after idle s with nothing passing;
        by: the titles of the apps that keep it always (none: the settings themselves do). A session going on hears so
        (a new WELCOME)"""
        by = tuple(by)
        if (always, idle, by) == (self.always, self.idle, self.by):
            return
        if (always, idle) != (self.always, self.idle):
            self.always_tried = None
        self.always, self.idle, self.by = always, idle, by
        s = self.sessions.get(self.current)
        if s is not None and s.welcomed and s.features >= STANDBY:
            self._welcome(s, self.clock())

    def link_state(self):
        """what status says of the link: "online" (frames come), "standby" (the addon stands by: a call opens a session)
        or "offline" """
        if self.link_up:
            return "online"
        return "standby" if self.can_open() else "offline"

    def data_calls(self):
        """whether the addon of the current session takes data calls (CALL records: link features DATA, 0.9.7 on)"""
        s = self.sessions.get(self.current)
        return s is not None and s.features >= DATA

    def pours(self):
        """whether the addon of the current session pours the rest of a long answer (link features POUR, 0.9.13 on)"""
        s = self.sessions.get(self.current)
        return s is not None and s.features >= POUR

    def zipping(self):
        """whether the jobs for the current session go compressed (link features ZIP, 0.9.9 on), unless one could not
        be unpacked there"""
        s = self.sessions.get(self.current)
        return s is not None and s.features >= ZIP and not s.zip_off

    def reload_pending(self):
        """whether a reload button waits for the player: asked for, neither done nor put off, and not given up on"""
        return self.reload_sent is not None and not self.reload_later

    def reasons(self):
        """whether the addon of the current session shows why a reload is asked (link features ZIP, 0.9.9 on): an
        older one would take the reason for part of the nonce, and not ask"""
        s = self.sessions.get(self.current)
        return s is not None and s.features >= ZIP

    def mark(self):
        """(the current session, the latest message id received from it), or None: try waits until every message up to
        there is in (covered)"""
        s = self.sessions.get(self.current)
        return (s.sid, s.newest) if s is not None and s.newest is not None else None

    def covered(self, sid, msg):
        """whether every message of session sid up to msg is in"""
        s = self.sessions.get(sid)
        return s is not None and s.base is not None and not ahead(s.ack, msg)

    def report(self):
        rtts = sorted(self.rtts)
        return dict(
            stats=self.stats, events=list(self.events), pool=self.pool,
            quiet=dict(now=list(self.quiet) if self.quiet is not None else None,
                       told=list(self.quiet_told) if self.quiet_told is not None else None),
            ping=dict(n=len(rtts), min=rtts[0] if rtts else None, avg=round(sum(rtts) / len(rtts), 3) if rtts else None,
                      p50=rtts[len(rtts) // 2] if rtts else None, p95=rtts[int(0.95 * (len(rtts) - 1))] if rtts else None,
                      max=rtts[-1] if rtts else None, all=rtts),
            sessions=[dict(session=s.sid, version=s.version_text, hello_at=s.hello_at,
                           online_at=s.online_at,
                           handshake=round(s.online_at - s.hello_at, 3) if s.online_at and s.hello_at else None,
                           beats=s.beats, messages=len(s.messages), dups=s.dups, dup_parts=s.dup_parts, ack=s.ack,
                           base=s.base, incomplete=sorted(s.partial), features=s.features, show=s.show,
                           zip=s.features >= ZIP and not s.zip_off, pour=s.features >= POUR,
                           last=[dict(id=i, bytes=n, parts=k, text=t[:200]) for _, i, n, k, t in list(s.messages)[-5:]])
                      for s in self.sessions.values()])
