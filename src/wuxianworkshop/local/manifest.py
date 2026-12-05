r"""A local extension's manifest, wuxian-extension.json at the root of its folder, and the checks of what the extension
says of itself when it starts (its answer to initialize). Every finding is a problem {level: "error" | "warning", where,
message, hint}: where names the file and field (or the capability), message says what is wrong, hint how to fix it; the
words are for the agent that writes the extension.

    {"id": "voice", "title": "声音", "version": "0.1.0", "notes": "...", "author": "...", "homepage": "https://...",
     "requires": {"workshop": "0.10.0", "kit": "0.7.0"}, "lab": {"state": 1}, "addons": ["WuxianVoice"],
     "pack": {"exclude": ["models/*"]},
     "run": ["python", "-m", "voice"], "python": "tts/.venv/Scripts/python.exe", "env": {"K": "V"}, "pass": ["HF_HOME"],
     "start": "use" | "workshop", "docs": "AGENT.md", "skills": "skills",
     "adds": {"guild": {"wake": "lookup", "skill": "skills/guild-chat.md"}},
     "apps": [{"app": "companion", "title": "语音搭子", "prompt": "companion", "link": "live",
               "controls": ["stop", {"cmd": "mute", "call": "mute", "args": {"on": true}}],
               "reactions": [{"hear": "game:combat.start", "call": "voice.say", "args": {"pool": "elite"},
                              "activity": ["normal", "lively"]}]}]}

id:^[a-z][a-z0-9_]{0,23}$, not a WuxianKit extension's (chat game route sense guide data tune gate codex guides, and
the ids the installed WuxianKit lists: taken) and not local, wb or wk. title: at most 48 bytes. author: a short text;
homepage: an http(s) address. requires: the lowest versions it runs with, {workshop?, kit?}, each dot-separated numbers
(unmet() says which are not met). lab (a preview): the lab modules of WuxianKit it uses, {module id: the lowest version,
a whole number from 1} (validate.check_lab; an addon says the same in its .toc's ## X-Wuxian-Lab: state 1, sm 1). The
player switches a module on in the game; the workshop only says which of them the game does not give
(validate.lab_unmet). addons: its game half, the names of addon folders it brings in addons/<Name>/ (each
with its .toc; at most ADDONS_MOST), which the workshop installs into the game's AddOns (local/gameside.py). pack:
{exclude: [patterns]}, what `wuxian ext pack` leaves out besides its own list (local/pack.py). run: the argv, relative to the folder; a first item "python" is the manifest's
`python` (relative to the folder), else the workshop's own interpreter. env: variables set for the process; pass: at
most PASS_MOST names of the player's environment variables it also gets (the process starts with a short list of the
system's, not with the whole environment). start: use (the default: started by the first call of one of its
capabilities) or workshop (started with the daemon: a model to warm up; what an extension that drives an app is,
written or not). docs: default AGENT.md when there is one; skills: default skills/ when there is one.

An extension is in the game, on this computer, or both (where_of): game (addons and no run: WuxianKit runs it in the
game, the workshop starts no process; its id is the one its addon's .toc says in ## X-WuxianKit-Extension, so the id
the game lists is its own and not taken; python, env, pass, start, apps and adds mean nothing to it; docs: default
addons/<its first addon>/AGENT.md, which the game's side shows), local (run and no addons) or both (run and addons: the
game half is another extension of WuxianKit's, <id>_game as new_extension writes it). run or addons: one of them it has.

adds: what it adds to apps, its own or others', by app id (at most ADDS_MOST): wake, a see capability of its own that
reads every wake of that app before the agent gets it and answers the facts to note on it (the capability's name without
the extension's id, or {call: name, timeout: seconds, default 3 and at most 10}); skill, a Markdown file in the
extension's folder that is appended to the skill the app's prompt names. That wake is a see capability it has is known
once it described itself (adds_problems).

apps: kit.app.open's fields without temp and launch; the daemon declares them (kit.app.declare) after every
kit.ready. driver (DRIVERS): "agent", the default (an agent runs the app by the skill its prompt names: the field is
left out of the declaration), or "local": the extension's own program runs it (the SDK's @ext.app) and the workshop
keeps it open while that program runs (local/drive.py). What follows from "local" is worked out here, not written:
the extension starts with the workshop (start "use" beside it is an error) and needs WuxianKit DRIVER_KIT (requires.kit
is at least that); minutes beside it is an error (it has no end); it needs no prompt, and one it has is a warning,
nobody uses it. link: "live" (LINKS: the link to the game is kept open while the app runs, for reactions and quick
replies; left out: opened when there is something to send; WuxianKit says so in its kit.app events). Two things are
the workshop's and do not reach WuxianKit: reactions (at most APP_REACTIONS_MOST; a reaction's fields without id and
owner: the workshop sets them while the app runs and clears them when it stops; call is a whole capability id, this
extension's, another's or the game's; activity, the app's activities it calls in, which needs the app to have a
pace); and, in a control {cmd, label}, call and args: the
name of a capability of this extension's own that the workshop calls when the player gives that control, with args (an
object, at most CONTROL_ARGS_MAX bytes of JSON; {} when none) as its arguments.

The description (initialize's answer): {protocol: 2, capabilities: [cap], sources: [src], options: [opt], apps: [the
ids of the apps its program drives: the manifest's apps with driver "local", no more and no less (driven_problem)],
hears?: [{entry, when?}]: what it hears while its process runs (the SDK's @ext.on; at most HEARS_MOST, each entry and
when as a reaction's hear and when are written, checked by the same rules: validate.check_hears; left out when it hears
nothing)};
cap = {name, kind: see | keep | point, title, doc, args: {name: spec}, timeout?: seconds (default 30, at most 600)}; a
name is dotted parts (pool.list), its tool wk_<id>_<name with _ for the dots> at most 48 characters and no other
capability's; an argument's spec as WuxianKit's capabilities write it (mcp/kit_table.py schema()): string number boolean table
any, a | b for either, words that are no type names an enumeration, a trailing ? optional. src = {name, title, doc};
opt = {name, kind: boolean | text | number | choice, title, default, hint?, choices?: [{value, label}], min?, max?,
step?, unit?}. say and do (proposals the player confirms) come in a later step: refused now (bad_capability).
The checks the SDK makes too (names, specs, option values, the whole description: check_description and its parts) are
validate.py's, under their names here as well. Standard library only.
"""
import copy
import functools
import json
import re
from pathlib import Path

from . import reactions as R
from . import validate as V
from .validate import (APP_ID_HINT, ARG_NAME, ARG_NAME_HINT, CAP_NAME, CAP_NAME_HINT, CAP_NAME_MAX,  # noqa: F401
                       DEFAULTS, HEAR_HINT, HEARS_MOST, KINDS, check_hears, check_lab, lab_unmet, lab_unmet_text, rules,
                       LATER_KINDS, OPTION_KINDS, OPTION_NAME, OPTION_NAME_HINT, PROTOCOL, SOURCE_NAME, SOURCE_NAME_HINT,
                       SPEC_HINT, TEXT_MOST, TIMEOUT_DEFAULT, TIMEOUT_MOST, TITLE_MAX, TOOL_NAME_MAX, TYPES, arg_problem,
                       cap_name_problem, check_capability, check_description, check_option, check_report, check_source,
                       errors_in,
                       finite, problem, text_of, timeout_problem, tool_name, value_problem)

