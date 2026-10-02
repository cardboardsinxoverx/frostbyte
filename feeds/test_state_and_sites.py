"""Two additions: what a state has out, and soundings picked off the globe.

THE STATE PICKER. Right-click a state and it says what the NWS has out over
it right now — the thing worth knowing BEFORE opening any map of it, and the
one question the picker could never answer. A poster city answers with the
weather actually being reported there, because a 7-day poster is a forecast
and this is what it starts from.

THE SOUNDING NETWORK. Evan: "i'd also like to have skewT's selectable from
the globe as well. regular NWS stations/airports and forecast soundings as
well." Two networks on the Aviation globe, and the difference between them
is not cosmetic: a radiosonde site launches a balloon and can answer for an
OBSERVED profile; a BUFKIT site is an airport NCEP writes model profiles
for and can only answer for a FORECAST one. Asking either for the other's
product comes back empty, which looks like a broken app rather than a
question the network cannot answer — so the dot carries which it is.

Both networks are ZOOM-GATED. 1,485 dots on a whole globe is soup; the same
dots over a state are the instrument.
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

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PyQt6.QtCore import QPointF                            # noqa: E402
from PyQt6.QtWidgets import (QApplication, QComboBox,       # noqa: E402
                             QLineEdit, QWidget)

import fb_alerts_live as AL                                 # noqa: E402
import fb_pickmap as pm                                     # noqa: E402
import fb_pickmap_data as D                                 # noqa: E402

app = QApplication.instance() or QApplication(["frostbyte-tests"])


def _gui():
    import frostbyte_gui as G
    return G


# ---------------------------------------------------------------------------
# what a state has out
# ---------------------------------------------------------------------------
_FEATS = [
    {"properties": {"event": "Heat Advisory", "severity": "Moderate",
                    "urgency": "Expected", "headline": "Heat Advisory until 8 PM",
                    "areaDesc": "Fulton; DeKalb; Cobb",
                    "senderName": "NWS Peachtree City GA",
                    "expires": "2026-09-02T20:00:00-04:00"}},
    {"properties": {"event": "Tornado Warning", "severity": "Extreme",
                    "headline": "Tornado Warning until 3:15 PM",
                    "areaDesc": "Bartow", "senderName": "NWS Peachtree City GA"}},
    {"properties": {"event": "", "headline": "nameless"}},   # dropped
]


class _Resp:
    def __init__(self, payload, boom=False):
        self._p, self._boom = payload, boom

    def raise_for_status(self):
        if self._boom:
            raise OSError("503")

    def json(self):
        return self._p


def _serve(monkeypatch, feats, boom=False):
    import requests
    seen = {}

    def _get(url, params=None, timeout=15, headers=None):
        seen["url"], seen["params"] = url, params
        return _Resp({"features": feats}, boom)

    monkeypatch.setattr(requests, "get", _get)
    return seen


def test_alerts_come_back_loudest_first(monkeypatch):
    seen = _serve(monkeypatch, _FEATS)
    out = AL.active_alerts("ga")
    assert [a["event"] for a in out] == ["Tornado Warning", "Heat Advisory"], \
        "an Extreme under a Moderate is a list that buried its headline"
    assert seen["params"] == {"area": "GA", "status": "actual"}
    assert out[0]["sender"] == "NWS Peachtree City GA"


def test_a_quiet_state_and_a_dead_feed_are_different_answers(monkeypatch):
    _serve(monkeypatch, [])
    assert AL.active_alerts("GA") == []          # quiet
    _serve(monkeypatch, [], boom=True)
    assert AL.active_alerts("GA") is None        # unreachable


def test_a_bad_area_never_leaves_the_house(monkeypatch):
    import requests
    monkeypatch.setattr(requests, "get", lambda *a, **k: pytest.fail("asked"))
    for bad in ("", "GEORGIA", "G", "1A", None):
        assert AL.active_alerts(bad) is None


def test_the_summary_keeps_the_headline_and_trims_the_county_list(monkeypatch):
    _serve(monkeypatch, _FEATS)
    lines = AL.summarize(AL.active_alerts("GA"))
    assert "Tornado Warning until 3:15 PM" in lines[0]
    # areaDesc is every county; a state-wide alert names dozens.
    assert "Fulton +2 more" in lines[1]
    assert "DeKalb" not in lines[1]
    # An NWS headline usually ends "...by NWS Peachtree City GA" already.
    assert lines[0].count("NWS Peachtree City GA") == 1
    said = AL.summarize([{"headline": "Heat Advisory until 8 PM",
                          "event": "Heat Advisory", "area": "",
                          "sender": "NWS Peachtree City GA"}])
    assert said[0].endswith("NWS Peachtree City GA"), \
        "a headline that omits the office should still name it"


class _StateHost(QWidget):
    """Stands in for the launcher: it defines the one thing that must not be
    real (the off-thread runner) and BORROWS the rest, so a handler calling
    a sibling method is exercised rather than stubbed past."""

    _mappointwin = None

    def _run_ai(self, work, done):
        # AiWorker's contract: it catches and hands `done` a None.
        try:
            done(work())
        except BaseException:                                  # noqa: BLE001
            done(None)

    def __getattr__(self, name):
        fn = getattr(_gui().WeatherLauncherApp, name, None)
        if fn is None or not callable(fn):
            raise AttributeError(name)
        return fn.__get__(self)


def _right_click_state(host, monkeypatch, alerts, code="GA"):
    import fb_alerts_live as al
    monkeypatch.setattr(al, "active_alerts", lambda c: alerts)
    G = _gui()
    feat = pm.Poly("st:%s" % code, "Georgia (GA)", (),
                   payload={"kind": "state", "code": code, "active": True})
    G.WeatherLauncherApp._on_state_detail(host, feat)
    return host._mappointwin


def test_right_clicking_a_state_lists_what_is_out(monkeypatch):
    host = _StateHost()
    win = _right_click_state(host, monkeypatch, [
        {"event": "Tornado Warning", "severity": "Extreme",
         "headline": "Tornado Warning until 3:15 PM", "area": "Bartow",
         "sender": "NWS Peachtree City GA", "urgency": "", "expires": ""}])
    body = win.body.toPlainText()
    assert "Georgia (GA)" in win._head.text()
    assert "ACTIVE NOW  (1)" in body
    assert "Tornado Warning until 3:15 PM" in body


def test_a_quiet_state_says_nothing_active_not_nothing(monkeypatch):
    host = _StateHost()
    win = _right_click_state(host, monkeypatch, [])
    assert "nothing active" in win.body.toPlainText()


def test_an_unreachable_feed_does_not_read_as_quiet(monkeypatch):
    host = _StateHost()
    win = _right_click_state(host, monkeypatch, None)
    body = win.body.toPlainText()
    assert "could not reach" in body
    assert "nothing active" not in body


def test_a_city_dot_answers_with_what_is_being_reported(monkeypatch):
    import fb_station_report as sr
    G = _gui()
    host = _StateHost()
    city = D.POSTER_CITIES[0][0]
    asked = []
    monkeypatch.setattr(sr, "nearest_metar", lambda la, lo: (
        asked.append((la, lo)) or {"id": "KRMG", "name": "Rome", "km": 3.1,
                                   "raw": "METAR KRMG 021153Z 00000KT"}))
    G.WeatherLauncherApp._on_state_detail(host, pm.Dot(
        "ct:" + city, city, 0, 0, payload={"kind": "city", "city": city}))
    assert asked, "the city's own coordinates were never used"
    assert "METAR KRMG" in host._mappointwin.body.toPlainText()


def test_an_unknown_city_is_not_a_crash():
    G = _gui()
    host = _StateHost()
    G.WeatherLauncherApp._on_state_detail(host, pm.Dot(
        "ct:x", "x", 0, 0, payload={"kind": "city", "city": "Nowhere, ZZ"}))
    assert host._mappointwin is None


# ---------------------------------------------------------------------------
# the sounding network on the globe
# ---------------------------------------------------------------------------
class _SiteHost(QWidget):
    _skewt_dots = None
    _RAOB_ZOOM = 1.8
    _BUFKIT_ZOOM = 4.0

    def __init__(self):
        super().__init__()
        self._specialty_named_rows = {}
        self.aimed_series = []

    def _flash_row(self, w):
        pass

    def _aim_time_series(self, d):
        # The quiet half of a pick (the Time Series rows); only that it was
        # handed the site is this file's business.
        self.aimed_series.append(d.get("code"))


def _dots():
    G = _gui()
    host = _SiteHost()
    return G.WeatherLauncherApp._specialty_skewt_dots(host, "Aviation"), host


def test_both_networks_land_on_the_aviation_globe():
    dots, _h = _dots()
    kinds = {}
    for d in dots:
        kinds[d.payload.get("type")] = kinds.get(d.payload.get("type"), 0) + 1
    assert kinds.get("Observed", 0) > 100, kinds
    assert kinds.get("Forecast", 0) > 1000, kinds
    assert all(d.key.startswith("sk:") for d in dots
               if d.payload.get("kind") == "skewt")


def test_the_metar_fields_ride_as_a_third_tier():
    """Evan, 2026-10-02: "i'd also like to show more ICAO stations." The
    world airport catalog comes in behind the two sounding networks:
    thousands of plain fields, each once, dimmer and gated deeper than a
    BUFKIT site, with nothing to launch and a kind of its own."""
    dots, host = _dots()
    fields = [d for d in dots if d.payload.get("kind") == "metar"]
    assert len(fields) > 5000, len(fields)
    assert all(d.key.startswith("ap:") for d in fields)
    assert all(d.payload["icao"] == d.payload["code"] for d in fields)
    assert all(d.min_zoom > host._BUFKIT_ZOOM for d in fields), \
        "the airports came in with the sounding sites"
    bufkit = [d for d in dots if d.payload.get("type") == "Forecast"][0]
    assert sum(fields[0].color) < sum(bufkit.color), "not dimmer"
    icaos = [str(d.payload["icao"]).upper() for d in dots]
    assert len(set(icaos)) == len(icaos), "a field has two dots"
    # Rome, GA: the station in the screenshot that asked for this.
    assert any(d.payload["icao"] == "KRMG" for d in dots)


def test_they_ride_only_the_aviation_mode():
    G = _gui()
    for name in ("Tropical", "Climate", "Snow"):
        assert G.WeatherLauncherApp._specialty_skewt_dots(
            _SiteHost(), name) == []


def test_the_catalog_is_built_once_and_kept():
    """Two static tables; rebuilding 1,485 features on every hazard refresh
    would be a stutter for nothing."""
    dots, host = _dots()
    G = _gui()
    assert G.WeatherLauncherApp._specialty_skewt_dots(host, "Aviation") is dots


def test_a_balloon_site_keeps_its_balloon():
    """Many RAOB sites are in the BUFKIT list too. The one that launches a
    balloon must not be demoted to a model-only site by the second table."""
    dots, _h = _dots()
    by_code = {d.payload["code"]: d for d in dots}
    import skewt_raob_sites as raob
    both = [c for c in raob.RAOB_SITES
            if c in by_code and by_code[c].payload["type"] != "Observed"]
    assert not both, f"{len(both)} radiosonde sites lost their balloon"
    assert by_code["ABQ"].payload["type"] == "Observed"


def test_the_networks_are_revealed_by_zooming():
    """1,485 dots on a whole globe is soup; over a state they are the
    instrument. And the world view belongs to the hazards."""
    dots, _h = _dots()
    raob = [d for d in dots if d.payload.get("type") == "Observed"][0]
    bufkit = [d for d in dots if d.payload.get("type") == "Forecast"][0]
    assert not raob.visible_at(1.0) and not bufkit.visible_at(1.0)
    assert raob.visible_at(2.5) and not bufkit.visible_at(2.5)
    assert bufkit.visible_at(5.0)


def _globe_with(dots, zoom):
    m = pm.PickMap(D.WORLD_EXTENT, grat=30)
    m.resize(900, 600)
    m.set_projection("globe", (35.0, -95.0))
    m.set_features(list(dots))
    m._gzoom = zoom
    return m


def test_a_gated_site_is_unpickable_until_it_is_drawn():
    """Not drawn must mean not pickable, or the map answers for something
    the eye cannot see."""
    site = pm.Dot("sk:ABQ", "ABQ", -106.62, 35.05, min_zoom=1.8,
                  payload={"kind": "skewt", "code": "ABQ"})
    m = _globe_with([site], 1.0)
    r = m._map_rect()

    def _at():
        # Recomputed per zoom: the globe magnifies about its centre, so an
        # off-centre site is under a different pixel at 3x than at 1x.
        return QPointF(*m._project(-106.62, 35.05, r)[:2])

    assert m.pick_at(_at()) is None, "picked a site that is not on screen"
    m._gzoom = 3.0
    assert m.pick_at(_at()).key == "sk:ABQ"


def test_picking_a_site_aims_the_row_and_the_type():
    G = _gui()
    host = _SiteHost()
    host.skewt_icao = QLineEdit()
    host.skewt_type = QComboBox()
    host.skewt_type.addItems(["Analysis", "Observed", "Forecast"])
    for code, want in (("ABQ", "Observed"), ("06D", "Forecast")):
        G.WeatherLauncherApp._on_specialty_action(
            host, {"kind": "skewt", "code": code, "type": want})
        assert host.skewt_icao.text() == code
        assert host.skewt_type.currentText() == want, \
            "a BUFKIT airport asked for an observed sounding comes back empty"
    assert host.aimed_series == ["ABQ", "06D"], \
        "a picked site should aim the Time Series rows too"


def test_picking_a_field_aims_the_series_and_leaves_the_skewt_row_alone():
    """A plain field has no profile to ask for: the click is the quiet
    half only. Writing it into the Skew-T row would set up a run that
    fails later for a reason the map caused."""
    G = _gui()
    host = _SiteHost()
    host.skewt_icao = QLineEdit("ABQ")
    G.WeatherLauncherApp._on_specialty_action(
        host, {"kind": "metar", "code": "KRMG", "icao": "KRMG",
               "lat": 34.35, "lon": -85.16})
    assert host.skewt_icao.text() == "ABQ"
    assert host.aimed_series == ["KRMG"]


def test_the_row_is_named_so_a_pick_can_flash_it():
    src = open(os.path.join(_fb_sources.ROOT, "frostbyte_gui.py"),
               encoding="utf-8").read()
    assert '_specialty_named_rows["skewt"]' in src


def test_a_right_click_on_a_site_asks_by_its_own_id_first(monkeypatch):
    import fb_station_report as sr
    G = _gui()
    host = _StateHost()
    asked = []
    monkeypatch.setattr(sr, "station_report",
                        lambda code, kind: asked.append(code) or
                        ("METAR KABQ 021152Z 00000KT", "NWS AWC"))
    monkeypatch.setattr(sr, "metar_history",
                        lambda *a, **k: ["METAR KABQ 021052Z 00000KT"])
    monkeypatch.setattr(sr, "taf_report",
                        lambda sid: "TAF KABQ 021120Z 0212/0318 00000KT")
    monkeypatch.setattr(sr, "taf_window", lambda raw, now=None: None)
    monkeypatch.setattr(sr, "nearest_metar",
                        lambda la, lo: pytest.fail("searched anyway"))
    G.WeatherLauncherApp._on_specialty_detail(host, pm.Dot(
        "sk:ABQ", "ABQ", -106.62, 35.05,
        payload={"kind": "skewt", "code": "ABQ", "icao": "KABQ",
                 "lat": 35.05, "lon": -106.62, "place": "Albuquerque, NM"}))
    assert asked == ["KABQ"], "it did not ask by the site's own id"
    win = host._mappointwin
    body = win.body.toPlainText()
    assert "METAR KABQ" in body and "REPORTING" in body
    # A sounding site that IS a terminal answers the aviation question too.
    # The column scrolls in its own box and the forecast sits under it.
    assert "METAR KABQ 021052Z" in win.history.toPlainText()
    assert win._hist_head.text().startswith("THE HOURS BEFORE IT")
    assert "TAF KABQ 021120Z 0212/0318" in win.tail.toPlainText()


def test_a_field_right_clicked_answers_with_its_own_obs(monkeypatch):
    """The same window the sounding sites get, headed as a field rather
    than a sounding site: a plain airport is not a profile location."""
    import fb_station_report as sr
    G = _gui()
    host = _StateHost()
    asked = []
    monkeypatch.setattr(sr, "station_report",
                        lambda code, kind: asked.append(code) or
                        ("METAR KRMG 021153Z 00000KT", "NWS AWC"))
    monkeypatch.setattr(sr, "metar_history", lambda *a, **k: [])
    monkeypatch.setattr(sr, "taf_report", lambda sid: None)
    monkeypatch.setattr(sr, "nearest_metar",
                        lambda la, lo: pytest.fail("searched anyway"))
    G.WeatherLauncherApp._on_specialty_detail(host, pm.Dot(
        "ap:KRMG", "KRMG", -85.16, 34.35,
        payload={"kind": "metar", "code": "KRMG", "icao": "KRMG",
                 "lat": 34.35, "lon": -85.16,
                 "place": "Richard B Russell Airport, Rome GA (US)"}))
    assert asked == ["KRMG"]
    win = host._mappointwin
    assert "KRMG — Richard B Russell" in win._head.text()
    assert "at the field" in win._sub.text()
    assert "METAR KRMG 021153Z" in win.body.toPlainText()


def test_a_site_that_does_not_report_falls_back_to_what_does(monkeypatch):
    """A BUFR profile location is not always a station; the honest answer is
    the nearest thing that IS reporting, labelled as such."""
    import fb_station_report as sr
    G = _gui()
    host = _StateHost()
    monkeypatch.setattr(sr, "station_report",
                        lambda code, kind: (None, "no METAR under K06D"))
    monkeypatch.setattr(sr, "metar_history", lambda *a, **k: [])
    monkeypatch.setattr(sr, "taf_report",
                        lambda sid: "TAF KBIS 021120Z 0212/0318 31012KT"
                        if sid == "KBIS" else None)
    monkeypatch.setattr(sr, "taf_window", lambda raw, now=None: None)
    monkeypatch.setattr(sr, "nearest_metar",
                        lambda la, lo: {"id": "KBIS", "name": "Bismarck",
                                        "km": 61.0, "raw": "METAR KBIS 021153Z"})
    G.WeatherLauncherApp._on_specialty_detail(host, pm.Dot(
        "sk:06D", "06D", -99.621, 48.884,
        payload={"kind": "skewt", "code": "06D", "icao": "K06D",
                 "lat": 48.884, "lon": -99.621, "place": "Rolla, ND"}))
    body = host._mappointwin.body.toPlainText()
    assert "NOT REPORTING ITSELF" in body
    assert "no METAR under K06D" in body
    assert "KBIS" in body and "61 km away" in body
    # The stand-in station answers the forecast question as well as the
    # observation one -- it is the nearest thing to this spot either way.
    assert "TAF KBIS 021120Z 0212/0318" in body
