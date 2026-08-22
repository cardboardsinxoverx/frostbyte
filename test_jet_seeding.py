"""What may seed a jet axis — the two gates that keep PFJ from being a bucket.

THE BUG THESE PIN.

classify_jet_airmass fills the grid with JET_PFJ and stamps STJ/AJ over it, so
PFJ is the RESIDUAL class: "failed the STJ gate and failed the AJ gate". That is
right for colouring — mid-latitude air is polar-front air by default — and wrong
for seeding. A subtropical cell demoted out of STJ by the curvature gate
(cyc_curv sharper than 1/2750 km, e.g. a streak rounding a shortwave) or by the
height floor stayed labelled PFJ, seeded a core, and drew a polar-front jet axis
in subtropical air, equatorward of the STJ it had just been demoted from.

Two independent gates, because they fail independently:

  1. A PFJ SEED must be on the polar side of the subtropical thermal boundary.
     A cell that is not is not reassigned — it seeds nothing, which is the
     honest outcome for flow the classifier cannot place.

  2. A PFJ core may not sit EQUATORWARD of an STJ core sharing its longitudes.
     That is a statement about a PAIR, so no single cell can be tested for it.
"""
import matplotlib

matplotlib.use("Agg")

import numpy as np                                            # noqa: E402
import pytest                                                 # noqa: E402

import weather_maps as wm                                     # noqa: E402


LEVEL = 30000


@pytest.fixture
def field():
    """A grid with one strong westerly max per call site to place by hand."""
    lon = np.arange(-130.0, -60.0, 0.5)
    lat = np.arange(20.0, 60.0, 0.5)
    gx, gy = np.meshgrid(lon, lat)
    return gx, gy


def seed(gx, gy, maxes, classes, t500):
    """Run select_jet_cores over a field with Gaussian wind maxima at `maxes`
    (lon, lat, kt), a class grid from `classes`, and a T500 field."""
    wind = np.full(gx.shape, 20.0)
    for lon_c, lat_c, kt in maxes:
        d2 = ((gx - lon_c) * np.cos(np.deg2rad(lat_c))) ** 2 + (gy - lat_c) ** 2
        wind = np.maximum(wind, kt * np.exp(-d2 / (2 * 3.0 ** 2)))
    u = wind.copy()                       # pure westerly: passes the easterly gate
    v = np.zeros_like(wind)
    core_thr = np.full(gx.shape, 80.0)
    return wm.select_jet_cores(gx, gy, wind, u, v, classes, core_thr,
                               np.zeros(gx.shape, dtype=bool), [], t500, LEVEL,
                               extent=[gx.min(), gx.max(), gy.min(), gy.max()])


def test_a_pfj_seed_in_subtropical_air_is_refused(field):
    """The reported artifact: a cell demoted out of STJ keeps the PFJ label,
    and used to seed a polar-front axis in air that is not polar-front."""
    gx, gy = field
    cls = np.full(gx.shape, wm.JET_PFJ, dtype=np.uint8)
    warm = np.full(gx.shape, -10.0)          # subtropical: warmer than -16 C
    assert seed(gx, gy, [(-100.0, 30.0, 120.0)], cls, warm) == []


def test_a_pfj_seed_in_polar_front_air_is_kept(field):
    """The gate is a thermal test, not a latitude test — a PFJ that has dug
    south in winter is still a PFJ."""
    gx, gy = field
    cls = np.full(gx.shape, wm.JET_PFJ, dtype=np.uint8)
    cold = np.full(gx.shape, -24.0)          # between the AJ and STJ boundaries
    cores = seed(gx, gy, [(-100.0, 30.0, 120.0)], cls, cold)
    assert [c['cls'] for c in cores] == [wm.JET_PFJ]


def test_the_thermal_gate_does_not_touch_the_other_classes(field):
    """Only PFJ is a residual. An STJ core is a positive detection and warm
    air is exactly where it belongs."""
    gx, gy = field
    cls = np.full(gx.shape, wm.JET_STJ, dtype=np.uint8)
    warm = np.full(gx.shape, -10.0)
    cores = seed(gx, gy, [(-100.0, 30.0, 120.0)], cls, warm)
    assert [c['cls'] for c in cores] == [wm.JET_STJ]


def test_a_pfj_equatorward_of_the_stj_is_refused(field):
    """Ordered by the thermal structure that creates them. A PFJ south of an
    STJ in the same longitudes is a misclassification, not split flow."""
    gx, gy = field
    # The PFJ core sits in the SOUTHERN half, which is given PFJ air so the
    # thermal gate above cannot be what rejects it -- this test has to fail on
    # the ORDERING alone.
    cls = np.full(gx.shape, wm.JET_STJ, dtype=np.uint8)
    cls[gy < 35.0] = wm.JET_PFJ
    t500 = np.where(gy < 35.0, -24.0, -10.0)
    cores = seed(gx, gy, [(-100.0, 45.0, 130.0),      # STJ, poleward
                          (-100.0, 30.0, 120.0)],     # PFJ, equatorward
                 cls, t500)
    assert [c['cls'] for c in cores] == [wm.JET_STJ]


def test_a_pfj_poleward_of_the_stj_is_kept(field):
    """The normal couplet. Both seed."""
    gx, gy = field
    cls = np.full(gx.shape, wm.JET_STJ, dtype=np.uint8)
    cls[gy >= 40.0] = wm.JET_PFJ
    t500 = np.where(gy >= 40.0, -24.0, -10.0)
    cores = seed(gx, gy, [(-100.0, 45.0, 130.0),      # PFJ, poleward
                          (-100.0, 28.0, 120.0)],     # STJ, equatorward
                 cls, t500)
    assert sorted(c['cls'] for c in cores) == sorted([wm.JET_PFJ, wm.JET_STJ])


def test_the_ordering_gate_only_looks_in_the_same_longitude_band(field):
    """An STJ off one coast must not veto a PFJ off the other."""
    gx, gy = field
    far = wm.JET_ORDER_LON_BAND_DEG + 10.0
    split = -70.0 - far + 5.0          # west of this is the PFJ's air
    cls = np.full(gx.shape, wm.JET_STJ, dtype=np.uint8)
    cls[gx < split] = wm.JET_PFJ
    t500 = np.where(gx < split, -24.0, -10.0)
    cores = seed(gx, gy, [(-70.0, 45.0, 130.0),               # STJ, east
                          (-70.0 - far, 30.0, 120.0)],        # PFJ, far west
                 cls, t500)
    assert sorted(c['cls'] for c in cores) == sorted([wm.JET_PFJ, wm.JET_STJ])


def test_the_ordering_gate_is_hemisphere_safe(field):
    """|lat|, not lat: in the SH, poleward is more negative."""
    gx, _gy = field
    lat = np.arange(-60.0, -20.0, 0.5)
    gx, gy = np.meshgrid(gx[0, :], lat)
    cls = np.full(gx.shape, wm.JET_STJ, dtype=np.uint8)
    cls[gy > -35.0] = wm.JET_PFJ
    t500 = np.where(gy > -35.0, -24.0, -10.0)
    cores = seed(gx, gy, [(-100.0, -45.0, 130.0),     # STJ, poleward (south)
                          (-100.0, -30.0, 120.0)],    # PFJ, equatorward
                 cls, t500)
    assert [c['cls'] for c in cores] == [wm.JET_STJ]
