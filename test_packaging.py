"""What the installers carry, and what the .deb does on a user's machine.

Both installers are `git archive HEAD` plus a conda-packed env, put together
by packaging/linux/build_deb.sh (the .deb) and packaging/windows/frostbyte.iss
(the .exe). Nothing in the suite looked at any of that, and each of these got
past every dev run and CI run:

  * the whole test suite, the vendored wheels and the dev box's cron scripts
    rode along into every install (.gitattributes export-ignore keeps them out
    now, and nothing the app runs may be caught by those rules).
"""
import ast
import fnmatch
import functools
import os
import re
import subprocess

import pytest

HERE = os.path.dirname(os.path.abspath(__file__))
LINUX = os.path.join(HERE, "packaging", "linux")
LOCAL_DIRS = (HERE, os.path.join(HERE, "state maps"))   # where products live


# --- what the running app reaches -------------------------------------------

def _script_files():
    """Product paths from frostbyte_gui.py's SCRIPT_FILES, read the way
    packaging/check_env_imports.py reads them."""
    with open(os.path.join(HERE, "frostbyte_gui.py"), encoding="utf-8") as fh:
        src = fh.read()
    m = re.search(r'^SCRIPT_FILES\s*=\s*\{(.*?)^\}', src, re.M | re.S)
    assert m, "SCRIPT_FILES not found in frostbyte_gui.py"
    return re.findall(r':\s*"([^"]+\.py)"', m.group(1))


@functools.lru_cache(maxsize=None)
def _local_module(name):
    for d in LOCAL_DIRS:
        for cand in (os.path.join(d, name + ".py"),
                     os.path.join(d, name, "__init__.py")):
            if os.path.isfile(cand):
                return os.path.relpath(cand, HERE).replace(os.sep, "/")
    return None


_PY_PATH_LITERAL = re.compile(r"^[\w .\-/\\]+\.py$")


@functools.lru_cache(maxsize=1)
def _runtime_files():
    """{repo-relative path: parsed AST} for every Python file the app can run.

    The GUI, each product in SCRIPT_FILES, every repo module those import (at
    any depth, including imports inside functions), and every repo .py a
    string literal names -- which is how the background lanes are started.
    """
    queue = ["frostbyte_gui.py"] + _script_files()
    found = {}
    while queue:
        rel = queue.pop()
        path = os.path.join(HERE, rel)
        if rel in found or not os.path.isfile(path):
            continue
        with open(path, encoding="utf-8", errors="replace") as fh:
            tree = ast.parse(fh.read(), filename=rel)
        found[rel] = tree
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                queue += filter(None, (_local_module(a.name.split(".")[0])
                                       for a in node.names))
            elif isinstance(node, ast.ImportFrom) and node.module \
                    and not node.level:
                queue += filter(None, [_local_module(node.module.split(".")[0])])
            elif isinstance(node, ast.Constant) and isinstance(node.value, str) \
                    and _PY_PATH_LITERAL.match(node.value):
                named = node.value.replace("\\", "/")
                for base in (HERE, os.path.dirname(path)):
                    cand = os.path.normpath(os.path.join(base, named))
                    if os.path.isfile(cand):
                        queue.append(os.path.relpath(cand, HERE).replace(os.sep, "/"))
                        break
    return found


# --- what `git archive` leaves out -------------------------------------------

# Tracked, and deliberately not shipped. Anything export-ignored that is not
# described here is a mistake, and so is anything described here that ships.
DEV_ONLY_FILES = {
    "conftest.py", "pytest.ini", "ruff.toml", "cmp.json",
    "collect_fbyt_verify.sh", "collect_severe_verify.sh",
    "watch_adeck.sh", "watch_wpac.sh",
}

# Files the installed app opens by name at runtime that no import can reveal.
SHIPPED_NON_PYTHON = {
    "watch_locations.sh",       # the Location watches dialog puts it in cron
    "VERSION", "README.txt", "LICENSE.txt", "frostbyte_theme.json",
}


def _dev_only(path):
    return (path in DEV_ONLY_FILES
            or fnmatch.fnmatch(os.path.basename(path), "test_*.py")
            or path.startswith("packaging/wheels/")
            or path.startswith("GUIDES/.restyled-v2-backup/"))


@functools.lru_cache(maxsize=1)
def _tracked_and_ignored():
    """(tracked paths, the export-ignored subset), per the working tree's
    .gitattributes. Skips outside a git checkout (e.g. an unpacked archive)."""
    def git(*args, stdin=None):
        try:
            r = subprocess.run(["git", "-C", HERE, *args], input=stdin,
                               capture_output=True, timeout=60)
        except (OSError, subprocess.TimeoutExpired) as e:
            pytest.skip(f"git unavailable: {e}")
        if r.returncode != 0:
            pytest.skip("not a git checkout: " + r.stderr.decode(errors="replace"))
        return r.stdout

    tracked = [p for p in git("ls-files", "-z").decode("utf-8").split("\0") if p]
    out = git("check-attr", "-z", "--stdin", "export-ignore",
              stdin="\0".join(tracked).encode("utf-8")).decode("utf-8").split("\0")
    ignored = {out[i] for i in range(0, len(out) - 2, 3) if out[i + 2] == "set"}
    return tracked, ignored


def test_dev_only_files_stay_out_of_the_installers():
    tracked, ignored = _tracked_and_ignored()
    leaking = sorted(p for p in tracked if _dev_only(p) and p not in ignored)
    assert not leaking, (
        f"{len(leaking)} dev-only files would ship in both installers "
        f"(first: {leaking[:5]}); add export-ignore rules to .gitattributes")


def test_nothing_else_is_export_ignored():
    """A rule that catches more than it means to takes a file the app needs
    out of the .deb and the .exe, and nothing on the dev box notices."""
    tracked, ignored = _tracked_and_ignored()
    surprise = sorted(p for p in ignored if not _dev_only(p))
    assert not surprise, (
        f".gitattributes keeps {surprise[:10]} out of the installers; if that "
        "is deliberate, describe it in DEV_ONLY_FILES here")


def test_nothing_the_app_runs_is_left_out():
    """A product or lane named test_*.py, or a shipped module importing
    conftest, would be cut from the installers by the rules above."""
    _tracked, ignored = _tracked_and_ignored()
    cut = sorted((set(_runtime_files()) | SHIPPED_NON_PYTHON) & ignored)
    assert not cut, (
        f"the installed app needs {cut}, but .gitattributes export-ignores it")
    assert "location_watch.py" in _runtime_files(), (
        "the runtime scan lost track of the GUI's imports; its result above "
        "cannot be trusted")
