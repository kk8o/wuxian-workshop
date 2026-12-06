r"""The checks that the workshop and the SDK share (names, arguments against their specs, option values, and what an
extension says of itself: check_description and its parts, which the SDK runs on every declaration): one module, written
to run alone, because its text is put into the single-file SDK (sdk/python/wuxiankit.py) and a test compares the two.
Standard library only, no imports from this package.

The text between the two marker lines below is the shared part: scripts/sync_sdk_validate.py copies it into the SDK
(between the SDK's own two marker lines), and tests/sdk/test_validate_sync.py fails when the two differ. Change it
here, then run the script. It needs json, math and re, which both files import.
"""
import json
import math
import re

# ---- shared: begin ---------------------------------------------------------------------------------------------------
CAP_NAME = re.compile(r"^[a-z][a-z0-9_]*(\.[a-z][a-z0-9_]*)*\Z")     # say, pool.list: dotted parts, a letter first each
CAP_NAME_MAX = 48
TOOL_NAME_MAX = 48                     # the agent's tool wk_<extension id>_<name, dots as _>
SOURCE_NAME = re.compile(r"^[a-z][a-z0-9_]{0,23}\Z")
OPTION_NAME = re.compile(r"^[a-z][a-z0-9_]{0,39}\Z")     # (rules().option_name: the kit's option.name)
ARG_NAME = re.compile(r"^[A-Za-z_][A-Za-z0-9_]{0,47}\Z")
KINDS = ("see", "keep", "point")       # Read, Store, Guide; say / do (proposals) come later
OPTION_KINDS = ("boolean", "text", "number", "choice")
TYPES = ("string", "number", "boolean", "table", "any")
TIMEOUT_DEFAULT, TIMEOUT_MOST = 30, 600      # seconds the workshop waits for a capability
TEXT_MOST = 200                        # bytes of a text option's value (the kit's option.text.bytes: it cuts more)
TITLE_MAX = 48                         # bytes, as WuxianKit takes a title
CAP_NAME_HINT = "lowercase letters, digits, _ and dots, a letter first in every part (say, pool.list)"
SOURCE_NAME_HINT = "lowercase letters, digits and _, a letter first, at most 24 characters (said)"
OPTION_NAME_HINT = "lowercase letters, digits and _, a letter first, at most 40 characters"
ARG_NAME_HINT = "letters, digits and _, no digit first, at most 48 characters"
SPEC_HINT = ("string number boolean table any; a|b for either; words that are no type names are the values it may "
             "take; a trailing ? makes it optional")

# WuxianKit's own rules for what the workshop hands it (an app's declaration, a local extension's options, a report, the
# list of local extensions), as its manifest's `limits` names them (flat dotted keys). The defaults are its one table
# (Core/Kit.lua ns.LIMITS), for a WuxianKit whose manifest has none; a manifest that gives limits overrides them key by
# key (use_limits), so the two cannot drift apart
LIMITS = {
    "name.bytes": 64,
    "extension.id": "[a-z][a-z0-9_]*",
    # (app.<id> are the apps' wakes; lab is the lab's own extension; state, sm and ui are the state tree's)
    "extension.reserved": ["app", "lab", "state", "sm", "ui"],
    "app.id": "[a-z][a-z0-9_]*", "app.id.bytes": 24,
    "app.reserved": ["help", "lang", "no", "yes"],          # (/wk's own words: the manifest fills them in)
    "app.title.bytes": 48, "app.hint.bytes": 120, "app.label.bytes": 24, "app.word.bytes": 32,
    "app.prompt": "[a-z0-9][a-z0-9_-]*", "app.prompt.bytes": 48,
    "app.hear.max": 16, "app.see.max": 8, "app.list.max": 16, "app.controls.max": 12,
    "app.option.max": 8, "app.option.choices.max": 8,
    "app.minutes": 120, "app.minutes.max": 720,
    "app.lease": 600, "app.lease.min": 60, "app.lease.max": 43200,
    "app.agent.max": 8, "app.local.max": 16, "app.temp.max": 4,
    # a local extension's options as kit.local.set takes them (an app declaration's own: app.option.*)
    "option.max": 16, "option.choices.max": 12, "option.step.positive": True,
    "option.kinds": ["boolean", "number", "choice", "text"],
    "option.name": "[a-z][a-z0-9_]*", "option.name.bytes": 40,
    "option.title.bytes": 60, "option.hint.bytes": 120, "option.unit.bytes": 24, "option.label.bytes": 24,
    "option.text.bytes": 200,
    "local.max": 32, "local.id": "[a-z][a-z0-9_]*", "local.id.bytes": 40, "local.list.max": 16,
    "local.addon.bytes": 64, "local.title.bytes": 60, "local.version.bytes": 24, "local.author.bytes": 40,
    "local.notes.bytes": 200,
    "report.key.bytes": 64, "report.step": "[a-z0-9_]+", "report.step.bytes": 24, "report.text.bytes": 200,
    "report.count.nonneg": True, "report.data.bytes": 4096, "report.kept": 8,
    "report.states": ["run", "done", "failed", "retry"],
}
PATTERNS = tuple(k for k, v in LIMITS.items() if isinstance(v, str))   # matched whole (re.fullmatch; Lua adds ^ $)