MANIFEST = "wuxian-extension.json"
ID = re.compile(r"^[a-z][a-z0-9_]{0,23}\Z")           # an extension's id: the kit's local.id, kept to 24 for the
                                                     # tools' names (an app's: validate.rules())
# WuxianKit's own extensions (0.10.2's builtin ones and the official guides): only while no manifest of the game's
# WuxianKit that marks them (its entries' builtin / official) is known (use_kit)
KIT_EXTENSIONS = ("chat", "game", "route", "sense", "guide", "data", "tune", "gate", "codex", "guides")
NOT_IDS = ("local", "wb", "wk", "kit")
RESERVED = KIT_EXTENSIONS + NOT_IDS
OWN = KIT_EXTENSIONS                                # in force: kit_extensions()


def own_of(manifest):
    """WuxianKit's own extensions as its manifest marks them (entries with builtin or official true); None when the
    manifest does not say (none, or a WuxianKit before official: its builtin alone leaves the guides out)"""
    exts = manifest.get("extensions") if isinstance(manifest, dict) else None
    if not isinstance(exts, list) or not any(isinstance(e, dict) and "official" in e for e in exts):
        return None
    return tuple(e["id"] for e in exts if isinstance(e, dict) and isinstance(e.get("id"), str)
                 and (e.get("builtin") is True or e.get("official") is True))


def use_kit(manifest):
    """the game's WuxianKit manifest in force (None: none known): its limits are the rules (validate.use_limits), its
    builtin and official extensions the ids no local extension may have"""
    global OWN
    V.use_limits(manifest.get("limits") if isinstance(manifest, dict) else None)
    OWN = own_of(manifest) or KIT_EXTENSIONS


def kit_extensions():
    """WuxianKit's own extensions now (its manifest's, else KIT_EXTENSIONS)"""
    return OWN
NOTES_MAX = 400
NOT_IN_APP = ("temp", "launch")
DRIVERS = ("agent", "local")                        # who runs an app: an agent by its skill, or the extension's program
DRIVER_KIT = "0.7.0"           # the WuxianKit that takes what the workshop hands it: a list of local extensions, an
                               # app it keeps open, the reports (daemon/service.py KIT_NEEDS is this)
STARTS = ("use", "workshop")
ADDS_MOST = 8
ADDS_FIELDS = ("wake", "skill")
WAKE_FIELDS = ("call", "timeout")
WAKE_TIMEOUT, WAKE_TIMEOUT_MOST = 3.0, 10.0
APP_REACTIONS_MOST = 16
REACTION_FIELDS = R.DECLARED                        # hear when call args item cooldown activity note
LINKS = ("live",)                                   # an app's link: kept open while it runs (left out: when needed)
CONTROLS_MOST = 12                     # as WuxianKit takes them: its own words and the app's {cmd, label} together
CORE_CONTROLS = ("mute", "unmute", "less", "more", "test", "pause", "resume", "stop")   # WuxianKit's own controls
CONTROL_FIELDS = ("cmd", "label", "call", "args")
CONTROL_ARGS_MAX = 2048                # bytes of a control's args as compact JSON
CONTROL_CMD = re.compile(r"^[a-z][a-z0-9_]{0,23}\Z")
PASS_MOST = 16
ENV_NAME = re.compile(r"^[A-Za-z_][A-Za-z0-9_()]{0,63}\Z")
FIELDS = ("id", "title", "version", "notes", "author", "homepage", "requires", "lab", "addons", "pack", "run", "python",
          "env", "pass", "start", "docs", "skills", "apps", "adds")
AUTHOR_MAX = 64
HOMEPAGE_MAX = 200
REQUIRES = ("workshop", "kit")                      # what a manifest may ask a lowest version of
VERSION = re.compile(r"^\d{1,6}(\.\d{1,6}){0,3}\Z")
ADDONS_DIR = "addons"                               # <folder>/addons/<Name>/: the game half
ADDONS_MOST = 8
ADDON_FOLDER = re.compile(r"^[A-Za-z0-9_][A-Za-z0-9_.!-]{0,63}\Z")   # as extensions.FOLDER
ADDONS_TAKEN = ("wuxiankit",)                       # besides the workshop's own (installer.addons.OURS) and Blizzard_*
EXCLUDE_MOST = 64
REMOVED = {"annotate": "adds says it now: {\"<app>\": {\"wake\": \"<capability name>\"}}",
           "extends": "adds says it now: {\"<app>\": {\"skill\": \"skills/<file>.md\"}}, by the app's id"}


class ManifestError(Exception):
    """a manifest that cannot be used: its problems (the errors first)"""

    def __init__(self, problems):
        self.problems = problems
        first = next((p for p in problems if p["level"] == "error"), problems[0])
        super().__init__(f"{first['where']}: {first['message']}" + (f" ({first['hint']})" if first.get("hint") else ""))


def locate(path):
    """(folder, manifest file) of a path that names an extension: its folder, or its manifest"""
    p = Path(path)
    if p.name.lower() == MANIFEST and not p.is_dir():
        return p.parent, p
    return p, p / MANIFEST


def id_problem(value, where="id", taken=()):
    """the problem with an extension's id, or None. taken: the ids of the extensions the installed WuxianKit lists (the
    game's own and other addons'; a list, or id -> the addon that brings it), which a local extension cannot have
    either"""
    if not isinstance(value, str) or not ID.match(value):
        return problem("error", where, f"{value!r} is not an extension id",
                       "lowercase letters, digits and _, a letter first, at most 24 characters (voice, my_tool)")
    own = kit_extensions()
    if value in own or value in NOT_IDS or value in rules()["extension.reserved"]:
        return problem("error", where, f"{value!r} is taken",
                       "WuxianKit's own extensions (" + ", ".join(own) + ") and local, wb, wk, kit, "
                       + ", ".join(rules()["extension.reserved"]) + " are reserved: choose another id")
    if value in set(taken or ()):
        return problem("error", where, f"{value!r} is taken",
                       "an extension of WuxianKit in this game has that id (wk_kit_extensions lists them): choose "
                       "another id")
    return None


def version_tuple(v):
    """a version of dot-separated numbers as a tuple to compare; None when it is not one"""
    if not isinstance(v, str) or not VERSION.match(v.strip()):
        return None
    return tuple(int(p) for p in v.strip().split("."))


def unmet(requires, workshop=None, kit=None):
    """what of a manifest's requires is not met by these versions: [{what: "workshop" | "kit", needs, has}]. A version
    that is not known (None), or not dot-separated numbers (a development build), is not judged"""
    out = []
    for what, has in (("workshop", workshop), ("kit", kit)):
        needs = (requires or {}).get(what)
        a, b = version_tuple(needs), version_tuple(has)
        if a is None or b is None:
            continue
        n = max(len(a), len(b))
        if b + (0,) * (n - len(b)) < a + (0,) * (n - len(a)):
            out.append(dict(what=what, needs=needs, has=has))
    return out


def never_raises(check):
    """(check_manifest) whatever is written in a manifest is a problem of the manifest, never an exception of its
    check: a number no float holds, a nesting too deep to walk, a string that is no text. Whoever reads the folders
    (the list, a look at the extensions folder, a removal) goes on with the others"""
    @functools.wraps(check)
    def checked(path, taken=()):
        try:
            return check(path, taken)
        except (RecursionError, OverflowError, UnicodeError) as e:
            return None, [problem("error", MANIFEST, f"it cannot be checked ({type(e).__name__}: {str(e)[:120]})",
                                  "write plain values: short texts, numbers of a sensible size, no deep nesting")]
    return checked


