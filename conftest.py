"""conftest.py — make a bare `pytest` at the repo root collect the real suite.

THE PROBLEM THIS SOLVES. `test_*.py` at the root is two different kinds of
file wearing the same name:

  * real pytest modules (`def test_*`), which import cleanly and assert — the
    suite proper, ~50 tests
  * standalone check scripts from the era before there was a suite, which do
    their work at import time and finish with `raise SystemExit(1 if FAIL
    else 0)` at module scope (test_surge.py, test_tc_impacts.py, ...)

pytest imports every file it collects, so a script in the second group raises
SystemExit *during collection*. That is not a test failure — it aborts the
whole session with INTERNALERROR before anything runs. Net effect: `pytest` at
the root reported nothing at all, and the suite could only be run by naming the
good files by hand, which is why nothing in CI ever ran it.

WHY A DETECTOR AND NOT AN ALLOWLIST. A hardcoded list in pytest.ini would go
stale the first time a file is added, and the failure mode is silent (tests
that quietly stop running). So we classify each file by reading its source —
never by importing it, which is the very thing that explodes:

  * a PYTEST MODULE declares top-level `test_*` functions, `Test*` classes or
    `unittest.TestCase` subclasses under any name (pytest's own rules) AND
    has no module-level exit. pytest collects it the normal way.
  * a CHECK SCRIPT declares none of those but reports through its exit
    status, at module scope or under its `__main__` guard. It is collected as
    ONE item that runs the script in a child interpreter and fails when the
    script exits non-zero. It is never imported into the pytest process, so
    its exit cannot abort the session -- and that now holds when the script
    is named on the command line too, which pytest_ignore_collect alone never
    covered.
  * anything else named test_*.py (a smoke script that prints and exits 0
    whatever happened) is left out: running it could only ever pass.

Before the check scripts ran as items they ran only when someone remembered to
run them by hand, and one had already rotted in silence
(state_maps/test_city_cards.py still looked for a reserved-corner argument the
state scripts had dropped).

Both groups keep working the way they always have. The scripts stay runnable
directly (`python test_surge.py`), the suite runs as a suite, and a new file of
either kind is handled with no bookkeeping here.

LIVE TESTS. A test that needs the network or loads the local language model is
marked `@pytest.mark.live` and is skipped unless the run asks for it with
`pytest --live` or FROSTBYTE_LIVE_TESTS=1. A bare `pytest` -- CI's command, and
the one a developer types -- must never download GRIB or cold-load a 13 GB
model next to a running app.

THE CACHE. The suite runs on a throwaway FROSTBYTE_CACHE unless the caller
names one. Otherwise every GUI test that builds a web view opens the real
cache/webstore: LevelDB refuses the second lock while the desk app is running,
so persisted page state silently goes in-memory, and a test passes or fails on
whether the app happens to be open.
"""
import ast
import atexit
import logging
import os
import shutil
import subprocess
import sys
import tempfile

# The source folders, before a single test module is imported. pytest puts a
# test file's OWN directory on sys.path and nothing else, so a test in engine/
# would see engine/ but not core/ -- and every test that imports fb_paths is
# in some other folder than the one it needs. fb_sources is the one place that
# knows the layout; this is the root conftest, so importing it needs no walk.
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import fb_sources                                               # noqa: E402

fb_sources.install()

# ...and for the CHILD interpreters the suite starts. A good few tests prove
# something by running `python -c "import fb_watchdog; ..."` in a fresh
# process -- the point being a process that has not been shaped by the test.
# Those relied on the cwd carrying the repo root onto sys.path, which stopped
# being enough when the modules moved into folders, and several of them run
# from somewhere else entirely (a fake app tree, an engine's own directory).
# PYTHONPATH reaches all of them at once. It does NOT reach the ones started
# with -I, which is correct: fb_launchpick is meant to run with nothing of
# ours on the path.
os.environ["PYTHONPATH"] = os.pathsep.join(
    [fb_sources.ROOT]
    + [os.path.join(fb_sources.ROOT, f) for f in fb_sources.FOLDERS]
    + ([os.environ["PYTHONPATH"]] if os.environ.get("PYTHONPATH") else []))