class Rules:
    """LIMITS with a manifest's limits over them: a key it does not know, or a value of another type (a pattern that
    does not compile), keeps the default"""

    def __init__(self, limits=None):
        merged = dict(LIMITS)
        for k, v in (limits.items() if isinstance(limits, dict) else ()):
            d = LIMITS.get(k)
            if isinstance(d, bool):
                ok = isinstance(v, bool)
            elif isinstance(d, int):
                ok = finite(v) and v == int(v) and v >= 0
                v = int(v) if ok else v
            elif isinstance(d, str):
                ok = isinstance(v, str)
            else:                                  # a list of words (Lua's empty table may come as {})
                v = [] if v == {} else v
                ok = isinstance(v, list) and all(isinstance(x, str) for x in v)
            if ok:
                merged[k] = v
        self.patterns = {}
        for k in PATTERNS:
            try:
                self.patterns[k] = re.compile(merged[k])
            except (re.error, TypeError):
                merged[k] = LIMITS[k]
                self.patterns[k] = re.compile(LIMITS[k])
        self.limits = merged
        self.reserved = frozenset(merged["app.reserved"])

    def __getitem__(self, key):
        return self.limits[key]

    def fits(self, key, value, most=None):
        """whether value is a text the pattern of limit `key` matches whole, of at most limit `most` bytes"""
        if not isinstance(value, str) or not self.patterns[key].fullmatch(value):
            return False
        return most is None or len(value.encode("utf-8")) <= self.limits[most]

    def app_id(self, value):
        """whether value is an app's id WuxianKit takes (its pattern and length, none of /wk's own words)"""
        return self.fits("app.id", value, "app.id.bytes") and value not in self.reserved

    def app_id_problem(self, value):
        if not self.fits("app.id", value, "app.id.bytes"):
            return f"{value!r} is not an app id"
        if value in self.reserved:
            return f"{value!r} is /wk's own word ({', '.join(sorted(self.reserved))}): no app's id"
        return None

    def report_step(self, value):
        return self.fits("report.step", value, "report.step.bytes")

    def option_name(self, value):
        return self.fits("option.name", value, "option.name.bytes")


APP_ID_HINT = "lowercase letters, digits and _, a letter first, at most 24 characters; not help, lang, yes or no"
RULES = Rules()


def rules():
    """the rules in force: the game's WuxianKit's as its manifest gave them last (use_limits), else LIMITS"""
    return RULES


def use_limits(limits):
    """the rules from a manifest's limits (None, or a manifest without them: the defaults); returns them"""
    global RULES
    RULES = Rules(limits)
    return RULES


def text_of(value, most=None):
    """a one-line text, stripped; None when it is no text (or longer than `most` bytes of UTF-8)"""
    if not isinstance(value, str) or not value.strip():
        return None
    value = " ".join(value.split())
    try:
        size = len(value.encode("utf-8"))
    except UnicodeEncodeError:             # half of a surrogate pair ("\ud800"): nothing that can be written or shown
        return None
    return value if most is None or size <= most else None


def finite(v):
    try:
        return isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v)
    except OverflowError:                  # an integer no float holds
        return False


def tool_name(eid, name):
    """the agent's tool of the capability `name` of the extension `eid`"""
    return f"wk_{eid}_{name.replace('.', '_')}"


def cap_name_problem(name, eid=None):
    """why `name` is no capability name (None: it is one); with the extension's id, also that its tool name fits"""
    if not isinstance(name, str) or not CAP_NAME.match(name) or len(name) > CAP_NAME_MAX:
        return f"{name!r} is no capability name"
    if isinstance(eid, str) and len(tool_name(eid, name)) > TOOL_NAME_MAX:
        return (f"{name!r} is too long a capability name: its tool {tool_name(eid, name)} has more than {TOOL_NAME_MAX} "
                "characters")
    return None


def parse_spec(text):
    """an argument's spec, as WuxianKit writes them: "string", "number", "boolean", "table" (a JSON object or array) or
    "any", several of those ("string|number"), or else the strings it may be ("fast|slow"); a "?" after it makes it
    optional. -> {text, optional, types: [...]} or {text, optional, enum: [...]}; ValueError for a bad spec"""
    if not isinstance(text, str) or not text.strip() or text == "?":
        raise ValueError(f"an argument's spec is a string such as \"string\" or \"number?\", not {text!r}")
    optional = text.endswith("?")
    parts = (text[:-1] if optional else text).split("|")
    if any(not p or p.strip() != p for p in parts):
        raise ValueError(f"{text!r}: the parts between | are names, without spaces, none empty")
    if all(p in TYPES for p in parts):
        return {"text": text, "optional": optional, "types": parts}
    return {"text": text, "optional": optional, "enum": parts}


def arg_problem(spec):
    """why an argument's spec cannot be read (None: it can), and a warning (or None)"""
    try:
        parsed = parse_spec(spec)
    except ValueError as e:
        return str(e), None
    if "enum" in parsed and any(p in TYPES for p in parsed["enum"]):
        return None, (f"{spec!r} mixes types and words: it is read as an enumeration of the strings "
                      f"{', '.join(parsed['enum'])}")
    return None, None


def json_type(v):
    if v is None:
        return "null"
    if isinstance(v, bool):
        return "boolean"
    if isinstance(v, (int, float)):
        return "number"
    if isinstance(v, str):
        return "string"
    if isinstance(v, (dict, list)):
        return "table"
    return type(v).__name__


def args_text(specs):
    return ", ".join(f"{n} ({s['text']})" for n, s in sorted(specs.items())) or "no arguments"


def args_problem(cap_id, specs, args):
    """what a call brought, checked against the capability's parsed specs ({name: parse_spec(...)}) the way WuxianKit
    checks them -> (a copy of the declared ones that came, None), or (None, why not): a missing one, a wrong type, a
    string not among the choices, one that is not declared. null counts as left out"""
    if args is None:
        args = {}
    if not isinstance(args, dict):
        return None, f"{cap_id}: args is a JSON object"
    out = {}
    for name, spec in specs.items():
        v = args.get(name)
        if v is None:
            if not spec["optional"]:
                return None, f"{cap_id}: {name} is missing ({spec['text']})"
            continue
        got = json_type(v)
        if "types" in spec:
            if "any" not in spec["types"] and got not in spec["types"]:
                return None, f"{cap_id}: {name} is a {' or '.join(spec['types'])}, not a {got}"
        elif not isinstance(v, str) or v not in spec["enum"]:
            return None, (f"{cap_id}: {name} is one of {'|'.join(spec['enum'])}, not "
                          f"{json.dumps(v, ensure_ascii=False, default=str)}")
        out[name] = v
    for name, v in args.items():
        if name not in specs and v is not None:
            return None, f"{cap_id}: no argument {name} (it takes {args_text(specs)})"
    return out, None


