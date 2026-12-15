r"""The calls an extension makes, checked before they run (extension_check and extension_load): its Python sources are
read (ast; tests/ and what a package leaves out are not) for the `.call("<extension>.<name>", {...})` of an
`Extension(...)` it made, and each is held against the capabilities known: the game's WuxianKit's (its manifest, as the
daemon last read it: kit_manifest()), the game half in the extension's own addons/ (its Lua read here:
Kit:Extension("id") and ext:See / Keep / Point / Say / Do with their args, ext:Event and ext:Emit for the topics), and
the other local extensions (as they described themselves). Every finding is a warning (manifest.problem): nothing here
keeps an extension from loading.

    calls      a capability nobody has; an argument it does not declare; one it needs that the call leaves out; a
               literal value of another type, or a word its enumeration does not have ("resume" for "go|pause|stop").
               Where the table is not whole (the game is not online), what could not be checked is said in one
               warning, never reported as missing
    polls      a loop that calls the game and waits less than POLL_UNDER seconds a round, the calls and sleeps
               written in the loop (a while loop's condition too) or in a function of the file it calls directly (one
               level); a while loop that waits nowhere waits 0 s; a for loop whose rounds are known only when it
               calls the game more than POLL_MOST times in all, one whose rounds are not known only when it sleeps:
               each call takes one of the game's mailbox slots (MAILBOX a game process), so the game half should Emit
               and the extension hear
    hears      bus:<x>.<topic> (the description's hears [{entry, when?}] when it has them, and the @ext.on("...") of
               the sources) for a topic the game's extension x does not declare; bus:<x>.<prefix>.* when it declares
               no topic that starts so
    commands   an argument named like a command (ENUM_NAMES) declared as a bare "string": in the extension's own Lua
               where it is declared, in the game's table at the first call of the capability
    lab        (a preview) what is a lab module's and not declared: a call of lab.<module>.<name> or a hear of
               state:<path> (the module state's) without the module in the manifest's lab; WuxianKit:Lab("<module>")
               in an addon's Lua without it in that addon's .toc (## X-Wuxian-Lab). And, when the game's modules are
               known (kit.lab.list, as the daemon last read it), each declared module the game does not give now: off,
               older than declared, or not there. Each module is said once. A manifest that declares lab or hears
               state:<path> without requires.workshop LAB_WORKSHOP or later: older workshops do not know lab, take
               hear entries in lowercase only and have no wuxiankit.lab, so it may not start there (said once)

changed() tells extension_load what changed since the extension was last loaded (or registered): its files by their
SHA-256 (as a package takes them: pack.kept) and its capabilities by kind, doc and args. What it compares with is kept
in <state>\extensions\<id>\SNAPSHOT. Standard library only.
"""
import ast
import hashlib
import json
import math
import os
import re
import time
from pathlib import Path

from ..core.mailbox import POOL as MAILBOX_POOL
from . import manifest as M
from . import pack as K
from .validate import (LAB_FIELD, LAB_ID, LAB_PREFIX, hear_problem, json_type, lab_hear_module, lab_module, lab_unmet,
                       lab_unmet_text, parse_spec, problem)

SNAPSHOT = "files.json"            # what changed() compares with, in the extension's state folder
LIST_MOST = 20                     # entries of one list of changed at most (counts gives the whole number)
POLL_UNDER = 2.0                   # seconds: a loop that calls the game and waits less a round is a poll
POLL_MOST = 200                    # calls to the game in all of a for loop whose rounds are known: no more is no poll
WAITS = ("sleep", "wait", "wait_for", "get", "join", "recv", "recv_into", "recvfrom", "accept", "select", "input",
         "read", "readline", "result", "acquire", "events")   # calls that may wait (waits): sleep, Event.wait, Queue.get…
MAILBOX = MAILBOX_POOL             # mailbox slots of one game process: one call to the game takes one
SOURCE_MOST = 1 << 20              # bytes of a Python or Lua file read at most
SOURCES_MOST = 400                 # files of each kind read at most
NUMBER_DEPTH = 50                  # levels of an expression number() reads at most
ROUNDS_MOST = 1 << 31              # rounds of a for loop counted at most (more: not known)
CHECK_SECONDS = 3.0                # seconds the checks of one extension may take
ENUM_NAMES = ("cmd", "command", "mode", "action", "op")
LUA_KINDS = {"See": "see", "Keep": "keep", "Point": "point", "Say": "say", "Do": "do"}
UNKNOWN = object()                 # a value the source does not give as a literal
OFFLINE = ("the game is not online", "start the game (in the world), then run extension_check again")
NO_TABLE = ("the game's WuxianKit table is not known yet", "run extension_check again in a minute")
NOT_DESCRIBED = ("this extension did not describe itself (its start failed)", "fix its start first")
LAB_SWITCH = "only the player switches a lab module on, in the game (/wk, the page 实验室)"
LAB_WORKSHOP = "0.10.4"            # the first 无限工坊 that knows lab, hears state:<Path> and has wuxiankit.lab


# --- what is known ---------------------------------------------------------------------------------------------------

def arg_specs(args):
    """{name: parsed spec} of a declaration's args (a Lua table may come as []); None when they are not known"""
    if args is None:
        return None
    if isinstance(args, list):
        args = {}
    if not isinstance(args, dict):
        return None
    out = {}
    for name, spec in args.items():
        try:
            out[name] = parse_spec(spec)
        except ValueError:                         # a spec that cannot be read: the manifest's checks say so
            continue
    return out


class Known:
    """the capabilities and event topics of one extension, and where they were read (game, addons, local, own): caps
    {cap id: {kind, args, at?}} (None: not known; args None: not known), topics a set (None: not known)"""

    def __init__(self, eid, where, caps=None, topics=None):
        self.eid, self.where, self.caps, self.topics = eid, where, caps, topics
        self.dynamic = False                                # (addons) it declares capabilities by names not written
        self.dynamic_topics = False                         # out, or events: it has more than could be read


def game_known(manifest):
    """{id: Known} of the game's WuxianKit manifest"""
    out = {}
    for ext in (manifest or {}).get("extensions") or []:
        if not isinstance(ext, dict) or not isinstance(ext.get("id"), str):
            continue
        caps = {c["id"]: dict(kind=c.get("kind"), args=c.get("args") if c.get("args") is not None else {},
                              proposes=bool(c.get("proposes")), doc=c.get("doc"))
                for c in ext.get("capabilities") or [] if isinstance(c, dict) and isinstance(c.get("id"), str)}
        topics = {v["topic"] for v in ext.get("events") or []
                  if isinstance(v, dict) and isinstance(v.get("topic"), str)}
        out[ext["id"]] = Known(ext["id"], "game", caps, topics)
    return out


def described_caps(described):
    """{cap id: {kind, args}} of a local extension's description, None when there is none"""
    if not isinstance(described, dict):
        return None
    return {c["id"]: dict(kind=c.get("kind"), args=c.get("args") or {})
            for c in described.get("capabilities") or [] if isinstance(c, dict) and isinstance(c.get("id"), str)}


def local_known(entries, own):
    """{id: Known} of the registered local extensions but `own` (caps None: one that has not described itself yet)"""
    return {e["id"]: Known(e["id"], "local", described_caps(e.get("described")))
            for e in entries or [] if isinstance(e, dict) and isinstance(e.get("id"), str) and e["id"] != own}


def own_known(eid, described):
    """the Known of the extension itself, by its own description (caps None when it has none)"""
    return Known(eid, "own", described_caps(described))


# --- the game half's Lua ---------------------------------------------------------------------------------------------

