"""Where the game keeps the addon, and the file and process helpers the companion needs while the game runs."""
import ctypes
import ctypes.wintypes as wt
import os
import time
from pathlib import Path

# 《魔兽世界：无限》 since 2026-10-27 (product wowf, 1.60.1.70630); _cn_beta_ was its beta (wow_cn_beta), which the launcher
# left behind as an empty folder: a folder counts only with a client in it (CLIENT_MARKS)
DEFAULT_GAME_DIRS = [r"C:\Program Files (x86)\World of Warcraft\_forever_", r"C:\Program Files (x86)\World of Warcraft\_cn_",
                     r"C:\Program Files (x86)\World of Warcraft\_cn_beta_", r"C:\Program Files (x86)\World of Warcraft\_classic_beta_"]
CLIENT_MARKS = (".flavor.info", "Interface")          # what a client folder holds once the launcher has installed it


def isolated():
    """a test instance beside the program in use (WUXIAN_MUTEX names its own mutex, daemon/instance.py): it never looks
    for the game, so it cannot install into, read the screen of or write the mailbox of the one the player is in. No game
    window (transport.capture.find_window), no client folder but the one given (game_dir). 10-12: a test instance whose
    page switched it to developer mode installed into the running game, read its screen and wrote its mailbox"""
    return bool(os.environ.get("WUXIAN_MUTEX"))


def game_dir(explicit=None):
    """the client folder (the one holding Interface/AddOns): explicit, else the running game's, else a default; an
    isolated test instance has only the explicit one"""
    if explicit:
        return Path(explicit)
    if isolated():
        raise SystemExit("an isolated test instance (WUXIAN_MUTEX) does not look for the game: "
                         "pass --game <a client folder of its own>")
    try:
        from ..transport.capture import find_window
        win = find_window()
        if win and win.exe:
            return Path(win.exe).parent
    except Exception:
        pass
    for d in DEFAULT_GAME_DIRS:
        if is_client(d):
            return Path(d)
    raise SystemExit("game folder not found: pass --game <folder with Interface\\AddOns>")


def is_client(folder):
    """a client folder, not the empty one a finished beta leaves (_cn_beta_ after 2026-10-27: Wow.exe and logs only)"""
    return any(os.path.exists(os.path.join(folder, m)) for m in CLIENT_MARKS)


def addons_dir(explicit=None):
    return game_dir(explicit) / "Interface" / "AddOns"


def read_flavor(game):
    """the product in <client>/.flavor.info (wowf; the beta's was wow_cn_beta), or None"""
    p = Path(game) / ".flavor.info"
    if not p.is_file():
        return None
    lines = [l.strip() for l in p.read_text(encoding="utf-8", errors="replace").splitlines() if l.strip()]
    return lines[1] if len(lines) > 1 else None


def read_build_info(game):
    """dict(version, branch, product, flavor, path) for this client from the launcher's .build.info (the client folder or
    the one above it; pipe-separated, header `Name!TYPE:len`), the row matched to .flavor.info; None when not found.
    The version here is the real one ("1.60.1.70235"): the exe's version resource holds 16-bit fields, too small for the
    build number."""
    game = Path(game)
    flavor = read_flavor(game)
    for base in (game, game.parent):
        p = base / ".build.info"
        if p.is_file():
            break
    else:
        return None
    lines = [l for l in p.read_text(encoding="utf-8", errors="replace").splitlines() if l.strip()]
    if len(lines) < 2:
        return None
    names = [h.split("!")[0] for h in lines[0].split("|")]
    rows = [dict(zip(names, l.split("|"))) for l in lines[1:]]
    row = (next((r for r in rows if flavor and r.get("Product") == flavor), None)
           or next((r for r in rows if r.get("Active") == "1"), None) or rows[0])
    return dict(version=row.get("Version", ""), branch=row.get("Branch", ""), product=row.get("Product", ""), flavor=flavor, path=str(p))


def atomic_write(path, data):
    """replace the file in one step; the game may hold it open for a moment (sharing violation), so retry for ~1 s"""
    path = Path(path)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_bytes(data)
    for _ in range(20):
        try:
            os.replace(tmp, path)
            return
        except PermissionError:
            time.sleep(0.05)
    os.replace(tmp, path)


STILL_ACTIVE = 259


def process_start(pid):
    """the creation time of a running process as Unix seconds, or None: none with this pid, or one that has exited. A
    process that has exited can still be opened, and tells its times, while any program holds a handle to it (12-06: the
    game exited at 23:25, a handle another program kept made it look alive, and the mailbox of the next game process
    was not emptied: it read the last one's stamp and kept its pool)"""
    k32 = ctypes.windll.kernel32
    h = k32.OpenProcess(0x1000, False, pid)            # PROCESS_QUERY_LIMITED_INFORMATION
    if not h:
        return None
    try:
        code = wt.DWORD()
        if not k32.GetExitCodeProcess(h, ctypes.byref(code)) or code.value != STILL_ACTIVE:
            return None
        c, e, kt, ut = wt.FILETIME(), wt.FILETIME(), wt.FILETIME(), wt.FILETIME()
        if not k32.GetProcessTimes(h, ctypes.byref(c), ctypes.byref(e), ctypes.byref(kt), ctypes.byref(ut)):
            return None
        ticks = (c.dwHighDateTime << 32) | c.dwLowDateTime
        return ticks / 1e7 - 11644473600
    finally:
        k32.CloseHandle(h)