def timeout_problem(timeout):
    """why `timeout` is not the seconds a capability may take (None: it is)"""
    if not finite(timeout) or not 0 < timeout <= TIMEOUT_MOST:
        return f"timeout is seconds, more than 0 and at most {TIMEOUT_MOST}"
    return None


DEFAULTS = {"boolean": lambda o: False, "text": lambda o: "", "number": lambda o: o.get("min", 0),
            "choice": lambda o: o["choices"][0]["value"] if o.get("choices") else None}


def value_problem(opt, value):
    """why value is not one the option takes (None: it is); opt = {kind, min?, max?, choices?: [{value}]}"""
    kind = opt["kind"]
    if kind == "boolean":
        return None if isinstance(value, bool) else "true or false"
    if kind == "text":
        if not isinstance(value, str):
            return "a text"
        most = rules()["option.text.bytes"]
        return None if len(value.encode("utf-8", "replace")) <= most else f"at most {most} bytes"
    if kind == "number":
        if not finite(value):
            return "a number"
        if "min" in opt and value < opt["min"] or "max" in opt and value > opt["max"]:
            return f"a number from {opt.get('min', '-inf')} to {opt.get('max', 'inf')}"
        return None
    values = [c["value"] for c in opt.get("choices") or []]
    return None if value in values and not isinstance(value, bool) else "one of " + ", ".join(map(repr, values))


# --- hearing: a hear entry "<source>:<what>" and its when, as the reactions (local/reactions.py) and an extension's
# hears (the SDK's @ext.on) write them, and whether they hear an item

HEAR_SOURCE = re.compile(r"^[a-z][a-z0-9_]{0,23}\Z")                   # game, route, chat, bus, an extension's id
HEAR_WHAT = re.compile(r"^(\*|[a-z0-9_]+(\.[a-z0-9_]+)*(\.\*)?)\Z")     # a topic, a kind, a channel, <prefix>.* or *
WHEN_PATH = re.compile(r"^[A-Za-z0-9_]+(\.[A-Za-z0-9_]+){0,7}\Z")
WHEN_MOST = 8                          # conditions of one when
WHEN_VALUES = 16                       # values of one condition's list
HEARS_MOST = 16                        # the hears of one extension's description
HEAR_HINT = ("one entry <source>:<what>: game:combat (a topic), game:combat.start (a kind), game:* (all), route:step, "
             "chat:guild, bus:mail.arrived, bus:mail.* (a prefix) or a source of an extension on this computer such as "
             "voice:said (what: lowercase letters, digits, _ and dots, or *); the state tree by a path, "
             "state:ui.window.MailFrame (its segments as the tree writes them, capitals too)")
# the state tree's source (the lab module state's, a preview): heard by a path prefix, state:ui.window.MailFrame: that
# path and all under it. A path is segments of letters, digits and _ joined by dots, their case as the tree writes it
# (a frame's name: MailFrame), at most STATE_SEGMENTS of them and STATE_PATH_BYTES bytes. A trailing .* says the same
# and is left off; there is no state:* (the whole tree is heard by its branches: state:ui, state:sm)
STATE_SOURCE = "state"
STATE_SEGMENTS = 8
STATE_PATH_BYTES = 120
STATE_PATH = re.compile(r"^[A-Za-z0-9_]+(\.[A-Za-z0-9_]+){0,%d}\Z" % (STATE_SEGMENTS - 1))
STATE_HINT = ("the state source is heard by a path of the state tree, which hears that path and all under it: "
              f"segments of letters, digits and _ joined by dots, written as the tree writes them (capitals too), at "
              f"most {STATE_SEGMENTS} segments and {STATE_PATH_BYTES} bytes, such as state:ui.window.MailFrame or "
              f"state:sm.act.drive (a trailing .* means the same; not *: hear a branch, state:ui)")
WHEN_HINT = ("when is an object of conditions on the item heard, each a dotted path into it and the value it must "
             "have, or a list of values (any of them): {\"data.unit.classification\": [\"elite\", \"rareelite\"], "
             "\"kind\": \"combat.start\"}; all must hold")


def state_prefix(what):
    """the path a state: entry hears by, as kept (a trailing .* left off: the path hears all under it anyway), or
    None when what is no path of the state tree"""
    if not isinstance(what, str):
        return None
    path = what[:-2] if what.endswith(".*") else what
    return path if STATE_PATH.match(path) and len(path) <= STATE_PATH_BYTES else None


def state_under(prefix, path):
    """whether a path of the state tree is `prefix` or lies under it: by whole segments, their case as written
    (ui.window hears ui.window.MailFrame, not ui.windows nor ui.Window)"""
    return isinstance(path, str) and (path == prefix or path.startswith(prefix + "."))


def state_paths(item):
    """the paths an item of the state source may say its record's path in: its path, its data's path, its topic,
    and its kind (with or without the source's prefix)"""
    data = item.get("data")
    names = [item.get("path"), data.get("path") if isinstance(data, dict) else None, item.get("topic"), item.get("kind")]
    names = [n for n in names if isinstance(n, str) and n]
    return names + [n[len(STATE_SOURCE) + 1:] for n in names if n.startswith(STATE_SOURCE + ".")]


def hear_split(entry):
    """a hear entry's (source, what), or None. Of the state source what is a path of the state tree as kept
    (state_prefix: capitals as written, a trailing .* left off); of any other, lowercase names joined by dots, with
    .* after a prefix, or *"""
    if not isinstance(entry, str) or ":" not in entry:
        return None
    source, what = entry.split(":", 1)
    if source == STATE_SOURCE:
        path = state_prefix(what)
        return (source, path) if path else None
    return (source, what) if HEAR_SOURCE.match(source) and what and HEAR_WHAT.match(what) else None


