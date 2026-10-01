"""Meteograms folded into Aviation: the rows that moved, and the one map
that now has to answer two questions.

The merge is cheap in wiring and expensive in GESTURE. Aviation's map
carries four region boxes that aim the AIR/SIGMET chart, and pick_at
resolves features before it will read bare map -- so the day the meteogram
rows arrived with their point mode, every click inside CONUS, the Atlantic,
the W Pacific or the EPAC belonged to a box and the point gesture was dead
over most of the places anyone would want a meteogram. Feature.max_zoom is
what makes both reachable, and these tests are the guard on it: out here
the map is a chart of REGIONS, past the depth the station dots appear at it
is a chart of PLACES.

The rest is bookkeeping the merge could quietly get wrong -- a row that
moved tab but not registry, a Generate bar that opens naming the wrong
product, an ICAO field filled with a code whose archive does not exist.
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

import fb_pickmap                                             # noqa: E402
import fb_pickmap_data as D                                   # noqa: E402
import frostbyte_gui as G                                     # noqa: E402
from PyQt6.QtWidgets import QApplication                      # noqa: E402


# One QApplication for the module, HELD -- a bare QApplication([]) whose
# return value nothing keeps is collected on the spot, and the next widget
# built without one aborts the interpreter.
@pytest.fixture(scope="module")
def app():
    return QApplication.instance() or QApplication([])


# --------------------------------------------------------------------------
# the map: one threshold, two meanings
# --------------------------------------------------------------------------
def test_the_box_ceiling_is_the_zoom_the_stations_appear_at():
    """Two numbers for one handover is two numbers to keep in step. The
    map's rule is meant to be sayable in one sentence: the moment the
    sounding dots come in, the region boxes let go of the click."""
    assert D.STATION_ZOOM == G.WeatherLauncherApp._RAOB_ZOOM


def test_every_aviation_region_box_carries_the_ceiling():
    """A box that missed it is a hole in the point gesture the exact size
    and shape of that region."""
    boxes = D.SPECIALTY_MODES["Aviation"]["boxes"]
    assert boxes, "Aviation lost its region boxes"
    missing = [b["label"] for b in boxes
               if b.get("max_zoom") != D.STATION_ZOOM]
    assert not missing, f"no ceiling on: {missing}"


def test_aviation_still_asks_for_a_point():
    """The half of the Meteograms mode that had to survive the merge."""
    point = D.SPECIALTY_MODES["Aviation"]["point"]
    assert point is not None, "the point gesture did not come across"
    assert set(point["targets"]) == {"fcst_meteo_loc", "gefs_plume_loc"}


def test_the_retired_mode_is_gone():
    """A mode table entry for a tab that no longer exists is a row nothing
    reads and everything has to keep true."""
    assert "Meteograms" not in D.SPECIALTY_MODES
    assert "Meteograms" not in D.CHIP_TIPS


def _box(max_zoom):
    return fb_pickmap.Box("conus", "CONUS", -125, -66, 24, 50,
                          payload={"kind": "set"}, max_zoom=max_zoom)


def test_a_box_stops_taking_the_click_past_its_ceiling():
    b = _box(D.STATION_ZOOM)
    assert b.visible_at(1.0), "the box must own the click on the world view"
    assert b.visible_at(D.STATION_ZOOM), "the ceiling itself is still box"
    assert not b.visible_at(D.STATION_ZOOM + 0.1), \
        "past the stations the click belongs to the place under the cursor"


def test_a_box_with_no_ceiling_is_unchanged():
    """Six other modes' boxes never asked for this. 0 means no ceiling, and
    a basin has to stay pickable however deep the globe is spun."""
    b = _box(0.0)
    assert b.visible_at(1.0) and b.visible_at(40.0)


def test_the_map_hands_the_click_over_at_depth(app):
    """The gate where it actually runs: pick_at, on a real PickMap holding
    a ceilinged box, with the frame zoomed past it."""
    m = fb_pickmap.PickMap(list(D.WORLD_EXTENT))
    m.resize(720, 360)
    m.set_features([_box(D.STATION_ZOOM)])
    m.set_point_mode("drop a point")
    r = m._map_rect()
    # Somewhere well inside CONUS, in widget coordinates.
    pos = _at(m, r, -95.0, 38.0)
    assert m.pick_at(pos) is not None, "the box should own this click"
    # Zoom the flat frame in on the same spot; the box must let go.
    m._view = [-100.0, -90.0, 33.0, 43.0]
    r = m._map_rect()
    assert m._zoom() > D.STATION_ZOOM
    assert m.pick_at(_at(m, r, -95.0, 38.0)) is None, \
        "the box is still eating the click at depth"


def _at(m, r, lon, lat):
    from PyQt6.QtCore import QPointF
    return QPointF(m._lon2x(lon, r), m._lat2y(lat, r))


# --------------------------------------------------------------------------
# the rows that moved
# --------------------------------------------------------------------------
@pytest.fixture(scope="module")
def win(app):
    w = G.WeatherLauncherApp()
    yield w
    w.close()


def test_there_is_no_meteograms_tab(win):
    sub = win.specialty_subtabs
    names = [win._sub_tab_name(sub, i) for i in range(sub.count())]
    assert "Meteograms" not in names, names
    assert "Aviation" in names


def test_all_four_rows_run_from_aviation(win):
    """Moved tab AND registry. A row registered under a tab that is gone
    has no Generate bar to reach and no rail to flash in."""
    labels = [lab for _row, lab, _fn, _gate in win._run_rows.get("Aviation", ())]
    for want in ("Meteogram", "Forecast meteogram", "Ensemble plume",
                 "Windrose"):
        assert want in labels, f"{want} did not arrive on Aviation: {labels}"


def test_the_bar_still_opens_on_skew_t(win):
    """Row 0 is what the shared Generate bar names when the tab is opened,
    and four rows arriving at the bottom must not have reshuffled that."""
    rows = win._run_rows["Aviation"]
    assert rows[0][1] == "Skew-T", rows[0][1]


def test_the_moved_rows_are_still_flashable_by_the_map(win):
    """The hub's point payload names these two; a name that reaches nothing
    is a click that fills a field and moves nothing on screen."""
    for key in ("fcst_meteo", "gefs_plume"):
        assert win._specialty_named_rows.get(key) is not None, key


def test_the_mos_row_sits_under_the_forecast_meteogram(win):
    """MOS joined Station Time Series on 2026-09-30, directly under the
    forecast meteogram: both answer "what next", one with the model's grid
    and one with the statistics a forecaster reads the model through."""
    labels = [lab for _row, lab, _fn, _gate in win._run_rows.get("Aviation", ())]
    assert "MOS guidance" in labels, labels
    assert labels.index("MOS guidance") == \
        labels.index("Forecast meteogram") + 1, labels
    assert win._specialty_named_rows.get("mos") is not None


# --------------------------------------------------------------------------
# one dot, five rows
# --------------------------------------------------------------------------
def test_a_station_dot_fills_every_row_it_can(win):
    """KATL is in the METAR catalog, so all five rows are honest."""
    win.meteogram_icao.setText("")
    win.windrose_icao.setText("")
    win.mos_icao.setText("")
    win._aim_time_series({"icao": "KATL", "code": "KATL",
                          "lat": 33.63, "lon": -84.44})
    assert win.meteogram_icao.text() == "KATL"
    assert win.windrose_icao.text() == "KATL"
    assert win.fcst_meteo_loc.text() == "KATL"
    assert win.gefs_plume_loc.text() == "KATL"
    assert win.mos_icao.text() == "KATL"


def test_a_site_with_no_metar_archive_leaves_those_rows_alone(win):
    """The BUFKIT half of the network is ~1350 points NCEP writes profiles
    for, and plenty of them have no observed history to plot. Filling the
    meteogram box with one is a run that fails minutes later for a reason
    the map caused -- so the gridded rows take the lat/lon and the archive
    rows keep what the reader put in them."""
    win.meteogram_icao.setText("KFFC")
    win.windrose_icao.setText("KFFC")
    win.mos_icao.setText("KFFC")
    win._aim_time_series({"icao": "ZZZZ", "code": "ZZZZ",
                          "lat": 40.0, "lon": -105.0})
    assert win.meteogram_icao.text() == "KFFC", "overwrote with a dead code"
    assert win.windrose_icao.text() == "KFFC", "overwrote with a dead code"
    assert win.mos_icao.text() == "KFFC", "overwrote with a dead code"
    assert win.fcst_meteo_loc.text() == "40/-105"
    assert win.gefs_plume_loc.text() == "40/-105"
