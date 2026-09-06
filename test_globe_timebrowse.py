"""The globe's time rail: the mesoanalysis with a past and a future.

WHAT THIS PINS. The Browse view's globe used to know one hour: now. The time
rail steps it along the synoptic ladder — back through the archived analyses
(the engine's --past machinery: Best series, archived obs, tiers landing on
the hour), forward through the GFS forecast — without ever borrowing the live
engine: frames are launcher SUBPROCESS builds, filed by absolute valid hour.

The rules:

  * positions are ABSOLUTE hours, never offsets — "−6 h" names a different
    sky every six hours, and a browse position must not;
  * a parked rail owns the parameter wall: clicking a product browses the
    parked hour, and only ⦿ Now snaps the clock back to live;
  * the live overlays (satellite, radar, NWS) are observations of NOW and
    never drape a browsed hour;
  * the background rota's idle hand warms the parked product's neighbors,
    so the next step is a page off disk, not a minutes-long wait.
"""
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

    def _mapwin_globe_frame_path(self, sub, stamp, model="blend"):
        self.finds.append((sub, stamp, model))
        return self.frames.get((sub, stamp))

    def _mapwin_globe_frame_build(self, sub, stamp, done, model="blend"):
        self.builds.append((sub, stamp, done, model))

    def _mapwin_globe_frame_list(self, sub, model="blend"):
        return list(self.framelist.get(model, [])
                    if isinstance(self.framelist, dict) else self.framelist)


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


# --- the rail itself -------------------------------------------------------
def test_the_rail_rides_the_globe_panes_own_chrome(panel):
    """The buttons live on the pane's bar, built with it — and a fresh pane
    opens saying it is live."""
    assert panel.show_globe("some_page.html")
    for name in ("globe_time_back_day", "globe_time_back", "globe_time_now",
                 "globe_time_fwd", "globe_time_fwd_day", "globe_time_play",
                 "globe_time_speed"):
        assert getattr(panel, name, None) is not None, f"no {name} button"
    assert panel._globe_time_lab.text() == "⦿ live analysis"
    # ▶ wears the forecast player's own glyph grammar: play in the middle,
    # ◄/► the steps — and it flips to ⏸ while running
    assert panel.globe_time_play.text() == "▶"
    panel._globe_play_toggle()
    try:
        assert panel.globe_time_play.text() == "⏸"
    finally:
        panel._globe_play_stop()
    assert panel.globe_time_play.text() == "▶"


def test_positions_are_absolute_hours(panel, monkeypatch):
    """Stepping back from live lands on the previous top of the hour — the
    grid is HOURLY now — an absolute hour, asked of the launcher by its
    stamp."""
    shown = []
    monkeypatch.setattr(panel, "show_globe", lambda p: shown.append(p) or True)
    target = _base1() - timedelta(hours=1)
    panel._owner.frames[("wind300", target.strftime("%Y%m%d%H"))] = "f.html"
    panel._globe_step(-1)
    assert panel._globe_when == target
    assert panel._owner.finds[-1] == ("wind300",
                                      target.strftime("%Y%m%d%H"), "blend")
    assert shown == ["f.html"], "a built frame must show straight off disk"
    # ...and the next step walks on from the PARKED hour, not from now
    target2 = target - timedelta(hours=1)
    panel._owner.frames[("wind300", target2.strftime("%Y%m%d%H"))] = "g.html"
    panel._globe_step(-1)
    assert panel._globe_when == target2


def test_a_parcel_product_steps_through_to_its_own_rungs(panel, monkeypatch):
    """sbcape cannot wear an off-grid hour (the isobaric stack is
    3-hourly), so ► steps THROUGH the refused hours to the next rung its
    family serves — one click, not three refusals."""
    monkeypatch.setattr(panel, "_checked",
                        lambda: _btn("sbcape", "Surface CAPE"))
    monkeypatch.setattr(panel, "show_globe", lambda p: True)
    on_grid = _base1() - timedelta(hours=_base1().hour % 3)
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
    panel._globe_step(6)
    assert not shown, "nothing on disk, nothing to show yet"
    sub, stamp, done, model = panel._owner.builds[-1]
    assert sub == "wind300"
    assert "Building" in panel.status.text()
    # the rail moved on before the frame landed: stay quiet
    parked = panel._globe_when
    panel._globe_when = parked + timedelta(hours=6)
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
    stamp = target.strftime("%Y%m%d%H")
    panel._owner.frames[("temp850", stamp)] = "t850.html"
    assert panel._globe_click(_btn("temp850", "850 mb Temperature")) is True
    assert panel._owner.finds[-1] == ("temp850", stamp, "blend")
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


