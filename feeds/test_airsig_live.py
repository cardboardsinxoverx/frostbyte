"""The Aviation picker's live AIR/SIGMET layer, and the seam under it.

THE PROBLEMS THESE PIN.

1. The chart (airsigmet_map.py) and the Aviation picker paint the same AWC
   feeds and must agree about them — one taxonomy, one set of colors, in
   fb_airsig_live. A second copy would drift silently: a hazard red on the
   picker and orange on the chart it launches.

2. International SIGMETs cross the antimeridian (Anchorage, Auckland). On a
   flat -180..180 map a raw ring is a smear across the whole world; the
   unwrap has to make it a shape, and the shape has to be clickable on both
   sides of the seam.

3. A hazard click aims the AIR/SIGMET row — region AND hazard filter — so
   the map's promise ("click to set up this chart") is the click's behavior.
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
import math
import os

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PyQt6.QtCore import QEvent, QPoint, QPointF, Qt            # noqa: E402
from PyQt6.QtGui import QColor, QMouseEvent                     # noqa: E402
from PyQt6.QtWidgets import QApplication, QComboBox             # noqa: E402

import fb_airsig_live as live                                   # noqa: E402
import fb_pickmap as pm                                         # noqa: E402
import fb_pickmap_data as D                                     # noqa: E402
import fb_pickmap_geo as geo                                    # noqa: E402

app = QApplication.instance() or QApplication(["frostbyte-tests"])


# ---------------------------------------------------------------------------
# the taxonomy
# ---------------------------------------------------------------------------
def test_hazard_strings_normalize_to_categories():
    assert live.hazard_category("CONVECTIVE") == "convective"
    assert live.hazard_category("TS") == "convective"
    assert live.hazard_category("TURB") == "turb"
    assert live.hazard_category("MTW") == "turb"
    assert live.hazard_category("ICE") == "ice"
    assert live.hazard_category("MTN OBSCN") == "ifr"
    assert live.hazard_category("VA") == "ash"
    assert live.hazard_category("LLWS") == "other"
    assert live.hazard_category(None) == "other"


def test_the_rgb_triple_is_the_hex_color():
    for cat in list(live.HAZARD_CATEGORIES) + ["other"]:
        h = live.cat_color(cat).lstrip("#")
        assert live.cat_rgb(cat) == tuple(int(h[i:i + 2], 16)
                                          for i in (0, 2, 4))


def test_the_chart_reads_the_shared_taxonomy_not_a_copy():
    """airsigmet_map.py must take its hazard tables from fb_airsig_live.
    Checked in source, not by import — importing the chart costs cartopy
    plus a road shapefile read, for a question about one line."""
    src = open(_fb_sources.source("airsigmet_map"),
               encoding="utf-8").read()
    assert "import fb_airsig_live" in src
    assert "HAZARD_CATEGORIES = fb_airsig_live.HAZARD_CATEGORIES" in src
    assert "'keys': ('CONVECTIVE'" not in src, "a second copy of the taxonomy"
    assert "fetch_features = fb_airsig_live.fetch_features" in src


# ---------------------------------------------------------------------------
# the antimeridian
# ---------------------------------------------------------------------------
def test_unwrap_makes_a_dateline_ring_continuous():
    ring = live.unwrap_lonlat([(170, 55), (-170, 55), (-170, 45), (170, 45)])
    lons = [p[0] for p in ring]
    assert lons == [170, 190, 190, 170]
    assert all(abs(lons[i + 1] - lons[i]) <= 180 for i in range(len(lons) - 1))


def test_unwrap_folds_the_first_point_into_frame():
    ring = live.unwrap_lonlat([(365, 10), (350, 10), (350, 0)])
    assert ring[0][0] == 5
    assert -180 <= ring[0][0] <= 180


def test_unwrap_leaves_an_ordinary_ring_alone():
    ring = [(-100, 30), (-90, 30), (-90, 40), (-100, 40)]
    assert live.unwrap_lonlat(ring) == ring


# ---------------------------------------------------------------------------
# the fetch
# ---------------------------------------------------------------------------
_FAKE = {
    "airsigmet": [
        {"airSigmetType": "SIGMET", "hazard": "CONVECTIVE",
         "severity": "SEV",
         "altitudeLow1": 0, "altitudeHi1": 40000,
         "validTimeFrom": 1756750000, "validTimeTo": 1756764400,
         "rawAirSigmet": "SIGMET 1E",
         "coords": [{"lat": 30, "lon": -90}, {"lat": 32, "lon": -88},
                    {"lat": 30, "lon": -86}]},
        {"airSigmetType": "AIRMET", "hazard": "ICE",
         "coords": [{"lat": 40, "lon": -100}, {"lat": 42, "lon": -98}]},
    ],
    "isigmet": [
        {"hazard": "TURB", "firId": "PAZA", "firName": "ANCHORAGE",
         "validTimeTo": "2026-09-01T21:00:00Z", "rawSigmet": "WSAK01",
         "coords": [{"lat": 55, "lon": 170}, {"lat": 55, "lon": -170},
                    {"lat": 45, "lon": -170}, {"lat": 45, "lon": 170}]},
    ],
}


class _Resp:
    def __init__(self, data):
        self._data = data

    def raise_for_status(self):
        pass

    def json(self):
        return self._data


def test_fetch_normalizes_both_feeds(monkeypatch):
    import requests

    def _get(url, timeout=None):
        feed = url.rsplit("/", 1)[1].split("?")[0]
        return _Resp(_FAKE[feed])

    monkeypatch.setattr(requests, "get", _get)
    feats = live.fetch_features(("airsigmet", "isigmet"))
    # The two-point AIRMET is not a polygon and must be dropped.
    assert len(feats) == 2
    sig, intl = feats
    assert sig["kind"] == "SIGMET" and sig["cat"] == "convective"
    assert sig["severity"] == "SEV"
    assert sig["alt_lo"] == 0 and sig["alt_hi"] == 40000
    assert sig["raw"] == "SIGMET 1E"
    assert intl["kind"] == "SIGMET" and intl["cat"] == "turb"
    assert intl["fir"] == "Anchorage"
    assert intl["raw"] == "WSAK01"
    # lonlat stays RAW — the cartopy chart wants the feed's own ring.
    assert intl["lonlat"][0] == (170, 55) and intl["lonlat"][1] == (-170, 55)


def test_a_dead_feed_returns_the_live_one(monkeypatch):
    import requests

    def _get(url, timeout=None):
        if "isigmet" in url:
            raise OSError("down")
        return _Resp(_FAKE["airsigmet"])

    monkeypatch.setattr(requests, "get", _get)
    feats = live.fetch_features(("airsigmet", "isigmet"))
    assert len(feats) == 1 and feats[0]["cat"] == "convective"


def test_valid_times_format_from_epoch_and_iso():
    assert live.fmt_valid(1756764400) is not None
    assert live.fmt_valid("2026-09-01T21:00:00Z") == "01/2100Z"
    assert live.fmt_valid("") is None
    assert live.fmt_valid("nonsense") is None


def test_altitudes_read_like_a_pilot_says_them():
    assert live.fmt_altitudes(25000, 39000) == "FL250–FL390"
    assert live.fmt_altitudes(0, 18000) == "SFC–FL180"
    assert live.fmt_altitudes(None, 30000) == "to FL300"
    assert live.fmt_altitudes(None, None) is None
    assert "ft" in live.fmt_altitudes(4000, None)


# ---------------------------------------------------------------------------
# the picker map
# ---------------------------------------------------------------------------
def _aviation_map(hazards):
    m = pm.PickMap(D.WORLD_EXTENT, idle_text="")
    mode = D.SPECIALTY_MODES["Aviation"]
    feats = [pm.Box(b.get("key", b["label"]), b["label"], *b["box"],
                    tip=b["tip"], payload=b["payload"])
             for b in mode["boxes"]]
    feats += [pm.Badge(b["label"], b["label"], tip=b["tip"],
                       payload=b["payload"]) for b in mode["badges"]]
    m.set_features(feats + list(hazards))
    m.resize(900, 380)
    return m


def _at(m, lon, lat):
    r = m._map_rect()
    return QPointF(m._lon2x(lon, r), m._lat2y(lat, r))


def _hz(key, ring, cat="convective", solid=True):
    return pm.Hazard(key, key, live.unwrap_lonlat(ring), live.cat_rgb(cat),
                     tip="", solid=solid)


def test_a_hazard_beats_the_region_box_under_it():
    hz = _hz("asig:0", [(-95, 30), (-90, 35), (-85, 30), (-90, 27)])
    m = _aviation_map([hz])
    assert m.pick_at(_at(m, -90, 30)).key == "asig:0"
    # off the polygon the box is still the pick
    assert m.pick_at(_at(m, -110, 40)).key == "CONUS"


def test_overlapping_hazards_resolve_smallest_wins():
    big = _hz("asig:big", [(-100, 25), (-80, 25), (-80, 45), (-100, 45)])
    tight = _hz("asig:tight", [(-92, 33), (-88, 33), (-88, 37), (-92, 37)])
    m = _aviation_map([big, tight])
    assert m.pick_at(_at(m, -90, 35)).key == "asig:tight"
    assert m.pick_at(_at(m, -98, 27)).key == "asig:big"


def test_a_dateline_hazard_is_clickable_on_both_sides():
    hz = _hz("asig:paza", [(170, 55), (-170, 55), (-170, 45), (170, 45)],
             cat="turb")
    m = _aviation_map([hz])
    assert m.pick_at(_at(m, 175, 50)).key == "asig:paza"
    assert m.pick_at(_at(m, -175, 50)).key == "asig:paza"
    assert m.pick_at(_at(m, 0, 50)) is None


def _reddish_pixels(widget):
    img = widget.grab().toImage()
    n = 0
    for y in range(0, img.height(), 2):
        for x in range(0, img.width(), 2):
            c = img.pixelColor(x, y)
            if c.red() > 100 and c.red() > c.green() + 40 \
                    and c.red() > c.blue() + 40:
                n += 1
    return n


def test_a_hazard_paints_in_its_own_color():
    m = _aviation_map([])
    bare = _reddish_pixels(m)
    m.set_features(list(m._features)
                   + [_hz("asig:0", [(-60, -20), (-20, -20), (-20, 10),
                                     (-60, 10)])])
    assert _reddish_pixels(m) > bare + 20


def test_the_legend_paints_and_clears():
    m = _aviation_map([])
    bare = _reddish_pixels(m)
    m.set_legend([(live.cat_rgb("convective"), "Convective / TS  (4)")])
    assert _reddish_pixels(m) > bare
    m.set_legend([])
    assert _reddish_pixels(m) == bare


def test_the_readout_wears_the_hazard_color():
    hz = _hz("asig:0", [(-95, 30), (-90, 35), (-85, 30)], cat="ice")
    m = _aviation_map([hz])
    assert live.cat_color("ice").lower() in m._hover_html(hz).lower()


# ---------------------------------------------------------------------------
# right-click: the bulletin the agency issued
# ---------------------------------------------------------------------------
def _right_click(m, pos):
    from PyQt6.QtGui import QContextMenuEvent
    m.contextMenuEvent(QContextMenuEvent(
        QContextMenuEvent.Reason.Mouse, pos.toPoint()))


def test_right_clicking_a_hazard_asks_for_its_detail():
    hz = _hz("asig:0", [(-95, 25), (-85, 25), (-90, 35)])
    m = _globe_map([hz])
    seen = []
    m.detailRequested.connect(seen.append)
    r = m._map_rect()
    _right_click(m, QPointF(*m._project(-90, 28, r)[:2]))
    assert [f.key for f in seen] == ["asig:0"]


def test_right_clicking_bare_map_asks_nothing():
    m = _globe_map()
    seen = []
    m.detailRequested.connect(seen.append)
    _right_click(m, QPointF(m._map_rect().x() + 2, m._map_rect().y() + 2))
    assert not seen


def test_right_click_never_aims_anything(monkeypatch):
    """Reading a SIGMET must not quietly re-point the rows underneath, and
    must not move the camera either."""
    _cut(monkeypatch)
    hz = _hz("asig:0", [(-95, 25), (-85, 25), (-90, 35)])
    m = _globe_map([hz])
    m.set_armed("CONUS")
    picked = []
    m.picked.connect(picked.append)
    was = (m._glat, m._glon, m._gzoom)
    r = m._map_rect()
    _right_click(m, QPointF(*m._project(-90, 28, r)[:2]))
    assert not picked, "right-click fired the aiming signal"
    assert m.armed() == "CONUS", "right-click moved the standing ring"
    assert (m._glat, m._glon, m._gzoom) == was, "right-click moved the globe"


def test_the_hazard_payload_carries_its_whole_record():
    """The bulletin has to be in hand when the right-click lands — going
    back to the feed would show a hazard the AWC may since have amended,
    which is not the one that was clicked."""
    G = _gui()
    rec = {"kind": "SIGMET", "hazard": "CONVECTIVE", "cat": "convective",
           "raw": "WSUS33 KKCI 020555\nCONVECTIVE SIGMET 17W",
           "alt_hi": 39000, "valid_to": 1788332099,
           "lonlat": [(-95, 30), (-90, 35), (-85, 30)]}
    feats = G.WeatherLauncherApp._specialty_airsig_hazards(_Stub([rec]),
                                                           "Aviation")
    assert feats[0].payload["detail"] is rec
    assert "right-click" in feats[0].tip


def test_the_window_shows_the_bulletin_verbatim():
    G = _gui()
    raw = ("WSUS33 KKCI 020555\nSIGW \nCONVECTIVE SIGMET 17W\n"
           "VALID UNTIL 0755Z\nMT WY ID\nAREA TS MOV FROM 20020KT. "
           "TOPS TO FL390.")
    win = G.AirSigmetWindow()
    win.show_hazard("SIGMET · Convective / TS", {
        "raw": raw, "alt_hi": 39000, "alt_lo": 0,
        "valid_from": 1788328500, "valid_to": 1788332099,
        "fir": "Anchorage", "severity": 5})
    assert win.body.toPlainText() == raw, "the bulletin was not left alone"
    assert win.body.lineWrapMode() == \
        win.body.LineWrapMode.NoWrap, "column layout would be reflowed"
    assert "verbatim" in win._sub.text(), "the text is not attributed"


def test_the_decoded_line_reads_the_coded_fields():
    G = _gui()
    win = G.AirSigmetWindow()
    assert win.decoded_line({
        "alt_lo": 0, "alt_hi": 39000, "fir": "Anchorage", "severity": 5,
        "valid_from": 1788328500, "valid_to": 1788332099}) == \
        "SFC–FL390 · valid 02/0555Z – 02/0654Z · Anchorage FIR", \
        "a bare severity number is a scale this app cannot name"
    assert win.decoded_line({"severity": "SEV", "alt_hi": 39000}) == \
        "to FL390 · SEV", "a worded severity is a reading and is kept"
    assert win.decoded_line({}) == ""


def test_a_record_with_no_raw_text_says_so_plainly():
    G = _gui()
    win = G.AirSigmetWindow()
    win.show_hazard("AIRMET · Icing", {"cat": "ice", "alt_hi": 18000})
    text = win.body.toPlainText()
    assert "no raw bulletin" in text
    assert "FL180" in win._sub.text(), "the coded fields still get decoded"


def test_the_window_is_kept_and_restocked():
    """A window per SIGMET would bury the map in a minute."""
    from PyQt6.QtWidgets import QWidget
    G = _gui()
    host = QWidget()                     # the keeper parents the window
    host._airsigwin = None
    host._airsig_window = lambda: G.WeatherLauncherApp._airsig_window(host)
    first = G.WeatherLauncherApp._airsig_window(host)
    assert G.WeatherLauncherApp._airsig_window(host) is first
    G.WeatherLauncherApp._on_specialty_detail(host, pm.Hazard(
        "asig:0", "SIGMET · Icing", [(-95, 25), (-85, 25), (-90, 35)],
        (77, 210, 255),
        payload={"kind": "airsig", "detail": {"raw": "WSUS01 KKCI"}}))
    assert host._airsigwin is first, "a second hazard made a second window"
    assert first.body.toPlainText() == "WSUS01 KKCI", "it was not restocked"


def test_only_documented_features_open_a_window():
    """A basin box has nothing the readout did not say, and a window that
    repeats the strip teaches people the gesture is empty. Neither does a
    payload whose record never arrived."""
    G = _gui()
    stub = _Stub([])
    stub._airsigwin = "sentinel: must not be replaced or used"
    stub._storm_text_request = lambda d: pytest.fail("asked for a storm")
    for payload in ({"kind": "basin", "basin": "Atlantic"},
                    {"kind": "storm", "id": "AL05"},         # no detail
                    {"kind": "airsig", "region": "conus"},   # no detail
                    None):
        feat = pm.Box("k", "L", -10, 10, -10, 10, payload=payload)
        G.WeatherLauncherApp._on_specialty_detail(stub, feat)
    assert stub._airsigwin == "sentinel: must not be replaced or used"


# ---------------------------------------------------------------------------
# right-click a storm dot: what NHC or JTWC wrote
# ---------------------------------------------------------------------------
_STORM = {"id": "AL052026", "name": "EDOUARD", "basin": "AL",
          "agency": "NHC", "lat": 28.0, "lon": -60.0, "vmax": 55.0}


class _TextStub:
    """A launcher with the two things the ask needs: an inline runner, and
    a window keeper handing back a real StormTextWindow."""

    def __init__(self):
        import frostbyte_gui as G
        self.win = G.StormTextWindow()
        self.calls = []

    def _run_ai(self, work, done):
        # AiWorker's contract, inline: it catches BaseException and hands
        # `done` a None rather than letting the exception escape a slot. A
        # stub that re-raises would test a path the app cannot reach.
        try:
            done(work())
        except BaseException:                                  # noqa: BLE001
            done(None)

    def _storm_text_window(self):
        return self.win

    def _storm_text_request(self, storm):
        import frostbyte_gui as G
        self.calls.append(storm)
        return G.WeatherLauncherApp._storm_text_request(self, storm)


def _no_network(monkeypatch, result):
    """Stand in for the agencies; `result` is what official_text returns
    (or an exception class to raise)."""
    import fb_storm_globe as g

    def _fake(storm, timeout=20):
        if isinstance(result, type) and issubclass(result, BaseException):
            raise result("down")
        return result

    monkeypatch.setattr(g, "official_text", _fake)


def test_a_storm_dot_carries_its_whole_record():
    """official_text reads the BASIN off the record to choose an agency;
    an id alone would ask JTWC about a Caribbean system."""
    G = _gui()
    stub = _Stub([])
    stub._specialty_storms = [_STORM]
    stub._specialty_storms_refresh = lambda force=False: None
    dots = G.WeatherLauncherApp._specialty_storm_dots(stub, "Tropical")
    assert len(dots) == 1
    assert dots[0].payload["detail"] is _STORM
    assert "right-click" in dots[0].tip and "NHC" in dots[0].tip


def test_right_clicking_a_storm_shows_what_the_agency_wrote(monkeypatch):
    G = _gui()
    _no_network(monkeypatch, [
        {"title": "Forecast Discussion", "source": "NHC", "age_h": 1.2,
         "body": "ZCZC MIATCDAT5\nEDOUARD DISCUSSION NUMBER  9\n" + "x" * 60}])
    stub = _TextStub()
    dot = pm.Dot("storm:AL052026", "EDOUARD", -60.0, 28.0,
                 payload={"kind": "storm", "id": "AL052026",
                          "name": "EDOUARD", "detail": _STORM})
    G.WeatherLauncherApp._on_specialty_detail(stub, dot)
    assert stub.calls == [_STORM], "the right-click did not reach the ask"
    assert "EDOUARD" in stub.win._head.text()
    assert "DISCUSSION NUMBER" in \
        stub.win._tabs.widget(0).toPlainText(), "not shown verbatim"


def test_a_dead_fetch_is_not_an_empty_window(monkeypatch):
    """"The fetch failed" and "the agency has published nothing" are
    different answers and must not both come out blank."""
    G = _gui()
    _no_network(monkeypatch, OSError)
    stub = _TextStub()
    G.WeatherLauncherApp._storm_text_request(stub, _STORM)
    assert "Could not reach" in stub.win._sub.text()
    assert stub.win._tabs.count() == 0
    # and the busy flag cleared, or every later right-click is swallowed
    assert not stub._storm_text_busy


def test_a_second_right_click_mid_flight_is_not_dropped(monkeypatch):
    """The globe's copy of this learned it the hard way: the window said
    "asking NHC…" and the second system never arrived."""
    G = _gui()
    stub = _TextStub()
    second = dict(_STORM, id="AL062026", name="FRANKLIN")
    seen = []

    def _fake(storm, timeout=20):
        seen.append(storm["id"])
        if storm["id"] == _STORM["id"]:
            # arrive while the first is still in flight
            G.WeatherLauncherApp._storm_text_request(stub, second)
            assert stub._storm_text_queued is second, "not held"
        return []

    import fb_storm_globe as g
    monkeypatch.setattr(g, "official_text", _fake)
    G.WeatherLauncherApp._storm_text_request(stub, _STORM)
    assert seen == ["AL052026", "AL062026"], f"{seen}"
    assert stub._storm_text_queued is None


# ---------------------------------------------------------------------------
# the readout strip must not size the tab
# ---------------------------------------------------------------------------
def test_the_readout_never_widens_the_panel():
    """Evan: "the tropical tab has a horizontal scroll bar, i dont think one
    is needed." A non-wrapping QLabel demands the full width of its text,
    and the strip's text is whatever a catalog line says -- that demand ran
    up through the panel to the page's scroller and shoved the whole tab
    sideways."""
    panel = pm.PickMapPanel(D.WORLD_EXTENT)
    panel.map.set_idle_text("X" * 4000)
    QApplication.processEvents()
    assert panel.strip.sizeHint().width() > 4000, \
        "the label stopped wanting its text (test no longer proves anything)"
    assert panel.minimumSizeHint().width() < 400, \
        "a long readout still drives the panel's minimum width"


def _strip_px(text):
    """How wide `text` renders in the strip's own face (see the CSS in
    PickMapPanel: DejaVu Sans Mono at 12px), plus its padding."""
    from PyQt6.QtGui import QFont, QFontMetrics
    f = QFont("DejaVu Sans Mono")
    f.setPixelSize(12)
    return QFontMetrics(f).horizontalAdvance(text) + 24


def test_every_idle_line_fits_the_strip():
    """Clipping degrades gracefully -- the name leads, the tail is what
    goes -- but a line that needs 2,024 px is a line nobody reads the end
    of. The map area is ~1,300 px on the narrowest window that ships."""
    for name, mode in D.SPECIALTY_MODES.items():
        px = _strip_px(mode["idle"])
        if mode.get("projection") == "globe":
            px += _strip_px(" · drag to spin")     # the standing hint
        assert px < 1300, f"{name}: idle line wants {px} px"


def test_the_globe_hint_is_the_widgets_job_not_the_catalogs():
    """One copy of the gesture, on the instrument. Repeated per mode it is
    a string to keep in step forever, and length costs layout."""
    for name, mode in D.SPECIALTY_MODES.items():
        if mode.get("projection") == "globe":
            assert "drag to spin" not in mode["idle"], name
    m = _globe_map()
    assert "drag to spin" in m._idle_html()


# ---------------------------------------------------------------------------
# the globe
# ---------------------------------------------------------------------------
def _globe_map(hazards=()):
    m = _aviation_map(hazards)
    m.set_projection("globe", center=(30, -90))
    return m


def _mouse(type_, pos):
    return QMouseEvent(type_, pos, Qt.MouseButton.LeftButton,
                       Qt.MouseButton.LeftButton,
                       Qt.KeyboardModifier.NoModifier)


class _Wheel:
    """wheelEvent reads angleDelta/position/accept and nothing else."""

    def __init__(self, pos, dy):
        self._pos, self._dy = pos, dy

    def angleDelta(self):
        return QPoint(0, self._dy)

    def position(self):
        return self._pos

    def accept(self):
        pass


def test_the_world_modes_ride_the_globe():
    """Aviation and Tropical are the two whole-world instruments, so they
    are the two on the sphere. The rest are regional frames a globe would
    only make harder to aim, and a new one arriving here untested is what
    this pins."""
    on_globe = {n for n, m in D.SPECIALTY_MODES.items()
                if m.get("projection") == "globe"}
    assert on_globe == {"Aviation", "Tropical"}
    for name in on_globe:
        lat, lon = D.SPECIALTY_MODES[name]["center"]
        assert -90 <= lat <= 90 and -180 <= lon <= 180, name


def test_project_unproject_round_trips_on_the_front_face():
    m = _globe_map()
    r = m._map_rect()
    for lon, lat in ((-90, 30), (-120, 45), (-60, 10), (-90, -20)):
        x, y, vis = m._project(lon, lat, r)
        assert vis, (lon, lat)
        back = m._unproject(x, y, r)
        assert back is not None
        assert abs(back[0] - lon) < 0.01 and abs(back[1] - lat) < 0.01


def test_the_far_hemisphere_is_invisible_and_unpickable():
    m = pm.PickMap(D.WORLD_EXTENT)
    m.resize(900, 380)
    m.set_projection("globe", center=(30, -90))
    far = _hz("asig:far", [(85, -25), (95, -25), (90, -35)])
    m.set_features([far])
    r = m._map_rect()
    x, y, vis = m._project(90, -30, r)
    assert not vis, "the antipodal side must not be on the visible face"
    assert m.pick_at(QPointF(x, y)) is None, \
        "a far-side hazard was picked through the earth"


def test_picking_on_the_globe_hits_what_the_eye_sees():
    hz = _hz("asig:0", [(-95, 25), (-85, 25), (-90, 35)])
    m = _globe_map([hz])
    r = m._map_rect()
    x, y, _v = m._project(-90, 28, r)
    assert m.pick_at(QPointF(x, y)).key == "asig:0"
    x, y, _v = m._project(-110, 42, r)
    assert m.pick_at(QPointF(x, y)).key == "CONUS"


def test_off_the_disc_is_no_pick():
    m = _globe_map()
    r = m._map_rect()
    assert m.pick_at(QPointF(r.x() + 2, r.y() + 2)) is None


def test_a_drag_spins_the_globe_and_is_not_a_pick():
    m = _globe_map()
    hits = []
    m.picked.connect(hits.append)
    r = m._map_rect()
    c = QPointF(r.center().x(), r.center().y())
    lon0 = m._glon
    m.mousePressEvent(_mouse(QEvent.Type.MouseButtonPress, c))
    m.mouseMoveEvent(_mouse(QEvent.Type.MouseMove,
                            QPointF(c.x() + 80, c.y())))
    m.mouseReleaseEvent(_mouse(QEvent.Type.MouseButtonRelease,
                               QPointF(c.x() + 80, c.y())))
    assert m._glon != lon0, "the drag did not rotate"
    assert not hits, "a spin must not fire a pick"


def test_the_wheel_zooms_anchored_under_the_cursor():
    m = _globe_map()
    r = m._map_rect()
    pos = QPointF(r.center().x() + 60, r.center().y() - 40)
    before = m._unproject(pos.x(), pos.y(), r)
    m.wheelEvent(_Wheel(pos, 120))
    assert m._gzoom > 1.0
    after = m._unproject(pos.x(), pos.y(), r)
    assert abs(after[0] - before[0]) < 0.5 and abs(after[1] - before[1]) < 0.5


def _spin_in(m, notches=60):
    """Turn the wheel in until it stops moving — where the ceiling is."""
    r = m._map_rect()
    pos = QPointF(r.center().x(), r.center().y())
    for _ in range(notches):
        m.wheelEvent(_Wheel(pos, 120))
    return m._gzoom


def _px_per_deg(m):
    return m._globe_geom(m._map_rect())[2] * math.pi / 180.0


def test_the_wheel_goes_deep_enough_to_tell_two_airports_apart():
    """Evan, 2026-09-09: "allow this to zoom in further like the sfc chart".
    The old ceiling was eight whole-earth widths, which on this panel is a
    view a third of the world across — a scale at which the models have only
    just appeared and a metro is still one plot. The wheel now runs until a
    degree is worth GLOBE_MAX_PX_PER_DEG pixels, which is many times the
    scale that earns a station model at all."""
    m = _globe_map()
    z = _spin_in(m)
    assert z > 8.0 * 4, "the wheel still bottoms out near the old cap"
    assert _px_per_deg(m) == pytest.approx(pm.GLOBE_MAX_PX_PER_DEG, rel=0.02)
    assert _px_per_deg(m) > 6 * pm.STATION_PX_PER_DEG
    # and one more notch changes nothing, so the ceiling is a stop and not
    # a number the readout keeps counting past
    r = m._map_rect()
    m.wheelEvent(_Wheel(QPointF(r.center().x(), r.center().y()), 120))
    assert m._gzoom == pytest.approx(z)


def test_the_ceiling_is_the_same_closeness_in_any_panel():
    """The panel is a 330 px strip above the tabs in one window and a full
    column beside a rail in another. A ceiling written as a zoom NUMBER
    means two different closenesses in those two; written in pixels per
    degree it means the same one."""
    strip, pane = _globe_map(), _globe_map()
    strip.resize(900, 330)
    pane.resize(1550, 900)
    _spin_in(strip)
    _spin_in(pane)
    assert strip._gzoom != pytest.approx(pane._gzoom, rel=0.05), \
        "the two panels reached the same zoom number, so one of them is wrong"
    assert _px_per_deg(strip) == pytest.approx(_px_per_deg(pane), rel=0.02)


def test_the_deep_globe_stays_inside_the_painters_reach():
    """The disc's radius grows with the wheel, and a QPainterPath whose
    coordinates run past the raster engine's limit is not clipped, it is
    dropped. The ceiling is what keeps the sphere inside it."""
    m = _globe_map()
    m.resize(2560, 1440)
    _spin_in(m)
    assert m._globe_geom(m._map_rect())[2] < 30000


def test_a_flight_cannot_be_sent_past_the_ceiling(monkeypatch):
    _cut(monkeypatch)
    m = _globe_map()
    m.fly_to(30.0, -90.0, 5000.0)
    assert _px_per_deg(m) == pytest.approx(pm.GLOBE_MAX_PX_PER_DEG, rel=0.02)


def test_the_mesh_refines_as_the_globe_closes_in():
    """A 30 deg graticule on a view four degrees across is no graticule at
    all. The interval follows the span the way the flat frame's always
    has — and never gets coarser than the mode asked for."""
    m = _globe_map()
    m._grat = 30
    steps = [m._globe_grat_step(span) for span in (360, 100, 40, 20, 5, 2)]
    assert steps == sorted(steps, reverse=True), steps
    assert steps[0] == 30 and steps[-1] < 1
    m._grat = 10
    assert m._globe_grat_step(360) == 10, "a mode's own interval still leads"


def test_the_cull_box_covers_what_the_frame_shows():
    """The coastline is read for a box, and a box narrower than the frame is
    a shore that stops before the edge of the map. Measured against what the
    frame actually spans, which on a wide pane is much more longitude than
    the sphere's span/2 the box used to assume."""
    m = _globe_map()
    m.resize(1550, 660)
    m._gzoom = 30.0
    r = m._map_rect()
    w, e, s, n = m._globe_view_box(r)
    ppd = _px_per_deg(m)
    assert e - w >= r.width() / ppd, "the box is narrower than the frame"
    assert n - s >= r.height() / ppd, "the box is shorter than the frame"
    # and the shore that comes back reaches both edges of the frame
    lons = [lon for lons, _lats in m._globe_coast(r) for lon in lons]
    assert min(lons) < m._glon - r.width() / ppd / 2.0
    assert max(lons) > m._glon + r.width() / ppd / 2.0