import pytest                                                   # noqa: E402

# Same class of problem as the SystemExit above, from the other direction. A
# test module that builds a QApplication at import (test_job_cancel.py) does not
# raise when Qt can find no platform plugin -- it SIGABRTs the interpreter, so
# one GUI test file with no display takes down collection for the whole suite.
# Pick the offscreen plugin.
#
# This used to happen only when there was no display, which is exactly wrong on
# Evan's desktop: the sessions that run the suite there inherit his DISPLAY, so
# every GUI test put real "frostbyte-tests" windows and sector-map dialogs on
# top of whatever he was doing. Offscreen is now the default everywhere. An
# explicit QT_QPA_PLATFORM still wins (test_fb_gpu sets its own), and
# FB_TESTS_ON_SCREEN=1 puts the windows back for watching a test by eye.
if os.environ.get("FB_TESTS_ON_SCREEN") != "1":
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

# ...and the same problem from a third direction, with a quieter symptom.
#
# Qt requires QtWebEngineWidgets to be imported BEFORE any QCoreApplication
# exists ("...or Qt.AA_ShareOpenGLContexts must be set"). Several test modules
# build a QApplication at import, and the first of them alphabetically
# (test_airsig_live) is collected long before anything imports frostbyte_gui —
# so by the time frostbyte_gui ran its own guarded WebEngine import, that
# import could only fail. It fails QUIETLY: the module sets HAVE_WEBENGINE
# False and carries on, which is right for an install with no WebEngine and
# wrong here, where the bindings are sitting on disk.
#
# The cost was invisible. Every `if not HAVE_WEBENGINE: pytest.skip()` in the
# suite took the skip, so the globe, the product web views and the school
# pages went unexercised for the whole run; the one WebEngine test with no
# such guard (satrad's boot warm) simply failed, and failed only in a full
# run, which is what made it look like flaky ordering rather than a suite
# running with a third of its subject switched off.
#
# So the import happens HERE, in the one file that is imported before any test
# module. Same Chromium flag frostbyte_gui sets for the same reason, set first
# because it too must precede the import. Guarded: an environment genuinely
# without the bindings is still a legitimate one, and it keeps the old
# behaviour.
os.environ.setdefault("QTWEBENGINE_CHROMIUM_FLAGS", "--disable-gpu")
try:
    import PyQt6.QtWebEngineWidgets                          # noqa: F401
except Exception:                                            # noqa: BLE001
    pass

# The cache, isolated before anything can import fb_paths (which reads
# FROSTBYTE_CACHE once, at import). Only when unset: a caller who points the
# suite at a cache on purpose still gets that cache. The processes a test
# spawns inherit the same throwaway directory through the environment.
if not os.environ.get("FROSTBYTE_CACHE"):
    _SUITE_CACHE = tempfile.mkdtemp(prefix="frostbyte-test-cache-")
    os.environ["FROSTBYTE_CACHE"] = _SUITE_CACHE
    atexit.register(shutil.rmtree, _SUITE_CACHE, ignore_errors=True)

# The user config directory (settings.json, recipes.json), isolated so the
# suite never reads from or mutates the developer's live settings. Only when
# unset: an explicit FROSTBYTE_CONFIG_DIR is honored.
if not os.environ.get("FROSTBYTE_CONFIG_DIR"):
    _SUITE_CONFIG = tempfile.mkdtemp(prefix="frostbyte-test-config-")
    os.environ["FROSTBYTE_CONFIG_DIR"] = _SUITE_CONFIG
    atexit.register(shutil.rmtree, _SUITE_CONFIG, ignore_errors=True)


@pytest.fixture(autouse=True)
def _reset_logging_disable():
    """Collection imports every module, and ~20 call logging.disable(CRITICAL)
    at import. That is process-wide and sits above every handler, so it blinds
    caplog for whichever test runs next. Lift it before each test."""
    if logging.root.manager.disable > logging.NOTSET:
        logging.disable(logging.NOTSET)
    yield
    if logging.root.manager.disable > logging.NOTSET:
        logging.disable(logging.NOTSET)


