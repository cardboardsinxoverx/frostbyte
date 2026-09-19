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
    assert 'extent=list(EXTENT))' in src and 'extent=None' in src
    assert 'cut_ok=True' in src
    # tested on the levels that were DRAWN, before the dedupe
    assert '_iso.levels' in src
    assert src.index('closed_isobar_filter(') < src.index('placed = []')
    port = inspect.getsource(fm._draw_mslp_overlay)
    assert '_hl.closed_isobar_filter(' in port and 'iso.levels' in port
    assert port.index('closed_isobar_filter(') < port.index('placed = []')
