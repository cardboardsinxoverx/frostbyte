"""Right-click on the meso globe: a point explaining itself.

THE PROBLEM THIS PINS. The Aviation and Tropical globes answer a
right-click with the document behind the thing you clicked — a SIGMET's
bulletin, a cyclone's discussion. A FIELD map has no such thing: obs only
ride the three surface builds, and the other forty products draw nothing
that was ever written down. So on this globe the POINT is the subject, and
the answer is assembled from what the page already holds — plus, when the
click landed on a plotted station, that station's own report.

Two clocks are the thing to keep honest here. The build's valid time says
when the grids were good for; a METAR's own group says when the observer
took it. They routinely disagree by half an hour and that disagreement is
information, so the window must never merge them.

THREE PRODUCTS, ONE ASK. A current report says what the station is doing.
It cannot say how it got there — that is read down a column of the reports
behind it — and it cannot say what happens next, which is the TAF if the
field issues one. All three are fetched on one hop and shown verbatim; the
only computed thing is the one-line reading of the TAF's header, which sits
outside the quoted product because an expired TAF looks exactly like a
current one.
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
import json
import os
import re
import shutil
import subprocess

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PyQt6.QtWidgets import QApplication, QWidget          # noqa: E402

import fb_meso_web                                         # noqa: E402
import fb_station_report as SR                             # noqa: E402

app = QApplication.instance() or QApplication(["frostbyte-tests"])
HERE = _fb_sources.ROOT
HEADLESS = os.path.join(HERE, "gui_web", "fb_headless.js")


# ---------------------------------------------------------------------------
# the report fetch
# ---------------------------------------------------------------------------
class _Resp:
    def __init__(self, text, boom=False):
        self.text, self._boom = text, boom

    def raise_for_status(self):
        if self._boom:
            raise OSError("500")


def _served(monkeypatch, text, boom=False):
    import requests
    seen = {}

    def _get(url, params=None, timeout=15):
        seen["url"], seen["params"] = url, params
        return _Resp(text, boom)

    monkeypatch.setattr(requests, "get", _get)
    return seen


def test_a_metar_site_is_asked_of_the_awc_in_raw(monkeypatch):
    seen = _served(monkeypatch, "KATL 021552Z 18008KT 10SM FEW045 31/21 A2996")
    text, src = SR.station_report("katl", "metar")
    assert text.startswith("KATL 021552Z")
    assert "AWC" in src
    assert seen["params"]["ids"] == "KATL", "the id is not normalized"
    # raw, not the decoded JSON: the text IS the primary source, and it
    # carries its own day/hour group so it is self-dating.
    assert seen["params"]["format"] == "raw"


def test_a_buoy_is_asked_of_ndbc(monkeypatch):
    seen = _served(monkeypatch, "Station 41009\nWind: SE 12 kt")
    text, src = SR.station_report("41009", "buoy")
    assert "41009" in text and src == "NDBC"
    assert "ndbc.noaa.gov" in seen["url"] and "41009" in seen["url"]


def test_nothing_posted_is_not_a_crash(monkeypatch):
    _served(monkeypatch, "   ")
    text, why = SR.station_report("KXYZ", "metar")
    assert text is None and "KXYZ" in why


def test_a_dead_network_says_so_rather_than_raising(monkeypatch):
    _served(monkeypatch, "", boom=True)
    text, why = SR.station_report("KATL", "metar")
    assert text is None and why


def test_a_station_with_no_id_is_answered_without_a_request(monkeypatch):
    import requests
    monkeypatch.setattr(requests, "get", lambda *a, **k: pytest.fail("asked"))
    text, why = SR.station_report("", "metar")
    assert text is None and "no id" in why


def test_a_taf_is_asked_of_the_awc_in_raw(monkeypatch):
    seen = _served(monkeypatch, "TAF KATL 021120Z 0212/0318 18008KT P6SM SKC")
    assert SR.taf_report("katl").startswith("TAF KATL")
    assert seen["params"]["ids"] == "KATL"
    assert seen["params"]["format"] == "raw", "the TAF is the primary product"


def test_a_field_that_issues_no_taf_is_not_an_error(monkeypatch):
    """Most stations that report are not terminal forecast sites, so an
    empty answer here is the ordinary case and must read as one."""
    _served(monkeypatch, "")
    d = SR.station_dossier("KLZU", "metar")
    assert d["taf"] is None
    assert "KLZU" in d["taf_why"]
    assert "not terminal forecast sites" in d["taf_why"]


def test_the_taf_header_is_read_for_how_much_of_it_is_left():
    from datetime import datetime, timezone
    raw = "TAF KATL 041000Z 0410/0512 10004KT P6SM FEW250"
    note = SR.taf_window(raw, now=datetime(2026, 9, 4, 13, 0,
                                           tzinfo=timezone.utc))
    assert "issued 04/1000Z" in note
    assert "covers 04/10Z to 05/12Z" in note
    assert "3 h in" in note and "23 h still to run" in note


def test_a_taf_that_aged_out_says_so_loudly():
    """A stale TAF still being served looks exactly like a current one in
    the raw text; the reading is the only place that can say otherwise."""
    from datetime import datetime, timezone
    note = SR.taf_window("TAF KATL 041000Z 0410/0512 10004KT P6SM FEW250",
                         now=datetime(2026, 9, 6, 0, 0, tzinfo=timezone.utc))
    assert "EXPIRED" in note


def test_an_unreadable_taf_header_gives_no_reading_rather_than_raising():
    assert SR.taf_window("TAF KATL SOMETHING WENT WRONG") is None
    assert SR.taf_window("") is None


def test_the_history_drops_the_report_already_shown_above_it(monkeypatch):
    _served(monkeypatch, "\n".join([
        "METAR KATL 041052Z 18003KT 10SM FEW200 24/22 A3005",
        "METAR KATL 040952Z 19003KT 10SM CLR 24/22 A3004",
        "METAR KATL 040852Z 18004KT 10SM CLR 25/21 A3004"]))
    hist = SR.metar_history("KATL")
    assert len(hist) == 2 and hist[0].startswith("METAR KATL 040952Z")


def test_the_history_is_capped_so_a_speci_storm_cannot_bury_the_window(
        monkeypatch):
    _served(monkeypatch, "\n".join("SPECI KATL %04dZ" % i
                                   for i in range(40)))
    assert len(SR.metar_history("KATL", cap=8)) == 8


def test_the_dossier_reads_the_remarks_of_the_report_it_fetched(monkeypatch):
    """Decoded at the fetch, not in the window: the window's job is layout
    and it is handed everything already read."""
    monkeypatch.setattr(SR, "station_report", lambda sid, kind: (
        "METAR KATL 041152Z 18003KT A3005 RMK AO2 SLP162 58009", "NWS AWC"))
    monkeypatch.setattr(SR, "metar_history", lambda *a, **k: [])
    monkeypatch.setattr(SR, "taf_report", lambda sid: None)
    rows = dict(SR.station_dossier("KATL", "metar")["remarks"])
    assert rows["sea level pressure"] == "1016.2 mb"
    assert rows["3 h pressure change"] == "-0.9 mb"


def test_a_buoy_is_asked_for_neither_a_taf_nor_a_column(monkeypatch):
    """NDBC stations issue no terminal forecast, and a heading explaining
    that a buoy has no TAF would be noise rather than information."""
    calls = []
    monkeypatch.setattr(SR, "station_report",
                        lambda sid, kind: ("Station 41009", "NDBC"))
    monkeypatch.setattr(SR, "taf_report",
                        lambda sid: calls.append(sid) or "TAF 41009")
    monkeypatch.setattr(SR, "metar_history",
                        lambda *a, **k: calls.append("hist") or ["x"])
    d = SR.station_dossier("41009", "buoy")
    assert calls == [], "a buoy was asked for aviation products"
    assert d["taf"] is None and d["taf_why"] is None and d["history"] == []
    # NDBC posts a labelled block, not a coded one -- there is nothing to
    # decode and a "not decoded" row of the whole thing would be nonsense.
    assert d["remarks"] == []


# ---------------------------------------------------------------------------
# the window
# ---------------------------------------------------------------------------
_DET = {"lat": 33.64, "lon": -84.43, "title": "Global 300 mb Wind",
        "source": "GFS 0.25°", "valid": "02 Sep 2026 12Z",
        "name": "CONUS", "model": "NAM 3 km",
        "kt": 96.4, "dir": 262.0, "u_kt": -95.5, "v_kt": 13.4,
        "fv": 96.4, "flabel": "Wind Speed (kt)",
        "center": {"k": "L", "mb": 998, "lat": 36.0, "lon": -86.0,
                   "deg": 2.6}}
_OBS = {"id": "KATL", "k": "metar", "lat": 33.64, "lon": -84.43,
        "t": 88.0, "d": 70.0, "p": 1013.4, "ws": 8.0, "wd": 180.0}


def _win():
    import frostbyte_gui as G
    return G.PointWindow()


def test_the_point_window_reads_the_field_it_was_handed():
    w = _win()
    w.show_point(_DET)
    head, sub, body = w._head.text(), w._sub.text(), w.body.toPlainText()
    assert "33.64N" in head and "84.43W" in head
    assert "Global 300 mb Wind" in sub and "02 Sep 2026 12Z" in sub
    # WHICH product answered: 96 kt from NAM and 96 kt from GFS are not the
    # same claim, and the window must not hide which one it is.
    assert "CONUS" in sub and "NAM 3 km" in sub
    assert "96.4 kt" in body and "262" in body
    assert "-95 / 13 kt" in body or "-96 / 13 kt" in body
    assert "low 998 mb" in body and "km away" in body


def test_a_masked_point_says_so_instead_of_showing_nothing():
    w = _win()
    w.show_point({"lat": 0.0, "lon": 0.0, "title": "SBCAPE"})
    assert "no value at that point" in w.body.toPlainText()


def test_a_station_shows_what_was_plotted_and_then_its_own_report():
    w = _win()
    det = dict(_DET, obs=_OBS)
    w.show_point(det)
    body = w.body.toPlainText()
    assert "KATL" in w._head.text()
    assert "88 °F" in body and "70 °F" in body and "1013.4 mb" in body
    assert "asking" in body, "the report should be pending"
    w.show_point(det, report=("KATL 021552Z 18008KT 31/21 A2996", "NWS AWC"))
    body = w.body.toPlainText()
    assert "KATL 021552Z 18008KT 31/21 A2996" in body, "not verbatim"
    # The two clocks stay separate: the build's valid time and the report's
    # own. Merging them would hide a normal, informative disagreement.
    assert "02 Sep 2026 12Z" in w._sub.text()
    assert "its own time, not the build" in body


def test_a_station_that_sent_no_dewpoint_shows_a_blank_not_a_zero():
    """A station model's blanks are information."""
    w = _win()
    w.show_point(dict(_DET, obs={"id": "41009", "k": "buoy", "t": 81.0}))
    body = w.body.toPlainText()
    assert "81 °F" in body
    assert "dewpoint" not in body
    assert "buoy / C-MAN" in body


