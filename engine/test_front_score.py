"""The scored mode of the synthesized fronts: the polar-front jet helps choose.

Evan, 2026-09-27, of the fronts no desk draws: "could you use this stuff to
draw the non desk sfc fronts better" -- the stuff being the jet classes off
the dynamic tropopause. Measured against 15 hours of the coded bulletin (the
note above forecast_maps.FRONT_SCORED_TGRAD), the doctrine's "PFJ on the
cold side" failed as a GATE and worked as a RANK: a logistic score in the
detector's own quantities plus the distance to the nearest polar-front jet
axis draws a third more of the analysts' fronts at the old precision.

THE RULES THESE PIN.

1. No upper air, no change: every sector chart and forecast frame calls the
   detector without it and gets exactly the old detector.
2. With it, the anchor stops being a veto -- a front with no low near either
   end still draws when the polar jet stands beside it -- and the jet's
   distance decides between otherwise equal lines.
3. The weights keep the signs the meteorology gives them.
4. The fetch reads each hemisphere's own 2 PVU surface, and detect_fronts
   hands the polar jet's axes to every basin box.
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

import matplotlib
matplotlib.use("Agg")

import forecast_maps as FM                                  # noqa: E402
import fb_sfc_analysis as SA                                # noqa: E402
from test_synth_fronts import _fields, _hemispheric, _mesh, _run  # noqa: E402


def _axis(lon0, lon1, lat, step=0.5):
    """A zonal polar-jet axis, as the (N, 2) points detect_fronts hands in."""
    lon = np.arange(lon0, lon1 + step / 2, step)
    return np.column_stack([lon, np.full(lon.size, float(lat))])


def _scored(gx, gy, u, v, t, rh, p, axes):
    return FM._locate_fronts(gx, gy, u, v, t, rh, mslp=p,
                             extent=[gx.min(), gx.max(), gy.min(), gy.max()],
                             upper={"axes": axes})


def _corner_low(gx, gy, lon=205.0, lat=70.0):
    k = np.cos(np.radians(gy))
    r = np.hypot((gx - lon) * k, gy - lat)
    return 1016.0 - 20.0 * np.exp(-(r / 3.0) ** 2)


# ---- 1. no upper air, no change ------------------------------------------

def test_without_the_jet_the_detector_is_what_it_was(monkeypatch):
    gx, gy, u, v, t, rh, _ = _hemispheric()
    k = np.cos(np.radians(gy))
    p = 1016.0 - 20.0 * np.exp(-(np.hypot((gx - 205.0) * k, gy - 40.5) / 3.0) ** 2)
    default = _run(gx, gy, u, v, t, rh, p)
    monkeypatch.setattr(FM, "FRONT_SCORE_COEF", None)
    unscored = _run(gx, gy, u, v, t, rh, p)
    assert [k2 for k2, _, _ in default] == [k2 for k2, _, _ in unscored] == ["cold"]
    for (_, xa, ya), (_, xb, yb) in zip(default, unscored):
        assert np.array_equal(xa, xb) and np.array_equal(ya, yb)


def test_a_coefficient_table_alone_does_not_switch_it_on():
    """The mode is the caller's to ask for: FRONT_SCORE_COEF is set in the
    shipped module, and a call without `upper` still anchors."""
    gx, gy, u, v, t, rh, _ = _hemispheric()
    assert FM.FRONT_SCORE_COEF is not None
    assert _run(gx, gy, u, v, t, rh, _corner_low(gx, gy)) == []


# ---- 2. the anchor is weighed, the jet decides -----------------------------

def test_a_front_beside_the_polar_jet_draws_with_no_low_near_it(monkeypatch):
    """The old detector's standing-boundary test (a low only in the far
    corner) drops this line. Under the scored mode the polar jet 3 deg
    poleward of it carries it, and with no polar jet anywhere near, the
    same line sinks below the bar."""
    gx, gy, u, v, t, rh, _ = _hemispheric()
    p = _corner_low(gx, gy)
    sink = []
    monkeypatch.setattr(FM, "_FRONT_SCORE_SINK", sink)
    near = _scored(gx, gy, u, v, t, rh, p, _axis(200.0, 290.0, 43.0))
    p_near = max(s["p"] for s in sink)
    sink.clear()
    far = _scored(gx, gy, u, v, t, rh, p, np.zeros((0, 2)))
    p_far = max(s["p"] for s in sink)
    assert [k2 for k2, _, _ in near] == ["cold"]
    assert far == []
    assert p_near >= FM.FRONT_SCORE_KEEP > p_far


def test_the_polar_jet_chooses_between_two_equal_fronts(monkeypatch):
    """Two identical baroclinic zones, one budget: the one the polar-front
    jet rides beside is the one drawn."""
    gx, gy = _mesh(lon0=200.0, lon1=290.0, lat0=15.0, lat1=75.0, d=0.5)
    u1, v1, t1, rh, _ = _fields(gx, gy, front_lat=30.0, cross_wind=-5.0)
    u2, _, t2, _, _ = _fields(gx, gy, front_lat=55.0, cross_wind=-5.0)
    t = t1 + t2 - 283.0
    u = u1 + u2
    p = np.full(gx.shape, 1016.0)
    monkeypatch.setattr(FM, "FRONT_SCORED_MAX_COUNT", 1)
    got = _scored(gx, gy, u, v1, t, rh, p, _axis(200.0, 290.0, 58.0))
    assert len(got) == 1
    assert abs(float(np.median(got[0][2])) - 55.0) < 3.0


def test_jet_distance_wraps_the_seam_and_saturates():
    xs, ys = np.array([359.5, 359.75]), np.array([60.0, 60.0])
    d = FM._jet_dist_deg(xs, ys, np.array([[0.5, 60.0], [0.75, 60.0]]))
    # 1.0 and 0.75 deg of longitude across the seam (not 359), at cos 60
    assert d == pytest.approx(np.median([1.0, 0.75]) * np.cos(np.radians(60.0)),
                              abs=1e-9)
    assert FM._jet_dist_deg(xs, ys, None) == FM.FRONT_JET_DIST_CAP_DEG
    assert FM._jet_dist_deg(xs, ys, np.array([[180.0, -60.0]])) \
        == FM.FRONT_JET_DIST_CAP_DEG


def test_anchor_distance_is_the_nearer_end_to_the_nearest_low():
    piece = [(250.0, 40.0), (255.0, 40.0), (260.0, 40.0)]
    lows = [(262.0, 40.0), (200.0, 60.0)]
    km = FM._anchor_km(piece, lows)
    assert km == pytest.approx(2.0 * 111.0 * np.cos(np.radians(40.0)), rel=0.01)
    assert FM._anchor_km(piece, []) == 9999.0


# ---- 3. the weights mean what the meteorology says -------------------------

def test_the_weights_have_the_physical_signs():
    """A refit that flips one of these has found noise, not a front."""
    c = FM.FRONT_SCORE_COEF
    assert c["vort"] > 0          # a cyclonic wind shift is what analysts draw
    assert c["tgrad"] > 0         # a stronger baroclinic zone
    assert c["jet_deg"] < 0       # farther from the polar-front jet: less so
    assert c["ln_anchor"] <= 0    # farther from a cyclone: less so
    assert c["stationary"] < 0    # a stationary line needs more to be drawn
    assert set(c) == {"bias", "vort", "tgrad", "ln_anchor", "stationary",
                      "jet_deg"}


# ---- 4. the fields and the hand-over ---------------------------------------

class _Arr:
    def __init__(self, a):
        self.values = np.asarray(a)


class _DS:
    def __init__(self, **v):
        self._v = {k: _Arr(a) for k, a in v.items()}
        self.latitude = self._v.get("latitude")

    def __getitem__(self, k):
        return self._v[k]

    def close(self):
        pass


class _XR:
    """open_dataset by filter keys, for _upper_fields' three reads."""
    def __init__(self, lat, pv_code):
        self.lat = lat
        self.pv_code = pv_code

    def open_dataset(self, path, engine=None, backend_kwargs=None):
        fk = backend_kwargs["filter_by_keys"]
        shape = (self.lat.size, 4)
        if fk["typeOfLevel"] == "isobaricInhPa":
            return _DS(u=np.ones(shape), v=np.ones(shape), gh=np.ones(shape),
                       t=np.ones(shape), latitude=self.lat)
        pres = np.empty((2,) + shape)
        tmp = np.empty((2,) + shape)
        # index 0 is the NEGATIVE surface here, coded the way cfgrib reads it
        pres[0], tmp[0] = 20000.0, 220.0          # -2 PVU, the SH's
        pres[1], tmp[1] = 25000.0, 215.0          # +2 PVU, the NH's
        return _DS(potentialVorticity=self.pv_code, pres=pres, t=tmp,
                   latitude=self.lat)