def test_double_click_resets_the_framing(monkeypatch):
    monkeypatch.setattr(pm, "GLOBE_FLY_MS", 0)
    m = _globe_map()
    m._glon, m._glat, m._gzoom = 10.0, -40.0, 5.0
    m.mouseDoubleClickEvent(None)
    assert (m._glat, m._glon) == (30.0, -90.0) and m._gzoom == 1.0


def test_a_mode_reapply_keeps_the_spin():
    """The hub re-applies its mode table on every hazard refresh; a refresh
    that snapped the globe back to the Americas would make spinning it
    pointless."""
    m = _globe_map()
    m._glon, m._glat, m._gzoom = 150.0, -20.0, 3.0
    m.set_projection("globe", center=(30, -90))
    assert (m._glon, m._glat, m._gzoom) == (150.0, -20.0, 3.0)
    m.set_projection("flat")
    m.set_projection("globe", center=(30, -90))
    assert (m._glat, m._glon, m._gzoom) == (30.0, -90.0, 1.0), \
        "leaving and returning starts fresh"


# ---------------------------------------------------------------------------
# clicking a region flies the globe to it
# ---------------------------------------------------------------------------
def _click(m, pos):
    m.mousePressEvent(_mouse(QEvent.Type.MouseButtonPress, pos))
    m.mouseReleaseEvent(_mouse(QEvent.Type.MouseButtonRelease, pos))