def test_a_report_that_could_not_be_had_says_why():
    w = _win()
    w.show_point(dict(_DET, obs=_OBS), why="NDBC has no current report")
    assert "NDBC has no current report" in w.body.toPlainText()


_TAF = ("TAF KATL 021120Z 0212/0318 18008KT P6SM FEW250\n"
        "  FM021600 10010KT P6SM SCT050", "NWS AWC (ADDS)",
        "issued 02/1120Z · covers 02/12Z to 03/18Z · 1 h in, 29 h to run")


def test_a_station_shows_the_column_behind_it_and_the_forecast_ahead():
    w = _win()
    w.show_point(dict(_DET, obs=_OBS),
                 report=("METAR KATL 021552Z 18008KT", "NWS AWC (ADDS)"),
                 history=["METAR KATL 021452Z 17006KT A2998",
                          "METAR KATL 021352Z 16005KT A3000"],
                 taf=_TAF)
    body, col, tail = (w.body.toPlainText(), w.history.toPlainText(),
                       w.tail.toPlainText())
    # Now, then how it got here, then where it is going -- the order a
    # forecaster reads a station in -- and since 2026-10-02 the three are
    # three boxes down the window, in that order.
    assert "THE STATION'S OWN REPORT" in body
    assert w._hist_head.text().startswith("THE HOURS BEFORE IT")
    assert tail.startswith("THE TERMINAL FORECAST")
    lay = w.layout()
    at = [lay.indexOf(x) for x in (w.body, w._hist_head, w.history, w.tail)]
    assert at == sorted(at) and -1 not in at
    assert "METAR KATL 021452Z 17006KT A2998" in col, "not verbatim"
    assert "FM021600 10010KT P6SM SCT050" in tail, "the TAF is not verbatim"
    # The reading of the header is FrostByte's, and says so by sitting
    # outside the product it describes.
    assert "FrostByte reads the header as" in tail
    assert tail.index("FrostByte reads") < tail.index("TAF KATL 021120Z")


