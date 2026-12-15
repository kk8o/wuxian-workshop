"""The tests read the program's Chinese texts: WUXIAN_LANG stands in for "auto" (i18n.py), so they do not follow the machine's
Windows display language. WUXIAN_HOME points the run-time files (paths.py) at a temporary folder for the whole run, so that a
test which does not make its own can never touch the user's: one did not, and every full run deleted the kept WuxianKit
manifest (state\\kit-manifest.json) of the machine it ran on. Nothing a test starts reaches the website by itself: the
feeds of the program's updates, the content packs and the extension catalog (WUXIAN_*_FEED) are a folder that holds none
of them (a test that reads one names its own)."""
import atexit
import os
import shutil
import tempfile

os.environ.setdefault("WUXIAN_LANG", "zh-CN")
if "WUXIAN_HOME" not in os.environ:
    _home = tempfile.mkdtemp(prefix="wuxian-tests-")
    os.environ["WUXIAN_HOME"] = _home
    atexit.register(shutil.rmtree, _home, True)
_offline = os.path.join(os.environ["WUXIAN_HOME"], "no-site")
for _name, _file in (("WUXIAN_UPDATE_FEED", ""), ("WUXIAN_CONTENT_FEED", "manifest.json"),
                     ("WUXIAN_EXTENSIONS_FEED", "extensions.json")):
    os.environ.setdefault(_name, os.path.join(_offline, _file) if _file else _offline)
