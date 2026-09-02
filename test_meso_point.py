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
"""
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
HERE = os.path.dirname(os.path.abspath(__file__))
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
    return G.MesoPointWindow()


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


def _detail(host, det, monkeypatch=None, result=None):
    import frostbyte_gui as G
    if monkeypatch is not None:
        import fb_station_report as sr
        monkeypatch.setattr(
            sr, "station_report",
            lambda sid, kind: host.asked.append((sid, kind)) or result)
    G.WeatherLauncherApp._on_meso_detail(host, det)
    return host._mesoptwin


def test_a_point_with_no_station_never_touches_the_network(monkeypatch):
    import fb_station_report as sr
    monkeypatch.setattr(sr, "station_report",
                        lambda *a: pytest.fail("went out for a report"))
    host = _Host()          # held: it parents the window, and a collected
    win = _detail(host, _DET)   # parent takes the dialog down with it
    assert "96.4 kt" in win.body.toPlainText()


def test_a_station_click_goes_and_gets_the_report(monkeypatch):
    host = _Host()
    win = _detail(host, dict(_DET, obs=_OBS), monkeypatch,
                  ("KATL 021552Z 18008KT", "NWS AWC (ADDS)"))
    assert host.asked == [("KATL", "metar")]
    assert "KATL 021552Z 18008KT" in win.body.toPlainText()


def test_a_failed_lookup_leaves_the_numbers_on_screen(monkeypatch):
    """The field values were in hand before the fetch; a network failure
    must not take them off the screen with it."""
    host = _Host()
    win = _detail(host, dict(_DET, obs=_OBS), monkeypatch,
                  (None, "the AWC returned no current METAR for KATL"))
    body = win.body.toPlainText()
    assert "96.4 kt" in body
    assert "no current METAR for KATL" in body


def test_the_window_is_kept_and_restocked(monkeypatch):
    host = _Host()
    first = _detail(host, _DET)
    assert _detail(host, dict(_DET, lat=10.0, lon=20.0)) is first
    assert "10.00N" in first._head.text(), "it was not restocked"


def test_junk_from_the_page_is_ignored():
    import frostbyte_gui as G
    host = _Host()
    for bad in (None, "nope", 3, []):
        G.WeatherLauncherApp._on_meso_detail(host, bad)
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
    body = src.split('cv.addEventListener("contextmenu"', 1)[1][:1400]
    assert re.search(r"if\s*\(!SG\)\s*\{", body), \
        "the point branch is no longer gated to non-storm mode"
    assert body.index("_pendingDetail") < body.index("stormAt"), \
        "the point branch must return before the storm hit-test"