def _top_level_body(tree):
    """Module-level statements, descending into `if`/`try`/`with`/loops but NOT
    into function or class bodies — a `sys.exit()` inside a def only runs when
    that def is called, which is harmless at import."""
    out = []
    stack = list(tree.body)
    while stack:
        node = stack.pop()
        out.append(node)
        if isinstance(node, (ast.If, ast.Try, ast.With, ast.For, ast.While)):
            stack.extend(getattr(node, "body", []))
            stack.extend(getattr(node, "orelse", []))
            stack.extend(getattr(node, "finalbody", []))
            for handler in getattr(node, "handlers", []):
                stack.extend(handler.body)
    return out


def _is_testcase_subclass(node):
    """`class ParseTests(unittest.TestCase)`. pytest collects a TestCase
    subclass whatever it is called, so the Test* name rule alone drops it --
    which is how test_tc_ace.py's sixteen tests went uncollected."""
    for base in node.bases:
        if isinstance(base, ast.Attribute):
            name = base.attr
        elif isinstance(base, ast.Name):
            name = base.id
        else:
            continue
        if name.endswith("TestCase"):
            return True
    return False


def _declares_tests(tree):
    """True when pytest would find something to run in this module."""
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            if node.name.startswith("test_"):
                return True
        elif isinstance(node, ast.ClassDef) and (
                node.name.startswith("Test") or _is_testcase_subclass(node)):
            return True
    return False


def _exits_at_import(tree):
    """True when importing the module would raise SystemExit.

    Covers both spellings the check scripts use: `raise SystemExit(...)` and a
    bare `sys.exit(...)` / `exit(...)` call at module scope. A `__main__` guard
    is excluded by the caller — that body does not run under import.
    """
    return _exits(tree.body)


def _exits(body):
    """True when these statements, run top to bottom, can end in an exit."""
    for node in _top_level_body(ast.Module(body=list(body), type_ignores=[])):
        if isinstance(node, ast.Raise):
            exc = node.exc
            name = exc.func if isinstance(exc, ast.Call) else exc
            if isinstance(name, ast.Name) and name.id == "SystemExit":
                return True
        elif isinstance(node, ast.Expr) and isinstance(node.value, ast.Call):
            func = node.value.func
            if isinstance(func, ast.Attribute) and func.attr == "exit":
                return True
            if isinstance(func, ast.Name) and func.id == "exit":
                return True
    return False


def _is_main_guard(node):
    """`if __name__ == "__main__":` — its body never runs on import."""
    if not isinstance(node, ast.If):
        return False
    test = node.test
    if not isinstance(test, ast.Compare) or not isinstance(test.left, ast.Name):
        return False
    return test.left.id == "__name__"


def _parse(path):
    try:
        with open(path, "r", encoding="utf-8") as fh:
            return ast.parse(fh.read(), filename=path)
    except (OSError, SyntaxError, ValueError):
        return None           # unreadable or broken: leave it out, don't crash


def _collectable(path):
    """True for a pytest module: something to collect, no exit at import."""
    tree = _parse(path)
    if tree is None:
        return False
    tree.body = [n for n in tree.body if not _is_main_guard(n)]
    return _declares_tests(tree) and not _exits_at_import(tree)


def _is_check_script(path):
    """True for a standalone check script: not a pytest module, and it reports
    pass or fail through its exit status, at module scope or under its
    `__main__` guard. A script that never exits with a status is not a check
    (the CRTM smoke script prints SUCCESS or FAILURE and exits 0 either way)."""
    if _collectable(path):
        return False
    tree = _parse(path)
    if tree is None:
        return False
    return any(_exits(node.body) if _is_main_guard(node) else _exits([node])
               for node in tree.body)


def _is_test_file(path):
    return path.name.startswith("test_") and path.name.endswith(".py")


def pytest_ignore_collect(collection_path, config):
    """Leave out every test_*.py that is neither a test module nor a check
    script.

    A hook rather than a `collect_ignore` list so the rule covers the whole
    tree, not just this directory: `state_maps/` carries a CRTM smoke script
    named test_crtm_fix.py, and future ones will land wherever they land.
    Returning None (not False) leaves the decision to pytest's normal rules;
    a check script goes on to pytest_pycollect_makemodule below.
    """
    if not _is_test_file(collection_path):
        return None
    path = str(collection_path)
    if _collectable(path) or _is_check_script(path):
        return None
    return True