@never_raises
def check_manifest(path, taken=()):
    """(manifest or None, problems) of an extension's folder (or its manifest file); taken: id_problem's (an id the
    game lists from one of a game-only extension's own addons is that extension's, not taken). The manifest
    as the host uses it: {id, title, version, notes, author, homepage, requires, lab, addons, pack, run, python, env,
    pass, start, docs, skills, apps, adds, folder, file, where, game, game_lab}; lab {module id: lowest version}
    (maybe none) and game_lab the same of its addons' .toc files (addon_lab; lab_of: both together); where game | local | both (where_of), run [] and game
    [the ids its addons' .toc files give WuxianKit] for one in the game; author and homepage a text or None, requires {workshop?, kit?},
    addons [names] (maybe none), pack {exclude: [patterns]}; docs and skills absolute paths or None, python an absolute path or None, pass [names], adds {app: {wake: {call: "<id>.<name>",
    timeout} | None, skill: absolute path | None}}, every app with reactions [{hear, when, call, args, item, cooldown,
    activity, note}] (maybe none), its link "live" when it gives one, and its controls as written (strings, or
    {cmd, label?, call?, args?} with call a capability's name without the id). An extension with an app of driver
    "local" has start "workshop" and requires.kit DRIVER_KIT or more, whatever it wrote"""
    folder, file = locate(path)
    where = MANIFEST
    out = []
    try:
        raw = file.read_text(encoding="utf-8-sig")
    except FileNotFoundError:
        return None, [problem("error", where, f"there is no {MANIFEST} in {folder}",
                              "new_extension makes an extension folder with one; extension_guide shows its fields")]
    except (OSError, UnicodeDecodeError) as e:
        return None, [problem("error", where, f"it cannot be read: {e}", "save it as UTF-8")]
    try:
        d = json.loads(raw)
    except ValueError as e:
        return None, [problem("error", where, f"it is not valid JSON: {e}",
                              "JSON has no comments and no trailing commas; strings in double quotes")]
    except RecursionError:
        return None, [problem("error", where, "it is nested too deep to read", "a manifest is a few levels deep")]
    if not isinstance(d, dict):
        return None, [problem("error", where, "it must be a JSON object", '{"id": "...", "title": "...", "run": [...]}')]
    try:
        json.dumps(d, ensure_ascii=False).encode("utf-8")
    except UnicodeEncodeError:                             # "\ud800": it could not be written to a file or shown
        return None, [problem("error", where, "it has half of a surrogate pair (an escape such as \\ud800 alone), "
                                              "which is no character",
                              "write the character itself, or both halves of its escape")]

    def field(name):
        return f"{where}: {name}"

    for name in sorted(set(d) - set(FIELDS)):
        if name in REMOVED:
            out.append(problem("error", field(name), f"there is no {name} any more", REMOVED[name]))
        else:
            out.append(problem("warning", field(name), "this field means nothing to 无限工坊",
                               "the fields: " + ", ".join(sorted(FIELDS))))
    eid = d.get("id")
    in_game = d.get("run") is None and isinstance(d.get("addons"), list) and bool(d.get("addons"))
    if in_game:                                            # the id the game lists from its own addon is its own
        taken = not_own(taken, d["addons"])
    bad = id_problem(eid, field("id"), taken)
    if bad:
        out.append(bad)
    title = d.get("title") if d.get("title") is not None else eid
    title = text_of(title, rules()["local.title.bytes"])
    if title is None:
        out.append(problem("error", field("title"), f"a title is some text of at most {rules()['local.title.bytes']} "
                                                    "bytes",
                           "the name the player sees, such as \"声音\" (about 16 Chinese characters at most)"))
    version = d.get("version")
    if version is not None and not text_of(version, 32):
        out.append(problem("error", field("version"), "a version is a short text", '"0.1.0"'))
    notes = d.get("notes")
    if notes is not None and text_of(notes, NOTES_MAX) is None:
        out.append(problem("error", field("notes"), "notes are one line of text", "what the extension does, briefly"))
    author = d.get("author")
    if author is not None and text_of(author, AUTHOR_MAX) is None:
        out.append(problem("error", field("author"), f"author is a short text (at most {AUTHOR_MAX} bytes)",
                           "who wrote the extension: a name"))
    homepage = d.get("homepage")
    if homepage is not None and not (isinstance(homepage, str) and len(homepage) <= HOMEPAGE_MAX
                                     and re.match(r"^https?://[^\s\"'<>]+\Z", homepage)):
        out.append(problem("error", field("homepage"), "homepage is an http(s) address",
                           '"https://example.com/my-extension"'))
        homepage = None
    requires = check_requires(d.get("requires"), field("requires"), out)
    lab = check_lab(d.get("lab"), out, field("lab"))
    addons = check_addons(d.get("addons"), folder, field("addons"), out)
    pack = check_pack(d.get("pack"), field("pack"), out)
    run = d.get("run")
    in_game = run is None and bool(addons)                 # in the game only: no process
    if in_game:
        return game_manifest(d, folder, file, eid, title, version, notes, author, homepage, requires, addons, pack, out,
                             lab)
    if run is None and d.get("addons"):
        pass                                               # in the game only, and its addons are wrong (said above)
    elif run is None:
        out.append(problem("error", field("run"), "it has neither run nor addons",
                           'run: the command of its process, ["python", "main.py"]; addons: the game addons it brings, '
                           '["MyAddon"] (in addons/MyAddon/); an extension has one of them, or both'))
    elif not isinstance(run, list) or not run or not all(isinstance(a, str) for a in run) or not run[0].strip():
        out.append(problem("error", field("run"), "run is the command that starts it, a list of arguments",
                           '["python", "main.py"] or ["python", "-m", "voice"]; relative to the extension folder; '
                           '"python" is the manifest\'s python, else 无限工坊\'s own'))
        run = None
    python = d.get("python")
    python_path = None
    if python is not None:
        if not text_of(python):
            out.append(problem("error", field("python"), "python is the path of a python.exe",
                               "relative to the extension folder, such as \".venv/Scripts/python.exe\""))
        else:
            python_path = Path(python) if Path(python).is_absolute() else folder / python
            if not python_path.is_file():
                out.append(problem("error", field("python"), f"there is no {python_path}",
                                   "make the virtual environment, or leave python out to use 无限工坊's own Python"))
    env = d.get("env") or {}
    if not isinstance(env, dict) or not all(isinstance(k, str) and k and "=" not in k and isinstance(v, str)
                                            for k, v in env.items()):
        out.append(problem("error", field("env"), "env is the environment variables, name -> text",
                           '{"MY_SETTING": "1"}; secrets do not belong in the manifest'))
        env = {}
    passed = check_pass(d.get("pass"), field("pass"), out)
    start = d.get("start")
    written = start is not None
    if start is None:
        start = "use"
    if start not in STARTS:
        out.append(problem("error", field("start"), f"start is \"use\" or \"workshop\", not {start!r}",
                           "use: started by the first call of one of its capabilities; workshop: started with 无限工坊 "
                           "(for a model that takes long to load)"))
        start = "use"
    docs = locate_file(folder, d.get("docs"), "AGENT.md", False, field("docs"), out)
    skills = locate_file(folder, d.get("skills"), "skills", True, field("skills"), out)
    if docs is None and d.get("docs") is None:
        out.append(problem("warning", field("docs"), "there is no AGENT.md",
                           "write one: wk_docs {\"extension\": id} shows it to the agent before it uses the tools"))
    apps = check_apps(d.get("apps"), field("apps"), out)
    driven = [a["app"] for a in apps if a.get("driver") == "local"]
    if driven:                                             # what follows from driver "local", written or not
        if written and start == "use":
            out.append(problem("error", field("start"),
                               f"the app {', '.join(driven)} is driven by this extension (driver \"local\"), so it "
                               f"starts with 无限工坊: start \"use\" cannot be",
                               "leave start out"))
        start = "workshop"
        if version_tuple(requires.get("kit")) is None or version_tuple(requires["kit"]) < version_tuple(DRIVER_KIT):
            requires = dict(requires, kit=DRIVER_KIT)
    adds = check_adds(d.get("adds"), eid, folder, field("adds"), out)
    manifest = dict(id=eid, title=title, version=text_of(version, 32) if version is not None else None,
                    notes=text_of(notes, NOTES_MAX) if notes is not None else None,
                    author=text_of(author, AUTHOR_MAX) if author is not None else None, homepage=homepage,
                    requires=requires, lab=lab, addons=addons, pack=pack, run=list(run or []),
                    python=str(python_path) if python_path is not None else None, env=dict(env), start=start,
                    docs=str(docs) if docs else None, skills=str(skills) if skills else None, apps=apps, adds=adds,
                    folder=str(folder), file=str(file), where="both" if addons else "local", game=[],
                    game_lab=game_lab(folder, addons))
    manifest["pass"] = passed
    if addons:
        manifest["game"] = [g for _, g in game_ids(folder, addons)]
    return (None if errors_in(out) else manifest), out