def test_hours_the_feeds_cannot_serve_are_refused(panel):
    before = panel._globe_when
    past_h, fut_h = panel._globe_time_limits()
    panel._globe_step(-(past_h + 48))
    assert panel._globe_when == before, "a refused step must not move time"
    assert "archive window" in panel.status.text()
    panel._globe_step(fut_h + 48)
    assert panel._globe_when == before
    assert "horizon" in panel.status.text()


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
    stamps = {s for _sub, s, _m in want}
    assert {sub for sub, _s, _m in want} == {"wind300"}
    assert {m for _sub, _s, m in want} == {"blend"}
    assert stamps == {(target + timedelta(hours=1)).strftime("%Y%m%d%H"),
                      (target - timedelta(hours=1)).strftime("%Y%m%d%H")}, \
        "the hourly grid warms the HOURLY neighbors"
    # a parcel product's neighbors are its own rungs: the next 3-hourly
    # hour out in each direction, never an hour its family refuses
    monkeypatch.setattr(panel, "_checked",
                        lambda: _btn("sbcape", "Surface CAPE"))
    want = panel.globe_frames_wanted()
    assert {s for _sub, s, _m in want} == {
        (target + timedelta(hours=3)).strftime("%Y%m%d%H"),
        (target - timedelta(hours=3)).strftime("%Y%m%d%H")}


# --- the launcher's frame files -------------------------------------------
def test_frame_lookup_is_absolute_and_future_frames_go_stale(
        tmp_path, monkeypatch):
    """A frame file answers only for its own hour; a FORECAST frame older
    than the freshness window is passed over (the next cycle deserves a
    re-cut), while an archive frame is history and never expires."""
    import fb_paths
    import frostbyte_gui as G
    monkeypatch.setattr(G, "PREVIEW_ROOT", str(tmp_path))
    monkeypatch.setattr(fb_paths, "OUTPUT_DIR", str(tmp_path / "out"))
    fan = tmp_path / "globe" / "20260906" / "fan"
    fan.mkdir(parents=True)
    self = SimpleNamespace(
        GLOBE_FRAME_FRESH_S=G.WeatherLauncherApp.GLOBE_FRAME_FRESH_S)
    look = G.WeatherLauncherApp._mapwin_globe_frame_path

    past = (datetime.now(timezone.utc) - timedelta(hours=24))
    past = past.replace(minute=0, second=0, microsecond=0)
    fut = past + timedelta(hours=48)
    old = __import__("time").time() - 8 * 3600

    p_arch = fan / f"global_300mb_v{past:%Y%m%d%H}.html"
    p_arch.write_text("x")
    os.utime(p_arch, (old, old))
    p_fut = fan / f"global_300mb_v{fut:%Y%m%d%H}.html"
    p_fut.write_text("x")
    os.utime(p_fut, (old, old))

    assert look(self, "wind300", f"{past:%Y%m%d%H}") == str(p_arch), \
        "an archive frame is history and must keep answering"
    assert look(self, "wind300", f"{fut:%Y%m%d%H}") is None, \
        "a forecast frame cut from a retired run must not answer"
    assert look(self, "wind300", "2026010100") is None, \
        "an hour with no file must come back buildable, not borrowed"
    assert look(self, "mslp", f"{past:%Y%m%d%H}") is None, \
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
    self = SimpleNamespace(
        GLOBE_FRAME_FRESH_S=G.WeatherLauncherApp.GLOBE_FRAME_FRESH_S)
    assert G.WeatherLauncherApp._mapwin_globe_product_path(
        self, "wind300") is None or "fan" not in str(
        G.WeatherLauncherApp._mapwin_globe_product_path(self, "wind300"))
    newest = G.WeatherLauncherApp._mapwin_globe_newest(self)
    assert newest is None or "fan" not in str(newest)


