"""Zoom and pan on the NEXRAD pane's picture.

Evan: "can you make it so i can zoom in on the image and pan around."

A panel frame is up to 600 km across and the thing being looked at is usually
one county of it, shown in a pane half a screen wide. The pane was a QLabel with
the scan scaled to fit and no way in.

The load-bearing property is not the zoom, it is that the zoom STAYS: the loop
swaps a scan eight times a second and the 5-minute catch-up lands new ones
behind the reader, so a view held in pixels of the frame it was set on would
be thrown away almost immediately. Zooming into a hook echo and pressing play
is the entire point.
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

import pytest
from PyQt6.QtCore import QEvent, QPoint, QPointF, Qt
from PyQt6.QtGui import QColor, QMouseEvent, QPixmap, QWheelEvent
from PyQt6.QtWidgets import QApplication

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
import frostbyte_gui                                            # noqa: E402
from frostbyte_gui import NexradSiteViewer, ZoomPanImage        # noqa: E402

app = QApplication.instance() or QApplication(["frostbyte-tests"])

# Panes are kept for the length of the module and then shut down on purpose.
# Each one is shown, which starts the 5-minute catch-up clock (showEvent), and
# a running QTimer on a widget still alive at interpreter exit takes Qt down
# with it -- a segfault after a green run, which is a nasty thing to leave for
# whoever adds the next test here.
_kept = []


@pytest.fixture(scope="module", autouse=True)
def _quiet_panes():
    yield
    # Stopped and hidden, NOT deleted. Every pane here was shown, which starts
    # the 5-minute catch-up clock (showEvent), and a QTimer still ticking when
    # the interpreter exits takes Qt down with it -- a segfault after a green
    # run. Deleting them instead races Qt's own teardown and crashes a
    # different way, so they are simply silenced and left for the
    # QApplication to reap, which is what the other map suites do.
    for v in _kept:
        try:
            v.stop_playback()
            v._auto_timer.stop()
            v.hide()
        except RuntimeError:
            pass
    app.processEvents()


@pytest.fixture(scope="module")
def scans(tmp_path_factory):
    """Real PNGs on disk: the pane loads its frames with QPixmap(path), and a
    null pixmap would let every assertion here pass without drawing."""
    d = tmp_path_factory.mktemp("scans")
    out = []
    for i in range(4):
        pm = QPixmap(1150, 1175)               # radar_nexrad's panel geometry
        pm.fill(QColor(20 + 30 * i, 40, 80))
        p = str(d / f"scan{i}.png")
        assert pm.save(p)
        out.append((f"2026-09-09T14:{10 * i:02d}:00+00:00", p))
    return out


def _pane(scans, n=4):
    v = NexradSiteViewer()
    v.resize(800, 400)
    v.show()
    app.processEvents()
    v.begin(f"KFFC · Correlation Coefficient (N0C) · last {n} scans", depth=n)
    for valid, path in scans[:n]:
        v.add_frame(valid, path)
    v.finish()
    app.processEvents()
    _kept.append(v)
    return v


def _wheel(w, x, y, notches):
    """A wheel turn, landed: the pane glides to the zoom a notch asks for
    (test_the_wheel_glides pins the glide itself); these tests are about
    where it arrives."""
    w.wheelEvent(QWheelEvent(
        QPointF(x, y), QPointF(x, y), QPoint(0, 0),
        QPoint(0, int(120 * notches)), Qt.MouseButton.NoButton,
        Qt.KeyboardModifier.NoModifier, Qt.ScrollPhase.NoScrollPhase, False))
    w.finish_zoom()


def _drag(w, x0, y0, x1, y1):
    w.mousePressEvent(QMouseEvent(
        QEvent.Type.MouseButtonPress, QPointF(x0, y0), QPointF(x0, y0),
        Qt.MouseButton.LeftButton, Qt.MouseButton.LeftButton,
        Qt.KeyboardModifier.NoModifier))
    w.mouseMoveEvent(QMouseEvent(
        QEvent.Type.MouseMove, QPointF(x1, y1), QPointF(x1, y1),
        Qt.MouseButton.NoButton, Qt.MouseButton.LeftButton,
        Qt.KeyboardModifier.NoModifier))
    w.mouseReleaseEvent(QMouseEvent(
        QEvent.Type.MouseButtonRelease, QPointF(x1, y1), QPointF(x1, y1),
        Qt.MouseButton.LeftButton, Qt.MouseButton.NoButton,
        Qt.KeyboardModifier.NoModifier))


# --- the view itself -------------------------------------------------------
def test_it_opens_on_the_whole_scan(scans):
    v = _pane(scans)
    assert v.zoom() == 1.0
    assert not v._img.is_zoomed()


def test_the_wheel_bottoms_out_on_the_whole_scan(scans):
    """SectorMapView's floor, for the same reason it has one: out past fit is
    a smaller picture adrift in a bigger pane, with nothing out there to go
    and look at."""
    v = _pane(scans)
    _wheel(v._img, 400, 200, -8)
    assert v.zoom() == 1.0


def test_the_wheel_is_always_accepted(scans):
    """The pane sits inside the tab's scroll area. A wheel event handed back
    propagates up into it, so at the zoom floor the gesture would silently
    stop zooming and start scrolling the page instead."""
    v = _pane(scans)
    for notches in (-4, 3):
        ev = QWheelEvent(QPointF(400, 200), QPointF(400, 200), QPoint(0, 0),
                         QPoint(0, int(120 * notches)), Qt.MouseButton.NoButton,
                         Qt.KeyboardModifier.NoModifier,
                         Qt.ScrollPhase.NoScrollPhase, False)
        ev.ignore()
        v._img.wheelEvent(ev)
        assert ev.isAccepted(), f"{notches} notches leaked to the page"
    # ...including with no picture at all, which is the state at boot.
    bare = ZoomPanImage()
    ev = QWheelEvent(QPointF(10, 10), QPointF(10, 10), QPoint(0, 0),
                     QPoint(0, 120), Qt.MouseButton.NoButton,
                     Qt.KeyboardModifier.NoModifier,
                     Qt.ScrollPhase.NoScrollPhase, False)
    ev.ignore()
    bare.wheelEvent(ev)
    assert ev.isAccepted()


def test_the_wheel_zooms_about_the_cursor(scans):
    """What was under the pointer stays under it — the difference between
    zooming toward a storm and zooming toward the middle of the pane."""
    v = _pane(scans)
    _wheel(v._img, 400, 200, 8)               # past the letterbox on both axes
    at = QPointF(300.0, 120.0)
    before = v._img.image_at(at)
    _wheel(v._img, at.x(), at.y(), 1)
    after = v._img.image_at(at)
    assert v.zoom() > 1.0
    assert before == pytest.approx(after, abs=1e-6)


def test_dragging_pans_and_cannot_push_the_scan_off_the_pane(scans):
    v = _pane(scans)
    _wheel(v._img, 400, 200, 8)
    before = (v._img._cx, v._img._cy)
    _drag(v._img, 400, 200, 250, 150)
    assert (v._img._cx, v._img._cy) != before
    for _ in range(6):                        # heave at it
        _drag(v._img, 400, 200, -3000, -3000)
    _s, ox, oy, dw, dh = v._img._placement()
    assert ox <= 0.001 and ox >= v._img.width() - dw - 0.001
    assert oy <= 0.001 and oy >= v._img.height() - dh - 0.001


def test_double_click_puts_the_whole_scan_back(scans):
    v = _pane(scans)
    _wheel(v._img, 400, 200, 6)
    _drag(v._img, 400, 200, 300, 150)
    v._img.mouseDoubleClickEvent(QMouseEvent(
        QEvent.Type.MouseButtonDblClick, QPointF(400, 200), QPointF(400, 200),
        Qt.MouseButton.LeftButton, Qt.MouseButton.LeftButton,
        Qt.KeyboardModifier.NoModifier))
    assert v.zoom() == 1.0
    assert (v._img._cx, v._img._cy) == (0.5, 0.5)


# --- THE POINT: the zoom survives the loop --------------------------------
def test_the_zoom_holds_while_the_loop_plays(scans):
    """Zoom into a couplet, press play, and stay on the couplet."""
    v = _pane(scans)
    _wheel(v._img, 400, 200, 8)
    _drag(v._img, 400, 200, 300, 160)
    where = (v.zoom(), v._img._cx, v._img._cy)
    for _ in range(len(scans) * 3):
        v._advance()
    assert (v.zoom(), v._img._cx, v._img._cy) == where


def test_the_zoom_holds_when_a_catch_up_lands_a_new_scan(scans, tmp_path):
    """The 5-minute clock adds scans behind the reader; _trim then drops the
    oldest. Neither is a request to go back to the whole frame."""
    v = _pane(scans, n=3)
    _wheel(v._img, 400, 200, 8)
    where = (v.zoom(), v._img._cx, v._img._cy)
    v.refresh()
    v.add_frame(*scans[3])
    v.finish()
    assert v.frame_count() == 3               # trimmed back to the rail's depth
    assert (v.zoom(), v._img._cx, v._img._cy) == where


def test_the_zoom_survives_a_resize(scans):
    v = _pane(scans)
    _wheel(v._img, 400, 200, 8)
    z = v.zoom()
    v.resize(500, 700)
    app.processEvents()
    assert v.zoom() == z
    _s, ox, oy, dw, dh = v._img._placement()      # ...and stays legal
    assert (dw <= v._img.width() or
            (ox <= 0.001 and ox >= v._img.width() - dw - 0.001))


# --- when it SHOULD be dropped --------------------------------------------
def test_new_ground_resets_the_view_and_the_same_ground_does_not(scans):
    """A new site or product is somewhere else and the reset is right.
    Changing the scan count or flipping Warnings re-renders the very same
    window over the very same county; forgetting a deliberate zoom for that
    reads as the app losing its place."""
    v = _pane(scans)
    _wheel(v._img, 400, 200, 8)
    assert v._img.is_zoomed()
    v.begin("same site, more scans", depth=8, new_ground=False)
    assert v._img.is_zoomed(), "a scan-count change threw the zoom away"
    v.begin("KLOT · Base Velocity", depth=8, new_ground=True)
    assert not v._img.is_zoomed()


def test_the_rail_calls_it_new_ground_only_for_a_site_or_product_change():
    """The launcher decides; the pane obeys. Pinned on the signature the
    reload builds, so the two cannot drift apart."""
    import inspect
    src = inspect.getsource(
        frostbyte_gui.WeatherLauncherApp._nexrad_panel_reload)
    assert "new_ground=" in src
    assert "prev[:2] != sig[:2]" in src, (
        "the reset must key on the site and product, not the whole signature")
    assert "sig = (icao, code, n, wwa)" in src, (
        "the signature moved; the [:2] slice above no longer means "
        "site-and-product")


# --- what the picture can no longer tell you -------------------------------
def test_the_valid_time_moves_out_of_the_picture_and_into_the_bar(scans):
    """Every scan carries its valid time in the data bar baked across the
    bottom of the render, and zooming is precisely the act of pushing that
    strip off screen. The pane held each frame's time all along and never
    showed it."""
    v = _pane(scans)
    assert "14:30Z" in v._info.text(), v._info.text()
    v._show(0)
    assert "14:00Z" in v._info.text(), v._info.text()
    assert "KFFC" in v._info.text(), "the product line lost its own name"


def test_an_unreadable_stamp_is_shown_rather_than_dropped():
    assert NexradSiteViewer._fmt_valid("2026-09-09T14:30:00+00:00") == "14:30Z"
    assert NexradSiteViewer._fmt_valid("") == ""
    assert NexradSiteViewer._fmt_valid(None) == ""
    assert NexradSiteViewer._fmt_valid("?") == "?"


# --- the affordances -------------------------------------------------------
def test_the_reset_button_lights_only_when_there_is_a_zoom_to_undo(scans):
    """The sector map's ⤢ Fit rule: a button that silently does nothing reads
    as broken."""
    v = _pane(scans)
    assert not v._fit_btn.isEnabled()
    assert v._zoom_pill.text() == ""
    _wheel(v._img, 400, 200, 5)
    assert v._fit_btn.isEnabled()
    assert v._zoom_pill.text().endswith("×")
    v._fit_btn.click()
    assert v.zoom() == 1.0
    assert not v._fit_btn.isEnabled()
    assert v._zoom_pill.text() == ""


def test_the_pane_teaches_the_house_gesture(scans):
    v = _pane(scans)
    tip = v._img.toolTip()
    for phrase in ("Scroll to zoom", "drag to pan", "double-click"):
        assert phrase in tip, tip


def test_a_frame_that_will_not_decode_does_not_take_the_pane_down(scans):
    """_pixmap caches whatever QPixmap(path) returned, nulls included, and the
    boot warm can run _show before the pane has ever been laid out."""
    v = NexradSiteViewer()
    v.begin("nothing here", depth=2)
    v.add_frame("2026-09-09T14:00:00+00:00", "/nowhere/missing.png")
    v.finish()
    assert v.frame_count() == 1
    assert v.zoom() == 1.0
    v._img.wheelEvent(QWheelEvent(
        QPointF(5, 5), QPointF(5, 5), QPoint(0, 0), QPoint(0, 120),
        Qt.MouseButton.NoButton, Qt.KeyboardModifier.NoModifier,
        Qt.ScrollPhase.NoScrollPhase, False))
    _drag(v._img, 5, 5, 40, 40)
    assert v._img._placement() is None       # nothing to place, and no crash


# --- when a load brings nothing ----------------------------------------------
class _Proc:
    """The --panel lane's stdout, as _on_nexrad_panel_output reads it."""

    def __init__(self, text):
        self._text = text.encode("utf-8")

    def readAllStandardOutput(self):
        out, self._text = self._text, b""
        return out


