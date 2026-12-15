r"""The addons an agent made with the workshop, and the player's way to take them out of the game and put them back.

An agent makes addons right in the game's AddOns folder (new_addon: scaffold.py writes `## X-Made-With: 无限工坊`, or
`Wuxian Workshop` in English, into the .toc). They stay there: the game loads them at every start, with their errors,
and their SavedVariables stay under WTF. made() says which addons are such: one whose .toc (any of its .toc files) says
so ("toc"), or whose kept versions (agent/history.py) begin with a "new" one, which new_addon keeps and pruning never
drops ("history"). Never made: the workshop's own addons (installer.addons.OURS), WuxianKit, Blizzard's, an extension of
WuxianKit (its .toc says ## X-WuxianKit-Extension: new_extension's game half says X-Made-With too), and the folders the
caller names as another's (the extension catalog's, the local extensions' game addons).

Only the player removes one (the App's 插件 page; the MCP `addons` tool marks them, no tool removes them). A removal
moves, it deletes nothing:

    %LOCALAPPDATA%\WuxianWorkshop\removed\<id>\manifest.json          what was moved from where, and what still waits
    %LOCALAPPDATA%\WuxianWorkshop\removed\<id>\addon\<Name>\           the addon's folder
    %LOCALAPPDATA%\WuxianWorkshop\removed\<id>\wtf\Account\...         its SavedVariables files (<Name>.lua, .lua.bak),
                                                                      account-wide and per character, as under WTF

<id> is <yyyymmdd-hhmmss>-<Name>. The folder moves at once (one in use waits like the files). Across volumes (the game
on another drive than %LOCALAPPDATA%) a move is a copy and then the source removed: a folder with a file another program
holds open is not copied at all (it waits, and the error names the file), nor one that is or holds a link (a junction, a
symbolic link: the copy and the removal would reach through it into what it points to; it waits, and the error names the
link); when a file of the source still cannot be removed after the copy, the whole copy stays in the entry, the folder
counts as moved and the files left in AddOns are listed ("left") and removed by settle() once they can be, the folder
too, also when only it stayed (a program has its current folder in it: "left_folder"; a read-only folder loses that
attribute first); a file written or changed in the source while it was copied is not removed: it stays in AddOns
("changed_left"), the copy holds it as it was. Such a move says in the manifest where it is ("moving": copying,
removing): one the process stopped in (the App closed, the daemon killed) is seen to by settle() (the copy whole: the
removal goes on; else the folder in AddOns is made whole from the copy and moved again) and by restore() (the folder
in AddOns made whole from the copy first); the one whole copy is never removed. On one volume a link moves as a link.
The SavedVariables files move only once the folder has moved (while it waits the game still loads the addon, which
would lose its settings) and the game process has exited: the running game writes them again at logout (the addon
stays loaded until the game starts again), so remove() leaves them "waiting" while the game runs and settle() moves
them when the caller says it has stopped (the daemon asks every SETTLE_EVERY seconds and when the game process goes).
restore() puts the folder and the files back; a file the game made again meanwhile stays where it is and ours stays
in the entry (kept). A folder of the addon's name in AddOns that holds only empty folders (what a removal left) is
removed first; one with anything else in it is named and stays. Put back across volumes, a file of the entry's copy
that another program holds open stays in the entry ("left_in_entry", with its size and time as it was copied:
"left_stamps"; one already changed by then counts as changed) and settle() removes it once it can, only as it was then
(one changed since stays, said in "problems"; one of an older record without left_stamps stays as well), the entry too once
nothing else is in it ("entry_left" while a program has its current folder in the emptied entry); a file written into
the copy while it was put back stays ("changed_in_entry").
"""
import errno
import json
import os
import re
import shutil
import stat
import threading
import time
from pathlib import Path

from ..paths import removed_dir
from .history import is_link

MARKS = ("无限工坊", "wuxian workshop")          # ## X-Made-With of scaffold.py (Chinese, English), case ignored
NEVER = ("!wuxianworkshop", "wowbridge", "wowbridge_lab", "wuxiankit")   # the workshop's own and WuxianKit, casefolded
FORMAT = 1
SETTLE_EVERY = 15.0                            # seconds between the daemon's looks for files that wait for the game
MAX_FILES = 20000                              # files counted for an addon's size (more: the count stops there)
HEADER = re.compile(r"^\s*##\s*([^:]+?)\s*:\s*(.*?)\s*$")
FOLDER = re.compile(r'^[^/\\:*?"<>|.][^/\\:*?"<>|]{0,99}\Z')

_lock = threading.RLock()


class MadeError(Exception):
    status, code = 400, "bad_request"

    def __init__(self, message, status=None, code=None):
        super().__init__(message)
        if status is not None:
            self.status = status
        if code is not None:
            self.code = code


# --- which addons an agent made -----------------------------------------------------------------------------------

def toc_headers(folder):
    """{header, casefolded: [values]} of all the .toc files directly in the folder"""
    out = {}
    try:
        tocs = sorted(p for p in Path(folder).iterdir() if p.suffix.lower() == ".toc" and p.is_file())
    except OSError:
        return out
    for toc in tocs:
        try:
            text = toc.read_text(encoding="utf-8-sig", errors="replace")
        except OSError:
            continue
        for line in text.splitlines():
            m = HEADER.match(line)
            if m:
                out.setdefault(m.group(1).casefold(), []).append(m.group(2))
    return out


