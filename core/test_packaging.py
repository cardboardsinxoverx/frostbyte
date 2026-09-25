"""What the installers carry, and what the .deb does on a user's machine.

Both installers are `git archive HEAD` plus a conda-packed env, put together
by packaging/linux/build_deb.sh (the .deb) and packaging/windows/frostbyte.iss
(the .exe). Nothing in the suite looked at any of that, and each of these got
past every dev run and CI run:

  * the whole test suite, the vendored wheels and the dev box's cron scripts
    rode along into every install (.gitattributes export-ignore keeps them out
    now, and nothing the app runs may be caught by those rules);
  * a module that keeps a cache next to its own code works in every dev and
    CI run (the checkout is writable) and silently never caches in the .deb;
  * the .deb was zstd-compressed, which dpkg older than 1.21.18 (Debian 11)
    cannot unpack;
  * nothing byte-compiled the root-owned /opt/frostbyte/app, so every launch
    and every chart subprocess re-parsed its modules;
  * the app never told the desktop it was FrostByte, so GNOME could not match
    its window to the menu entry.

The maintainer-script tests run the real postinst, prerm and build_deb.sh
with their /opt and /usr paths moved into tmp_path. They need a POSIX shell
(and dpkg-deb for the build) and skip where there is none.
"""
# --- FrostByte portable paths (auto-added) ---
import os as _os, sys as _sys
_fb_root = _os.environ.get('FROSTBYTE_HOME') or _os.path.dirname(_os.path.abspath(__file__))
while not _os.path.isfile(_os.path.join(_fb_root, 'fb_sources.py')) and _fb_root != _os.path.dirname(_fb_root):
    _fb_root = _os.path.dirname(_fb_root)
if _fb_root not in _sys.path:
    _sys.path.insert(0, _fb_root)
import fb_sources as _fb_sources
_fb_sources.install()
# --- end FrostByte paths ---
import ast
import fnmatch
import functools
import glob
import io
import os
import re
import shutil
import subprocess
import sys
import tarfile

import pytest

HERE = _fb_sources.ROOT
LINUX = os.path.join(HERE, "packaging", "linux")
# Where products live. The root still holds frostbyte_gui.py; everything else
# is in a source folder, and fb_sources is what says which. state_maps/ is not
# one of those -- it is off sys.path on purpose -- so it is named separately,
# exactly as it was when it was the only folder here.
LOCAL_DIRS = ((HERE,)
              + tuple(os.path.join(HERE, f) for f in _fb_sources.FOLDERS)
              + (os.path.join(HERE, "state_maps"),))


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
    # Standing rules the Gemini CLI loads from the repo root for its audits.
    "GEMINI.md",
    # THE RULE THAT CATCHES THESE (0.5.3): _guide_pdf resolves
    # <base>_guide.pdf for a base the Guides tab registers, and nothing else,
    # so any other PDF under GUIDES/ is unreachable from the app and ships
    # regardless. One is an AMS journal article that is not ours to
    # redistribute; the rest are internal or source-less. See .gitattributes
    # for the file-by-file why.
    "GUIDES/apme-jamc-d-17-0334.1.pdf",
    "GUIDES/frostbyte_gui_review.md.pdf",
    "GUIDES/FBYT_MODEL_NOTES.md.pdf",
    "GUIDES/astro_math.pdf",
}

# The CIRA/NOAA quick guides FrostByte's own RGB and band sheets are written
# from and credit. They are the writing sources, not app content: no button
# reaches them either, and they were 19 MB -- a third of the PDF payload -- of
# both installers.
_CIRA_SOURCES = ("ABIQuickGuide_", "QuickGuide_", "Simple_Water_Vapor_RGB")

# Files the installed app opens by name at runtime that no import can reveal.
SHIPPED_NON_PYTHON = {
    "watch_locations.sh",       # the Location watches dialog puts it in cron
    "VERSION", "README.txt", "LICENSE.txt", "frostbyte_theme.json",
}


