"""
test_storm_globe_gui — the launcher's half of the worldwide storm globe.

Separate from test_storm_globe.py because of an ordering trap, not because of
taste: QtWebEngine has to be imported BEFORE a QApplication exists, and
test_storm_globe builds its pages through matplotlib and node long before any
Qt is wanted. Importing frostbyte_gui from a fixture there aborted the
interpreter outright (not a failure -- a SIGABRT that takes the session with
it). Every GUI test file in this repo is shaped this way for the same reason:
set the platform, import the app, then make the QApplication.

What is pinned here is the WIRING, not the map: that the globe is a second
button rather than a replacement for the dropdown, that whatever picks a
storm ends up in the same rows, that opening it twice is one window, and that
the launcher and the builder still agree on the two words the staged build
reports itself with.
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

import pytest                                                   # noqa: E402

import frostbyte_gui                                            # noqa: E402
from PyQt6.QtWidgets import QApplication                        # noqa: E402

app = QApplication.instance() or QApplication(["frostbyte-tests"])

_win = None


def _launcher():
    """The main window, built once and shared -- it costs seconds."""
    global _win
    if _win is None:
        _win = frostbyte_gui.WeatherLauncherApp()
        _win._update_config = lambda **kv: None   # never write real settings
    return _win


@pytest.fixture(scope="module")
def launcher():
    return _launcher()


@pytest.fixture(scope="module", autouse=True)
def _close_launcher():
    """Close the window when the module is done.

    Not politeness: the hub kicks a storm-feed fetch off by itself the
    moment the tropical tab is shown, and a QThread still running when the
    interpreter tears down ABORTS the process. Without this the suite
    passed every assertion and then died on the way out, which in CI reads
    as a failing test file.
    """
    yield
    global _win
    if _win is not None:
        try:
            _win.close()
        except Exception:                                     # noqa: BLE001
            pass
        _win = None


# ---------------------------------------------------------------------------
def test_the_storm_globe_has_its_own_button(launcher):
    """A SEPARATE button, not a replacement: the dropdown answers 'what is
    alive' in one click and the map answers 'which of them matters to me'.
    Neither is the authority and using one must never rule out the other."""
    assert hasattr(launcher, "storm_pick_btn"), "the dropdown picker vanished"
    assert hasattr(launcher, "storm_globe_btn")
    assert launcher.storm_globe_btn is not launcher.storm_pick_btn


def _label(win, btn):
    """The label a deck-bar button is CARRYING.

    Docked in a slot too narrow to spell them out (the Mesoanalysis
    launcher's other half is ~1000px against the ~1090px the words want),
    the bar wears glyphs instead — so text() is the rendering and this is
    the meaning, which is what these tests are about."""
    return getattr(win, "_bar_full", {}).get(btn, btn.text())


def test_both_pickers_aim_the_same_rows(launcher):
    """Whatever picks a storm, every per-storm row ends up on it -- the map
    goes through _apply_active_storm exactly as the menu does."""
    launcher._apply_active_storm("AL052026", "TESTA")
    assert launcher.trop_storm_id.text() == "AL052026"
    assert launcher.meso_storm.text() == "AL052026"
    assert launcher.tcdiag_storm.text() == "AL052026"
    assert launcher.tcdisc_storm.text() == "AL052026"
    assert launcher.recon_storm.text() == "AL052026"
    assert launcher.recon_basin.currentText() == "Atlantic"


def test_an_invest_does_not_reach_the_discussion_row(launcher):
    """TC Discussion covers named systems but not invests -- there is no
    official forecast to reason about yet. The map can pick one anyway; the
    row it must not fill is the same row the menu leaves alone."""
    launcher.tcdisc_storm.setText("")
    launcher._apply_active_storm("AL972026", "INVEST")
    assert launcher.trop_storm_id.text() == "AL972026"
    assert launcher.tcdisc_storm.text() == ""


def test_the_window_is_wired_to_the_rows(launcher, monkeypatch):
    """The map's `picked` signal has to land on _apply_active_storm. Built
    without opening it: on_storm_globe is what does the connecting."""
    if not frostbyte_gui.HAVE_WEBENGINE:
        pytest.skip("no QtWebEngine in this environment")
    shown = []
    monkeypatch.setattr(frostbyte_gui.StormGlobeWindow, "show",
                        lambda self: shown.append("show"))
    monkeypatch.setattr(frostbyte_gui.StormGlobeWindow, "raise_",
                        lambda self: None)
    monkeypatch.setattr(frostbyte_gui.StormGlobeWindow, "activateWindow",
                        lambda self: None)
    monkeypatch.setattr(frostbyte_gui.StormGlobeWindow, "rebuild",
                        lambda self, force=False: None)
    launcher._storm_globe_win = None
    launcher.on_storm_globe()
    win = launcher._storm_globe_win
    assert win is not None and shown == ["show"]
    launcher.trop_storm_id.setText("")
    win.picked.emit("WP122026", "TESTB")
    assert launcher.trop_storm_id.text() == "WP122026"


def test_opening_it_twice_reuses_the_one_window(launcher, monkeypatch):
    """A second copy is a second web process holding a second copy of the
    same page, and the point of the window is that you leave it open."""
    if not frostbyte_gui.HAVE_WEBENGINE:
        pytest.skip("no QtWebEngine in this environment")
    for name in ("show", "raise_", "activateWindow"):
        monkeypatch.setattr(frostbyte_gui.StormGlobeWindow, name,
                            lambda self: None)
    monkeypatch.setattr(frostbyte_gui.StormGlobeWindow, "rebuild",
                        lambda self, force=False: None)
    launcher._storm_globe_win = None
    launcher.on_storm_globe()
    first = launcher._storm_globe_win
    launcher.on_storm_globe()
    assert launcher._storm_globe_win is first


def test_the_builder_reports_both_stages(launcher, monkeypatch, tmp_path):
    """The build is staged so the systems are up in seconds while the fields
    download. The window reads GLOBE_READY / GLOBE_FULL off the builder's
    stdout -- a rename on either side silently costs the first stage."""
    if not frostbyte_gui.HAVE_WEBENGINE:
        pytest.skip("no QtWebEngine in this environment")
    win = frostbyte_gui.StormGlobeWindow.__new__(
        frostbyte_gui.StormGlobeWindow)
    seen = []
    win._proc = object()
    win._buf = ""
    win.show_page = lambda p: seen.append(("page", p))
    win._set_status = lambda t: seen.append(("status", t))

    class _Proc:
        def __init__(self, text):
            self._t = text.encode()

        def readAllStandardOutput(self):
            return self._t
    page = str(tmp_path / "storm_globe.html")
    win._has_env = False                 # a first open, nothing up yet
    win._proc = _Proc("storm globe: asking who is alive\n"
                      f"GLOBE_READY {page}\n"
                      "storm globe: building the SST field\n"
                      f"GLOBE_FULL {page}\n")
    frostbyte_gui.StormGlobeWindow._on_output(win)
    pages = [p for k, p in seen if k == "page"]
    stats = [t for k, t in seen if k == "status"]
    assert pages == [page, page], "a stage was not shown"
    assert "asking who is alive" in stats
    assert any("up to date" == t for t in stats), stats


def test_a_refresh_does_not_take_the_overlay_off_the_map(tmp_path):
    """THE BUG, from the launcher's side. The build ships twice and stage
    one carries no environment fields at all. Swapping it into a map that
    already had them took the ocean off for the minute the fields needed to
    download and put it back after -- which is what "the overlay resets"
    looked like from the outside. A map that is already complete waits for
    the complete one; a first open still shows stage one immediately."""
    if not frostbyte_gui.HAVE_WEBENGINE:
        pytest.skip("no QtWebEngine in this environment")
    page = str(tmp_path / "storm_globe.html")
    open(page, "w").close()
    win = frostbyte_gui.StormGlobeWindow.__new__(
        frostbyte_gui.StormGlobeWindow)
    seen = []
    win._buf = ""
    win.show_page = lambda p: seen.append(p)
    win._set_status = lambda t: None

    class _Proc:
        def __init__(self, t):
            self._t = t.encode()

        def readAllStandardOutput(self):
            return self._t
    # a REFRESH: the map on screen already has its fields
    win._has_env = True
    win._proc = _Proc(f"GLOBE_READY {page}\n")
    frostbyte_gui.StormGlobeWindow._on_output(win)
    assert seen == [], "the refresh dropped back to the field-less stage"
    win._proc = _Proc(f"GLOBE_FULL {page}\n")
    frostbyte_gui.StormGlobeWindow._on_output(win)
    assert seen == [page], "the finished rebuild never landed"


def test_the_first_open_still_shows_the_fast_stage(tmp_path):
    """The other half: with nothing on screen, stage one must go up at once
    -- that is the whole point of building in two passes."""
    if not frostbyte_gui.HAVE_WEBENGINE:
        pytest.skip("no QtWebEngine in this environment")
    page = str(tmp_path / "storm_globe.html")
    open(page, "w").close()
    win = frostbyte_gui.StormGlobeWindow.__new__(
        frostbyte_gui.StormGlobeWindow)
    seen = []
    win._buf = ""
    win.show_page = lambda p: seen.append(p)
    win._set_status = lambda t: None

    class _Proc:
        def __init__(self, t):
            self._t = t.encode()

        def readAllStandardOutput(self):
            return self._t
    win._has_env = False
    win._proc = _Proc(f"GLOBE_READY {page}\n")
    frostbyte_gui.StormGlobeWindow._on_output(win)
    assert seen == [page], "the fast first stage was withheld"


def test_a_page_is_classified_by_what_is_in_it(tmp_path):
    """Read off the file, not inferred from which line announced it, so a
    page reopened from disk is classified the same way a fresh one is."""
    if not frostbyte_gui.HAVE_WEBENGINE:
        pytest.skip("no QtWebEngine in this environment")
    bare = tmp_path / "bare.html"
    bare.write_text('{"tiles": [], "storms": []}')
    full = tmp_path / "full.html"
    full.write_text('{"tiles": [{"layer": "sst", "name": "Ocean"}]}')
    cls = frostbyte_gui.StormGlobeWindow._page_has_env
    assert cls(str(full)) is True
    assert cls(str(bare)) is False
    assert cls(str(tmp_path / "gone.html")) is False


def test_the_storm_page_never_becomes_the_mesoanalysis_pane_s_globe(tmp_path,
                                                                    monkeypatch):
    """The storm globe files into the SAME dated globe/ folder every other
    globe build uses -- which is right (it is a globe, and the 3-day preview
    sweep should reach it) and one rename away from a real bug: the
    Mesoanalysis pane lands on "the newest globe on disk" during boot, and a
    storm map answering that ask would open the wrong tab's main view on a
    map of hurricanes.

    What keeps them apart is the STEM, so that is what this pins.
    """
    prev = tmp_path / "preview"
    out = tmp_path / "out"
    (prev / "globe" / "20260830").mkdir(parents=True)
    (out / "globe" / "20260830").mkdir(parents=True)
    field = prev / "globe" / "20260830" / "global_300mb.html"
    field.write_text("field")
    storm = prev / "globe" / "20260830" / "storm_globe.html"
    storm.write_text("storms")
    os.utime(storm, (2 ** 31, 2 ** 31))       # far newer than the field page

    monkeypatch.setattr(frostbyte_gui, "PREVIEW_ROOT", str(prev))
    monkeypatch.setattr(frostbyte_gui.fb_paths, "OUTPUT_DIR", str(out))
    win = _launcher()
    got = frostbyte_gui.WeatherLauncherApp._mapwin_globe_newest(win)
    assert got == str(field), (
        "the Mesoanalysis pane picked up the storm globe: %r" % (got,))


def test_the_window_finds_its_own_page_and_only_its_own(tmp_path, monkeypatch):
    """The other direction: the storm window reopens on the newest storm
    page and must not mistake a field build for one."""
    if not frostbyte_gui.HAVE_WEBENGINE:
        pytest.skip("no QtWebEngine in this environment")
    prev = tmp_path / "preview"
    out = tmp_path / "out"
    (prev / "globe" / "20260830").mkdir(parents=True)
    (out / "globe" / "20260830").mkdir(parents=True)
    (prev / "globe" / "20260830" / "global_300mb.html").write_text("field")
    storm = prev / "globe" / "20260830" / "storm_globe.html"
    storm.write_text("storms")
    monkeypatch.setattr(frostbyte_gui, "PREVIEW_ROOT", str(prev))
    monkeypatch.setattr(frostbyte_gui.fb_paths, "OUTPUT_DIR", str(out))
    win = frostbyte_gui.StormGlobeWindow.__new__(
        frostbyte_gui.StormGlobeWindow)
    assert frostbyte_gui.StormGlobeWindow.existing(win) == str(storm)


def test_a_right_click_request_opens_the_text_window(launcher, monkeypatch):
    """The poll collects a right-click's request and the window fills with
    whatever the agency published. Stubbed at the fetch, because what is
    being checked is the plumbing between the map and the window -- not
    whether NHC's server was up when the suite ran."""
    if not frostbyte_gui.HAVE_WEBENGINE:
        pytest.skip("no QtWebEngine in this environment")
    import fb_storm_globe
    # A REAL window: the text window is parented to it, and a half-built
    # QDialog cannot be anyone's parent.
    win = frostbyte_gui.StormGlobeWindow(launcher)
    win._set_status = lambda t: None
    monkeypatch.setattr(
        fb_storm_globe, "official_text",
        lambda storm, timeout=20: [
            {"title": "Forecast Discussion", "body": "X" * 300,
             "source": "NHC / NWS", "age_h": 2.0},
            {"title": "Public Advisory", "body": "Y" * 300,
             "source": "NHC / NWS", "age_h": 2.0}])
    # _run_ai is threaded; without it the window fetches inline, which is
    # what a test can assert on.
    monkeypatch.setattr(launcher, "_run_ai", None, raising=False)
    win._got_text_request({"id": "AL052026", "name": "TESTA",
                           "agency": "NHC", "basin": "AL", "invest": False,
                           "adv_url": "a", "disc_url": "d"})
    tw = win._textwin
    assert tw is not None, "no text window was opened"
    assert tw._tabs.count() == 2
    assert "Forecast Discussion" in tw._tabs.tabText(0)
    assert "2 h" in tw._tabs.tabText(0), "the product age is not shown"
    assert "TESTA" in tw._head.text()
    assert "verbatim" in tw._sub.text(), (
        "the window has to say the text is the agency's own, unedited")
    tw.close()
    win.close()


def test_the_poll_carries_both_actions_in_one_round_trip(launcher):
    """A left-click's pick and a right-click's request come back together;
    two timers racing for the same page would be one round trip too many."""
    if not frostbyte_gui.HAVE_WEBENGINE:
        pytest.skip("no QtWebEngine in this environment")
    win = frostbyte_gui.StormGlobeWindow.__new__(
        frostbyte_gui.StormGlobeWindow)
    seen = {}
    win._got_pick = lambda g: seen.setdefault("pick", g)
    win._got_text_request = lambda g: seen.setdefault("text", g)
    frostbyte_gui.StormGlobeWindow._got_action(
        win, [{"id": "AL052026"}, {"id": "WP202026"}])
    assert seen["pick"]["id"] == "AL052026"
    assert seen["text"]["id"] == "WP202026"
    # and a malformed answer is ignored rather than raising into the timer
    seen.clear()
    frostbyte_gui.StormGlobeWindow._got_action(win, None)
    frostbyte_gui.StormGlobeWindow._got_action(win, [1])
    assert seen == {}


def test_a_system_with_nothing_published_says_so(launcher, monkeypatch):
    """Between advisories, or on a system the agency has stopped writing on,
    the window has to explain the emptiness rather than open blank."""
    if not frostbyte_gui.HAVE_WEBENGINE:
        pytest.skip("no QtWebEngine in this environment")
    import fb_storm_globe
    win = frostbyte_gui.StormGlobeWindow(launcher)
    win._set_status = lambda t: None
    monkeypatch.setattr(fb_storm_globe, "official_text",
                        lambda storm, timeout=20: [])
    monkeypatch.setattr(launcher, "_run_ai", None, raising=False)
    win._got_text_request({"id": "AL972026", "name": "INVEST",
                           "agency": "NHC", "basin": "AL", "invest": True})
    tw = win._textwin
    assert tw._tabs.count() == 0
    assert "outlook" in tw._sub.text().lower(), tw._sub.text()
    tw.close()
    win.close()


def test_a_second_right_click_while_one_is_in_flight_is_not_lost(launcher,
                                                                monkeypatch):
    """The page hands a request over exactly once, by design. So a second
    right-click arriving while the first fetch is still running used to
    vanish: the map said "asking JTWC..." and nothing ever came. The latest
    ask is held and run when the first lands."""
    if not frostbyte_gui.HAVE_WEBENGINE:
        pytest.skip("no QtWebEngine in this environment")
    import fb_storm_globe
    win = frostbyte_gui.StormGlobeWindow(launcher)
    win._set_status = lambda t: None
    monkeypatch.setattr(launcher, "_run_ai", None, raising=False)
    asked = []

    def _fetch(storm, timeout=20):
        asked.append(storm["id"])
        if len(asked) == 1:
            # the second right-click lands mid-flight
            win._got_text_request({"id": "WP202026", "name": "TESTB",
                                   "agency": "JTWC", "basin": "WP",
                                   "invest": False})
        return [{"title": "Warning", "body": "Z" * 300,
                 "source": "JTWC", "age_h": 1.0}]
    monkeypatch.setattr(fb_storm_globe, "official_text", _fetch)
    win._got_text_request({"id": "AL052026", "name": "TESTA", "agency": "NHC",
                           "basin": "AL", "invest": False,
                           "adv_url": "a", "disc_url": "d"})
    assert asked == ["AL052026", "WP202026"], asked
    assert "TESTB" in win._textwin._head.text(), "the window kept the first"
    win._textwin.close()
    win.close()


# ---------------------------------------------------------------------------
# The Specialty hub: the same storms, on the tab's own map
# ---------------------------------------------------------------------------
_FEED = [
    {"id": "AL052026", "name": "TESTA", "agency": "NHC", "basin": "AL",
     "feed": "NHC", "cls": "HU", "lat": 20.0, "lon": -60.0, "vmax": 140.0,
     "mslp": 920.0, "mdir": "WNW", "mkt": 12.0, "adv": "3", "invest": False,
     "adv_url": "", "disc_url": ""},
    {"id": "WP202026", "name": "TESTB", "agency": "JTWC", "basin": "WP",
     "feed": "NRL", "cls": "TS", "lat": 15.0, "lon": 140.0, "vmax": 45.0,
     "mslp": None, "mdir": None, "mkt": None, "adv": "", "invest": False,
     "adv_url": "", "disc_url": ""},
    {"id": "AL972026", "name": "INVEST", "agency": "NHC", "basin": "AL",
     "feed": "NRL", "cls": "", "lat": 12.0, "lon": -40.0, "vmax": 25.0,
     "mslp": None, "mdir": None, "mkt": None, "adv": "", "invest": True,
     "adv_url": "", "disc_url": ""},
]


def _hub(launcher, monkeypatch, feed=None):
    """The tropical hub with a stubbed storm feed, already refreshed."""
    import time
    import fb_storm_globe
    monkeypatch.setattr(fb_storm_globe, "active_systems",
                        lambda timeout=25: list(_FEED if feed is None else feed))
    launcher._specialty_storms = list(_FEED if feed is None else feed)
    launcher._specialty_storms_at = time.time()
    launcher._specialty_goto("Tropical")
    launcher._apply_specialty_mode()
    return launcher._specialty_panel.map._features


def test_the_hub_carries_the_live_systems(launcher, monkeypatch):
    """The hub was a static picture: you clicked "ATL basin" without knowing
    whether anything was in it. The same feed the globe flies now dots every
    live system on it, at the SUITE's own Saffir-Simpson fill, so a dot here
    is the colour the globe and the drawn map give the same storm."""
    feats = _hub(launcher, monkeypatch)
    dots = {f.label: f for f in feats if f.kind == "dot"}
    assert set(dots) >= {"TESTA", "TESTB"}, sorted(dots)
    import fb_track_web
    want, _cat = fb_track_web.category(140.0)          # Cat 5 -> black
    h = want.lstrip("#")
    assert dots["TESTA"].color == (int(h[0:2], 16), int(h[2:4], 16),
                                   int(h[4:6], 16))
    # an invest has no name worth showing, so it wears its id
    assert "AL972026" in dots


def test_clicking_a_storm_on_the_hub_aims_the_same_rows(launcher, monkeypatch):
    """Three ways in now -- the dropdown, the globe and the hub -- and all
    three go through _apply_active_storm, so the rows cannot disagree about
    which storm you picked."""
    feats = _hub(launcher, monkeypatch)
    dot = next(f for f in feats if f.kind == "dot" and f.label == "TESTA")
    launcher.trop_storm_id.setText("")
    launcher._on_specialty_picked(dot)
    assert launcher.trop_storm_id.text() == "AL052026"
    assert launcher.meso_storm.text() == "AL052026"
    assert "TESTA" in launcher.storm_pick_status.text()


def test_a_jtwc_region_aims_only_what_it_can(launcher, monkeypatch):
    """JTWC's own regions are boxed because the ACE row takes WP / IO / SH.
    The Outlook, Shear and SST products do NOT cover them, so those boxes
    must not touch those combos -- and must not flash their rows either,
    which would say four products had been aimed at a basin they cannot
    draw."""
    feats = _hub(launcher, monkeypatch)
    flashed = []
    monkeypatch.setattr(launcher, "_flash_row", flashed.append)
    launcher.trop_outlook_basin.setCurrentText("Atlantic")
    box = next(f for f in feats if f.kind == "box" and f.label == "N INDIAN")
    launcher._on_specialty_picked(box)
    assert launcher.tcace_target.text() == "IO"
    assert launcher.tcace_product.currentText() == "Season ACE (Basin)"
    assert launcher.trop_outlook_basin.currentText() == "Atlantic", (
        "a JTWC-region box moved a product that does not cover it")
    assert not [w for w in flashed if w in launcher._specialty_basin_rows], (
        "the environment rows flashed for a box that never aimed them")
    assert launcher._specialty_ace_row in flashed


def test_the_environment_basins_still_aim_their_four_rows(launcher,
                                                          monkeypatch):
    """The three that DO have products keep working exactly as before, and
    now set the ACE basin as well."""
    feats = _hub(launcher, monkeypatch)
    flashed = []
    monkeypatch.setattr(launcher, "_flash_row", flashed.append)
    box = next(f for f in feats if f.kind == "box" and f.label == "ATL basin")
    launcher._on_specialty_picked(box)
    for combo in (launcher.trop_outlook_basin, launcher.shear_basin,
                  launcher.sst_basin):
        assert combo.currentText() == "Atlantic", combo
    assert launcher.tcace_target.text() == "AL"
    assert all(w in flashed for w in launcher._specialty_basin_rows)


def test_every_hub_box_aims_something_real(launcher, monkeypatch):
    """A box that aims at nothing is a click that silently does nothing.
    Every tropical box has to carry an environment basin the combos offer,
    or an ACE basin tc_ace accepts, or both."""
    feats = _hub(launcher, monkeypatch)
    offered = {launcher.trop_outlook_basin.itemText(i)
               for i in range(launcher.trop_outlook_basin.count())}
    ace_ok = {"AL", "EP", "CP", "WP", "IO", "SH"}
    for f in feats:
        if f.kind != "box":
            continue
        d = f.payload
        basin, ace = d.get("basin"), d.get("ace")
        assert basin or ace, f"{f.label} aims at nothing"
        if basin:
            assert basin in offered, f"{f.label} aims {basin!r}, not offered"
        if ace:
            assert ace in ace_ok, f"{f.label} aims ACE at {ace!r}"


def test_every_hub_feature_has_its_own_key(launcher, monkeypatch):
    """The key is what the armed ring is drawn on and what the launcher
    remembers per mode, so two features sharing one would fight over it.
    The South Pacific needs two boxes because it crosses the antimeridian
    and a single lon0..lon1 box cannot hold it -- they get explicit keys
    rather than a label padded with a space to break the tie."""
    feats = _hub(launcher, monkeypatch)
    keys = [f.key for f in feats]
    assert len(keys) == len(set(keys)), (
        "two hub features share a key: %r"
        % ([k for k in keys if keys.count(k) > 1],))
    # and no label carries whitespace padding to force uniqueness
    for f in feats:
        assert f.label == f.label.strip(), repr(f.label)


def test_the_hub_does_not_re_ask_the_feeds_on_every_repaint(launcher,
                                                            monkeypatch):
    """The hub is rebuilt on every sub-tab change and every mode re-apply.
    Two feeds fetched on the GUI thread at each of those would stall the tab
    and hammer NHC besides."""
    import time
    import fb_storm_globe
    calls = []
    monkeypatch.setattr(fb_storm_globe, "active_systems",
                        lambda timeout=25: calls.append(1) or list(_FEED))
    launcher._specialty_storms = list(_FEED)
    launcher._specialty_storms_at = time.time()
    launcher._specialty_storms_busy = False
    for _ in range(5):
        launcher._apply_specialty_mode()
    assert calls == [], "a fresh cache was refetched"
    # and once it goes stale, exactly one pass starts
    launcher._specialty_storms_at = 0.0
    launcher._specialty_storm_dots("Tropical")
    launcher._specialty_storm_dots("Tropical")
    assert launcher._specialty_storms_busy, "no refresh started when stale"


def test_a_running_worker_is_not_destroyed_with_the_window(launcher):
    """A QThread destroyed while it is still running ABORTS the process, and
    these are parented to the window. That was survivable while every one
    was started by a deliberate click; the hub now kicks a storm-feed fetch
    off by itself when the tropical tab is shown, so a close a second later
    lands squarely on a running thread."""
    import inspect
    src = inspect.getsource(frostbyte_gui.WeatherLauncherApp.closeEvent)
    assert "_ai_workers" in src, (
        "closeEvent drains jobs and subprocesses but not worker threads")
    assert "setParent(None)" in src and "_ORPHANED_WORKERS" in src, (
        "a worker still running at close must be reparented out of the "
        "window, not merely waited on")


_EXIT_WITH_A_RUNNING_WORKER = r"""
import os, sys, time
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
import frostbyte_gui as G
from PyQt6.QtCore import QCoreApplication, pyqtSignal
from PyQt6.QtWidgets import QApplication, QWidget

app = QApplication.instance() or QApplication(["frostbyte-tests"])


class Host(QWidget):
    # The launcher's own runner on a bare window: its worker set, and the
    # signal it bounces results back to the GUI thread through.
    sig_invoke = pyqtSignal(object)
    _run_ai = G.WeatherLauncherApp._run_ai

    def __init__(self):
        super().__init__()
        self._ai_workers = set()
        self.sig_invoke.connect(lambda fn: fn())


host = Host()
got = []
quick = host._run_ai(lambda: 42, got.append)
deadline = time.monotonic() + 20
while not got and time.monotonic() < deadline:
    QCoreApplication.processEvents()
    time.sleep(0.01)
print("DELIVERED", got, flush=True)

slow = host._run_ai(lambda: time.sleep(30), got.append)
while not slow.isRunning():
    time.sleep(0.01)
print("RUNNING", flush=True)
# Out through SystemExit with the window never closed -- what cancelling the
# boot box does from inside prewarm_imagery.
sys.exit(0)
"""


def test_exiting_with_a_worker_running_and_the_window_never_closed_is_clean(
        tmp_path):
    """closeEvent is not the only way out. Cancelling the boot box exits from
    inside prewarm_imagery through SystemExit, after __init__ has already
    started the hub's storm-feed fetch and before the window was ever
    closed; so does a test module that builds the launcher and simply ends
    (test_skewt_web died this way). A worker parented to the window was
    destroyed with it, still running: "QThread: Destroyed while thread ''
    is still running", SIGABRT, a core file. Run in a child interpreter,
    because the failure is the process aborting."""
    import subprocess
    import sys
    script = tmp_path / "exit_with_worker.py"
    script.write_text(_EXIT_WITH_A_RUNNING_WORKER, encoding="utf-8")
    env = dict(os.environ)
    here = _fb_sources.ROOT
    env["PYTHONPATH"] = here + os.pathsep + env.get("PYTHONPATH", "")
    res = subprocess.run([sys.executable, str(script)], cwd=here, env=env,
                         capture_output=True, text=True, timeout=300)
    out = res.stdout + res.stderr
    assert "DELIVERED [42]" in res.stdout, (
        "the runner no longer hands a result back: %s" % out[-2000:])
    assert "RUNNING" in res.stdout, out[-2000:]
    assert "Destroyed while thread" not in out, out[-2000:]
    assert res.returncode == 0, (
        "exit with a worker still running aborted (rc %d): %s"
        % (res.returncode, out[-2000:]))


# ---------------------------------------------------------------------------
# Products already on disk: don't make the user wait for what exists
# ---------------------------------------------------------------------------
def _make(root, rel):
    import os
    path = os.path.join(root, rel)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    open(path, "wb").close()
    return path


def test_the_id_is_found_wherever_the_product_puts_it(launcher):
    """Three naming shapes in the tree, and all three are real products:
    most lead with the ATCF id, the TC diagnostics put it LAST
    (tc_shear_<id>), and the marine key messages put it in the MIDDLE
    (marine_<id>_<stamp>). A front-anchored match found only the first and
    quietly hid the other two."""
    k = frostbyte_gui.WeatherLauncherApp._storm_product_kind
    assert k("WP122026_typhoon_dolphin_gefs_tracks_20260809_083150",
             "WP122026") == "GEFS tracks"
    assert k("marine_WP122026_20260809_082734", "WP122026") == \
        "Marine key messages"
    assert k("tc_shear_WP122026", "WP122026") == "Shear trend"
    assert k("tc_shearfcst_WP122026", "WP122026") == "Shear forecast"
    assert k("tc_consensus_mslp_WP122026", "WP122026") == \
        "Intensity consensus · MSLP"
    # the storm's own NAME sits between the id and the kind and changes as
    # it intensifies, so only the tail may be matched
    assert k("AL942026_tropical_depression_invest_fbyt_ensemble_tracks_"
             "20260813_192539", "AL942026") == "FrostByte ensemble"
    assert k("WP122026_typhoon_dolphin_fbyt_ensemble_tracks_20260809_083200",
             "WP122026") == "FrostByte ensemble"


def test_a_product_the_table_has_not_met_is_still_offered(launcher):
    """A file the launcher cannot name is still a product the user made.
    Silently dropping it would be worse than an ugly label."""
    k = frostbyte_gui.WeatherLauncherApp._storm_product_kind
    got = k("WP122026_discussion_HANDWRITTEN_20260805", "WP122026")
    assert got and "Handwritten" in got, got


def test_only_the_newest_of_each_kind_is_offered(launcher, monkeypatch,
                                                 tmp_path):
    """The watch scripts rewrite these all day. Twenty GEFS runs is one
    product, and the one you want is today's."""
    import os
    import time
    root = tmp_path / "out"
    old = _make(str(root), "tropical_wpac/20260808/"
                "WP122026_typhoon_dolphin_gefs_tracks_20260808_010101.png")
    new = _make(str(root), "tropical_wpac/20260809/"
                "WP122026_typhoon_dolphin_gefs_tracks_20260809_083150.png")
    os.utime(old, (1, 1))
    os.utime(new, (time.time(), time.time()))
    monkeypatch.setattr(frostbyte_gui.fb_paths, "OUTPUT_DIR", str(root))
    made = launcher.storm_products("WP122026")
    assert [k for k, _m, _p in made] == ["GEFS tracks"]
    assert made[0][2] == new


def test_every_cone_name_is_one_cone(launcher, monkeypatch, tmp_path):
    """fa1dfee renamed a self-drawn cone by whose it is. The deck kept one
    label per NAME, so yesterday morning's "JTWC cone" sat beside today's
    "..._jtwc_forecast_with_frostbyte_cone" as two products."""
    import os
    root = tmp_path / "out"
    old = _make(str(root), "tropical_wpac/20260920/"
                "WP242026_jtwc_cone_forecast_20260920_073748.png")
    new = _make(str(root), "tropical_wpac/20260921/"
                "WP242026_jtwc_forecast_with_frostbyte_cone_20260921_080012.png")
    os.utime(old, (1000, 1000))
    os.utime(new, (2000, 2000))
    monkeypatch.setattr(frostbyte_gui.fb_paths, "OUTPUT_DIR", str(root))
    made = launcher.storm_products("WP242026")
    assert [(k, p) for k, _m, p in made] == [("Cone", new)], made


def test_a_plate_from_an_earlier_advisory_is_left_out(launcher, monkeypatch,
                                                      tmp_path):
    """DUJUAN, 2026-09-21: NAVGEM's ensemble stopped answering, its last
    plate still said "Tropical Storm Dujuan", and the deck showed it beside
    the "Typhoon Dujuan" plates as if both were current."""
    import os
    root = tmp_path / "out"
    stale = _make(str(root), "tropical_wpac/20260920/WP242026_tropical_storm"
                  "_dujuan_navgem_ensemble_tracks_20260920_124018.png")
    fresh = _make(str(root), "tropical_wpac/20260921/WP242026_typhoon"
                  "_dujuan_gefs_tracks_20260921_083000.png")
    t = 1_800_000_000
    os.utime(stale, (t - 20 * 3600, t - 20 * 3600))
    os.utime(fresh, (t, t))
    monkeypatch.setattr(frostbyte_gui.fb_paths, "OUTPUT_DIR", str(root))
    made = launcher.storm_products("WP242026")
    assert [k for k, _m, _p in made] == ["GEFS tracks"], made


def test_the_search_is_media_only_and_id_bounded(launcher, monkeypatch,
                                                 tmp_path):
    """An ATCF id is a basin and six digits, so a substring match is safe --
    but only on a token boundary, and only for things that can be shown."""
    root = tmp_path / "out"
    _make(str(root), "tropical_atl/20260813/AL942026_shear_closeup.png")
    _make(str(root), "tropical_atl/20260813/AL942026_adeck.dat")   # not media
    _make(str(root), "tropical_atl/20260813/XAL9420260_notes.png")  # not a token
    monkeypatch.setattr(frostbyte_gui.fb_paths, "OUTPUT_DIR", str(root))
    made = launcher.storm_products("AL942026")
    assert [k for k, _m, _p in made] == ["Shear closeup"], made


def test_a_malformed_id_searches_nothing(launcher, monkeypatch, tmp_path):
    """The id goes into a glob. Anything that is not a real ATCF id is
    refused rather than turned into a pattern."""
    monkeypatch.setattr(frostbyte_gui.fb_paths, "OUTPUT_DIR", str(tmp_path))
    for bad in ("", "AL05", "*", "../..", None):
        assert launcher.storm_products(bad) == [], bad


def test_picking_a_storm_offers_what_is_already_made(launcher, monkeypatch,
                                                     tmp_path):
    """The whole point: the tropical products are rendered on their own
    schedule, so by the time a storm is picked the cone, the spaghetti, the
    SST and the marine messages are usually already on disk. All three pick
    routes land in _apply_active_storm, so the button follows the dropdown,
    the globe and the hub alike."""
    root = tmp_path / "out"
    _make(str(root), "tropical_wpac/20260809/"
          "WP122026_typhoon_dolphin_gefs_tracks_20260809_083150.png")
    _make(str(root), "tropical_wpac/20260809/marine_WP122026_20260809.png")
    monkeypatch.setattr(frostbyte_gui.fb_paths, "OUTPUT_DIR", str(root))
    launcher._apply_active_storm("WP122026", "DOLPHIN")
    btn = launcher.storm_made_btn
    assert btn.isEnabled()
    assert "2" in btn.text(), btn.text()
    assert "Marine key messages" in btn.toolTip()
    assert "DOLPHIN" in btn.toolTip()
    # and a storm nobody has rendered yet says so instead of offering junk
    launcher._apply_active_storm("EP992026", "NOTHING")
    assert not btn.isEnabled()
    assert "No products" in btn.text()


def test_unkept_previews_are_not_offered_as_products(launcher, monkeypatch,
                                                     tmp_path):
    """An unkept preview is three days from the sweep. Offering one as a
    finished product hands the user a file that quietly disappears."""
    root = tmp_path / "out"
    prev = tmp_path / "preview"
    _make(str(prev), "tropical_wpac/20260809/WP122026_gefs_tracks.png")
    _make(str(root), "tropical_wpac/20260809/WP122026_shear_closeup.png")
    monkeypatch.setattr(frostbyte_gui.fb_paths, "OUTPUT_DIR", str(root))
    monkeypatch.setattr(frostbyte_gui, "PREVIEW_ROOT", str(prev))
    made = launcher.storm_products("WP122026")
    assert [k for k, _m, _p in made] == ["Shear closeup"], made


# ---------------------------------------------------------------------------
# The product window the "already made" button opens
# ---------------------------------------------------------------------------
def test_the_product_window_is_a_real_window(launcher, tmp_path):
    """A bare Qt.Window gets a close button and nothing else from most
    window managers. A stack of charts you page through is exactly the
    thing you want to minimise while you work and maximise to read."""
    from PyQt6.QtCore import Qt
    img = tmp_path / "AL052026_demo.png"
    img.write_bytes(b"")
    win = frostbyte_gui.ProductWindow(launcher, "demo", [str(img)])
    f = win.windowFlags()
    assert f & Qt.WindowType.WindowMinimizeButtonHint
    assert f & Qt.WindowType.WindowMaximizeButtonHint
    assert f & Qt.WindowType.WindowCloseButtonHint
    win.close()


def test_an_already_kept_stack_can_still_be_saved(launcher, monkeypatch,
                                                  tmp_path):
    """THE GAP. The save button was hidden whenever nothing in the stack was
    an unkept preview -- so opening the products a storm already had gave
    you no way to save any of them anywhere. Those are already in the output
    tree, so saving them means writing a copy where you ask."""
    out = tmp_path / "out"
    out.mkdir()
    imgs = []
    for n in ("a", "b"):
        p_ = out / f"AL052026_{n}.png"
        p_.write_bytes(b"x")
        imgs.append(str(p_))
    monkeypatch.setattr(launcher, "_is_preview_path", lambda p: False)
    win = frostbyte_gui.ProductWindow(launcher, "demo", imgs)
    assert win.save_one_btn.isEnabled() and win.save_btn.isEnabled()
    # the LABEL says which of the two meanings applies
    one = _label(win, win.save_one_btn)
    assert "as" in one or "…" in one
    assert "…" in _label(win, win.save_btn), _label(win, win.save_btn)
    dest = tmp_path / "dest"
    dest.mkdir()
    monkeypatch.setattr(frostbyte_gui.QFileDialog, "getExistingDirectory",
                        staticmethod(lambda *a, **k: str(dest)))
    win._save_all()
    assert sorted(os.listdir(dest)) == ["AL052026_a.png", "AL052026_b.png"]
    win.close()


def test_an_unkept_stack_still_means_keep(launcher, monkeypatch, tmp_path):
    """The other half: straight off a run the stack IS preview, and saving
    it has always meant keeping it in the output tree before the sweep
    takes it. That meaning must not change."""
    img = tmp_path / "AL052026_demo.png"
    img.write_bytes(b"x")
    monkeypatch.setattr(launcher, "_is_preview_path", lambda p: True)
    kept = []
    monkeypatch.setattr(launcher, "_keep_preview",
                        lambda p: kept.append(p) or str(img))
    win = frostbyte_gui.ProductWindow(launcher, "demo", [str(img)])
    assert _label(win, win.save_one_btn) == "💾 Save this"
    assert _label(win, win.save_btn) == "💾 Save all"
    win._save_one()
    assert kept == [str(img)], "saving a preview stopped keeping it"
    win.close()


def test_saving_a_run_leaves_the_buttons_usable(launcher, monkeypatch,
                                                tmp_path):
    """After a keep the stack is IN the output tree, which is exactly when
    the buttons become an export. The old code set them to '✓ Saved' and
    disabled them, which is what made an already-kept stack unsaveable."""
    img = tmp_path / "AL052026_demo.png"
    img.write_bytes(b"x")
    state = {"preview": True}
    monkeypatch.setattr(launcher, "_is_preview_path",
                        lambda p: state["preview"])
    monkeypatch.setattr(launcher, "_keep_preview", lambda p: str(img))
    win = frostbyte_gui.ProductWindow(launcher, "demo", [str(img)])
    state["preview"] = False           # the keep landed
    win._sync_save_buttons()
    assert win.save_btn.isEnabled(), "the stack became unsaveable after a keep"
    assert "…" in _label(win, win.save_btn)
    win.close()



def test_a_second_run_lands_in_the_same_window_and_keeps_the_first(launcher,
                                                                    tmp_path):
    """THE PILE, and then THE CLOBBER. It was a fresh product window per run
    (cascaded 30px so a multi-basin evening did not stack them exactly --
    which was the tell). Making it a singleton fixed the pile and introduced
    the clobber: run B wiped run A, and mesoanalysis captures, which arrive
    ONE AT A TIME, erased each other. So it accumulates, the way the Preview
    tab's deck it replaced always did."""
    a, b = [], []
    for n in ("a1", "a2"):
        p_ = tmp_path / f"{n}.png"
        p_.write_bytes(b"x")
        a.append(str(p_))
    for n in ("b1", "b2"):
        p_ = tmp_path / f"{n}.png"
        p_.write_bytes(b"x")
        b.append(str(p_))
    launcher._product_win = None
    launcher._product_popups = []
    launcher._open_product_popup(a, "run A")
    first = launcher._product_win
    assert first is not None and first.paths() == a
    launcher._open_product_popup(b, "run B")
    assert launcher._product_win is first, "a second run opened a second window"
    assert first.paths() == a + b, "run B wiped run A"
    assert first._idx == 2, "the window did not land on the new arrival"
    assert len(launcher._product_popups) == 1
    first.close()


def test_the_deck_is_capped_and_drops_the_oldest(launcher, tmp_path):
    """Twelve results is already a lot of decoded pixmaps; unbounded is a
    leak. Dropping from the FRONT renumbers everything, which is why the jump
    box is rebuilt rather than patched."""
    launcher._product_win = None
    launcher._product_popups = []
    win = launcher._product_window()
    paths = []
    for i in range(win.DECK_MAX + 3):
        p_ = tmp_path / f"chart{i:02d}.png"
        p_.write_bytes(b"x")
        paths.append(str(p_))
        launcher._open_product_popup([str(p_)], f"run {i}")
    assert len(win._slides) == win.DECK_MAX
    assert win.paths() == paths[3:], "the wrong end of the deck aged out"
    assert win.jump.count() == win.DECK_MAX
    assert win.jump.itemText(0).startswith("1. "), "the jump box was not renumbered"
    assert win._idx == win.DECK_MAX - 1, "not sitting on the newest arrival"
    win.close()


def test_dropping_one_and_clearing_the_lot(launcher, tmp_path):
    """✕ and Clear came across from the deck bar with the deck."""
    imgs = []
    for n in ("a", "b", "c"):
        p_ = tmp_path / f"{n}.png"
        p_.write_bytes(b"x")
        imgs.append(str(p_))
    launcher._product_win = None
    launcher._product_popups = []
    launcher._open_product_popup(imgs, "run A")
    win = launcher._product_win
    win._goto(1)
    win._remove_current()
    assert [os.path.basename(p) for p in win.paths()] == ["a.png", "c.png"]
    assert win.jump.count() == 2
    win.clear_all()
    assert win.paths() == [] and win._slides == []
    assert win.stack.currentIndex() == 0, "the empty page is not on screen"
    assert not win.save_one_btn.isEnabled()
    win.close()


def test_closing_the_product_window_keeps_it_for_the_next_run(launcher,
                                                              tmp_path,
                                                              monkeypatch):
    """Closing it is 'put it away', not 'throw it out' -- _forget_popup drops
    every OTHER pop-out so it can be GC'd, and used to drop this one too.

    Pinned on the WINDOW path specifically. A run docks into the Preview tab
    now, so without taking that slot away there would be no window for the
    test to be about. No slot on offer is what makes _open_product_popup take
    the branch under test -- it used to be reachable by standing on a tab
    that had none, and the only way to have none now is the tab not being
    built."""
    img = tmp_path / "keep.png"
    img.write_bytes(b"x")
    monkeypatch.delattr(launcher, "_preview_view", raising=False)
    assert launcher._view_host() is None
    launcher._product_win = None
    launcher._product_popups = []
    launcher._open_product_popup([str(img), str(img)], "run A")
    win = launcher._product_win
    win.close()
    assert launcher._product_win is win, "the one product window was discarded"
    launcher._open_product_popup([str(img), str(img)], "run B")
    assert launcher._product_win is win
    assert win.isVisible(), "the reused window never came back on screen"
    win.close()


# ---------------------------------------------------------------------------
# ONE window for both kinds of product: live figures and files on disk
# ---------------------------------------------------------------------------
# These used to be two windows -- interactive_viewer.InteractiveViewer for the
# figures an in-process render hands back, ProductPreviewWindow for the PNGs
# the static subprocess writes -- so which tools you had depended on which way
# the run had gone. What is pinned here is that they are one window now: one
# pager over both kinds of slide, and each tool live exactly when it can work.
import matplotlib                                                # noqa: E402
matplotlib.use("Agg")
import matplotlib.pyplot as plt                                  # noqa: E402
from interactive_viewer import Page                              # noqa: E402


def _make_png(path, w=40, h=30):
    """A real PNG, so QPixmap actually loads it."""
    from PyQt6.QtGui import QImage, QColor
    im = QImage(w, h, QImage.Format.Format_RGB32)
    im.fill(QColor("#204060"))
    im.save(str(path), "PNG")
    return str(path)


def _pages(n=2):
    out = []
    for i in range(n):
        fig = plt.figure(figsize=(4, 3))
        fig.add_subplot().plot([0, 1], [0, 1])
        out.append(Page(fig, title=f"CONUS Advisories {i + 1}"))
    return out


def _live_window(launcher, n=2, product="weather_maps"):
    launcher._product_win = None
    launcher._product_popups = []
    win = launcher._product_window()
    win.show_pages(_pages(n), run_title="weather_maps · wwaadv",
                   product=product)
    app.processEvents()
    return win


@pytest.fixture
def tree(tmp_path, monkeypatch):
    """An output tree of our own, so a keep never touches the real one."""
    monkeypatch.setattr(frostbyte_gui.fb_paths, "OUTPUT_DIR", str(tmp_path))
    return tmp_path


def test_live_figures_and_files_share_one_window(launcher, tmp_path):
    """THE MERGE. Both doors lead to the same window object -- the interactive
    run's figures and the static run's PNGs are pages of one pager."""
    img = tmp_path / "AL052026_cone.png"
    img.write_bytes(b"x")
    win = _live_window(launcher, 2)
    assert len(win._slides) == 2 and all(s.live for s in win._slides)
    launcher._open_product_popup([str(img)], "tropical_atl · AL05")
    assert launcher._product_win is win, "the static route opened a 2nd window"
    assert [s.live for s in win._slides] == [True, True, False], \
        "figures and files are not sharing one pager"
    assert win._idx == 2, "the window did not land on the new arrival"
    win.close()


def test_the_window_is_a_window_and_not_a_dialog(launcher, tmp_path):
    """Qt.Dialog IS Qt.Window | 0x2, so OR-ing Qt.Window onto a dialog's flags
    could never clear the Dialog bit -- the type is a field under
    WindowType_Mask, not a bag of bits you add to. The old viewer's hints
    arrived and were ignored, because the window still told the WM it was
    _NET_WM_WINDOW_TYPE_DIALOG. Checking the hints alone does NOT catch it.

    A run docks into the Preview tab now, where the deck is a plain child
    widget and has no window flags worth the name -- so this enlarges it
    first. The flags under test are the ones ⧉ Enlarge gives it."""
    from PyQt6.QtCore import Qt
    win = _live_window(launcher, 1)
    if win.docked:
        win._toggle_dock()              # -> its own window
        app.processEvents()
    f = win.windowFlags()
    assert (f & Qt.WindowType.WindowType_Mask) == Qt.WindowType.Window
    assert f & Qt.WindowType.WindowMinimizeButtonHint
    assert f & Qt.WindowType.WindowMaximizeButtonHint
    assert f & Qt.WindowType.WindowCloseButtonHint
    win.close()


def test_a_live_slide_is_kept_into_this_products_output_folder(launcher, tree):
    """One click, no dialog: output/<product>/<YYYYMMDD>/, the same folder a
    STATIC run of the same command writes into."""
    from datetime import datetime
    win = _live_window(launcher, 2)
    assert _label(win, win.save_one_btn) == "💾 Keep this"
    win._save_one()
    folder = tree / "weather_maps" / datetime.now().strftime("%Y%m%d")
    kept = list(folder.iterdir())
    assert len(kept) == 1 and kept[0].stat().st_size > 0
    assert kept[0].name.startswith("conus_advisories_1_view_"), kept[0].name
    win.close()


def test_keeping_a_live_slide_gives_it_a_file_and_lights_up_folder(launcher,
                                                                   tree):
    """A slide can end up as BOTH kinds. Before the keep there is no file, so
    Folder has nothing to reveal; after it, the slide is a product like any
    other."""
    win = _live_window(launcher, 1)
    assert win._slides[0].path is None
    assert not win.folder_btn.isEnabled()
    win._save_one()
    assert win._slides[0].path and os.path.exists(win._slides[0].path)
    assert win.folder_btn.isEnabled(), "Folder stayed dead on a kept view"
    win.close()


def test_keep_all_writes_every_live_page_under_one_stamp(launcher, tree):
    win = _live_window(launcher, 3)
    assert _label(win, win.save_btn) == "💾 Keep all"
    win._save_all()
    kept = sorted(p.name for p in (tree / "weather_maps").rglob("*.png"))
    assert [n.split("_view_")[0] for n in kept] == [
        "conus_advisories_1", "conus_advisories_2", "conus_advisories_3"]
    assert len({n.split("_view_")[1] for n in kept}) == 1, "one run, one stamp"
    win.close()


def test_a_second_keep_in_the_same_minute_does_not_overwrite_the_first(launcher,
                                                                       tree):
    """Successive keeps while you annotate are different artifacts."""
    win = _live_window(launcher, 1)
    win._save_one()
    win._slides[0].fig.axes[0].plot([0.2, 0.8], [0.8, 0.2], color="#FF3B30",
                                    lw=4)
    win._save_one()
    kept = sorted((tree / "weather_maps").rglob("*.png"))
    assert len(kept) == 2, [p.name for p in kept]
    assert kept[0].read_bytes() != kept[1].read_bytes()
    win.close()


def test_a_sketch_and_a_zoom_are_in_what_gets_kept(launcher, tree):
    """The point of keeping from HERE rather than re-running the product: the
    strokes are real artists on the axes and the zoom is the axes' own limits,
    so what lands on disk is the view you were reading."""
    win = _live_window(launcher, 1)
    ax = win._slides[0].fig.axes[0]
    win._save_one()
    ax.set_xlim(0.2, 0.4)
    ax.plot([0.25, 0.35], [0.25, 0.35], color="#FF3B30", lw=4)
    win._save_one()
    a, b = sorted((tree / "weather_maps").rglob("*.png"))
    assert a.read_bytes() != b.read_bytes()
    win.close()


def test_the_product_folder_falls_back_to_the_run_title(launcher, tree):
    """Off the STORED run title, never off windowTitle() -- that carries the
    'FrostByte — ' prefix and the current slide's name, so parsing it would
    put a keep somewhere different depending on which page you were on."""
    win = _live_window(launcher, 2, product=None)
    assert win._product_slug() == "weather_maps"
    win._goto(1)
    assert win._product_slug() == "weather_maps"
    win.close()


def test_the_save_button_is_relabelled_per_slide(launcher, tmp_path,
                                                 monkeypatch):
    """Three meanings, and the label always says which. A stack-wide label
    would be wrong for half a window that can hold both kinds."""
    win = _live_window(launcher, 1)
    assert _label(win, win.save_one_btn) == "💾 Keep this"
    img = tmp_path / "AL052026_a.png"
    img.write_bytes(b"x")
    monkeypatch.setattr(launcher, "_is_preview_path", lambda p: True)
    win.set_stack("demo", [str(img)])
    assert _label(win, win.save_one_btn) == "💾 Save this"
    monkeypatch.setattr(launcher, "_is_preview_path", lambda p: False)
    win._sync_save_buttons()
    assert _label(win, win.save_one_btn) == "💾 Save as…"
    win.close()


def test_explain_reaches_a_live_figure_too(launcher, tmp_path, monkeypatch):
    """Explain needs a readable image, not a georeference, so it should work
    on either kind of slide -- it just could not reach a live one before,
    because a captured figure is not a file anywhere. It gets rasterized to
    the SCRATCH: explaining a chart is a look, not a request to keep it."""
    monkeypatch.setattr(frostbyte_gui, "PREVIEW_ROOT", str(tmp_path))
    asked = []
    monkeypatch.setattr(launcher, "explain_image",
                        lambda path, title="": asked.append(path))
    win = _live_window(launcher, 1)
    win._explain()
    assert len(asked) == 1 and os.path.exists(asked[0])
    assert str(tmp_path) in asked[0], "an explain wrote into the output tree"
    win.close()


def test_gis_stays_off_for_a_live_slide_with_no_sidecar(launcher, tree):
    """GIS needs a georeference, and the sidecar is written beside a real
    product. A live figure has none."""
    win = _live_window(launcher, 1)
    assert not win.gis_btn.isEnabled()
    win.close()


def test_a_failed_keep_says_so_instead_of_raising(launcher, tree, monkeypatch):
    said = []
    monkeypatch.setattr(launcher, "_error", lambda msg, **k: said.append(msg))
    win = _live_window(launcher, 1)
    monkeypatch.setattr(win, "_keep_dest",
                        lambda *a: (_ for _ in ()).throw(OSError("read-only")))
    win._save_one()
    win._save_all()
    assert len(said) == 2, "a failed keep said nothing"
    win.close()


def test_paging_frees_the_pixmap_of_the_slide_you_left(launcher, tmp_path):
    """Paging a stack of eight full-res charts while holding every one of them
    decoded is a hundred megabytes for no reason."""
    imgs = []
    for n in ("a", "b"):
        p_ = tmp_path / f"AL052026_{n}.png"
        _make_png(p_)
        imgs.append(str(p_))
    launcher._product_win = None
    launcher._product_popups = []
    win = launcher._product_window()
    win.set_stack("demo", imgs)
    app.processEvents()
    first = win.stack.widget(1)
    assert first._src is not None, "the visible slide has no pixmap"
    win._goto(1)
    assert first._src is None, "the slide we left is still holding its pixmap"
    assert win.stack.widget(2)._src is not None
    win.close()


# ---------------------------------------------------------------------------
# Loops: the Preview tab's player, now a slide in the same pager
# ---------------------------------------------------------------------------
# The animation player used to be a dozen widgets and eight pieces of state
# hanging off the main window, sharing the Preview tab's single label, with no
# test coverage at all. It came out as AnimPlayer so an --animate run's loop
# could sit beside the stills from the same run. These pin the behaviour that
# extraction had to preserve.
def _frames(tmp_path, n=4, name="loop"):
    d = tmp_path / name
    d.mkdir()
    for i in range(n):
        _make_png(d / f"f{i:03d}.png", 60, 40)
    return str(d)


def _decoded(player, seconds=20):
    """Wait for the player to finish decoding its loop. Frame 0 is on screen
    when the loop lands; the rest decode off the GUI thread and arrive over
    the event loop (AnimPlayer._decode_loop), and playback steps over frames
    still on their way — so a transport test drives a loaded loop."""
    import time
    end = time.time() + seconds
    while getattr(player, "_loading", False) and time.time() < end:
        app.processEvents()
        time.sleep(0.005)
    app.processEvents()
    assert all(f is not None for f in player._frames), "the loop never finished"


def test_a_loop_lands_in_the_product_window(launcher, tmp_path):
    launcher._product_win = None
    launcher._product_popups = []
    d = _frames(tmp_path, 5)
    launcher._on_anim_result(d, 5, 8, "", "no ffmpeg", "radar loop")
    win = launcher._product_win
    assert win is not None and len(win._slides) == 1
    s = win._slides[0]
    assert s.is_anim and s.path == d
    player = win.stack.widget(1)
    assert isinstance(player, frostbyte_gui.AnimPlayer)
    assert len(player._frames) == 5, "the loop did not decode"
    win.close()


def test_a_loop_sits_beside_the_stills_from_the_same_run(launcher, tmp_path):
    launcher._product_win = None
    launcher._product_popups = []
    still = tmp_path / "radar_0000.png"
    _make_png(still)
    launcher._route_preview_batch([str(still)], "radar_mrms · conus")
    launcher._on_anim_result(_frames(tmp_path, 3), 3, 8, "", "", "radar loop")
    win = launcher._product_win
    assert [s.is_anim for s in win._slides] == [False, True]
    win.close()


def test_paging_off_a_loop_stops_it_and_gives_the_frames_back(launcher,
                                                              tmp_path):
    """A deck of twelve results must never hold twelve decoded loops. The old
    single-player tab got this for free by having only one; here it is the
    product window releasing the slide you leave."""
    launcher._product_win = None
    launcher._product_popups = []
    still = tmp_path / "a.png"
    _make_png(still)
    launcher._on_anim_result(_frames(tmp_path, 4), 4, 8, "", "", "loop")
    win = launcher._product_win
    player = win.stack.widget(1)
    assert player._frames and player._playing, "the loop did not start playing"
    launcher._route_preview_batch([str(still)], "later run")
    assert not player._playing, "the loop kept running off screen"
    assert player._frames == [], "the loop kept its decoded frames"
    win._goto(0)
    assert len(player._frames) == 4, "paging back did not reload the loop"
    win.close()


def test_a_loop_that_will_not_decode_says_so(launcher, tmp_path):
    """One frame is not a loop, and a folder of junk is not frames."""
    launcher._product_win = None
    launcher._product_popups = []
    d = tmp_path / "thin"
    d.mkdir()
    _make_png(d / "only.png")
    launcher._on_anim_result(str(d), 1, 8, "", "", "thin loop")
    win = launcher._product_win
    player = win.stack.widget(1)
    assert player._frames == []
    assert "failed" in player.label.text().lower()
    win.close()


def test_the_loop_transport_plays_pauses_and_scrubs(launcher, tmp_path):
    launcher._product_win = None
    launcher._product_popups = []
    launcher._on_anim_result(_frames(tmp_path, 6), 6, 8, "", "", "loop")
    win = launcher._product_win
    player = win.stack.widget(1)
    _decoded(player)
    assert player._playing and player.play_btn.text().startswith("⏸")
    player.toggle()
    assert not player._playing and player.play_btn.text().startswith("▶")
    at = player._idx                      # where the wait left it playing
    player._advance()                     # paused: must not move
    assert player._idx == at
    player._show(0)
    player.play()
    player._advance()
    assert player._idx == 1
    assert player.frame_count_label.text() == "2/6"
    player.scrub.setValue(4)              # scrubbing pauses, as it always did
    assert player._idx == 4 and not player._playing
    win.close()


def test_a_loop_wraps_only_when_loop_is_ticked(launcher, tmp_path):
    launcher._product_win = None
    launcher._product_popups = []
    launcher._on_anim_result(_frames(tmp_path, 3), 3, 8, "", "", "loop")
    win = launcher._product_win
    player = win.stack.widget(1)
    _decoded(player)
    player.loop_check.setChecked(False)
    player._show(2)
    player.play()
    player._advance()
    assert not player._playing, "a non-looping loop ran off the end"
    player.loop_check.setChecked(True)
    player.play()
    player._show(2)
    player._advance()
    assert player._idx == 0, "ticking Loop did not wrap"
    win.close()


def test_keeping_a_loop_carries_the_whole_frame_folder(launcher, tmp_path,
                                                       monkeypatch):
    """A loop is a FOLDER, not a file: copy2 would raise IsADirectoryError.
    _keep_preview already knew that; the window has to not get in its way."""
    launcher._product_win = None
    launcher._product_popups = []
    d = _frames(tmp_path, 3, name="radar_loop")
    monkeypatch.setattr(launcher, "_is_preview_path", lambda p: True)
    kept = {}
    monkeypatch.setattr(launcher, "_keep_preview",
                        lambda p: kept.setdefault("src", p) or p)
    launcher._on_anim_result(d, 3, 8, "", "", "loop")
    win = launcher._product_win
    assert _label(win, win.save_one_btn) == "💾 Save this"
    win._save_one()
    assert kept.get("src") == d, "the frames folder was not what got kept"
    win.close()


def test_exporting_an_already_kept_loop_copies_the_tree(launcher, tmp_path,
                                                        monkeypatch):
    launcher._product_win = None
    launcher._product_popups = []
    d = _frames(tmp_path, 3, name="kept_loop")
    monkeypatch.setattr(launcher, "_is_preview_path", lambda p: False)
    dest = tmp_path / "dest"
    dest.mkdir()
    monkeypatch.setattr(frostbyte_gui.QFileDialog, "getExistingDirectory",
                        staticmethod(lambda *a, **k: str(dest)))
    launcher._on_anim_result(d, 3, 8, "", "", "loop")
    win = launcher._product_win
    win._save_one()
    assert sorted(os.listdir(dest / "kept_loop")) == [
        "f000.png", "f001.png", "f002.png"]
    win.close()


def test_gis_and_explain_stay_off_for_a_loop(launcher, tmp_path):
    """A folder of frames is not a map you can georeference, and not one
    image Claude can read."""
    launcher._product_win = None
    launcher._product_popups = []
    launcher._on_anim_result(_frames(tmp_path, 3), 3, 8, "", "", "loop")
    win = launcher._product_win
    assert not win.gis_btn.isEnabled()
    assert not win.explain_btn.isEnabled()
    assert win.folder_btn.isEnabled(), "the frames folder is still reachable"
    win.close()


def test_save_all_handles_a_mixed_deck(launcher, tmp_path, monkeypatch):
    """A deck that accumulates is mixed by nature. The old _save_all
    short-circuited on 'are there live slides?' and kept only those."""
    monkeypatch.setattr(frostbyte_gui.fb_paths, "OUTPUT_DIR", str(tmp_path / "out"))
    (tmp_path / "out").mkdir()
    prev = tmp_path / "preview.png"
    _make_png(prev)
    monkeypatch.setattr(launcher, "_is_preview_path", lambda p: p == str(prev))
    kept = []
    monkeypatch.setattr(launcher, "_keep_preview",
                        lambda p: kept.append(p) or str(prev))
    win = _live_window(launcher, 2)                 # 2 live figures
    launcher._route_preview_batch([str(prev)], "static run")   # + 1 preview
    win._save_all()
    assert kept == [str(prev)], "the unkept preview was skipped"
    assert len(list((tmp_path / "out").rglob("*_view_*.png"))) == 2, \
        "the live figures were skipped"
    win.close()


# ---------------------------------------------------------------------------
# 📸 Screenshot — the mesoanalysis globe's capture, on the tropical globe
#
# What these pin is the DIFFERENCE as much as the feature. There are three
# saves in this app that all put a globe somewhere, and they are not each
# other:
#
#   * the Mesoanalysis Products page's Saved look (Broadcast / Minimal) —
#     restyles a file an ENGINE re-renders. Nothing on this tab.
#   * the mesoanalysis pane's "Save to output folder" — files the
#     interactive HTML. The storm build already does that itself.
#   * 📸 Screenshot — the pixels on screen, into the preview scratch and
#     onto the product window, where 💾 Save keeps them. This.
# ---------------------------------------------------------------------------
def _shot_win(**kw):
    """A StormGlobeWindow with just the state the capture road reads."""
    win = frostbyte_gui.StormGlobeWindow.__new__(
        frostbyte_gui.StormGlobeWindow)
    win._status = type("L", (), {"setText": lambda s, t: None,
                                 "text": lambda s: "up to date"})()
    win._said = []
    win._set_status = lambda t: win._said.append(t)
    for k, v in kw.items():
        setattr(win, k, v)
    return win


def _data_url(w=8, h=6, color="#123456"):
    from PyQt6.QtCore import QBuffer, QIODevice
    from PyQt6.QtGui import QColor, QPixmap
    import base64
    pm = QPixmap(w, h)
    pm.fill(QColor(color))
    buf = QBuffer()
    buf.open(QIODevice.OpenModeFlag.WriteOnly)
    pm.save(buf, "PNG")
    return ("data:image/png;base64,"
            + base64.b64encode(bytes(buf.data())).decode("ascii"))


class _FakeView:
    """A web view that answers the export call, and grabs something."""

    def __init__(self, reply, grabbed=None):
        self._reply = reply
        self._grabbed = grabbed
        self.asked = []

    def page(self):
        view = self

        class _P:
            def runJavaScript(self, js, cb):
                view.asked.append(js)
                cb(view._reply)
        return _P()

    def grab(self):
        from PyQt6.QtGui import QPixmap
        return self._grabbed if self._grabbed is not None else QPixmap()


def _drawn_on(w=240, h=180):
    """A pixmap with real content on it, at a size the blankness guard can
    actually see. That guard censuses on a 29 px stride (it is looking for a
    compositor that painted one flat colour over a whole globe), so a
    thumbnail-sized fixture reads as blank no matter what is on it."""
    from PyQt6.QtGui import QColor, QPainter, QPixmap
    pm = QPixmap(w, h)
    pm.fill(QColor("#0b1a2a"))
    p = QPainter(pm)
    for i, c in enumerate(("#ff8800", "#66ffaa", "#e0f0ff", "#c04070")):
        p.fillRect(i * 55, i * 35, 50, 60, QColor(c))
    p.end()
    return pm


class _Owner:
    def __init__(self):
        self.kept = []

    def _keep_globe_capture(self, pm, label, where, product="mesoanalysis"):
        self.kept.append((pm.width(), pm.height(), label, where, product))
        return "/dev/null/shot.png"


def _reply(png, title="Tropical Systems — Worldwide", sub="NHC · 05 Sep 06Z"):
    import json as _json
    return _json.dumps({"png": png, "title": title, "sub": sub})


def test_the_screenshot_comes_from_the_page_not_the_widget():
    """A QWebEngineView renders through its own compositor and a NESTED one
    grabs back blank white here, which is why the mesoanalysis pane asks the
    PAGE for its pixels. The tropical globe is the same nested view in the
    same tab, so it takes the same road — the widget grab is the fallback,
    not the plan."""
    from PyQt6.QtGui import QColor, QPixmap
    white = QPixmap(40, 40)
    white.fill(QColor("white"))
    owner = _Owner()
    win = _shot_win(_view=_FakeView(_reply(_data_url(9, 9, "#204060")), white),
                    _owner=owner)
    win.screenshot()
    assert owner.kept, "the capture never reached the keeper"
    assert owner.kept[0][:2] == (9, 9), "the widget grab won over the page"
    assert "fbExportPNG" in win._view.asked[0]


def test_the_screenshot_falls_back_to_the_widget_grab():
    """A seeded page, or an older build on disk, may carry no exporter. That
    is a page worth capturing, not a dead button."""
    owner = _Owner()
    win = _shot_win(_view=_FakeView(_reply(None), _drawn_on()), _owner=owner)
    win.screenshot()
    assert owner.kept and owner.kept[0][:2] == (240, 180)


def test_a_blank_screenshot_is_refused_rather_than_filed():
    """A compositor that declined to draw hands back a perfectly good pixmap
    full of one colour. Filing that looks like a product and carries
    nothing, which is worse than not saving."""
    from PyQt6.QtGui import QColor, QPixmap
    white = QPixmap(60, 40)
    white.fill(QColor("white"))
    owner = _Owner()
    win = _shot_win(_view=_FakeView(_reply(None), white), _owner=owner)
    win.screenshot()
    assert not owner.kept, "a blank capture was filed"
    assert any("could not capture" in t for t in win._said), win._said


def test_the_screenshot_lands_beside_the_page_it_is_a_picture_of():
    """The storm build already files its interactive page under
    globe/<YYYYMMDD>/. A picture of that page belongs in the same tree, not
    in the mesoanalysis one — which is what the `product` argument carries,
    and which is the whole reason the keeper takes one."""
    owner = _Owner()
    win = _shot_win(_view=_FakeView(_reply(_data_url())), _owner=owner)
    win.screenshot()
    assert owner.kept and owner.kept[0][4] == "globe"


def test_the_screenshot_is_captioned_off_the_page_itself():
    """The caption is the page's own title card — asked for in the SAME
    round trip as the pixels, because a second trip for two strings is a
    second chance to race a reload."""
    owner = _Owner()
    win = _shot_win(
        _view=_FakeView(_reply(_data_url(), "Tropical Systems — Worldwide",
                               "NHC advisories · 05 Sep 2026 0612Z")),
        _owner=owner)
    win.screenshot()
    _, _, label, where, _ = owner.kept[0]
    assert label == "Tropical Systems — Worldwide"
    assert "0612Z" in where


def test_a_page_that_answers_with_junk_still_gets_a_capture():
    """runJavaScript can come back None (a page mid-navigation) or with
    something that is not our JSON. Neither is a reason to lose the view."""
    pm = _drawn_on()
    for junk in (None, "", "undefined", "[1,2]"):
        owner = _Owner()
        win = _shot_win(_view=_FakeView(junk, pm), _owner=owner)
        win.screenshot()
        assert owner.kept, f"{junk!r} lost the capture"
        label, where = owner.kept[0][2], owner.kept[0][3]
        assert label == "Tropical Systems", "no fallback caption"
        # NOT the status line, which by then reads "capturing the globe…"
        assert "capturing" not in where.lower() and where.endswith("Z"), where


def test_the_tropical_globe_carries_no_saved_look_dropdown(launcher,
                                                           monkeypatch):
    """Evan's note when he asked for this: the screenshot is NOT the Minimal
    product the Mesoanalysis Products page makes.

    That dropdown chooses between saving the on-screen picture and
    RE-RENDERING the chart as a broadcast launcher job. A live storm globe
    has no engine to re-run — its build is an HTML page, not a plate — so
    there is nothing for a second look to mean here, and offering one would
    be a switch with a dead position on it. One button, and it says
    'Screenshot' so it cannot be read as the other thing."""
    if not frostbyte_gui.HAVE_WEBENGINE:
        pytest.skip("no QtWebEngine in this environment")
    for name in ("show", "raise_", "activateWindow"):
        monkeypatch.setattr(frostbyte_gui.StormGlobeWindow, name,
                            lambda self: None)
    monkeypatch.setattr(frostbyte_gui.StormGlobeWindow, "rebuild",
                        lambda self, force=False: None)
    launcher._storm_globe_win = None
    launcher.on_storm_globe()
    win = launcher._storm_globe_win
    from PyQt6.QtWidgets import QComboBox
    bar = getattr(win, "_bar", None)
    assert bar is not None and bar.save is not None, \
        "the tropical globe grew no capture"
    # The capture moved onto the shared ProductBar, so it carries the standard
    # 💾 Save label and the tooltip is what says a SCREENSHOT is what you get.
    assert "screenshot" in bar.save.toolTip().lower(), bar.save.toolTip()
    assert not win.findChildren(QComboBox), \
        "a Saved-look dropdown reached a pane with nothing to re-render"
    # And it must not be reachable as a launcher job either.
    monkeypatch.setattr(launcher, "_spawn_job", lambda *a, **k: pytest.fail(
        "the screenshot queued an engine run"))
    win._view = _FakeView(_reply(_data_url()))
    win._owner = _Owner()
    win.screenshot()
    assert win._owner.kept


def _baked(viewer_js, payload):
    """A built page the way fb_storm_globe writes one: the viewer, then its
    payload inside the fb-data script tag."""
    return ('<html><script>' + viewer_js + '</script>'
            '<script type="application/json" id="fb-data">' + payload +
            '</script></html>')


def test_a_newer_viewer_is_loaded_rather_than_fed_to_the_old_one(tmp_path):
    """A payload swap replaces the DATA and nothing else, so it must refuse
    a page whose viewer differs from the one already on screen.

    This is not hypothetical. First open shows `existing()`, and on a
    machine with no build for today yet that is the shipped SEED -- a page
    baked the day the installer was cut. Minutes later the real build lands
    and, unguarded, its payload went into the seed's drawing code: live
    advisories, current title card, and an installer-vintage rack. The
    Forecast wind radii row -- which the current rack pushes
    unconditionally -- was simply not on the map.
    """
    if not frostbyte_gui.HAVE_WEBENGINE:
        pytest.skip("no QtWebEngine in this environment")
    old = tmp_path / "seed.html"
    old.write_text(_baked("var RACK = ['radii'];", '{"storms": []}'))
    same = tmp_path / "fresh_same_viewer.html"
    same.write_text(_baked("var RACK = ['radii'];", '{"storms": [1]}'))
    new = tmp_path / "fresh_new_viewer.html"
    new.write_text(_baked("var RACK = ['radii', 'fradii'];",
                          '{"storms": [1]}'))

    ran = []

    class _Page:
        def runJavaScript(self, js, *a):
            ran.append(js)

    class _View:
        def page(self):
            return _Page()

    win = frostbyte_gui.StormGlobeWindow.__new__(
        frostbyte_gui.StormGlobeWindow)
    win._view = _View()
    win._sig = frostbyte_gui.StormGlobeWindow._viewer_sig(str(old))
    assert win._sig, "a baked page gave up no viewer signature"

    # Same viewer, newer weather: the swap is the whole point -- the camera
    # survives the second stage of the build.
    assert win._swap_payload(str(same)) is True
    assert ran and '"storms": [1]' in ran[-1]

    # Different viewer: refused, and the caller navigates instead.
    ran.clear()
    assert win._swap_payload(str(new)) is False
    assert not ran, "new data was poured into the old drawing code"


def test_the_live_viewer_is_remembered_when_a_page_loads(tmp_path):
    """The signature the guard above compares against is taken from the page
    that actually landed -- so it tracks the viewer on screen, not the last
    one built."""
    if not frostbyte_gui.HAVE_WEBENGINE:
        pytest.skip("no QtWebEngine in this environment")
    page = tmp_path / "storm_globe.html"
    page.write_text(_baked("var RACK = ['radii'];", '{"storms": []}'))
    win = frostbyte_gui.StormGlobeWindow.__new__(
        frostbyte_gui.StormGlobeWindow)
    win._sig = None
    win._path = str(page)
    win._timer = type("T", (), {"start": lambda self, ms: None})()
    frostbyte_gui.StormGlobeWindow._load_done(win, True)
    assert win._sig == frostbyte_gui.StormGlobeWindow._viewer_sig(str(page))

    # A load that FAILED leaves nothing to compare against.
    win._sig = None
    frostbyte_gui.StormGlobeWindow._load_done(win, False)
    assert win._sig is None


def test_one_batch_is_never_capped_away(launcher, tmp_path):
    """The cap stops the deck growing without bound ACROSS runs. It does not
    get to decide which of one run's products the reader may see.

    A storm with sixteen products already made is exactly that ask, and the
    cap used to answer it by throwing four of them out -- which is how the
    intensity guidance chart went missing from a Dujuan deck of sixteen."""
    launcher._product_win = None
    launcher._product_popups = []
    win = launcher._product_window()
    paths = []
    for i in range(win.DECK_MAX + 4):
        p_ = tmp_path / f"batch{i:02d}.png"
        p_.write_bytes(b"x")
        paths.append(str(p_))
    launcher._open_product_popup(paths, "one big run")
    assert win.paths() == paths, "the cap ate part of the batch it was handed"
    assert win.jump.count() == len(paths)
    # and the next run brings the deck back down to the cap
    later = tmp_path / "later.png"
    later.write_bytes(b"x")
    launcher._open_product_popup([str(later)], "the run after")
    assert len(win._slides) == win.DECK_MAX
    assert win.paths()[-1] == str(later)
    win.close()


def test_open_what_is_already_made_keeps_the_newest(launcher, monkeypatch,
                                                    tmp_path):
    """storm_products answers newest first, for the button's tooltip. The
    deck reads in save order like any finished run's, so the list is
    reversed on the way in -- and the newest product, which is the one the
    reader just watched finish, is on it."""
    import os
    root = tmp_path / "out"
    launcher._product_win = None
    launcher._product_popups = []
    kinds = ("gefs_tracks", "geps_tracks", "eps_tracks",
             "navgem_ensemble_tracks", "gencast_ensemble_tracks",
             "deepmind_fgn_ensemble_tracks", "fbyt_ensemble_tracks",
             "model_track_guidance", "jtwc_forecast_with_frostbyte_cone",
             "sst_and_ocean_currents", "shear_closeup", "landfall_impacts",
             "landfall_impacts_locations", "tc_dvorak", "tc_ace",
             "model_intensity_guidance_intensity")
    for i, kind in enumerate(kinds):
        p_ = _make(str(root), f"tropical_wpac/20260919/WP242026_{kind}.png")
        os.utime(p_, (1000 + i, 1000 + i))      # the intensity chart is newest
    monkeypatch.setattr(frostbyte_gui.fb_paths, "OUTPUT_DIR", str(root))
    launcher._apply_active_storm("WP242026", "DUJUAN")
    launcher.on_open_storm_products()
    win = launcher._product_win
    names = [os.path.basename(p) for p in win.paths()]
    assert len(names) == len(kinds), names
    assert "intensity" in names[-1], names[-1]
    assert "gefs" in names[0], names[0]
    win.close()