BUS_OWN = ("kit", "app")               # the bus topics no app hears: WuxianKit's own (kit.*), the apps' wakes (app.*)


def hear_problem(entry):
    """why WuxianKit would refuse a hear entry whatever runs in the game, or None: its shape (hear_split), and the
    bus's own rules (WuxianKit's Builtins.lua): a topic or a prefix that starts with a letter, never * nor kit.* or
    app.*. What a source of the game takes besides (game's topics and kinds, chat's channels) only the game knows"""
    parts = hear_split(entry)
    if not parts:
        if isinstance(entry, str) and entry.startswith(STATE_SOURCE + ":"):
            return f"{entry[:80]!r} is no path of the state tree: {STATE_HINT}"
        return f"{entry!r} is no hear entry"
    source, what = parts
    if source == "bus" and (what == "*" or not re.match(r"[a-z]", what)):
        return f"{entry}: the bus is heard by a topic such as mail.arrived or a prefix such as mail.* (not *)"
    if source == "bus" and what.split(".", 1)[0] in BUS_OWN:
        return f"{entry}: an app cannot hear the bus's kit.* or app.* topics (WuxianKit's own and the apps' wakes)"
    return None


def hear_matches(what, source, item):
    """whether hear entry <source>:<what> hears item: * hears all of the source; else what is the item's topic, kind,
    kind without the source's prefix (route.step: step; voice.said: said) or chat channel; <prefix>.* hears what starts
    with <prefix>. Of the state source what is a path: it hears an item whose record is of that path or of one under
    it (state_under: whole segments, case as written; state_paths: where the item says the path)."""
    if not isinstance(item, dict) or item.get("source") != source:
        return False
    if source == STATE_SOURCE:
        prefix = state_prefix(what)
        return prefix is not None and any(state_under(prefix, p) for p in state_paths(item))
    if what == "*":
        return True
    names = set()
    for key in ("topic", "kind", "channel"):
        value = item.get(key)
        if isinstance(value, str) and value:
            names.add(value)
            if value.startswith(source + "."):
                names.add(value[len(source) + 1:])
    if what.endswith(".*"):
        prefix = what[:-1]                     # "demo." of "demo.*"
        return any(n.startswith(prefix) for n in names)
    return what in names


MISSING = object()


def pick(item, path):
    """the value at a dotted path of item (a digit steps into a list, 1 the first), or MISSING"""
    value = item
    for part in path.split("."):
        if isinstance(value, dict) and part in value:
            value = value[part]
        elif isinstance(value, list) and part.isdigit() and 1 <= int(part) <= len(value):
            value = value[int(part) - 1]
        else:
            return MISSING
    return value


def same(a, b):
    """equal as JSON values are (true is no 1)"""
    if isinstance(a, bool) or isinstance(b, bool):
        return isinstance(a, bool) and isinstance(b, bool) and a == b
    return a == b


def holds(when, item):
    """whether every condition of when holds for item"""
    for path, want in (when or {}).items():
        value = pick(item, path)
        if value is MISSING:
            return False
        if isinstance(want, list):
            if not any(same(value, w) for w in want):
                return False
        elif not same(value, want):
            return False
    return True


def scalar(value):
    return value is None or isinstance(value, (str, bool, int, float))


def when_problem(when):
    """(when as kept, None) or (None, why it is wrong): when is None or an object of WHEN_MOST conditions at most, a
    dotted path each and a value (text, number, true / false, null) or a list of 1 to WHEN_VALUES of them. An empty
    one is kept as None"""
    if when is None:
        return None, None
    if not isinstance(when, dict):
        return None, WHEN_HINT
    if len(when) > WHEN_MOST:
        return None, f"when has at most {WHEN_MOST} conditions"
    out = {}
    for path, want in when.items():
        if not isinstance(path, str) or not WHEN_PATH.match(path):
            return None, (f"{path!r} is no path: {WHEN_HINT}. A path is names (and list positions from 1) joined by "
                          f"dots, starting from the item: data.<field>, kind, topic, source")
        if isinstance(want, list):
            if not want or len(want) > WHEN_VALUES or not all(scalar(w) for w in want):
                return None, (f"when.{path}: a list is 1 to {WHEN_VALUES} values (text, numbers, true / false or "
                              f"null), any of which holds")
            out[path] = list(want)
        elif scalar(want):
            out[path] = want
        else:
            return None, (f"when.{path} is a value (text, a number, true / false or null) or a list of them, not an "
                          f"object: name the field inside with a longer path")
    return out or None, None


def check_hears(raw, out, where="initialize: hears"):
    """an extension's hears as the workshop keeps them, [{entry, when?}] (each entry and when once, in their order),
    or None when it gives none; a bad one is an error in out"""
    if raw is None:
        return None
    if not isinstance(raw, list):
        out.append(problem("error", where, "hears is a list of what the extension hears while it runs",
                           '[{"entry": "bus:mail.arrived"}, {"entry": "game:combat.start", "when": {...}}] (the '
                           "SDK's @ext.on writes it)"))
        return None
    hears, seen = [], set()
    for i, h in enumerate(raw):
        at = f"{where}[{i}]"
        if not isinstance(h, dict):
            out.append(problem("error", at, "a hear is a JSON object {entry, when?}", '{"entry": "bus:mail.arrived"}'))
            continue
        extra = sorted(str(k) for k in h if k not in ("entry", "when"))
        if extra:
            out.append(problem("error", at, f"a hear has no {', '.join(extra)}", "its fields are entry and when"))
            continue
        why = hear_problem(h.get("entry"))
        if why:
            out.append(problem("error", at, f"entry {why}", HEAR_HINT))
            continue
        parts = hear_split(h.get("entry"))
        when, why = when_problem(h.get("when"))
        if why:
            out.append(problem("error", at, why, 'such as {"data.unit.classification": ["elite", "rareelite"]}'))
            continue
        entry = f"{parts[0]}:{parts[1]}"
        key = json.dumps([entry, when], sort_keys=True)
        if key in seen:
            continue
        seen.add(key)
        hears.append(dict(entry=entry, **({"when": when} if when else {})))
    if len(hears) > HEARS_MOST:
        out.append(problem("error", where, f"at most {HEARS_MOST} hears (it gave {len(hears)})",
                           "hear a wider entry (bus:mail.* rather than each topic) and tell them apart in the "
                           "function"))
        return None
    return hears or None