NOT_IN_GAME = ("python", "env", "pass", "start", "apps", "adds")   # what only an extension with a process has


def not_own(taken, addons):
    """taken (id_problem's) for an extension in the game only that brings addons: without the ids the game lists from
    those addons, which are its own. Only a mapping id -> addon says whose an id is; a list stays as it is"""
    if not isinstance(taken, dict):
        return taken
    own = {a.lower() for a in addons or () if isinstance(a, str)}
    return [i for i, addon in taken.items() if not (isinstance(addon, str) and addon.lower() in own)]


def where_of(manifest):
    """where a manifest's extension is: "game" (addons and no run: WuxianKit runs it, no process here), "local" (run
    and no addons) or "both" (run and addons)"""
    if not manifest.get("run"):
        return "game"
    return "both" if manifest.get("addons") else "local"


def raw_where(folder):
    """where an extension is by its manifest file as it is written, whatever its check says of it: "game" (a list of
    addons that is not empty, and no run), "local", "both"; None when the file cannot be read or has neither. What is
    asked before anything of it runs (Host.allow): one in the game only starts no process on this computer"""
    try:
        raw = json.loads(locate(Path(folder))[1].read_text(encoding="utf-8-sig"))
    except (OSError, ValueError, TypeError, RecursionError):
        return None
    if not isinstance(raw, dict):
        return None
    addons = isinstance(raw.get("addons"), list) and bool(raw["addons"])
    if raw.get("run") is None:
        return "game" if addons else None
    return "both" if addons else "local"


def game_ids(folder, addons):
    """[(addon, id)] of the extensions the addons an extension brings give WuxianKit: each .toc's
    ## X-WuxianKit-Extension"""
    from ..installer.addons import read_toc
    out = []
    for name in addons or ():
        toc = addon_toc(Path(folder) / ADDONS_DIR / name)
        try:
            gid = (read_toc(toc) or {}).get("X-WuxianKit-Extension") if toc else None
        except OSError:
            gid = None
        if isinstance(gid, str) and ID.match(gid.strip()):
            out.append((name, gid.strip()))
    return out


def addon_lab(folder, name):
    """{module id: lowest version} of the lab modules the addon addons/<name> of an extension declares: its .toc's
    ## X-Wuxian-Lab: state 1, sm 1 (validate.parse_lab); {} when it has none"""
    from ..installer.addons import read_toc
    toc = addon_toc(Path(folder) / ADDONS_DIR / name)
    try:
        fields = (read_toc(toc) or {}) if toc else {}
    except OSError:
        fields = {}
    return V.parse_lab(next((v for k, v in fields.items() if k.lower() == V.LAB_FIELD.lower()), None))


def game_lab(folder, addons):
    """addon_lab of all the addons an extension brings, the higher version where two name a module"""
    out = {}
    for name in addons or ():
        for k, v in addon_lab(folder, name).items():
            out[k] = max(out.get(k, 0), v)
    return dict(sorted(out.items()))


def lab_of(manifest):
    """{module id: lowest version} of the lab modules an extension uses: its manifest's lab and its addons' .toc
    (game_lab), the higher version where both name a module"""
    out = dict((manifest or {}).get("lab") or {})
    for k, v in ((manifest or {}).get("game_lab") or {}).items():
        out[k] = max(out.get(k, 0), v)
    return dict(sorted(out.items()))


def game_manifest(d, folder, file, eid, title, version, notes, author, homepage, requires, addons, pack, out,
                  lab=None):
    """(check_manifest) the rest of a manifest with addons and no run: an extension in the game only (its lab is kept
    as written: what WuxianKit reads is each addon's .toc, ## X-Wuxian-Lab)"""

    def field(name):
        return f"{MANIFEST}: {name}"

    for name in NOT_IN_GAME:
        if d.get(name) is not None:
            out.append(problem("warning", field(name), f"{name} means nothing without run",
                               "an extension in the game only has no process on this computer: its addon declares "
                               "what it has (WuxianKit:Extension, Kit:App); leave the field out, or add run"))
    ids = game_ids(folder, addons)
    if isinstance(eid, str) and eid not in [g for _, g in ids]:
        out.append(problem("warning", field("id"), f"none of its addons is the WuxianKit extension {eid}",
                           f"the .toc of {ADDONS_DIR}/{addons[0]} says ## X-WuxianKit-Extension: {eid}, and its Lua "
                           f"WuxianKit:Extension(\"{eid}\", ...): the id here and the id in the game are one"))
    given = d.get("docs")
    docs = locate_file(folder, given, f"{ADDONS_DIR}/{addons[0]}/AGENT.md", False, field("docs"), out)
    if docs is None and given is None:
        out.append(problem("warning", field("docs"), f"there is no {ADDONS_DIR}/{addons[0]}/AGENT.md",
                           "write one: wk_docs {\"extension\": id} shows it to the agent before it uses the tools"))
    skills = locate_file(folder, d.get("skills"), f"{ADDONS_DIR}/{addons[0]}/skills", True, field("skills"), out)
    manifest = dict(id=eid, title=title, version=text_of(version, 32) if version is not None else None,
                    notes=text_of(notes, NOTES_MAX) if notes is not None else None,
                    author=text_of(author, AUTHOR_MAX) if author is not None else None, homepage=homepage,
                    requires=requires, lab=dict(lab or {}), addons=addons, pack=pack, run=[], python=None, env={},
                    start="use",
                    docs=str(docs) if docs else None, skills=str(skills) if skills else None, apps=[], adds={},
                    folder=str(folder), file=str(file), where="game", game=[g for _, g in ids],
                    game_lab=game_lab(folder, addons))
    manifest["pass"] = []
    return (None if errors_in(out) else manifest), out