def _dev_only(path):
    return (path in DEV_ONLY_FILES
            or fnmatch.fnmatch(os.path.basename(path), "test_*.py")
            or path.startswith("packaging/wheels/")
            or path.startswith("GUIDES/.restyled-v2-backup/")
            or (path.startswith("GUIDES/RGB sat guides/")
                and os.path.basename(path).startswith(_CIRA_SOURCES))
            # The boxology preprint's release: manuscript, figures, per-run
            # results, the typhoon track. Nothing the app runs opens it.
            or path.startswith("docs/boxology/")
            # Developer notes (audits, bug logs, layout and speed write-ups):
            # dev-box paths and crash history, read by no one but developers.
            or path.startswith("docs/notes/")
            # Saved Level III files the NEXRAD tests decode (nexrad_storms,
            # the TDWR products). Only test_*.py modules read them.
            or path.startswith("engine/testdata/"))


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
    assert "feeds/location_watch.py" in _runtime_files(), (
        "the runtime scan lost track of the GUI's imports; its result above "
        "cannot be trusted")


# --- what ships inside the guides folder --------------------------------------

GUIDE_DIR = "GUIDES/RGB sat guides"
# What a PDF in there is allowed to be, since 0.5.3: one of FrostByte's own
# reading guides, which the Guides tab opens as <base>_guide.pdf. The CIRA/NOAA
# quick guides those were written from used to ship beside them as the source
# they credit; they are the writing sources, and no button in the app could
# ever open one, so they are export-ignored now (see .gitattributes).
GUIDE_NAMES = ("*_guide.pdf",)


def _rgb_guide_bases():
    """The RGB reading-guide bases the Guides tab registers, read off the GUI's
    own table -- so the floor below is what the app promises, not a number."""
    src = open(os.path.join(HERE, "frostbyte_gui.py"),
               encoding="utf-8", errors="replace").read()
    block = re.search(r"^RGB_GUIDES = \[(.*?)^\]", src, re.S | re.M)
    assert block, "RGB_GUIDES is not where the packaging test expects it"
    return set(re.findall(r'\(\s*"([a-z]+)"', block.group(1)))


def test_the_guides_folder_ships_guides_only():
    """The folder goes to every install, and the viewer only ever asks for
    <base>_guide.pdf -- so anything else in it reaches no reader and ships
    anyway. A quarter of a megabyte of somebody's own reading was in both
    installers this way, and 19 MB of CIRA source sheets beside it.

    The floor is the GUI's own RGB_GUIDES table rather than a count: an
    export-ignore rule that reaches past the sources it means to catch takes a
    guide the Guides tab offers out of the installer, and nothing on the dev
    box -- where every file is present -- would notice."""
    tracked, ignored = _tracked_and_ignored()
    shipped = [p for p in tracked
               if p.startswith(GUIDE_DIR + "/") and p not in ignored]
    missing = sorted(b for b in _rgb_guide_bases()
                     if f"{GUIDE_DIR}/{b}_guide.pdf" not in shipped)
    assert not missing, (
        f"the Guides tab offers {missing} and the installer would not carry "
        f"the sheet(s): an export-ignore rule is reaching too far")
    odd = sorted(p for p in shipped
                 if not any(fnmatch.fnmatch(os.path.basename(p), pat)
                            for pat in GUIDE_NAMES))
    assert not odd, (
        f"{odd} would ship inside {GUIDE_DIR}/ and is not a guide: name it like "
        f"one, move it out of the tree, or export-ignore it and say so in "
        f"DEV_ONLY_FILES")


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


# Synthetic snippets: DATA, fed to the scanner, not code that runs. They spell
# the code dir the way a module does -- os.path.dirname(__file__) -- because
# that spelling is the very thing _code_dir_writes looks for.
@pytest.mark.parametrize("src,flagged", [
    ('import os\nHERE = os.path.dirname(os.path.abspath(__file__))\n'
     'CACHE = os.path.join(HERE, "cache", "x.json")\n', True),
    ('import os\nOUT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "output")\n', True),
    ('from pathlib import Path\nROOT = Path(__file__).resolve().parent\n'
     'D = ROOT / "data"\n', True),
    ('import os\nHERE = os.path.dirname(os.path.abspath(__file__))\n'
     'P = os.path.join(HERE, "gui_web", "page.html")\n', False),
    ('import os\nHERE = os.path.dirname(os.path.abspath(__file__))\ntry:\n    import fb_paths\n'
     '    C = os.path.join(fb_paths.CACHE_DIR, "x")\nexcept ImportError:\n'
     '    C = os.path.join(HERE, "cache", "x")\n', False),
])
def test_the_cache_scan_bites(src, flagged):
    """The scan above passing means something only if it can fail."""
    assert bool(_code_dir_writes(ast.parse(src))) is flagged