def test_the_remarks_are_read_under_the_report_they_came_out_of():
    """The decoded rows are FrostByte's reading, so they must sit where the
    product they were read from can be checked against them -- and the
    heading must say whose reading it is."""
    w = _win()
    w.show_point(dict(_DET, obs=_OBS),
                 report=("METAR KATL 041152Z 18003KT A3005 RMK AO2 SLP162 "
                         "58009", "NWS AWC (ADDS)"),
                 remarks=[("sea level pressure", "1016.2 mb"),
                          ("3 h pressure change", "-0.9 mb")])
    body = w.body.toPlainText()
    assert "THE REMARKS, DECODED" in body
    assert "FrostByte's reading" in body
    assert body.index("THE STATION'S OWN REPORT") < body.index("THE REMARKS")
    assert "1016.2 mb" in body and "-0.9 mb" in body
    # Aligned like the plotted rows above it -- these are the same kind of
    # thing and reading them as one column is the point.
    assert "  sea level pressure    1016.2 mb" in body
    assert "  3 h pressure change   -0.9 mb" in body


def test_a_report_with_no_remarks_gets_no_heading():
    w = _win()
    w.show_point(dict(_DET, obs=_OBS), remarks=[],
                 report=("METAR KATL 041152Z 18003KT A3005", "NWS AWC"))
    assert "REMARKS" not in w.body.toPlainText()