def check_requires(requires, where, out):
    """a manifest's requires as kept: {workshop?: version, kit?: version}"""
    if requires is None:
        return {}
    if not isinstance(requires, dict):
        out.append(problem("error", where, "requires is the lowest versions the extension runs with",
                           '{"workshop": "0.10.0", "kit": "0.7.0"}; leave out what does not matter'))
        return {}
    kept = {}
    for name in sorted(requires, key=str):
        value = requires[name]
        if name not in REQUIRES:
            out.append(problem("warning", f"{where}.{name}", "this means nothing to 无限工坊",
                               "requires knows: " + ", ".join(REQUIRES)))
        elif version_tuple(value) is None:
            out.append(problem("error", f"{where}.{name}", f"{value!r} is not a version",
                               'dot-separated numbers, such as "0.9.13"'))
        else:
            kept[name] = value.strip()
    return kept


def addon_toc(folder):
    """the .toc of an addon folder an extension brings: <Name>.toc, else <Name>_<flavour>.toc; None when there is none"""
    folder = Path(folder)
    exact = folder / f"{folder.name}.toc"
    if exact.is_file():
        return exact
    try:
        found = sorted(p for p in folder.glob(f"{folder.name}_*.toc") if p.is_file())
    except OSError:
        return None
    return found[0] if found else None


def check_addons(addons, folder, where, out):
    """a manifest's addons as kept: the names of the addon folders in <folder>/addons, each there with its .toc"""
    if addons is None:
        return []
    hint = (f'["WuxianVoice"]: the folder {ADDONS_DIR}/WuxianVoice with WuxianVoice.toc in it; 无限工坊 installs it '
            f"into the game's AddOns")
    if not isinstance(addons, list) or not all(isinstance(a, str) for a in addons):
        out.append(problem("error", where, "addons is the names of the addon folders the extension brings", hint))
        return []
    if len(addons) > ADDONS_MOST:
        out.append(problem("error", where, f"at most {ADDONS_MOST} addons", "one addon is the usual"))
        return []
    from ..installer.addons import OURS
    ours = {name.lower() for name in OURS} | set(ADDONS_TAKEN)
    kept, seen = [], set()
    for i, name in enumerate(addons):
        at = f"{where}[{i}]"
        if not ADDON_FOLDER.match(name):
            out.append(problem("error", at, f"{name!r} is not an addon folder's name",
                               "letters, digits, _ . ! and -, at most 64 characters, no path: " + hint))
            continue
        low = name.lower()
        if low in ours or low.startswith("blizzard_") or low.startswith("wowbridge"):
            out.append(problem("error", at, f"{name} is not an extension's to bring",
                               "无限工坊's, WuxianKit's and the game's own addons are not part of an extension: name "
                               "the addon after the extension, such as WuxianVoice"))
            continue
        if low in seen:
            out.append(problem("error", at, f"{name} is named twice", "name each addon once"))
            continue
        seen.add(low)
        source = Path(folder) / ADDONS_DIR / name
        if not source.is_dir():
            out.append(problem("error", at, f"there is no {source}",
                               f"the addon's files go in {ADDONS_DIR}/{name}/ of the extension folder"))
            continue
        if addon_toc(source) is None:
            out.append(problem("error", at, f"there is no {name}.toc in {source}",
                               "an addon folder needs a .toc named after it"))
            continue
        kept.append(name)
    return kept


def check_pack(pack, where, out):
    """a manifest's pack as kept: {exclude: [patterns]}"""
    if pack is None:
        return dict(exclude=[])
    hint = '{"exclude": ["models/*", "*.wav"]}: patterns of paths relative to the extension folder, / between parts'
    if not isinstance(pack, dict):
        out.append(problem("error", where, "pack says what a package of the extension leaves out", hint))
        return dict(exclude=[])
    for name in sorted(set(pack) - {"exclude"}, key=str):
        out.append(problem("warning", f"{where}.{name}", "this means nothing to 无限工坊", "pack knows: exclude"))
    exclude = pack.get("exclude")
    if exclude is None:
        return dict(exclude=[])
    if (not isinstance(exclude, list) or len(exclude) > EXCLUDE_MOST
            or not all(isinstance(p, str) and p.strip() and len(p) <= 200 and "\\" not in p and not p.startswith("/")
                       and ".." not in p.split("/") for p in exclude)):
        out.append(problem("error", f"{where}.exclude", f"exclude is at most {EXCLUDE_MOST} patterns", hint))
        return dict(exclude=[])
    return dict(exclude=[p.strip() for p in exclude])


def locate_file(folder, given, default, is_dir, where, out):
    """the absolute path a docs / skills field names (default: the default name when it is there), or None. What it
    names is shown to the agent, so it is in the extension folder: a path that leads out of it (an absolute one, ..,
    a link to somewhere else) is not taken"""
    if given is not None and (not text_of(given) or Path(given).is_absolute() or Path(given).drive):
        out.append(problem("error", where, "a path relative to the extension folder", f'"{default}"'))
        return None
    p = folder / (default if given is None else given)
    try:
        base, real = Path(folder).resolve(), p.resolve()
        inside = base in real.parents or (is_dir and real == base)
        there = p.is_dir() if is_dir else p.is_file()
    except (OSError, ValueError):
        inside, there = True, False
    if not inside:
        out.append(problem("error" if given is not None else "warning", where,
                           f"{default if given is None else given} is not in the extension folder",
                           "keep what the agent reads in the extension's own folder"))
        return None
    if not there:
        if given is not None:
            out.append(problem("warning", where, f"there is no {p}", "make it, or leave the field out"))
        return None
    return p


def check_pass(names, where, out):
    """the manifest's pass as the host uses it: the names of the player's environment variables the process also gets"""
    if names is None:
        return []
    example = '["HF_HOME", "HTTPS_PROXY"]'
    if not isinstance(names, list):
        out.append(problem("error", where, "pass is a list of the names of environment variables", example))
        return []
    if len(names) > PASS_MOST:
        out.append(problem("error", where, f"at most {PASS_MOST} names",
                           "name only the variables it needs; a fixed value goes in env"))
        return []
    kept, seen = [], set()
    for i, name in enumerate(names):
        if not isinstance(name, str) or not ENV_NAME.match(name):
            out.append(problem("error", f"{where}[{i}]", f"{name!r} is not the name of an environment variable",
                               "a name such as \"HF_HOME\": letters, digits and _, no value (a value goes in env)"))
            continue
        if name.upper() not in seen:                 # Windows reads the names without case
            seen.add(name.upper())
            kept.append(name)
    return kept


