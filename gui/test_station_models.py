"""Station models on the Aviation picker's airports.

Evan: "i want station plot data on the map for each airport. these already
exist on the sfc chart." They did — the surface chart has plotted the model
for years — and the picker had the same fields on it as bare dots, so a map
naming 1,485 airports could not say what any of them was reporting.

THREE THINGS THESE PIN.

The DECODE. One shape for a plotted station across the whole suite, so a
field reads the same on the picker as on the chart the picker launches:
degrees Fahrenheit, the altimeter in inches, total sky cover as the greatest
coverage any layer reports, the ceiling as the lowest broken-or-worse base.

The PACK. Two station models must never overlap, at any zoom, projection or
panel size — the reserve is measured in pixels, so a tighter view simply
fits more of them, and the fullest report wins a slot first. And below the
scale that earns models at all, nothing is drawn and nothing is fetched: a
whole globe of them is soup, and asking a feed for numbers nothing will draw
is a request for nothing.

The MATCH. The dots are keyed by the table they came from ('sk:OUN') and the
reports come back keyed by ICAO ('KOUN'), which for an NWS office or a
BUFKIT field is not the same string. The join is the payload's own `icao`;
getting that wrong is a map where the models silently stop appearing.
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
import time

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PyQt6.QtWidgets import QApplication, QWidget           # noqa: E402

import fb_metar_live as ML                                  # noqa: E402
import fb_pickmap as pm                                     # noqa: E402

app = QApplication.instance() or QApplication(["frostbyte-tests"])


# One real AWC record, trimmed to the fields the model draws. Only the two
# clock fields are ours: [fetch_obs] drops a report older than three hours,
# so a hardcoded observation time makes this record stale the day after it is
# written and takes every test that expects it to SURVIVE the freshness
# filter down with it. Pinning them to the clock at import keeps the fixture
# a fresh report on any day; everything else is the record as it arrived, and
# the decode tests assert against those values.
_OBS_TIME = int(time.time()) - 1500             # a SPECI, 25 minutes old
PHLI = {
    "icaoId": "PHLI", "obsTime": _OBS_TIME,
    "reportTime": time.strftime("%Y-%m-%dT%H:%M:%S.000Z",
                                time.gmtime(_OBS_TIME)),
    "temp": 26.1, "dewp": 24.4, "wdir": 130, "wspd": 48, "wgst": 63,
    "visib": 3, "altim": 998.1, "wxString": "-RA BR", "lat": 21.9805,
    "lon": -159.3386, "elev": 32, "name": "Lihue Arpt, HI, US",
    "cover": "OVC", "fltCat": "MVFR",
    "clouds": [{"cover": "SCT", "base": 1600}, {"cover": "OVC", "base": 2400}],
    "rawOb": "SPECI PHLI 080725Z AUTO 13048G63KT 3SM -RA BR SCT016 OVC024",
}


def _ob(**over):
    """A decoded ob, with fields overridden for the case under test."""
    rec = dict(PHLI)
    rec.update(over)
    return ML.decode(rec)


# ---------------------------------------------------------------------------
# the decode
# ---------------------------------------------------------------------------
def test_a_record_decodes_into_the_shape_the_charts_plot():
    ob = _ob()
    assert ob["id"] == "PHLI"
    assert ob["atmp_f"] == pytest.approx(78.98, abs=0.01)   # 26.1 C
    assert ob["dewp_f"] == pytest.approx(75.92, abs=0.01)   # 24.4 C
    assert ob["altim_inhg"] == pytest.approx(29.47, abs=0.01)   # 998.1 hPa
    assert ob["wspd_kt"] == 48 and ob["gust_kt"] == 63
    assert ob["fltcat"] == "MVFR"
    assert ob["wx"] == "-RA BR"
    assert ob["raw"].startswith("SPECI PHLI")


def test_sky_cover_is_the_greatest_layer_and_the_ceiling_the_lowest_solid_one():
    """SCT016 over OVC024: the disc says overcast (8 oktas, the greatest any
    layer reports), and the ceiling is the OVERCAST base — 2,400 ft — not the
    scattered deck below it, which no pilot calls a ceiling."""
    ob = _ob()
    assert ob["sky"] == 8
    assert ob["ceil_hft"] == 24.0


def test_a_scattered_sky_has_cover_but_no_ceiling():
    ob = _ob(cover="SCT", clouds=[{"cover": "SCT", "base": 4000}])
    assert ob["sky"] == 3
    assert ob["ceil_hft"] is None


def test_an_obscured_sky_is_nine_oktas_and_not_an_overcast():
    """Fog hiding the layers is a different reading from eight oktas of
    cloud, and the model draws it differently (an X, not a full disc)."""
    ob = _ob(cover="OVX", clouds=[{"cover": "VV", "base": 200}])
    assert ob["sky"] == 9
    assert ob["ceil_hft"] == 2.0


@pytest.mark.parametrize("raw,want", [
    ("10+", 10.0),          # unlimited: the '+' means "at least"
    ("6+", 6.0),
    ("1 1/2", 1.5),         # the fraction a METAR writes
    ("3/4", 0.75),
    ("0.25", 0.25),
    (2, 2.0),
    (None, None),
    ("", None),
    ("M", None),            # missing, and it must not take the station down
])
def test_visibility_reads_every_spelling_the_feed_sends(raw, want):
    assert ML.parse_vis(raw) == want


@pytest.mark.parametrize("ceil_hft,vis_mi,want", [
    (40, 10, "VFR"),
    (25, 10, "MVFR"),       # 2,500 ft ceiling
    (8, 10, "IFR"),
    (4, 10, "LIFR"),
    (None, 4, "MVFR"),      # visibility alone can set the category
    (None, 0.5, "LIFR"),
    (None, None, None),     # and nothing observed stays nothing said
])
def test_the_flight_category_falls_back_to_the_rule_when_the_feed_is_silent(
        ceil_hft, vis_mi, want):
    assert ML.flight_category(None, ceil_hft, vis_mi) == want


def test_the_feeds_own_category_wins_over_the_fallback():
    """The AWC computes this from the full report; the rule here is only for
    the records that arrive without one."""
    assert ML.flight_category("IFR", 40, 10) == "IFR"


def test_a_record_with_nothing_in_it_is_not_an_observation():
    """A station reporting an id and a time and no weather is a heartbeat,
    and plotting an empty model at it would say it is clear and calm."""
    assert ML.decode({"icaoId": "KXYZ", "lat": 30, "lon": -90}) is None
    assert ML.decode({"temp": 10}) is None                 # nowhere to plot it
    assert ML.decode("not a record") is None


@pytest.mark.parametrize("wx,fam", [
    ("+TSRA", "ts"), ("FZRA", "fz"), ("-SN", "sn"), ("-RA BR", "ra"),
    ("BR", "fg"), ("BLDU", "du"), ("GR", "ip"), ("", ""), ("SQ", ""),
])
def test_present_weather_reduces_to_the_family_the_glyph_draws(wx, fam):
    assert ML.wx_family(wx) == fam


# ---------------------------------------------------------------------------
# the fetch
# ---------------------------------------------------------------------------
def test_a_long_id_list_is_split_into_requests_that_stay_urls(monkeypatch):
    asked = []

    def fake(params, _timeout):
        asked.append(params["ids"].split(","))
        return []

    monkeypatch.setattr(ML, "_query", fake)
    ids = ["K%03d" % i for i in range(620)]
    ML.fetch_obs(ids=ids, chunk=250)
    assert [len(c) for c in asked] == [250, 250, 120]
    assert [i for c in asked for i in c] == ids


def test_a_stale_report_is_dropped_rather_than_drawn(monkeypatch):
    """A plotted station model is read as current. A field whose last
    transmission was five hours ago should be a dot again, not a lie with a
    barb on it."""
    old = dict(PHLI, icaoId="KOLD", obsTime=1)     # 1970, by any clock
    monkeypatch.setattr(ML, "_query", lambda *_a: [dict(PHLI), old])
    got = ML.fetch_obs(ids=["PHLI", "KOLD"])
    assert set(got) == {"PHLI"}


def test_the_freshest_report_per_station_is_the_one_kept(monkeypatch):
    now = int(time.time())
    rows = [dict(PHLI, obsTime=now - 3000, temp=10.0),
            dict(PHLI, obsTime=now - 120, temp=20.0)]
    monkeypatch.setattr(ML, "_query", lambda *_a: rows)
    got = ML.fetch_obs(ids=["PHLI"])
    assert got["PHLI"]["atmp_f"] == pytest.approx(68.0)     # 20 C, the newer


def test_a_feed_that_is_down_costs_the_map_nothing(monkeypatch):
    monkeypatch.setattr(ML, "_query", lambda *_a: [])
    assert ML.fetch_obs(ids=["PHLI"]) == {}
    assert ML.fetch_obs(box=(-100, -90, 30, 40)) == {}


def test_a_box_around_the_dateline_asks_for_the_belt():
    """The API wants minLat,minLon,maxLat,maxLon inside ±180. A globe facing
    the seam has a box that runs past it, and a wrapped one would ask for
    everything BUT what is on screen."""
    assert ML._bbox_param((170, 190, 20, 40)) == "20.00,-180.00,40.00,180.00"
    assert ML._bbox_param((-100, -90, 30, 40)) == "30.00,-100.00,40.00,-90.00"
    assert ML._bbox_param(("x", 1, 2, 3)) is None


# ---------------------------------------------------------------------------
# the map
# ---------------------------------------------------------------------------
def _map(n=8, zoom=6.0, size=(1200, 700), spacing=1.0):
    """A globe with `n`x`n` airports on a grid over the middle of it, each
    reporting, at `spacing` degrees apart."""
    m = pm.PickMap((-180, 180, -85, 85), grat=30)
    m.resize(*size)
    m.set_projection("globe", (35.0, -95.0))
    m._gzoom = zoom
    dots, obs = [], {}
    for i in range(n):
        for j in range(n):
            key = "sk:%d_%d" % (i, j)
            lon = -95.0 + (i - n / 2) * spacing
            lat = 35.0 + (j - n / 2) * spacing
            dots.append(pm.Dot(key, "S%d%d" % (i, j), lon, lat, min_zoom=0,
                               payload={"icao": "K%d%d" % (i, j)}))
            obs[key] = dict(_ob(), lat=lat, lon=lon, id="K%d%d" % (i, j))
    m.set_features(dots)
    m.set_station_obs(obs)
    return m


def test_no_reports_means_no_models_and_the_dots_are_untouched():
    m = _map()
    m.set_station_obs({})
    assert m._plan_station_models(m._map_rect()) == {}


def test_a_whole_globe_draws_no_models_and_asks_for_none():
    """1,485 station models on a planet is soup, and the dots are the
    instrument once you are over a state. Below the scale that earns them
    the map draws nothing — and says it wants nothing, so opening the tab
    costs the AWC no request."""
    m = _map(zoom=1.0)
    assert m._px_per_deg(m._map_rect()) < pm.STATION_PX_PER_DEG
    assert m._plan_station_models(m._map_rect()) == {}
    assert m.visible_dots() == []


def test_zooming_in_reveals_them():
    m = _map(zoom=6.0)
    assert m._px_per_deg(m._map_rect()) >= pm.STATION_PX_PER_DEG
    assert m._plan_station_models(m._map_rect())
    assert m.visible_dots()


def test_two_models_can_never_land_on_top_of_each_other():
    """The packing rule, at the density that breaks a naive drawer: sixteen
    airports to a degree, which no zoom this map has could separate."""
    m = _map(n=14, zoom=8.0, spacing=0.12)
    plan = m._plan_station_models(m._map_rect())
    fw, fh = pm.STATION_FOOT
    pts = [(x, y) for x, y, _o, _lo, _la in plan.values()]
    assert len(pts) >= 1
    for i, (x0, y0) in enumerate(pts):
        for x1, y1 in pts[i + 1:]:
            assert abs(x0 - x1) >= fw or abs(y0 - y1) >= fh


def test_the_fullest_report_wins_the_slot_a_bare_one_wanted():
    """Where only one model fits, it should be the station with the most to
    say — not whichever the catalog happened to list first."""
    m = _map(n=2, zoom=8.0, spacing=0.02)
    obs = dict(m.station_obs())
    bare = "sk:0_0"
    obs[bare] = {k: (None if k not in ("id", "lat", "lon", "age_h") else v)
                 for k, v in obs[bare].items()}
    obs[bare]["atmp_f"] = 70.0
    m.set_station_obs(obs)
    plan = m._plan_station_models(m._map_rect())
    assert len(plan) == 1 and bare not in plan


def test_what_the_map_asks_for_covers_what_it_will_draw():
    """The fetch is aimed by visible_dots and the drawing packs again with
    its own ordering. If the second pass could pick a station the first did
    not ask about, models would blink out wherever the two disagreed."""
    m = _map(n=12, zoom=7.0, spacing=0.4)
    wanted = {f.key for f in m.visible_dots(limit=400)}
    drawn = set(m._plan_station_models(m._map_rect()))
    assert drawn and drawn <= wanted


def test_a_station_behind_the_globe_draws_nothing():
    m = _map(n=2, zoom=2.0)
    m._glon = 85.0                     # spin the grid onto the far side
    assert m._plan_station_models(m._map_rect()) == {}


def test_the_readout_says_what_the_station_is_reporting():
    m = _map(n=2, zoom=6.0)
    f = next(x for x in m._features if x.key in m.station_obs())
    html = m._hover_html(f)
    assert "79/76&#176;F" in html or "79/76°F" in html
    assert "130&#176; 48G63 kt" in html or "130° 48G63 kt" in html
    assert "MVFR" in html


def test_a_dot_with_no_report_reads_exactly_as_it_did_before():
    m = _map(n=2, zoom=6.0)
    m.set_station_obs({})
    f = m._features[0]
    assert "<br>" not in m._hover_html(f)


def test_the_frame_settling_announces_itself_once(qtbot=None):
    """A caller that fetches per view needs to know the frame moved — but a
    drag is one signal when the hand stops, not sixty on the way."""
    m = _map(n=2, zoom=6.0)
    seen = []
    m.viewChanged.connect(lambda box: seen.append(box))
    for _ in range(20):
        m._view_settled()
    assert seen == []                  # nothing until the timer fires
    m._view_timer.setInterval(0)
    m._view_timer.start()
    for _ in range(50):
        app.processEvents()
        if seen:
            break
    assert len(seen) == 1
    assert len(seen[0]) == 4


# ---------------------------------------------------------------------------
# the launcher's half
# ---------------------------------------------------------------------------
class _Host(QWidget):
    """Enough of the launcher for the METAR cache methods to run: the real
    methods, bound to a stub that owns only the state they touch."""

    _specialty_mode = "Aviation"

    def __init__(self, m):
        super().__init__()
        self._metar_obs = {}
        self._metar_ids = set()
        self._metar_at = 0.0
        self._metar_busy = False
        self._skewt_dots = list(m._features)
        self._specialty_panel = type("P", (), {"map": m})()
        self.ran = []

    def _metar_wanted_ids(self):
        return _gui().WeatherLauncherApp._metar_wanted_ids(self)

    def _metar_covered(self, want):
        return _gui().WeatherLauncherApp._metar_covered(self, want)

    def _specialty_station_obs(self):
        return _gui().WeatherLauncherApp._specialty_station_obs(self)

    def _run_ai(self, fn, done):
        self.ran.append(fn)
        done(fn())


def _gui():
    import frostbyte_gui as G
    return G


def test_the_join_is_by_icao_not_by_the_dots_own_code():
    """'OUN' the office and 'KOUN' the field are the same airport and not
    the same string. The dot's payload carries the ICAO for exactly this."""
    G = _gui()
    m = _map(n=2, zoom=6.0)
    m._features[0].payload["icao"] = "KOUN"
    m._features[0].key = "sk:OUN"
    host = _Host(m)
    host._skewt_dots = list(m._features)
    host._metar_obs = {"KOUN": dict(_ob(), id="KOUN")}
    got = G.WeatherLauncherApp._specialty_station_obs(host)
    assert set(got) == {"sk:OUN"}


