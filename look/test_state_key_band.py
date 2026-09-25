#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""fb_statekey: the state plates' key band.

Mostly arithmetic, and no network anywhere. What is pinned here is the deal the
band strikes with the canvas: the map keeps its inches and its clear air under
the header, the band gets the room it asked for, and nobody lands on the credit
line at the foot of the plate. The last two cases do draw -- on Agg, off a bare
cartopy axes -- because `_repack` re-hangs the stack off MEASURED heights, and
where the bands END UP is not something the arithmetic alone can answer.

The state plates span 16x16 (GA, square) to 18x8.0 (NC/TN, letterbox), so the
cases below are the real figures those scripts pass, not invented ones.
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
import pytest

import fb_statekey as k

# (name, figsize, map rect, extent) straight out of the plates.
PLATES = [
    ("ga", (16.0, 16.0), (0.09, 0.12, 0.83, 0.73), [-86.8, -80.7, 30.2, 35.8]),
    ("al", (11.7, 16.0), (0.1368, 0.12, 0.7277, 0.73), [-88.8, -84.6, 30.1, 35.2]),
    ("nc", (18.0, 8.0), (0.095, 0.06, 0.83, 0.74), [-84.5, -75.3, 33.7, 36.7]),
    ("ok", (18.0, 9.04), (0.095, 0.06, 0.83, 0.74), [-103.2, -94.2, 33.4, 37.2]),
    ("il", (13.72, 18.0), (0.095, 0.06, 0.83, 0.74), [-91.7, -87.3, 36.9, 42.6]),
]

ROWS = [k.WX_ROWS, k.FCST_ROWS, k.SPC_ROWS, k.WWA_ROWS]


def _drawn_bottom_in(figsize, rect, extent, new_fig, new_rect):
    """Inches from the canvas foot to the bottom of the DRAWN map -- the axes
    box's bottom plus cartopy's centring slack when the domain is wider than
    its slot."""
    box_w = new_rect[2] * new_fig[0]
    box_h = new_rect[3] * new_fig[1]
    lon, lat = abs(extent[1] - extent[0]), abs(extent[3] - extent[2])
    drawn_h = min(box_h, box_w * (lat / lon))
    return new_rect[1] * new_fig[1] + (box_h - drawn_h) / 2.0


@pytest.mark.parametrize("name,figsize,rect,extent", PLATES)
@pytest.mark.parametrize("rows", ROWS)
def test_map_keeps_its_inches(name, figsize, rect, extent, rows):
    """The band is bought from the CANVAS, never from the map."""
    new_fig, new_rect = k.plate(figsize, rect, rows, extent=extent)
    assert new_fig[0] == figsize[0]                       # width never moves
    assert new_fig[1] >= figsize[1]                       # only ever taller
    assert new_rect[2] * new_fig[0] == pytest.approx(rect[2] * figsize[0])
    assert new_rect[3] * new_fig[1] == pytest.approx(rect[3] * figsize[1])


@pytest.mark.parametrize("name,figsize,rect,extent", PLATES)
@pytest.mark.parametrize("rows", ROWS)
def test_header_keeps_its_gap(name, figsize, rect, extent, rows):
    """The state header is pinned in figure FRACTIONS near the top, so a taller
    canvas walks it away from the map unless the map rises with it. It does:
    the gap between the sub-bar and the frame comes out unchanged, in inches."""
    new_fig, new_rect = k.plate(figsize, rect, rows, extent=extent)
    was = (k.HEADER_BOTTOM_FRAC - (rect[1] + rect[3])) * figsize[1]
    now = (k.HEADER_BOTTOM_FRAC - (new_rect[1] + new_rect[3])) * new_fig[1]
    assert now == pytest.approx(was, abs=1e-6)


@pytest.mark.parametrize("name,figsize,rect,extent", PLATES)
@pytest.mark.parametrize("rows", ROWS)
def test_band_gets_the_room_it_asked_for(name, figsize, rect, extent, rows):
    """Longitude labels + every band + the gaps + the creator credit, all of it
    under the drawn map."""
    new_fig, new_rect = k.plate(figsize, rect, rows, extent=extent)
    room = _drawn_bottom_in(figsize, rect, extent, new_fig, new_rect)
    need = (k.KEY_LABEL_IN + k._stack_in(rows) + k.KEY_GAP_IN + k.CREDIT_IN)
    assert room >= need - 1e-6


