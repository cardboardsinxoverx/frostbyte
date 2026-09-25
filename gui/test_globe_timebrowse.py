"""The globe's time rail: the mesoanalysis with a past.

WHAT THIS PINS. The Browse view's globe used to know one hour: now. The time
rail steps it back along the hourly ladder through the archived analyses (the
engine's --past machinery: Best series, archived obs, tiers landing on the
hour) and forward again to now — without ever borrowing the live engine:
frames are launcher SUBPROCESS builds, filed by absolute valid hour.

It used to run on past now into the GFS forecast, with a model picker beside
it. Every forecast hour was a minutes-long build, and Evan took them out on
2026-09-16: "get rid of the forecast stuff in the mesoanalysis tab, it takes
too long to work". The forecast is the Products view's model page.

The rules:

  * positions are ABSOLUTE hours, never offsets — "−6 h" names a different
    sky every six hours, and a browse position must not;
  * NOW IS THE WALL — a forward step past the clock lands on the live
    analysis, nothing asks for, builds, finds or plays a future hour, and a
    forecast cut of a now-past hour left on disk does not pass for its
    archive analysis;
  * a parked rail owns the parameter wall: clicking a product browses the
    parked hour, and only ⦿ Now (or a step past the clock) goes back to live;
  * the live overlays (satellite, radar, NWS) are observations of NOW and
    never drape a browsed hour;
  * the background rota's idle hand warms the parked product's neighbors,
    so the next step is a page off disk, not a minutes-long wait.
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

from datetime import timedelta, timezone, datetime      # noqa: E402
from types import SimpleNamespace                       # noqa: E402

import pytest                                           # noqa: E402
from PyQt6.QtWidgets import QApplication, QLabel        # noqa: E402

import fb_mapwin                                        # noqa: E402

app = QApplication.instance() or QApplication(["frostbyte-tests"])

_kept = []


class _WebStub(QLabel):
    """Just enough of a web view for show_globe to run headless: no page()
    (so _swap_payload and _run_js decline politely), inert navigation."""

    def setUrl(self, *_a):
        pass

    def reload(self):
        pass


class _Owner:
    """The launcher's side of the road, as a recorder."""

    def __init__(self):
        self.live = {}          # sub -> live page path
        self.frames = {}        # (sub, stamp) -> frame page path
        self.framelist = []     # [(stamp, path), ...] the ▶ loop reads
        self.finds = []
        self.builds = []

    def _mapwin_web_view(self):
        return _WebStub()

    def _mapwin_globe_product_path(self, sub):
        return self.live.get(sub)

    def _mapwin_globe_frame_path(self, sub, stamp):
        self.finds.append((sub, stamp))
        return self.frames.get((sub, stamp))

    def _mapwin_globe_frame_build(self, sub, stamp, done):
        self.builds.append((sub, stamp, done))

    def _mapwin_globe_frame_list(self, sub):
        return list(self.framelist)


def _btn(sub="wind300", label="300 mb Wind"):
    return SimpleNamespace(subcommand=sub, text=lambda: label)


@pytest.fixture()
def panel(monkeypatch):
    p = fb_mapwin.MesoPanel(None, lambda *a, **k: None, lambda *a, **k: None)
    p._owner = _Owner()
    monkeypatch.setattr(p, "_checked", lambda: _btn())
    _kept.append(p)
    yield p
    p._globe_when = None


def _base1():
    return datetime.now(timezone.utc).replace(minute=0, second=0,
                                              microsecond=0)


