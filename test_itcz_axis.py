"""The monsoon-trough / ITCZ axis: what the belt has to look like for a line to
be drawn on it, where that line sits, and how it is carried across the frame.

Analytic 850 hPa wind fields with the trough at a KNOWN latitude, so both the
placement and the along-axis extent are assertable.

Two stages, tested separately. DETECTION answers "where is the reversal or the
confluence strong enough to be sure" — the cases there are the three it exists
to separate: a monsoon reversal, a trade confluence in flow that is easterly on
BOTH flanks (the regime that covers most of a basin, and the one a u=0-only
detector is blind to), and a jet flank, which has a trough's cyclonic shear and
none of its convergence. SPANNING then carries the detections across the frame
the way the axis is analyzed by hand — following the best available trough
signal through the stretches detection is not sure about, and drawing nothing
at all on a map that anchored nothing.
"""
from contextlib import contextmanager

import numpy as np

import weather_maps as wm

EXTENT = [-100.0, -16.0, 0.0, 50.0]          # the shipped Atlantic box
AXIS_LAT = 10.0


@contextmanager
def _detection_only():
    """Stop at the detector, so its own gates are what is being asserted."""
    was = wm.ITCZ_SPAN_FRAME
    wm.ITCZ_SPAN_FRAME = False
    try:
        yield
    finally:
        wm.ITCZ_SPAN_FRAME = was


def _mesh(extent=EXTENT, step=0.25):
    lon = np.arange(extent[0] - 6.0, extent[1] + 6.0 + step, step)
    lat = np.arange(extent[2] - 5.0, extent[3] + 5.0 + step, step)
    return np.meshgrid(lon, lat)


def _reversal(lat2d, lon2d, lo=None, hi=None):
    """Monsoon regime: westerlies equatorward of the axis, trade easterlies
    poleward -- u crosses zero AT the axis with cyclonic shear."""
    u = -8.0 * np.tanh((lat2d - AXIS_LAT) / 3.0)
    return _window(u, np.zeros_like(u), lon2d, lo, hi, calm_u=-6.0)


def _confluence(lat2d, lon2d, lo=None, hi=None):
    """Trade regime: easterly everywhere (u never reaches zero), but the
    meridional flow converges on the axis and u is still sheared cyclonically."""
    u = -9.0 + 5.0 * np.exp(-((lat2d - AXIS_LAT) / 4.0) ** 2) \
        - 2.5 * np.tanh((lat2d - AXIS_LAT) / 3.0)
    v = -5.0 * np.tanh((lat2d - AXIS_LAT) / 3.0)
    return _window(u, v, lon2d, lo, hi, calm_u=-9.0)


def _jet_flank(lat2d, lon2d):
    """A low-level jet cored poleward of the belt: its equatorward flank carries
    exactly the cyclonic shear a trough would, with no reversal and no
    convergence. Nothing may be drawn on it."""
    u = -22.0 * np.exp(-((lat2d - 16.0) / 4.0) ** 2) - 3.0
    return u, np.full_like(u, 2.0)


def _window(u, v, lon2d, lo, hi, calm_u):
    """Confine the feature to lo..hi degrees of longitude; elsewhere the flow is
    an unremarkable trade current with no axis in it at all."""
    if lo is None and hi is None:
        return u, v
    inside = np.ones_like(u, dtype=bool)
    if lo is not None:
        inside &= lon2d >= lo
    if hi is not None:
        inside &= lon2d <= hi
    return np.where(inside, u, calm_u), np.where(inside, v, 0.0)


def _detected(u, v, lon2d, lat2d, extent=EXTENT):
    with _detection_only():
        return wm.locate_itcz(lon2d, lat2d, u, v, extent=extent)


def _analyzed(u, v, lon2d, lat2d, extent=EXTENT):
    return wm.locate_itcz(lon2d, lat2d, u, v, extent=extent)


def _span(xs):
    return float(xs.max() - xs.min())


