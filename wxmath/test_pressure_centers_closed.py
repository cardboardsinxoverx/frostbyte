"""H and L stamps stand inside a closed isobar, or they are not drawn.

Evan, 2026-09-19, at a tropical Atlantic thickness chart carrying fifteen
pressure stamps over a field four millibars deep: "there should only be a high
or low stamp inside a closed contour line or isobar". And within the hour, at
a 1039 mb high over Quebec whose isobars all left the top of the frame, and
then at a low off Hatteras in a loop the east edge cut: "make an exception if
the isobars are cut off by the image" -- "the same ... with low stamps too".

Synthetic fields only: the rule is geometry, and every case below is one that
came off a real chart that day.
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
import numpy as np
import pytest

import fb_pressure_centers as hl

LEVELS = np.arange(940, 1081, 4)
FRAME = [-100.0, -16.0, 0.0, 50.0]


def _grid(step=0.25, frame=FRAME, pad=0.5):
    lon = np.arange(frame[0] - pad, frame[1] + pad + 1e-9, step)
    lat = np.arange(frame[2] - pad, frame[3] + pad + 1e-9, step)
    return np.meshgrid(lon, lat)


def _bump(gx, gy, x0, y0, amp, r):
    return amp * np.exp(-(((gx - x0) ** 2 + (gy - y0) ** 2) / (2.0 * r * r)))


def _at(gx, gy, lon, lat, kind):
    j = int(np.argmin(np.abs(gy[:, 0] - lat)))
    i = int(np.argmin(np.abs(gx[0, :] - lon)))
    return {'kind': kind, 'j': j, 'i': i, 'lon': lon, 'lat': lat}


def test_a_real_center_passes_and_a_bump_in_a_flat_field_does_not():
    gx, gy = _grid()
    p = (1014.0 + _bump(gx, gy, -60, 35, 12, 6)       # 1026: closed 1016..1024
         + _bump(gx, gy, -85, 25, -9, 3)              # 1005: closed 1012, 1008
         + _bump(gx, gy, -30, 12, 1.5, 3))            # 1015.5: no 4 mb isobar closes
    cands = [_at(gx, gy, -60, 35, 'H'), _at(gx, gy, -85, 25, 'L'),
             _at(gx, gy, -30, 12, 'H')]
    kept = hl.closed_isobar_filter(cands, p, LEVELS, gx, gy, extent=FRAME)
    assert [(c['kind'], c['lon']) for c in kept] == [('H', -60), ('L', -85)]
    assert [c['closed'] for c in kept] == [1024.0, 1008.0], \
        "the INNERMOST drawn isobar is the one that encloses it"


def test_a_tighter_interval_closes_around_the_bump():
    """Why the thickness chart went to 2 mb the same day: "would make this a
    lot easier"."""
    gx, gy = _grid()
    p = 1013.0 + _bump(gx, gy, -30, 12, 2.6, 3)       # 1015.6
    cand = [_at(gx, gy, -30, 12, 'H')]
    assert hl.closed_isobar_filter(cand, p, LEVELS, gx, gy, extent=FRAME) == []
    two = hl.closed_isobar_filter(cand, p, np.arange(940, 1081, 2), gx, gy,
                                  extent=FRAME)
    assert [c['closed'] for c in two] == [1014.0]


def test_a_shoulder_inside_a_bigger_highs_isobar_has_none_of_its_own():
    gx, gy = _grid()
    p = 1014.0 + _bump(gx, gy, -60, 35, 12, 6) + _bump(gx, gy, -50, 36, 2.0, 1.2)
    # the shoulder is a local maximum of its own...
    j, i = np.unravel_index(np.argmax(np.where(np.abs(gx + 50) < 1.5, p, 0)), p.shape)
    shoulder = {'kind': 'H', 'j': int(j), 'i': int(i)}
    kept = hl.closed_isobar_filter([_at(gx, gy, -60, 35, 'H'), shoulder], p,
                                   LEVELS, gx, gy, extent=FRAME)
    assert len(kept) == 1 and kept[0]['lon'] == -60, \
        "one stamp per closed isobar, the peak"