LUA_OPEN = re.compile(r"\[(=*)\[")
LUA_AT = re.compile(r"""
    (?P<str>"(?:\\.|[^"\\\n])*"|'(?:\\.|[^'\\\n])*')
  | (?P<name>[A-Za-z_][A-Za-z0-9_]*)
  | (?P<num>\d+(?:\.\d+)?)
  | (?P<punct>\.\.\.|\.\.|==|~=|<=|>=|[^\s])
""", re.X)
BLANK = re.compile(r"\s+")
CLOSES = {"{": "}", "(": ")", "[": "]"}


class TimeUp(Exception):
    """the checks took longer than they may (problems' seconds)"""


def due(deadline):
    if deadline is not None and time.monotonic() > deadline:
        raise TimeUp()


def lua_tokens(text, deadline=None):
    """[(kind, value, line)] of a Lua source: names, strings (their text, escapes kept as written), numbers and
    punctuation; comments left out. A long bracket ([[ or --[[, with or without =) that is never closed is read as
    one character of punctuation (a comment: to the end of its line), and one of its level is not looked for again:
    the time is linear in the text"""
    out, line, at, i, n = [], 1, 0, 0, len(text)
    unclosed = set()                                        # levels of a long bracket with no end after some point
    while i < n:
        if len(out) % 4096 == 0:
            due(deadline)
        blank = BLANK.match(text, i)
        if blank:
            i = blank.end()
            continue
        line += text.count("\n", at, i)
        at = i
        comment = text.startswith("--", i)
        start = i + 2 if comment else i
        opened = LUA_OPEN.match(text, start) if start < n and text[start] == "[" else None
        if opened is not None:
            level = len(opened.group(1))
            end = -1 if level in unclosed else text.find("]" + "=" * level + "]", opened.end())
            if end < 0:
                unclosed.add(level)
            else:
                if not comment:
                    body = text[opened.end():end]
                    out.append(("str", body[1:] if body.startswith("\n") else body, line))
                i = end + level + 2
                continue
        if comment:
            stop = text.find("\n", i)
            i = n if stop < 0 else stop
            continue
        m = LUA_AT.match(text, i)
        kind = m.lastgroup
        value = m.group()[1:-1] if kind == "str" else m.group()
        out.append((kind, value, line))
        i = m.end()
    return out


def lua_matches(toks):
    """{index of an opening { ( [: index of the one that closes it}; one never closed: the last token's"""
    out, stacks = {}, {o: [] for o in CLOSES}
    shut = {c: o for o, c in CLOSES.items()}
    for j, (kind, value, _) in enumerate(toks):
        if kind != "punct":
            continue
        if value in CLOSES:
            stacks[value].append(j)
        elif value in shut and stacks[shut[value]]:
            out[stacks[shut[value]].pop()] = j
    for stack in stacks.values():
        for j in stack:
            out[j] = len(toks) - 1
    return out


def lua_fields(toks, i, j, matches):
    """{key: (index of its value's first token)} of the fields at the top of the table toks[i..j] ({ ... }); a
    bracket inside is passed over whole"""
    out, k = {}, i + 1
    while k < j:
        kind, value, _ = toks[k]
        if kind == "punct" and value in CLOSES:
            if value == "[" and k + 3 < j and toks[k + 1][0] == "str" and toks[k + 2][1] == "]" \
                    and toks[k + 3][1] == "=":
                out[toks[k + 1][1]] = k + 4
                k += 4
                continue
            k = max(matches.get(k, k), k) + 1
            continue
        if kind == "name" and k + 1 < j and toks[k + 1][1] == "=" and (k == i + 1 or toks[k - 1][1] in (",", ";")):
            out[value] = k + 2
        k += 1
    return out


def lua_args(toks, k, j, matches):
    """{name: spec} of an args table at toks[k], None when it is no table of strings written out"""
    if k >= j or toks[k][1] != "{":
        return None
    end = matches.get(k, len(toks) - 1)
    out = {}
    for name, v in lua_fields(toks, k, end, matches).items():
        if toks[v][0] != "str":
            return None
        out[name] = toks[v][1]
    return out


def lua_known(folder, addons, deadline=None, failed=None, labs=None):
    """({id: Known} of the WuxianKit extensions the addons in addons/ declare, [(where, cap id, arg name, spec)] of
    their declared args) as read from their Lua; where: the file's path relative to the extension's folder and the
    line. A Known's dynamic (dynamic_topics): it declares a capability (an event) under a name that is not written out
    (a variable, a loop), so what it has is more than what was read. A file that cannot be read is left out, and
    appended to failed as (its path, the exception) when given. labs: when given, every <x>:Lab("<module>") the Lua
    writes out is appended to it as (the file's path, the line, the module)"""
    out, decls, files = {}, [], []
    for name in addons or []:
        base = Path(folder) / M.ADDONS_DIR / name
        if base.is_dir():
            files += sorted(p for p in base.rglob("*.lua") if p.is_file())
    parsed = []
    for path in files[:SOURCES_MOST]:
        due(deadline)
        rel = path.relative_to(folder).as_posix()
        try:
            if path.stat().st_size > SOURCE_MOST:
                continue
            parsed.append((rel, lua_tokens(path.read_text(encoding="utf-8-sig", errors="replace"), deadline)))
        except OSError:
            continue
        except TimeUp:
            raise
        except Exception as e:
            if failed is not None:
                failed.append((rel, e))
    binds, all_ids = [], []
    for rel, toks in parsed:                                # every Kit:Extension("id"), and what it is bound to
        bound = {}
        for i in range(len(toks) - 3):
            if i % 4096 == 0:
                due(deadline)
            if labs is not None and toks[i][:2] == ("punct", ":") and toks[i + 1][:2] == ("name", "Lab") \
                    and toks[i + 2][1] == "(" and toks[i + 3][0] == "str" and LAB_ID.match(toks[i + 3][1]):
                labs.append((rel, toks[i + 3][2], toks[i + 3][1]))
            if not (toks[i][:2] == ("punct", ":") and toks[i + 1][:2] == ("name", "Extension") and
                    toks[i + 2][1] == "(" and toks[i + 3][0] == "str"):
                continue
            if toks[i + 3][1] not in all_ids:
                all_ids.append(toks[i + 3][1])
            k = i - 1                                       # back over Kit / WuxianKit / ns.Kit
            while k > 0 and (toks[k][0] == "name" or toks[k][1] == "."):
                k -= 1
            if k >= 1 and toks[k][1] == "=" and toks[k - 1][0] == "name":
                bound[toks[k - 1][1]] = toks[i + 3][1]
        binds.append(bound)
    anywhere = {}                                           # a name bound in one file (ext, P.ext) in all of them
    for bound in binds:
        for var, eid in bound.items():
            anywhere.setdefault(var, eid)
    for (rel, toks), own in zip(parsed, binds):
        due(deadline)
        matches = lua_matches(toks)
        bound = dict(anywhere, **own)
        ids = set(own.values()) or (set(all_ids) if len(all_ids) == 1 else set())
        if len(ids) == 1:                                   # self in its functions is that extension
            bound.setdefault("self", next(iter(ids)))
        for i in range(1, len(toks) - 3):
            if i % 4096 == 0:
                due(deadline)
            if not (toks[i][:2] == ("punct", ":") and toks[i - 1][0] == "name" and toks[i + 2][1] == "("):
                continue
            var, method, word, line = toks[i - 1][1], toks[i + 1][1], toks[i + 3][1], toks[i + 3][2]
            eid = bound.get(var)
            if eid is None or method not in LUA_KINDS and method not in ("Event", "Emit"):
                continue
            known = out.setdefault(eid, Known(eid, "addons", {}, set()))
            if toks[i + 3][0] != "str":                     # a name not written out: more than can be read here
                if method in LUA_KINDS:
                    known.dynamic = True
                else:
                    known.dynamic_topics = True
                continue
            if method in ("Event", "Emit"):
                known.topics.add(f"{eid}.{word}")
                continue
            cap, args = f"{eid}.{word}", {}
            if i + 5 < len(toks) and toks[i + 4][1] == "," and toks[i + 5][1] == "{":
                end = matches.get(i + 5, len(toks) - 1)
                fields = lua_fields(toks, i + 5, end, matches)
                args = lua_args(toks, fields["args"], end, matches) if "args" in fields else {}
            elif i + 4 < len(toks) and toks[i + 4][1] != ")":
                args = None                                 # a spec made elsewhere: its args are not known here
            known.caps[cap] = dict(kind=LUA_KINDS[method], args=args, at=f"{rel}:{line}")
            for aname, spec in (args or {}).items():
                decls.append((f"{rel}:{line}", cap, aname, spec))
    for eid in all_ids:                                     # declared, with nothing read of it yet
        out.setdefault(eid, Known(eid, "addons", {}, set()))
    return out, decls