def test_a_site_with_no_current_report_stays_a_dot():
    G = _gui()
    m = _map(n=2, zoom=6.0)
    host = _Host(m)
    host._metar_obs = {"KZZZ": dict(_ob(), id="KZZZ")}
    assert G.WeatherLauncherApp._specialty_station_obs(host) == {}


def test_a_map_with_no_room_for_models_asks_for_nothing(monkeypatch):
    G = _gui()
    m = _map(n=4, zoom=1.0)
    host = _Host(m)
    monkeypatch.setattr(G.fb_metar_live, "fetch_obs",
                        lambda **_kw: pytest.fail("fetched with no room"))
    assert G.WeatherLauncherApp._metar_wanted_ids(host) == []
    G.WeatherLauncherApp._metar_refresh(host)
    assert host.ran == []


def test_a_zoomed_map_fetches_the_airports_it_is_showing(monkeypatch):
    G = _gui()
    m = _map(n=4, zoom=7.0)
    host = _Host(m)
    asked = {}

    def fake(ids=None, **_kw):
        asked["ids"] = list(ids or [])
        return {i: dict(_ob(), id=i) for i in asked["ids"]}

    monkeypatch.setattr(G.fb_metar_live, "fetch_obs", fake)
    G.WeatherLauncherApp._metar_refresh(host)
    assert asked["ids"] and all(i.startswith("K") for i in asked["ids"])
    assert host._metar_obs and host._metar_ids == set(asked["ids"])
    assert m.station_obs()               # and they reached the map