def marked(headers):
    """whether a .toc's headers say the workshop made it (## X-Made-With: 无限工坊 / Wuxian Workshop; a load condition
    after it, "[AllowLoadGameType ...]", does not matter)"""
    for value in headers.get("x-made-with", []):
        v = value.casefold()
        if any(v.startswith(mark) for mark in MARKS):
            return True
    return False


def never(name, headers, others=()):
    """an addon that is never counted as made: the workshop's own, WuxianKit, Blizzard's, an extension of WuxianKit,
    one of the folders in others (casefolded names)"""
    key = name.casefold()
    return (key in NEVER or key.startswith("blizzard_") or key in others
            or bool(headers.get("x-wuxiankit-extension")))


def made(addons, history_first=None, others=()):
    """{folder name: "toc" | "history"} of the addons in the AddOns folder an agent made. history_first: {addon,
    casefolded: the reason of its first kept version} (history.summary's first); others: folder names (casefolded) that
    are another's (the extension catalog's, the local extensions')"""
    history_first = {k.casefold(): v for k, v in (history_first or {}).items()}
    others = {o.casefold() for o in others}
    out = {}
    try:
        folders = sorted((p for p in Path(addons).iterdir() if p.is_dir()), key=lambda p: p.name.casefold())
    except OSError:
        return out
    for folder in folders:
        how = how_made(folder, history_first, others)
        if how:
            out[folder.name] = how
    return out


def how_made(folder, history_first=None, others=()):
    """"toc", "history" or None for one addon folder (made()'s rule)"""
    folder = Path(folder)
    headers = toc_headers(folder)
    if never(folder.name, headers, others):
        return None
    if marked(headers):
        return "toc"
    if (history_first or {}).get(folder.name.casefold()) == "new":
        return "history"
    return None


def folder_stats(folder):
    """(bytes, files, the newest file's mtime) of a folder and its sub-folders"""
    size = count = 0
    newest = 0.0
    stack = [Path(folder)]
    while stack and count < MAX_FILES:
        try:
            entries = list(os.scandir(stack.pop()))
        except OSError:
            continue
        for e in entries:
            try:
                if is_link(e):
                    continue
                if e.is_dir():
                    stack.append(Path(e.path))
                    continue
                st = e.stat()
            except OSError:
                continue
            size += st.st_size
            count += 1
            newest = max(newest, st.st_mtime)
    return size, count, round(newest, 3) if newest else None


def saved_files(game, name):
    """the SavedVariables files of an addon under the client's WTF: [(path, path relative to WTF as posix)],
    <name>.lua and <name>.lua.bak, account-wide (Account\\<a>\\SavedVariables) and per character
    (Account\\<a>\\<realm>\\<character>\\SavedVariables)"""
    wtf = Path(game) / "WTF"
    want = {f"{name}.lua".casefold(), f"{name}.lua.bak".casefold()}
    out = []
    for pattern in ("Account/*/SavedVariables", "Account/*/*/*/SavedVariables"):
        for sv in sorted(wtf.glob(pattern)):
            try:
                files = [p for p in sv.iterdir() if p.is_file() and p.name.casefold() in want]
            except OSError:
                continue
            for p in sorted(files):
                out.append((p, p.relative_to(wtf).as_posix()))
    return out


def describe(addons, name, how):
    """one made addon as the 插件 page's list shows it: {name, title, version, how, changed, bytes, files,
    saved_variables (the .toc's names), saved_files (how many such files there are under WTF)}"""
    from ..installer.addons import describe as toc_describe
    folder = Path(addons) / name
    d = toc_describe(folder)
    size, count, changed = folder_stats(folder)
    return dict(name=name, title=d["title"], version=d["version"], notes=d["notes"], how=how, changed=changed,
                bytes=size, files=count, saved_variables=d["saved_variables"],
                saved_files=len(saved_files(Path(addons).parent.parent, name)))


# --- removing and putting back ------------------------------------------------------------------------------------

def _entry_dir(eid):
    if not isinstance(eid, str) or not re.fullmatch(r"\d{8}-\d{6}(?:-\d+)?-[^/\\:*?\"<>|]{1,100}", eid):
        raise MadeError(f"{eid!r}: not the id of a removed addon", 404, "not_found")
    return removed_dir() / eid


def _read(path):
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) and data.get("format") == FORMAT else None


def _write(entry, data):
    tmp = entry / "manifest.json.tmp"
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    os.replace(tmp, entry / "manifest.json")


class Partly(OSError):
    """a folder moved across volumes whose source could not all be removed: the destination holds the whole copy,
    `left` the files still at the source that could not be removed (in use), `changed` those written or changed
    while it was copied, not removed (paths relative to it, posix); `stuck` the error of the emptied folder that
    stayed (None when it went or files stayed); `stamps` {path: _stamp} of the files in `left` as they were copied"""

    def __init__(self, message, left, changed=(), stuck=None, stamps=None):
        super().__init__(message)
        self.left, self.changed, self.stuck, self.stamps = left, list(changed), stuck, dict(stamps or {})


class Linked(PermissionError):
    """a folder not moved across volumes because it is or holds a link: `link` its path relative to the folder ("" for
    the folder itself)"""

    def __init__(self, message, path, link):
        super().__init__(errno.EACCES, message, path)
        self.link = link


