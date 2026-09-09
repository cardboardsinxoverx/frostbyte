"""The synthesized fronts: what a baroclinic zone has to be before the
detector calls it a front, and which way round the front comes out.

Evan: "forecast_maps._locate_fronts -- i can tell you, this needs some serious
improvement." It was scored against the WPC/OPC/NHC coded surface bulletin
for the same hour before it was touched, and the numbers that came back set
the design (the note above the FRONT_* constants). These tests pin the rules
that calibration chose, on fields built to hold exactly one thing each:

1. A THERMAL zone with a cyclonic wind shift across it is a front, and its
   kind follows the advection: cold advection is a cold front, warm a warm
   one. In BOTH hemispheres, because the vorticity is signed by hemisphere
   and the advection is physics.

2. A moisture boundary with no temperature gradient is not a front. The old
   theta-e locator drew those.

3. A thermal zone with NO wind shift across it is not a front either. A
   zero of the thermal front parameter exists at every gradient maximum on
   the planet; analysts draw the ones the wind shifts across.

4. One zero line round a cyclone is TWO fronts -- cold on one side of the
   low, warm on the other -- and comes out split, not as one line wearing
   one label.

5. The vertices are ORIENTED. MetPy on the charts and the globe's own pip
   walker both put the symbols on the left-hand side of travel, and a
   contour tracer's order is arbitrary. A cold front comes out with the warm
   air on its left, a warm front with the cold air on its left.

6. A mesh handed over north-to-south (the GFS's own order) gives the same
   answer as one south-to-north.
"""
import numpy as np
import pytest

import matplotlib
matplotlib.use("Agg")

import forecast_maps as FM                                  # noqa: E402


def _mesh(lon0=250.0, lon1=290.0, lat0=30.0, lat1=50.0, d=0.25):
    lon = np.arange(lon0, lon1 + d / 2, d)
    lat = np.arange(lat0, lat1 + d / 2, d)
    return np.meshgrid(lon, lat)


def _fields(gx, gy, front_lat=40.0, warm_side="south", shear=True,
            cross_wind=-5.0, moist_only=False, low=None):
    """One textbook front on a lat/lon mesh.

    warm_side   which side of the line the warm air is on
    shear       a cyclonic shear across the line (the wind shift), or none
    cross_wind  the front-normal wind, metres per second, positive northward:
                blowing from the cold side to the warm one is cold advection
    moist_only  no temperature gradient at all, only a humidity step
    low         (lon, lat) of a closed MSLP low to build a cyclone round
    """
    s = 1.0 if warm_side == "south" else -1.0
    # A MEANDER, because the detector rejects a dead-straight long line as
    # an interpolation streak (FRONT_MAX_STRAIGHT) -- and it is right to: a
    # textbook front drawn along a latitude circle is the one thing a real
    # baroclinic zone never is.
    axis = front_lat + 1.5 * np.sin(2.0 * np.pi * (gx - gx.min()) / 20.0)
    step = np.tanh((gy - axis) / 1.5)
    t = 283.0 - s * 8.0 * step if not moist_only else np.full(gx.shape, 283.0)
    rh = 60.0 + 30.0 * step if moist_only else np.full(gx.shape, 60.0)
    hemi = 1.0 if front_lat > 0 else -1.0
    # cyclonic shear: in the north, westerlies that weaken northward
    # (du/dy < 0); in the south the mirror image
    u = (-6.0 * hemi * step) if shear else np.zeros(gx.shape)
    v = np.full(gx.shape, float(cross_wind))
    p = np.full(gx.shape, 1016.0)
    if low is not None:
        lx, ly = low
        k = np.cos(np.radians(ly))
        rx = (gx - lx) * k
        ry = gy - ly
        r = np.hypot(rx, ry)
        # a closed low with a solid-body cyclonic circulation round it
        p = 1016.0 - 20.0 * np.exp(-(r / 6.0) ** 2)
        omega = 2.5e-5 * hemi                      # 1/s, cyclonic
        u = -omega * ry * 111e3
        v = omega * rx * 111e3
    return u, v, t, rh, p