def test_a_ring_the_image_cuts_is_not_closed_unless_asked_and_compact():
    gx, gy = _grid()
    # a high half a degree inside the top edge: every ring leaves the frame
    edge_high = 1014.0 + _bump(gx, gy, -71.5, 49.5, 25, 5)
    cand = [_at(gx, gy, -71.5, 49.5, 'H')]
    assert hl.closed_isobar_filter(cand, edge_high, LEVELS, gx, gy,
                                   extent=FRAME) == []
    cut = hl.closed_isobar_filter(cand, edge_high, LEVELS, gx, gy,
                                  extent=FRAME, cut_ok=True)
    assert len(cut) == 1 and cut[0]['cut'] is True
    # ...and the same leniency must not readmit the flat-field bump, whose
    # "enclosing isobar" is cut by the image too -- after crossing most of it
    flat = 1013.0 + 0.02 * (gx - FRAME[0]) + _bump(gx, gy, -30, 12, 0.6, 3)
    bump = [_at(gx, gy, -30, 12, 'H')]
    assert hl.closed_isobar_filter(bump, flat, LEVELS, gx, gy, extent=FRAME,
                                   cut_ok=True) == []


def test_the_exception_is_for_lows_as_much_as_highs():
    """The low off Hatteras: a 1018 loop the east edge cut, 0.8 deg inside."""
    gx, gy = _grid(frame=[-125.0, -66.5, 20.0, 50.0])
    frame = [-125.0, -66.5, 20.0, 50.0]
    p = 1021.0 + _bump(gx, gy, -67.3, 35.0, -4.5, 1.6)
    cand = [_at(gx, gy, -67.3, 35.0, 'L')]
    lv = np.arange(940, 1081, 2)
    assert hl.closed_isobar_filter(cand, p, lv, gx, gy, extent=frame) == []
    got = hl.closed_isobar_filter(cand, p, lv, gx, gy, extent=frame, cut_ok=True)
    assert [c['kind'] for c in got] == ['L'] and got[0]['cut']


def test_data_past_the_frame_answers_instead_of_excusing():
    """With a field that runs past the image, closure is judged out there:
    no extent, and the ring-size floor still sized to the IMAGE."""
    wide_frame = [-130.0, 14.0, -30.0, 80.0]
    gx, gy = _grid(frame=wide_frame, pad=0.0)
    p = 1014.0 + _bump(gx, gy, -71.5, 49.5, 25, 5)
    cand = [{'kind': 'H', 'lon': -71.5, 'lat': 49.5}]      # located by lon/lat
    got = hl.closed_isobar_filter(cand, p, LEVELS, gx, gy, extent=None,
                                  span_deg=84.0)
    assert len(got) == 1 and got[0]['cut'] is False and got[0]['closed'] == 1036.0


def test_a_hole_in_the_data_is_an_edge():
    gx, gy = _grid()
    p = 1014.0 + _bump(gx, gy, -60, 35, 12, 6)
    p[(np.abs(gx + 60) < 1.0) & (gy > 36.0) & (gy < 45.0)] = np.nan
    cand = [_at(gx, gy, -60, 35, 'H')]
    assert hl.closed_isobar_filter(cand, p, LEVELS, gx, gy, extent=FRAME) == []


def test_nothing_in_is_nothing_out_and_other_kinds_are_ignored():
    gx, gy = _grid()
    p = 1014.0 + _bump(gx, gy, -60, 35, 12, 6)
    assert hl.closed_isobar_filter([], p, LEVELS, gx, gy) == []
    odd = [dict(_at(gx, gy, -60, 35, 'H'), kind='X')]
    assert hl.closed_isobar_filter(odd, p, LEVELS, gx, gy) == []