def _in_use(path):
    """whether another program holds the file open so that it cannot be deleted (Windows: opening it for deletion is a
    sharing violation); False elsewhere and when that cannot be asked"""
    if os.name != "nt":
        return False
    import ctypes
    from ctypes import wintypes
    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    k32.CreateFileW.restype = wintypes.HANDLE
    k32.CreateFileW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, wintypes.LPVOID, wintypes.DWORD,
                                wintypes.DWORD, wintypes.HANDLE]
    k32.CloseHandle.argtypes = [wintypes.HANDLE]
    # DELETE access, every kind of sharing, OPEN_EXISTING
    h = k32.CreateFileW(str(path), 0x00010000, 7, None, 3, 0, None)
    if h is None or h == wintypes.HANDLE(-1).value:
        return ctypes.get_last_error() in (32, 33)            # ERROR_SHARING_VIOLATION / ERROR_LOCK_VIOLATION
    k32.CloseHandle(h)
    return False


def _walk(folder):
    """[(folder, [file names])] of folder and its sub-folders, deepest first; never into a link (is_link), which is
    neither a file nor a folder here: what it points to is not the addon's"""
    out, stack = [], [Path(folder)]
    while stack:
        here = stack.pop()
        files = []
        try:
            entries = list(os.scandir(here))
        except OSError:
            entries = []
        for e in entries:
            try:
                if is_link(e):
                    continue
                if e.is_dir(follow_symlinks=False):
                    stack.append(Path(e.path))
                else:
                    files.append(e.name)
            except OSError:
                continue
        out.append((here, files))
    return out[::-1]


def _files(folder):
    """the files under folder, deepest folders first (not through links)"""
    for here, names in _walk(folder):
        for name in names:
            yield here / name


def _drop_dirs(folder):
    """folder and its sub-folders removed while they are empty, deepest first (not through links; a read-only one loses
    that attribute first: Windows does not remove it otherwise). The error of the folder itself when it stays (of the
    first folder under it that stayed, when that is what keeps it), None when it went"""
    err = None
    for here, _ in _walk(folder):
        try:
            _rmdir(here)                              # only when empty
        except FileNotFoundError:
            pass
        except OSError as e:
            if err is None or not (e.errno == errno.ENOTEMPTY or getattr(e, "winerror", None) == 145):
                err = e                               # (not empty: what keeps it is said already)
    return err if os.path.lexists(folder) else None


def _rmdir(path):
    try:
        os.rmdir(path)
    except PermissionError as e:
        if _busy(e) or is_link(path):
            raise
        try:
            os.chmod(path, stat.S_IWRITE)             # a read-only folder (attrib +R, kept by an unpacker)
        except OSError:
            raise e from None
        os.rmdir(path)


def _busy(e):
    """whether an error removing a folder says a program uses it (Windows: a sharing violation, a program's current
    folder; elsewhere EBUSY)"""
    w = getattr(e, "winerror", None)
    return w == 32 if w is not None else e.errno == errno.EBUSY


def _stuck_why(e):
    """why an emptied folder stays, for a person"""
    if _busy(e):
        return f"a program has its current folder in it, often a terminal window ({e})"
    return f"it cannot be removed ({e})"


def _link_in(folder):
    """the first link (is_link) that is folder or under it, None when there is none"""
    folder = Path(folder)
    if is_link(folder):
        return folder
    stack = [folder]
    while stack:
        try:
            entries = list(os.scandir(stack.pop()))
        except OSError:
            continue
        for e in entries:
            try:
                if is_link(e):
                    return Path(e.path)
                if e.is_dir(follow_symlinks=False):
                    stack.append(Path(e.path))
            except OSError:
                continue
    return None


def _through_link(base, rel):
    """whether base or a folder or file of rel under it is a link"""
    p = Path(base)
    if is_link(p):
        return True
    for part in Path(rel).parts:
        p = p / part
        if is_link(p):
            return True
    return False


def _no_links(src):
    """Linked (a PermissionError) naming the link when src is or holds one: across volumes a link is not copied nor
    removed through (what it points to is not the addon's: a developer's repository, a library another addon shares)"""
    link = _link_in(src)
    if link is None:
        return
    try:
        to = f" to {os.readlink(link).removeprefix(chr(92) * 2 + '?' + chr(92))}"
    except OSError:
        to = ""
    rel = "" if link == Path(src) else link.relative_to(src).as_posix()
    raise Linked(f"{rel or Path(src).name} is a link (a junction or symbolic link){to}: a folder that is or holds a "
                 f"link is not moved to another volume, nothing moved; remove the link, or move the folder by hand",
                 str(link), rel)


def _held(folder):
    """the first file under folder that another program holds open (it cannot be removed), None when there is none"""
    for p in _files(folder):
        if _in_use(p):
            return p
    return None


def _unlink(path):
    try:
        os.remove(path)
    except PermissionError:                       # a read-only file
        try:
            os.chmod(path, 0o666)
        except OSError:
            pass
        os.remove(path)