# --- ▶ loop playback -------------------------------------------------------
def _stamps(*hours_ago):
    base = _base6()
    return [(base - timedelta(hours=h)).strftime("%Y%m%d%H")
            for h in hours_ago]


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
    assert panel._globe_when.strftime("%Y%m%d%H") == s18
    panel._globe_play_tick()
    panel._globe_play_tick()
    assert shown == ["a.html", "b.html", "c.html"]
    panel._globe_play_tick()            # ...and the lap wraps
    assert shown[-1] == "a.html"
    panel._globe_play_stop()


def test_the_player_is_a_consumer_never_a_builder(panel, monkeypatch):
    """The forecast bar's contract, kept: ▶ arms the WANT and flips what
    exists; the rota does the building. Playing must never reach the frame
    builder itself — not even with nothing on disk to flip."""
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


def test_playing_widens_the_want_to_the_loop_window(panel, monkeypatch):
    """Parked wants two neighbors; PLAYING wants the whole −24…+24 sweep,
    nearest hours first, so the rota grows the loop from the middle out."""
    monkeypatch.setattr(panel, "show_globe", lambda p: True)
    panel._globe_play_toggle()
    try:
        want = panel.globe_frames_wanted()
        assert {sub for sub, _s, _m in want} == {"wind300"}
        base = _base1()
        expect = {(base + timedelta(hours=h)).strftime("%Y%m%d%H")
                  for h in range(-24, 25)}
        assert {s for _sub, s, _m in want} == expect
        assert len(want) == 49, "the hourly loop window is 49 rungs"
        # nearest to now first — the top of this hour or the next one,
        # depending where inside the hour now sits
        now = datetime.now(timezone.utc)
        rungs = [base + timedelta(hours=h) for h in range(-24, 25)]
        nearest = min(rungs, key=lambda t: abs((t - now).total_seconds()))
        assert want[0][1] == nearest.strftime("%Y%m%d%H")
    finally:
        panel._globe_play_stop()
    # ...and stopping (still parked from the flip) narrows it back down
    if panel._globe_when is not None:
        assert len(panel.globe_frames_wanted()) <= 2


def test_the_loop_reads_the_fan_stamp_ordered(tmp_path, monkeypatch):
    """The launcher's set list: every fan/ frame of the product across the
    dated folders, one per stamp (newest mtime wins), sorted by hour —
    and LOOSER than the step lookup on purpose: a stale forecast frame
    still plays while the rota re-cuts it."""
    import fb_paths
    import frostbyte_gui as G
    monkeypatch.setattr(G, "PREVIEW_ROOT", str(tmp_path))
    monkeypatch.setattr(fb_paths, "OUTPUT_DIR", str(tmp_path / "out"))
    d1 = tmp_path / "globe" / "20260905" / "fan"
    d2 = tmp_path / "globe" / "20260906" / "fan"
    d1.mkdir(parents=True)
    d2.mkdir(parents=True)
    old = __import__("time").time() - 8 * 3600
    (d1 / "global_300mb_v2026090512.html").write_text("stale copy")
    os.utime(d1 / "global_300mb_v2026090512.html", (old, old))
    (d2 / "global_300mb_v2026090512.html").write_text("fresh re-cut")
    (d1 / "global_300mb_v2026090418.html").write_text("x")
    fut = (datetime.now(timezone.utc) + timedelta(hours=24))
    p_fut = d2 / f"global_300mb_v{fut:%Y%m%d%H}.html"
    p_fut.write_text("x")
    os.utime(p_fut, (old, old))                    # stale forecast frame
    (d2 / "global_temp850_v2026090512.html").write_text("other product")
    (d2 / "global_300mb.html").write_text("the live page, not a frame")

    got = G.WeatherLauncherApp._mapwin_globe_frame_list(
        SimpleNamespace(), "wind300")
    stamps = [s for s, _p in got]
    assert stamps == sorted(stamps)
    assert stamps == ["2026090418", "2026090512", f"{fut:%Y%m%d%H}"], stamps
    by = dict(got)
    assert by["2026090512"] == str(d2 / "global_300mb_v2026090512.html"), \
        "the newest re-cut of an hour must win the loop"
    assert str(p_fut) == by[f"{fut:%Y%m%d%H}"], \
        "a stale forecast frame still plays (the rota re-cuts it)"