def commandlike(aname, spec):
    """whether an argument is named like a command (ENUM_NAMES, or one of them after _) and declared a bare string"""
    low = aname.lower() if isinstance(aname, str) else ""
    return spec in ("string", "string?") and (low in ENUM_NAMES or low.endswith(tuple("_" + n for n in ENUM_NAMES)))


def doc_words(doc, aname):
    """the words a capability's doc gives an argument ({cmd: stop|pause|resume}), else any a|b|c it has; []"""
    doc = doc if isinstance(doc, str) else ""
    words = r"([A-Za-z_][\w-]*(?:\s*\|\s*[A-Za-z_][\w-]*)+)"
    m = re.search(rf"\b{re.escape(aname)}\b[\"']?\s*[:=]\s*[\"']?{words}", doc) or re.search(words, doc)
    return [w.strip() for w in m.group(1).split("|")] if m else []


def enum_problems(decls):
    """the args of the extension's own Lua named like a command and declared as a bare string"""
    out = []
    for at, cap, aname, spec in decls:
        if commandlike(aname, spec):
            out.append(problem(
                "warning", f"{at}: {cap} args.{aname}",
                f"{aname} is declared as a bare \"string\": any word passes, also one the code does not handle, and "
                f"the call then does nothing",
                f"write the words it takes as an enumeration ({aname} = \"go|pause|stop"
                f"{'?' if spec.endswith('?') else ''}\"): WuxianKit refuses any other word at the call, and "
                f"extension_check sees a wrong one in the code"))
    return out


# --- the Python sources ----------------------------------------------------------------------------------------------

def python_files(folder, m):
    """[(path relative to the folder, Path)] of the extension's Python sources a package takes, but tests/ and
    addons/"""
    try:
        files, _ = K.kept(folder, (m.get("pack") or {}).get("exclude") or ())
    except OSError:
        return []
    out = [(rel, p) for rel, p in files if rel.lower().endswith(".py")
           and not rel.lower().startswith(("tests/", M.ADDONS_DIR + "/"))]
    return out[:SOURCES_MOST]


def dotted(node):
    """a.b.c of a Name or Attribute chain, else None"""
    parts = []
    while isinstance(node, ast.Attribute):
        parts.append(node.attr)
        node = node.value
    if isinstance(node, ast.Name):
        parts.append(node.id)
        return ".".join(reversed(parts))
    return None


class Source:
    """one Python file read: its Extension objects (exts: the dotted names bound to Extension(...)), its calls of
    them (calls: [(node, the capability when written as a literal, else None; the args node or None)]), its
    module-level number constants (numbers) and the hear entries of its ext.on("...") (hears: [(entry, line)])"""

    def __init__(self, rel, tree):
        self.rel, self.tree = rel, tree
        classes, modules = {"Extension"}, {"wuxiankit"}
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom) and node.module == "wuxiankit":
                classes |= {a.asname or a.name for a in node.names if a.name == "Extension"}
            elif isinstance(node, ast.Import):
                modules |= {a.asname or a.name for a in node.names if a.name == "wuxiankit"}
        made = {*classes, *(f"{mod}.Extension" for mod in modules)}
        self.exts = set()
        for node in ast.walk(tree):
            value = getattr(node, "value", None)
            if isinstance(node, (ast.Assign, ast.AnnAssign)) and isinstance(value, ast.Call) \
                    and dotted(value.func) in made:
                for target in (node.targets if isinstance(node, ast.Assign) else [node.target]):
                    if dotted(target):
                        self.exts.add(dotted(target))
        self.numbers, self.lengths = {}, {}                 # module-level NAME = <number>, NAME = [literal ...]
        for node in tree.body:
            if isinstance(node, ast.Assign) and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name):
                v = number(node.value, {})
                if v is not None:
                    self.numbers[node.targets[0].id] = v
                elif isinstance(node.value, (ast.List, ast.Tuple, ast.Set)) \
                        and not any(isinstance(e, ast.Starred) for e in node.value.elts):
                    self.lengths[node.targets[0].id] = len(node.value.elts)
        self.calls, self.hears = [], []
        for node in ast.walk(tree):
            if not (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
                    and dotted(node.func.value) in self.exts):
                continue
            if node.func.attr == "call":
                cap = arg_of(node, 0, "cap")
                args = arg_of(node, 1, "args")
                literal = cap.value if isinstance(cap, ast.Constant) and isinstance(cap.value, str) else None
                self.calls.append((node, literal, args))
            elif node.func.attr == "on":
                entry = arg_of(node, 0, "entry")
                if isinstance(entry, ast.Constant) and isinstance(entry.value, str):
                    self.hears.append((entry.value, node.lineno))

    def at(self, node):
        return f"{self.rel}:{node.lineno}"


def arg_of(call, i, name):
    """a call's argument by position or keyword, None when not given"""
    if len(call.args) > i and not any(isinstance(a, ast.Starred) for a in call.args[:i + 1]):
        return call.args[i]
    return next((k.value for k in call.keywords if k.arg == name), None)


def number(node, names, depth=0):
    """the smallest number of seconds an expression can be, when the source writes it out: a finite number, a module
    constant, + - * / of those, either branch of `a if c else b`; None otherwise (also past NUMBER_DEPTH levels)"""
    if depth > NUMBER_DEPTH:
        return None
    if isinstance(node, ast.Constant) and isinstance(node.value, (int, float)) and not isinstance(node.value, bool):
        try:
            value = float(node.value)
        except OverflowError:                               # an integer no float holds
            return None
        return value if math.isfinite(value) else None
    if isinstance(node, ast.Name):
        return names.get(node.id)
    if isinstance(node, ast.IfExp):
        both = [v for v in (number(node.body, names, depth + 1), number(node.orelse, names, depth + 1))
                if v is not None]
        return min(both) if both else None
    if isinstance(node, ast.BinOp) and isinstance(node.op, (ast.Add, ast.Sub, ast.Mult, ast.Div)):
        a, b = number(node.left, names, depth + 1), number(node.right, names, depth + 1)
        if a is None or b is None:
            return None
        if isinstance(node.op, ast.Div):
            value = a / b if b else None
        else:
            value = a + b if isinstance(node.op, ast.Add) else a - b if isinstance(node.op, ast.Sub) else a * b
        return value if value is not None and math.isfinite(value) else None
    return None


