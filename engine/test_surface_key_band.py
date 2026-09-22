"""The plate's bottom margin: the band every product's key lives in, and what
reserving it must not disturb."""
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
import matplotlib.lines as mlines

import weather_maps as wm

CONUS = tuple(wm.EXTENT)                     # the shipped domain, -125..-66.5 / 20..50
SQUAT = (-125.0, -66.0, 33.0, 45.0)          # so wide its box already has the room
SOUTHEAST = (-98.0, -76.0, 24.0, 39.0)       # fills the box top to bottom
DOMAINS = (CONUS, SQUAT, SOUTHEAST)


def _room_under_map(extent, **kw):
    """Inches between the map's drawn bottom edge and the top of whatever is
    parked at the bottom of the canvas (colorbar, city table, list plate)."""
    rect = kw.get('rect', wm.SFC_MAP_RECT)
    (fig_w, fig_h), r = wm.key_plate(extent, **kw)
    box_w, box_h = r[2] * fig_w, r[3] * fig_h
    drawn_h = min(box_h, box_w * ((extent[3] - extent[2]) /
                                  (extent[1] - extent[0])))
    map_bottom = r[1] * fig_h + (box_h - drawn_h) / 2.0   # cartopy centres it
    floor = kw.get('floor_frac', wm.CB_TOP_FRAC) * fig_h + kw.get('floor_in', 0.0)
    assert r[0] == rect[0] and r[2] == rect[2]            # x is never touched
    return map_bottom - floor


def _need(rows=1):
    return wm.KEY_LABEL_IN + wm.key_band_in(rows) + wm.KEY_GAP_IN


def test_the_key_fits_between_the_longitude_labels_and_what_is_below_it():
    """The whole point: labels, then the band, then clear air, then the
    colorbar — on CONUS, on a sector that fills its box, and on one so wide the
    box already had the room."""
    for extent in DOMAINS:
        assert _room_under_map(extent) >= _need() - 1e-9


def test_every_plate_in_the_suite_reserves_its_own_band():
    """The four geometries the products actually use: the house plate, the
    forecast plate's narrower rect, the upper-air plate (wider box, and a
    colorbar a notch lower), and the two-row dust key."""
    cases = [
        (dict(), 1),
        (dict(rect=(0.085, 0.16, 0.855, 0.75)), 1),
        (dict(rect=wm.UA_MAP_RECT, floor_frac=wm.UA_CB_TOP_FRAC), 1),
        (dict(rows=wm.DUST_KEY_ROWS), wm.DUST_KEY_ROWS),
        # The regional adapters' plate, and Europe's narrower 17-inch canvas —
        # the reservation is figured in INCHES, so a different width must not
        # change what the band costs.
        (dict(rect=(0.085, 0.16, 0.855, 0.75), figsize=(17.0, 11.0)), 1),
    ]
    for kw, rows in cases:
        for extent in DOMAINS:
            assert _room_under_map(extent, **dict(kw, rows=rows)) >= _need(rows) - 1e-9


def test_the_colorbarless_plates_measure_from_their_own_furniture():
    """An outlook has no colorbar — its key clears the CITY TABLE; a hazard
    chart's clears the list plate. Both are inch-measured, not fractional."""
    outlook = dict(figsize=(18.0, 13.4), rect=(0.08, (0.55 + 2.4) / 13.4,
                                               0.86, 9.46 / 13.4),
                   floor_frac=0.0, floor_in=2.4 + wm._CT_CAPTION_TOP_IN)
    hazard = dict(figsize=(18.0, 11.0), rect=(0.08, 0.55 / 11.0, 0.86, 9.46 / 11.0),
                  rows=wm.WWA_KEY_ROWS, floor_frac=0.0,
                  floor_in=wm._PANEL_BOT_IN + 1.9)
    for extent in DOMAINS:
        assert _room_under_map(extent, **outlook) >= _need() - 1e-9
        assert _room_under_map(extent, **hazard) >= _need(wm.WWA_KEY_ROWS) - 1e-9


def test_a_domain_with_slack_under_its_map_pays_nothing():
    """Cartopy centres a too-wide map in its box, and the slack below it IS the
    band — those plates come out at exactly the geometry they always had."""
    figsize, rect = wm.key_plate(SQUAT)
    assert figsize == wm.SFC_FIG_IN
    assert rect == list(wm.SFC_MAP_RECT)


def test_a_tall_domain_buys_the_band_from_the_canvas_not_the_map():
    """A sector that fills its box has no slack, so the FIGURE grows. The map
    keeps its inches — shrinking it instead is the thing this is avoiding."""
    (fig_w, fig_h), rect = wm.key_plate(SOUTHEAST)
    old_w, old_h = wm.SFC_FIG_IN

    assert fig_w == old_w and fig_h > old_h
    # Same map, same box, in inches.
    assert abs(rect[2] * fig_w - wm.SFC_MAP_RECT[2] * old_w) < 1e-9
    assert abs(rect[3] * fig_h - wm.SFC_MAP_RECT[3] * old_h) < 1e-9
    # Same clear air above it for the header, in inches.
    assert abs((1.0 - rect[1] - rect[3]) * fig_h
               - (1.0 - wm.SFC_MAP_RECT[1] - wm.SFC_MAP_RECT[3]) * old_h) < 1e-9
    # The growth is real room under the map, not a relabelling of the old gap.
    assert (rect[1] * fig_h) - (wm.SFC_MAP_RECT[1] * old_h) > wm.key_band_in(1)


def test_a_second_row_is_bought_too():
    """The dust and hazard keys reserve two rows; the plate has to be taller by
    exactly the extra row, not by nothing and not by a whole band."""
    (_w1, h1), _r1 = wm.key_plate(SOUTHEAST, rows=1)
    (_w2, h2), _r2 = wm.key_plate(SOUTHEAST, rows=2)
    assert abs((h2 - h1) - wm.KEY_ROW_IN / (1.0 - wm.CB_TOP_FRAC)) < 1e-9


def test_long_labels_shrink_the_type_instead_of_overrunning_the_row():
    """mode='expand' gives every column the same width, so one sentence-length
    label decides the row. The fit shrinks the type; it never goes below the
    floor, and it never inflates a key that already fits."""
    short = [mlines.Line2D([], [], label=t) for t in ('Cold Front', 'Warm Front')]
    assert wm._key_fit_fontsize(short, 15.48, 9, len(short)) == 9

    long = [mlines.Line2D([], [], label='Severe Thunderstorm Warning (until 9 PM)')
            for _ in range(10)]
    fs = wm._key_fit_fontsize(long, 15.48, 9, len(long))
    assert wm.KEY_FS_FLOOR <= fs < 9
    # Two rows halves the column count, so the same key fits at full size.
    assert wm._key_fit_fontsize(long, 15.48, 9, 5) > fs
