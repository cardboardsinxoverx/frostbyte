"""A clean quit tears the web pages down before the profile they share.

THE BUG THIS PINS. frostbyte_gui's __main__ ended with sys.exit while the
launcher still owned every page built on the shared QWebEngineProfile.
Interpreter shutdown clears a __main__ module's single-underscore globals
first, so _FB_WEB_PROFILE went before the pages, and Chromium logged "Release
of profile requested but WebEnginePage still not deleted. Expect troubles !"
once per page -- the last lines of the one clean-exit log on Evan's desk --
with a crash on quit as the "troubles".

Each case runs in its own interpreter, because what is under test is how a
process ENDS. The child reproduces that shutdown order by hand (dropping the
module global while the window is alive), which is exactly what happens when
the module is __main__.

AND WHICH PROFILE EACH PAGE IS ON, which is the same subject from the other
end: a page built with no profile is on Chromium's DEFAULT one, so the release
above cannot cover it, however carefully it is ordered. Two windows were built
that way (the served-page window and the bathymetry pane) until web_page_for
gave them the app's.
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
import os
import subprocess
import sys
import textwrap

import pytest

HERE = _fb_sources.ROOT
WARNING = "Release of profile requested but WebEnginePage still not deleted"

CHILD = textwrap.dedent("""
    import gc, os, sys
    sys.path.insert(0, {here!r})
    try:
        from PyQt6.QtWebEngineWidgets import QWebEngineView  # noqa: F401
    except Exception:
        print("NO-WEBENGINE", flush=True)
        sys.exit(0)
    from PyQt6.QtCore import QTimer
    from PyQt6.QtWidgets import QApplication, QMainWindow, QVBoxLayout, QWidget
    import frostbyte_gui as G

    app = QApplication(["web-profile-exit"])
    win = QMainWindow()
    host = QWidget()
    lay = QVBoxLayout(host)
    win.setCentralWidget(host)
    keep = []
    for i in range(2):
        view, page = G.make_web_view()
        view.setHtml("<p>docked %d</p>" % i)
        lay.addWidget(view)
        keep.append((view, page))
    loose, loose_page = G.make_web_view()      # a window of its own
    loose.setHtml("<p>floating</p>")
    loose.show()
    win.show()
    QTimer.singleShot(1200, app.quit)
    rc = app.exec()
    if {release}:
        print("RELEASED", G._release_web_profile(), flush=True)
    G._FB_WEB_PROFILE = None                   # what __main__'s shutdown does
    gc.collect()
    print("EXIT", rc, flush=True)
    sys.exit(rc)
""")


def _run_child(code, tmp_path):
    env = dict(os.environ, QT_QPA_PLATFORM="offscreen",
               FROSTBYTE_CACHE=str(tmp_path / "cache"),
               QTWEBENGINE_CHROMIUM_FLAGS=os.environ.get(
                   "QTWEBENGINE_CHROMIUM_FLAGS", "--disable-gpu"))
    r = subprocess.run([sys.executable, "-c", code],
                       cwd=HERE, env=env, capture_output=True, text=True,
                       timeout=180)
    out = r.stdout + r.stderr
    if "NO-WEBENGINE" in out:
        pytest.skip("QtWebEngine is not installed here")
    return r.returncode, out


def _run(tmp_path, release):
    return _run_child(CHILD.format(here=HERE, release=release), tmp_path)


def test_quitting_with_pages_alive_is_what_warns(tmp_path):
    """The control: without the release, this shutdown order does produce
    the warning here, so the next test's silence means something."""
    rc, out = _run(tmp_path, release=False)
    assert rc == 0, out[-2000:]
    if WARNING not in out:
        pytest.skip("this Qt build does not report the release order")


def test_release_deletes_the_pages_before_the_profile(tmp_path):
    rc, out = _run(tmp_path, release=True)
    assert rc == 0, out[-2000:]
    assert "RELEASED True" in out, out[-2000:]
    assert WARNING not in out, "a page outlived the profile it was built on"


def test_main_releases_the_profile_before_exiting():
    """The helper is only a fix if the launcher's exit path calls it."""
    src = open(os.path.join(HERE, "frostbyte_gui.py"), encoding="utf-8").read()
    # The launcher's own main block is the file's last one (the others are
    # helper scripts' guards); what opens it has changed and will again.
    main = src[src.rindex('\nif __name__ == "__main__":'):]
    assert "missing = [f for k, f in SCRIPT_FILES" in main
    assert "_release_web_profile()" in main
    assert main.index("_rc = app.exec()") < main.index("_release_web_profile()") \
        < main.index("sys.exit(_rc)")


# ---------------------------------------------------------------------------
# Which profile a page is built on
# ---------------------------------------------------------------------------
PROFILE_CHILD = textwrap.dedent("""
    import sys
    sys.path.insert(0, {here!r})
    try:
        from PyQt6.QtWebEngineWidgets import QWebEngineView
    except Exception:
        print("NO-WEBENGINE", flush=True)
        sys.exit(0)
    from PyQt6.QtWidgets import QApplication
    import frostbyte_gui as G

    app = QApplication(["web-profile-shared"])
    shared = G._fb_web_profile()
    view = QWebEngineView()
    page = G.web_page_for(view)
    view.setPage(page)
    untouched = QWebEngineView()            # nobody gave this one a page
    print("SHARED", page.profile() is shared, flush=True)
    print("DEFAULT-DIFFERS", untouched.page().profile() is not shared, flush=True)
    print("ON-THE-M2", bool(shared.persistentStoragePath()), flush=True)
    sys.exit(0)
""")


def test_a_page_is_built_on_the_apps_own_profile(tmp_path):
    """web_page_for's whole job. The third line is why it matters beyond
    tidiness: the shared profile keeps its cache and storage where
    _fb_web_profile put it, and the default one does not."""
    rc, out = _run_child(PROFILE_CHILD.format(here=HERE), tmp_path)
    assert rc == 0, out[-2000:]
    assert "SHARED True" in out, out[-2000:]
    assert "DEFAULT-DIFFERS True" in out, out[-2000:]
    assert "ON-THE-M2 True" in out, out[-2000:]


def test_no_surface_builds_a_page_without_a_profile():
    """Read off the source, because what is under test is every construction
    site and not the one a test can reach. Two functions own the choice --
    make_web_view for the surfaces that can take its chrome, web_page_for for
    the two that cannot -- and nowhere else may build a page with no profile
    to put it on."""
    import ast

    with open(os.path.join(HERE, "frostbyte_gui.py"), encoding="utf-8") as fh:
        tree = ast.parse(fh.read())
    owners = {"make_web_view", "web_page_for"}
    inside, seen = set(), set()
    for node in ast.walk(tree):
        if isinstance(node, ast.FunctionDef) and node.name in owners:
            seen.add(node.name)
            for sub in ast.walk(node):
                if isinstance(sub, ast.Call):
                    inside.add(id(sub))
    bare = [n.lineno for n in ast.walk(tree)
            if isinstance(n, ast.Call)
            and getattr(n.func, "id", "") == "_FBWebPage"
            and id(n) not in inside and len(n.args) < 2]
    assert not bare, (
        f"frostbyte_gui.py builds a page with no profile at line(s) {bare}: it "
        f"would land on Chromium's default profile. Use web_page_for(view).")
    # Checked last, because a rename makes the check above toothless rather
    # than wrong, and the line numbers are the more useful answer when there
    # are any.
    assert seen == owners, (
        f"the two functions that own the profile choice are now {seen}: this "
        f"check can no longer tell a bare page from a deliberate one")