def literal_type(node):
    """(JSON type, value) of an argument written as a literal: value UNKNOWN when only its type is written (an
    f-string, a list); (None, UNKNOWN) when the source does not say"""
    if isinstance(node, ast.Constant):
        return json_type(node.value), node.value
    if isinstance(node, ast.JoinedStr):
        return "string", UNKNOWN
    if isinstance(node, (ast.Dict, ast.List, ast.Tuple, ast.Set, ast.DictComp, ast.ListComp)):
        return "table", UNKNOWN
    if isinstance(node, ast.UnaryOp) and isinstance(node.op, ast.USub) and isinstance(node.operand, ast.Constant) \
            and json_type(node.operand.value) == "number":
        return "number", -node.operand.value
    return None, UNKNOWN


def lexical(nodes):
    """every node under these, not into functions, lambdas or classes defined there"""
    defs = (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda, ast.ClassDef)
    stack = [n for n in nodes if not isinstance(n, defs)]
    while stack:
        node = stack.pop()
        yield node
        stack += [child for child in ast.iter_child_nodes(node) if not isinstance(child, defs)]


def sleep_of(node, src):
    """the seconds a call sleeps or waits, when it is time.sleep(x), sleep(x), <x>.sleep(x) or <event>.wait(x) with x
    written out; else None. A wait with a time limit written out counts as that long (at most that long: a round of a
    loop that waits so is that short when nothing comes): <queue>.get(timeout=x) or .get(<flag>, x),
    <lock>.acquire(timeout=x) or .acquire(<flag>, x), <future>.result(x), <thread>.join(x), wait_for(aw, x); not
    dict.get(key, default)"""
    if not isinstance(node, ast.Call):
        return None
    name = node.func.attr if isinstance(node.func, ast.Attribute) else node.func.id if isinstance(node.func, ast.Name) \
        else None
    method = isinstance(node.func, ast.Attribute)
    if name == "sleep":
        x = arg_of(node, 0, "seconds") or arg_of(node, 0, "secs")
    elif name in ("wait", "result", "join") and method:
        x = arg_of(node, 0, "timeout")
    elif name in ("get", "acquire") and method:
        x = arg_of(node, 1, "timeout")
        if len(node.args) > 1 and not (isinstance(node.args[0], ast.Constant) and isinstance(node.args[0].value, bool)):
            return None                                     # dict.get(key, default)
    elif name == "wait_for":
        x = arg_of(node, 1, "timeout")
    else:
        return None
    return None if x is None else number(x, src.numbers)


# --- the checks ------------------------------------------------------------------------------------------------------

def call_problems(src, node, cap, args, table, game=None):
    """what is wrong with one call whose capability was found: its kind, and its literal arguments against the
    declaration ({kind, args, doc?}). game: for a capability of the game's table, the set of those whose command-like
    bare-string arguments were said already (each is said once, at its first call)"""
    out, at = [], f"{src.at(node)}: {cap}"
    kind = "do" if table.get("proposes") else table.get("kind")
    if kind in ("say", "do"):
        out.append(problem("warning", at, f"{cap} is a {kind} capability (a proposal the player confirms): ext.call "
                                          f"refuses it (not_allowed)",
                           "ext.call reaches see, keep and point capabilities; a proposal is the agent's to make"))
        return out
    specs = arg_specs(table.get("args"))
    if specs is None:
        return out
    if game is not None and cap not in game:                # the game's table: a command it takes any word for
        game.add(cap)
        for aname, spec in sorted(specs.items()):
            if commandlike(aname, spec["text"]):
                words = doc_words(table.get("doc"), aname)
                named = f" (its doc names {', '.join(words)})" if words else ""
                out.append(problem(
                    "warning", f"{src.at(node)}: {cap} args.{aname}",
                    f"{cap}: {aname} is a bare \"string\" in the game's table: it takes any word, and a word the code "
                    f"does not handle silently does nothing{named}",
                    f"pass only a word {cap} handles; its author should declare {aname} as an enumeration "
                    f"(\"{'|'.join(words) or 'go|pause|stop'}{'?' if spec['optional'] else ''}\"), then WuxianKit "
                    f"refuses any other at the call"))
    if args is None:
        given, whole = {}, True
    elif isinstance(args, ast.Dict):
        given, whole = {}, True
        for k, v in zip(args.keys, args.values):
            if k is None:                                   # **more: what else comes is not known
                whole = False
            elif isinstance(k, ast.Constant) and isinstance(k.value, str):
                given[k.value] = v
            else:
                whole = False
    elif isinstance(args, ast.Constant) and args.value is None:
        given, whole = {}, True
    else:
        return out                                          # args made elsewhere: nothing to read here
    takes = ", ".join(f"{n} ({s['text']})" for n, s in sorted(specs.items())) or "no arguments"
    where = f" ({table['at']})" if table.get("at") else ""
    refused = "the call is refused (bad_args)"
    for name, v in given.items():
        if isinstance(v, ast.Constant) and v.value is None:
            continue                                        # null counts as left out
        spec = specs.get(name)
        if spec is None:
            if whole:
                out.append(problem("warning", at, f"{cap} takes no argument {name} (it takes {takes}{where}): "
                                                  f"{refused}", f"leave {name} out, or declare it in {cap}'s args"))
            continue
        got, value = literal_type(v)
        if got is None:
            continue
        if "types" in spec:
            if "any" not in spec["types"] and got not in spec["types"]:
                out.append(problem("warning", at, f"{cap}: {name} is a {' or '.join(spec['types'])}, not a {got}"
                                                  f"{where}: {refused}", f"pass {name} as a {spec['types'][0]}"))
        elif got != "string" or (value is not UNKNOWN and value not in spec["enum"]):
            shown = json.dumps(value, ensure_ascii=False, default=str) if value is not UNKNOWN else f"a {got}"
            out.append(problem("warning", at, f"{cap}: {name} is one of {'|'.join(spec['enum'])}, not {shown}{where}: "
                                              f"{refused}",
                               f"pass one of {', '.join(spec['enum'])}, or add the word to the declaration (and what "
                               f"the capability does with it)"))
    if whole:
        for name, spec in sorted(specs.items()):
            if not spec["optional"] and (name not in given or
                                         isinstance(given[name], ast.Constant) and given[name].value is None):
                out.append(problem("warning", at, f"{cap}: {name} is missing ({spec['text']}{where}): {refused}",
                                   f"pass {name}"))
    return out


def problems(m, described=None, *, kit=None, online=False, entries=(), seconds=CHECK_SECONDS, lab=None):
    """the warnings of the extension's calls, polls and hears (see the module's text), of its own Lua's command
    arguments and of the lab modules it uses. m: its manifest (check_manifest); described: its own description when
    known; kit: the game's WuxianKit manifest known now (None: none), online: whether the game is online now (else kit
    is the one saved when it was); entries: the registry's entries (the other local extensions); lab: the game's lab
    modules as the daemon last read them (validate.lab_modules' rows; None: not known). A file that cannot be read
    for them is one warning, the others are checked; checks that take more than `seconds` stop there, with a warning
    that says so"""
    out = []
    try:
        checked(m, described, kit, online, entries, time.monotonic() + seconds if seconds else None, out, lab)
    except TimeUp:
        out.append(problem("warning", "calls", f"not finished: the checks of the calls took more than {seconds:g} s, "
                                               f"the warnings before this one are what they found until then",
                           "keep big or generated files out of the extension folder (the manifest's pack.exclude "
                           "leaves them out), and only the game half's own files in addons/"))
    return out