def _cut(monkeypatch):
    """Fly with no animation, so a test asserts the destination and not a
    frame of the trip."""
    monkeypatch.setattr(pm, "GLOBE_FLY_MS", 0)


def test_clicking_a_region_flies_the_globe_to_it(monkeypatch):
    """Evan: "when i click a smaller section have it zoom in to that
    specific space." Clicking CONUS and being left looking at the whole
    earth is the click doing half its job."""
    _cut(monkeypatch)
    m = _globe_map()
    r = m._map_rect()
    x, y, _v = m._project(-95, 37, r)        # inside the CONUS box
    _click(m, QPointF(x, y))
    assert m._gzoom > 1.5, f"no zoom (x{m._gzoom:.2f})"
    # centered on the box: CONUS is (-125..-66, 24..50)
    assert abs(m._glon - (-95.5)) < 2.0 and abs(m._glat - 37.0) < 2.0
    # and the whole region still fits inside the disc
    for lon, lat in ((-125, 24), (-66, 50), (-125, 50), (-66, 24)):
        px, py, vis = m._project(lon, lat, r)
        assert vis and r.contains(QPointF(px, py)), f"{lon},{lat} off-frame"


def test_the_global_badge_zooms_back_out(monkeypatch):
    _cut(monkeypatch)
    m = _globe_map()
    m._glat, m._glon, m._gzoom = 37.0, -95.0, 4.0
    badge = next(f for f in m._features if f.kind == "badge")
    _click(m, m._badge_rect(badge.index, m._map_rect()).center())
    assert m._gzoom == 1.0
    assert (m._glat, m._glon) == (30.0, -90.0)