# --------------------------------------------------------------------
# Detection
# --------------------------------------------------------------------
def test_a_monsoon_reversal_draws_the_axis_at_the_reversal_latitude():
    lon2d, lat2d = _mesh()
    axes = _detected(*_reversal(lat2d, lon2d), lon2d, lat2d)
    assert len(axes) == 1
    xs, ys = axes[0]
    assert abs(float(np.mean(ys)) - AXIS_LAT) < 0.6
    # A basin-wide feature draws a basin-wide line: the frame is 84 deg of
    # longitude and the axis has to cover essentially all of it.
    assert _span(xs) > 0.9 * (EXTENT[1] - EXTENT[0])


def test_trade_confluence_is_found_where_the_flow_never_reverses():
    """The regression this detector was rebuilt for. Easterly on both flanks,
    so u=0 is never crossed and the old zonal-reversal-only build drew nothing
    -- across the Caribbean that silence was most of the map."""
    lon2d, lat2d = _mesh()
    u, v = _confluence(lat2d, lon2d)
    assert (u < 0).all(), "the test field must never let u reach zero"
    axes = _detected(u, v, lon2d, lat2d)
    assert len(axes) == 1
    xs, ys = axes[0]
    assert abs(float(np.mean(ys)) - AXIS_LAT) < 0.6
    assert _span(xs) > 0.9 * (EXTENT[1] - EXTENT[0])


def test_a_jet_flank_is_not_a_trough():
    """Cyclonic shear alone is not an ITCZ -- without a reversal or a
    confluence there is nothing to analyze, and nothing to anchor a line to
    either, so the spanning stage must not invent one."""
    lon2d, lat2d = _mesh()
    u, v = _jet_flank(lat2d, lon2d)
    assert _detected(u, v, lon2d, lat2d) == []
    assert _analyzed(u, v, lon2d, lat2d) == []


def test_one_axis_is_linked_across_a_gap_instead_of_being_chopped_short():
    """The belt goes briefly undetectable under a passing wave. That is one
    axis with a hole in it, not two features, and neither piece should have to
    clear the basin-scale length floor alone."""
    lon2d, lat2d = _mesh()
    u, v = _confluence(lat2d, lon2d)
    hole = (lon2d > -62.0) & (lon2d < -58.0)          # 4 deg < ITCZ_LINK_GAP_DEG
    u = np.where(hole, -9.0, u)
    v = np.where(hole, 0.0, v)
    axes = _detected(u, v, lon2d, lat2d)
    assert len(axes) == 1
    assert _span(axes[0][0]) > 0.9 * (EXTENT[1] - EXTENT[0])


def test_a_gap_too_wide_to_bridge_ends_the_detected_axis():
    """Linking is for lapses in the signal. A basin-wide hole is not a lapse,
    and detection has to end there -- what crosses it is the spanning stage,
    which is honest about interpolating."""
    lon2d, lat2d = _mesh()
    u, v = _confluence(lat2d, lon2d)
    hole = (lon2d > -70.0) & (lon2d < -45.0)          # 25 deg >> ITCZ_LINK_GAP_DEG
    u = np.where(hole, -9.0, u)
    v = np.where(hole, 0.0, v)
    for xs, _ in _detected(u, v, lon2d, lat2d):
        assert not ((xs > -69.0) & (xs < -46.0)).any()


def test_an_axis_cut_off_by_the_frame_survives_on_a_shorter_floor():
    """A neighbouring basin's ITCZ reaching into the frame shows only the part
    of itself the map contains; judging that stub on the full basin-scale floor
    is what used to leave the western third of the chart bare."""
    lon2d, lat2d = _mesh()
    # ~11 deg of axis hard against the west frame: under ITCZ_MIN_KM on its own,
    # over the reduced floor an edge-clipped axis answers to.
    axes = _detected(*_confluence(lat2d, lon2d, hi=-87.0), lon2d, lat2d)
    assert len(axes) == 1
    xs, _ = axes[0]
    assert xs.min() < EXTENT[0] + wm.ITCZ_EDGE_CLIP_DEG
    stub_km = _span(xs) * 111.0 * np.cos(np.radians(AXIS_LAT))
    assert stub_km < wm.ITCZ_MIN_KM

    # The same stub away from the frame is just a squiggle, and is not drawn.
    assert _detected(*_confluence(lat2d, lon2d, lo=-60.0, hi=-49.0),
                     lon2d, lat2d) == []