def check_apps(apps, where, out):
    """the manifest's apps: kit.app.declare's fields ({app, title, ...}) with the workshop's two, reactions
    (checked, [] when none) and the controls' call and args; the bad ones are problems"""
    if apps is None:
        return []
    if not isinstance(apps, list):
        out.append(problem("error", where, "apps is a list of app declarations",
                           '[{"app": "companion", "title": "语音搭子", "prompt": "companion", "hear": [...]}]'))
        return []
    kept, seen = [], set()
    for i, a in enumerate(apps):
        at = f"{where}[{i}]"
        if not isinstance(a, dict):
            out.append(problem("error", at, "an app is a JSON object", "kit.app.open's fields"))
            continue
        aid = a.get("app")
        why = rules().app_id_problem(aid)
        if why:
            out.append(problem("error", f"{at}.app", why, APP_ID_HINT))
            continue
        if aid in seen:
            out.append(problem("error", f"{at}.app", f"the app {aid} is declared twice", "one entry per app"))
            continue
        given = [k for k in NOT_IN_APP if k in a]
        if given:
            out.append(problem("error", at, f"leave out {', '.join(given)}",
                               "无限工坊 declares the app for the extension (kit.app.declare); an agent starts it by its "
                               "prompt"))
            continue
        most = rules()["app.title.bytes"]
        title = text_of(a.get("title") if a.get("title") is not None else aid, most)
        if title is None:
            out.append(problem("error", f"{at}.title", f"a title is some text of at most {most} bytes", "\"语音搭子\""))
            continue
        if a.get("hear") is not None and (not isinstance(a["hear"], list)
                                          or not all(isinstance(h, str) and h.strip() for h in a["hear"])):
            out.append(problem("error", f"{at}.hear", "hear is a list of entries <source>:<what>",
                               '["game:combat", "route:*"]'))
            continue
        heard = [state_hear(h) for h in a.get("hear") or []]            # the state tree's entries as kept
        if None in heard:
            n = heard.index(None)
            out.append(problem("error", f"{at}.hear[{n}]", V.hear_problem(a["hear"][n].strip()),
                               '"state:ui.window.MailFrame"'))
            continue
        most = {"hear": rules()["app.hear.max"], "see": rules()["app.see.max"]}
        over = [k for k, n in most.items() if isinstance(a.get(k), list) and len(a[k]) > n]
        if over:
            out.append(problem("error", f"{at}.{over[0]}", f"{over[0]} is a list of at most {most[over[0]]} entries "
                                                           f"(it has {len(a[over[0]])}): WuxianKit takes no more",
                               "hear a wider entry (\"route:*\") and pass on what the app needs"))
            continue
        driver = a.get("driver")
        if driver is not None and driver not in DRIVERS:
            out.append(problem("error", f"{at}.driver", f"{driver!r} is not a driver",
                               "\"local\": this extension's own program runs the app (the SDK's @ext.app); "
                               "\"agent\" (the default, or leave it out): an agent runs it by its prompt's skill"))
            continue
        if driver == "local" and a.get("prompt") is not None:
            out.append(problem("warning", f"{at}.prompt", "the app is driven by this extension's program "
                                                          "(driver \"local\"): no agent starts it by a prompt",
                               "leave prompt out"))
        if driver == "local" and a.get("minutes") is not None:
            out.append(problem("error", f"{at}.minutes", "the app is driven by this extension's program (driver "
                                                           "\"local\"): it runs while that program does, and has "
                                                           "no end", "leave minutes out"))
            continue
        link = a.get("link")
        if link is not None and link not in LINKS:
            out.append(problem("error", f"{at}.link", f"{link!r} is not a link",
                               "\"live\": 无限工坊 keeps the link to the game open while the app runs (reactions, "
                               "quick replies); leave it out otherwise: the link opens when there is something to "
                               "send"))
            continue
        before = len(errors_in(out))
        reactions = check_reactions(a.get("reactions"), f"{at}.reactions", out)
        controls = check_controls(a.get("controls"), f"{at}.controls", out)
        if any(r.get("activity") for r in reactions) and not a.get("pace"):
            out.append(problem("error", f"{at}.reactions", "a reaction with activity calls only in the activities "
                                                             "named, and this app has no pace: its activity is "
                                                             "never known",
                               '"pace": true in the app (the player then chooses its activity), or leave activity '
                               'out of its reactions'))
        if len(errors_in(out)) > before:
            continue
        seen.add(aid)
        app = dict(a, app=aid, title=title, reactions=reactions)
        if a.get("hear") is not None:
            app["hear"] = heard
        if link is None:
            app.pop("link", None)
        if driver != "local":                      # "agent" is the default: left out
            app.pop("driver", None)
        if controls is not None:
            app["controls"] = controls
        kept.append(app)
    return kept


def state_hear(entry):
    """(check_apps) an app's hear entry as kept: one of the state tree's (state:<path>) as validate.hear_split keeps
    it (the path's case as written, a trailing .* left off), None when its path is none; any other as it is written
    (WuxianKit checks those when the app is declared)"""
    if not entry.strip().startswith(V.STATE_SOURCE + ":"):
        return entry
    parts = V.hear_split(entry.strip())
    return f"{parts[0]}:{parts[1]}" if parts else None


def check_reactions(reactions, where, out):
    """an app's reactions as the daemon sets them ([{hear, when, call, args, item, cooldown, activity, note}]); a bad
    one is an error (activity needs no owner here: the app owns its reactions). Whether call is a capability there is, and of
    a kind a reaction may call, is found when it is set"""
    if reactions is None:
        return []
    example = '[{"hear": "game:combat.start", "call": "<id>.say", "args": {"pool": "combat"}, "cooldown": 30}]'
    if not isinstance(reactions, list):
        out.append(problem("error", where, "reactions is a list of what 无限工坊 does by itself while the app runs", example))
        return []
    if len(reactions) > APP_REACTIONS_MOST:
        out.append(problem("error", where, f"at most {APP_REACTIONS_MOST} reactions in an app",
                           "let one capability decide (hear a wider entry and pass the item), or leave the rest to the "
                           "agent"))
        return []
    kept = []
    for i, spec in enumerate(reactions):
        r, why = reaction_of(spec)
        if why:
            out.append(problem("error", f"{where}[{i}]", why, "such as " + example[1:-1]))
        else:
            kept.append(r)
    return kept


def reaction_of(spec):
    """(a reaction of the manifest as reactions.py would set it, None) or (None, why not). reactions.py checks a spec
    in one async step that also asks what kind of capability call is, which a manifest cannot: so its rules are
    followed here field by field, with its own patterns, limits and its check of when"""
    if not isinstance(spec, dict):
        return None, "a reaction is a JSON object"
    extra = sorted(str(k) for k in spec if k not in REACTION_FIELDS)
    if extra:
        mine = [k for k in extra if k in ("id", "owner")]
        if mine:
            return None, (f"leave out {', '.join(mine)}: 无限工坊 names the reaction and the app owns it (it is set while "
                          "the app runs)")
        return None, f"a reaction has no {', '.join(extra)}; its fields are {', '.join(REACTION_FIELDS)}"
    out = {}
    hear = spec.get("hear")
    parts = R.split(hear) if not isinstance(hear, list) else None
    if not parts and isinstance(hear, str) and hear.startswith(V.STATE_SOURCE + ":"):
        return None, V.hear_problem(hear)
    if not parts:
        return None, ("hear is one entry <source>:<what> (a string, not a list), such as \"game:combat.start\", "
                      "\"route:step\" or a source of an extension on this computer (\"voice:said\")")
    out["hear"] = f"{parts[0]}:{parts[1]}"
    try:
        out["when"] = R.Reactions._check_when(spec.get("when"))
    except R.ReactionError as e:
        return None, str(e)
    call = spec.get("call")
    if not isinstance(call, str) or not R.CAP.match(call):
        return None, ("call is a whole capability id <extension>.<name>, this extension's own too (\"voice.say\"), "
                      "or the game's (\"sense.bags\")")
    out["call"] = call
    args = spec.get("args")
    if args is not None and not isinstance(args, dict):
        return None, "args is an object of the capability's arguments, such as {\"pool\": \"combat_start\"}"
    if args and len(repr(args)) > R.MAX_ARGS:
        return None, f"args are at most about {R.MAX_ARGS} bytes: keep big things in the extension and pass a name"
    out["args"] = copy.deepcopy(args) if args else None
    name = spec.get("item")
    if name is not None:
        if not isinstance(name, str) or not R.ARG.match(name):
            return None, ("item is the name of an argument (letters, digits and _): the whole item heard goes as that "
                          "argument")
        if args and name in args:
            return None, f"item names the argument {name}, which args gives too: name another, or leave it out of args"
    out["item"] = name
    cooldown = spec.get("cooldown", R.DEFAULT_COOLDOWN)
    if cooldown is None:
        cooldown = R.DEFAULT_COOLDOWN
    if isinstance(cooldown, bool) or not isinstance(cooldown, (int, float)) or not 0 <= cooldown <= R.MAX_COOLDOWN:
        return None, (f"cooldown is seconds between two calls of this reaction, 0 to {R.MAX_COOLDOWN} (default "
                      f"{R.DEFAULT_COOLDOWN}; 0: every item that matches calls)")
    out["cooldown"] = cooldown
    try:
        out["activity"] = R.Reactions._check_activity(spec.get("activity"))
    except R.ReactionError as e:
        return None, str(e)
    note = spec.get("note")
    if note is not None and (not isinstance(note, str) or len(note) > R.MAX_NOTE):
        return None, f"note is a line of text (at most {R.MAX_NOTE} characters) saying what the reaction is for"
    out["note"] = " ".join(note.split()) if note else None
    return out, None