def _run(gx, gy, u, v, t, rh, p=None):
    return FM._locate_fronts(gx, gy, u, v, t, rh, mslp=p,
                             extent=[gx.min(), gx.max(), gy.min(), gy.max()])


def _length_km(xs, ys):
    return float(np.hypot(np.diff(xs) * 111.0 * np.cos(np.radians(ys[:-1])),
                          np.diff(ys) * 111.0).sum())


# ---------------------------------------------------------------------------
# 1. a front is a thermal zone with a wind shift, classified by advection
# ---------------------------------------------------------------------------
def test_cold_advection_across_a_sheared_thermal_zone_is_a_cold_front():
    gx, gy = _mesh()
    fronts = _run(gx, gy, *_fields(gx, gy, cross_wind=-5.0))
    assert fronts, "a textbook cold front was not found"
    kinds = {k for k, _, _ in fronts}
    assert kinds == {"cold"}, kinds
    k, xs, ys = fronts[0]
    assert abs(np.mean(ys) - 40.0) < 1.5, "the front is off its zone"
    assert _length_km(xs, ys) > 1500.0


def test_warm_advection_across_the_same_zone_is_a_warm_front():
    gx, gy = _mesh()
    fronts = _run(gx, gy, *_fields(gx, gy, cross_wind=+5.0))
    assert fronts and {k for k, _, _ in fronts} == {"warm"}


def test_no_advection_across_a_strong_zone_is_a_stationary_front():
    gx, gy = _mesh()
    fronts = _run(gx, gy, *_fields(gx, gy, cross_wind=0.0))
    assert fronts and {k for k, _, _ in fronts} == {"stationary"}


def test_the_southern_hemisphere_reads_the_same_way():
    """Cold air poleward means SOUTH of the line down there, cyclonic means
    clockwise, and a southerly is the cold advection. Same physics, mirror
    geometry -- and the detector has to come out with the same word."""
    gx, gy = _mesh(lat0=-50.0, lat1=-30.0)
    fronts = _run(gx, gy, *_fields(gx, gy, front_lat=-40.0,
                                   warm_side="north", cross_wind=+5.0))
    assert fronts, "the Southern Ocean front was not found"
    assert {k for k, _, _ in fronts} == {"cold"}


# ---------------------------------------------------------------------------
# 2 / 3. what is NOT a front
# ---------------------------------------------------------------------------
def test_a_moisture_boundary_with_no_temperature_gradient_is_not_a_front():
    """The old theta-e locator drew these across the subtropics. A front is
    a thermal feature; a dryline is drawn with its own symbol, not this one."""
    gx, gy = _mesh()
    fronts = _run(gx, gy, *_fields(gx, gy, moist_only=True))
    assert fronts == []


def test_a_thermal_zone_with_no_wind_shift_is_not_a_front():
    """The calibration's central finding: a zero of the thermal front
    parameter exists at every gradient maximum -- sea-ice edges, the
    Greenland coast, terrain -- and the analysts draw the ones with a
    cyclonic shift across them. The same zone as the first test, with the
    shear taken away, is a gradient and nothing more."""
    gx, gy = _mesh()
    fronts = _run(gx, gy, *_fields(gx, gy, shear=False, cross_wind=-5.0))
    assert fronts == [], [k for k, _, _ in fronts]


def test_nothing_is_a_front_at_the_equator():
    gx, gy = _mesh(lat0=-8.0, lat1=8.0)
    fronts = _run(gx, gy, *_fields(gx, gy, front_lat=0.0))
    assert fronts == []