def _feed(pane, text, finished=True):
    import types
    host = types.SimpleNamespace(_nexrad_proc=_Proc(text), nexrad_viewer=pane,
                                 _nexrad_buf="")
    frostbyte_gui.WeatherLauncherApp._on_nexrad_panel_output(host)
    if finished:
        frostbyte_gui.WeatherLauncherApp._on_nexrad_panel_finished(host)
    return host


def test_a_dead_feed_is_said_in_the_picture(scans):
    """THREDDS answering 503 used to leave a black picture over a 10 px grey
    line that said the product might be idle. The lane now says what went
    wrong, and the pane puts it where the scan would be, with when it will
    ask again -- and the lane ending does not paper over it."""
    v = NexradSiteViewer()
    v.resize(800, 400)
    v.show()
    _kept.append(v)
    v.begin("KVWX · Base Reflectivity (N0B) · last 24 scans", depth=24)
    _feed(v, "PANEL_ERROR the Unidata THREDDS radar feed is not answering "
             "(HTTP 503)\nPANEL_DONE 0\n")
    said = v._img.placeholder()
    # "when it will ask again" is the pane's own clock (two minutes since
    # 2026-09-30, for the SAILS passes).
    again = f"{int(round(v._AUTO_REFRESH_S / 60))} minutes"
    assert "not answering (HTTP 503)" in said and again in said
    assert v._status.text() == said
    # a new load starts clean
    v.begin("KVWX · Base Velocity (N0G) · last 24 scans", depth=24)
    assert v._img.placeholder() == "" and v.problem() == ""
    # and a lane that dies without a word still gets one
    _feed(v, "")
    assert "nothing came back" in v._img.placeholder()