def test_a_station_with_only_one_report_gets_no_trend_heading():
    """A heading promising a tendency, over the same METAR printed twice,
    is worse than no heading."""
    w = _win()
    w.show_point(dict(_DET, obs=_OBS), history=[],
                 report=("METAR KATL 021552Z 18008KT", "NWS AWC"))
    assert "THE HOURS BEFORE IT" not in w.body.toPlainText()


def test_a_station_that_issues_no_taf_still_gets_the_heading():
    """The absence is an answer about the station -- silence would read as
    a broken gesture."""
    w = _win()
    w.show_point(dict(_DET, obs=_OBS),
                 report=("METAR KLZU 021556Z 00000KT", "NWS AWC"),
                 taf_why="no current TAF under KLZU")
    body = w.body.toPlainText()
    assert "THE TERMINAL FORECAST" in body
    assert "no current TAF under KLZU" in body


def test_a_buoy_is_not_offered_a_terminal_forecast_at_all():
    w = _win()
    w.show_point(dict(_DET, obs={"id": "41009", "k": "buoy", "t": 81.0}),
                 report=("Station 41009", "NDBC"))
    assert "TERMINAL FORECAST" not in w.body.toPlainText()


# ---------------------------------------------------------------------------
# the launcher's half
# ---------------------------------------------------------------------------
class _Host(QWidget):
    _mesoptwin = None

    def __init__(self):
        super().__init__()
        self.asked = []

    def _run_ai(self, work, done):
        # AiWorker's contract: it catches and hands `done` a None.
        try:
            done(work())
        except BaseException:                                  # noqa: BLE001
            done(None)

    def _meso_point_window(self):
        import frostbyte_gui as G
        return G.WeatherLauncherApp._meso_point_window(self)


def _dossier(report=None, why=None, history=(), taf=None, taf_why=None,
             remarks=()):
    return {"report": report, "why": why, "history": list(history),
            "taf": taf, "taf_why": taf_why, "remarks": list(remarks)}