def _move(src, dst, phase=None):
    """src (a file or folder) to dst, whose parent is made: a rename on the same volume, else a copy and then the source
    removed. OSError when it cannot be moved: nothing moved (a folder with a file in use names that file; a copy that
    failed is taken back; a folder that is or holds a link, or a file that is one, names the link: across volumes a
    link is never copied nor removed through). Partly when the copy is whole but files of the source, or the emptied
    folder itself, could not be removed: the copy stays, the error lists the files. phase(name, files) is told where a
    folder's move across volumes is before each step (so that one the process stops in can be told, _resume):
    "copying" (files None) before anything is copied, "removing" (files: [posix path] of the files copied) once the
    copy is whole, before anything of the source is removed; an OSError of it stops the move there (nothing moved)"""
    src, dst = Path(src), Path(dst)
    dst.parent.mkdir(parents=True, exist_ok=True)
    if dst.exists():
        raise FileExistsError(f"{dst} exists")
    try:
        os.rename(src, dst)
        return
    except OSError as e:
        if getattr(e, "winerror", None) != 17 and e.errno != errno.EXDEV:    # ERROR_NOT_SAME_DEVICE / EXDEV
            held = _held(src) if isinstance(e, PermissionError) and src.is_dir() else None
            if held is not None:
                raise PermissionError(e.errno, f"{held.relative_to(src).as_posix()} is in use by another program: "
                                               f"nothing moved", str(held)) from None
            raise
    _no_links(src)
    if not src.is_dir():
        try:
            shutil.copy2(src, dst)
        except OSError:
            _forget(dst)
            raise
        try:
            _unlink(src)
        except OSError:
            _forget(dst)                              # the source is whole: it stays the one copy
            raise
        return
    held = _held(src)                                 # before anything is copied: a file in use moves nothing
    if held is not None:
        raise PermissionError(errno.EACCES, f"{held.relative_to(src).as_posix()} is in use by another program: "
                                            f"nothing moved", str(held))
    before = _stamps(src)                             # what is copied: a file written meanwhile is not removed
    if phase:
        phase("copying", None)
    try:
        shutil.copytree(src, dst, copy_function=shutil.copy2,                  # a link made since the look stays out
                        ignore=lambda here, names: [n for n in names if is_link(Path(here) / n)])
    except OSError:
        shutil.rmtree(dst, ignore_errors=True)        # a part of a copy: the source is whole
        raise
    if phase:
        try:
            phase("removing", sorted(before))
        except OSError:                               # not known to be whole after a stop: the source stays the one
            _drop_copy(dst)
            raise
    left, changed, first = [], [], None
    for p in _files(src):                             # the copy is whole: every file that can go goes
        rel = p.relative_to(src).as_posix()
        if _stamp(p) != before.get(rel) or not (dst / rel).is_file():
            changed.append(rel)                       # new or changed since the look: the copy may not hold it so
            continue
        try:
            _unlink(p)
        except FileNotFoundError:
            continue
        except OSError as e:
            left.append(rel)
            first = first or e
    stuck = _drop_dirs(src)
    if left or changed:
        left.sort()
        changed.sort()
        said = [f"{len(left)} file(s) in use stay in {src}: {', '.join(left[:10])} ({first})"] if left else []
        said += [f"{len(changed)} file(s) written while it was copied stay in {src}: {', '.join(changed[:10])}"
                 ] if changed else []
        raise Partly(f"{src.name} is copied whole to {dst}, but {'; '.join(said)}", left, changed,
                     stamps={rel: before.get(rel) for rel in left})
    if stuck is not None:
        raise Partly(f"{src.name} is copied whole to {dst} and its files are removed, but the folder {src} stays: "
                     f"{_stuck_why(stuck)}", [], stuck=stuck)


def _stamp(path):
    """(size, modification time) of a file, None when it is not there"""
    try:
        st = os.stat(path, follow_symlinks=False)
    except OSError:
        return None
    return st.st_size, st.st_mtime_ns


def _stamps(folder):
    """{posix path relative to folder: _stamp} of the files under it (not through links)"""
    return {p.relative_to(folder).as_posix(): _stamp(p) for p in _files(folder)}


def _forget(path):
    try:
        os.remove(path)
    except OSError:
        pass


def _drop_copy(folder):
    """a copy of a folder removed (a read-only file too, not through links); whether it is gone"""
    for p in _files(folder):
        try:
            _unlink(p)
        except FileNotFoundError:
            pass
        except OSError:
            return False
    return _drop_dirs(folder) is None


def _row(m, entry=None):
    """a removed addon as the page lists it"""
    return dict(id=m["id"], addon=m["addon"], title=m.get("title") or m["addon"], version=m.get("version"),
                time=m["time"], folder=m["folder"], saved=m["saved"], files=len(m.get("files") or []),
                waiting=_waits(m), kept=list(m.get("kept") or []), left=list(m.get("left") or []),
                changed=list(m.get("changed_left") or []),
                left_folder=bool(m.get("left_folder")), stuck_folder=bool(m.get("stuck_folder")),
                loads=m["folder"] == "moved" and m["saved"] == "waiting" and _loads(m),
                link=m.get("folder_link") if m["folder"] == "waiting" else None, error=m.get("folder_error"),
                path=str(entry) if entry else None)


def _waits(m):
    """whether an entry still waits for something: its folder (in use, a link), its SavedVariables files (the game),
    files or the emptied folder a move left in AddOns"""
    return m["folder"] == "waiting" or m["saved"] == "waiting" or bool(m.get("left")) or bool(m.get("left_folder"))


def _move_saved(m, entry, game):
    """the addon's SavedVariables files under WTF into the entry now: m's files and saved (moved); a file that cannot
    be moved stays and is said in m's problems"""
    for path, rel in saved_files(game, m["addon"]):
        try:
            _move(path, entry / "wtf" / rel)
        except OSError as e:
            m.setdefault("problems", []).append(f"{rel}: {e}")
            continue
        m.setdefault("files", []).append(rel)
    m["files"] = (m.get("files") or []) + [rel for rel in _wtf_files(entry) if rel not in (m.get("files") or [])]
    m["saved"] = "moved"