def _fill_delta(m, lon, lat):
    """How much the CONUS box's fill lifts the pixel over (lon, lat) — the
    box taken away and put back at the SAME framing, so the globe's own
    shading cancels and only the fill is measured."""
    r = m._map_rect()
    x, y, _v = m._project(lon, lat, r)
    box = next(f for f in m._features if f.key == "CONUS")
    keep = list(m._features)

    def _at():
        c = m.grab().toImage().pixelColor(int(x), int(y))
        return c.blue() + c.green()

    with_box = _at()
    m.set_features([f for f in keep if f is not box])
    without = _at()
    m.set_features(keep)
    return with_box - without


def test_the_region_tint_fades_once_you_are_inside_it():
    """Flown into, a box IS the frame — a full-screen cyan wash over the
    hazards you came to read is the fill outliving its job."""
    m = _globe_map()
    wide = _fill_delta(m, -95, 37)             # CONUS small on a whole globe
    assert wide > 0, "the box fill never showed at all"
    box = next(f for f in m._features if f.key == "CONUS")
    lons, lats = m._box_ring(box, step=6.0)
    m.fly_to(*m._globe_fit(lons, lats, m._map_rect()), ms=0)
    assert m._gzoom > 1.5
    assert _fill_delta(m, -95, 37) < wide, \
        "the tint did not fade as the box took over the frame"


