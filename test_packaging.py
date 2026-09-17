"""What the installers carry, and what the .deb does on a user's machine.

Both installers are `git archive HEAD` plus a conda-packed env, put together
by packaging/linux/build_deb.sh (the .deb) and packaging/windows/frostbyte.iss
(the .exe). Nothing in the suite looked at any of that, and each of these got
past every dev run and CI run:

  * the whole test suite, the vendored wheels and the dev box's cron scripts
    rode along into every install (.gitattributes export-ignore keeps them out
    now, and nothing the app runs may be caught by those rules);
  * a module that keeps a cache next to its own code works in every dev and
    CI run (the checkout is writable) and silently never caches in the .deb.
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


# --- nothing the app runs keeps a cache next to its code ----------------------

_WRITABLE_ROOTS = {"cache", "output", "data"}

# fb_paths is where the dev-checkout-vs-install decision is made, so it is the
# one module entitled to root a writable folder at the code.
_DECIDES_PATHS = {"fb_paths.py"}

# Open and owned elsewhere: punch-list item 2ad9d760 moves this cache under
# fb_paths.CACHE_DIR. Delete the entry when that lands -- it matches nothing
# once the line is gone, so a stale entry cannot hide anything else.
_KNOWN_OPEN = {
    ("fb_sfc_analysis.py", "os.path.join(HERE, 'cache', 'sfc_analysis.json')"),
}


def _code_dir_writes(tree):
    """Joins that root cache/, output/ or data/ at this file's own directory.

    Covers os.path.join(<dir of __file__>, "cache", ...) and
    Path(__file__).parent / "cache", where the directory is spelled out or
    held in a module name assigned from __file__. A join inside the except
    of a try that reaches for fb_paths is the standalone fallback for when
    fb_paths is missing, and is allowed. Returns [(line, source)].
    """
    nodes = list(ast.walk(tree))

    def names_in(expr):
        return {n.id for n in ast.walk(expr) if isinstance(n, ast.Name)}

    code_names = set()
    for _ in range(2):          # HERE = dirname(__file__); ROOT = dirname(HERE)
        for node in nodes:
            if isinstance(node, ast.Assign) \
                    and names_in(node.value) & (code_names | {"__file__"}):
                code_names.update(t.id for t in node.targets
                                  if isinstance(t, ast.Name))

    def is_code_dir(expr):
        return bool(names_in(expr) & (code_names | {"__file__"}))

    def is_writable_root(expr):
        return (isinstance(expr, ast.Constant) and isinstance(expr.value, str)
                and re.split(r"[/\\]", expr.value.strip("/\\"))[0].lower()
                in _WRITABLE_ROOTS)

    def mentions_fb_paths(stmts):
        return any((isinstance(n, ast.Name) and n.id == "fb_paths")
                   or (isinstance(n, ast.alias) and n.name == "fb_paths")
                   or (isinstance(n, ast.ImportFrom) and n.module == "fb_paths")
                   for stmt in stmts for n in ast.walk(stmt))

    fallback = set()
    for node in nodes:
        if isinstance(node, ast.Try) and node.handlers \
                and mentions_fb_paths(node.body):
            for handler in node.handlers:
                fallback.update(id(n) for n in ast.walk(handler))

    hits = []
    for node in nodes:
        if id(node) in fallback:
            continue
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) \
                and node.func.attr == "join" and len(node.args) >= 2 \
                and is_writable_root(node.args[1]) and is_code_dir(node.args[0]) \
                and ast.unparse(node.func).endswith("path.join"):
            hits.append((node.lineno, ast.unparse(node)))
        elif isinstance(node, ast.BinOp) and isinstance(node.op, ast.Div) \
                and is_writable_root(node.right) and is_code_dir(node.left):
            hits.append((node.lineno, ast.unparse(node)))
    return hits


def test_nothing_the_app_runs_keeps_a_cache_next_to_its_code():
    """The .deb installs the code root-owned and read-only. A cache rooted at
    the code dir passes every dev run and CI run (both writable, and the tests
    monkeypatch the path away), then never writes on a user's machine: the
    failure is swallowed as a log line and every call refetches or rebuilds.
    fb_paths.CACHE_DIR / OUTPUT_DIR / DATA_DIR are what resolve correctly in
    both places."""
    found = []
    for rel, tree in sorted(_runtime_files().items()):
        if rel in _DECIDES_PATHS:
            continue
        for line, src in _code_dir_writes(tree):
            if (rel, src) not in _KNOWN_OPEN:
                found.append(f"{rel}:{line}  {src}")
    assert not found, (
        "these paths are rooted at the read-only install dir; use "
        "fb_paths.CACHE_DIR / OUTPUT_DIR / DATA_DIR instead:\n  "
        + "\n  ".join(found))


@pytest.mark.parametrize("src,flagged", [
    ('import os\nHERE = os.path.dirname(os.path.abspath(__file__))\n'
     'CACHE = os.path.join(HERE, "cache", "x.json")\n', True),
    ('import os\nOUT = os.path.join(os.path.dirname(__file__), "output")\n', True),
    ('from pathlib import Path\nROOT = Path(__file__).resolve().parent\n'
     'D = ROOT / "data"\n', True),
    ('import os\nHERE = os.path.dirname(__file__)\n'
     'P = os.path.join(HERE, "gui_web", "page.html")\n', False),
    ('import os\nHERE = os.path.dirname(__file__)\ntry:\n    import fb_paths\n'
     '    C = os.path.join(fb_paths.CACHE_DIR, "x")\nexcept ImportError:\n'
     '    C = os.path.join(HERE, "cache", "x")\n', False),
])
def test_the_cache_scan_bites(src, flagged):
    """The scan above passing means something only if it can fail."""
    assert bool(_code_dir_writes(ast.parse(src))) is flagged