def _detail(host, det, monkeypatch=None, result=None):
    """`result` is the dossier the network hands back — ONE call, because a
    right-click that fetched the report, the column and the TAF separately
    would put the window through three redraws."""
    import frostbyte_gui as G
    if monkeypatch is not None:
        import fb_station_report as sr
        monkeypatch.setattr(
            sr, "station_dossier",
            lambda sid, kind: host.asked.append((sid, kind)) or result)
        monkeypatch.setattr(sr, "station_report",
                            lambda *a: pytest.fail("asked piecemeal"))
    G.WeatherLauncherApp._meso_point_dossier(host, det)
    return host._mesoptwin


def test_a_point_with_no_station_never_touches_the_network(monkeypatch):
    import fb_station_report as sr
    monkeypatch.setattr(sr, "station_dossier",
                        lambda *a: pytest.fail("went out for a report"))
    host = _Host()          # held: it parents the window, and a collected
    win = _detail(host, _DET)   # parent takes the dialog down with it
    assert "96.4 kt" in win.body.toPlainText()


def test_a_station_click_goes_and_gets_the_report(monkeypatch):
    host = _Host()
    win = _detail(host, dict(_DET, obs=_OBS), monkeypatch,
                  _dossier(report=("KATL 021552Z 18008KT", "NWS AWC (ADDS)"),
                           history=["KATL 021452Z 17006KT"], taf=_TAF,
                           remarks=[("sea level pressure", "1016.2 mb")]))
    assert host.asked == [("KATL", "metar")]
    body = win.body.toPlainText()
    assert "KATL 021552Z 18008KT" in body
    assert "KATL 021452Z 17006KT" in win.history.toPlainText()
    assert "TAF KATL 021120Z" in win.tail.toPlainText()
    assert "1016.2 mb" in body


def test_a_failed_lookup_leaves_the_numbers_on_screen(monkeypatch):
    """The field values were in hand before the fetch; a network failure
    must not take them off the screen with it."""
    host = _Host()
    win = _detail(host, dict(_DET, obs=_OBS), monkeypatch,
                  _dossier(why="the AWC returned no current METAR for KATL"))
    body = win.body.toPlainText()
    assert "96.4 kt" in body
    assert "no current METAR for KATL" in body


def test_the_window_is_kept_and_restocked(monkeypatch):
    host = _Host()
    first = _detail(host, _DET)
    assert _detail(host, dict(_DET, lat=10.0, lon=20.0)) is first
    assert "10.00N" in first._head.text(), "it was not restocked"


def test_junk_from_the_page_is_ignored():
    """Both entry points: the menu (_on_meso_detail is what the poll calls)
    and the dossier behind its first item."""
    import frostbyte_gui as G
    host = _Host()
    for bad in (None, "nope", 3, []):
        G.WeatherLauncherApp._on_meso_detail(host, bad)
        G.WeatherLauncherApp._meso_point_dossier(host, bad)
    assert host._mesoptwin is None


# ---------------------------------------------------------------------------
# the page: the right-click itself, driven under node
# ---------------------------------------------------------------------------
def _node():
    return shutil.which("node") or shutil.which("nodejs")


def _page(tmp_path):
    """A one-tile surface-style page carrying a station and an L centre."""
    import numpy as np
    gx, gy = np.meshgrid(np.arange(-100.0, -70.0, 1.0),
                         np.arange(25.0, 45.0, 1.0))
    u = np.full(gx.shape, 10.0)
    v = np.full(gx.shape, 5.0)
    t = fb_meso_web.tile(
        gx, gy, u, v, name="CONUS", source="NAM 3 km",
        centers=[{"lon": -86.0, "lat": 36.0, "k": "L", "mb": 998}],
        obs=[{"lon": -84.43, "lat": 33.64, "k": "metar", "id": "KATL",
              "t": 88.0, "d": 70.0, "p": 1013.4, "ws": 8.0, "wd": 180.0}])
    return fb_meso_web.emit(str(tmp_path), "point", [t],
                            meta={"title": "Surface", "source": "RAP",
                                  "valid": "02 Sep 2026 12Z"})