def _loads(m):
    """whether a .toc of the addon is in its folder in AddOns still (one left by a move: in use, or written while it was
    copied): the game loads what is left of it, so its SavedVariables files stay (the folder counts as moved)"""
    try:
        return any(p.suffix.lower() == ".toc" and p.is_file() for p in (Path(m["addons_dir"]) / m["addon"]).iterdir())
    except OSError:
        return False


def _wtf_files(entry):
    """[posix path relative to the entry's wtf] of the SavedVariables files in it: also those a manifest that was not
    written after their move does not name (the process stopped, the disk full)"""
    base = entry / "wtf"
    return sorted(p.relative_to(base).as_posix() for p in _files(base)) if base.is_dir() else []


def _move_folder(m, entry, addons):
    """the addon's folder into the entry now; it stays "waiting" when it cannot be moved (in use, a link across
    volumes). Moved across volumes with files that could not be removed: "moved", those files in m's left; the emptied
    folder that could not be removed: left_folder while a program has its current folder in it (tried again),
    stuck_folder for another reason (not waited for: removed by hand)"""
    src = Path(addons) / m["addon"]
    dst = entry / "addon" / m["addon"]
    if os.path.lexists(dst) and not _resume(m, entry):
        return                                    # a move the process stopped in: moved, or the copy still stays

    def phase(name, copied):                      # on disk before each step: a stop is told by it (_resume)
        m["moving"] = name
        if copied is not None:
            m["copied"] = copied
        _write(entry, m)
    try:
        _move(src, dst, phase)
    except FileNotFoundError:
        m["folder"] = "gone"                      # removed by hand meanwhile
        return
    except Partly as e:
        m["folder"] = "moved"                     # the whole copy is in the entry
        if e.left:
            m["left"] = e.left                    # (the folder too: settle sees to it after them)
        elif os.path.lexists(src) and not e.changed:
            m["left_folder" if e.stuck is None or _busy(e.stuck) else "stuck_folder"] = True
        if e.changed:                             # not the removal's to wait for: named, and at restore
            m["changed_left"] = sorted(set(m.get("changed_left") or []) | set(e.changed))
            m.setdefault("problems", []).extend(f"{rel}: written in AddOns while it was moved, left there"
                                                for rel in e.changed)
        m["folder_error"] = str(e)
        return
    except OSError as e:
        m["folder"] = "waiting"
        m["folder_error"] = str(e)
        if isinstance(e, Linked):
            m["folder_link"] = e.link
        else:
            m.pop("folder_link", None)
        return
    finally:
        m.pop("moving", None)                     # (on disk until the caller writes m)
        m.pop("copied", None)
    m["folder"] = "moved"
    m.pop("folder_error", None)
    m.pop("folder_link", None)


def _resume(m, entry, back=False):
    """a folder move the process stopped in (the App closed, the daemon killed, the power: the manifest still says
    "waiting" and the entry holds a copy, whole or a part; or a move done and the manifest not written after it)
    brought to a state that holds together, never removing the one whole copy: the folder gone from AddOns (or only
    empty folders of it left) → moved; the copy known whole (manifest "removing") and not putting back → the removal
    goes on as for files left (only those that are still the copy's go; settle and restore see to the rest); else
    (copying, not known, putting back) the folder in AddOns is made whole from the copy (a file it lacks is copied
    back, none overwritten), then the copy goes. True when the folder is whole in AddOns and the copy gone (it waits
    to be moved again); False when moved, or the copy stays (a file that could not be put back, the folder in AddOns a
    link or a file now: folder_error says it)"""
    addons = Path(m["addons_dir"])
    src, copy = addons / m["addon"], entry / "addon" / m["addon"]
    what = _content(src, 1) if os.path.lexists(src) else []
    if not what:
        m["folder"] = "moved"                                     # it went whole, its manifest not written then
        _clear_left(m, entry)                                     # (empty folders of it: as a move leaves them)
    elif what == [""]:
        m["folder"] = "waiting"
        m["folder_error"] = (f"{src} is not a folder now, and {copy} holds a copy of the addon from a move that "
                             f"stopped midway: nothing is done with either")
        return False
    elif m.get("moving") == "removing" and not back:
        m["folder"] = "moved"                                     # the copy is whole: the removal goes on
        m["left"] = sorted(set(m.get("left") or []) | {p.relative_to(src).as_posix() for p in _files(src)})
        _clear_left(m, entry)
        if not (m.get("left") or m.get("left_folder") or m.get("stuck_folder")):
            m.pop("folder_error", None)
    else:
        lacking, failed = set(), []
        for p in _files(copy):
            rel = p.relative_to(copy).as_posix()
            if os.path.lexists(src / rel):
                continue
            lacking.add(rel)
            if _through_link(src, rel):
                failed.append(f"{rel} (behind a link in AddOns now)")
                continue
            part = (src / rel).with_name((src / rel).name + ".wuxian-part")
            try:                                                  # (whole or not at all: a stop here leaves no half)
                (src / rel).parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(p, part)
                os.replace(part, src / rel)
            except OSError as e:
                _forget(part)
                failed.append(f"{rel} ({e})")
        failed += [f"{rel} (in neither)" for rel in m.get("copied") or []
                   if not os.path.lexists(src / rel) and rel not in lacking]
        if failed or not _drop_copy(copy):
            m["folder"] = "waiting"
            m["folder_error"] = (f"a move of {m['addon']} stopped midway; {src} is made whole from the copy in {copy} "
                                 f"before anything else, and {len(failed)} file(s) could not be put back: "
                                 f"{', '.join(failed[:10])}" if failed else
                                 f"a move of {m['addon']} stopped midway; {src} is whole again, but the copy in {copy} "
                                 f"could not be removed yet")
            return False
        m["folder"] = "waiting"
        m.pop("folder_error", None)
    m.pop("moving", None)
    m.pop("copied", None)
    return m["folder"] == "waiting"