# --- the .deb itself ------------------------------------------------------------

needs_sh = pytest.mark.skipif(os.name == "nt" or shutil.which("sh") is None,
                              reason="the maintainer scripts need a POSIX shell")


def _ar_members(blob):
    """{member name: bytes} of an ar archive, which is what a .deb is."""
    assert blob[:8] == b"!<arch>\n", "not an ar archive"
    pos, members = 8, {}
    while pos + 60 <= len(blob):
        header = blob[pos:pos + 60]
        name = header[:16].decode("ascii").strip().rstrip("/")
        size = int(header[48:58].decode("ascii").strip())
        pos += 60
        members[name] = blob[pos:pos + size]
        pos += size + (size % 2)
    return members


@needs_sh
@pytest.mark.skipif(shutil.which("dpkg-deb") is None or shutil.which("bash") is None,
                    reason="building a .deb needs dpkg-deb and bash")
def test_the_deb_installs_on_older_dpkg_and_carries_its_scripts(tmp_path):
    """dpkg learned zstd members in 1.21.18, so a zstd .deb fails on Debian 11
    ("unknown compression for member data.tar.zst"). And postinst's bytecode
    is only cleaned up if prerm makes it into the package."""
    env = tmp_path / "env"
    (env / "bin").mkdir(parents=True)
    (env / "bin" / "python").write_text("#!/bin/sh\n")
    tarball = tmp_path / "fb-env.tar.gz"
    with tarfile.open(tarball, "w:gz") as tf:
        tf.add(env, arcname=".")
    stage = tmp_path / "stage"
    stage.mkdir()
    (stage / "frostbyte_gui.py").write_text("")
    dist = tmp_path / "dist"
    dist.mkdir()
    r = subprocess.run(
        ["bash", os.path.join(LINUX, "build_deb.sh"), str(tarball), str(stage),
         str(dist)],
        env={**os.environ, "TMPDIR": str(tmp_path)},
        capture_output=True, text=True, timeout=300)
    assert r.returncode == 0, r.stdout + r.stderr
    debs = sorted(dist.glob("frostbyte_*_amd64.deb"))
    assert len(debs) == 1, debs
    members = _ar_members(debs[0].read_bytes())
    names = sorted(members)
    assert "data.tar.xz" in names, (
        f"the .deb's members are {names}; only xz (or gzip) unpacks on every "
        "dpkg the README's Debian/Ubuntu promise covers")
    control = next(n for n in members if n.startswith("control.tar"))
    assert not control.endswith(".zst"), control
    with tarfile.open(fileobj=io.BytesIO(members[control])) as tf:
        scripts = {os.path.basename(n) for n in tf.getnames()}
    assert {"control", "postinst", "prerm"} <= scripts, sorted(scripts)


def _redirected(script, root):
    """A copy of a maintainer script with /opt/frostbyte and the system menu
    folder moved under `root`, so it can run as a normal user."""
    with open(os.path.join(LINUX, script), encoding="utf-8") as fh:
        text = fh.read()
    text = (text.replace("/opt/frostbyte", str(root / "opt" / "frostbyte"))
                .replace("/usr/share/applications", str(root / "applications")))
    path = root / script
    path.write_text(text, encoding="utf-8")
    return path


def _fake_env_python(root, body):
    py = root / "opt" / "frostbyte" / "env" / "bin" / "python"
    py.parent.mkdir(parents=True, exist_ok=True)
    py.write_text("#!/bin/sh\n" + body + "\n")
    py.chmod(0o755)


def _run_script(path, *args):
    return subprocess.run(["sh", str(path), *args], capture_output=True,
                          text=True, timeout=300)


@pytest.fixture
def root(tmp_path):
    if any(c.isspace() for c in str(tmp_path)):
        pytest.skip("the maintainer scripts use unquoted /opt paths")
    return tmp_path