def _run(html_path, script, width=1280, height=800):
    node = _node()
    if node is None:
        pytest.skip("node not installed")
    harness = """
    const H = require(%s);
    const fs = require('fs');
    global.Image = function () {
      this.onload = null; this.onerror = null;
      Object.defineProperty(this, 'src', {set: function () {}});
    };
    const r = H.run(fs.readFileSync(%s, 'utf8'),
                    {width: %d, height: %d});
    %s
    """ % (json.dumps(HEADLESS), json.dumps(str(html_path)), width, height,
           script)
    res = subprocess.run([node, "-e", harness], capture_output=True, text=True,
                         timeout=180)
    assert res.returncode == 0, res.stderr
    return json.loads(res.stdout)


def test_the_page_hands_a_point_over_exactly_once(tmp_path):
    got = _run(_page(tmp_path), """
      const cv = r.el('cv');
      // Sweep for the pixel the station sits on, then right-click it.
      let spot = null, prevented = false;
      outer:
      for (var y = 40; y < 760; y += 5) {
        for (var x = 40; x < 1240; x += 5) {
          cv.dispatch('contextmenu', {clientX: x, clientY: y,
            preventDefault: function () { prevented = true; }});
          const d = r.window.FB_TAKE_DETAIL();
          if (d && d.obs) { spot = [x, y, d]; break outer; }
        }
      }
      console.log(JSON.stringify({spot: spot, prevented: prevented,
                                  second: r.window.FB_TAKE_DETAIL(),
                                  hud: r.el('hud').textContent}));
    """)
    assert got["spot"], "no station was reachable with a right-click"
    det = got["spot"][2]
    assert got["prevented"], ("Chromium's own menu would open over the map")
    assert det["obs"]["id"] == "KATL"
    assert abs(det["lat"] - 33.64) < 2 and abs(det["lon"] + 84.43) < 2
    # the point answer rides along with the station one
    assert det["title"] == "Surface" and det["valid"] == "02 Sep 2026 12Z"
    assert det["name"] == "CONUS" and det["model"] == "NAM 3 km"
    assert abs(det["kt"] - 21.7) < 1.0, det.get("kt")
    assert det["center"]["k"] == "L" and det["center"]["mb"] == 998
    assert got["second"] is None, "the ask was handed over twice"
    assert "KATL" in got["hud"]


def test_bare_map_still_explains_the_point(tmp_path):
    got = _run(_page(tmp_path), """
      const cv = r.el('cv');
      let hit = null;
      outer:
      for (var y = 40; y < 760; y += 11) {
        for (var x = 40; x < 1240; x += 11) {
          cv.dispatch('contextmenu', {clientX: x, clientY: y,
                                      preventDefault: function () {}});
          const d = r.window.FB_TAKE_DETAIL();
          if (d && !d.obs && d.kt !== undefined) { hit = d; break outer; }
        }
      }
      console.log(JSON.stringify({hit: hit}));
    """)
    assert got["hit"], "a right-click on open field answered nothing"
    assert "obs" not in got["hit"]
    assert got["hit"]["title"] == "Surface"


def test_the_meso_right_click_does_not_disturb_the_storm_one():
    """One page serves both globes. The storm branch is gated on SG and the
    point branch is the else — a page in storm mode must still hand over a
    text request and NOT a point."""
    src = open(os.path.join(HERE, "gui_web", "meso_globe.html"),
               encoding="utf-8").read()
    assert "FB_TAKE_DETAIL" in src and "FB_TAKE_TEXT" in src
    # 3000, not the handler's old length: the damage globe's report branch
    # sits ahead of both now, and it must stay ahead of the point ask (a
    # report page has no one collecting FB_TAKE_DETAIL).
    body = src.split('cv.addEventListener("contextmenu"', 1)[1][:3000]
    # rpCardAt: the report hit-test and its card, shared with the left click.
    assert body.index("rpCardAt") < body.index("_pendingDetail"), \
        "the report branch must answer before the point ask is queued"
    assert re.search(r"if\s*\(!SG\)\s*\{", body), \
        "the point branch is no longer gated to non-storm mode"
    assert body.index("_pendingDetail") < body.index("stormAt"), \
        "the point branch must return before the storm hit-test"


# ---------------------------------------------------------------------------
# the column of reports scrolls in its own box
# ---------------------------------------------------------------------------
_HIST = ["METAR KATL 021452Z 18008KT 30/21 A2997",
         "METAR KATL 021352Z 18007KT 29/21 A2998",
         "METAR KATL 021252Z 17006KT 27/21 A2999"]