def test_a_hazard_click_leaves_the_framing_alone(monkeypatch):
    """A hazard answers a question about the place you are already looking
    at; yanking the camera on every SIGMET read would make the map unusable
    for reading SIGMETs."""
    _cut(monkeypatch)
    hz = _hz("asig:0", [(-95, 25), (-85, 25), (-90, 35)])
    m = _globe_map([hz])
    r = m._map_rect()
    was = (m._glat, m._glon, m._gzoom)
    x, y, _v = m._project(-90, 28, r)
    _click(m, QPointF(x, y))
    assert (m._glat, m._glon, m._gzoom) == was


def test_a_flat_picker_never_flies(monkeypatch):
    """The framing is a globe behavior; the flat pickers keep the aim-only
    click they have always had."""
    _cut(monkeypatch)
    m = _aviation_map([])                     # flat
    hits = []
    m.picked.connect(hits.append)
    view = list(m._view)
    r = m._map_rect()
    _click(m, QPointF(m._lon2x(-95, r), m._lat2y(37, r)))
    assert [f.key for f in hits] == ["CONUS"]
    assert m._view == view, "the flat map moved"


def test_a_drag_beats_a_glide_in_progress():
    """The glide is 420 ms; a hand landing on the globe inside that window
    must win, not fight it."""
    m = _globe_map()
    m.fly_to(-20.0, 150.0, 4.0)
    assert m._fly is not None
    r = m._map_rect()
    c = QPointF(r.center().x(), r.center().y())
    m.mousePressEvent(_mouse(QEvent.Type.MouseButtonPress, c))
    m.mouseMoveEvent(_mouse(QEvent.Type.MouseMove, QPointF(c.x() + 60, c.y())))
    assert m._fly is None, "the glide kept flying under the drag"