def merged(x, lua, game, online):
    """the Known of an extension in the game, of its table and of this extension's addons/ Lua together: their
    capabilities (where both have one, the game's while it is online, else the Lua's, which is the newer) and their
    topics; where "game" while the game's table is in force, else "addons" (or "game" for a saved table alone)"""
    lk, gk = lua.get(x), game.get(x)
    if lk is None or gk is None:
        return lk or gk
    caps = {}
    for k in ((lk, gk) if online else (gk, lk)):
        caps.update({c: dict(t, origin=k.where) for c, t in (k.caps or {}).items()})
    out = Known(x, "game" if online else "addons", caps, set(lk.topics or ()) | set(gk.topics or ()))
    out.dynamic, out.dynamic_topics = lk.dynamic, lk.dynamic_topics
    return out


def unreadable(rel, e):
    return problem("warning", rel, f"not checked for its calls: reading it failed ({type(e).__name__}); the other "
                                   f"files were checked", "")


def lab_lua_problems(folder, addons, labs, deadline=None):
    """the <x>:Lab("<module>") of an addon's Lua (lua_known's labs) whose module that addon's .toc does not declare:
    one warning for each addon and module, at the first place"""
    out, tocs, said = [], {}, set()
    names = {name.lower(): name for name in addons or ()}
    for n, (rel, line, module) in enumerate(labs):
        if n % 4096 == 0:
            due(deadline)
        parts = rel.split("/")
        name = names.get(parts[1].lower()) if len(parts) > 2 else None
        if name is None or (name, module) in said:
            continue
        said.add((name, module))
        if name not in tocs:
            tocs[name] = M.addon_lab(folder, name)
        if module in tocs[name]:
            continue
        has = ", ".join(f"{k} {v}" for k, v in sorted(tocs[name].items()))
        out.append(problem(
            "warning", f"{rel}:{line}: Lab(\"{module}\")",
            f"{name} uses the lab module {module} (a preview), which its .toc does not declare"
            + (f" (it declares {has})" if has else ""),
            f"write ## {LAB_FIELD}: {', '.join(x for x in (has, f'{module} 1') if x)} in {name}'s .toc (each "
            f"module and the lowest version of it the addon works with): WuxianKit then says on the extension's "
            f"row when the module is off. WuxianKit:Lab answers nil while it is: the code handles that"))
    return out


def lab_unmet_problems(m, modules):
    """each lab module the extension declares (its manifest's lab, its addons' .toc) that the game does not give now
    (validate.lab_unmet): one warning a module; [] while the game's modules are not known"""
    if modules is None:
        return []
    out, said = [], set()
    declared = [(f"{M.MANIFEST}: lab", m.get("lab") or {})]
    declared += [(f"{M.ADDONS_DIR}/{name}: {LAB_FIELD}", M.addon_lab(m["folder"], name))
                 for name in m.get("addons") or ()]
    for where, lab in declared:
        for u in lab_unmet(lab, modules):
            if u["id"] in said:
                continue
            said.add(u["id"])
            out.append(problem(
                "warning", f"{where}.{u['id']}" if where.startswith(M.MANIFEST) else f"{where} {u['id']}",
                f"{m['id']} {lab_unmet_text(u)} (the game's WuxianKit as it was last read)",
                ("tell the player; " if u["why"] == "off" else "the player updates WuxianKit; ")
                + "until then WuxianKit:Lab answers nil and a call of its capabilities is refused: the code handles "
                  "that"))
    return out


def lab_known(game):
    """the Known of the lab modules' capabilities in the game's table (lab.<module>.<name>, whichever extension of
    the table lists them); None when it has none"""
    caps = {}
    for k in game.values():
        caps.update({c: t for c, t in (k.caps or {}).items() if lab_module(c)})
    return Known(LAB_PREFIX, "game", caps, set()) if caps else None


def lab_undeclared(where, what, module):
    """the warning of a use of a lab module (what: a sentence's start) the manifest's lab does not name"""
    return problem("warning", where, f"{what} the lab module {module} (a preview), which the manifest does not "
                                     f"declare",
                   f"add \"lab\": {{\"{module}\": 1}} to {M.MANIFEST} (the module and the lowest version of it the "
                   f"extension works with): the workshop then says when the module is off. {LAB_SWITCH}")


def lab_missing(src, node, cap, module, modules):
    """the warning of a call of a lab module's capability the game's table (online now) does not have"""
    row = next((r for r in modules or () if r.get("id") == module), None)
    name = cap.split(".", 2)[2]
    if modules is not None and row is None:
        why = f"the game's WuxianKit has no lab module {module}"
    elif row is not None and row.get("on"):
        why = f"the lab module {module} is on and has no capability {name}"
    else:
        why = f"the lab module {module} is off{'' if row is not None else f', or has no capability {name}'}"
    return problem("warning", f"{src.at(node)}: {cap}",
                   f"no capability {cap} in the game's WuxianKit (online now): {why}: the call is refused "
                   f"(no_capability)",
                   f"{LAB_SWITCH}; the code handles the refusal. wk_docs lists a module's capabilities once it is on")


def lab_requires_problem(m, why):
    """the warning of an extension that uses the lab (why: what shows it) without requires.workshop LAB_WORKSHOP or
    later; None when it has that"""
    has = ((m.get("requires") or {}).get("workshop"))
    if M.version_tuple(has) is not None and not M.unmet({"workshop": LAB_WORKSHOP}, workshop=has):
        return None
    return problem("warning", f"{M.MANIFEST}: requires.workshop",
                   f"{why}, but requires.workshop is {has or 'not given'}: 无限工坊 before {LAB_WORKSHOP} does not "
                   f"know lab, takes hear entries in lowercase only and has no wuxiankit.lab, so the extension may "
                   f"not start there",
                   f"write \"requires\": {{\"workshop\": \"{LAB_WORKSHOP}\"}} in {M.MANIFEST}: an older workshop "
                   f"then says requires_unmet, and the player updates it")


def lab_state_hear(m, sources, described, local_ids):
    """the first hear entry of the state tree's source (state:<path>) the extension writes; None when it has none"""
    for entry, _ in hear_entries(sources, described) + manifest_hears(m):
        if lab_hear_module(entry) is not None and entry.split(":", 1)[0] not in local_ids:
            return entry
    return None


def manifest_hears(m):
    """[(entry, where)] of the hear entries a manifest writes: its apps' hear and their reactions' hear"""
    out = []
    for i, a in enumerate(m.get("apps") or []):
        out += [(h, f"{M.MANIFEST}: apps[{i}].hear") for h in a.get("hear") or [] if isinstance(h, str)]
        out += [(r["hear"], f"{M.MANIFEST}: apps[{i}].reactions[{j}].hear")
                for j, r in enumerate(a.get("reactions") or []) if isinstance(r.get("hear"), str)]
    return out


def lab_hear_problems(m, sources, described, local_ids, lab):
    """the hears of a lab module's source (state:<path prefix>: the module state's) whose module the manifest does
    not declare: one warning a module, none for one a call was said of; and each whose path is none the state tree
    can have (validate.hear_problem: segments of letters, digits and _, capitals as the tree writes them). A local
    extension of the source's name is that source: nothing is said"""
    out, bad = [], set()
    for entry, where in hear_entries(sources, described) + manifest_hears(m):
        module = lab_hear_module(entry)
        if module is None or entry.split(":", 1)[0] in local_ids:
            continue
        why = hear_problem(entry)                           # a path the state tree cannot have: never heard
        if why and entry not in bad:
            bad.add(entry)
            out.append(problem("warning", f"{where}: {entry[:80]}", why, "write the path as the state tree has it, "
                                                                         "such as state:ui.window.MailFrame"))
        if module in lab["declared"] or module in lab["said"]:
            continue
        lab["said"].add(module)
        out.append(lab_undeclared(f"{where}: {entry}", f"{entry} hears the state tree, which is", module))
    return out


