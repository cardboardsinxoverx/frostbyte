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


def _base6():
    now = datetime.now(timezone.utc).replace(minute=0, second=0,
                                             microsecond=0)
    return now.replace(hour=(now.hour // 6) * 6)


# --- the rail itself -------------------------------------------------------
def test_the_rail_rides_the_globe_panes_own_chrome(panel):
    """The buttons live on the pane's bar, built with it — and a fresh pane
    opens saying it is live."""
    assert panel.show_globe("some_page.html")
    for name in ("globe_time_back_day", "globe_time_back", "globe_time_now",
                 "globe_time_fwd", "globe_time_fwd_day"):
        assert getattr(panel, name, None) is not None, f"no {name} button"
    assert panel._globe_time_lab.text() == "⦿ live analysis"


def test_positions_are_absolute_synoptic_hours(panel, monkeypatch):
    """Stepping back from live lands on the previous rung of the 00/06/12/
    18Z ladder — an absolute hour, asked of the launcher by its stamp."""
    shown = []
    monkeypatch.setattr(panel, "show_globe", lambda p: shown.append(p) or True)
    target = _base6() - timedelta(hours=6)
    panel._owner.frames[("wind300", target.strftime("%Y%m%d%H"))] = "f.html"
    panel._globe_step(-6)
    assert panel._globe_when == target
    assert panel._owner.finds[-1] == ("wind300", target.strftime("%Y%m%d%H"))
    assert shown == ["f.html"], "a built frame must show straight off disk"
    # ...and the next step walks on from the PARKED hour, not from now
    target2 = target - timedelta(hours=6)
    panel._owner.frames[("wind300", target2.strftime("%Y%m%d%H"))] = "g.html"
    panel._globe_step(-6)
    assert panel._globe_when == target2


def test_a_missing_frame_builds_and_lands_only_if_still_wanted(
        panel, monkeypatch):
    shown = []
    monkeypatch.setattr(panel, "show_globe", lambda p: shown.append(p) or True)
    panel._globe_step(6)
    assert not shown, "nothing on disk, nothing to show yet"
    sub, stamp, done = panel._owner.builds[-1]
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


def test_the_rota_warms_the_parked_products_neighbors(panel):
    assert panel.globe_frames_wanted() == (), \
        "a live rail must not spend background builds on frames"
    target = _base6() - timedelta(hours=6)
    panel._globe_when = target
    want = panel.globe_frames_wanted()
    stamps = {s for _sub, s in want}
    assert {sub for sub, _s in want} == {"wind300"}
    assert stamps == {(target + timedelta(hours=6)).strftime("%Y%m%d%H"),
                      (target - timedelta(hours=6)).strftime("%Y%m%d%H")}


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