def test_the_glide_lands_where_it_was_sent():
    import time
    m = _globe_map()
    m.fly_to(-20.0, 150.0, 4.0, ms=1)
    assert m._fly is not None, "it should be flying, not already there"
    for _ in range(50):
        if m._fly is None:
            break
        time.sleep(0.002)
        m._tick_fly()
    assert m._fly is None, "the glide never finished"
    assert abs(m._glat + 20.0) < 1e-6 and abs(m._glon - 150.0) < 1e-6
    assert abs(m._gzoom - 4.0) < 1e-6


def test_a_glide_takes_the_short_way_round():
    """Fiji to Hawaii crosses the dateline; it does not tour Africa."""
    m = _globe_map()
    m._glon = 170.0
    m.fly_to(20.0, -160.0, 1.0, ms=100)
    m._fly_clock.restart()
    m._tick_fly()                             # a frame or two in
    assert abs(m._glon) > 150.0, f"went the long way ({m._glon:.0f})"


# ---------------------------------------------------------------------------
# tropical on the globe
# ---------------------------------------------------------------------------
def _tropical_globe(dots=()):
    mode = D.SPECIALTY_MODES["Tropical"]
    m = pm.PickMap(D.WORLD_EXTENT, grat=30)
    m.set_projection("globe", mode["center"])
    m.set_features([pm.Box(b.get("key", b["label"]), b["label"], *b["box"],
                           tip=b["tip"], payload=b["payload"],
                           glyph=b.get("glyph"))
                    for b in mode["boxes"]] + list(dots))
    m.resize(900, 380)
    return m


def test_a_storm_dot_is_pickable_on_the_globe():
    dot = pm.Dot("storm:AL05", "ERIN", -55.0, 18.0, color=(255, 80, 80))
    m = _tropical_globe([dot])
    r = m._map_rect()
    x, y, vis = m._project(-55.0, 18.0, r)
    assert vis, "the opening framing must show the Atlantic basin"
    assert m.pick_at(QPointF(x, y)).key == "storm:AL05"


def test_a_storm_on_the_far_side_is_not_pickable_through_the_earth():
    """Orthographic maps the front and back of the sphere onto the SAME
    pixel, so a hidden storm's pixel is a legitimate front-side pixel. The
    answer there must be whatever is genuinely in front — never the storm
    behind the earth."""
    dot = pm.Dot("storm:09W", "09W", 130.0, 15.0)
    m = _tropical_globe([dot])
    r = m._map_rect()
    x, y, vis = m._project(130.0, 15.0, r)
    assert not vis
    hit = m.pick_at(QPointF(x, y))
    assert hit is None or hit.key != "storm:09W"


def test_spinning_brings_the_west_pacific_into_reach():
    """The whole point of the sphere for this tab: the basins a flat frame
    cuts at the antimeridian are one drag away instead of two halves."""
    dot = pm.Dot("storm:09W", "09W", 130.0, 15.0)
    m = _tropical_globe([dot])
    m._glon, m._glat = 130.0, 15.0
    r = m._map_rect()
    x, y, vis = m._project(130.0, 15.0, r)
    assert vis and m.pick_at(QPointF(x, y)).key == "storm:09W"
    spac = m.pick_at(QPointF(*m._project(160.0, -20.0, r)[:2]))
    assert spac is not None and spac.key == "spac_w", \
        "the dateline-straddling South Pacific box is whole on a globe"


def test_one_basin_is_captioned_once(monkeypatch):
    """The South Pacific is two boxes because a flat frame has to cut it at
    the antimeridian. On the sphere it is one region, and captioning it
    twice reads as a bug — both halves stay pickable, one gets named."""
    m = _tropical_globe()
    m._glon, m._glat = 170.0, -15.0          # both halves face the viewer
    r = m._map_rect()
    for key in ("spac_w", "spac_e"):
        f = next(x for x in m._features if x.key == key)
        assert m._project((f.lon0 + f.lon1) / 2.0,
                          (f.lat0 + f.lat1) / 2.0, r)[2], f"{key} is hidden"
    named = m._globe_label_keys(r)
    assert len({"spac_w", "spac_e"} & named) == 1
    assert m.pick_at(QPointF(*m._project(160.0, -20.0, r)[:2])).key == "spac_w"
    assert m.pick_at(QPointF(*m._project(-170.0, -20.0, r)[:2])).key == "spac_e"


def test_the_flat_map_still_captions_every_box():
    """Two labels on a flat map are two halves at opposite edges, which is
    the frame telling the truth about a cut region."""
    m = _aviation_map([])
    m.grab()
    assert m._label_keys is None


def test_a_basin_click_flies_and_still_aims_its_rows(monkeypatch):
    _cut(monkeypatch)
    m = _tropical_globe()
    hits = []
    m.picked.connect(hits.append)
    r = m._map_rect()
    _click(m, QPointF(*m._project(-60.0, 20.0, r)[:2]))
    assert hits and hits[0].payload["basin"] == "Atlantic", \
        "the click stopped aiming the basin rows"
    assert m._gzoom > 1.2, "the click did not fly to the basin"


def test_the_globe_paints_hazards_and_leaves_the_corners_dark():
    m = _globe_map()
    bare = _reddish_pixels(m)
    m.set_features(list(m._features)
                   + [_hz("asig:0", [(-100, 20), (-80, 20), (-90, 40)])])
    assert _reddish_pixels(m) > bare + 10, "no hazard on the disc"
    img = m.grab().toImage()
    corner = img.pixelColor(2, 2)
    assert corner.red() < 20 and corner.green() < 40 and corner.blue() < 60, \
        "space around the disc is no longer dark ground"