def test_the_southern_hemisphere_reads_the_same_confluence():
    """dv/dphi < 0 is the convergence condition in true latitude on both sides
    of the equator -- the AU/NZ adapter shares this detector unchanged."""
    extent = [105.0, 180.0, -50.0, -5.0]
    lon = np.arange(extent[0] - 6.0, extent[1] + 6.0, 0.25)
    lat = np.arange(extent[2] - 5.0, extent[3] + 5.0, 0.25)
    lon2d, lat2d = np.meshgrid(lon, lat)
    axis_lat = -10.0
    u = -9.0 + 5.0 * np.exp(-((lat2d - axis_lat) / 4.0) ** 2) \
        + 2.5 * np.tanh((lat2d - axis_lat) / 3.0)      # cyclonic in the SH
    v = -5.0 * np.tanh((lat2d - axis_lat) / 3.0)
    axes = _detected(u, v, lon2d, lat2d, extent=extent)
    assert len(axes) == 1
    assert abs(float(np.mean(axes[0][1])) - axis_lat) < 0.6


# --------------------------------------------------------------------
# Spanning the frame
# --------------------------------------------------------------------
def _split_belt(lat2d, lon2d, gap=(-70.0, -45.0)):
    """One belt, detectable at both ends, with a basin-wide stretch in the
    middle that no detector would commit to."""
    u, v = _confluence(lat2d, lon2d)
    hole = (lon2d > gap[0]) & (lon2d < gap[1])
    return np.where(hole, -9.0, u), np.where(hole, 0.0, v)


def test_the_analyzed_axis_runs_edge_to_edge():
    """The whole point of the spanning stage: one line, frame edge to frame
    edge, however quiet the middle of the belt goes."""
    lon2d, lat2d = _mesh()
    axes = _analyzed(*_split_belt(lat2d, lon2d), lon2d, lat2d)
    assert len(axes) == 1
    xs, _ = axes[0]
    assert xs.min() <= EXTENT[0] + 2.0 * wm.ITCZ_EDGE_DEG
    assert xs.max() >= EXTENT[1] - 2.0 * wm.ITCZ_EDGE_DEG
    assert np.all(np.diff(xs) > 0)                    # one line, west to east


def test_the_anchored_stretches_keep_the_detected_latitude():
    """Filling the gaps must not drag the line off the trough where the trough
    was actually found."""
    lon2d, lat2d = _mesh()
    u, v = _split_belt(lat2d, lon2d)
    xs, ys = _analyzed(u, v, lon2d, lat2d)[0]
    anchored = (xs < -75.0) | (xs > -40.0)
    assert np.abs(ys[anchored] - AXIS_LAT).max() < 1.0


def test_the_fill_follows_the_trough_it_can_see_instead_of_a_straight_line():
    """Through the quiet stretch the line is not a ruler between the anchors:
    it rides the best trough signal there is, even one too weak to detect."""
    lon2d, lat2d = _mesh()
    u, v = _split_belt(lat2d, lon2d)
    # A weak shear line at 14N inside the gap: cyclonic, but under
    # ITCZ_SHEAR_MIN, so detection will not touch it.
    hole = (lon2d > -70.0) & (lon2d < -45.0)
    weak = -1.5 * np.tanh((lat2d - 14.0) / 3.0)
    u = np.where(hole, -6.0 + weak, u)
    for xs, _ in _detected(u, v, lon2d, lat2d):        # too weak to detect
        assert not ((xs > -69.0) & (xs < -46.0)).any()
    xs, ys = _analyzed(u, v, lon2d, lat2d)[0]
    mid = (xs > -62.0) & (xs < -53.0)
    assert ys[mid].max() > AXIS_LAT + 1.5      # bowed toward the weak trough
    assert ys[mid].max() < 14.0 + 1.0          # and did not overshoot it


def test_the_spanning_line_stays_in_the_belt():
    lon2d, lat2d = _mesh()
    for xs, ys in _analyzed(*_split_belt(lat2d, lon2d), lon2d, lat2d):
        assert ys.min() >= EXTENT[2] + wm.ITCZ_EDGE_DEG - 1e-9
        assert np.abs(ys).max() <= wm.ITCZ_BELT_LAT + 1e-9