def check_controls(controls, where, out):
    """an app's controls as written (None: it gives none): WuxianKit's own words as strings, the app's own as {cmd,
    label}; either may be an object with call, the name of a capability of this extension, and args, its arguments (an
    object). WuxianKit checks the words and labels when the app is declared; here only what the workshop reads"""
    if controls is None:
        return None
    example = ('["stop", {"cmd": "mute", "call": "mute", "args": {"on": true}}, '
               '{"cmd": "again", "label": "再说一遍", "call": "again"}]')
    most = rules()["app.controls.max"]
    if not isinstance(controls, list) or len(controls) > most:
        out.append(problem("error", where, f"controls is a list of at most {most}", example))
        return None
    kept, seen = [], set()
    for i, c in enumerate(controls):
        at = f"{where}[{i}]"
        if isinstance(c, str):
            if c not in CORE_CONTROLS:
                out.append(problem("error", at, f"{c!r} is not one of {', '.join(CORE_CONTROLS)}",
                                   "a control of the app's own is an object {\"cmd\", \"label\"}"))
                continue
            cmd, entry = c, c
        elif isinstance(c, dict):
            for name in sorted(str(k) for k in c if k not in CONTROL_FIELDS):
                out.append(problem("warning", f"{at}.{name}", "this field means nothing in a control",
                                   "the fields: " + ", ".join(CONTROL_FIELDS)))
            cmd = c.get("cmd")
            if not isinstance(cmd, str) or not CONTROL_CMD.match(cmd):
                out.append(problem("error", f"{at}.cmd", f"{cmd!r} is not a control's word",
                                   "lowercase letters, digits and _, a letter first, at most 24 characters"))
                continue
            entry = {"cmd": cmd}
            label = c.get("label")
            if cmd in CORE_CONTROLS:
                if label is not None:
                    out.append(problem("warning", f"{at}.label", f"{cmd} is WuxianKit's own control: it keeps its own "
                                                                 "label", "leave label out, or choose another cmd"))
            else:
                label = text_of(label)
                if label is None or " " in label or len(label.encode("utf-8")) > rules()["app.label.bytes"]:
                    out.append(problem("error", f"{at}.label", "a control of the app's own needs a label",
                                       f"the button's text, one word without spaces, at most "
                                       f"{rules()['app.label.bytes']} bytes (/wk <app> <label> gives it)"))
                    continue
                entry["label"] = label
            call = c.get("call")
            if call is not None:
                if cap_name_problem(call):
                    out.append(problem("error", f"{at}.call", f"{call!r} is no capability name",
                                       "the name of a capability of this extension, without its id (\"mute\"): 无限工坊 "
                                       "calls it when the player gives the control"))
                    continue
                entry["call"] = call
            args = c.get("args")
            if args is not None:
                if not isinstance(args, dict):
                    out.append(problem("error", f"{at}.args", "args is an object: the arguments call gets",
                                       "such as {\"on\": true}; leave it out for none ({})"))
                    continue
                size = len(json.dumps(args, ensure_ascii=False, separators=(",", ":")).encode("utf-8"))
                if size > CONTROL_ARGS_MAX:
                    out.append(problem("error", f"{at}.args", f"args are {size:,} bytes of JSON, at most "
                                                              f"{CONTROL_ARGS_MAX:,}",
                                       "keep big things in the extension and pass a name"))
                    continue
                if call is None:
                    out.append(problem("warning", f"{at}.args", "args go with call: without it nothing is called",
                                       "give call, the capability that gets them, or leave args out"))
                else:
                    entry["args"] = copy.deepcopy(args)
        else:
            out.append(problem("error", at, "a control is a word or an object {cmd, label, call, args}", example))
            continue
        if cmd in seen:
            out.append(problem("error", at, f"the control {cmd} is there twice", "one entry per control"))
            continue
        seen.add(cmd)
        kept.append(entry)
    return kept


def check_adds(adds, eid, folder, where, out):
    """the manifest's adds as the host uses it ({app: {wake: {call, timeout} | None, skill: absolute path | None}});
    the bad ones are problems. Whether wake is a see capability the extension has waits for its description
    (adds_problems). A skill file that is not there or is no UTF-8 is a warning (kept: the skill then says why it is
    missing); a path that leaves the folder an error"""
    if adds is None:
        return {}
    example = '{"guild": {"wake": "lookup", "skill": "skills/guild-chat.md"}}'
    if not isinstance(adds, dict):
        out.append(problem("error", where, "adds is an object, app id -> what the extension adds to that app", example))
        return {}
    if len(adds) > ADDS_MOST:
        out.append(problem("error", where, f"at most {ADDS_MOST} apps", "one entry per app it adds to"))
        return {}
    own = eid if isinstance(eid, str) and ID.match(eid) else None
    base = Path(folder).resolve()
    kept = {}
    for app, a in sorted(adds.items()):
        at = f"{where}.{app}"
        if not rules().app_id(app):
            out.append(problem("error", at, f"{app!r} is not an app id",
                               "one app by its id (lowercase letters, digits and _, at most 24 characters), such as "
                               "\"guild\"; no wildcards"))
            continue
        if not isinstance(a, dict) or not (a.get("wake") is not None or a.get("skill") is not None):
            out.append(problem("error", at, "what it adds to the app is an object with wake, skill or both",
                               example[1:-1].partition(": ")[2]))
            continue
        for name in sorted(str(k) for k in a if k not in ADDS_FIELDS):
            out.append(problem("warning", f"{at}.{name}", "this field means nothing to 无限工坊",
                               "the fields: " + ", ".join(ADDS_FIELDS)))
        before = len(errors_in(out))
        wake = check_wake(a.get("wake"), own, f"{at}.wake", out)
        skill = check_skill(a.get("skill"), base, f"{at}.skill", out)
        if len(errors_in(out)) == before:
            kept[app] = dict(wake=wake, skill=skill)
    return kept