def _clear_left(m, entry):
    """the files a move across volumes left in AddOns (in use then) removed now when they can be: only those that are
    still the entry's copy (one changed since stays, in m's changed_left and problems; one behind a link stays); then
    the folder when only empty folders are left in it (left_folder while a program has its current folder in it,
    stuck_folder when it cannot be removed otherwise)"""
    src = Path(m["addons_dir"]) / m["addon"]
    copy = entry / "addon" / m["addon"]
    still = []
    for rel in m.get("left") or []:
        p = src / rel
        if _through_link(src, rel):
            m.setdefault("problems", []).append(f"{rel}: behind a link in AddOns now, left there")
            continue
        if not p.is_file():
            continue
        try:
            if not (copy / rel).is_file() or p.read_bytes() != (copy / rel).read_bytes():
                m.setdefault("problems", []).append(f"{rel}: changed in AddOns since the move, left there")
                m.setdefault("changed_left", []).append(rel)
                continue
            _unlink(p)
        except OSError:
            still.append(rel)
    stuck = None
    if os.path.lexists(src) and not is_link(src) and not _content(src):
        stuck = _drop_dirs(src)
    if still:
        m["left"] = still
    else:
        m.pop("left", None)
    if stuck is not None:
        if _busy(stuck):
            m["left_folder"] = True                   # emptied, a program's current folder: tried again
        else:
            m.pop("left_folder", None)                # (denied: not waited for, removed by hand)
            m["stuck_folder"] = True
        m["folder_error"] = f"the emptied folder {src} stays: {_stuck_why(stuck)}"
    else:
        m.pop("left_folder", None)                    # gone, or something else is in it: not the removal's to wait for
        m.pop("stuck_folder", None)
        if not still:
            m.pop("folder_error", None)


def _content(folder, limit=10):
    """what a folder holds besides empty folders: [posix path relative to it] of its files and links (a link not
    followed), at most limit; [] when only empty folders are in it, [""] for a file or link of that name"""
    folder = Path(folder)
    if is_link(folder) or not folder.is_dir():
        return [""]
    out, stack = [], [folder]
    while stack and len(out) < limit:
        try:
            entries = sorted(os.scandir(stack.pop()), key=lambda e: e.name)
        except OSError:
            continue
        for e in entries:
            try:
                if not is_link(e) and e.is_dir(follow_symlinks=False):
                    stack.append(Path(e.path))
                    continue
            except OSError:
                pass
            out.append(Path(e.path).relative_to(folder).as_posix())
    return out[:limit]


def remove(addons, name, game_runs, how, title=None, version=None, clock=time.time):
    """moves an addon an agent made (how: made()'s answer for it, None refuses) out of the AddOns folder into removed\\:
    its folder now, its SavedVariables files now when the game does not run and the folder moved, else once it has
    exited and the folder moved (settle: while the folder waits, in use or a link, or a .toc of it stays in AddOns,
    they stay where they are). The entry's row ({id, addon, title, version, time, folder: moved | waiting, saved:
    moved | waiting, files, waiting, kept, left: files in use left in AddOns, changed: files written while it was
    copied, left in AddOns, left_folder: the emptied folder stays (in use: removed later), stuck_folder: the emptied
    folder stays for another reason (removed by hand), link: the link a folder that waits is or holds ("" itself,
    None), error: why the folder waits or stays, path})"""
    if not isinstance(name, str) or not FOLDER.match(name):
        raise MadeError(f"{name!r}: the name of an addon folder in AddOns")
    addons = Path(addons)
    folder = addons / name
    if folder.parent != addons or not folder.is_dir():
        raise MadeError(f"no addon folder {name!r} in {addons}", 404, "not_found")
    if not how:
        raise MadeError(f"{name} was not made with the workshop: only addons an agent made are removed here", 409,
                        "not_made")
    with _lock:
        now = clock()
        stamp = time.strftime("%Y%m%d-%H%M%S", time.localtime(now))
        eid, n = f"{stamp}-{name}", 1
        while (removed_dir() / eid).exists():
            n += 1
            eid = f"{stamp}-{n}-{name}"
        entry = removed_dir() / eid
        entry.mkdir(parents=True)
        m = dict(format=FORMAT, id=eid, addon=name, title=title or name, version=version, how=how,
                 time=round(now, 3), addons_dir=str(addons), game_dir=str(addons.parent.parent),
                 folder="waiting", saved="waiting", files=[], kept=[], restored=None)
        _write(entry, m)
        _move_folder(m, entry, addons)
        if not game_runs and m["folder"] != "waiting" and not _loads(m):
            _move_saved(m, entry, addons.parent.parent)
        _write(entry, m)
        return _row(m, entry)


def entries():
    """[(entry folder, manifest)] of the removed addons not put back, newest first"""
    root = removed_dir()
    out = []
    for entry in root.iterdir():
        m = _read(entry / "manifest.json") if entry.is_dir() else None
        if m and not m.get("restored"):
            out.append((entry, m))
    out.sort(key=lambda x: x[1].get("time") or 0, reverse=True)
    return out


def removed():
    """the removed addons not put back, newest first (rows as remove() answers them)"""
    with _lock:
        return [_row(m, entry) for entry, m in entries()]