def test_the_fir_bake_loads_and_covers_the_world():
    """262 FIRs share ~926 arcs in the AWC source; a bake far off those
    numbers is a truncated download, not an update."""
    lines = geo.fir_lines()
    assert 800 < len(lines) < 1100, f"{len(lines)} arcs"
    verts = sum(len(a) for a, _b in lines)
    assert 10000 < verts < 20000, f"{verts} vertices"
    lons = [x for a, _b in lines for x in a]
    lats = [y for _a, b in lines for y in b]
    assert min(lats) >= -90 and max(lats) <= 90
    # The source keeps dateline-crossing FIRs continuous by running past
    # 180 — the drawer depends on that, so the bake must preserve it.
    assert max(lons) > 180
    assert lines is geo.fir_lines(), "read once, kept"


def test_a_missing_fir_bake_is_an_empty_tuple(monkeypatch):
    """No coarse fallback exists for furniture; the failure mode is a map
    without FIR lines, never an exception in a paint path."""
    monkeypatch.setattr(geo, "_FIR_CACHE", {}, raising=False)
    monkeypatch.setattr(geo, "_FIR_FILE", "does_not_exist.npz")
    assert geo.fir_lines() == ()


def _diff_pixels(img_a, img_b, x0=0, x1=None):
    n = 0
    x1 = img_a.width() if x1 is None else x1
    for y in range(0, img_a.height(), 2):
        for x in range(x0, x1, 2):
            if img_a.pixelColor(x, y) != img_b.pixelColor(x, y):
                n += 1
    return n


def test_context_lines_paint_and_the_dateline_copy_paints():
    m = _aviation_map([])
    before = m.grab().toImage()
    # One boundary leg east of the antimeridian, the bake's convention.
    m.set_context_lines((((185.0, 190.0), (40.0, 60.0)),))
    after = m.grab().toImage()
    r = m._map_rect()
    seam_x = int(m._lon2x(-160, r))
    assert _diff_pixels(before, after) > 0, "nothing painted at all"
    assert _diff_pixels(before, after, 0, seam_x) > 0, \
        "the -360° copy did not paint west of the seam"
    m.set_context_lines(())
    assert _diff_pixels(before, m.grab().toImage()) == 0, "clear clears"


# ---------------------------------------------------------------------------
# the state / province borders
# ---------------------------------------------------------------------------
def test_the_state_bake_is_the_inland_boundary_only():
    """The edges two admin-1 polygons SHARE, and nothing else. A polygon's
    own outline retraces the shore around every seaboard state, and this
    layer is drawn in a hand that is deliberately not the coastline's --
    baked off whole outlines, every coast in the country would grow a
    dashed copy of itself. South Florida is the check that fails first:
    all coastline, no state line."""
    lines = geo.state_lines()
    assert 3000 < len(lines) < 5000, f"{len(lines)} runs"
    verts = sum(len(a) for a, _b in lines)
    assert 300000 < verts < 450000, f"{verts} vertices"
    assert geo.state_lines_for_view((-82.5, -80.0, 25.5, 28.5)) == ((), 0)
    got, n = geo.state_lines_for_view((-85.0, -81.0, 30.0, 31.5))
    assert got and n > 20, "the Florida-Georgia line went missing"
    assert lines is geo.state_lines(), "read once, kept"


def _border_runs_through(lines, lon, lat, dlon=0.15, dlat=0.3):
    return sum(1 for a, b in lines
               if any(abs(x - lon) < dlon and abs(y - lat) < dlat
                      for x, y in zip(a, b)))


def test_the_lines_natural_earth_misfiles_are_in_the_bake():
    """Evan, 2026-10-02: "see how georgia's doesn't show up right". The
    lines layer files the Alabama-Georgia line (and twenty-three other US
    state lines) as a "statistical boundary" and leaves river borders out
    altogether, so the bake reads the edges two admin-1 polygons share
    instead -- a definition with no classes to get wrong."""
    lines = geo.state_lines()
    assert _border_runs_through(lines, -85.6, 34.5), "Alabama-Georgia"
    assert _border_runs_through(lines, -84.9, 34.99, dlat=0.03), \
        "Tennessee-Georgia between Chattanooga and Blairsville"
    assert _border_runs_through(lines, -92.75, 45.3, dlon=0.1, dlat=0.2), \
        "Minnesota-Wisconsin down the St. Croix"


def test_a_missing_state_bake_is_an_empty_tuple(monkeypatch):
    """Same degrade rule as the FIR furniture: a map with no inland borders,
    never an exception in a paint path."""
    monkeypatch.setattr(geo, "_STATE_LINE_CACHE", {}, raising=False)
    monkeypatch.setattr(geo, "_STATE_BOXES", {}, raising=False)
    monkeypatch.setattr(geo, "_STATE_FILE", "does_not_exist.npz")
    assert geo.state_lines() == ()
    assert geo.state_lines_for_view((-100.0, -90.0, 30.0, 40.0)) == ((), 0)


def test_the_borders_are_not_drawn_in_the_coastlines_hand():
    """Evan, 2026-09-09: "make them look different than the others". A
    coastline is the ground and a state line is an agreement about it;
    drawn in one hand the map cannot say which of the two it is showing."""
    m = _globe_map()
    pen = m._state_pen()
    assert pen.style() != Qt.PenStyle.SolidLine, "solid, like the shore"
    assert pen.dashPattern() == list(pm.STATE_DASH)
    assert pen.color() != QColor(pm.COAST_INK)
    # Lighter, too: a dash in the shore's own ink reads as a coastline that
    # has lost half its pixels rather than as a different kind of line.
    assert pen.color().lightness() > QColor(pm.COAST_INK).lightness()


def test_the_borders_come_in_with_the_zoom_and_not_before(monkeypatch):
    """A hairnet of the world's boundaries over a whole-earth disc says
    nothing. The same lines under a tight view are the only thing on the
    map that says which state you are over."""
    m = _globe_map()
    m._glat, m._glon = 34.0, -92.0        # Arkansas: borders on every side
    gate = pm.STATE_PX_PER_DEG

    def shot(z, px):
        m._gzoom = z
        monkeypatch.setattr(pm, "STATE_PX_PER_DEG", px)
        return m.grab().toImage()

    assert m._px_per_deg(m._map_rect()) < gate, "the panel starts too close"
    assert _diff_pixels(shot(1.0, gate), shot(1.0, 1e9)) == 0, \
        "borders drawn on a whole globe"
    assert _diff_pixels(shot(20.0, gate), shot(20.0, 1e9)) > 0, \
        "zoomed in and still no borders"


def test_a_dateline_view_keeps_the_borders_on_both_sides():
    """A globe facing the antimeridian asks for a box that runs past 180,
    and no bake indexed in -180..180 can answer for it whole. Split, it
    can. Samoa carries the only admin-1 boundary east of the seam, which
    makes it the entire test."""
    m = _globe_map()
    box = (170.0, 190.0, -20.0, -8.0)
    raw = geo.state_lines_for_view(box)[0]
    split = m._cull_lines(box, geo.state_lines_for_view)[0]
    assert len(split) > len(raw) + 10, (len(raw), len(split))