# --- the description: initialize's answer. Every finding is a problem {level: "error" | "warning", where, message, hint}

PROTOCOL = 2                           # the protocol version a description is written in
LATER_KINDS = ("say", "do")            # proposals: a later step


def problem(level, where, message, hint=""):
    return dict(level=level, where=where, message=message, hint=hint)


def errors_in(problems):
    return [p for p in problems if p["level"] == "error"]


def check_description(eid, answer):
    """(description or None, problems) of an extension's answer to initialize: {capabilities: [{id, name, kind,
    title, doc, args, timeout}], sources: [{name, title, doc}], options: [opt], apps: [the ids of the apps its
    program drives], hears?: [{entry, when?}] (what it hears while it runs: check_hears; only when it gives some)}"""
    out = []
    where = "initialize"
    if not isinstance(answer, dict):
        return None, [problem("error", where, "initialize must answer a JSON object",
                              "{protocol: 2, capabilities: [...], sources: [...], options: [...], apps: [...]}")]
    if answer.get("protocol") != PROTOCOL or isinstance(answer.get("protocol"), bool):
        out.append(problem("error", f"{where}: protocol",
                           f"protocol {answer.get('protocol')!r}: this 无限工坊 speaks {PROTOCOL}",
                           f"answer protocol {PROTOCOL} (the Python library that comes with this 无限工坊 does)"))
    caps, names = [], set()
    raw_caps = answer.get("capabilities", [])
    if not isinstance(raw_caps, list):
        out.append(problem("error", f"{where}: capabilities", "capabilities is a list", "[{name, kind, title, doc, args}]"))
        raw_caps = []
    for i, c in enumerate(raw_caps):
        cap = check_capability(eid, c, i, names, out)
        if cap is not None:
            caps.append(cap)
            names.add(cap["name"])
    sources, snames = [], set()
    raw_sources = answer.get("sources", [])
    if not isinstance(raw_sources, list):
        out.append(problem("error", f"{where}: sources", "sources is a list", "[{name, title, doc}]"))
        raw_sources = []
    for i, s in enumerate(raw_sources):
        src = check_source(eid, s, i, snames, out)
        if src is not None:
            sources.append(src)
            snames.add(src["name"])
    options, onames = [], set()
    raw_opts = answer.get("options", [])
    if not isinstance(raw_opts, list):
        out.append(problem("error", f"{where}: options", "options is a list", "[{name, kind, title, default}]"))
        raw_opts = []
    if len(raw_opts) > rules()["option.max"]:
        out.append(problem("error", f"{where}: options", f"at most {rules()['option.max']} options (it gave "
                                                          f"{len(raw_opts)}): WuxianKit's window keeps no more",
                           "fold some into one choice, or keep them in a file of the extension"))
    for i, o in enumerate(raw_opts):
        opt = check_option(o, i, onames, out)
        if opt is not None:
            options.append(opt)
            onames.add(opt["name"])
    apps = []
    raw_apps = answer.get("apps", [])
    if not isinstance(raw_apps, list):
        out.append(problem("error", f"{where}: apps", "apps is a list of app ids",
                           '["cocreate"]: the apps of the manifest with "driver": "local", which this program drives'))
        raw_apps = []
    for a in raw_apps:
        why = rules().app_id_problem(a)
        if why:
            out.append(problem("error", f"{where}: apps", why, APP_ID_HINT))
        elif a in apps:
            out.append(problem("error", f"{where}: apps", f"the app {a} is named twice", "once each"))
        else:
            apps.append(a)
    desc = dict(capabilities=caps, sources=sources, options=options, apps=apps)
    hears = check_hears(answer.get("hears"), out, f"{where}: hears")
    if hears:
        desc["hears"] = hears
    return (None if errors_in(out) else desc), out


def check_capability(eid, c, i, names, out):
    at = f"capability {i + 1}"
    if not isinstance(c, dict):
        out.append(problem("error", at, "a capability is a JSON object", "{name, kind, title, doc, args}"))
        return None
    name = c.get("name")
    why = cap_name_problem(name, eid)
    if why:
        out.append(problem("error", at, why, CAP_NAME_HINT + f"; its tool wk_{eid}_<name> has at most {TOOL_NAME_MAX} "
                                                              "characters"))
        return None
    at = f"capability {eid}.{name}"
    if name in names:
        out.append(problem("error", at, "declared twice", "one entry per capability"))
        return None
    same = sorted(n for n in names if tool_name(eid, n) == tool_name(eid, name))
    if same:
        out.append(problem("error", at, f"its tool {tool_name(eid, name)} is also {eid}.{same[0]}'s",
                           "a tool's name has _ for the dots, so a.b and a_b are one tool: rename one of them"))
        return None
    kind = c.get("kind")
    if kind in LATER_KINDS:
        out.append(problem("error", at, f"kind {kind} (bad_capability): say and do are proposals the player confirms, "
                                        "not available to local extensions yet",
                           "see: reads; keep: stores on this computer; point: shows or tells the player something"))
        return None
    if kind not in KINDS:
        out.append(problem("error", at, f"kind {kind!r} (bad_capability)",
                           "see (reads, changes nothing), keep (stores on this computer) or point (shows or tells the "
                           "player something)"))
        return None
    title = text_of(c.get("title") if c.get("title") is not None else name, TITLE_MAX)
    if title is None:
        out.append(problem("error", at, "its title is some text of at most 48 bytes", "\"说一句\""))
        return None
    doc = c.get("doc") if isinstance(c.get("doc"), str) else ""
    if not doc.strip():
        out.append(problem("warning", at, "it has no doc",
                           "the agent picks tools by their docs: say what it does, what it answers, when to use it"))
    args = c.get("args") or {}
    if not isinstance(args, dict):
        out.append(problem("error", f"{at}: args", "args is an object, name -> spec", '{"text": "string", "n": "number?"}'))
        return None
    for aname, spec in args.items():
        if not ARG_NAME.match(aname):
            out.append(problem("error", f"{at}: args.{aname}", "not an argument name", ARG_NAME_HINT))
            return None
        bad, warn = arg_problem(spec)
        if bad:
            out.append(problem("error", f"{at}: args.{aname}", bad, SPEC_HINT))
            return None
        if warn:
            out.append(problem("warning", f"{at}: args.{aname}", warn, "write either types or words"))
    timeout = c.get("timeout", TIMEOUT_DEFAULT)
    if timeout is None:
        timeout = TIMEOUT_DEFAULT
    why = timeout_problem(timeout)
    if why:
        out.append(problem("error", f"{at}: timeout", why,
                           "answer within 30 s; split long work into a capability that starts it and a source that "
                           "tells when it is done"))
        return None
    return dict(id=f"{eid}.{name}", name=name, kind=kind, title=title, doc=doc.strip(), args=dict(args),
                timeout=timeout)


