"""The Radar rail's 3D volume window (fb_radar3d_gui).

Backlog item 7 (2026-09-24). The window starts a nexrad_vol3d lane for the
rail's site and picks, shows each step it reports, and loads the page it
bakes. These pin that conversation with stand-ins for both ends: no web
engine and no process is started (the lane starter records, the view records
the URL it is handed).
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

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PyQt6.QtWidgets import QApplication, QLabel             # noqa: E402

app = QApplication.instance() or QApplication(["frostbyte-tests"])

import fb_radar3d_gui as G                                   # noqa: E402


class _View(QLabel):
    """Just enough of a QWebEngineView: it remembers the URL."""

    def __init__(self):
        super().__init__()
        self.urls = []

    def setUrl(self, url):
        self.urls.append(url.toLocalFile())


class _Lanes:
    def __init__(self):
        self.started = []

    def __call__(self, proc, program, args):
        self.started.append((proc, program, list(args)))


def _win(icao="KTLX", moment="REF"):
    lanes = _Lanes()
    w = G.Radar3DWindow(icao, moment, view_factory=lambda: (_View(), None),
                        start_lane=lanes, root="/fb")
    return w, lanes


def test_load_starts_one_lane_for_the_picks():
    w, lanes = _win("ktlx", "VEL")
    w.load()
    assert len(lanes.started) == 1
    _proc, _prog, args = lanes.started[0]
    assert args[0] == os.path.join("/fb", "engine", "nexrad_vol3d.py")
    assert args[1:] == ["KTLX", "--moment", "VEL", "--radius",
                        str(G.DEFAULT_RADIUS)]
    assert w.busy()
    assert "KTLX" in w.windowTitle()


def test_changing_a_picker_starts_a_new_lane():
    w, lanes = _win()
    w.load()
    w.radius_box.setCurrentIndex(w.radius_box.findData(60))
    assert len(lanes.started) == 2
    assert lanes.started[-1][2][-1] == "60"
    w.moment_box.setCurrentIndex(w.moment_box.findData("ZDR"))
    assert lanes.started[-1][2][3] == "ZDR"


def test_steps_are_said_and_the_page_is_loaded(tmp_path):
    w, _lanes = _win()
    w.load()
    w.take_line("VOL3D_STEP decoding tilt 3/15 (1.3°)")
    assert "decoding tilt 3/15" in w.status.text()
    assert w._stack.currentWidget() is w.placeholder
    page = str(tmp_path / "KTLX20260924_194723_REF_R150.html")
    w.take_line(f"VOL3D_PAGE {page}")
    assert w.view.urls == [page]
    assert w._stack.currentWidget() is w.view
    assert w.page_path() == page
    assert "19:47:23Z" in w.status.text()


def test_an_error_before_any_page_says_why_on_the_placeholder():
    w, _lanes = _win()
    w.load()
    w.take_line("VOL3D_ERROR no Level II volumes listed for KTLX")
    assert "no Level II volumes" in w.placeholder.text()
    assert w.status.text().startswith("⚠")


def test_an_error_after_a_page_keeps_the_page(tmp_path):
    w, _lanes = _win()
    page = str(tmp_path / "KTLX20260924_194723_REF_R150.html")
    w.take_line(f"VOL3D_PAGE {page}")
    w.take_line("VOL3D_ERROR the AWS NEXRAD Level II bucket is not answering")
    assert w._stack.currentWidget() is w.view
    assert "not answering" in w.status.text()


def test_set_site_moves_the_window_and_reloads():
    w, lanes = _win("KTLX", "REF")
    w.set_site("kfws", "VEL")
    assert w.icao() == "KFWS" and w.moment() == "VEL"
    assert lanes.started[-1][2][1:4] == ["KFWS", "--moment", "VEL"]


def test_closing_stops_the_lane():
    w, _lanes = _win()
    w.load()
    assert w.busy()
    w.close()
    assert not w.busy()