def checked(m, described, kit, online, entries, deadline, out, modules=None):
    """problems()' work: the warnings appended to out as they are found"""
    folder, eid = Path(m["folder"]), m["id"]
    failed, labs = [], []
    lua, decls = lua_known(folder, m.get("addons"), deadline, failed, labs)
    out += [unreadable(rel, e) for rel, e in failed]
    out += enum_problems(decls)
    out += lab_lua_problems(folder, m.get("addons"), labs, deadline)
    out += lab_unmet_problems(m, modules)
    if m.get("lab"):
        out += [x for x in [lab_requires_problem(m, "its manifest declares lab modules (a preview)")] if x]
    if not m.get("run"):
        return
    lab = dict(declared=m.get("lab") or {}, said=set(), modules=modules)
    game = game_known(kit) if isinstance(kit, dict) else {}
    local = local_known(entries, eid)
    own = own_known(eid, described)
    sources = []
    for rel, path in python_files(folder, m):
        due(deadline)
        try:
            if path.stat().st_size > SOURCE_MOST:
                continue
            sources.append(Source(rel, ast.parse(path.read_bytes(), filename=rel)))
        except (OSError, SyntaxError, ValueError):
            continue                                        # (a syntax error: its start says so)
        except Exception as e:                              # (a nesting too deep for the parser, ...)
            out.append(unreadable(rel, e))
    unchecked = {}                                          # (why, hint) -> [cap]
    bare = set()                                            # the game's capabilities whose bare commands were said
    for src in sources:
        try:
            out += source_calls(src, eid, own, local, lua, game, kit, online, bare, unchecked, deadline, lab)
        except TimeUp:
            raise
        except Exception as e:
            out.append(unreadable(src.rel, e))
    for (why, hint), caps in unchecked.items():
        names = sorted(set(caps))
        against = ["this extension's addons/ Lua" if lua else None, "the local extensions" if local else None,
                   "the WuxianKit table saved when the game was last online" if isinstance(kit, dict) and not online
                   else None]
        said = ", ".join(a for a in against if a)
        said = f"compared only with {said}" if said else "compared with no table at all"
        more = f" and {len(names) - LIST_MOST} more" if len(names) > LIST_MOST else ""
        out.append(problem("warning", "calls", f"not checked: {why}, so {', '.join(names[:LIST_MOST])}{more} were "
                                               f"{said}; whether they exist and take these arguments is not known",
                           hint))
    local_ids = set(local) | {eid}
    for src in sources:
        due(deadline)
        try:
            out += poll_problems(src, local_ids, deadline)
        except TimeUp:
            raise
        except Exception as e:
            out.append(unreadable(src.rel, e))
    out += hear_problems(sources, described, game, lua, online)
    out += lab_hear_problems(m, sources, described, local_ids, lab)
    heard = None if m.get("lab") else lab_state_hear(m, sources, described, local_ids)
    if heard:
        out += [x for x in [lab_requires_problem(m, f"it hears {heard[:80]} (the lab module state, a preview)")] if x]


def source_calls(src, eid, own, local, lua, game, kit, online, bare, unchecked, deadline, lab=None):
    """the warnings of one file's calls; what cannot be checked goes into unchecked. lab: {declared: the manifest's
    lab, said: the modules a warning named already, modules: the game's as last read or None}: a call of a lab
    module's capability (lab.<module>.<name>, unless an extension on this computer is named lab) is held against the
    declaration, then against the game's table whichever extension of it lists the capability"""
    out = []
    for node, cap, args in src.calls:
        due(deadline)
        if cap is None:
            continue
        x = cap.split(".", 1)[0]
        module = lab_module(cap) if lab is not None and x != eid and x not in local and x not in lua else None
        if module is not None:
            if module not in lab["declared"] and module not in lab["said"]:
                lab["said"].add(module)
                out.append(lab_undeclared(f"{src.at(node)}: {cap}", f"{cap} is a capability of", module))
            found = lab_known(game)
            table = (found.caps or {}).get(cap) if found is not None else None
            if table is not None:
                out += call_problems(src, node, cap, args, table, bare)
            elif not online:
                unchecked.setdefault(OFFLINE, []).append(cap)
            elif not isinstance(kit, dict):
                unchecked.setdefault(NO_TABLE, []).append(cap)
            else:
                out.append(lab_missing(src, node, cap, module, lab.get("modules")))
            continue
        if x == eid:
            found, why = own, None if own.caps is not None else NOT_DESCRIBED
        elif x in local:
            found = local[x]
            why = None if found.caps is not None else (
                f"the local extension {x} has not run yet, so its capabilities are not known",
                f"extension_load {x} once, then check this one again")
        elif x in lua or x in game:
            found = merged(x, lua, game, online)
            why = None if x in lua or online else OFFLINE
        else:
            found = None
            why = None if online and isinstance(kit, dict) else OFFLINE if not online else NO_TABLE
        table = (found.caps or {}).get(cap) if found is not None else None
        if table is not None:
            out += call_problems(src, node, cap, args, table,
                                 bare if table.get("origin", found.where) == "game" else None)
        elif found is not None and found.dynamic:
            continue                                        # its Lua declares names not written out: not said
        elif why is not None:
            unchecked.setdefault(why, []).append(cap)
        else:
            out.append(missing(src, node, cap, x, found))
    return out


def missing(src, node, cap, x, found):
    """the warning of a call of a capability that is not there, found: the Known of its extension (None: no extension
    x is known anywhere)"""
    at = f"{src.at(node)}: {cap}"
    if found is None:
        return problem("warning", at, f"no capability {cap}: no extension {x} in the game's WuxianKit (online now), in "
                                      f"this extension's addons/ or among the local extensions: the call is refused "
                                      f"(no_capability)",
                       "call a capability that is there (wk_docs and local_extensions list them), or declare it")
    has = sorted(c.split(".", 1)[1] for c in (found.caps or {}))
    there = {"game": "the game's WuxianKit (online now)", "addons": "this extension's addons/ Lua",
             "local": f"the local extension {x}", "own": "this extension's description"}[found.where]
    return problem("warning", at, f"{x} has no capability {cap.split('.', 1)[1]} ({there}; it has: "
                                  f"{', '.join(has[:LIST_MOST]) or 'none'}): the call is refused (no_capability)",
                   "call one it has, or declare this one there")


def game_calls(src, nodes, local_ids):
    """the capabilities of the game (not of this extension, not of a local one) the calls among these nodes name"""
    calls = src.__dict__.get("named")
    if calls is None:
        calls = src.named = {id(n): cap for n, cap, _ in src.calls if cap}
    return [calls[id(n)] for n in nodes if isinstance(n, ast.Call) and id(n) in calls
            and calls[id(n)].split(".", 1)[0] not in local_ids]


def scopes(tree):
    """{id(loop): (its class or None, the functions it is in)}: where each loop is written (no recursion: a deep
    expression is no deeper a stack)"""
    out, stack = {}, [(tree, None, [])]
    while stack:
        node, cls, funcs = stack.pop()
        for child in ast.iter_child_nodes(node):
            if isinstance(child, ast.ClassDef):
                stack.append((child, child, funcs))
            elif isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef)):
                stack.append((child, cls, funcs + [child]))
            else:
                if isinstance(child, (ast.While, ast.For, ast.AsyncFor)):
                    out[id(child)] = (cls, funcs)
                stack.append((child, cls, funcs))
    return out