def test_looking_again_at_the_same_frame_costs_no_second_request(monkeypatch):
    G = _gui()
    m = _map(n=4, zoom=7.0)
    host = _Host(m)
    calls = []

    def fake(ids=None, **_kw):
        calls.append(list(ids or []))
        return {i: dict(_ob(), id=i) for i in (ids or [])}

    monkeypatch.setattr(G.fb_metar_live, "fetch_obs", fake)
    G.WeatherLauncherApp._metar_refresh(host)
    G.WeatherLauncherApp._metar_refresh(host)
    assert len(calls) == 1


def test_a_spin_that_brings_new_airports_in_re_asks_while_still_fresh(
        monkeypatch):
    """Five minutes old and still current is not the same as still ABOUT
    what you are looking at."""
    G = _gui()
    m = _map(n=4, zoom=7.0)
    host = _Host(m)
    calls = []

    def fake(ids=None, **_kw):
        calls.append(list(ids or []))
        return {i: dict(_ob(), id=i) for i in (ids or [])}

    monkeypatch.setattr(G.fb_metar_live, "fetch_obs", fake)
    G.WeatherLauncherApp._metar_refresh(host)
    extra = [pm.Dot("sk:n%d" % i, "NEW%d" % i, -95.2 + i * 0.1, 35.2,
                    min_zoom=0, payload={"icao": "KNEW%d" % i})
             for i in range(6)]
    m.set_features(m._features + extra)
    host._skewt_dots = list(m._features)
    G.WeatherLauncherApp._metar_refresh(host)
    assert len(calls) == 2 and "KNEW0" in calls[1]