def check_wake(wake, own, where, out):
    """an adds entry's wake as the host uses it: {call: "<id>.<name>", timeout} or None"""
    if wake is None:
        return None
    hint = ("the name of a see capability of this extension, without its id (\"lookup\"), or {\"call\": \"lookup\", "
            "\"timeout\": 5}: it gets {wake} and answers the facts to note on it")
    timeout = WAKE_TIMEOUT
    name = wake
    if isinstance(wake, dict):
        for k in sorted(str(k) for k in wake if k not in WAKE_FIELDS):
            out.append(problem("warning", f"{where}.{k}", "this field means nothing to 无限工坊",
                               "the fields: " + ", ".join(WAKE_FIELDS)))
        name = wake.get("call")
        if wake.get("timeout") is not None:
            timeout = wake["timeout"]
    if cap_name_problem(name):
        out.append(problem("error", where, f"{name!r} is no capability name", hint))
        return None
    if not finite(timeout) or not 0 < timeout <= WAKE_TIMEOUT_MOST:
        out.append(problem("error", f"{where}.timeout", f"timeout is seconds, more than 0 and at most "
                                                        f"{WAKE_TIMEOUT_MOST:g}",
                           "the wake waits that long for the note; leave it out for 3"))
        return None
    return dict(call=f"{own or '?'}.{name}", timeout=float(timeout))


DEVICES = ({"CON", "PRN", "AUX", "NUL", "CONIN$", "CONOUT$"}      # names Windows keeps for devices (pack.py takes no file so named)
           | {f"{d}{n}" for d in ("COM", "LPT") for n in "0123456789¹²³"})


def device_name(part):
    """whether a file name is a device's on Windows (CON, nul.md, COM1.txt): by its name, since newer Windows take
    some of them as files inside a folder and older ones do not"""
    return part.split(".")[0].rstrip(" ").upper() in DEVICES


def check_skill(rel, base, where, out):
    """an adds entry's skill as the host uses it: the absolute path of a file in the extension's folder, or None"""
    if rel is None:
        return None
    if not text_of(rel) or Path(rel).is_absolute() or Path(rel).drive:
        out.append(problem("error", where, "the file is a path relative to the extension folder",
                           '"skills/guild-chat.md"'))
        return None
    p = (base / rel).resolve()
    if base not in p.parents:
        out.append(problem("error", where, f"{rel} is not in the extension folder",
                           "keep the supplement in the extension's own folder, such as skills/<app>.md"))
        return None
    if p.is_dir():
        out.append(problem("error", where, f"{p} is a folder", "name a Markdown file"))
        return None
    if any(device_name(part) for part in Path(rel).parts) or (p.exists() and not p.is_file()):   # reading a device would never end
        out.append(problem("error", where, f"{rel} is not a file", "name a Markdown file, such as skills/<app>.md"))
        return None
    try:
        p.read_bytes().decode("utf-8-sig")
    except FileNotFoundError:
        out.append(problem("warning", where, f"there is no {p}", "write it, or leave skill out"))
    except UnicodeDecodeError:
        out.append(problem("warning", where, f"{p} is not UTF-8", "save it as UTF-8"))
    except OSError as e:
        out.append(problem("warning", where, f"{p} cannot be read: {e.strerror or e}", "check the file"))
    return str(p)


def named_capabilities(manifest):
    """[(where, capability name, what)] of the capabilities of its own a manifest names: what is "wake" (adds),
    "control" (an app's control) or "reaction" (an app's reaction that calls this extension)"""
    eid = (manifest or {}).get("id") or ""
    out = []
    for app, a in sorted(((manifest or {}).get("adds") or {}).items()):
        if a.get("wake"):
            out.append((f"{MANIFEST}: adds.{app}.wake", a["wake"]["call"][len(eid) + 1:], "wake"))
    for i, a in enumerate((manifest or {}).get("apps") or []):
        for j, c in enumerate(a.get("controls") or []):
            if isinstance(c, dict) and c.get("call"):
                out.append((f"{MANIFEST}: apps[{i}].controls[{j}].call", c["call"], "control"))
        for j, r in enumerate(a.get("reactions") or []):
            if r["call"].startswith(eid + "."):
                out.append((f"{MANIFEST}: apps[{i}].reactions[{j}].call", r["call"][len(eid) + 1:], "reaction"))
    return out


def adds_problems(manifest, described):
    """the problems of the capabilities of its own a manifest names (adds' wake, the controls' call, the reactions that
    call it) against what the extension last said of itself (described: its description {capabilities: [{name,
    kind}]}, or None): each one it has, a wake a see capability. Before it described itself: one warning"""
    named = named_capabilities(manifest)
    if not named:
        return []
    eid = manifest["id"]
    if described is None:
        return [problem("warning", MANIFEST, f"the capabilities it names ({', '.join(sorted({n for _, n, _ in named}))}) "
                                             f"are not checked yet: {eid} has not described itself",
                        "extension_load starts it; its capabilities are checked then")]
    caps = {c.get("name"): c for c in described.get("capabilities") or [] if isinstance(c, dict)}
    have = ", ".join(sorted(n for n in caps if isinstance(n, str))) or "none"
    out = []
    for where, name, what in named:
        cap = caps.get(name)
        if cap is None:
            out.append(problem("error", where, f"{eid} has no capability {eid}.{name} (it has: {have})",
                               "declare it, or fix the name: the capability's name" +
                               (" without the extension's id" if what != "reaction" else "")))
        elif what == "wake" and cap.get("kind") != "see":
            out.append(problem("error", where, f"{eid}.{name} is a {cap.get('kind')} capability: a wake's note only "
                                               "reads", "make it a see capability (it answers facts and changes nothing)"))
        elif what == "wake" and "wake" not in (cap.get("args") or {}):
            out.append(problem("warning", where, f"{eid}.{name} takes no argument wake: the wake goes in it",
                               "declare \"wake\": \"table\" in its args"))
    return out



def driven(manifest):
    """the ids of the apps a manifest gives the extension's own program to drive (driver "local"), in its order"""
    return [a["app"] for a in (manifest or {}).get("apps") or [] if a.get("driver") == "local"]


def hears_problems(manifest, described):
    """a warning for an extension whose program hears (its description's hears, the SDK's @ext.on) while its manifest
    starts it with the first call (start "use", or none): it hears nothing until then. [] otherwise"""
    hears = (described or {}).get("hears") or []
    if not hears or manifest.get("start") != "use" or not manifest.get("run"):
        return []
    entries = ", ".join(h["entry"] for h in hears if isinstance(h, dict) and isinstance(h.get("entry"), str))
    return [problem("warning", f"{MANIFEST}: start",
                    f"{manifest['id']} hears {entries}, but with start \"use\" it hears nothing until the first call "
                    f"of one of its capabilities starts it",
                    "to hear all along, write \"start\": \"workshop\" in the manifest (it starts with 无限工坊)")]


def driven_problem(manifest, described):
    """the error of an extension whose program and manifest do not agree on the apps it drives (the manifest's apps
    with driver "local" against the apps its initialize answered; neither may have one the other lacks), or None. Such
    an extension does not start: the game would show an app nobody feeds, or the program wait for wakes that never
    come"""
    want, have = driven(manifest), list((described or {}).get("apps") or [])
    silent = [a for a in want if a not in have]
    unknown = [a for a in have if a not in want]
    if not silent and not unknown:
        return None
    eid, parts, hints = manifest["id"], [], []
    if silent:
        parts.append(f"its manifest gives it the app {', '.join(silent)} to drive (driver \"local\"), which its program "
                     f"does not name (initialize's apps: {', '.join(have) or 'none'})")
        hints.append(f"@ext.app(\"{silent[0]}\") on the function that gets its wakes")
    if unknown:
        parts.append(f"its program drives the app {', '.join(unknown)}, which its manifest does not declare with "
                     f"driver \"local\" (it has: {', '.join(want) or 'none'})")
        hints.append(f'{{"app": "{unknown[0]}", "driver": "local", ...}} in the manifest\'s apps')
    return problem("error", "initialize: apps", f"{eid}: " + "; ".join(parts), "; or ".join(hints))