class CheckScriptFailed(Exception):
    """A check script exited non-zero; carries what it printed."""


class CheckScriptItem(pytest.Item):
    """Runs one check script the way its own docstring says to: in its own
    interpreter, from its own directory, judged by its exit status."""

    TIMEOUT_S = 600

    def runtest(self):
        env = dict(os.environ)
        env.setdefault("MPLBACKEND", "Agg")
        # The scripts print dashes and degree signs; a Windows console code
        # page would otherwise turn a passing script into an encoding error.
        env.setdefault("PYTHONIOENCODING", "utf-8")
        try:
            proc = subprocess.run(
                [sys.executable, self.path.name], cwd=str(self.path.parent),
                env=env, capture_output=True, text=True, encoding="utf-8",
                errors="replace", timeout=self.TIMEOUT_S)
        except subprocess.TimeoutExpired as exc:
            raise CheckScriptFailed(
                f"did not finish in {self.TIMEOUT_S} s\n{exc.stdout or ''}")
        if proc.returncode != 0:
            raise CheckScriptFailed(
                f"exited {proc.returncode}\n{proc.stdout}{proc.stderr}")

    def repr_failure(self, excinfo):
        if isinstance(excinfo.value, CheckScriptFailed):
            # The tail is where the scripts print their FAIL lines, a
            # traceback, and the summary.
            first, *rest = str(excinfo.value).splitlines()
            return "\n".join([f"check script {self.path.name} {first}",
                              *rest[-80:]])
        return super().repr_failure(excinfo)

    def reportinfo(self):
        return self.path, None, f"check script {self.path.name}"


class CheckScript(pytest.File):
    def collect(self):
        yield CheckScriptItem.from_parent(self, name="script")


def pytest_pycollect_makemodule(module_path, parent):
    """Hand a check script to CheckScript instead of letting pytest import it.

    Unlike pytest_ignore_collect, this hook also runs for a file named on the
    command line: `pytest test_surge.py` used to import the script and abort
    the whole session with INTERNALERROR on its module-level SystemExit.
    """
    if _is_test_file(module_path) and _is_check_script(str(module_path)):
        return CheckScript.from_parent(parent, path=module_path)
    return None


# ---------------------------------------------------------------------------
# Live tests: network downloads and the local language model, opt-in only.
# ---------------------------------------------------------------------------
def pytest_addoption(parser):
    parser.addoption(
        "--live", action="store_true", default=False,
        help="also run the tests marked `live` (network downloads, the local "
             "language model). FROSTBYTE_LIVE_TESTS=1 does the same.")


def _live_requested(config):
    if config.getoption("--live", default=False):
        return True
    return os.environ.get("FROSTBYTE_LIVE_TESTS", "").strip() not in ("", "0")


def pytest_collection_modifyitems(config, items):
    if _live_requested(config):
        return
    skip = pytest.mark.skip(
        reason="live test (network or local model): run with --live or "
               "FROSTBYTE_LIVE_TESTS=1")
    for item in items:
        if item.get_closest_marker("live") is not None:
            item.add_marker(skip)


def pytest_unconfigure(config):
    """Let the web views go before the interpreter does, the way the app's
    own __main__ does once app.exec() returns (frostbyte_gui
    ._release_web_profile).

    A GUI suite keeps its launcher in a module global until the process
    ends, and interpreter shutdown then destroys it in whatever order sip
    visits the wrappers: a view could reach its page after the shared
    profile had gone, and the process segfaulted in QWebEnginePage
    ::setVisible AFTER every test had passed -- test_sky_in_tab exited 139
    about one run in two (2026-09-23, gdb). Only when the app module was
    actually imported, so a pure-engine run pays nothing."""
    G = sys.modules.get("frostbyte_gui")
    release = getattr(G, "_release_web_profile", None) if G else None
    if callable(release):
        try:
            release()
        except Exception:                                      # noqa: BLE001
            pass