def test_a_failed_catch_up_keeps_the_loop_and_says_why(scans):
    v = _pane(scans)
    v.refresh()
    _feed(v, "PANEL_ERROR the Unidata THREDDS radar feed is not answering "
             "(no answer in 30 s)\nPANEL_DONE 0\n")
    assert v.frame_count() == 4
    assert v._status.text().startswith("4 scans · ")
    assert "not answering" in v._status.text()
    # the scan is still what the picture shows
    assert v._img._pix is not None and not v._img._pix.isNull()


# --- a cached replay ---------------------------------------------------------
def test_a_cached_replay_decodes_one_frame_not_the_whole_loop(scans, tmp_path):
    """A warm lane speaks every cached PANEL_FRAME in the same instant,
    oldest first. Handed over one at a time, each was the newest yet, so
    every one of them was decoded on the GUI thread: ~4.7 s of frozen app
    for a 200-scan replay."""
    v = NexradSiteViewer()
    v.resize(800, 400)
    v.show()
    _kept.append(v)
    v.begin("KVWX · Base Reflectivity (N0B) · last 200 scans", depth=200)
    decoded = []
    real = v._pixmap
    v._pixmap = lambda path: (decoded.append(path), real(path))[1]
    from datetime import datetime, timedelta, timezone
    t0 = datetime(2026, 9, 16, 7, 25, tzinfo=timezone.utc)
    stamps = [(t0 + timedelta(minutes=5 * k)).isoformat() for k in range(200)]
    # oldest first, as the lane speaks a cached loop; only the newest exists
    lines = [f"PANEL_FRAME {when} {tmp_path / f'f{k:03d}.png'}"
             for k, when in enumerate(stamps[:-1])]
    lines.append(f"PANEL_FRAME {stamps[-1]} {scans[0][1]}")
    _feed(v, "PANEL_NOTE listing…\n" + "\n".join(lines)
          + "\nPANEL_DONE 200\n")
    assert v.frame_count() == 200
    assert decoded == [scans[0][1]], len(decoded)
    assert v.current_frame() == (stamps[-1], scans[0][1])
    assert v._status.text() == "200 scans · ▶ plays"