def called_function(node, module, cls):
    """the function a call in a loop calls, when it is one of the same file's module-level functions (name()) or a
    method of the loop's own class (self.name()); else None"""
    if isinstance(node.func, ast.Name):
        return module.get(node.func.id)
    if isinstance(node.func, ast.Attribute) and isinstance(node.func.value, ast.Name) and node.func.value.id == "self" \
            and cls is not None:
        return next((f for f in cls.body if isinstance(f, (ast.FunctionDef, ast.AsyncFunctionDef))
                     and f.name == node.func.attr), None)
    return None


def naps_in(src, nodes):
    """[(line, seconds)] of the sleeps among these nodes whose seconds are written out (sleep_of)"""
    out = []
    for node in nodes:
        seconds = sleep_of(node, src)
        if seconds is not None and seconds >= 0:
            out.append((node.lineno, seconds))
    return out


def waits(nodes):
    """whether one of these nodes may wait for a time the source does not write out: an await, a yield (whoever reads
    it sets the pace), or a call of WAITS (time.sleep(t), stop.wait(), q.get(), sock.recv(n), fut.result(), the SDK's
    events…; get and join only with no argument but a flag or a time, not dict.get(key) or ", ".join(...)). (A function
    of the file a loop calls is judged by what it writes: poll_problems leaves its call out)"""
    for node in nodes:
        if isinstance(node, (ast.Await, ast.Yield, ast.YieldFrom)):
            return True
        if not isinstance(node, ast.Call):
            continue
        f = node.func
        name = f.attr if isinstance(f, ast.Attribute) else f.id if isinstance(f, ast.Name) else None
        if name not in WAITS:
            continue
        if name in ("get", "join") and node.args and not (isinstance(node.args[0], ast.Constant)
                                                          and isinstance(node.args[0].value, (bool, int, float))):
            continue
        return True
    return False


def once(loop):
    """whether a loop ends in its first round whatever happens: a return, break or raise written in its body itself"""
    return any(isinstance(s, (ast.Return, ast.Break, ast.Raise)) for s in loop.body)


def rounds_of(loop, src):
    """how many rounds a for loop runs when the source shows it: over a literal list / tuple / set, a module constant
    that is one, a range() of numbers written out, or enumerate / reversed / sorted / list / tuple of one of those;
    None for a while loop and any other"""
    if not isinstance(loop, (ast.For, ast.AsyncFor)):
        return None
    it = loop.iter
    while isinstance(it, ast.Call) and isinstance(it.func, ast.Name) and it.func.id in (
            "enumerate", "reversed", "sorted", "list", "tuple") and it.args:
        it = it.args[0]
    if isinstance(it, (ast.List, ast.Tuple, ast.Set)) and not any(isinstance(e, ast.Starred) for e in it.elts):
        return len(it.elts)
    if isinstance(it, ast.Name):
        return src.lengths.get(it.id)
    if isinstance(it, ast.Call) and isinstance(it.func, ast.Name) and it.func.id == "range" and 1 <= len(it.args) <= 3 \
            and not it.keywords:
        bounds = [number(a, src.numbers) for a in it.args]
        if all(b is not None and abs(b) <= ROUNDS_MOST and b == int(b) for b in bounds) \
                and (len(bounds) < 3 or bounds[2]):
            return len(range(*(int(b) for b in bounds)))
    return None


def poll_problems(src, local_ids, deadline=None):
    """the loops that call the game and wait less than POLL_UNDER seconds a round: the calls written in the loop (a
    while loop's condition among them: it runs every round), and those of a function it calls directly (one of the
    file's module-level functions, or a method of its class through self.), one level deep; a round lasts the shortest
    sleep written in the loop plus, for each such function it calls, the shortest sleep written in that function. One
    with no such sleep lasts 0 s, unless it may wait for a time not written out (waits: sleep(t), q.get(), an await…).
    A for loop whose rounds the source shows (rounds_of) is no poll while it calls the game POLL_MOST times or fewer in
    all; one whose rounds it does not show only when it sleeps (no sleep: it goes through what it reads once). A loop
    that ends in its first round (once) is none"""
    module = {f.name: f for f in src.tree.body if isinstance(f, (ast.FunctionDef, ast.AsyncFunctionDef))}
    where = scopes(src.tree)
    found = []
    for loop in ast.walk(src.tree):
        if not isinstance(loop, (ast.While, ast.For, ast.AsyncFor)):
            continue
        due(deadline)
        if once(loop):
            continue
        cls, around = where.get(id(loop), (None, []))
        nodes = list(lexical(([loop.test] if isinstance(loop, ast.While) else []) + loop.body))
        direct, via = game_calls(src, nodes, local_ids), []
        own = naps_in(src, nodes)
        naps = [min(own, key=lambda n: n[1])] if own else []
        held = waits(n for n in nodes if not (isinstance(n, ast.Call) and called_function(n, module, cls)))
        for node in nodes:
            fn = called_function(node, module, cls) if isinstance(node, ast.Call) else None
            if fn is None or fn in around:                  # (not the function the loop is in: one level only)
                continue
            body = list(lexical(fn.body))
            caps = game_calls(src, body, local_ids)
            if caps:
                via.append((fn.name, node.lineno, caps))
            theirs = naps_in(src, body)
            if theirs:
                naps.append(min(theirs, key=lambda n: n[1]))
            elif waits(body):
                held = True
        if not (direct or via):
            continue
        rounds = rounds_of(loop, src)
        if not naps and (held or rounds is None and not isinstance(loop, ast.While)):
            continue                                        # it waits as long as something else says; or reads a list
        seconds = sum(s for _, s in naps)
        per_round = len(direct) + sum(len(cs) for *_, cs in via)
        if seconds >= POLL_UNDER or rounds is not None and rounds * per_round <= POLL_MOST:
            continue
        found.append((loop, direct, via, naps, seconds, per_round, rounds))
    inner = {id(loop) for loop, *_ in found}
    out = []
    for loop, direct, via, naps, seconds, per_round, rounds in found:
        if any(id(n) in inner for n in ast.walk(loop) if n is not loop):
            continue                                        # a loop inside it says it already
        said = [f"{', '.join(sorted(set(direct)))} in the game"] if direct else []
        said += [f"{name}() (line {line}), which calls {', '.join(sorted(set(caps)))} in the game"
                 for name, line, caps in via]
        caps = sorted(set(direct) | {c for *_, cs in via for c in cs})
        minutes = MAILBOX * seconds / per_round / 60
        target = caps[0].split(".", 1)[0]
        lines = ", ".join(str(n) for n in sorted({line for line, _ in naps}))
        whole = (f"; it runs {rounds} rounds, {rounds * per_round} calls to the game in all"
                 if rounds is not None else "")
        pace = (f"waits {seconds:g} s a round (line{'s' if ',' in lines else ''} {lines})" if naps
                else "does not wait between rounds")
        gone = (f"in about {max(1, round(minutes))} minutes or a little more" if naps
                else "as fast as the game answers")
        out.append(problem(
            "warning", f"{src.at(loop)}: poll",
            f"this loop calls {'; and '.join(said)}, and {pace}{whole}: each call to the game takes one mailbox slot, "
            f"a game process has {MAILBOX}, so at this pace they are gone {gone} "
            f"(mailbox_full: a poll every 0.3 s lasts some 80 to 170 minutes)",
            f"let the game half say when the state changes: self:Emit(\"<topic>\", data) there (declared with "
            f"ext:Event), and hear it here with @ext.on(\"bus:{target}.<topic>\"); a call is fine for a single read, "
            f"or with {POLL_UNDER:g} s and more between rounds"))
    return out


