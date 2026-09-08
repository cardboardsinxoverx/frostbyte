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

  collect it only if it declares top-level `test_*` functions or `Test*`
  classes (pytest's own rule) AND has no module-level exit.

Both groups keep working the way they always have. The scripts stay runnable
directly (`python test_surge.py`), the suite runs as a suite, and a new file of
either kind is handled with no bookkeeping here.
"""
import ast
import os

# Same class of problem as the SystemExit above, from the other direction. A
# test module that builds a QApplication at import (test_job_cancel.py) does not
# raise when Qt can find no platform plugin -- it SIGABRTs the interpreter, so
# one GUI test file with no display takes down collection for the whole suite.
# Pick the offscreen plugin when there is plainly no display to use. setdefault,
# and only when unset, so an explicit QT_QPA_PLATFORM still wins and running the
# GUI tests against a real display behaves exactly as before.
if not os.environ.get("DISPLAY") and not os.environ.get("WAYLAND_DISPLAY"):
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


def _declares_tests(tree):
    """True when pytest would find something to run in this module."""
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            if node.name.startswith("test_"):
                return True
        elif isinstance(node, ast.ClassDef) and node.name.startswith("Test"):
            return True
    return False


def _exits_at_import(tree):
    """True when importing the module would raise SystemExit.

    Covers both spellings the check scripts use: `raise SystemExit(...)` and a
    bare `sys.exit(...)` / `exit(...)` call at module scope. A `__main__` guard
    is excluded — that body does not run under import.
    """
    for node in _top_level_body(tree):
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


def _collectable(path):
    try:
        with open(path, "r", encoding="utf-8") as fh:
            tree = ast.parse(fh.read(), filename=path)
    except (OSError, SyntaxError):
        return False          # unreadable or broken: leave it out, don't crash
    tree.body = [n for n in tree.body if not _is_main_guard(n)]
    return _declares_tests(tree) and not _exits_at_import(tree)


def pytest_ignore_collect(collection_path, config):
    """Skip every test_*.py that is a check script rather than a test module.

    A hook rather than a `collect_ignore` list so the rule covers the whole
    tree, not just this directory: `state maps/` carries a CRTM smoke script
    named test_crtm_fix.py, and future ones will land wherever they land.
    Returning None (not False) leaves the decision to pytest's normal rules.
    """
    name = collection_path.name
    if not (name.startswith("test_") and name.endswith(".py")):
        return None
    return True if not _collectable(str(collection_path)) else None
