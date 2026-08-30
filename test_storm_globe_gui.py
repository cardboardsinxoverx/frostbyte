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


# ---------------------------------------------------------------------------
def test_the_storm_globe_has_its_own_button(launcher):
    """A SEPARATE button, not a replacement: the dropdown answers 'what is
    alive' in one click and the map answers 'which of them matters to me'.
    Neither is the authority and using one must never rule out the other."""
    assert hasattr(launcher, "storm_pick_btn"), "the dropdown picker vanished"
    assert hasattr(launcher, "storm_globe_btn")
    assert launcher.storm_globe_btn is not launcher.storm_pick_btn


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