def check_source(eid, s, i, names, out):
    at = f"source {i + 1}"
    if not isinstance(s, dict) or not isinstance(s.get("name"), str) or not SOURCE_NAME.match(s["name"]):
        out.append(problem("error", at, f"{(s or {}).get('name') if isinstance(s, dict) else s!r} is no source name",
                           SOURCE_NAME_HINT))
        return None
    at = f"source {eid}:{s['name']}"
    if s["name"] in names:
        out.append(problem("error", at, "declared twice", "one entry per source"))
        return None
    title = text_of(s.get("title") if s.get("title") is not None else s["name"], TITLE_MAX)
    if title is None:
        out.append(problem("error", at, "its title is some text of at most 48 bytes", "\"说完一句\""))
        return None
    doc = s.get("doc") if isinstance(s.get("doc"), str) else ""
    if not doc.strip():
        out.append(problem("warning", at, "it has no doc", "say what an item of it means and what its data holds"))
    return dict(name=s["name"], title=title, doc=doc.strip())


def check_option(o, i, names, out):
    at = f"option {i + 1}"
    if not isinstance(o, dict) or not rules().option_name(o.get("name")):
        out.append(problem("error", at, "an option needs a name", OPTION_NAME_HINT))
        return None
    name = o["name"]
    at = f"option {name}"
    if name in names:
        out.append(problem("error", at, "declared twice", "one entry per option"))
        return None
    kind = o.get("kind", "boolean")
    if kind not in OPTION_KINDS:
        out.append(problem("error", at, f"kind {kind!r}", "boolean, text, number or choice"))
        return None
    most = rules()["option.title.bytes"]
    title = text_of(o.get("title") if o.get("title") is not None else name, most)
    if title is None:
        out.append(problem("error", at, f"its title is some text of at most {most} bytes", "\"音量\""))
        return None
    opt = dict(name=name, kind=kind, title=title)
    if isinstance(o.get("hint"), str) and o["hint"].strip():
        opt["hint"] = o["hint"].strip()
    if kind == "number":
        for k in ("min", "max", "step"):
            if o.get(k) is not None:
                if not finite(o[k]):
                    out.append(problem("error", f"{at}: {k}", f"{k} is a number", "such as 0, 100, 1"))
                    return None
                opt[k] = o[k]
        if "step" in opt and opt["step"] <= 0 and rules()["option.step.positive"]:
            out.append(problem("error", f"{at}: step", "step is a number more than 0", "such as 1, or 0.5"))
            return None
        if "min" in opt and "max" in opt and opt["min"] > opt["max"]:
            out.append(problem("error", at, "min is more than max", "swap them"))
            return None
        if isinstance(o.get("unit"), str) and o["unit"].strip():
            opt["unit"] = o["unit"].strip()
    if kind == "choice":
        choices = o.get("choices")
        if not isinstance(choices, list) or not choices:
            out.append(problem("error", f"{at}: choices", "a choice option lists its choices",
                               '[{"value": "fast", "label": "快"}, {"value": "slow", "label": "慢"}]'))
            return None
        kept = []
        for ch in choices:
            if not isinstance(ch, dict) or not (isinstance(ch.get("value"), str) or finite(ch.get("value"))):
                out.append(problem("error", f"{at}: choices", "each choice is {value, label}", "value a text or a number"))
                return None
            kept.append(dict(value=ch["value"], label=text_of(ch.get("label"), rules()["option.label.bytes"])
                             or str(ch["value"])))
        if len(kept) > rules()["option.choices.max"]:
            out.append(problem("error", f"{at}: choices", f"at most {rules()['option.choices.max']} choices (it gave "
                                                          f"{len(kept)}): WuxianKit's window shows no more",
                               "a number option, or fewer choices"))
            return None
        opt["choices"] = kept
    default = o.get("default", DEFAULTS[kind](opt))
    why = value_problem(opt, default)
    if why:
        out.append(problem("error", f"{at}: default", why, "the default must be a value the option takes"))
        return None
    opt["default"] = default
    return opt


# --- a report: what an extension's program tells the game of a piece of its work (its notification report)

REPORT_STATES = ("run", "done", "failed", "retry")
REPORT_FIELDS = ("app", "key", "state", "step", "text", "done", "total", "retry", "data")
REPORT_KEY_MAX, REPORT_TEXT_MAX = LIMITS["report.key.bytes"], LIMITS["report.text.bytes"]   # (defaults: rules())
REPORT_DATA_MAX = LIMITS["report.data.bytes"]   # bytes of data as WoWBridge writes it (default: rules())
CONTROL_CHARS = re.compile(r"[\x00-\x1f\x7f]")
WIRE_ESCAPED = re.compile(r'[\x00-\x1f"\\]')     # what WoWBridge's JSON writes as \u00XX: six bytes each