def hear_entries(sources, described):
    """[(entry, where)] of the hear entries the extension declares: the description's hears ([{entry, when?}]),
    and the @ext.on("...") its sources write"""
    out = []
    for h in (described or {}).get("hears") or [] if isinstance(described, dict) else []:
        entry = h.get("entry") if isinstance(h, dict) else h if isinstance(h, str) else None
        if isinstance(entry, str):
            out.append((entry, "initialize: hears"))
    for src in sources:
        out += [(entry, f"{src.rel}:{line}") for entry, line in src.hears]
    seen, unique = set(), []
    for entry, where in out:
        if entry not in seen:
            seen.add(entry)
            unique.append((entry, where))
    return unique


def hear_problems(sources, described, game, lua, online):
    """the bus:<x>.<topic> hears whose topic the game's extension x does not declare, and the bus:<x>.<prefix>.* ones
    none of whose topics starts with <x>.<prefix>."""
    out = []
    for entry, where in hear_entries(sources, described):
        if not entry.startswith("bus:") or "." not in entry[4:]:
            continue
        topic = entry[4:]
        x = topic.split(".", 1)[0]
        tables = [k for k in (lua.get(x), game.get(x)) if k is not None and k.topics is not None]
        if not tables or lua.get(x) is not None and lua[x].dynamic_topics:
            continue                                        # (its Lua declares events by names not written out)
        topics = set().union(*(k.topics for k in tables))
        prefix = topic[:-1] if topic.endswith(".*") else None          # "mail." of mail.*
        if topic in topics if prefix is None else any(t.startswith(prefix) for t in topics):
            continue
        said = "its addons/ Lua" if lua.get(x) is not None else (
            "the game's WuxianKit" if online else "the WuxianKit table saved when the game was last online")
        name = topic.split(".", 1)[1]
        out.append(problem("warning", f"{where}: {entry}",
                           (f"{x} declares no event {topic}" if prefix is None else
                            f"{x} declares no event that starts with {prefix}")
                           + f" ({said}; it has: {', '.join(sorted(topics)[:LIST_MOST]) or 'none'}): a misspelt "
                           + ("topic" if prefix is None else "prefix") + " is never heard",
                           f"hear one of those, or declare it there with ext:Event(\"{name}\", ...) and Emit it"
                           if prefix is None else "hear one of those, or a prefix one of them starts with"))
    return out


# --- what changed since the last load --------------------------------------------------------------------------------

def snapshot_path(root, eid):
    return Path(root) / "extensions" / eid / SNAPSHOT


def read_snapshot(root, eid):
    """{at, files: {rel: [size, mtime_ns, sha256]}, capabilities: {id: {kind, doc, args}} | None}, or None"""
    try:
        data = json.loads(snapshot_path(root, eid).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict) or not isinstance(data.get("files"), dict):
        return None
    return data


def file_hashes(folder, m, old=None):
    """{rel: [size, mtime_ns, sha256]} of the files a package takes; a file of the same size and time as in old is
    not read again"""
    old = old or {}
    try:
        files, _ = K.kept(folder, (m.get("pack") or {}).get("exclude") or ())
    except OSError:
        return {}
    out = {}
    for rel, path in files:
        try:
            st = path.stat()
            was = old.get(rel)
            if isinstance(was, list) and len(was) == 3 and was[0] == st.st_size and was[1] == st.st_mtime_ns:
                out[rel] = was
                continue
            h = hashlib.sha256()
            with open(path, "rb") as f:
                for block in iter(lambda: f.read(1 << 20), b""):
                    h.update(block)
            out[rel] = [st.st_size, st.st_mtime_ns, h.hexdigest()]
        except OSError:
            continue
    return out


def capabilities_of(described):
    """{id: {kind, doc, args}} of a description, None when there is none"""
    if not isinstance(described, dict):
        return None
    return {c["id"]: dict(kind=c.get("kind"), doc=c.get("doc") or "", args=c.get("args") or {})
            for c in described.get("capabilities") or [] if isinstance(c, dict) and isinstance(c.get("id"), str)}


def lua_capabilities(m):
    """{id: {kind, doc: "", args}} of the capabilities an extension's own addons declare (one in the game only)"""
    lua, _ = lua_known(Path(m["folder"]), m.get("addons"))
    return {cid: dict(kind=c["kind"], doc="", args=c["args"] if c["args"] is not None else {})
            for k in lua.values() for cid, c in k.caps.items()}


def cut(items):
    """(the first LIST_MOST of a sorted list, its length)"""
    items = sorted(items)
    return items[:LIST_MOST], len(items)


def write_snapshot(root, eid, files, caps):
    try:
        path = snapshot_path(root, eid)
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(dict(at=time.time(), files=files, capabilities=caps), ensure_ascii=False),
                       encoding="utf-8")
        os.replace(tmp, path)
    except OSError:
        pass


def remember(root, eid, folder, m, caps=None, added=False):
    """the extension's files and its capabilities kept as what the next load compares with: at its first load caps
    (when known; else the ones remembered); when it is added (added), its files and no capabilities (none is known
    before it ran). Never raises"""
    try:
        old = {} if added else read_snapshot(root, eid) or {}
        write_snapshot(root, eid, file_hashes(folder, m, old.get("files")),
                       None if added else caps if caps is not None else old.get("capabilities"))
    except Exception:
        pass


def forget(root, eid):
    """(extension_remove) what the next load would compare with, gone: another extension added under the id later
    is compared with itself, from when it is added. Never raises"""
    try:
        snapshot_path(root, eid).unlink(missing_ok=True)
    except OSError:
        pass


def changed(root, eid, folder, m, caps, before_caps=None):
    """what changed since the extension was last loaded or registered: {since, files: {added, removed, modified},
    capabilities: {added, removed, changed: [{id, what}]} | None, counts?: {list: its whole length} for a list cut at
    LIST_MOST}; None when nothing was remembered (its first load). caps: its capabilities now (None: not known, the
    start failed); before_caps: the ones it described before this load, when the snapshot has none. The files and caps
    of now are remembered for the next load"""
    before = read_snapshot(root, eid)
    if before is None:
        remember(root, eid, folder, m, caps)
        return None
    files = file_hashes(folder, m, before.get("files"))
    was = before["files"]
    counts = {}
    lists = dict(added=[r for r in files if r not in was], removed=[r for r in was if r not in files],
                 modified=[r for r in files if r in was and isinstance(was[r], list) and was[r][2:] != files[r][2:]])
    out_files = {}
    for k, v in lists.items():
        out_files[k], n = cut(v)
        if n > LIST_MOST:
            counts[f"files.{k}"] = n
    old_caps = before.get("capabilities") if isinstance(before.get("capabilities"), dict) else before_caps
    if caps is None or not isinstance(old_caps, dict):
        out_caps = None
    else:
        what = {}
        for cid in set(caps) & set(old_caps):
            fields = [f for f in ("kind", "doc", "args") if (caps[cid] or {}).get(f) != (old_caps[cid] or {}).get(f)]
            if fields:
                what[cid] = fields
        out_caps = {}
        for k, v in (("added", [c for c in caps if c not in old_caps]),
                     ("removed", [c for c in old_caps if c not in caps])):
            out_caps[k], n = cut(v)
            if n > LIST_MOST:
                counts[f"capabilities.{k}"] = n
        ids, n = cut(what)
        out_caps["changed"] = [dict(id=c, what=what[c]) for c in ids]
        if n > LIST_MOST:
            counts["capabilities.changed"] = n
    write_snapshot(root, eid, files, caps if caps is not None else old_caps)
    since = before.get("at")
    out = dict(since=time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(since)) if isinstance(since, (int, float))
               else None, files=out_files, capabilities=out_caps)
    if counts:
        out["counts"] = counts
    return out