def test_frames_split_by_other_lines_keep_the_lane_s_order(scans):
    v = NexradSiteViewer()
    v.resize(800, 400)
    v.show()
    _kept.append(v)
    v.begin("KVWX · Base Reflectivity (N0B) · last 4 scans", depth=4)
    _feed(v, "".join(f"PANEL_FRAME {valid} {path}\n"
                     for valid, path in scans[:2])
          + "PANEL_NOTE fetching 2 scans…\n"
          + "".join(f"PANEL_FRAME {valid} {path}\n"
                    for valid, path in scans[2:]), finished=False)
    assert v.frame_paths() == [p for _v, p in scans]
    assert v.current_frame() == scans[-1]


def test_a_hidden_pane_lets_its_decoded_frames_go(scans):
    """The pixmap cache held up to 48 full-resolution frames (~260 MB) for
    the rest of the session once the reader left the Radar page or flipped
    to Mosaics. Hidden, it holds none; the scan on screen stays up."""
    v = _pane(scans)
    for i in range(4):
        v._show(i)
    assert v._pix
    v.hide()
    app.processEvents()
    assert v._pix == {}
    assert frostbyte_gui.NexradSiteViewer._PIX_CACHE_MAX <= 24
    v.show()
    app.processEvents()
    assert v._img._pix is not None and not v._img._pix.isNull()
    v._show(0)
    assert len(v._pix) == 1



