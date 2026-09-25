"""The picker maps: what they show, what they hit, and what they hand back.

THE PROBLEMS THESE PIN.

1. A picker has to show what the launcher is aimed at. A click used to light up
   for 550 ms and then the map went quiet — nothing on screen said which region
   the rows underneath were pointed at. The standing amber ring says it.

2. Which states are bright must be the same set that decides whether clicking
   one does anything (_SPECIALTY_STATES). The old canvas page kept a second
   hardcoded copy: identical the day it was written, free to drift after, and
   the drift is silent — a state goes bright while the click does nothing.

3. Overlapping targets must resolve the way a reader expects: the tight box
   nested inside the broad one, the city dot sitting on top of its state.

These used to run the picker pages' JavaScript under a stub canvas in node.
The pickers are QWidgets now, so the same questions are asked of the widget
directly — and the ring one is asked of actual pixels.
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

from PyQt6.QtCore import QPointF                                # noqa: E402
from PyQt6.QtWidgets import QApplication                        # noqa: E402

import fb_pickmap as pm                                         # noqa: E402
import fb_pickmap_data as D                                     # noqa: E402
import fb_pickmap_geo as geo                                    # noqa: E402

app = QApplication.instance() or QApplication(["frostbyte-tests"])

AMBER = (255, 176, 32)


def _region_map():
    m = pm.PickMap(D.WORLD_EXTENT, idle_text=D.REGION_IDLE)
    m.set_features(
        [pm.Box(k, lab, b[0], b[1], b[2], b[3], tip)
         for k, lab, b, tip, _disc in D.REGIONS]
        + [pm.Disc(k, lab, lat, tip) for k, lab, lat, tip in D.region_discs()])
    m.resize(900, 380)
    return m


def _state_map(active=("GA", "TX")):
    m = pm.PickMap(D.CONUS_EXTENT, idle_text=D.STATE_IDLE, coast=False)
    feats = []
    for code in sorted(geo.STATES):
        st = geo.STATES[code]
        feats.append(pm.Poly(f"st:{code}", st["name"], st["rings"],
                             active=code in active))
    feats.sort(key=lambda f: f.active)
    feats += [pm.Dot(f"ct:{c}", c, lon, lat)
              for c, lon, lat in D.POSTER_CITIES]
    m.set_features(feats)
    m.resize(900, 380)
    return m


def _amber_pixels(widget):
    """How much of the map is drawn in the 'aimed at' amber."""
    img = widget.grab().toImage()
    n = 0
    for y in range(0, img.height(), 2):
        for x in range(0, img.width(), 2):
            c = img.pixelColor(x, y)
            if (abs(c.red() - AMBER[0]) < 40 and abs(c.green() - AMBER[1]) < 40
                    and abs(c.blue() - AMBER[2]) < 60):
                n += 1
    return n


# ---------------------------------------------------------------------------
# the standing aim
# ---------------------------------------------------------------------------
def test_an_armed_region_draws_a_standing_ring():
    m = _region_map()
    before = _amber_pixels(m)
    m.set_armed("conus")
    assert _amber_pixels(m) > before


def test_clearing_the_aim_removes_the_ring():
    m = _region_map()
    bare = _amber_pixels(m)
    m.set_armed("conus")
    assert _amber_pixels(m) > bare
    m.set_armed(None)
    assert _amber_pixels(m) == bare
    assert m.armed() is None


def test_an_armed_state_draws_a_standing_ring():
    m = _state_map()
    before = _amber_pixels(m)
    m.set_armed("st:TX")
    assert _amber_pixels(m) > before


def test_arming_something_that_is_not_on_the_map_draws_nothing():
    """A key with no feature must not throw — the launcher arms from its own
    row registry, and a row can outlive the shape that used to point at it."""
    m = _region_map()
    bare = _amber_pixels(m)
    m.set_armed("no-such-region")
    assert _amber_pixels(m) == bare


# ---------------------------------------------------------------------------
# picking
# ---------------------------------------------------------------------------
def _at(m, lon, lat):
    r = m._map_rect()
    return QPointF(m._lon2x(lon, r), m._lat2y(lat, r))


def test_the_smallest_box_wins_where_they_overlap():
    """CONUS sits inside no one, but ATL and CONUS overlap off the Southeast
    coast; the tighter box has to stay reachable."""
    m = _region_map()
    assert m.pick_at(_at(m, -95, 39)).key == "conus"        # deep CONUS
    assert m.pick_at(_at(m, -40, 20)).key == "atl"          # open Atlantic


def test_a_disc_beats_the_band_behind_it():
    m = _region_map()
    r = m._map_rect()
    disc = next(f for f in m._features if f.key == "npolar")
    assert m.pick_at(m._disc_xy(disc, r)).key == "npolar"


def test_a_state_is_picked_by_its_outline_not_its_bounding_box():
    m = _state_map()
    assert m.pick_at(_at(m, -83.5, 32.8)).key == "st:GA"
    assert m.pick_at(_at(m, -86.8, 32.4)).key == "st:AL"
    # In the Gulf, well inside Florida's bounding box and well outside
    # Florida. A bounding-box test would call this a hit on the state.
    assert m.pick_at(_at(m, -84.0, 27.0)) is None


def test_a_city_dot_beats_the_state_under_it():
    m = _state_map()
    city, lon, lat = D.POSTER_CITIES[0]
    assert m.pick_at(_at(m, lon, lat)).key == f"ct:{city}"


def test_a_click_outside_the_map_hits_nothing():
    m = _state_map()
    assert m.pick_at(QPointF(2, 2)) is None


# ---------------------------------------------------------------------------
# the catalogs
# ---------------------------------------------------------------------------
def test_every_specialty_payload_names_a_whitelisted_target():
    """The mode tables are data. They can only reach widgets the launcher has
    explicitly allowed, so a table entry can never address the window at
    large — and a typo shows up here rather than as a click that does
    nothing."""
    import frostbyte_gui as gui
    combos = set(gui.WeatherLauncherApp._SPECIALTY_SET_COMBOS)
    points = set(gui.WeatherLauncherApp._SPECIALTY_POINT_TARGETS)
    for name, mode in D.SPECIALTY_MODES.items():
        for t in list(mode["boxes"]) + list(mode["badges"]):
            p = t["payload"]
            if p["kind"] == "set":
                assert p["combo"] in combos, f"{name}: {p['combo']}"
        if mode["point"]:
            for target in mode["point"]["targets"]:
                assert target in points, f"{name}: {target}"


def test_every_region_box_has_a_row_to_jump_to():
    """A box whose key is not in the launcher's row registry would flash and
    then go nowhere."""
    import frostbyte_gui as gui
    src = open(gui.__file__, encoding="utf-8").read()
    for key, _label, _box, _tip, _disc in D.REGIONS:
        assert f'self._region_rows["{key}"]' in src \
            or f"self._region_rows[{key!r}]" in src, key


def test_the_state_map_takes_its_bright_list_from_the_launcher():
    """Bright-vs-dim is the launcher's set, not a copy living beside the map."""
    import frostbyte_gui as gui
    active = {c.upper() for c in gui.WeatherLauncherApp._SPECIALTY_STATES}
    m = _state_map(active=active)
    on = {f.key[3:] for f in m._features if f.kind == "poly" and f.active}
    assert on == active & set(geo.STATES)
    assert "GA" in on and "KY" not in on


