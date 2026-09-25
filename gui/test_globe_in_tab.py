"""The storm globe lives in the Tropical tab; the button enlarges it.

Evan: "the pop up storm globe can be the one in the main GUI, and then the
storm globe button can just enlarge it." What that costs is the picker it
replaces, which answered two questions the globe did not — which basin, and
which point — so those are tested here too.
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
# Import order is load-bearing, and test_storm_globe_gui.py's header says
# why: QtWebEngine has to be imported before a QApplication exists, so the
# platform is set, the app module is imported, and only THEN is the
# QApplication made — at module level, never from a fixture.
import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest                                                  # noqa: E402

import fb_pickmap_data as D                                    # noqa: E402
import frostbyte_gui as G                                      # noqa: E402
from PyQt6.QtWidgets import QApplication, QLabel               # noqa: E402

app = QApplication.instance() or QApplication(["frostbyte-tests"])

pytestmark = pytest.mark.skipif(
    G.fb_storm_globe is None or not G.HAVE_WEBENGINE,
    reason="the embedded globe needs QtWebEngine and fb_storm_globe")

_win = None


@pytest.fixture(scope="module")
def win():
    global _win
    if _win is None:
        _win = G.WeatherLauncherApp()
        _win._update_config = lambda **kv: None   # never write real settings
        # The launcher does this a beat after the window is up; nothing may
        # build a web view while it is still constructing (see
        # _enable_tropical_globe).
        _win._enable_tropical_globe()
        QApplication.processEvents()
    return _win


@pytest.fixture(scope="module", autouse=True)
def _close_launcher():
    """Close the window when the module is done.

    Not politeness: the hub kicks a storm-feed fetch off the moment the
    Tropical tab is shown, and a QThread still running when the interpreter
    tears down ABORTS the process — the whole file dies after passing every
    assertion. test_storm_globe_gui.py learned this first.
    """
    yield
    global _win
    if _win is not None:
        try:
            _win.close()
        except Exception:                                      # noqa: BLE001
            pass
        _win = None


def _goto(win, name):
    sub = win.specialty_subtabs
    names = [win._sub_tab_name(sub, i) for i in range(sub.count())]
    sub.setCurrentIndex(names.index(name))
    QApplication.processEvents()


# --------------------------------------------------------------------------
# where it lives
# --------------------------------------------------------------------------
def test_the_globe_is_the_tropical_tabs_map(win):
    _goto(win, "Tropical")
    globe = win._storm_globe_win
    assert globe is not None, "no globe built for the Tropical tab"
    assert globe.parentWidget() is win._specialty_rail_hosts["Tropical"]


def test_the_picker_is_parked_not_stacked(win):
    """One column, one world map. Handing the picker to the same host would
    put two of them in it, and handing it back the way a non-rail tab does
    also un-hides the strip above the tabs — which was a second world map on
    screen above the globe."""
    _goto(win, "Tropical")
    host = win._specialty_rail_hosts["Tropical"]
    assert win._specialty_panel.parentWidget() is not host
    assert win._specialty_card.isHidden()


def test_the_other_tabs_still_get_the_picker(win):
    """Only Tropical's map is the globe. Snow does not want a 18 MB page to
    pick a region box off."""
    for name in ("Climate", "Snow", "Aviation"):
        _goto(win, name)
        assert win._specialty_panel.parentWidget() is \
            win._specialty_rail_hosts[name], name


def test_the_globe_is_built_once_and_kept(win):
    _goto(win, "Tropical")
    first = win._storm_globe_win
    _goto(win, "Climate")
    _goto(win, "Tropical")
    assert win._storm_globe_win is first, "a second 18 MB page was built"
    assert first.parentWidget() is win._specialty_rail_hosts["Tropical"]


# --------------------------------------------------------------------------
# enlarging
# --------------------------------------------------------------------------
def test_the_button_enlarges_rather_than_opening_a_copy(win):
    _goto(win, "Tropical")
    globe = win._storm_globe_win
    assert not globe.popped_out
    win.on_storm_globe()
    QApplication.processEvents()
    try:
        assert globe.popped_out
        assert globe.isWindow()
        assert win._storm_globe_win is globe, "opened a second globe"
    finally:
        globe.put_back()
        QApplication.processEvents()


def test_a_stub_holds_its_place_in_the_tab(win):
    """Otherwise the Tropical tab is a rail beside a hole."""
    _goto(win, "Tropical")
    globe = win._storm_globe_win
    host = win._specialty_rail_hosts["Tropical"]
    win.on_storm_globe()
    QApplication.processEvents()
    try:
        stubs = [w for w in host.findChildren(QLabel)
                 if w.parentWidget() is host]
        assert stubs, "nothing left in the tab where the globe was"
    finally:
        globe.put_back()
        QApplication.processEvents()


def test_closing_the_window_puts_it_back(win):
    """A close means 'done with the big view', not 'throw away the page'.
    The class already had a closeEvent further down, and Python keeps the
    LAST definition — a put-back added above it never ran."""
    _goto(win, "Tropical")
    globe = win._storm_globe_win
    win.on_storm_globe()
    QApplication.processEvents()
    globe.close()
    QApplication.processEvents()
    assert not globe.popped_out
    assert globe.parentWidget() is win._specialty_rail_hosts["Tropical"]


def test_the_round_trip_survives_repetition(win):
    _goto(win, "Tropical")
    globe = win._storm_globe_win
    host = win._specialty_rail_hosts["Tropical"]
    for _ in range(3):
        globe.pop_out()
        QApplication.processEvents()
        assert globe.popped_out
        globe.put_back()
        QApplication.processEvents()
        assert globe.parentWidget() is host


# --------------------------------------------------------------------------
# what the picker used to answer
# --------------------------------------------------------------------------
def test_a_point_resolves_to_its_basin():
    for lat, lon, want in ((25, -70, "Atlantic"), (15, -120, "E. Pacific"),
                           (20, 140, "W. Pacific")):
        got = D.basin_at(lat, lon)
        assert got is not None, (lat, lon)
        assert got["payload"].get("basin") == want, (lat, lon, got["label"])


def test_the_south_pacific_works_from_either_side_of_the_dateline():
    """It runs 135E east to South America, so one lon0..lon1 box cannot hold
    it — two boxes, one payload."""
    west, east = D.basin_at(-20, 170), D.basin_at(-20, -120)
    assert west is not None and east is not None
    assert west["payload"] == east["payload"]


def test_open_water_outside_every_basin_aims_nothing():
    assert D.basin_at(60, -30) is None       # North Atlantic, above the box
    assert D.basin_at(0, 0) is None          # the Gulf of Guinea


def test_a_longitude_the_long_way_round_still_lands():
    """The page reports whatever its projection produced; 200E is 160W."""
    assert D.basin_at(20, 200) is D.basin_at(20, -160)


def test_clicking_open_water_aims_the_basin_rows(win):
    _goto(win, "Tropical")
    win.trop_outlook_basin.setCurrentText("W. Pacific")
    win.shear_basin.setCurrentText("W. Pacific")
    win.sst_basin.setCurrentText("W. Pacific")
    win._on_globe_point(25.0, -70.0)
    QApplication.processEvents()
    assert win.trop_outlook_basin.currentText() == "Atlantic"
    assert win.shear_basin.currentText() == "Atlantic"
    assert win.sst_basin.currentText() == "Atlantic"
    assert win.tcace_target.text() == "AL"


def test_the_same_click_aims_waves_and_bathymetry(win):
    """One gesture, both answers — the picker needed two."""
    _goto(win, "Tropical")
    win._on_globe_point(15.0, -120.0)
    QApplication.processEvents()
    assert win.wave_pt.text() == "15/-120"
    assert win.bathy_loc.text() == "15/-120"


def test_a_click_outside_every_basin_leaves_the_basin_rows_alone(win):
    _goto(win, "Tropical")
    win.trop_outlook_basin.setCurrentText("Atlantic")
    win._on_globe_point(60.0, -30.0)
    QApplication.processEvents()
    assert win.trop_outlook_basin.currentText() == "Atlantic"


# --------------------------------------------------------------------------
# the wire
# --------------------------------------------------------------------------
def test_an_older_cached_page_still_hands_over_a_pick(win):
    """The build is cached and a stale page opens instantly by design, so a
    globe built before FB_TAKE_POINT existed returns TWO entries. Requiring
    three would have broken the storm pick on every one of them."""
    globe = win._storm_globe_win
    seen = []
    globe.picked.connect(lambda sid, nm: seen.append(sid))
    globe._got_action([{"id": "AL052026", "name": "FIVE"}, None])
    QApplication.processEvents()
    assert seen == ["AL052026"]


def test_a_malformed_point_is_ignored(win):
    globe = win._storm_globe_win
    got = []
    globe.pointPicked.connect(lambda a, b: got.append((a, b)))
    for bad in (None, {}, {"lat": "x", "lon": 1}, {"lat": 1}, "nope"):
        globe._got_point(bad)
    QApplication.processEvents()
    assert got == []
    globe._got_point({"lat": 12.5, "lon": -80.25})
    QApplication.processEvents()
    assert got == [(12.5, -80.25)]


def test_both_startup_paths_enable_the_globe():
    """prewarm_imagery is the splash path. A broken fb_splash falls through
    to a plain show(), and the tropical auto-build already had to be started
    there separately — the globe has the same shape and the same gap: without
    this the Tropical tab would silently have no map."""
    import re
    src = open(os.path.join(_fb_sources.ROOT,
                            "frostbyte_gui.py"), encoding="utf-8").read()
    calls = re.findall(r"_enable_tropical_globe\b", src)
    # one def, one call per startup path
    assert len(calls) >= 3, f"only {len(calls)} references — a path is missing"


def test_enabling_twice_is_harmless(win):
    """Both paths may run; the splash one and the cold-start one are not
    mutually exclusive on every platform."""
    globe = win._storm_globe_win
    win._enable_tropical_globe()
    win._enable_tropical_globe()
    QApplication.processEvents()
    assert win._storm_globe_win is globe, "a second globe was built"


class _Boot:
    """A boot window that records what it was asked to wait for."""

    def __init__(self):
        self.waits = []
        self.steps = []

    def step(self, text, detail="", key=None):
        self.steps.append(text)

    def wait(self, done, timeout=0.0, text="", detail="",
             key=None, progress=None):
        # The predicate is recorded, not run: a QWebEngineView never finishes
        # loading under the offscreen platform, so waiting on it here would
        # time out and prove nothing. What is worth asserting is that the
        # splash asks at all, and with a leash.
        self.waits.append({"text": text, "key": key, "timeout": timeout,
                           "done": done})

    def finish(self, text="Ready."):
        pass


def test_the_splash_waits_for_the_storm_globe(win):
    """Evan: build the globe during the splash. The Tropical tab's map IS
    this page now, so a splash that closes before it has painted opens the
    tab on a blank rectangle with 'building the SST field' over it."""
    saved = (win.sat_map_panel, win.radar_map_panel, win.nexrad_viewer,
             win._meso)
    # The imagery and mesoanalysis warm-ups are real network work (the
    # NEXRAD pane's is a Level III render in a subprocess); this test is
    # about the globe, so they are stood down for it.
    win.sat_map_panel = win.radar_map_panel = win.nexrad_viewer = None
    win._meso = None
    boot = _Boot()
    try:
        win.prewarm_imagery(boot)
    finally:
        (win.sat_map_panel, win.radar_map_panel, win.nexrad_viewer,
         win._meso) = saved
    globe_waits = [w for w in boot.waits if "storm globe" in w["text"].lower()]
    assert globe_waits, [w["text"] for w in boot.waits]
    w = globe_waits[0]
    assert w["done"] == win._storm_globe_win.globe_ready
    assert 0 < w["timeout"] <= 15, "the leash must be short"
    assert w["key"], "an unkeyed wait is timed under its wording"


def test_the_globe_exists_before_the_splash_closes(win):
    """Warmed whatever sub-tab was restored — the point is that the page is
    loading while the boot bar is still on screen, not that Tropical happens
    to be the tab you left it on."""
    _goto(win, "Snow")
    win._globe_tab_ready = False
    win._enable_tropical_globe()
    QApplication.processEvents()
    assert win._storm_globe_win is not None
    assert win._sub_tab_name(win.specialty_subtabs) == "Snow"


def test_the_boot_line_names_what_is_opening(win):
    """A bare 'Opening the storm globe…' says nothing about whether it is a
    cached page or a first build; _meso_boot_detail sets the precedent."""
    detail = win._storm_globe_boot_detail()
    assert isinstance(detail, str) and detail
    assert "systems" in detail


# --------------------------------------------------------------------------
# the black-globe bug
# --------------------------------------------------------------------------
def test_a_view_with_no_geometry_is_not_ready(win):
    """THE BUG. Measured on xcb: a QWebEngineView that has never been laid
    out fires loadStarted and never loadFinished, and if it does land the
    canvas comes out ONE PIXEL SQUARE. loadFinished alone therefore reported
    'ready' over a map that had drawn nothing, and both tabs opened black and
    filled in seconds later."""
    globe = win._storm_globe_win
    was = (globe._ready, globe._up, globe._navigated)
    try:
        # Everything EXCEPT the geometry says the page is up and done, so
        # the width is the only thing left that can veto it.
        globe._ready = globe._up = globe._navigated = True
        real = globe._view.width()
        assert globe.globe_ready() == (real > 1)
    finally:
        globe._ready, globe._up, globe._navigated = was


def test_the_storm_globe_opens_on_the_shipped_page_when_nothing_is_built(
        win, tmp_path, monkeypatch):
    """A first launch has no storm globe either, and the Tropical tab's map IS
    that page — so without a shipped one the tab opens on a blank rectangle
    for as long as two advisory feeds and a grib take."""
    seed = tmp_path / "seed" / "globe"
    seed.mkdir(parents=True)
    (seed / "storm_globe.html").write_text("<html></html>")
    empty = tmp_path / "nothing"
    (empty / "globe").mkdir(parents=True)
    monkeypatch.setattr(G, "SEED_GLOBE_DIR", str(seed))
    monkeypatch.setattr(G, "PREVIEW_ROOT", str(empty))
    monkeypatch.setattr(G.fb_paths, "OUTPUT_DIR", str(empty))

    globe = win._storm_globe_win
    got = globe.existing()
    assert got == str(seed / "storm_globe.html")
    assert G.is_seed_globe(got)


def test_a_built_storm_globe_beats_the_shipped_one(win, tmp_path, monkeypatch):
    """Last resort means last: dpkg writes the seed's mtime, so ranking by
    time could let the shipped sample outrank a map the user actually built."""
    seed = tmp_path / "seed" / "globe"
    seed.mkdir(parents=True)
    (seed / "storm_globe.html").write_text("<html>seed</html>")
    prev = tmp_path / "prev"
    day = prev / "globe" / "20260902"
    day.mkdir(parents=True)
    real = day / "storm_globe.html"
    real.write_text("<html>built</html>")
    os.utime(real, (1, 1))                        # ancient, but real
    monkeypatch.setattr(G, "SEED_GLOBE_DIR", str(seed))
    monkeypatch.setattr(G, "PREVIEW_ROOT", str(prev))
    monkeypatch.setattr(G.fb_paths, "OUTPUT_DIR", str(prev))

    got = win._storm_globe_win.existing()
    assert got == str(real), "the shipped sample outranked a real build"
    assert not G.is_seed_globe(got)


def test_the_shipped_storm_page_says_it_is_not_live(win, tmp_path, monkeypatch):
    """Storm positions above all. A globe full of systems reads as live at a
    glance, and a seeded one shows where they were on the day the installer
    was cut."""
    seed = tmp_path / "seed" / "globe"
    seed.mkdir(parents=True)
    f = seed / "storm_globe.html"
    f.write_text("<html></html>")
    monkeypatch.setattr(G, "SEED_GLOBE_DIR", str(seed))
    globe = win._storm_globe_win
    globe.show_page(str(f))
    txt = globe._status.text()
    assert "sample" in txt.lower() and "not live" in txt.lower(), txt


def test_a_globe_that_was_never_handed_a_page_is_not_waited_on(win):
    """First launch after an install: there is no cached build, so rebuild()
    starts its subprocess and navigates NOTHING. No load is in flight and
    none is coming inside the leash, so the wait was eight seconds of dead
    splash on the one launch that can least afford it."""
    globe = win._storm_globe_win
    was = (globe._ready, globe._up, globe._navigated)
    try:
        globe._ready = globe._up = globe._navigated = False
        assert globe._view.width() > 1, "fixture precondition: laid out"
        assert globe.globe_ready(), "the boot waited on a page nobody asked for"
    finally:
        globe._ready, globe._up, globe._navigated = was


def test_a_load_that_failed_still_ends_the_wait(win):
    """A page that failed is not going to get better for being sat on, and a
    splash screen is not the place to find out it broke. The same reading
    MesoPanel._globe_load_done takes."""
    globe = win._storm_globe_win
    was = (globe._ready, globe._up, globe._navigated)
    try:
        globe._navigated = True
        globe._up = globe._ready = False
        assert not globe.globe_ready(), "a load in flight is still a wait"
        globe._load_done(False)                    # Chromium: it did not load
        assert not globe._ready, "a failed load must not arm the swap road"
        assert globe.globe_ready(), "the boot sat on a page that had failed"
    finally:
        globe._ready, globe._up, globe._navigated = was


def test_the_page_is_not_handed_over_before_the_widget_is_laid_out(win):
    """Ordering, not decoration: building and loading in one step started
    the page at 100x30 and it never landed at all. `start=False` makes it,
    hosting and layout give it a size, and only then does it get the page."""
    calls = []
    # The DESCRIPTOR, not what the attribute lookup unwraps to. Reading it
    # as `G.WeatherLauncherApp._start_globe_page` hands back the plain
    # function -- that is what the staticmethod protocol is for -- and
    # putting THAT back in the finally below silently turns the staticmethod
    # into an instance method for the rest of the pytest session. Every later
    # `self._start_globe_page(win)` then passes two arguments to a one-
    # argument function, which is a TypeError in a file this one never
    # touches (test_storm_globe_gui) and only when the two run together.
    real = G.WeatherLauncherApp.__dict__["_start_globe_page"]
    G.WeatherLauncherApp._start_globe_page = staticmethod(
        lambda w: calls.append(w))
    saved = win._storm_globe_win
    try:
        win._storm_globe_win = None
        made = win._tropical_globe(start=False)
        assert made is not None
        assert calls == [], "the page was handed over before any layout"
        win._tropical_globe(start=True)   # already made; must not re-load
        assert calls == []
    finally:
        G.WeatherLauncherApp._start_globe_page = real
        win._storm_globe_win = saved


def test_the_layout_pass_puts_every_tab_back(win):
    """It makes the web tabs current for a moment to give their pages a
    size. Whatever the session restored has to be what the splash opens on."""
    tabs = win.tabs
    for i in range(tabs.count()):
        if win._tab_name(i) == "State Maps":
            tabs.setCurrentIndex(i)
            break
    _goto(win, "Snow")
    before_main = win._tab_name(tabs.currentIndex())
    before_sub = win._sub_tab_name(win.specialty_subtabs)
    win._layout_web_tabs()
    QApplication.processEvents()
    assert win._tab_name(tabs.currentIndex()) == before_main
    assert win._sub_tab_name(win.specialty_subtabs) == before_sub


def test_the_layout_pass_survives_a_missing_tab_strip(win):
    """It runs at boot, where half the app may not exist yet."""
    saved = win.tabs
    try:
        win.tabs = None
        win._layout_web_tabs()          # must not raise
    finally:
        win.tabs = saved


# --------------------------------------------------------------------------
# keeping the environment layers warm
# --------------------------------------------------------------------------
def test_the_gfs_cache_is_not_in_tmp():
    """It was tempfile.gettempdir(): a 15 MB npz per six-hourly cycle on the
    small root SSD (82% full here) while the install lives on the M.2 — and
    /tmp is cleared on reboot, so the first look at the tropical globe after
    every restart paid the whole NOMADS fetch again and the ENVIRONMENT
    selections took a minute to appear."""
    import fb_paths
    import fb_storm_globe as SG
    import tempfile
    d = SG._gfs_cache_dir()
    assert d == os.path.join(fb_paths.CACHE_DIR, "storm_globe"), d
    # Not `not d.startswith("/tmp")`: conftest points the whole suite's cache
    # at a throwaway directory, which IS under the temp dir, so that line
    # failed on every Linux box and in CI. The regression was the cache being
    # the temp dir itself (still the fallback when CACHE_DIR cannot be made).
    assert os.path.realpath(d) != os.path.realpath(tempfile.gettempdir())


def test_the_gfs_cache_dir_survives_a_broken_cache_root(monkeypatch):
    """It runs inside the build subprocess; a cache root it cannot make is
    not a reason to fail the globe."""
    import fb_storm_globe as SG
    monkeypatch.setattr(SG.os, "makedirs",
                        lambda *a, **k: (_ for _ in ()).throw(OSError("no")))
    d = SG._gfs_cache_dir()
    assert isinstance(d, str) and d


def test_the_globe_refreshes_itself(win):
    """A stale page is a stale map now that the globe IS the tab's map, and
    the rebuild is also what keeps the environment subset warm."""
    calls = []
    globe = win._storm_globe_win
    real = globe.rebuild
    globe.rebuild = lambda *a, **k: calls.append(1)
    was = win.trop_auto.isChecked()
    try:
        win.trop_auto.setChecked(True)
        win._storm_globe_auto_tick()
        assert calls, "the globe was never asked to refresh"
    finally:
        globe.rebuild = real
        win.trop_auto.setChecked(was)


def test_auto_off_means_no_background_globe_work(win):
    """Someone who turned the Tropical tab's Auto off is asking for no
    background work on this tab, and this is background work on this tab."""
    calls = []
    globe = win._storm_globe_win
    real = globe.rebuild
    globe.rebuild = lambda *a, **k: calls.append(1)
    was = win.trop_auto.isChecked()
    try:
        win.trop_auto.setChecked(False)
        win._storm_globe_auto_tick()
        assert calls == []
    finally:
        globe.rebuild = real
        win.trop_auto.setChecked(was)
