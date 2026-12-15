r"""The checks of a local extension that need more than its files (manifest.py checks those): check(host, ident) starts
a process of its own, initializes it (its description checked), shuts it down, and runs the extension's tests (python
-m unittest discover -s tests in its folder, with its Python, TESTS_TIMEOUT seconds; a process they leave ends with
them); the answer is {ok, problems, capabilities, running?, tests?}, each problem as manifest.problem gives it. The
check's process writes <state>\extensions\<id>\check.log; its events are dropped and its calls refused.

No second process of an extension that runs: while the registered one runs (or is being started) the check starts
none, takes the description it gave at its start and says so (running: its pid, and a warning; extension_load checks
it as its files are now). And nothing of an extension runs before its command is approved (Host.allow): a registered
one that is not approved, and any folder that is not registered, is refused with needs_approval, unless the setting
lets the workshop approve commands by itself (host.auto()).

The functions take the host (host.py Host) for what is the host's: the registry, how a process is started (spawn,
environment, interpreter) and initialize. extension_load (Host.load_) is the same checks around a restart of the
registered one, and uses run_tests and check_description from here. Both hold the extension's calls against the
capabilities known (contract.py: contract_problems, warnings only). Standard library only.
"""
import os
import re
import subprocess
import tempfile
from pathlib import Path

from ..daemon.api import ApiError
from . import contract as CT
from . import manifest as M
from .logs import Output, clock, tail
from . import process as P
from .process import CREATE_NO_WINDOW, DATA_ENV, WINDOWS
from .registry import check_folder
from . import rpc as R
from .rpc import INIT_TIMEOUT, Down

TESTS_TIMEOUT = 120.0         # seconds the extension's tests may take (check)
TESTS_OUTPUT = 4000           # characters of the tests' output kept
NO_TESTS = 5                  # unittest's exit status when no test ran (Python 3.12 on)


def check_description(eid, answer):
    """(description, problems) of an extension's answer to initialize, as manifest.check_description gives them; Down
    (with the problems) when the description cannot be used"""
    desc, problems = M.check_description(eid, answer)
    if desc is None:
        first = M.errors_in(problems)[0]
        raise Down(f"{eid}: {first['where']}: {first['message']}"
                   + (f" ({first['hint']})" if first.get("hint") else ""), problems)
    return desc, problems


def resolve(host, ident):
    """(registered entry or None, folder) of an id or a path"""
    if not isinstance(ident, str) or not ident.strip():
        raise ApiError(400, "bad_request", "id: a local extension's id, or the full path of an extension folder")
    ident = ident.strip()
    for e in host.load()["extensions"]:
        if e["id"] == ident:
            return e, Path(e["path"])
    p = Path(ident)
    if not p.is_absolute():
        host.entry(ident)                                  # not_found
    check_folder(p)
    folder, _ = M.locate(p)
    key = os.path.normcase(str(folder.resolve()))
    same = next((e for e in host.load()["extensions"] if os.path.normcase(e["path"]) == key), None)
    return same, folder.resolve()


def gate(host, e, folder):
    """nothing of an extension runs before its command is approved: a registered one as Host.allow says (which
    approves it there where the setting says so); a folder that is not registered only where the workshop approves
    commands by itself (host.auto()). ApiError needs_approval"""
    if e is not None:
        return host.allow(e)
    if not host.auto():
        raise ApiError(403, "needs_approval",
                       f"{folder} is not a registered extension: nothing of it runs before the player has confirmed "
                       f"the command it starts with. extension_add registers it; the player confirms it on the "
                       f"Extensions page of the WuxianWorkshop App", approval="needed")


def running_one(host, e):
    """the process of a registered extension that runs now (ready, not being stopped), else None; a start of it in
    progress is waited for first"""
    if e is None:
        return None
    with host.lock:
        fut = host.starting.get(e["id"])
    if fut is not None:
        try:
            fut.exception(INIT_TIMEOUT + 10)
        except Exception:                                  # not in that time: there is none that runs
            pass
    with host.lock:
        proc = host.procs.get(e["id"])
        return proc if proc is not None and proc.ready and proc.running and not proc.stopping else None