def test_a_squat_plate_pays_for_the_band_itself():
    """Where the growth actually lands. NC is 18x8.0 with 0.48 in under the map,
    so it has to buy nearly the whole band out of canvas height."""
    name, figsize, rect, extent = PLATES[2]
    grew = k.plate(figsize, rect, k.WX_ROWS, extent=extent)[0][1] - figsize[1]
    assert 1.5 < grew < 2.5


def test_a_deep_plate_pays_almost_nothing():
    """AL is portrait on a 16 in canvas: 1.92 in under the map plus cartopy's
    centring slack swallows a two-row band whole, and even the four rows its
    8.5 in width forces (see widen) cost it under half an inch."""
    name, figsize, rect, extent = PLATES[1]
    grew = k.plate(figsize, rect, k.WX_ROWS, extent=extent)[0][1] - figsize[1]
    assert 0 < grew < 0.5
    # and a squat plate, with no slack and 0.48 in under the map, pays multiples
    nc_name, nc_fig, nc_rect, nc_ext = PLATES[2]
    nc_grew = k.plate(nc_fig, nc_rect, k.WX_ROWS, extent=nc_ext)[0][1] - nc_fig[1]
    assert nc_grew > 4 * grew


@pytest.mark.parametrize("map_w,expect", [(14.94, 2), (12.72, 2), (12.0, 2),
                                          (10.28, 3), (9.5, 3), (8.51, 4)])
def test_a_narrow_map_buys_rows_instead_of_unreadable_type(map_w, expect):
    """Thirteen entries in seven equal columns on an 8.5 in map is 6.5 pt type.
    Another row halves the columns and buys the size back."""
    assert k.widen(2, map_w) == expect


def test_a_single_row_key_is_never_split():
    """Five entries across two rows is a tall narrow plate, not a strip."""
    assert all(k.widen(1, w) == 1 for w in (6.0, 8.5, 10.0, 14.94))


def test_a_domain_wider_than_its_slot_brings_room_with_it():
    """Passing the extent is worth something: cartopy centres a letterboxed map
    in its slot and the slack underneath counts toward the band, so the same
    plate grows less than it would blind."""
    name, figsize, rect, extent = PLATES[2]          # NC, well wider than tall
    blind = k.plate(figsize, rect, k.WX_ROWS)[0][1]
    knowing = k.plate(figsize, rect, k.WX_ROWS, extent=extent)[0][1]
    assert knowing < blind


def test_no_bands_is_a_no_op():
    """build_XX_base_map passes `key_rows or ()` -- the MD and WPC plates draw
    no band at all and must come out exactly as they always did."""
    name, figsize, rect, extent = PLATES[0]
    new_fig, new_rect = k.plate(figsize, rect, (), extent=extent)
    assert new_fig == figsize
    assert list(new_rect) == list(rect)


def test_a_second_row_costs_exactly_one_row():
    assert k.band_in(2) - k.band_in(1) == pytest.approx(k.KEY_ROW_IN)
    assert k.band_in(1, titled=False) == pytest.approx(k.band_in(1) - k.KEY_TITLE_IN)


def test_stack_charges_for_the_gaps_between_bands():
    assert k._stack_in((2,)) == pytest.approx(k.band_in(2))
    assert k._stack_in((2, 1)) == pytest.approx(
        k.band_in(2) + k.band_in(1) + k.KEY_GAP_IN)


class _Handle(object):
    def __init__(self, label):
        self._label = label

    def get_label(self):
        return self._label


def test_the_type_shrinks_to_fit_rather_than_overrunning():
    """Equal columns mean the LONGEST label decides the row, so a thirteen-entry
    key across seven columns has to come down off 12 pt to fit a 13.3 in map."""
    handles = [_Handle("Road Temp (Pink Ring)")] * 13
    fs = k._fit_fontsize(handles, 13.28, 12.0, 7)
    assert k.KEY_FS_FLOOR <= fs < 12.0


def test_a_key_that_already_fits_is_never_inflated():
    handles = [_Handle("VFR")] * 3
    assert k._fit_fontsize(handles, 13.28, 10.0, 3) == 10.0


def test_the_shrink_stops_at_the_floor():
    handles = [_Handle("x" * 200)] * 12
    assert k._fit_fontsize(handles, 4.0, 12.0, 12) == k.KEY_FS_FLOOR