def test_the_borders_have_an_ink_budget(monkeypatch):
    """The gate says a degree has room to be read; it cannot say how much
    ground the pane is holding. At a fixed pixels per degree a 4K pane holds
    twice what a laptop does, and the whole world's boundaries are 90 ms a
    repaint — measured. The budget is what catches that."""
    m = _globe_map()
    m.resize(2560, 1400)
    m._glat, m._glon = 38.0, -97.0
    m._gzoom = 3.0
    r = m._map_rect()
    assert m._px_per_deg(r) >= pm.STATE_PX_PER_DEG, \
        "the pixels-per-degree gate would have caught this on its own"
    assert geo.state_lines_for_view(m._globe_view_box(r))[1] \
        > pm.STATE_MAX_VERTS
    over = m.grab().toImage()
    monkeypatch.setattr(pm, "STATE_PX_PER_DEG", 1e9)
    assert _diff_pixels(over, m.grab().toImage()) == 0, \
        "the budget was blown and the layer drew anyway"


def test_the_flat_frame_draws_them_too(monkeypatch):
    """One rule, both projections -- these are furniture, not a globe
    trick."""
    m = _aviation_map([])
    m.set_extent((-100.0, -84.0, 30.0, 40.0))
    assert m._px_per_deg(m._map_rect()) >= pm.STATE_PX_PER_DEG
    on = m.grab().toImage()
    monkeypatch.setattr(pm, "STATE_PX_PER_DEG", 1e9)
    assert _diff_pixels(on, m.grab().toImage()) > 0


def test_a_picker_that_asked_for_no_geography_gets_no_borders(monkeypatch):
    """The State Maps picker fills its own states as pickable shapes and
    passes coast=False. A second set of boundaries over those fills is
    noise it explicitly did not order."""
    m = pm.PickMap((-100.0, -84.0, 30.0, 40.0), coast=False)
    m.resize(900, 380)
    assert m._px_per_deg(m._map_rect()) >= pm.STATE_PX_PER_DEG
    on = m.grab().toImage()
    monkeypatch.setattr(pm, "STATE_PX_PER_DEG", 1e9)
    assert _diff_pixels(on, m.grab().toImage()) == 0


def test_the_fir_furniture_rides_only_the_aviation_mode():
    G = _gui()
    stub = _Stub([])
    lines = G.WeatherLauncherApp._specialty_fir_lines(stub, "Aviation")
    assert lines is geo.fir_lines() and len(lines) > 0
    for name in ("Tropical", "Climate", "Snow", "Windrose"):
        assert G.WeatherLauncherApp._specialty_fir_lines(stub, name) == ()


# ---------------------------------------------------------------------------
# the launcher's half, unbound — no window build for table questions
# ---------------------------------------------------------------------------
class _Stub:
    """Just enough launcher for the unbound methods: the cache, a no-op
    refresh (these tests must never touch the network), and the combos the
    airsig action aims."""

    def __init__(self, feats):
        self._airsig_feats = feats
        self._specialty_named_rows = {}

    def _airsig_refresh(self, force=False):
        pass

    def _flash_row(self, w):
        pass


def _gui():
    import frostbyte_gui as G
    return G


def test_hazards_only_ride_the_aviation_mode():
    G = _gui()
    stub = _Stub([{"kind": "SIGMET", "hazard": "TURB", "cat": "turb",
                   "lonlat": [(-95, 30), (-90, 35), (-85, 30)]}])
    for name in ("Tropical", "Climate", "Snow"):
        assert G.WeatherLauncherApp._specialty_airsig_hazards(stub, name) == []
        assert G.WeatherLauncherApp._specialty_airsig_legend(stub, name) == []
    feats = G.WeatherLauncherApp._specialty_airsig_hazards(stub, "Aviation")
    assert len(feats) == 1 and feats[0].kind == "hazard"


def test_a_hazard_click_carries_the_region_that_holds_it():
    G = _gui()
    stub = _Stub([
        {"kind": "SIGMET", "hazard": "CONVECTIVE", "cat": "convective",
         "lonlat": [(-95, 30), (-90, 35), (-85, 30)]},          # deep CONUS
        {"kind": "SIGMET", "hazard": "TURB", "cat": "turb",
         "lonlat": [(20, -30), (30, -25), (25, -35)]},          # no box: global
        {"kind": "SIGMET", "hazard": "TURB", "cat": "turb",
         "lonlat": [(170, 55), (-170, 55), (-170, 45), (170, 45)]},
    ])
    conus, glob, paza = \
        G.WeatherLauncherApp._specialty_airsig_hazards(stub, "Aviation")
    assert {k: v for k, v in conus.payload.items() if k != "detail"} == \
        {"kind": "airsig", "region": "conus", "region_key": "CONUS",
         "hazard": "convective"}
    assert glob.payload["region"] == "global"
    assert glob.payload["region_key"] == "GLOBAL"
    # The folded centroid of the Anchorage ring is at 180±, inside PACIFIC.
    assert paza.payload["region"] == "pacific"
    assert conus.solid, "a SIGMET draws solid"


def test_the_legend_counts_what_is_on_the_map():
    G = _gui()
    stub = _Stub([{"cat": "turb", "lonlat": [(0, 0), (1, 1), (2, 0)]},
                  {"cat": "turb", "lonlat": [(0, 0), (1, 1), (2, 0)]},
                  {"cat": "ash", "lonlat": [(0, 0), (1, 1), (2, 0)]}])
    entries = G.WeatherLauncherApp._specialty_airsig_legend(stub, "Aviation")
    assert [(t.split("  ")[0], rgb) for rgb, t in entries] == \
        [("Turbulence", live.cat_rgb("turb")),
         ("Volcanic Ash", live.cat_rgb("ash"))]
    assert "(2)" in entries[0][1] and "(1)" in entries[1][1]


def test_an_airsig_click_aims_region_and_hazard_filter():
    G = _gui()
    stub = _Stub([])
    stub.airsig_region = QComboBox()
    stub.airsig_region.addItems(["conus", "global", "atlantic", "pacific",
                                 "epac"])
    stub.airsig_hazard = QComboBox()
    stub.airsig_hazard.addItems(["all", "convective", "turb", "ice", "ifr",
                                 "ash"])
    G.WeatherLauncherApp._on_specialty_action(
        stub, {"kind": "airsig", "region": "pacific", "hazard": "turb"})
    assert stub.airsig_region.currentText() == "pacific"
    assert stub.airsig_hazard.currentText() == "turb"
    # A category the filter does not carry falls back to 'all', not a no-op
    # that leaves the previous filter silently active.
    G.WeatherLauncherApp._on_specialty_action(
        stub, {"kind": "airsig", "region": "conus", "hazard": "other"})
    assert stub.airsig_hazard.currentText() == "all"


def test_the_pacific_box_is_the_pacific_the_product_draws():
    """The picker box once sat over Alaska while region 'pacific' rendered
    100E–180 — a click that launched a chart of the other ocean. The box is
    pinned to the chart's own extent, in source so importing cartopy is not
    the price of the question."""
    src = open(_fb_sources.source("airsigmet_map"),
               encoding="utf-8").read()
    assert "'pacific':  {'extent': [100, 180, -20, 55]" in src
    box = next(b for b in D.SPECIALTY_MODES["Aviation"]["boxes"]
               if b["payload"]["value"] == "pacific")["box"]
    assert box == (100, 180, -20, 55)