def check(host, ident):
    """an extension checked without touching its running process: {ok, problems, capabilities, running?, tests?}.
    A game addon the workshop will not install is one of the problems (addon_problems).
    One in the game only: its manifest, and {where: "game", addons: [{folder, path}]}, its addons' sources for the
    caller to check as addons (nothing of it runs here). Else the
    manifest; a process of its own started, initialized (its description checked, the apps it drives against the
    manifest's) and shut down (not while the
    registered one runs: then its description is the one that one gave, and running is its pid); its tests (a tests
    folder) run with its Python. ApiError needs_approval before anything of it runs that the player has not allowed"""
    e, folder = host.resolve(ident)
    m, problems = M.check_manifest(folder, taken=() if e is not None else host.taken_ids())   # (registered: its id is its)
    caps, described, runs = [], None, None
    if m is not None:
        addon_problems(host, m, problems)
    if m is not None and not m["run"]:                     # in the game only: no process, no tests of a process
        taken_by_another(host, m, folder, problems)
        problems += contract_problems(host, m, None)
        return dict(ok=not M.errors_in(problems), problems=problems, capabilities=[], where="game",
                    addons=[dict(folder=name, path=str(Path(m["folder"]) / M.ADDONS_DIR / name)) for name in m["addons"]])
    if m is not None:
        gate(host, e, folder)
        runs = running_one(host, e)
    if runs is not None:
        e = next((x for x in host.load()["extensions"] if x["id"] == e["id"]), e)
        problems.append(M.problem("warning", "process", f"{e['id']} is running (pid {runs.pid}), so no second process "
                                                        f"of it was started: its description is the one it gave when "
                                                        f"it started, not checked against its files as they are now",
                                  f"extension_load {e['id']} restarts it and checks it as it is now"))
        if e.get("described") is not None:
            desc, more = M.check_description(e["id"], dict(protocol=M.PROTOCOL, **e["described"]))
            problems += more
            if desc is not None:
                caps, described = [c["id"] for c in desc["capabilities"]], desc
                driven_problem(m, desc, problems)
    elif m is not None:
        taken_by_another(host, m, folder, problems)
        out = Output(host.root / "extensions" / m["id"] / "check.log")
        out.write(f"-- {clock()} check")
        proc = None
        try:
            proc = host.spawn(m, out, on_message=host.check_message, on_end=lambda p: None)
            desc, more = host.initialize(proc, m, dict((e or {}).get("options") or {}))
            proc.ready = True                              # it is asked shutdown, not just ended
            problems += more
            caps, described = [c["id"] for c in desc["capabilities"]], desc
            driven_problem(m, desc, problems)
        except Down as d:
            problems += d.problems
            lines = tail(out.path)
            if lines:
                problems.append(M.problem("error", "output", "the end of its output:\n" + "\n".join(lines),
                                          "a traceback says what went wrong"))
        except ApiError as a:
            if a.code == "requires_unmet":                 # (Host.require: this workshop is older than it needs)
                problems.append(M.problem("error", f"{M.MANIFEST}: requires", a.message, ""))
            else:
                problems.append(M.problem("error", f"{M.MANIFEST}: run", a.message,
                                          "run: the command that starts it, relative to the extension folder"))
        finally:
            if proc is not None:
                proc.shutdown()                            # (process.SHUTDOWN_WAIT as it is now)
            out.close()
    if m is not None:
        known = described if described is not None else (e or {}).get("described")
        problems += M.adds_problems(m, known) + M.hears_problems(m, known)
        problems += contract_problems(host, m, described)
    result = dict(ok=False, problems=problems, capabilities=caps)
    if runs is not None:
        result["running"] = runs.pid
    if m is not None:
        tests = host.run_tests(m)
        if tests is not None:
            result["tests"] = tests
            if tests["failed"]:
                problems.append(M.problem("error", "tests", f"{tests['failed']} of {tests['ran']} tests failed"
                                          if tests["ran"] else "the tests did not run",
                                          "tests.output says which and why"))
    result["ok"] = not M.errors_in(problems)
    return result


def contract_problems(host, m, described):
    """the warnings of the extension's calls, polls and hears (contract.problems), held against what is known now:
    the game's WuxianKit manifest (host.kit_manifest(); the one saved last while the game is not online), its own
    addons/ Lua, the registered local extensions and the game's lab modules as last read (host.lab_known()); never
    raises"""
    try:
        try:
            kit = host.kit_manifest()
        except Exception:
            kit = None
        return CT.problems(m, described, kit=kit if isinstance(kit, dict) else None, online=host.side()["online"],
                           entries=host.load()["extensions"], lab=host.lab_known())
    except Exception as e:                                 # a check of its own that broke: said, nothing kept back
        return [M.problem("warning", "calls", f"the calls were not checked: {type(e).__name__}: {e}", "")]


def driven_problem(m, desc, problems):
    """(check) the error of a program that does not drive the very apps its manifest gives it (manifest.driven_problem:
    such an extension does not start)"""
    wrong = M.driven_problem(m, desc)
    if wrong is not None:
        problems.append(wrong)


def taken_by_another(host, m, folder, problems):
    """(check) the error of a manifest whose id another registered folder has"""
    other = next((x for x in host.load()["extensions"] if x["id"] == m["id"]
                  and os.path.normcase(x["path"]) != os.path.normcase(str(folder))), None)
    if other is not None:
        problems.append(M.problem("error", f"{M.MANIFEST}: id", f"the id {m['id']} is taken by {other['path']}",
                                  "give this one another id"))


