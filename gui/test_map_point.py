"""Right-click on the satellite and radar maps: what is under the point.

WHY THIS ONE IS SHAPED DIFFERENTLY. The Aviation, Tropical and Mesoanalysis
globes answer a right-click with the document behind the thing clicked, or
with the field the page is carrying there. These maps have neither: they are
PICTURES — imagery sectors and echo mosaics — and a sector is a crop, not a
product anyone wrote about.

So the question a picture actually raises is the one answered here: that is
a cloud top, or an echo, so what is happening on the ground under it? The
nearest reporting station says, verbatim.

AND THE OLD GESTURE SURVIVES. Right-click already listed the sector boxes
stacked under the cursor, and that is the only way to reach one buried under
three others. The new answer is added below it, never in place of it — the
first test here is that one.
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
from PyQt6.QtWidgets import (QApplication, QDialog,         # noqa: E402
                             QWidget)

import fb_station_report as SR                              # noqa: E402
import sector_map as SM                                     # noqa: E402

app = QApplication.instance() or QApplication(["frostbyte-tests"])


# ---------------------------------------------------------------------------
# the nearest-station lookup
# ---------------------------------------------------------------------------
_ROWS = [
    {"icaoId": "KLZU", "lat": 33.98, "lon": -83.95, "name": "Lawrenceville",
     "rawOb": "METAR KLZU 021156Z 00000KT 10SM CLR 24/ A3014",
     "reportTime": "2026-09-02 11:56:00"},
    {"icaoId": "KATL", "lat": 33.64, "lon": -84.43, "name": "Atlanta",
     "rawOb": "METAR KATL 021152Z 27003KT 10SM CLR 25/21 A3012",
     "reportTime": "2026-09-02 11:52:00"},
    # In the box, but with nothing to say: not an answer.
    {"icaoId": "KXXX", "lat": 33.65, "lon": -84.44, "rawOb": "  "},
]


class _Resp:
    def __init__(self, rows, boom=False):
        self._rows, self._boom = rows, boom

    def raise_for_status(self):
        if self._boom:
            raise OSError("500")

    def json(self):
        return self._rows


def _serve(monkeypatch, rows, boom=False):
    import requests
    seen = {}

    def _get(url, params=None, timeout=15):
        seen["url"], seen["params"] = url, params
        return _Resp(rows, boom)

    monkeypatch.setattr(requests, "get", _get)
    return seen


def test_the_nearest_station_is_the_nearest_one(monkeypatch):
    seen = _serve(monkeypatch, _ROWS)
    st = SR.nearest_metar(33.64, -84.43)
    assert st["id"] == "KATL", "it did not pick the closest"
    assert st["km"] < 5
    assert st["raw"].startswith("METAR KATL")
    # asked by BOX: the caller is a finger on a map with no station in mind
    lo, la = seen["params"]["bbox"].split(",")[:2]
    assert float(lo) < 33.64 and float(la) < -84.43


def test_a_station_with_nothing_to_report_is_not_an_answer(monkeypatch):
    """KXXX is nearer than KATL but sent an empty ob."""
    _serve(monkeypatch, _ROWS)
    assert SR.nearest_metar(33.65, -84.44)["id"] == "KATL"


def test_open_ocean_answers_none_rather_than_guessing(monkeypatch):
    _serve(monkeypatch, [])
    assert SR.nearest_metar(0.0, -140.0) is None


def test_a_dead_network_is_none_not_an_exception(monkeypatch):
    _serve(monkeypatch, [], boom=True)
    assert SR.nearest_metar(33.6, -84.4) is None


def test_a_nonsense_point_never_leaves_the_house(monkeypatch):
    import requests
    monkeypatch.setattr(requests, "get", lambda *a, **k: pytest.fail("asked"))
    assert SR.nearest_metar(None, None) is None


def test_the_distance_is_great_circle_not_degrees():
    """A degree of longitude at 60N is half one at the equator; ranking
    stations by raw degrees would pick the wrong one at high latitude."""
    near = SR._haversine_km(60.0, 0.0, 60.0, 1.0)
    far = SR._haversine_km(0.0, 0.0, 0.0, 1.0)
    assert near < far * 0.6


# ---------------------------------------------------------------------------
# the map's end: the old gesture survives, the new one is added
# ---------------------------------------------------------------------------
def _panel(extent, ppd=4.0, origin=(10.0, 20.0), cancelled=False):
    """A MapPanel with just its transform filled in — building a real one
    renders a basemap, and the geometry is a pure function of extent+ppd
    (its own docstring says so), so this is the whole of what is tested."""
    p = SM.MapPanel.__new__(SM.MapPanel)
    p.extent, p.ppd = list(extent), ppd
    p.x0, p.y0 = origin
    p.width = (extent[1] - extent[0]) * ppd
    p.height = (extent[3] - extent[2]) * ppd
    p._cancelled = cancelled
    return p


def _dialog(parent=None):
    """A live _BaseMapDialog without its heavy construction: QDialog's own
    __init__ makes the C++ object real, which is all these methods need."""
    d = SM._BaseMapDialog.__new__(SM._BaseMapDialog)
    QDialog.__init__(d, parent)
    return d


def test_the_panel_transform_runs_backwards():
    """lonlat_for is pos_for inverted; a point outside the panel's own
    rectangle belongs to another panel and must not be answered here."""
    p = _panel([-125.0, -65.0, 24.0, 50.0])
    for lon, lat in ((-95.0, 37.0), (-124.9, 24.1), (-65.1, 49.9)):
        got = p.lonlat_for(p.pos_for(lon, lat))
        assert got is not None
        assert abs(got[0] - lon) < 1e-6 and abs(got[1] - lat) < 1e-6
    assert p.lonlat_for(QPointF(p.x0 - 5, p.y0 - 5)) is None


def test_a_superseded_panel_never_answers_for_a_map_that_is_gone():
    d = _dialog()
    # Same scene rectangle, different geography: the rebuild moved the map
    # from the Atlantic to the Indian Ocean and cancelled the old panel.
    d._live_map_panels = [_panel([0.0, 10.0, 0.0, 10.0], 1.0, (0.0, 0.0),
                                 cancelled=True),
                          _panel([50.0, 60.0, 0.0, 10.0], 1.0, (0.0, 0.0))]
    lon, _lat = d.scene_to_lonlat(QPointF(5.0, 5.0))
    assert 50.0 <= lon <= 60.0, "answered from the dead panel's extent"


def test_no_live_panel_is_no_answer():
    assert _dialog().scene_to_lonlat(QPointF(1.0, 1.0)) is None


class _Launcher(QWidget):
    def __init__(self):
        super().__init__()
        self.calls = []

    def _on_map_point(self, lon, lat, sectors, which):
        self.calls.append((lon, lat, list(sectors), which))


def test_the_point_is_handed_up_to_whoever_can_answer():
    top = _Launcher()
    mid = QWidget(top)                       # the dialog's real parent chain
    d = _dialog(mid)
    d.setWindowTitle("Select satellite sector on map")
    assert d.explain_point(-84.4, 33.6, ["CONUS", "Southeast US"]) is True
    assert top.calls == [(-84.4, 33.6, ["CONUS", "Southeast US"],
                          "Select satellite sector on map")]


def test_a_standalone_dialog_finds_nobody_and_does_nothing():
    """The demo and the tests run these dialogs with no launcher over them;
    a right-click there must be a no-op, not a crash."""
    assert _dialog().explain_point(0.0, 0.0) is False


def test_the_disambiguation_menu_is_still_the_first_thing():
    """Right-click listed the boxes stacked under the cursor long before it
    explained anything, and that list is the ONLY way to reach a sector
    buried under three others. Asserted on the source because building the
    menu needs a live scene, a basemap render and a real click."""
    src = open(_fb_sources.source("sector_map"),
               encoding="utf-8").read()
    body = src.split("def contextMenuEvent", 1)[1][:2000]
    assert body.index("on_pick") < body.index("explain_point"), \
        "the sector entries must be built before the explain entry"
    assert "menu.addSeparator()" in body
    # and a right-click on nothing at all no longer dies on `if not hits`
    assert "if menu.isEmpty()" in body


# ---------------------------------------------------------------------------
# the launcher's end
# ---------------------------------------------------------------------------
class _Host(QWidget):
    _mappointwin = None

    def _run_ai(self, work, done):
        try:
            done(work())
        except BaseException:                                  # noqa: BLE001
            done(None)

    def _map_point_window(self):
        import frostbyte_gui as G
        return G.WeatherLauncherApp._map_point_window(self)


def _point(host, monkeypatch, station, sectors=("CONUS",), taf=None):
    import frostbyte_gui as G
    import fb_station_report as sr
    monkeypatch.setattr(sr, "nearest_metar", lambda la, lo: station)
    monkeypatch.setattr(sr, "taf_report", lambda sid: taf)
    monkeypatch.setattr(sr, "taf_window",
                        lambda raw, now=None: "covers 02/12Z")
    G.WeatherLauncherApp._on_map_point(host, -84.43, 33.64, list(sectors),
                                       "Select satellite sector on map")
    return host._mappointwin


_ST = {"id": "KATL", "name": "Atlanta", "km": 2.4,
       "raw": "METAR KATL 021152Z 27003KT 10SM CLR 25/21 A3012",
       "time": "2026-09-02 11:52:00"}


def test_a_right_click_shows_the_sectors_and_the_station(monkeypatch):
    host = _Host()
    win = _point(host, monkeypatch, _ST, ("CONUS", "Southeast US"))
    body = win.body.toPlainText()
    assert "33.64N" in win._head.text() and "84.43W" in win._head.text()
    assert "CONUS" in body and "Southeast US" in body
    assert "KATL" in body and "Atlanta" in body and "2 km away" in body
    assert "METAR KATL 021152Z 27003KT" in body, "the report is not verbatim"
    # the station's clock is its own, not the picture's
    assert "its own clock" in body


def test_open_ocean_says_so_rather_than_showing_an_empty_heading(monkeypatch):
    host = _Host()
    win = _point(host, monkeypatch, None)
    assert "no station within" in win.body.toPlainText()


def test_the_nearest_station_brings_its_terminal_forecast_with_it(monkeypatch):
    """A picture raises "what is it doing underneath"; the next question is
    always "and for how much longer"."""
    host = _Host()
    win = _point(host, monkeypatch, _ST,
                 taf="TAF KATL 021120Z 0212/0318 18008KT P6SM SKC")
    body = win.body.toPlainText()
    assert "THE TERMINAL FORECAST" in body
    assert "TAF KATL 021120Z 0212/0318 18008KT P6SM SKC" in body
    assert "covers 02/12Z" in body


def test_a_station_with_no_taf_leaves_no_empty_heading(monkeypatch):
    """Here the subject is the POINT, not the station -- the station is
    incidental, so "this one is not a terminal" is a distraction rather
    than an answer. (On the meso globe, where the station IS what was
    clicked, the same absence is worth saying.)"""
    host = _Host()
    win = _point(host, monkeypatch, _ST)
    assert "TERMINAL FORECAST" not in win.body.toPlainText()


def test_open_ocean_never_asks_for_a_forecast_it_has_no_station_for(
        monkeypatch):
    import fb_station_report as sr
    host = _Host()
    monkeypatch.setattr(sr, "nearest_metar", lambda la, lo: None)
    monkeypatch.setattr(sr, "taf_report",
                        lambda sid: pytest.fail("asked with no station"))
    import frostbyte_gui as G
    G.WeatherLauncherApp._on_map_point(host, -40.0, 30.0, ["Atlantic"], "x")
    assert "no station within" in host._mappointwin.body.toPlainText()


def test_a_click_on_no_sector_still_answers(monkeypatch):
    host = _Host()
    win = _point(host, monkeypatch, _ST, ())
    assert "(none here)" in win.body.toPlainText()
    assert "KATL" in win.body.toPlainText()


def test_the_window_is_kept_and_restocked(monkeypatch):
    host = _Host()
    first = _point(host, monkeypatch, _ST)
    again = _point(host, monkeypatch, _ST, ("Florida",))
    assert again is first
    assert "Florida" in first.body.toPlainText()


def test_the_map_point_window_is_not_the_meso_one(monkeypatch):
    """Two maps, two subjects, two windows — reading a satellite point must
    not blow away the meso point you were reading beside it."""
    import frostbyte_gui as G
    host = _Host()
    host._mesoptwin = None
    _point(host, monkeypatch, _ST)
    G.WeatherLauncherApp._meso_point_window(host)
    assert host._mesoptwin is not host._mappointwin
