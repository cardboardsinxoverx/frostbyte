"""The NEXRAD pane's five-minute catch-up, on a stand-in launcher.

The real WeatherLauncherApp._nexrad_panel_reload / _nexrad_panel_refresh run
on an owner that holds a real NexradSiteViewer and records what it would
have spawned, so no launcher is built and no render process starts.

WHAT THIS PINS.

1. The VWP is one wall, not a loop. Each catch-up's wall is filed under the
   newest volume's name, and a pane kept to the rail's depth held every one
   of them: an hour on the page was a twelve-frame "loop" of stale walls.

2. A catch-up asks before it renders. Every five minutes the pane started a
   whole radar_nexrad --panel interpreter (~10 s of a core, a few hundred MB)
   to learn, about half the time in clear air, that there was no new scan.
   One catalog GET (nexrad_tools.newest_scan) answers that first; the
   renderer runs only for a newer scan, or when the check cannot tell.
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
from datetime import datetime, timezone
import os

from PyQt6.QtWidgets import QApplication, QCheckBox, QComboBox

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
import frostbyte_gui as G                                       # noqa: E402

app = QApplication.instance() or QApplication(["frostbyte-tests"])
W = G.WeatherLauncherApp


class _Owner:
    _nexrad_panel_reload = W._nexrad_panel_reload
    _nexrad_panel_refresh = W._nexrad_panel_refresh
    _nexrad_product_label = W._nexrad_product_label
    _nexrad_catch_up = getattr(W, "_nexrad_catch_up", None)
    NEXRAD_PRODUCT_MENU = W.NEXRAD_PRODUCT_MENU

    def __init__(self, code="N0B", n=24, icao="KVWX"):
        self.nexrad_viewer = G.NexradSiteViewer()
        self.nexrad_viewer.isVisible = lambda: True       # on screen
        self.radar_site = QComboBox()
        self.radar_site.addItem(G.nexrad_site_label(icao))
        self.radar_nexrad_wwa = QCheckBox()
        self._radar_mode = "nexrad"
        self._radar_nexrad_prod = code
        self._radar_nexrad_count = n
        self._nexrad_panel_sig = None
        self._nexrad_proc = None
        self.spawned = []
        self.listed = None             # what the catalog check will answer
        self.checks = []               # (icao, code, done) of checks sent
        self.answer_now = True

    def _nexrad_probe_newest(self, icao, code, done):
        self.checks.append((icao, code, done))
        if self.answer_now:
            done(self.listed)

    def _nexrad_stop_proc(self):
        self._nexrad_proc = None

    def _nexrad_panes_reload(self, refresh=False):
        pass                           # single view: no linked panes here

    def _nexrad_storms_reload(self, force=False):
        pass                           # Storms off: no storms lane here

    def _nexrad_fps_value(self):
        return 8

    def _nexrad_spawn(self, icao, code, n, wwa):
        self.spawned.append((icao, code, n, wwa))
        self._nexrad_proc = object()

    def land(self, valid_iso, path):
        """The render speaks its frame and exits."""
        self.nexrad_viewer.add_frame(valid_iso, path)
        self.nexrad_viewer.finish()
        self._nexrad_proc = None


def test_vwp_catch_ups_keep_one_wall_not_a_pile_of_them():
    o = _Owner(code="NVW", n=24)
    v = o.nexrad_viewer
    o._nexrad_panel_reload()
    assert len(o.spawned) == 1
    o.land("2026-09-17T12:00:00+00:00", "/nowhere/kvwx_nvw_20260917_1200_x24.png")
    for k, stamp in enumerate(("1205", "1210", "1215"), start=1):
        o._nexrad_panel_refresh()
        assert len(o.spawned) == 1 + k
        o.land(f"2026-09-17T{stamp[:2]}:{stamp[2:]}:00+00:00",
               f"/nowhere/kvwx_nvw_20260917_{stamp}_x24.png")
    assert v.frame_count() == 1, f"{v.frame_count()} walls held after 3 catch-ups"
    assert v.frame_paths() == ["/nowhere/kvwx_nvw_20260917_1215_x24.png"]


def test_a_scan_loop_still_keeps_the_count_the_rail_asked_for():
    o = _Owner(code="N0B", n=3)
    v = o.nexrad_viewer
    o._nexrad_panel_reload()
    for i in range(3):
        v.add_frame(f"2026-09-17T12:0{i}:00+00:00", f"/nowhere/{i}.png")
    o.land("2026-09-17T12:02:00+00:00", "/nowhere/2.png")
    o._nexrad_panel_refresh()
    o.land("2026-09-17T12:03:00+00:00", "/nowhere/3.png")
    assert v.frame_paths() == ["/nowhere/1.png", "/nowhere/2.png", "/nowhere/3.png"]


# --- the check before a catch-up -------------------------------------------
def _loaded(o, stamps=("12:00", "12:05")):
    o._nexrad_panel_reload()
    for hm in stamps:
        o.nexrad_viewer.add_frame(f"2026-09-17T{hm}:00+00:00",
                                  f"/nowhere/{hm.replace(':', '')}.png")
    o.nexrad_viewer.finish()
    o._nexrad_proc = None
    return len(o.spawned)


def _utc(hm):
    return datetime(2026, 9, 17, int(hm[:2]), int(hm[3:]), tzinfo=timezone.utc)


def test_no_new_scan_means_no_render():
    o = _Owner(code="N0B", n=24)
    before = _loaded(o)
    o.listed = _utc("12:05")                       # the scan the loop ends on
    o._nexrad_panel_refresh()
    assert o.checks, "the catch-up did not ask the feed"
    assert len(o.spawned) == before, "a renderer started with nothing new to draw"
    v = o.nexrad_viewer
    assert v.done() and not v._refreshing and v.frame_count() == 2


def test_a_newer_scan_starts_the_render():
    o = _Owner(code="N0B", n=24)
    before = _loaded(o)
    o.listed = _utc("12:10")
    o._nexrad_panel_refresh()
    assert len(o.spawned) == before + 1
    assert o.spawned[-1] == ("KVWX", "N0B", 24, False)


def test_a_check_that_cannot_tell_renders_as_before():
    o = _Owner(code="N0B", n=24)
    before = _loaded(o)
    o.listed = None
    o._nexrad_panel_refresh()
    assert len(o.spawned) == before + 1


def test_checks_are_not_stacked_and_a_new_load_outranks_one():
    o = _Owner(code="N0B", n=24)
    before = _loaded(o)
    o.answer_now = False
    o._nexrad_panel_refresh()
    o._nexrad_panel_refresh()                      # the tick again, check still out
    assert len(o.checks) == 1
    # The reader picks the count again meanwhile: a real load begins.
    o._nexrad_panel_reload(force=True)
    assert len(o.spawned) == before + 1
    _icao, _code, done = o.checks[0]
    done(_utc("12:30"))                            # the late answer
    assert len(o.spawned) == before + 1, "a stale check started a second render"


def test_newest_scan_reads_the_catalog(monkeypatch):
    import requests
    import nexrad_tools

    class _R:
        def __init__(self, status, text=""):
            self.status_code, self.text = status, text

    cat = ('<dataset name="Level3_VWX_N0B_20260917_1155.nids"/>'
           '<dataset name="Level3_VWX_N0B_20260917_1207.nids"/>'
           '<dataset name="Level3_VWX_N0B_20260917_1201.nids"/>')
    urls = []

    def _get(url, **_kw):
        urls.append(url)
        return _R(200, cat)
    monkeypatch.setattr(requests, "get", _get)
    now = datetime(2026, 9, 17, 12, 9, tzinfo=timezone.utc)
    assert nexrad_tools.newest_scan("KVWX", "N0B", now=now) == _utc("12:07")
    assert urls == [f"{nexrad_tools.THREDDS_L3}/N0B/VWX/20260917/catalog.xml"]

    # Just past 00Z: today's directory is not there yet, yesterday's is.
    replies = [_R(404), _R(200, cat.replace("20260917", "20260916"))]
    monkeypatch.setattr(requests, "get", lambda url, **_kw: replies.pop(0))
    got = nexrad_tools.newest_scan("KVWX", "N0B", now=now)
    assert got == datetime(2026, 9, 16, 12, 7, tzinfo=timezone.utc)

    # Trouble is "don't know", never "nothing new".
    def _boom(url, **_kw):
        raise requests.ConnectionError("down")
    monkeypatch.setattr(requests, "get", _boom)
    assert nexrad_tools.newest_scan("KVWX", "N0B", now=now) is None
    monkeypatch.setattr(requests, "get", lambda url, **_kw: _R(503))
    assert nexrad_tools.newest_scan("KVWX", "N0B", now=now) is None
    monkeypatch.setattr(requests, "get", lambda url, **_kw: _R(200, "<catalog/>"))
    assert nexrad_tools.newest_scan("KVWX", "N0B", now=now) is None


def test_a_level_ii_volume_still_being_scanned_is_looked_at_again():
    """The Level II listing names volumes, not cuts: a SAILS pass of the
    volume the radar is on never shows as a newer scan, so a Level II loop
    caught up only once a volume -- velocity every other N0B (Evan,
    2026-09-30). While that volume is young and the loop's newest frame is
    a pass old, the catch-up looks; a Level III loop, a fresh frame, or an
    old volume does not."""
    now = datetime.now(timezone.utc)
    vol = now.replace(microsecond=0) - G.timedelta(minutes=4)
    first_pass = vol + G.timedelta(seconds=20)

    def owner(code):
        o = _Owner(code=code, n=24)
        o._nexrad_panel_reload()
        o.nexrad_viewer.add_frame(first_pass.isoformat(), "/nowhere/p1.png")
        o.nexrad_viewer.finish()
        o._nexrad_proc = None
        o.listed = vol                           # no newer volume listed
        return o
    o = owner("L2VEL@0.5")
    before = len(o.spawned)
    o._nexrad_panel_refresh()
    assert len(o.spawned) == before + 1, "the SAILS pass was never looked for"
    n0b = owner("N0B")
    before = len(n0b.spawned)
    n0b._nexrad_panel_refresh()
    assert len(n0b.spawned) == before
    assert not G._l2_pass_may_be_due("L2VEL@0.5", vol,
                                     now - G.timedelta(seconds=30), now=now)
    assert not G._l2_pass_may_be_due("L2VEL@0.5", vol - G.timedelta(
        minutes=10), first_pass - G.timedelta(minutes=10), now=now)


def test_the_pane_ticks_every_two_minutes():
    """SAILS makes a 0.5 pass every ~2.5 minutes; a five-minute clock put
    two N0B passes on the loop at once and a velocity pane a volume behind.
    The stale mark (and the storms lane on it) stays at five."""
    v = G.NexradSiteViewer()
    assert v._AUTO_REFRESH_S == 120.0 and v._auto_timer.interval() == 120_000
    assert v._STALE_S == 300.0


def test_the_fps_slider_sets_the_loop_and_a_saved_speed_moves_it():
    """FPS is a slider since 2026-09-30 (Evan: the box beside Warnings had
    stopped taking a number). Its memory is the old line edit, hidden, which
    picker state saves by name: a restored speed moves the slider and the
    readout, and the slider sets a playing loop at once."""
    from PyQt6.QtWidgets import QLabel, QLineEdit, QSlider

    class Rail:
        _on_nexrad_fps_slider = W._on_nexrad_fps_slider
        _on_nexrad_fps = W._on_nexrad_fps
        _nexrad_fps_value = W._nexrad_fps_value

        def __init__(self):
            self.nexrad_viewer = G.NexradSiteViewer()
            self.radar_nexrad_fps = QLineEdit("8")
            self.radar_nexrad_fps_slider = QSlider()
            self.radar_nexrad_fps_slider.setRange(1, 30)
            self.radar_nexrad_fps_slider.setValue(8)
            self.radar_nexrad_fps_lbl = QLabel("8 fps")
            self.radar_nexrad_fps.textChanged.connect(self._on_nexrad_fps)
            self.radar_nexrad_fps_slider.valueChanged.connect(
                self._on_nexrad_fps_slider)
    r = Rail()
    v = r.nexrad_viewer
    v._playing = True
    r.radar_nexrad_fps_slider.setValue(20)
    assert r.radar_nexrad_fps.text() == "20" and v._fps == 20
    assert v._timer.interval() == 50, "the playing loop kept its old pace"
    assert r.radar_nexrad_fps_lbl.text() == "20 fps"
    r.radar_nexrad_fps.setText("3")                   # a saved speed restored
    assert r.radar_nexrad_fps_slider.value() == 3 and v._fps == 3
    assert r.radar_nexrad_fps_lbl.text() == "3 fps"
    r.radar_nexrad_fps.setText("99")                  # held to the range
    assert r.radar_nexrad_fps_slider.value() == 30 and v._fps == 30
    v._playing = False
    v._timer.stop()


def test_a_playing_loop_decodes_its_next_frames_ahead(tmp_path):
    """A 48-scan loop is deeper than the pane's decoded-frame cache, so each
    step decoded a ~2400 x 1600 PNG on the GUI thread (~25 ms a pane): the
    loop could not go faster than that. While it plays, the next frames are
    decoded on worker threads and a step only turns one into a pixmap."""
    from PyQt6.QtGui import QColor, QImage
    paths = []
    for k in range(4):
        img = QImage(64, 32, QImage.Format.Format_RGB32)
        img.fill(QColor(10 * k, 20, 30))
        p = tmp_path / f"f{k}.png"
        assert img.save(str(p))
        paths.append(str(p))
    v = G.NexradSiteViewer()
    v.begin("KAMA · test", depth=4, code="N0B")
    for k, p in enumerate(paths):
        v.add_frame(f"2026-09-30T02:0{k}:00+00:00", p)
    v.finish()
    v._show(0)
    assert not v._decode._jobs, "decoded ahead while nothing was playing"
    # Frames already decoded (each is shown as it lands) are not asked for
    # again; as the loop deepens past the cache, they are not there.
    v._pix.clear()
    v._playing = True
    v._show(0)
    ahead = G._NexradDecode.AHEAD
    assert set(k[0] for k in v._decode._jobs) == {paths[i] for i in range(1, 1 + ahead)}
    job = v._decode._jobs[(paths[1], None)]
    job.result(timeout=5)
    v._pix.clear()
    v._show(1)
    assert (paths[1], None) not in v._decode._jobs, "the decoded one unused"
    assert v._pix[paths[1]].width() == 64
    assert set(k[0] for k in v._decode._jobs) == \
        {paths[(1 + i) % 4] for i in range(1, 1 + ahead)}, "the loop wraps"
    v._playing = False
    v.hide()
    v._decode.clear()