def test_both_finders_that_stamp_their_own_use_it():
    """The thickness pipeline and forecast_maps' port of it: the two places
    that hunt extrema themselves instead of calling mark_pressure_centers."""
    import inspect

    import forecast_maps as fm
    import weather_maps as wm
    src = inspect.getsource(wm.run_thickness_pipeline)
    assert src.count('_fb_hl.closed_isobar_filter(') == 3, \
        "whole rings, then past the frame, then the compact cut ring"
    assert 'extent=list(EXTENT),' in src and 'extent=None' in src
    assert 'cut_ok=True' in src
    # every look is handed the ground under it, for the terrain guard
    assert src.count('elev_m=_elev') == 3 and 'elev_m=_elev_w' in src
    # tested on the levels that were DRAWN, before the dedupe
    assert '_iso.levels' in src
    assert src.index('closed_isobar_filter(') < src.index('placed = []')
    port = inspect.getsource(fm._draw_mslp_overlay)
    assert '_hl.closed_isobar_filter(' in port and 'iso.levels' in port
    assert port.index('closed_isobar_filter(') < port.index('placed = []')


# --------------------------------------------------------------------------
# A cut ring counts only for a center that is ON the chart
# --------------------------------------------------------------------------

def test_a_high_past_the_edge_does_not_pass_as_a_cut_ring():
    """Its sliver of ring in the corner is compact too, but pressure is still
    rising where the data stops: the extreme is on the rim, the center off
    the chart. That is the H-over-u's job, not a stamp's."""
    gx, gy = _grid()
    p = 1014.0 + _bump(gx, gy, -71.5, 53.0, 25, 5)        # 2.5 deg past the top
    j, i = np.unravel_index(int(np.argmax(np.where(gy <= 50.0, p, 0))), p.shape)
    cand = [{'kind': 'H', 'j': int(j), 'i': int(i)}]
    assert hl.closed_isobar_filter(cand, p, LEVELS, gx, gy, extent=FRAME,
                                   cut_ok=True) == []


# --------------------------------------------------------------------------
# The terrain guard (Evan, 2026-09-19: "yes do both")
# --------------------------------------------------------------------------

def _plateau(gx, gy, x0, y0, height, r):
    return height * np.exp(-(((gx - x0) ** 2 + (gy - y0) ** 2) / (2.0 * r * r)) ** 2)


def test_a_range_sized_ring_over_high_ground_is_not_a_center():
    """Guatemala's highlands, 1,541 m on a half-degree mean: a closed ring
    three degrees across that traces the range it sits on."""
    gx, gy = _grid()
    p = 1013.0 + _bump(gx, gy, -91.5, 15.5, 6.0, 1.0)
    elev = _plateau(gx, gy, -91.5, 15.5, 1800.0, 2.0)
    cand = [_at(gx, gy, -91.5, 15.5, 'H')]
    lv = np.arange(940, 1081, 2)
    assert len(hl.closed_isobar_filter(cand, p, lv, gx, gy, extent=FRAME)) == 1, \
        "with no ground handed in there is no guard"
    assert hl.closed_isobar_filter(cand, p, lv, gx, gy, extent=FRAME,
                                   elev_m=elev) == []
    # the same bump at sea level is nobody's business
    assert len(hl.closed_isobar_filter(cand, p, lv, gx, gy, extent=FRAME,
                                       elev_m=np.zeros_like(p))) == 1
    # ...and a low is judged exactly as a high is
    low = [_at(gx, gy, -91.5, 15.5, 'L')]
    assert hl.closed_isobar_filter(low, 2026.0 - p, lv, gx, gy, extent=FRAME,
                                   elev_m=elev) == []


def test_a_synoptic_high_over_a_plateau_keeps_its_stamp():
    """The Great Basin, 1,900 m, home of a classic and entirely real winter
    high. What separates it from Guatemala is SIZE: it owns ring after ring.
    A flat cutoff would have had to choose between them (1,541 m bogus,
    1,619 m real, on the chart he approved the day before)."""
    frame = [-125.0, -66.5, 20.0, 50.0]
    gx, gy = _grid(frame=frame)
    p = 1016.0 + _bump(gx, gy, -116.0, 40.0, 18.0, 6.0)
    elev = _plateau(gx, gy, -114.0, 40.0, 1900.0, 7.0)
    cand = [_at(gx, gy, -116.0, 40.0, 'H')]
    lv = np.arange(940, 1081, 2)
    got = hl.closed_isobar_filter(cand, p, lv, gx, gy, extent=frame, elev_m=elev)
    assert len(got) == 1
    # the INNERMOST ring of a big high is small; it is the largest ring the
    # center still owns that is measured
    assert got[0]['closed'] >= 1032.0