def wire_size(v):
    """the bytes of v as WoWBridge's Json.lua writes it, which is how WuxianKit measures a report's data
    (report.data.bytes): compact, a quote, a backslash and a control character six bytes each, a whole number as its
    digits (up to 2^53), another as %.14g, one that is not finite as null. (WuxianKit cuts a text of a report's data to
    500 bytes and drops what is deeper than 6 levels before it measures; this does not: it may refuse what WuxianKit
    would cut, never take what it refuses.) TypeError for what is no JSON value"""
    if v is None:
        return 4
    if isinstance(v, bool):
        return 4 if v else 5
    if isinstance(v, (int, float)):
        if not finite(v):
            return 4
        if v == int(v) and abs(v) <= 2 ** 53:
            return len("%.0f" % v)
        return len("%.14g" % v)
    if isinstance(v, str):
        return len(v.encode("utf-8")) + 2 + 5 * len(WIRE_ESCAPED.findall(v))
    if isinstance(v, (list, tuple)):
        return max(2, 1 + sum(wire_size(x) + 1 for x in v))
    if isinstance(v, dict):
        return 2 if not v else 1 + sum(wire_size(str(k)) + wire_size(x) + 2 for k, x in v.items())
    raise TypeError(f"no JSON value: {type(v).__name__}")


def check_report(report):
    """(the report as it is passed on, None), or (None, why it is none): {app, key, state, step?, text?, done?,
    total?, retry?, data?}. app: an app id; key: the name of the piece of work, a text of at most report.key.bytes
    without control characters; state: one of REPORT_STATES; step: the app's own name of the step (report.step); text:
    one line of plain text of at most report.text.bytes (its spaces run together; an empty one counts as not given);
    done, total: numbers, not negative (report.count.nonneg); retry: a Unix time; data: an object of at most
    REPORT_DATA_MAX bytes as WoWBridge writes it (wire_size). What is None counts as not given and is left out. The
    limits are rules()'s"""
    r = rules()
    if not isinstance(report, dict):
        return None, "a report is a JSON object {app, key, state, ...}"
    extra = sorted(str(k) for k in report if k not in REPORT_FIELDS)
    if extra:
        return None, f"a report has no {', '.join(extra)}; its fields are {', '.join(REPORT_FIELDS)}"
    app, key, state = report.get("app"), report.get("key"), report.get("state")
    if not r.app_id(app):
        return None, f"app {app!r} is not an app id"
    try:
        size = len(key.encode("utf-8")) if isinstance(key, str) else 0
    except UnicodeEncodeError:
        size = 0
    if not size or size > r["report.key.bytes"] or CONTROL_CHARS.search(key) or key != key.strip():
        return None, (f"key {key!r}: the name of the piece of work, a text of 1 to {r['report.key.bytes']} bytes "
                      f"without control characters or spaces around it")
    if not isinstance(state, str) or state not in r["report.states"]:
        return None, f"state {state!r}: one of {', '.join(r['report.states'])}"
    out = dict(app=app, key=key, state=state)
    step = report.get("step")
    if step is not None:
        if not r.report_step(step):
            return None, (f"step {step!r}: lowercase letters, digits and _, at most {r['report.step.bytes']} "
                          f"characters")
        out["step"] = step
    text = report.get("text")
    if text is not None:
        if not isinstance(text, str):
            return None, "text: one line of plain text"
        if text.strip():
            line = text_of(text, r["report.text.bytes"])
            if line is None or CONTROL_CHARS.search(line):
                return None, (f"text: one line of plain text of at most {r['report.text.bytes']} bytes, no control "
                              f"characters")
            out["text"] = line
    for name in ("done", "total", "retry"):
        v = report.get(name)
        if v is not None:
            if not finite(v):
                return None, f"{name} {v!r}: a number"
            if name != "retry" and v < 0 and r["report.count.nonneg"]:
                return None, f"{name} {v!r}: a number, not negative"
            out[name] = v
    data = report.get("data")
    if data is not None:
        try:
            json.dumps(data, allow_nan=False)      # (JSON, every number finite: else ValueError)
            size = wire_size(data) if isinstance(data, dict) else None
        except (TypeError, ValueError, RecursionError):
            size = None
        if size is None or size > r["report.data.bytes"]:
            return None, f"data: a JSON object of at most {r['report.data.bytes']} bytes"
        out["data"] = data
    return out, None


# --- the lab (preview): WuxianKit's preview modules (state, sm), off until the player switches them on in the game
# (/wk, its settings; neither the workshop nor an agent can). An extension says which it uses and the lowest version
# of each: "lab": {"state": 1, "sm": 1} in a local extension's manifest, ## X-Wuxian-Lab: state 1, sm 1 in a game
# addon's .toc. A module's capabilities are lab.<module>.<name> while it is a preview (kit.<module>.* once it
# graduates), and the hear source state:<path prefix> is the module state's

LAB_ID = re.compile(r"^[a-z][a-z0-9_]*\Z")       # a module's id
LAB_ID_MAX = 24                                  # characters
LAB_MOST = 16                                    # modules one extension declares at most
LAB_VERSION_MOST = 999999
LAB_FIELD = "X-Wuxian-Lab"                       # the .toc's field
LAB_PREFIX = "lab"                               # lab.<module>.<name>: a module's capability
LAB_HEARS = {"state": "state"}                   # a hear source that is a module's -> the module
LAB_LIST = "kit.lab.list"                        # WuxianKit's read of its modules
LAB_ROWS_MOST = 64                               # modules of kit.lab.list kept at most
LAB_SPACE = " \t\n\v\f\r"                        # what parts the words of a .toc item: ASCII, as Lua's %s
LAB_HINT = ('{"state": 1, "sm": 1}: module id -> the lowest version of it the extension works with, a whole number '
            'from 1; an id is lowercase letters, digits and _, a letter first (a preview: the player switches the '
            'modules on in the game, /wk, its settings)')