_TAF1 = ("TAF KATL 021120Z 0212/0318 18008KT P6SM FEW250",
         "NWS AWC (ADDS)", None)


def test_the_column_scrolls_in_its_own_box_between_report_and_forecast():
    """Evan, 2026-10-02: "a scrollable box with as many obs as possible
    where this pink box is". Four hundred reports in the one text box
    pushed the TAF a fortnight down the page; in a box of their own the
    report above and the forecast below stay where they are."""
    w = _win()
    w.show_point(dict(_DET, obs=_OBS),
                 report=("KATL 021552Z 18008KT 31/21 A2996", "NWS AWC"),
                 history=_HIST, taf=_TAF1)
    body, col, tail = (w.body.toPlainText(), w.history.toPlainText(),
                       w.tail.toPlainText())
    assert "KATL 021552Z 18008KT" in body and "THE STATION'S OWN REPORT" in body
    assert col.splitlines() == _HIST, "the column is the raw lines, verbatim"
    assert "021452Z" not in body and "THE HOURS BEFORE IT" not in body
    assert w._hist_head.text().startswith("THE HOURS BEFORE IT — 3 reports")
    assert "newest first" in w._hist_head.text()
    assert tail.startswith("THE TERMINAL FORECAST")
    assert "TAF KATL 021120Z" in tail and "TAF KATL" not in body
    assert not w.history.isHidden() and not w.tail.isHidden()


def test_without_a_column_the_window_is_the_one_box_it_always_was():
    """A station with only its current report has no column; an empty
    frame under the report would say "broken" rather than "none"."""
    w = _win()
    w.show_point(dict(_DET, obs=_OBS),
                 report=("KATL 021552Z 18008KT 31/21 A2996", "NWS AWC"),
                 history=[], taf=_TAF1)
    body = w.body.toPlainText()
    assert "TAF KATL 021120Z" in body and "THE TERMINAL FORECAST" in body
    assert w.history.isHidden() and w.tail.isHidden() \
        and w._hist_head.isHidden()
    # And it goes back to one box after a station that had a column.
    w.show_point(dict(_DET, obs=_OBS), report=("KATL 021552Z", "NWS AWC"),
                 history=_HIST, taf=_TAF1)
    assert not w.history.isHidden()
    w.show_point(_DET)
    assert w.history.isHidden() and w.tail.isHidden()
    assert "96.4 kt" in w.body.toPlainText()


def test_sections_route_the_column_the_same_way():
    """The sectioned filler (the Aviation map's site window) and show_point
    share one router, so the column lands in the same box from either."""
    w = _win()
    w.show_sections("KRMG — Rome, GA", "Current surface observation", [
        ("REPORTING", ["METAR KRMG 021153Z 00000KT"]),
        ("THE REMARKS, DECODED", [("sea level pressure", "1018.7 mb")]),
        w.history_section(_HIST),
        w.taf_section(None, "no current TAF under KRMG")])
    body = w.body.toPlainText()
    assert "REPORTING" in body and "1018.7 mb" in body
    assert w.history.toPlainText().splitlines() == _HIST
    assert "no current TAF under KRMG" in w.tail.toPlainText()
    assert w.HISTORY_HEAD == w.history_section(_HIST)[0], \
        "the router and the section builder disagree on the heading"


def test_the_column_is_asked_for_everything_the_awc_has(monkeypatch):
    """Six hours and eight lines was the budget while the column shared a
    box with the TAF. The AWC stops at 400 reports whatever the hours, so
    a month is "all of it"; the cap is a backstop."""
    asked = []
    monkeypatch.setattr(SR, "metar_report",
                        lambda sid, hours=0: asked.append(hours) or
                        "\n".join("METAR KATL %04dZ" % i for i in range(500)))
    got = SR.metar_history("KATL")
    assert asked == [SR.HISTORY_HOURS] and SR.HISTORY_HOURS >= 720
    assert len(got) == SR.HISTORY_CAP == 400
    assert got[0] == "METAR KATL 0001Z", "the current report is not a trend"