def test_nothing_is_stamped_on_the_roof_of_the_world():
    """Above TERRAIN_HARD_M the plateau is as wide as any high, so size
    proves nothing: Tibet, the Altiplano, the ice sheets."""
    frame = [60.0, 120.0, 15.0, 55.0]
    gx, gy = _grid(frame=frame)
    p = 1010.0 + _bump(gx, gy, 90.0, 33.0, 20.0, 7.0)
    elev = _plateau(gx, gy, 90.0, 33.0, 4800.0, 9.0)
    cand = [_at(gx, gy, 90.0, 33.0, 'H')]
    assert hl.closed_isobar_filter(cand, p, np.arange(940, 1081, 2), gx, gy,
                                   extent=frame, elev_m=elev) == []
    assert hl.TERRAIN_SOFT_M < hl.TERRAIN_HARD_M


# --------------------------------------------------------------------------
# The surface charts' finder takes the rule from the isobars it was drawn over
# --------------------------------------------------------------------------

def _surface_chart(p, gx, gy, frame, levels, note=True):
    import cartopy.crs as ccrs
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    from scipy.ndimage import gaussian_filter
    fig = plt.figure(figsize=(12, 8))
    ax = fig.add_axes([0.05, 0.05, 0.9, 0.9], projection=ccrs.PlateCarree())
    ax.set_extent(frame, crs=ccrs.PlateCarree())
    if note:        # what weather_maps.draw_isobars leaves behind
        ax._fb_isobars = {'raw': p, 'field': gaussian_filter(p, 3.0),
                          'levels': np.asarray(levels, dtype=float)}
    seen = []
    n = hl.mark_pressure_centers(ax, gx, gy, p, extent=frame,
                                 on_centers=lambda cs: seen.extend(cs))
    plt.close(fig)
    return n, seen


def test_the_surface_finder_stamps_only_inside_a_closed_drawn_isobar(monkeypatch):
    import fb_boxology
    monkeypatch.setattr(fb_boxology, "sample_dem", lambda gx, gy: None)
    gx, gy = _grid(step=0.25)
    # 1015.7 at its peak: three and a half millibars proud of the air around
    # it, which is prominent, and under the 1016 line, which is unclosed
    p = (1012.2 + _bump(gx, gy, -60, 35, 12, 6) + _bump(gx, gy, -85, 25, -9, 3)
         + _bump(gx, gy, -30, 12, 3.5, 3.5))
    n_old, old = _surface_chart(p, gx, gy, FRAME, LEVELS, note=False)
    n_new, new = _surface_chart(p, gx, gy, FRAME, LEVELS, note=True)
    assert {(c['kind'], round(c['lon'])) for c in old} >= {('H', -60), ('L', -85), ('H', -30)}
    assert {(c['kind'], round(c['lon'])) for c in new} == {('H', -60), ('L', -85)}
    # the value printed is the contoured surface's, inside the ring it names
    high = [c for c in new if c['kind'] == 'H'][0]
    assert high['val'] > 1024.0


def test_a_chart_that_contoured_something_else_keeps_the_old_rule(monkeypatch):
    """Heights, another pressure field, or nothing: no match, no rule. That is
    every state map -- a frame a few degrees across holds no closed isobar."""
    import fb_boxology
    monkeypatch.setattr(fb_boxology, "sample_dem", lambda gx, gy: None)
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    gx, gy = _grid(step=0.25)
    p = 1014.0 + _bump(gx, gy, -30, 12, 2.6, 3.5)
    fig = plt.figure()
    ax = fig.add_subplot(111)
    assert hl.drawn_isobars(ax, p) is None
    ax._fb_isobars = {'raw': p * 10.0, 'field': p * 10.0, 'levels': LEVELS}
    assert hl.drawn_isobars(ax, p) is None, "another field was contoured here"
    ax._fb_isobars = {'raw': p.copy(), 'field': p, 'levels': LEVELS}
    assert hl.drawn_isobars(ax, p) is not None, "the same values under another name"
    plt.close(fig)
    import inspect

    import weather_maps as wm
    assert "ax._fb_isobars = {'raw': grid_p, 'field': smoothed_p," in inspect.getsource(wm.draw_isobars)