def _put_back():
    """[(entry folder, manifest)] of the addons put back whose entry still holds what settle() is to remove: files of
    the copy that were in use (left_in_entry), the emptied entry (entry_left)"""
    out = []
    for entry in removed_dir().iterdir():
        m = _read(entry / "manifest.json") if entry.is_dir() else None
        if m and m.get("restored") and (m.get("left_in_entry") or m.get("entry_left")):
            out.append((entry, m))
    return out


def waiting():
    """whether a removal still waits for something (a folder in use, files for the game to exit), or what an addon put
    back left in its entry (files in use)"""
    with _lock:
        return any(_waits(m) for _, m in entries()) or bool(_put_back())


def settle(game_runs):
    """does what the removals left waiting: a folder that was in use is tried again, files a move left in AddOns are
    removed; while the game does not run, the SavedVariables files are moved; files of a copy put back that were in use
    are removed from its entry (_tidy). The rows of the entries that changed (one put back: restored, its path None when
    the entry went)"""
    done = []
    with _lock:
        for entry, m in _put_back():
            before = (m.get("left_in_entry"), m.get("entry_left"))
            gone, did = _tidy(m, entry)
            if gone or (m.get("left_in_entry"), m.get("entry_left")) != before:
                done.append(dict(_row(m, None if gone else entry), restored=True,
                                 left=list(m.get("left_in_entry") or []), changed=list(m.get("changed_in_entry") or []),
                                 **did))
        for entry, m in entries():
            before = (m["folder"], m["saved"], m.get("left"), m.get("left_folder"), m.get("moving"))
            if m["folder"] == "waiting":
                _move_folder(m, entry, m["addons_dir"])
            elif m.get("left") or m.get("left_folder"):
                _clear_left(m, entry)
            if m["saved"] == "waiting" and not game_runs and m["folder"] != "waiting" and not _loads(m):
                _move_saved(m, entry, m["game_dir"])
            if (m["folder"], m["saved"], m.get("left"), m.get("left_folder"), m.get("moving")) != before:
                _write(entry, m)
                done.append(_row(m, entry))
    return done


def _clear_same_name(m, entry, addons):
    """before a folder goes back: a folder of the addon's name in AddOns (case aside) that holds only empty folders
    (what a removal left) is removed; MadeError in_use while it cannot be, addon_exists naming what else is there"""
    try:
        same = [p for p in addons.iterdir() if p.name.casefold() == m["addon"].casefold()] if addons.is_dir() else []
    except OSError:
        same = []
    for p in same:
        what = _content(p)
        if not what:
            stuck = _drop_dirs(p)
            if stuck is None:
                continue
            if _busy(stuck):
                raise MadeError(f"{p} is an empty folder the removal left, and a program still has its current folder "
                                f"in it ({stuck}): close that program or terminal window, then put the addon back", 409,
                                "in_use")
            raise MadeError(f"{p} is an empty folder the removal left, and it cannot be removed ({stuck}): remove it "
                            f"by hand, then put the addon back", 409, "addon_exists")
        if what == [""]:
            kind = "a link" if is_link(p) else "a file"
            raise MadeError(f"there is {kind} called {p.name} in {addons}: remove or rename it first", 409,
                            "addon_exists")
        changed = set(m.get("changed_left") or [])
        named = [f"{rel} (left by the removal and changed since; the removed copy is in {entry})"
                 if rel in changed else rel for rel in what]
        raise MadeError(f"there is an addon folder called {p.name} in {addons} again, holding {', '.join(named)}"
                        f"{' and more' if len(what) >= 10 else ''}: remove or rename it first", 409, "addon_exists")
    if os.path.lexists(addons / m["addon"]):
        raise MadeError(f"there is an addon called {m['addon']} in {addons} again: remove or rename it first", 409,
                        "addon_exists")


