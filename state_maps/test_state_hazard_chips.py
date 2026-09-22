"""Hazard name chips on the state hazard maps stay next to their own polygons.

THE BUG THIS PINS. Each <ab>_wwa.py drops a name chip on every hazard polygon.
When two chips collided, the old rule moved the second straight up by 6% of the
map, twice, and placed it anyway. Training storms put warning boxes side by
side, so on a live Ohio flash-flood day the Knox County chip sat 0.63 deg --
about 70 km -- north of its box, near Mansfield. The three boxes below are that
day's, from the audit (the old rule put the chips 0.08, 0.36 and 0.63 deg above
the tops).

The placement now lives in one module, state_maps/state_hazard_chips.py, which
is safe to import (no network, no state data); the state scripts themselves are
never imported here. test_state_map_family.py checks that all 24 hazard maps
call it.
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
import sys

import matplotlib

matplotlib.use("Agg")

import cartopy.crs as ccrs                                    # noqa: E402
import matplotlib.pyplot as plt                               # noqa: E402
import pytest                                                 # noqa: E402
from shapely.geometry import box                              # noqa: E402

HERE = _fb_sources.ROOT
STATE_DIR = os.path.join(HERE, "state_maps")
if STATE_DIR not in sys.path:
    sys.path.insert(0, STATE_DIR)

import state_hazard_chips as chips                            # noqa: E402
import fb_softfail as sf                                      # noqa: E402

OHIO = [-85.4, -80.0, 38.0, 42.5]
# (minx, miny, maxx, maxy) of the three Flash Flood Warnings in the audit.
TRAINING = [(-82.10, 39.98, -81.55, 40.23),     # Coshocton/Guernsey/Muskingum
            (-82.15, 40.08, -81.70, 40.39),     # Coshocton/Muskingum
            (-82.64, 40.32, -82.18, 40.53)]     # Knox
FFW = "FLASH FLOOD\nWARNING"


@pytest.fixture
def ohio_ax():
    # The Ohio hazard map's frame, roughly: the map slot every state map uses
    # on a portrait-ish plate.
    fig = plt.figure(figsize=(16, 13), dpi=100)
    ax = fig.add_axes([0.09, 0.12, 0.83, 0.73], projection=ccrs.PlateCarree())
    ax.set_extent(OHIO, crs=ccrs.PlateCarree())
    yield ax
    plt.close(fig)


def _ring(b):
    return list(box(*b).exterior.coords)


def _gap(chip, b):
    """Distance in degrees between a chip rectangle (x, y, w, h) and a polygon
    bounding box: 0 when they touch or overlap."""
    x, y, w, h = chip
    minx, miny, maxx, maxy = b
    dx = max(minx - (x + w / 2), (x - w / 2) - maxx, 0.0)
    dy = max(miny - (y + h / 2), (y - h / 2) - maxy, 0.0)
    return max(dx, dy)


def _overlap(a, b):
    return (abs(a[0] - b[0]) < (a[2] + b[2]) / 2 - 1e-9
            and abs(a[1] - b[1]) < (a[3] + b[3]) / 2 - 1e-9)


def test_training_storm_chips_stay_against_their_own_boxes(ohio_ax):
    placed = []
    for b in TRAINING:
        txt = chips.draw_chip(ohio_ax, [_ring(b)], FFW, "#00441B", "white",
                              extent=OHIO, zorder=32, placed=placed)
        assert txt is not None
    assert len(placed) == 3
    dlat = OHIO[3] - OHIO[2]
    for chip, b in zip(placed, TRAINING):
        # The gap the design allows (PAD_FRAC of the map), not a step up the
        # map: the Knox chip used to be 0.63 deg from its box.
        assert _gap(chip, b) <= chips.PAD_FRAC * dlat + 1e-9, (chip, b)
    for i in range(3):
        for j in range(i + 1, 3):
            assert not _overlap(placed[i], placed[j]), (placed[i], placed[j])


def test_one_chip_is_one_text_at_the_hazard_zorder(ohio_ax):
    txt = chips.draw_chip(ohio_ax, [_ring(TRAINING[2])], FFW, "#00441B",
                          "white", extent=OHIO, zorder=32, placed=[])
    labels = [t for t in ohio_ax.texts if t.get_text() == FFW]
    assert labels == [txt]
    assert txt.get_zorder() == 32


def test_the_chip_size_is_measured_not_assumed(ohio_ax):
    """A two-line product name is taller than a one-liner and a long word is
    wider than a short one; a fixed fraction of the map knew neither."""
    w1, h1 = chips.chip_size(ohio_ax, "FLOOD WATCH")
    w2, h2 = chips.chip_size(ohio_ax, "SPECIAL WEATHER\nSTATEMENT")
    assert h2 > h1 * 1.5
    assert w2 > w1
    # Sanity against the page: a 7.5 pt chip on a 4.5-deg-tall map slot about
    # nine inches high is a few tenths of a degree, not a few degrees.
    assert 0.05 < h1 < 0.3 and 0.1 < w1 < 1.0


def test_a_chip_against_the_top_of_the_frame_hangs_below():
    size, placed = (0.35, 0.16), []
    b = (-82.0, 41.8, -81.5, 42.45)                  # top edge at the frame
    x, y = chips.choose_spot(b, (-81.75, 42.1), size, OHIO, placed)
    assert y + size[1] / 2 < b[1]


def test_a_boxed_in_chip_still_lands_next_to_its_polygon():
    """Every slot taken: the chip overlaps rather than wander off."""
    size = (0.35, 0.16)
    b = (-82.0, 40.0, -81.6, 40.3)
    crowd = [(-81.8, 40.4, 5.0, 5.0)]                 # one huge chip over every slot
    x, y = chips.choose_spot(b, (-81.8, 40.15), size, OHIO, crowd)
    assert _gap((x, y) + size, b) <= chips.PAD_FRAC * (OHIO[3] - OHIO[2]) + 1e-9


def test_a_side_by_side_collision_moves_sideways_first():
    size = (0.35, 0.16)
    b = (-82.0, 40.0, -81.8, 40.3)
    first = chips.choose_spot(b, (-81.9, 40.15), size, OHIO, [])
    x, y = chips.choose_spot(b, (-81.9, 40.15), size, OHIO, [first + size])
    assert y == pytest.approx(first[1])              # same row, above the box
    assert abs(x - first[0]) == pytest.approx(chips.SIDE_STEP * size[0])


def test_rings_with_no_area_draw_nothing(ohio_ax):
    assert chips.draw_chip(ohio_ax, [[(0, 0), (1, 1)]], FFW, "red", "white",
                           extent=OHIO) is None
    assert not ohio_ax.texts


# --- a chip that cannot be drawn is recorded, once per map ------------------
@pytest.fixture
def ledger(monkeypatch):
    monkeypatch.delenv("FB_SOFTFAIL", raising=False)
    sf.reset()
    sf._TOTALS.clear()
    sf._TOTALS.update({sf.LAYER: 0, sf.COSMETIC: 0})
    yield sf
    sf.reset()
    sf._TOTALS.update({sf.LAYER: 0, sf.COSMETIC: 0})   # no census line at exit


def test_a_lost_chip_reaches_the_softfail_ledger_once_per_map(ohio_ax, ledger):
    """Before, a failing chip left a WARNING in the log and nothing in the
    ledger or the exit census -- the silent failure bc43bcd was about. Now it is
    a recorded layer loss, but a fault that takes out every chip on the map is
    ONE lost layer, not one per warning."""
    for _ in range(5):
        chips.note_lost_chip(ohio_ax, ValueError("bad color"))
    lost = [e for e in ledger.entries() if e["name"] == "hazard name chips"]
    assert len(lost) == 1
    assert lost[0]["error"] == "ValueError: bad color"
    assert ledger.totals()[ledger.LAYER] == 1