@needs_sh
def test_postinst_byte_compiles_the_app(root):
    """The desktop user cannot write __pycache__ under the root-owned app dir,
    so without this every launch and every chart subprocess re-parses."""
    app = root / "opt" / "frostbyte" / "app"
    (app / "state_maps").mkdir(parents=True)
    (app / "frostbyte_gui.py").write_text("X = 1\n")
    (app / "state_maps" / "ga_wwa.py").write_text("Y = 2\n")
    _fake_env_python(root, f'exec "{sys.executable}" "$@"')
    r = _run_script(_redirected("postinst", root), "configure")
    assert r.returncode == 0, r.stderr
    assert glob.glob(str(app / "__pycache__" / "frostbyte_gui.*.pyc")), (
        "postinst did not byte-compile the app")
    assert glob.glob(str(app / "state_maps" / "__pycache__" / "ga_wwa.*.pyc"))


@needs_sh
def test_postinst_never_fails_the_install_over_bytecode(root):
    (root / "opt" / "frostbyte" / "app").mkdir(parents=True)
    _fake_env_python(root, "exit 3")          # compileall blows up every time
    r = _run_script(_redirected("postinst", root), "configure")
    assert r.returncode == 0, r.stderr
    assert "byte-compiling the app failed" in r.stderr


@needs_sh
def test_prerm_removes_the_bytecode_dpkg_does_not_know_about(root):
    app = root / "opt" / "frostbyte" / "app"
    for d in (app / "__pycache__", app / "state_maps" / "__pycache__"):
        d.mkdir(parents=True)
        (d / "m.cpython-312.pyc").write_bytes(b"\0")
    (app / "m.py").write_text("")
    r = _run_script(_redirected("prerm", root), "remove")
    assert r.returncode == 0, r.stderr
    assert not glob.glob(str(app / "**" / "__pycache__"), recursive=True)
    assert (app / "m.py").exists(), "prerm removed more than the bytecode"


@needs_sh
def test_prerm_never_blocks_a_removal(root):
    r = _run_script(_redirected("prerm", root), "remove")   # no app dir at all
    assert r.returncode == 0, r.stderr


# --- the desktop knows the window is FrostByte -----------------------------------

def _desktop_entry():
    entry = {}
    with open(os.path.join(LINUX, "frostbyte.desktop"), encoding="utf-8") as fh:
        for line in fh:
            if "=" in line and not line.startswith("#"):
                key, value = line.rstrip("\n").split("=", 1)
                entry[key] = value
    return entry


def test_desktop_entry_matches_the_name_the_app_gives_itself():
    """X11 matches a window to its menu entry by StartupWMClass against the
    window class (Qt's application name); Wayland by the app id (Qt's desktop
    file name) against the .desktop file's own name."""
    import fb_splash
    assert _desktop_entry().get("StartupWMClass") == fb_splash.APP_NAME
    with open(os.path.join(LINUX, "build_deb.sh"), encoding="utf-8") as fh:
        build = fh.read()
    assert f"usr/share/applications/{fb_splash.DESKTOP_FILE_NAME}.desktop" in build


@pytest.mark.skipif(os.name == "nt", reason="Windows groups by AppUserModelID")
def test_set_app_identity_names_the_application():
    from PyQt6.QtWidgets import QApplication
    import fb_splash
    before = QApplication.applicationName(), QApplication.desktopFileName()
    try:
        fb_splash.set_app_identity()
        assert QApplication.applicationName() == "FrostByte"
        assert QApplication.desktopFileName() == "frostbyte"
    finally:
        QApplication.setApplicationName(before[0])
        QApplication.setDesktopFileName(before[1])


def test_boot_names_the_app_before_creating_it(monkeypatch):
    """Qt reads the window class when the first window is created, and
    fb_splash.begin() creates both the QApplication and that window."""
    import fb_splash
    calls = []
    monkeypatch.setattr(fb_splash, "set_app_identity",
                        lambda: calls.append("identity"))

    class _NoApp:
        @staticmethod
        def instance():
            calls.append("application")
            raise RuntimeError("stop before any window")

    monkeypatch.setattr(fb_splash, "QApplication", _NoApp)
    assert fb_splash.begin(["frostbyte"]) is None
    assert calls == ["identity", "application"]