# --- the model picker ------------------------------------------------------
def test_the_model_pick_rebrowses_the_parked_hour(panel, monkeypatch):
    """Switching model on a parked rail lands the SAME hour on the new
    model — its own frame file, its own build — and the label says which
    solution is on screen."""
    monkeypatch.setattr(panel, "show_globe", lambda p: True)
    target = _base1() - timedelta(hours=(_base1().hour % 3))   # on-grid
    panel._globe_when = target
    panel._globe_model_pick("ECMWF")
    assert panel._globe_model == "ecmwf"
    sub, stamp, _done, model = panel._owner.builds[-1]
    assert (sub, stamp, model) == ("wind300",
                                   target.strftime("%Y%m%d%H"), "ecmwf")
    assert "ECMWF" in panel._globe_time_lab.text() \
        if getattr(panel, "_globe_time_lab", None) is not None else True
    panel._globe_model_pick("Blend")
    assert panel._globe_model == "blend"


def test_an_ecmwf_pick_snaps_off_grid_hours_to_its_own_rungs(
        panel, monkeypatch):
    """ECMWF has no hourly rungs: picking it while parked between them
    walks back to the nearest hour it posts, instead of refusing."""
    monkeypatch.setattr(panel, "show_globe", lambda p: True)
    on_grid = _base1() - timedelta(hours=(_base1().hour % 3))
    panel._globe_when = on_grid + timedelta(hours=1)           # off-grid
    panel._globe_model_pick("ECMWF")
    assert panel._globe_when == on_grid, \
        "the pick must land on an hour its model actually posts"
    _sub, stamp, _done, model = panel._owner.builds[-1]
    assert (stamp, model) == (on_grid.strftime("%Y%m%d%H"), "ecmwf")


def test_frames_wanted_carry_the_model(panel, monkeypatch):
    monkeypatch.setattr(panel, "show_globe", lambda p: True)
    on_grid = _base6() - timedelta(hours=6)
    panel._globe_when = on_grid
    panel._globe_model = "ecmwf"
    want = panel.globe_frames_wanted()
    assert {m for _s, _st, m in want} == {"ecmwf"}
    assert {st for _s, st, m in want} == {
        (on_grid + timedelta(hours=3)).strftime("%Y%m%d%H"),
        (on_grid - timedelta(hours=3)).strftime("%Y%m%d%H")}, \
        "an ECMWF want walks to ITS rungs, never the hourly in-betweens"


def test_the_model_tags_keep_the_frame_files_apart(tmp_path, monkeypatch):
    """One hour, three solutions, three files — and each lookup sees only
    its own. The blend's regex refuses the tags; each tag refuses the
    others; no pick can overwrite or play another's work."""
    import fb_paths
    import frostbyte_gui as G
    monkeypatch.setattr(G, "PREVIEW_ROOT", str(tmp_path))
    monkeypatch.setattr(fb_paths, "OUTPUT_DIR", str(tmp_path / "out"))
    fan = tmp_path / "globe" / "20260906" / "fan"
    fan.mkdir(parents=True)
    past = (datetime.now(timezone.utc) - timedelta(hours=24)).replace(
        minute=0, second=0, microsecond=0)
    stamp = past.strftime("%Y%m%d%H")
    (fan / f"global_300mb_v{stamp}.html").write_text("blend")
    (fan / f"global_300mb_v{stamp}_gfs.html").write_text("gfs")
    (fan / f"global_300mb_v{stamp}_ec.html").write_text("ec")
    self = SimpleNamespace(
        GLOBE_FRAME_FRESH_S=G.WeatherLauncherApp.GLOBE_FRAME_FRESH_S)
    look = G.WeatherLauncherApp._mapwin_globe_frame_path
    lst = G.WeatherLauncherApp._mapwin_globe_frame_list
    assert look(self, "wind300", stamp).endswith(f"_v{stamp}.html")
    assert look(self, "wind300", stamp, "gfs").endswith("_gfs.html")
    assert look(self, "wind300", stamp, "ecmwf").endswith("_ec.html")
    assert [p for _s, p in lst(self, "wind300")] == \
        [str(fan / f"global_300mb_v{stamp}.html")]
    assert [p for _s, p in lst(self, "wind300", "ecmwf")] == \
        [str(fan / f"global_300mb_v{stamp}_ec.html")]
    assert [p for _s, p in lst(self, "wind300", "gfs")] == \
        [str(fan / f"global_300mb_v{stamp}_gfs.html")]