def _base6():
    now = _base1()
    return now.replace(hour=(now.hour // 6) * 6)


def _stamp(t):
    return t.strftime("%Y%m%d%H")


def _launcher():
    """The launcher's frame helpers need nothing from the window but the
    archive test, which is a staticmethod — so a namespace stands in."""
    import frostbyte_gui as G
    return G, SimpleNamespace(
        _globe_frame_is_archive=G.WeatherLauncherApp._globe_frame_is_archive)


# --- the rail itself -------------------------------------------------------
def test_the_rail_rides_the_globe_panes_own_chrome(panel):
    """The buttons live on the pane's bar, built with it — and a fresh pane
    opens saying it is live, with nowhere forward to step to."""
    assert panel.show_globe("some_page.html")
    for name in ("globe_time_back_day", "globe_time_back", "globe_time_now",
                 "globe_time_fwd", "globe_time_fwd_day", "globe_time_play",
                 "globe_time_speed"):
        assert getattr(panel, name, None) is not None, f"no {name} button"
    assert panel._globe_time_lab.text() == "⦿ live analysis"
    assert not panel.globe_time_fwd.isEnabled(), \
        "live is the newest hour there is: ► has nowhere to go"
    assert not panel.globe_time_fwd_day.isEnabled()
    # ▶ wears the satellite player's own glyph grammar: play in the middle,
    # ◄/► the steps — and it flips to ⏸ while running
    assert panel.globe_time_play.text() == "▶"
    panel._globe_play_toggle()
    try:
        assert panel.globe_time_play.text() == "⏸"
    finally:
        panel._globe_play_stop()
    assert panel.globe_time_play.text() == "▶"


def test_parking_the_rail_arms_the_forward_buttons(panel, monkeypatch):
    monkeypatch.setattr(panel, "_swap_payload", lambda p: False)
    assert panel.show_globe("some_page.html")
    monkeypatch.setattr(panel, "show_globe", lambda p: True)
    panel._globe_step(-1)
    assert panel._globe_when is not None
    assert panel.globe_time_fwd.isEnabled()
    assert panel.globe_time_fwd_day.isEnabled()
    panel._owner.live["wind300"] = "live.html"
    panel._globe_now()
    assert not panel.globe_time_fwd.isEnabled()


def test_positions_are_absolute_hours(panel, monkeypatch):
    """Stepping back from live lands on the previous top of the hour — the
    grid is HOURLY — an absolute hour, asked of the launcher by its stamp."""
    shown = []
    monkeypatch.setattr(panel, "show_globe", lambda p: shown.append(p) or True)
    target = _base1() - timedelta(hours=1)
    panel._owner.frames[("wind300", _stamp(target))] = "f.html"
    panel._globe_step(-1)
    assert panel._globe_when == target
    assert panel._owner.finds[-1] == ("wind300", _stamp(target))
    assert shown == ["f.html"], "a built frame must show straight off disk"
    # ...and the next step walks on from the PARKED hour, not from now
    target2 = target - timedelta(hours=1)
    panel._owner.frames[("wind300", _stamp(target2))] = "g.html"
    panel._globe_step(-1)
    assert panel._globe_when == target2


def test_a_parcel_product_steps_through_to_its_own_rungs(panel, monkeypatch):
    """sbcape cannot wear an off-grid hour (the isobaric stack is
    3-hourly), so ► steps THROUGH the refused hours to the next rung its
    family serves — one click, not three refusals. Parked far enough back
    that the next rung is still the archive."""
    monkeypatch.setattr(panel, "_checked",
                        lambda: _btn("sbcape", "Surface CAPE"))
    monkeypatch.setattr(panel, "show_globe", lambda p: True)
    on_grid = _base1() - timedelta(hours=_base1().hour % 3 + 6)
    panel._globe_when = on_grid
    panel._globe_step(1)
    assert panel._globe_when == on_grid + timedelta(hours=3), \
        "► from a 3-hourly rung must land on the NEXT 3-hourly rung"
    panel._globe_step(-1)
    assert panel._globe_when == on_grid, \
        "◄ must walk back through the refused hours the same way"
    # a directionless ask (a product click at a parked off-grid hour) is
    # refused in words instead of silently moved
    panel._globe_when = on_grid + timedelta(hours=1)
    panel._globe_go(panel._globe_when)
    assert "3-hourly" in panel.status.text()


def test_a_missing_frame_builds_and_lands_only_if_still_wanted(
        panel, monkeypatch):
    shown = []
    monkeypatch.setattr(panel, "show_globe", lambda p: shown.append(p) or True)
    panel._globe_step(-6)
    assert not shown, "nothing on disk, nothing to show yet"
    sub, stamp, done = panel._owner.builds[-1]
    assert sub == "wind300"
    assert "Building" in panel.status.text()
    # the rail moved on before the frame landed: stay quiet
    parked = panel._globe_when
    panel._globe_when = parked - timedelta(hours=6)
    done("late.html", "")
    assert not shown, "a frame for an hour the rail left must not swap in"
    # parked where it was asked: land it
    panel._globe_when = parked
    done("frame.html", "")
    assert shown == ["frame.html"]


def test_a_parked_rail_owns_the_parameter_wall(panel, monkeypatch):
    """Clicking another product while browsing shows THAT product at the
    parked hour — never the live page under an archived title."""
    shown = []
    monkeypatch.setattr(panel, "show_globe", lambda p: shown.append(p) or True)
    target = _base6() - timedelta(hours=12)
    panel._globe_when = target
    stamp = _stamp(target)
    panel._owner.frames[("temp850", stamp)] = "t850.html"
    assert panel._globe_click(_btn("temp850", "850 mb Temperature")) is True
    assert panel._owner.finds[-1] == ("temp850", stamp)
    assert shown == ["t850.html"]
    assert panel._globe_when == target, "a product click must not move time"


def test_now_returns_to_the_live_road(panel, monkeypatch):
    shown = []
    monkeypatch.setattr(panel, "show_globe", lambda p: shown.append(p) or True)
    panel._globe_when = _base6() - timedelta(hours=6)
    panel._owner.live["wind300"] = "live.html"
    panel._globe_now()
    assert panel._globe_when is None
    assert shown == ["live.html"]
    if getattr(panel, "_globe_time_lab", None) is not None:
        assert panel._globe_time_lab.text() == "⦿ live analysis"


def test_hours_behind_the_archive_are_refused(panel):
    before = panel._globe_when
    past_h = panel._globe_past_limit_h()
    panel._globe_step(-(past_h + 48))
    assert panel._globe_when == before, "a refused step must not move time"
    assert "archive window" in panel.status.text()


# --- now is the wall -------------------------------------------------------
def test_forward_from_live_goes_nowhere_and_says_where_the_forecast_is(
        panel, monkeypatch):
    monkeypatch.setattr(panel, "show_globe", lambda p: True)
    for hours in (1, 24):
        panel._globe_step(hours)
        assert panel._globe_when is None
        assert panel._owner.builds == [] and panel._owner.finds == []
        assert "Products" in panel.status.text()


def test_stepping_forward_walks_back_to_now_and_stops_there(
        panel, monkeypatch):
    """► from the newest archived hour, and ⏭ from anywhere inside a day of
    now, land on the live analysis — never on an hour past the clock."""
    shown = []
    monkeypatch.setattr(panel, "show_globe", lambda p: shown.append(p) or True)
    panel._owner.live["wind300"] = "live.html"
    top = _base1()                              # this hour: already begun
    panel._globe_when = top - timedelta(hours=1)
    panel._globe_step(1)
    assert panel._globe_when == top, \
        "the top of this hour has happened — it is the archive's newest"
    panel._globe_step(1)
    assert panel._globe_when is None, "a step past the clock goes live"
    assert shown[-1] == "live.html"
    panel._globe_when = top - timedelta(hours=5)
    panel._globe_step(24)
    assert panel._globe_when is None, "⏭ past the clock goes live too"
    now = _stamp(datetime.now(timezone.utc))
    assert all(stamp <= now for _sub, stamp in panel._owner.finds)
    assert all(stamp <= now for _sub, stamp, _d in panel._owner.builds), \
        "a future hour reached the frame builder"


def test_a_future_hour_is_refused_not_built(panel, monkeypatch):
    monkeypatch.setattr(panel, "show_globe", lambda p: True)
    panel._globe_go(_base1() + timedelta(hours=6))
    assert panel._globe_when is None
    assert panel._owner.builds == [] and panel._owner.finds == []
    assert "has not happened yet" in panel.status.text()


def test_the_launcher_refuses_to_build_a_future_frame():
    """The last door: even asked directly, the frame builder spawns
    nothing for an hour that has not happened."""
    G, _self = _launcher()
    got = []
    fut = _stamp(_base1() + timedelta(hours=3))
    G.WeatherLauncherApp._mapwin_globe_frame_build(
        SimpleNamespace(), "wind300", fut, lambda p, err: got.append((p, err)))
    assert got and got[0][0] == "" and "not happened" in got[0][1]


def test_there_is_no_model_picker():
    """The Browse view's frames are the blend — the mesoanalysis itself.
    GFS and ECMWF are picked on the Products view's model page."""
    assert not hasattr(fb_mapwin, "GLOBE_MODELS")
    p = fb_mapwin.MesoPanel(None, lambda *a, **k: None, lambda *a, **k: None)
    _kept.append(p)
    for name in ("model_rows", "_globe_model", "_globe_model_pick"):
        assert not hasattr(p, name), f"{name} is back"


# --- honesty at another hour ----------------------------------------------
def test_live_overlays_never_drape_a_browsed_hour(panel):
    """The satellite/radar/NWS bundle is the sky of NOW. A parked rail takes
    no bundle, and pushes every layer OFF whatever the switches say."""
    panel._globe_when = _base6() - timedelta(hours=6)
    panel._owner.globe_overlay_json = lambda: '{"sat": "bundle"}'
    assert panel._push_globe_overlay() is False
    js = []
    panel._run_js = lambda code, cb=None: js.append(code) or True
    panel.globe_sat.setChecked(True)
    try:
        panel._push_globe_overlay_layers()
        assert js, "the layer flags were never pushed"
        assert all("true" not in line for line in js), \
            "a live overlay layer stayed on over a browsed hour"
    finally:
        panel.globe_sat.setChecked(False)


def test_the_rota_warms_the_parked_products_neighbors(panel, monkeypatch):
    assert panel.globe_frames_wanted() == (), \
        "a live rail must not spend background builds on frames"
    target = _base6() - timedelta(hours=6)
    panel._globe_when = target
    want = panel.globe_frames_wanted()
    assert {sub for sub, _s in want} == {"wind300"}
    assert {s for _sub, s in want} == {
        _stamp(target + timedelta(hours=1)),
        _stamp(target - timedelta(hours=1))}, \
        "the hourly grid warms the HOURLY neighbors"
    # a parcel product's neighbors are its own rungs: the next 3-hourly
    # hour out in each direction, never an hour its family refuses
    monkeypatch.setattr(panel, "_checked",
                        lambda: _btn("sbcape", "Surface CAPE"))
    want = panel.globe_frames_wanted()
    assert {s for _sub, s in want} == {
        _stamp(target + timedelta(hours=3)),
        _stamp(target - timedelta(hours=3))}


def test_the_rota_never_warms_an_hour_past_the_clock(panel):
    """Parked on the newest archived hour, the only neighbor worth a build
    is the one behind it: the one ahead is a forecast frame."""
    top = _base1()
    panel._globe_when = top
    assert [s for _sub, s in panel.globe_frames_wanted()] == \
        [_stamp(top - timedelta(hours=1))]


def test_the_rota_unpacks_the_want_as_pairs():
    """The launcher side of globe_frames_wanted: (subcommand, stamp) pairs,
    the first missing one built, the rest left for the next idle tick."""
    import frostbyte_gui as G
    built = []
    have = {("wind300", "2026091510")}
    self = SimpleNamespace(
        _mapwin_globe_frame_path=lambda sub, stamp: (
            "on-disk.html" if (sub, stamp) in have else None),
        _mapwin_globe_frame_build=lambda sub, stamp, done: built.append(
            (sub, stamp)))
    panel = SimpleNamespace(globe_frames_wanted=lambda: (
        ("wind300", "2026091510"), ("wind300", "2026091509"),
        ("wind300", "2026091508")))
    G.WeatherLauncherApp._globe_auto_frames(self, panel)
    assert built == [("wind300", "2026091509")]


# --- the launcher's frame files -------------------------------------------
def test_frame_lookup_answers_for_the_archive_only(tmp_path, monkeypatch):
    """A frame file answers only for its own hour, and only as that hour's
    ARCHIVE analysis: an archive frame is history and never expires, while
    a future frame — or a forecast cut of an hour that has since passed,
    left on disk from when the rail went forward — never answers at all."""
    import fb_paths
    G, self = _launcher()
    monkeypatch.setattr(G, "PREVIEW_ROOT", str(tmp_path))
    monkeypatch.setattr(fb_paths, "OUTPUT_DIR", str(tmp_path / "out"))
    fan = tmp_path / "globe" / "20260906" / "fan"
    fan.mkdir(parents=True)
    look = G.WeatherLauncherApp._mapwin_globe_frame_path
    clock = __import__("time").time()

    past = _base1() - timedelta(hours=24)
    fut = past + timedelta(hours=48)
    cut = _base1() - timedelta(hours=6)

    p_arch = fan / f"global_300mb_v{_stamp(past)}.html"
    p_arch.write_text("x")
    os.utime(p_arch, (clock - 8 * 3600,) * 2)       # written after its hour
    p_fut = fan / f"global_300mb_v{_stamp(fut)}.html"
    p_fut.write_text("x")
    p_cut = fan / f"global_300mb_v{_stamp(cut)}.html"
    p_cut.write_text("x")
    os.utime(p_cut, (clock - 20 * 3600,) * 2)       # written BEFORE its hour

    assert look(self, "wind300", _stamp(past)) == str(p_arch), \
        "an archive frame is history and must keep answering"
    assert look(self, "wind300", _stamp(fut)) is None, \
        "a future hour's frame is a forecast, and must not answer"
    assert look(self, "wind300", _stamp(cut)) is None, \
        "a forecast cut of a now-past hour is not its archive analysis"
    assert look(self, "wind300", "2026010100") is None, \
        "an hour with no file must come back buildable, not borrowed"
    assert look(self, "mslp", _stamp(past)) is None, \
        "a frame must never answer for another product"


def test_the_frame_files_hide_from_the_live_lookups(tmp_path, monkeypatch):
    """fan/ exists so browsing yesterday can never pass for the newest
    build: the live product lookup and 🧵 Last's glob both look one level
    up and must not see it."""
    import fb_paths
    import frostbyte_gui as G
    monkeypatch.setattr(G, "PREVIEW_ROOT", str(tmp_path))
    monkeypatch.setattr(fb_paths, "OUTPUT_DIR", str(tmp_path / "out"))
    monkeypatch.setattr(G, "SEED_GLOBE_DIR", str(tmp_path / "seed"))
    fan = tmp_path / "globe" / "20260906" / "fan"
    fan.mkdir(parents=True)
    (fan / "global_300mb_v2026090512.html").write_text("x")
    self = SimpleNamespace()
    assert G.WeatherLauncherApp._mapwin_globe_product_path(
        self, "wind300") is None or "fan" not in str(
        G.WeatherLauncherApp._mapwin_globe_product_path(self, "wind300"))
    newest = G.WeatherLauncherApp._mapwin_globe_newest(self)
    assert newest is None or "fan" not in str(newest)


# --- ▶ loop playback -------------------------------------------------------
def _stamps(*hours_ago):
    base = _base6()
    return [_stamp(base - timedelta(hours=h)) for h in hours_ago]


def test_play_flips_the_built_frames_in_valid_order_and_wraps(
        panel, monkeypatch):
    shown = []
    monkeypatch.setattr(panel, "show_globe", lambda p: shown.append(p) or True)
    s18, s12, s6 = _stamps(18, 12, 6)
    # handed out of order on purpose: the loop plays VALID order, not disk
    panel._owner.framelist = [(s6, "c.html"), (s18, "a.html"),
                              (s12, "b.html")]
    panel._globe_play_toggle()          # arms and flips to the oldest now
    assert panel._globe_playing
    assert shown == ["a.html"]
    assert _stamp(panel._globe_when) == s18
    panel._globe_play_tick()
    panel._globe_play_tick()
    assert shown == ["a.html", "b.html", "c.html"]
    panel._globe_play_tick()            # ...and the lap wraps
    assert shown[-1] == "a.html"
    panel._globe_play_stop()


def test_the_loop_never_plays_an_hour_past_the_clock(panel, monkeypatch):
    """Whatever the disk hands over, a stamp ahead of now is a forecast
    frame and stays out of the lap."""
    shown = []
    monkeypatch.setattr(panel, "show_globe", lambda p: shown.append(p) or True)
    s12, s6 = _stamps(12, 6)
    ahead = _stamp(_base1() + timedelta(hours=6))
    panel._owner.framelist = [(s12, "a.html"), (s6, "b.html"),
                              (ahead, "forecast.html")]
    panel._globe_play_toggle()
    for _ in range(5):
        panel._globe_play_tick()
    panel._globe_play_stop()
    assert "forecast.html" not in shown
    assert set(shown) == {"a.html", "b.html"}


def test_the_player_is_a_consumer_never_a_builder(panel, monkeypatch):
    """▶ arms the WANT and flips what exists; the rota does the building.
    Playing must never reach the frame builder itself — not even with
    nothing on disk to flip."""
    monkeypatch.setattr(panel, "show_globe", lambda p: True)
    panel._globe_play_toggle()          # empty disk: armed, holding
    panel._globe_play_tick()
    s6 = _stamps(6)[0]
    panel._owner.framelist = [(s6, "f.html")]
    panel._globe_play_tick()            # one frame: shows it, then holds
    panel._globe_play_tick()
    assert panel._owner.builds == [], \
        "the player produced — builds belong to the rota's want list"
    panel._globe_play_stop()


def test_a_frame_landing_mid_lap_joins_the_loop(panel, monkeypatch):
    """The list is re-read from disk every flip — that is what lets the
    rota's freshly built hour appear in the running loop."""
    shown = []
    monkeypatch.setattr(panel, "show_globe", lambda p: shown.append(p) or True)
    s12, s6 = _stamps(12, 6)
    panel._owner.framelist = [(s12, "a.html"), (s6, "b.html")]
    panel._globe_play_toggle()
    panel._globe_play_tick()
    assert shown == ["a.html", "b.html"]
    s18 = _stamps(18)[0]
    panel._owner.framelist.append((s18, "new.html"))
    panel._globe_play_tick()            # wrap lands on the NEW oldest hour
    assert shown[-1] == "new.html"
    panel._globe_play_stop()


def test_deliberate_navigation_stops_the_loop(panel, monkeypatch):
    monkeypatch.setattr(panel, "show_globe", lambda p: True)
    panel._owner.framelist = [(s, f"{s}.html") for s in _stamps(12, 6)]
    panel._globe_play_toggle()
    assert panel._globe_playing
    panel._globe_step(-6)               # manual control wins the timer
    assert not panel._globe_playing
    panel._globe_play_toggle()
    assert panel._globe_playing
    panel._globe_now()                  # ⦿ Now stops it too
    assert not panel._globe_playing
    assert panel._globe_when is None


def test_playing_widens_the_want_to_the_last_day(panel, monkeypatch):
    """Parked wants two neighbors; PLAYING wants the whole last day — every
    third hour first, newest first, then the hours between — so at about two
    minutes a frame the loop spans the day early and gains frame rate after.
    Not one rung of it past the clock."""
    monkeypatch.setattr(panel, "show_globe", lambda p: True)
    panel._globe_play_toggle()
    try:
        want = panel.globe_frames_wanted()
        assert {sub for sub, _s in want} == {"wind300"}
        base = _base1()
        order = ([h for h in range(0, 25) if h % 3 == 0]
                 + [h for h in range(0, 25) if h % 3])
        expect = [_stamp(base - timedelta(hours=h)) for h in order]
        assert [s for _sub, s in want] == expect, \
            "the loop window is this hour and the 24 before it, 3-hourly first"
    finally:
        panel._globe_play_stop()
    # ...and stopping (still parked from the flip) narrows it back down
    if panel._globe_when is not None:
        assert len(panel.globe_frames_wanted()) <= 2


def _loop_launcher(want, have=(), budget=False):
    """A launcher stand-in for the ▶ loop's builder: a want list, the frames
    on disk, a lane budget that refuses unless told otherwise, and a frame
    slot that records each build and hands back its done-callback."""
    import frostbyte_gui as G
    self = SimpleNamespace(_globe_frame_proc=None, builds=[])
    self._mapwin_globe_frame_path = lambda sub, stamp: (
        "on-disk.html" if (sub, stamp) in have else None)
    self._mapwin_globe_frame_build = lambda sub, stamp, done: \
        self.builds.append((sub, stamp, done))
    self._globe_auto_frames = lambda p, carried=False: \
        G.WeatherLauncherApp._globe_auto_frames(self, p, carried)
    self._globe_loop_frames = lambda p: \
        G.WeatherLauncherApp._globe_loop_frames(self, p)
    panel = SimpleNamespace(_globe_playing=True,
                            globe_frames_wanted=lambda: tuple(want))
    return G, self, panel


def test_play_builds_past_the_budget_and_chains(monkeypatch):
    """▶ is a reader's ask. The loop used to be built only by the refresh
    rota's idle hand, and that rota is never idle, so the loop never had a
    frame. A playing panel builds its first missing hour even when the lane
    budget says no, and each landing starts the next at once."""
    want = [("wind300", "2026091512"), ("wind300", "2026091509"),
            ("wind300", "2026091506")]
    have = {want[0]}
    G, self, panel = _loop_launcher(want, have=have)
    monkeypatch.setattr(G, "_may_start_lane", lambda **_k: False)
    later = []
    monkeypatch.setattr(G.QTimer, "singleShot",
                        lambda _ms, fn: later.append(fn))
    self._globe_loop_frames(panel)
    assert [b[:2] for b in self.builds] == [want[1]], \
        "a busy machine held the loop back, or it rebuilt an hour on disk"
    have.add(want[1])
    self.builds[-1][2]("built.html", "")        # the hour lands...
    assert later, "a landing did not queue the next hour"
    later.pop()()
    assert [b[:2] for b in self.builds] == [want[1], want[2]]
    # ...and a stopped loop builds nothing more
    panel._globe_playing = False
    self._globe_loop_frames(panel)
    assert len(self.builds) == 2


def test_a_failed_loop_hour_sits_out_a_cooldown(monkeypatch):
    """One hour the archive cannot serve must not be rebuilt back to back
    forever: the chain moves on to the next hour and leaves it alone."""
    want = [("wind300", "2026091512"), ("wind300", "2026091509")]
    G, self, panel = _loop_launcher(want)
    later = []
    monkeypatch.setattr(G.QTimer, "singleShot",
                        lambda _ms, fn: later.append(fn))
    self._globe_loop_frames(panel)
    self.builds[-1][2]("", "behind the archive window")
    later.pop()()
    assert [b[:2] for b in self.builds] == want


def test_the_parked_warm_still_asks_the_budget(monkeypatch):
    """Only ▶ is carried. The parked neighbors are the rota's idle hand,
    nobody asked for them, and a refused budget leaves them unbuilt."""
    G, self, panel = _loop_launcher([("wind300", "2026091512")])
    monkeypatch.setattr(G, "_may_start_lane", lambda **_k: False)
    self._globe_auto_frames(panel)
    assert self.builds == []


def test_the_loop_builds_with_auto_off(monkeypatch):
    """🔁 Auto governs the live refresh. It must not stop a loop someone
    pressed ▶ on."""
    import frostbyte_gui as G
    want = [("wind300", "2026091512")]
    _G, self, panel = _loop_launcher(want)
    panel.globe_auto = SimpleNamespace(isChecked=lambda: False)
    self._meso = panel
    G.WeatherLauncherApp._globe_auto_tick(self)
    assert [b[:2] for b in self.builds] == want


def test_the_loop_reads_the_fan_stamp_ordered(tmp_path, monkeypatch):
    """The launcher's set list: every fan/ frame of the product across the
    dated folders, one per stamp (newest mtime wins), sorted by hour — the
    blend's own frames only, and the archive only."""
    import fb_paths
    G, self = _launcher()
    monkeypatch.setattr(G, "PREVIEW_ROOT", str(tmp_path))
    monkeypatch.setattr(fb_paths, "OUTPUT_DIR", str(tmp_path / "out"))
    d1 = tmp_path / "globe" / "20260905" / "fan"
    d2 = tmp_path / "globe" / "20260906" / "fan"
    d1.mkdir(parents=True)
    d2.mkdir(parents=True)
    clock = __import__("time").time()
    old = clock - 8 * 3600
    (d1 / "global_300mb_v2026090512.html").write_text("older copy")
    os.utime(d1 / "global_300mb_v2026090512.html", (old, old))
    (d2 / "global_300mb_v2026090512.html").write_text("newer re-cut")
    (d1 / "global_300mb_v2026090418.html").write_text("x")
    fut = _base1() + timedelta(hours=24)
    (d2 / f"global_300mb_v{_stamp(fut)}.html").write_text("a forecast")
    cut = _base1() - timedelta(hours=6)
    p_cut = d2 / f"global_300mb_v{_stamp(cut)}.html"
    p_cut.write_text("a forecast cut before its hour came")
    os.utime(p_cut, (clock - 20 * 3600,) * 2)
    (d2 / "global_300mb_v2026090512_gfs.html").write_text("old GFS pick")
    (d2 / "global_300mb_v2026090512_ec.html").write_text("old ECMWF pick")
    (d2 / "global_temp850_v2026090512.html").write_text("other product")
    (d2 / "global_300mb.html").write_text("the live page, not a frame")

    got = G.WeatherLauncherApp._mapwin_globe_frame_list(self, "wind300")
    stamps = [s for s, _p in got]
    assert stamps == ["2026090418", "2026090512"], stamps
    assert dict(got)["2026090512"] == \
        str(d2 / "global_300mb_v2026090512.html"), \
        "the newest re-cut of an hour must win the loop"