def addon_problems(host, m, problems):
    """(check) the game addons the workshop will not install as things are (summary.cannot): one with a name of the
    catalog's is an error (it never gets into the game), a folder of the name in AddOns that is not this
    extension's a warning (it is so on this computer). A source that is broken is the manifest's error already"""
    from . import summary as S
    try:
        addons, listed = host.game_addons(), host.listed()
    except Exception:
        return
    for name in m["addons"]:
        why = S.cannot(m["folder"], name, addons, m["id"], listed)
        if why == "listed":
            problems.append(M.problem(
                "error", f"{M.MANIFEST}: addons",
                f"{name} is the folder name of an addon of the catalog (the 扩展 page installs that one): the "
                f"workshop does not install an extension's addon under it, so this one never gets into the game",
                f"give the addon folder another name ({M.ADDONS_DIR}/<Name>/<Name>.toc, and addons in the manifest)"))
        elif why == "foreign":
            problems.append(M.problem(
                "warning", f"{M.MANIFEST}: addons",
                f"the game's AddOns holds a folder {name} that is not this extension's: the workshop leaves it as "
                f"it is and does not install this one",
                "the player replaces it (the App's 替换: the one there is kept in the history), or moves it away, "
                "or the addon folder gets another name"))


def check_message(proc, msg):
    """what an extension asks or tells during a check: its events are dropped, its calls refused"""
    if "id" in msg:
        proc.respond(msg["id"], error=R.error("failed", "no calls during a check"))


def run_tests(host, m):
    """{ran, failed, output} of `python -m unittest discover -s tests` in the extension's folder, with its Python;
    None when it has no tests folder or is no Python extension. A tests folder with no test in it is ran 0, failed 0
    (unittest's NO TESTS RAN). The tests get a data folder of their own (WUXIAN_EXTENSION_DATA: an empty temporary
    one, gone afterwards), never the one the extension keeps things in. Their output goes to temporary files, not
    pipes, and they run in a job object of their own (process.job_of; elsewhere a process group): a process a test
    started and left keeps nothing waiting, and it is ended with them, at their end or past TESTS_TIMEOUT"""
    folder = Path(m["folder"])
    if not m["run"] or not (folder / "tests").is_dir():
        return None
    python = m["python"] if m["python"] else (host.interpreter(m) if m["run"][0].strip().lower() == "python" else None)
    if not python:
        return None
    kw = dict(creationflags=CREATE_NO_WINDOW) if WINDOWS else dict(start_new_session=True)
    late = False
    try:
        with tempfile.TemporaryDirectory(prefix="wuxian-ext-data-", ignore_cleanup_errors=True) as data, \
                tempfile.TemporaryDirectory(prefix="wuxian-ext-tests-", ignore_cleanup_errors=True) as outs:
            env = dict(host.environment(m), **{DATA_ENV: data})
            err_path, out_path = Path(outs) / "stderr", Path(outs) / "stdout"
            with open(err_path, "wb") as err, open(out_path, "wb") as out:
                proc = subprocess.Popen([python, "-m", "unittest", "discover", "-s", "tests"], cwd=str(folder),
                                        env=env, stdin=subprocess.DEVNULL, stdout=out, stderr=err, **kw)
            job = P.job_of(proc)
            try:
                try:
                    code = proc.wait(TESTS_TIMEOUT)
                except subprocess.TimeoutExpired:
                    late = True
                    P.kill_tree(proc.pid)                  # while the tree is whole
            finally:
                if job is not None:                        # what they left, whose parent has gone too
                    P.job_terminate(job)
                    P.job_close(job)
                elif not WINDOWS:
                    P.kill_tree(proc.pid)
                if proc.poll() is None:
                    proc.kill()
                proc.wait()
            text = (_tail(err_path) + _tail(out_path)).decode("utf-8", "replace")
    except OSError as e:
        return dict(ran=0, failed=1, output=f"the tests could not run: {e}")
    if late:
        return dict(ran=0, failed=1, output=f"the tests took more than {TESTS_TIMEOUT:.0f} s\n" + text[-TESTS_OUTPUT:])
    ran = re.search(r"^Ran (\d+) tests?", text, re.M)
    counts = re.search(r"^FAILED \(([^)]*)\)", text, re.M)
    if counts:
        failed = sum(int(n) for k, n in re.findall(r"(failures|errors|unexpected successes)=(\d+)", counts[1]))
    elif code == NO_TESTS and re.search(r"^NO TESTS RAN", text, re.M):
        failed = 0                                         # (Python 3.12 on: a folder with no test exits 5)
    else:
        failed = 0 if code == 0 else 1
    return dict(ran=int(ran[1]) if ran else 0, failed=failed, output=text[-TESTS_OUTPUT:])


def _tail(path, size=1 << 18):
    """the last size bytes of a file (b"" when it cannot be read)"""
    try:
        with open(path, "rb") as f:
            f.seek(0, os.SEEK_END)
            f.seek(max(0, f.tell() - size))
            return f.read()
    except OSError:
        return b""