def test_the_wheel_glides_and_keeps_the_ground_under_the_pointer(scans):
    """A notch no longer jumps: the zoom travels there over _GLIDE_MS, eased,
    the point under the pointer held still the whole way, and a second
    notch mid-glide adds to where the first was going."""
    import time as _time
    v = _pane(scans)
    img = v._img
    _wheel(img, 400, 200, 8)          # past the letterbox on both axes
    at = QPointF(300.0, 120.0)
    ground = img.image_at(at)
    z0 = v.zoom()
    img.wheelEvent(QWheelEvent(
        at, at, QPoint(0, 0), QPoint(0, 240), Qt.MouseButton.NoButton,
        Qt.KeyboardModifier.NoModifier, Qt.ScrollPhase.NoScrollPhase, False))
    assert v.zoom() == z0 and img.moving, "a glide, not a jump"
    seen = []
    deadline = _time.monotonic() + 2.0
    while img._glide is not None and _time.monotonic() < deadline:
        app.processEvents()
        _time.sleep(0.005)
        seen.append(v.zoom())
        assert img.image_at(at) == pytest.approx(ground, abs=1e-6)
    want = z0 * img._STEP ** 2
    assert v.zoom() == pytest.approx(want)
    assert any(z0 < z < want for z in seen), "it passed through between"
    assert not img.moving
    # two notches in quick succession land two notches in
    img.wheelEvent(QWheelEvent(
        at, at, QPoint(0, 0), QPoint(0, 120), Qt.MouseButton.NoButton,
        Qt.KeyboardModifier.NoModifier, Qt.ScrollPhase.NoScrollPhase, False))
    img.wheelEvent(QWheelEvent(
        at, at, QPoint(0, 0), QPoint(0, 120), Qt.MouseButton.NoButton,
        Qt.KeyboardModifier.NoModifier, Qt.ScrollPhase.NoScrollPhase, False))
    img.finish_zoom()
    assert v.zoom() == pytest.approx(want * img._STEP ** 2)