def test_a_frame_that_slid_by_one_field_does_not_re_ask(monkeypatch):
    """A hand on the globe pauses constantly. A settle that brought in a
    single new airport is the same frame, and asking again for four hundred
    reports to gain one is a request per pause."""
    G = _gui()
    m = _map(n=6, zoom=7.0)
    host = _Host(m)
    calls = []

    def fake(ids=None, **_kw):
        calls.append(list(ids or []))
        return {i: dict(_ob(), id=i) for i in (ids or [])}

    monkeypatch.setattr(G.fb_metar_live, "fetch_obs", fake)
    G.WeatherLauncherApp._metar_refresh(host)
    m.set_features(m._features + [pm.Dot("sk:new", "NEW", -95.05, 35.05,
                                         min_zoom=0,
                                         payload={"icao": "KNEW"})])
    host._skewt_dots = list(m._features)
    G.WeatherLauncherApp._metar_refresh(host)
    assert len(calls) == 1


def test_a_feed_that_answers_nothing_leaves_the_last_good_plot_up(monkeypatch):
    G = _gui()
    m = _map(n=4, zoom=7.0)
    host = _Host(m)
    monkeypatch.setattr(G.fb_metar_live, "fetch_obs",
                        lambda **_kw: {"K00": dict(_ob(), id="K00")})
    G.WeatherLauncherApp._metar_refresh(host)
    had = dict(host._metar_obs)
    monkeypatch.setattr(G.fb_metar_live, "fetch_obs", lambda **_kw: {})
    G.WeatherLauncherApp._metar_refresh(host, force=True)
    assert host._metar_obs == had
    assert host._metar_busy is False


def test_only_the_aviation_map_asks_the_awc(monkeypatch):
    G = _gui()
    m = _map(n=4, zoom=7.0)
    host = _Host(m)
    host._specialty_mode = "Snow"
    monkeypatch.setattr(G.fb_metar_live, "fetch_obs",
                        lambda **_kw: pytest.fail("fetched off Aviation"))
    G.WeatherLauncherApp._on_specialty_view(host, (0, 1, 0, 1))
    assert host.ran == []