@pytest.mark.parametrize("code", [[2147485648.0, 2000.0], [-2e-6, 2e-6]])
def test_each_hemisphere_reads_its_own_2pvu_surface(code):
    """cfgrib decodes -2e-6's sign bit as 2147485648; either way the SH gets
    the negative surface and the NH the positive one."""
    lat = np.array([40.0, 20.0, -20.0, -40.0])
    got = SA._upper_fields("x", _XR(lat, np.array(code)),
                           lambda a: np.asarray(a, dtype="float64"))
    sh = 220.0 * (100000.0 / 20000.0) ** 0.2854
    nh = 215.0 * (100000.0 / 25000.0) ** 0.2854
    assert np.allclose(got["theta_dt"][lat < 0], sh)
    assert np.allclose(got["theta_dt"][lat > 0], nh)
    assert set(got) == {"u300", "v300", "gh300", "t500", "theta_dt"}


def _tiny_mesh(upper):
    lon = np.arange(0.0, 360.0, 2.0)
    lat = np.arange(80.0, -80.5, -2.0)
    z = np.zeros((lat.size, lon.size))
    m = {"lon": lon, "lat": lat, "u": z, "v": z, "t": z + 280.0,
         "rh": z + 50.0, "prmsl": z + 1016.0, "sfcp": z + 1000.0,
         "valid": None}
    if upper:
        m.update(u300=z, v300=z, gh300=z, t500=z, theta_dt=z + 330.0)
    return m


def test_detect_fronts_hands_the_polar_jet_to_every_box(monkeypatch):
    axes = _axis(0.0, 359.0, 50.0)
    seen = []
    monkeypatch.setattr(SA, "_polar_jet_axes",
                        lambda got: axes if "theta_dt" in got else None)
    monkeypatch.setattr(FM, "_locate_fronts",
                        lambda *a, **k: seen.append(k.get("upper")) or [])
    monkeypatch.setattr(FM, "_find_mslp_lows", lambda *a, **k: [])
    SA.detect_fronts(mesh=_tiny_mesh(upper=True))
    assert seen and all(u is not None and u["axes"] is axes for u in seen)
    seen.clear()
    SA.detect_fronts(mesh=_tiny_mesh(upper=False))
    assert seen and all(u is None for u in seen)