def lab_version(v):
    """whether v is a module's version: a whole number from 1"""
    return isinstance(v, int) and not isinstance(v, bool) and 1 <= v <= LAB_VERSION_MOST


def check_lab(raw, out, where="lab"):
    """a manifest's lab as kept: {module id: lowest version}, by id; {} when it gives none. A bad one is an error in
    out, and left out"""
    if raw is None:
        return {}
    if not isinstance(raw, dict):
        out.append(problem("error", where, "lab is the lab modules the extension uses, an object", LAB_HINT))
        return {}
    if len(raw) > LAB_MOST:
        out.append(problem("error", where, f"at most {LAB_MOST} lab modules (it gave {len(raw)})",
                           "name only the modules it uses"))
        return {}
    kept = {}
    for name in sorted(raw, key=str):
        version = raw[name]
        if not isinstance(name, str) or not LAB_ID.match(name) or len(name) > LAB_ID_MAX:
            out.append(problem("error", f"{where}.{name}", f"{name!r} is no lab module's id", LAB_HINT))
        elif not lab_version(version):
            out.append(problem("error", f"{where}.{name}", f"{version!r} is no version of a lab module",
                               f"a whole number from 1, not in quotes: \"{name}\": 1"))
        else:
            kept[name] = version
    return kept


def parse_lab(text):
    """a .toc's X-Wuxian-Lab ("state 1, sm 1") -> {module id: lowest version}; the items that do not parse are left
    out, a module given twice keeps the higher version"""
    out = {}
    for item in str(text or "").split(","):
        words = [w for w in re.split(f"[{LAB_SPACE}]+", item.strip(LAB_SPACE)) if w]
        if len(words) != 2 or not LAB_ID.match(words[0]) or len(words[0]) > LAB_ID_MAX \
                or not re.match(r"^[0-9]{1,6}\Z", words[1]) or int(words[1]) < 1:
            continue
        out[words[0]] = max(out.get(words[0], 0), int(words[1]))
    return out


def lab_module(cap):
    """the lab module a capability id is of (lab.state.get: state), or None"""
    parts = cap.split(".") if isinstance(cap, str) else []
    return parts[1] if len(parts) >= 3 and parts[0] == LAB_PREFIX and LAB_ID.match(parts[1]) else None


def lab_hear_module(entry):
    """the lab module a hear entry's source is of (state:ui.auction: state), or None"""
    if not isinstance(entry, str) or ":" not in entry:
        return None
    return LAB_HEARS.get(entry.split(":", 1)[0])


def lab_text(value, most):
    """(lab_modules) a text of the game's as kept: one line, cut to `most` characters; "" when it is no text"""
    return " ".join(value.split())[:most] if isinstance(value, str) else ""


def lab_modules(answer):
    """kit.lab.list's answer as kept: [{id, version, status, title, why, users, decide_by, on, pending_off, needs}], a
    row for each module with an id (version: a whole number from 1, else None; on and pending_off: true or false;
    users and needs: lists of texts; the rest texts, "" when not given), at most LAB_ROWS_MOST. None when the answer
    is no list (an empty Lua table comes as {}: none)"""
    if answer == {}:
        answer = []
    if not isinstance(answer, list):
        return None
    out, seen = [], set()
    for row in answer:
        mid = row.get("id") if isinstance(row, dict) else None
        if not isinstance(mid, str) or not LAB_ID.match(mid) or len(mid) > LAB_ID_MAX or mid in seen:
            continue
        seen.add(mid)
        version = row.get("version")
        if isinstance(version, float) and version == int(version):
            version = int(version)
        words = {k: [lab_text(x, 64) for x in row.get(k) if isinstance(x, str) and x.strip()][:LAB_MOST]
                 if isinstance(row.get(k), list) else [] for k in ("users", "needs")}
        out.append(dict(id=mid, version=version if lab_version(version) else None,
                        status=lab_text(row.get("status"), 24), title=lab_text(row.get("title"), 60),
                        why=lab_text(row.get("why"), 240), users=words["users"],
                        decide_by=lab_text(row.get("decide_by"), 24), on=row.get("on") is True,
                        pending_off=row.get("pending_off") is True, needs=words["needs"]))
        if len(out) >= LAB_ROWS_MOST:
            break
    return out


def lab_unmet(declared, modules):
    """what of the lab modules an extension declares ({id: lowest version}) the game does not give now: [{id, needs,
    has, why}], by id; why "absent" (its WuxianKit has no such module), "off" (the player has not switched it on) or
    "old" (it is on, in a version below needs); has: the module's version there, None when it has none. modules:
    lab_modules()'s rows; None (not known: the game was not asked, or its WuxianKit has no lab): nothing is unmet"""
    if modules is None:
        return []
    rows = {r["id"]: r for r in modules if isinstance(r, dict) and isinstance(r.get("id"), str)}
    out = []
    for mid in sorted(declared or {}):
        needs, row = declared[mid], rows.get(mid)
        has = row.get("version") if row else None
        why = "absent" if row is None else "off" if not row.get("on") else \
            "old" if lab_version(has) and has < needs else None
        if why:
            out.append(dict(id=mid, needs=needs, has=has, why=why))
    return out


def lab_unmet_text(u):
    """one of lab_unmet's rows in words, "needs the lab module ..." (English: agents read it)"""
    name = f"needs the lab module {u['id']} {u['needs']}"
    if u.get("why") == "absent":
        return f"{name}, which the game's WuxianKit does not have"
    if u.get("why") == "old":
        return f"{name}; the game's WuxianKit has version {u.get('has')} of it"
    return f"{name}, which is off: only the player switches a lab module on, in the game (/wk, its settings, 实验室)"
# ---- shared: end -----------------------------------------------------------------------------------------------------