def restore(eid):
    """puts a removed addon back: its folder into the AddOns folder it came from, its SavedVariables files where they
    were; a file the game has made again stays and ours stays in the entry (kept). The entry goes when nothing is left
    in it. Files a removal left in AddOns (in use then) are removed first (MadeError in_use while one still is), and a
    folder of its name that holds only empty folders (MadeError in_use while a program holds it, addon_exists when it
    cannot be removed otherwise); a folder of its name with anything else in it: MadeError addon_exists, which names
    what is in it. Moved back across volumes with files of the entry that could not be removed: those stay in the entry
    (left) for now. A folder whose move stopped midway (the entry holds a copy, the manifest says waiting): the folder in AddOns
    is made whole from the copy first (_resume; MadeError while it cannot be, the copy stays); the entry never goes
    while anything not put back is in it; files of the copy that were in use (left) settle() removes from it once they
    can be, and the entry with them. {id, addon, folder: bool (moved back), files: [rel], kept: [rel], left: [rel],
    changed: [rel] (written into the copy while it was put back: stay in the entry), restart: True, path: the entry's
    while it stays}"""
    entry = _entry_dir(eid)
    with _lock:
        m = _read(entry / "manifest.json")
        if m is None or m.get("restored"):
            raise MadeError(f"{eid}: no such removed addon", 404, "not_found")
        addons = Path(m["addons_dir"])
        back = addons / m["addon"]
        whole = False
        if m["folder"] == "waiting" and os.path.lexists(entry / "addon" / m["addon"]):
            whole = _resume(m, entry, back=True)      # a move that stopped midway: the folder whole in AddOns first
            _write(entry, m)
            if m["folder"] == "waiting" and not whole:
                raise MadeError(f"{m['addon']} could not be put back: {m.get('folder_error')}", 409,
                                "addon_exists" if _content(back, 1) == [""] else "in_use")
        if m["folder"] == "moved" and (m.get("left") or m.get("left_folder")):
            _clear_left(m, entry)
            _write(entry, m)
            if m.get("left"):
                raise MadeError(f"{', '.join(m['left'][:10])} of {m['addon']} in {addons} still in use by another program: "
                                "close it, then put the addon back", 409, "in_use")
        left, changed, stamps = [], [], {}
        if m["folder"] == "moved":
            _clear_same_name(m, entry, addons)
            if not addons.is_dir():
                raise MadeError(f"the AddOns folder {addons} is not there", 404, "no_game_folder")
            try:
                _move(entry / "addon" / m["addon"], back)
            except Partly as e:                       # back whole; the rest of the entry's copy stays in it
                left, changed, stamps = e.left, e.changed, e.stamps
            except OSError as e:
                raise MadeError(f"{m['addon']} could not be put back: {e}", 409, "in_use") from None
        folder_back = m["folder"] == "moved" or whole
        wtf = Path(m["game_dir"]) / "WTF"
        put, kept = [], []
        named = list(m.get("files") or [])
        for rel in named + [rel for rel in _wtf_files(entry) if rel not in named]:
            src, dst = entry / "wtf" / rel, wtf / rel
            if not src.is_file():
                continue
            if dst.exists():
                kept.append(rel)
                continue
            try:
                _move(src, dst)
                put.append(rel)
            except OSError:
                kept.append(rel)
        m.update(restored=round(time.time(), 3), folder="restored" if folder_back else m["folder"],
                 saved="restored", kept=kept)
        m.pop("left", None)
        copy = entry / "addon" / m["addon"]
        if left:                                      # removed by settle() once they can be, as they were copied:
            later = [rel for rel in left if _stamp(copy / rel) != stamps.get(rel)]   # one written since is changed
            left = [rel for rel in left if rel not in later]
            changed = sorted(set(changed) | set(later))
        if left:
            m["left_in_entry"] = left
            m["left_stamps"] = {rel: list(stamps[rel]) for rel in left}
        if changed:
            m["changed_in_entry"] = changed
        gone = _close_entry(m, entry)
        return dict(id=eid, addon=m["addon"], folder=folder_back, files=put, kept=kept, left=left, changed=changed,
                    restart=True, path=None if gone else str(entry))


def _close_entry(m, entry):
    """(an addon put back) its entry removed when nothing is left in it but its manifest and empty folders; else, or
    when the emptied entry cannot be removed (entry_left while a program has its current folder in it: settle tries
    again), its manifest written. Whether it went"""
    rest = [r for r in _content(entry, 20) if r not in ("manifest.json", "manifest.json.tmp")]
    if not (m.get("kept") or m.get("left_in_entry") or m.get("changed_in_entry") or rest):
        for name in ("manifest.json", "manifest.json.tmp"):
            _forget(entry / name)
        stuck = _drop_dirs(entry)
        if stuck is None:
            return True
        m["entry_left"] = _busy(stuck)
        m["entry_error"] = f"the emptied entry {entry} stays: {_stuck_why(stuck)}"
    else:
        m.pop("entry_left", None)
        m.pop("entry_error", None)
    _write(entry, m)
    return False


def _tidy(m, entry):
    """(an addon put back across volumes) the files of the entry's copy that were in use then (left_in_entry) removed
    now when they can be: only one as it was then (left_stamps; one changed since stays, in changed_in_entry and
    problems; one behind a link stays; one of an older record, which kept no left_stamps, stays); then the entry when
    nothing else is in it (_close_entry). (Whether it went, {removed, now_changed, unknown: [rel]}: what this round did)"""
    copy = entry / "addon" / m["addon"]
    stamps = m.get("left_stamps")
    still, did = [], dict(removed=[], now_changed=[], unknown=[])
    for rel in m.get("left_in_entry") or []:
        p = copy / rel
        if _through_link(copy, rel):
            m.setdefault("problems", []).append(f"{rel}: behind a link in the removal record now, left there")
            did["unknown"].append(rel)
            continue
        if not p.is_file():
            continue                                  # removed by hand meanwhile
        if stamps is None:                            # (a record of an older version: how it was is not known)
            m.setdefault("problems", []).append(f"{rel}: an older removal record keeps no note of how it was put "
                                                f"back, so it is left there")
            did["unknown"].append(rel)
            continue
        if list(_stamp(p) or ()) != stamps.get(rel):
            m.setdefault("problems", []).append(f"{rel}: changed in the removal record since it was put back, left there")
            m["changed_in_entry"] = sorted(set(m.get("changed_in_entry") or []) | {rel})
            did["now_changed"].append(rel)
            continue
        try:
            _unlink(p)
            did["removed"].append(rel)
        except FileNotFoundError:
            pass
        except OSError:
            still.append(rel)
    if still:
        m["left_in_entry"] = still
        m["left_stamps"] = {rel: (stamps or {}).get(rel) for rel in still}
    else:
        m.pop("left_in_entry", None)
        m.pop("left_stamps", None)
        if os.path.isdir(entry / "addon") and not _content(entry / "addon", 1):
            _drop_dirs(entry / "addon")               # (one a program is in: entry_left, below)
    if still:
        _write(entry, m)
        return False, did
    return _close_entry(m, entry), did