# --- The one thing arithmetic can't settle: where the bands actually land ---
# Agg + cartopy, no network. `_repack` re-hangs the stack off MEASURED heights,
# so the clearances above and below are only true once something has drawn.

@pytest.mark.parametrize("name,figsize,rect,extent", PLATES)
def test_the_drawn_bands_clear_the_map_and_the_credit_line(name, figsize, rect,
                                                           extent):
    matplotlib = pytest.importorskip("matplotlib")
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    import matplotlib.lines as mlines
    ccrs = pytest.importorskip("cartopy.crs")

    # the mesonet plate's own shape: a thirteen-entry data key, five flight rules
    data = [mlines.Line2D([], [], label=n) for n in
            ("City Dot", "GLM Lightning", "Temperature (Red Box)",
             "Road Temp (Pink Ring)", "Dew Pt / Feels Like", "Pressure / Wind",
             "Condition", "Wind Barb (RTMA)", "Major Highway", "Urban Area",
             "Cold Front", "Warm Front", "Occluded Front")]
    flight = [mlines.Line2D([], [], label=n) for n in
              ("VFR (Clear)", "MVFR (Marginal)", "IFR (Low Clouds/Vis)",
               "LIFR (Very Low)", "Wind Direction")]

    fig_in, map_rect = k.plate(figsize, rect, k.WX_ROWS, extent=extent)
    fig = plt.figure(figsize=fig_in)
    try:
        ax = fig.add_axes(map_rect, projection=ccrs.PlateCarree())
        ax.set_extent(extent, crs=ccrs.PlateCarree())
        legs = k.draw_key_bands(fig, ax, [
            k.KeySpec(data, title="Map Key", rows=k.WX_ROWS[0], fontsize=12),
            k.KeySpec(flight, title="Station Flight Rules",
                      rows=k.WX_ROWS[1], fontsize=10),
        ])
        assert len(legs) == 2

        # mode="expand" only takes its width during a draw, so measuring the
        # bands means drawing the figure first
        fig.canvas.draw()
        renderer = fig.canvas.get_renderer()
        px = fig_in[1] * fig.dpi
        pos = ax.get_position()
        boxes = [leg.get_window_extent(renderer) for leg in legs]

        # under the map, with the longitude labels' strip left clear
        assert boxes[0].y1 / px <= pos.y0 - k.KEY_LABEL_IN / fig_in[1] + 1e-6
        # stacked, not overlapping
        assert boxes[1].y1 <= boxes[0].y0 + 1e-6
        # clear of the creator credit at the canvas foot
        assert boxes[1].y0 / px > k.CREDIT_IN / fig_in[1] * 0.5
        # as wide as the drawn map, both of them
        for bb in boxes:
            assert bb.x0 / (fig_in[0] * fig.dpi) == pytest.approx(pos.x0, abs=0.01)
            assert bb.width / (fig_in[0] * fig.dpi) == pytest.approx(pos.width,
                                                                    abs=0.02)
    finally:
        plt.close(fig)


def test_a_band_with_no_handles_is_skipped_and_its_room_closes_up():
    """A WWA plate on a quiet day has nothing to key. The band should not draw
    an empty plate, and the band under it should move up into the space."""
    matplotlib = pytest.importorskip("matplotlib")
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    import matplotlib.lines as mlines
    ccrs = pytest.importorskip("cartopy.crs")

    name, figsize, rect, extent = PLATES[0]
    fig_in, map_rect = k.plate(figsize, rect, k.WX_ROWS, extent=extent)
    fig = plt.figure(figsize=fig_in)
    try:
        ax = fig.add_axes(map_rect, projection=ccrs.PlateCarree())
        ax.set_extent(extent, crs=ccrs.PlateCarree())
        only = [mlines.Line2D([], [], label="VFR (Clear)")]
        legs = k.draw_key_bands(fig, ax, [
            k.KeySpec([], title="Map Key", rows=2),
            k.KeySpec(only, title="Station Flight Rules", rows=1),
        ])
        assert len(legs) == 1
        fig.canvas.draw()
        bb = legs[0].get_window_extent(fig.canvas.get_renderer())
        top = bb.y1 / (fig_in[1] * fig.dpi)
        assert top == pytest.approx(ax.get_position().y0
                                    - k.KEY_LABEL_IN / fig_in[1], abs=0.005)
    finally:
        plt.close(fig)