def test_the_geometry_covers_every_state_the_suite_claims():
    """A ported state with no outline is invisible on the map and unclickable,
    while its rows sit there working."""
    import frostbyte_gui as gui
    missing = {c.upper() for c in gui.WeatherLauncherApp._SPECIALTY_STATES} \
        - set(geo.STATES)
    assert not missing, f"no outline for {sorted(missing)}"


# ---------------------------------------------------------------------------
# The coastline the GUI draws
# ---------------------------------------------------------------------------
def test_the_coastline_scale_follows_the_view():
    """Evan: install the high-resolution coastline for the GUI, and the
    satellite product has the logic. sat.py's rule is 110m on a full disk,
    50m for a regional view, 10m on a tight crop -- both for detail ("the
    50m Natural Earth coast drops small islands outright... and renders the
    rest as blobs once a box is only a few degrees across") and for cost.

    Cost matters more here than it does there: cartopy clips for a chart,
    but the picker rebuilds its QPainterPath in Python on every repaint, and
    the whole 10m world is 387,232 vertices -- 348 ms a frame, measured,
    which is a map that lags under the cursor."""
    import fb_pickmap_geo as geo
    world, _n = geo.coast_for_view((-180, 180, -85, 85))
    assert world is geo.COAST_110M, "a full disk must stay on the coarse set"
    regional, _n = geo.coast_for_view((-125, -66, 24, 50))
    tight, _n = geo.coast_for_view((-161, -154, 18, 23))
    assert regional is not geo.COAST_110M and tight is not geo.COAST_110M


def test_the_fine_coastline_is_culled_to_the_view():
    """Nothing clips for a QPainter, so the polylines outside the box have
    to be dropped before the path is built, or the fine set costs its whole
    world price at every zoom."""
    import fb_pickmap_geo as geo
    view = (-161, -154, 18, 23)             # Hawaii
    lines, n = geo.coast_for_view(view)
    assert n < 5000, f"{n} vertices for a 7-degree box is not culled"
    for lons, lats in lines:
        assert max(lons) >= view[0] and min(lons) <= view[1]
        assert max(lats) >= view[2] and min(lats) <= view[3]


def test_the_fine_coastline_is_finer():
    """The point of the exercise: the bake the GUI drew was Natural Earth
    110m rounded to 0.1 deg -- 5,121 vertices for the whole planet."""
    import fb_pickmap_geo as geo
    assert sum(len(a) for a, _b in geo.COAST_110M) < 6000
    assert sum(len(a) for a, _b in geo.COAST) > 300000


def test_a_missing_coastline_file_falls_back_and_never_empties(monkeypatch):
    """A map with a coarse coastline is a map. A map with no geography is
    a bug that looks like a rendering failure."""
    import fb_pickmap_geo as geo
    monkeypatch.setattr(geo, "_COAST_CACHE", {}, raising=False)
    monkeypatch.setattr(geo, "_COAST_FILES", {"10m": "does_not_exist.npz"})
    assert geo.coast_at("10m") is geo.COAST_110M
