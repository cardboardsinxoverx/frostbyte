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
"""
import os
import subprocess
import sys
import textwrap

import pytest

HERE = os.path.dirname(os.path.abspath(__file__))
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


def _run(tmp_path, release):
    env = dict(os.environ, QT_QPA_PLATFORM="offscreen",
               FROSTBYTE_CACHE=str(tmp_path / "cache"),
               QTWEBENGINE_CHROMIUM_FLAGS=os.environ.get(
                   "QTWEBENGINE_CHROMIUM_FLAGS", "--disable-gpu"))
    r = subprocess.run([sys.executable, "-c",
                        CHILD.format(here=HERE, release=release)],
                       cwd=HERE, env=env, capture_output=True, text=True,
                       timeout=180)
    out = r.stdout + r.stderr
    if "NO-WEBENGINE" in out:
        pytest.skip("QtWebEngine is not installed here")
    return r.returncode, out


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
    main = src[src.index('if __name__ == "__main__":\n    missing'):]
    assert "_release_web_profile()" in main
    assert main.index("_rc = app.exec()") < main.index("_release_web_profile()") \
        < main.index("sys.exit(_rc)")