# ---------------------------------------------------------------------------
# 4. the cyclone: one zero line, two fronts
# ---------------------------------------------------------------------------
def test_a_front_round_a_low_splits_into_its_cold_and_warm_halves():
    """Warm air to the south, a low on the line, cyclonic flow round it:
    east of the low the flow is southerly and the advection warm, west of it
    northerly and cold. The old detector handed that one zero line ONE label
    (or called the whole thing occluded); the analysts draw two fronts."""
    gx, gy = _mesh(lon0=240.0, lon1=300.0, lat0=28.0, lat1=52.0)
    u, v, t, rh, p = _fields(gx, gy, front_lat=40.0, low=(270.0, 40.0))
    fronts = _run(gx, gy, u, v, t, rh, p)
    kinds = sorted(k for k, _, _ in fronts)
    assert "cold" in kinds and "warm" in kinds, kinds
    cold = [(xs, ys) for k, xs, ys in fronts if k == "cold"]
    warm = [(xs, ys) for k, xs, ys in fronts if k == "warm"]
    # the cold half lies WEST of the low, the warm half EAST of it
    assert np.mean([np.mean(xs) for xs, _ in cold]) < 270.0
    assert np.mean([np.mean(xs) for xs, _ in warm]) > 270.0


# ---------------------------------------------------------------------------
# 5. orientation: the symbols land on the side they belong on
# ---------------------------------------------------------------------------
def _left_is_south(xs, ys):
    """Does the left-hand side of travel face south? Left of a heading
    (tx, ty) in map coordinates is (-ty, tx); south is (0, -1)."""
    tx = (xs[-1] - xs[0]) * np.cos(np.radians(np.mean(ys)))
    ty = ys[-1] - ys[0]
    return (-ty * 0.0 + tx * -1.0) > 0


def test_a_cold_front_travels_with_the_warm_air_on_its_left():
    """Cold-front pips point into the warm air the front advances on. With
    the warm air to the south, the vertex order has to run EAST to WEST --
    and a contour tracer picks whichever end it likes, so this is enforced,
    not inherited."""
    gx, gy = _mesh()
    fronts = _run(gx, gy, *_fields(gx, gy, cross_wind=-5.0))
    assert fronts
    for k, xs, ys in fronts:
        assert k == "cold" and _left_is_south(xs, ys), \
            "the triangles would point into the cold air"


def test_a_warm_front_travels_with_the_cold_air_on_its_left():
    """Warm-front bulges point into the cold air ahead of it: with the warm
    air south, left has to face NORTH, so the order runs WEST to EAST --
    the opposite of the cold front on the very same line."""
    gx, gy = _mesh()
    fronts = _run(gx, gy, *_fields(gx, gy, cross_wind=+5.0))
    assert fronts
    for k, xs, ys in fronts:
        assert k == "warm" and not _left_is_south(xs, ys), \
            "the bulges would point into the warm air"


def test_the_southern_cold_front_is_oriented_by_its_own_warm_side():
    """Down there the warm air is NORTH of a cold front, so its left has to
    face north. The rule is 'toward the warm air', never 'toward the
    equator' -- which happens to be the same direction, and would have been
    wrong the day the rule was written for one hemisphere."""
    gx, gy = _mesh(lat0=-50.0, lat1=-30.0)
    fronts = _run(gx, gy, *_fields(gx, gy, front_lat=-40.0,
                                   warm_side="north", cross_wind=+5.0))
    assert fronts
    for k, xs, ys in fronts:
        assert k == "cold" and not _left_is_south(xs, ys)


# ---------------------------------------------------------------------------
# 6. a north-to-south mesh gives the same answer
# ---------------------------------------------------------------------------
def test_a_descending_latitude_mesh_reads_the_same_as_an_ascending_one():
    gx, gy = _mesh()
    u, v, t, rh, p = _fields(gx, gy, cross_wind=-5.0)
    up = _run(gx, gy, u, v, t, rh, p)
    down = _run(gx[::-1], gy[::-1], u[::-1], v[::-1], t[::-1], rh[::-1],
                p[::-1])
    assert [k for k, _, _ in up] == [k for k, _, _ in down] == ["cold"]
    assert abs(np.mean(up[0][2]) - np.mean(down[0][2])) < 0.3
    assert _left_is_south(*up[0][1:]) and _left_is_south(*down[0][1:])
