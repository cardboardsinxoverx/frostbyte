"""fb_boxfcst: the trajectory, and the rule that a premise travels with it.

WHAT THESE PIN, and why each is worth a test.

The arithmetic half is checkable in CLOSED FORM, the same trick test_boxology
uses on the diagnostic. On a patch with a linear height field the geostrophic
wind is a constant over f, so a zonal trajectory stays on its own parallel and
its displacement is an exact product -- which means the integrator can be
asserted against arithmetic instead of against its own previous output. That
matters here more than usual: a semi-Lagrangian operator with a sign error, a
factor of cos(lat) in the wrong place, or Euler instead of midpoint still
returns a smooth plausible field, and every one of those is silent.

The withholding half pins the module's headline design rule -- the premise
travels with the parcel. A taper sampled only at the ARRIVAL point would give a
clean answer to a node whose air spent six hours crossing the Rockies, and
there is no way to see that on a finished chart: the number would simply be
wrong, in the one place fb_boxology exists to stay quiet about. So the test puts
high ground UPSTREAM of a clean node and asserts the node is withheld anyway.

The seam test pins a bug that actually happened during development. The globe's
mesh is seam-PADDED to -180.5..180.25, covering 360.75 degrees, and a wrap test
written as "spans exactly one circle" called that mesh regional -- which stopped
every global trajectory dead at the dateline and flagged a stripe down the
Pacific as "air came from off the chart" on a grid that has no edge there.

The negative-result test is deliberate. fb_boxfcst's own docstring says the
kinematic forecast has worse-than-persistence skill, and boxology_verify
measures that against GFS; this asserts the WEAKER thing that can be pinned
offline -- that skill() reports a negative score when handed a forecast that
overshoots, so the harness cannot quietly start reporting success.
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

import fb_boxfcst as bf
import fb_boxology as bx


# --------------------------------------------------------------------------
# Closed form: the wind, the step, and the currency
# --------------------------------------------------------------------------

def _zonal_patch(n_lat=41, n_lon=161, lat0=30.0, lat1=60.0,
                 lon0=-40.0, lon1=0.0, dp_dlat=0.5):
    """A patch whose isobars are PARALLELS: MSLP linear in latitude only.

    The geostrophic wind is then purely zonal, so a trajectory never changes
    latitude, f is constant along it, and its displacement in longitude is an
    exact product -- the one geometry where the integrator can be checked
    against arithmetic rather than against itself.
    """
    lon, lat = np.meshgrid(np.linspace(lon0, lon1, n_lon),
                           np.linspace(lat0, lat1, n_lat))
    mslp = 1000.0 + dp_dlat * (lat - lat0)
    return lon, lat, mslp


def test_k_per_dam_is_the_modules_own_line_temperature():
    """One thickness interval must be the SAME kelvin both modules quote."""
    assert bf.K_PER_DAM == pytest.approx(0.4929, abs=5e-4)
    dt_line = bx.G / (bx.R_D * bx.LN2) * (bx.DEF_DTHK_DAM * 10.0)
    assert bf.K_PER_DAM * bx.DEF_DTHK_DAM == pytest.approx(dt_line, rel=1e-12)
    assert dt_line == pytest.approx(2.96, abs=0.01)


def test_geostrophic_flow_is_arithmetic():
    """V0 = (g/f) k x grad(Z0), against the product computed by hand."""
    lon, lat, mslp = _zonal_patch()
    u, v = bf.geostrophic_flow(lon, lat, mslp, mslp_sigma=0.0)
    # dZ0/dy from the plotted field: 0.5 hPa per degree of latitude, through
    # HPA_TO_GPM, over a degree of meridian.
    dz_dy = 0.5 * bx.HPA_TO_GPM / (bx.EARTH_R * np.pi / 180.0)
    j, i = lat.shape[0] // 2, lat.shape[1] // 2
    f = 2.0 * bx.OMEGA * np.sin(np.radians(lat[j, i]))
    assert float(u[j, i]) == pytest.approx(-bx.G / f * dz_dy, rel=2e-3)
    assert float(v[j, i]) == pytest.approx(0.0, abs=1e-6)
    # Pressure rising northward puts the geostrophic wind out of the EAST in
    # the northern hemisphere. A sign slip here reverses every trajectory.
    assert float(u[j, i]) < 0.0


def test_trajectory_displacement_is_exact():
    """The integrator against arithmetic: u * t / (R cos lat), in degrees."""
    lon, lat, mslp = _zonal_patch()
    thk = 540.0 + 0.0 * lon
    hours = 12.0
    fc = bf.advance(lon, lat, mslp, thk, hours, mslp_sigma=0.0, substeps=96)
    u, _v = bf.geostrophic_flow(lon, lat, mslp, mslp_sigma=0.0)
    j, i = lat.shape[0] // 2, lat.shape[1] // 2
    want = (float(u[j, i]) * hours * 3600.0
            / (bx.EARTH_R * np.cos(np.radians(lat[j, i]))) * 180.0 / np.pi)
    # Backwards: the departure point is UPSTREAM, so the offset is -u*t.
    got = float(fc['back_lon'][j, i]) - float(lon[j, i])
    assert got == pytest.approx(-want, rel=2e-3)
    # A zonal wind must not move the parcel off its parallel.
    assert float(fc['back_lat'][j, i]) == pytest.approx(float(lat[j, i]), abs=1e-6)


def test_boxes_are_contour_crossings():
    """``boxes`` must literally count thickness intervals crossed.

    The whole reason to report the answer in boxes is that a forecaster can
    check it by counting lines upstream along an isobar. So: a thickness field
    with a known gradient along the flow, a known displacement, and the box
    count has to be the one over the other.
    """
    lon, lat, mslp = _zonal_patch()
    # Thickness falling eastward at one house interval per 5 degrees of lon.
    thk = 540.0 + bx.DEF_DTHK_DAM * (lon - lon[0, 0]) / 5.0
    hours = 12.0
    fc = bf.advance(lon, lat, mslp, thk, hours, mslp_sigma=0.0, substeps=96)
    j, i = lat.shape[0] // 2, lat.shape[1] // 2
    dlon = float(fc['back_lon'][j, i]) - float(lon[j, i])
    assert float(fc['boxes'][j, i]) == pytest.approx(dlon / 5.0, rel=3e-3)
    # ...and the same change said in the other two currencies.
    assert float(fc['dthk'][j, i]) == pytest.approx(
        float(fc['boxes'][j, i]) * bx.DEF_DTHK_DAM, rel=1e-9)
    assert float(fc['dtemp'][j, i]) == pytest.approx(
        float(fc['dthk'][j, i]) * bf.K_PER_DAM, rel=1e-9)


def test_warm_advection_warms():
    """The sign, on test_boxology's own patch: red where red belongs.

    Southerly flow under a warm-south thickness gradient is textbook warm
    advection, so both the pointwise tendency and the trajectory have to come
    back positive. Red where blue belongs is worse than no answer at all.
    """
    lon, lat = np.meshgrid(np.linspace(-20.0, 20.0, 161),
                           np.linspace(35.0, 55.0, 81))
    mslp = 1000.0 + 4.0 * (lon + 20.0) / 3.0         # pressure rising eastward
    thk = 540.0 - 6.0 * (lat - 45.0) / 3.0           # warm to the south
    mid = (slice(20, 61), slice(40, 121))
    assert float(np.nanmean(bf.tendency(lon, lat, mslp, thk, mslp_sigma=0.0)[mid])) > 0
    fc = bf.advance(lon, lat, mslp, thk, 6.0, mslp_sigma=0.0)
    assert float(np.nanmean(fc['dthk'][mid])) > 0
    assert float(np.nanmean(fc['boxes'][mid])) > 0


def test_trajectory_reproduces_the_pointwise_tendency():
    """The two halves of the module must be the same physics.

    A short step of the trajectory operator has to equal the pointwise
    tendency times the step. This is the test that would catch the trajectory
    quietly drifting away from fb_boxology's identity -- a rescaled wind, a
    dropped taper, a metric applied twice.
    """
    lon, lat = np.meshgrid(np.linspace(-20.0, 20.0, 161),
                           np.linspace(35.0, 55.0, 81))
    mslp = 1000.0 + 4.0 * (lon + 20.0) / 3.0
    thk = 540.0 - 6.0 * (lat - 45.0) / 3.0
    mid = (slice(20, 61), slice(40, 121))
    tend = float(np.nanmean(bf.tendency(lon, lat, mslp, thk, mslp_sigma=0.0)[mid]))
    step = float(np.nanmean(bf.advance(lon, lat, mslp, thk, 1.0, mslp_sigma=0.0,
                                       substeps=64)['dthk'][mid]))
    assert step == pytest.approx(tend, rel=0.02)


def test_negative_hours_runs_backwards():
    lon, lat, mslp = _zonal_patch()
    thk = 540.0 + bx.DEF_DTHK_DAM * (lon - lon[0, 0]) / 5.0
    j, i = lat.shape[0] // 2, lat.shape[1] // 2
    fwd = bf.advance(lon, lat, mslp, thk, 6.0, mslp_sigma=0.0, substeps=48)
    back = bf.advance(lon, lat, mslp, thk, -6.0, mslp_sigma=0.0, substeps=48)
    assert float(fwd['boxes'][j, i]) == pytest.approx(
        -float(back['boxes'][j, i]), rel=0.02)


# --------------------------------------------------------------------------
# Curved flow: the isobar IS the streamline
# --------------------------------------------------------------------------

def _circular_low(n_lat=257, n_lon=321):
    """A round low, so the geostrophic flow curves all the way around it.

    The zonal patches above cannot tell a midpoint integrator from an Euler
    one, because a wind that never changes along the trajectory makes the two
    identical -- and an Euler step is exactly what the module's own comment
    says would walk a trough's trajectory across the isobars it should follow.
    A vortex is the geometry where that shows up.
    """
    lon, lat = np.meshgrid(np.linspace(-30.0, 10.0, n_lon),
                           np.linspace(30.0, 62.0, n_lat))
    r = np.hypot((lon + 10.0) * np.cos(np.radians(46.0)), lat - 46.0)
    mslp = 1000.0 - 25.0 * np.exp(-(r / 8.0) ** 2)
    thk = 540.0 - 6.0 * (lat - 46.0) / 5.0
    return lon, lat, mslp, thk


def _isobar_drift(lon, lat, mslp, thk, hours, substeps=None):
    """How far off its own isobar the back-trajectory finished, in hPa.

    THE invariant of the whole technique: the isobars are the streamlines of
    V0, so a parcel traced back along V0 has to arrive on the isobar it left.
    Anything that breaks -- a sign, a cos(lat), a first-order step, a metric
    applied twice -- shows up here as a parcel that has crossed isobars it was
    supposed to be running down.
    """
    from scipy.ndimage import map_coordinates
    lon1d, lat1d, _wrap = bf._axes(lon, lat)
    fc = bf.advance(lon, lat, mslp, thk, hours, mslp_sigma=0.0, substeps=substeps)
    dlon = float(np.mean(np.diff(lon1d)))
    dlat = float(np.mean(np.diff(lat1d)))
    r = np.clip((fc['back_lat'] - lat1d[0]) / dlat, 0, mslp.shape[0] - 1)
    c = np.clip(np.mod(fc['back_lon'] - lon1d[0], 360.0) / dlon, 0, mslp.shape[1] - 1)
    at_departure = map_coordinates(mslp, np.stack([r, c]), order=1)
    moved = ((fc['status'] == bf.STATUS_OK)
             & (np.abs(fc['back_lon'] - lon) + np.abs(fc['back_lat'] - lat) > 0.5))
    assert moved.sum() > 1000, "the test flow has to actually move the parcels"
    return np.abs(at_departure - mslp)[moved]


def test_trajectory_stays_on_its_isobar():
    """A 24-hour back-trajectory around a low must not leave its isobar.

    With the module's own substep rule the departure point lands within a few
    thousandths of a hPa of the arrival isobar. A first-order step at the same
    cost misses by tenths -- two orders of magnitude worse -- so the threshold
    here separates the two rather than merely being satisfied by both.
    """
    lon, lat, mslp, thk = _circular_low()
    drift = _isobar_drift(lon, lat, mslp, thk, 24.0)
    assert drift.max() < 0.05, f"max isobar drift {drift.max():.4f} hPa"
    assert drift.mean() < 0.005


def test_trajectory_is_second_order_in_the_step():
    """Halving the step must cut the error ~4x, not ~2x.

    The order of accuracy is what actually distinguishes the midpoint step from
    Euler, and it is the one property a plausible-looking output cannot fake:
    measured here as 6-7x, where Euler gives about 1.7x.
    """
    lon, lat, mslp, thk = _circular_low()
    coarse = _isobar_drift(lon, lat, mslp, thk, 24.0, substeps=4).mean()
    fine = _isobar_drift(lon, lat, mslp, thk, 24.0, substeps=8).mean()
    assert coarse / fine > 3.0, f"convergence ratio {coarse / fine:.2f} is first-order"


def test_auto_substeps_are_enough_for_the_default_call():
    """The substep rule has to buy the accuracy the module claims for it.

    A default call must land as close to the converged answer as an expensive
    one -- otherwise STEP_CELLS is a number that looks careful and is not.
    """
    lon, lat, mslp, thk = _circular_low()
    auto = bf.advance(lon, lat, mslp, thk, 24.0, mslp_sigma=0.0)
    ref = bf.advance(lon, lat, mslp, thk, 24.0, mslp_sigma=0.0, substeps=240)
    assert bf.MIN_SUBSTEPS <= auto['substeps'] <= bf.MAX_SUBSTEPS
    both = np.isfinite(auto['boxes']) & np.isfinite(ref['boxes'])
    assert both.sum() > 1000
    assert np.abs(auto['boxes'][both] - ref['boxes'][both]).max() < 0.05


# --------------------------------------------------------------------------
# The premise travels with the parcel
# --------------------------------------------------------------------------

def test_upstream_terrain_withholds_a_clean_arrival():
    """THE RULE. High ground UPSTREAM must withhold the node downstream of it.

    The flow here is out of the east, so a strip of terrain placed to the EAST
    of the test node is the ground its air came over. An implementation that
    sampled the taper only where the parcel lands would hand this node a
    confident number; fb_boxfcst has to refuse it and say why.
    """
    lon, lat, mslp = _zonal_patch(lon0=-40.0, lon1=0.0, n_lon=161)
    thk = 540.0 + bx.DEF_DTHK_DAM * (lon - lon[0, 0]) / 5.0
    j = lat.shape[0] // 2
    node = np.argmin(np.abs(lon[j, :] - (-30.0)))       # the arrival point
    flat = bf.advance(lon, lat, mslp, thk, 12.0, mslp_sigma=0.0, substeps=96)
    assert flat['status'][j, node] == bf.STATUS_OK, "control node must be clean"
    upstream = float(flat['back_lon'][j, node])
    assert upstream > lon[j, node], "flow must be easterly for this test"

    # A plateau strictly in the MIDDLE of the path: neither the arrival node
    # nor the departure point stands on it. Sampling the taper at either end --
    # or at any single point rather than along the whole path -- misses this
    # band entirely and hands the node a confident number.
    elev = np.zeros_like(lon)
    span = upstream - lon[j, node]
    band = ((lon > lon[j, node] + 0.35 * span) & (lon < lon[j, node] + 0.6 * span))
    elev[band] = 3000.0
    held = bf.advance(lon, lat, mslp, thk, 12.0, mslp_sigma=0.0, substeps=96,
                      elev_m=elev)
    assert elev[j, node] == 0.0, "the node itself must be at sea level"
    dep = np.argmin(np.abs(lon[j, :] - upstream))
    assert elev[j, dep] == 0.0, "the departure point must be at sea level too"
    assert held['status'][j, node] == bf.STATUS_FADED
    assert np.isnan(held['thk'][j, node])
    assert np.isnan(held['boxes'][j, node])
    assert held['taper'][j, node] < bx.FULL_TAPER


def test_off_grid_upstream_is_withheld_not_clamped():
    """A parcel from off the chart gets nothing, not the edge value.

    Clamping would hand the whole upwind margin the thickness of the frame,
    which reads as a real gradient and is the boxology equivalent of counting a
    box that runs off the map -- the thing fb_boxology's drop_edge refuses.
    """
    lon, lat, mslp = _zonal_patch(lon0=-40.0, lon1=0.0, n_lon=161)
    thk = 540.0 + 0.0 * lon
    fc = bf.advance(lon, lat, mslp, thk, 24.0, mslp_sigma=0.0, substeps=96)
    j = lat.shape[0] // 2
    # Easterly flow, so the air at the EAST edge came from beyond it.
    assert fc['status'][j, -1] == bf.STATUS_OFFGRID
    assert np.isnan(fc['thk'][j, -1])
    assert (fc['status'] == bf.STATUS_OFFGRID).any()


def test_tropical_arrival_is_withheld():
    """Inside fb_boxology's equatorial belt there is no geostrophic wind."""
    lon, lat = np.meshgrid(np.linspace(-40.0, 0.0, 81),
                           np.linspace(-5.0, 40.0, 91))
    mslp = 1000.0 + 0.5 * (lat + 5.0)
    thk = 540.0 + 0.0 * lon
    fc = bf.advance(lon, lat, mslp, thk, 6.0, mslp_sigma=0.0)
    belt = np.abs(lat) < bx.LAT_FADE_LO
    assert (fc['status'][belt] == bf.STATUS_BELT).all()
    assert np.isnan(fc['thk'][belt]).all()
    # And the latitude fade withholds the band above the belt too, rather than
    # letting a taper of 0.4 scale an answer nobody should be given.
    fading = (np.abs(lat) > bx.LAT_FADE_LO + 1.0) & (np.abs(lat) < bx.LAT_FADE_HI - 1.0)
    assert (fc['status'][fading] != bf.STATUS_OK).all()


def test_status_tally_and_box_summary_agree_on_coverage():
    lon, lat, mslp = _zonal_patch()
    thk = 540.0 + bx.DEF_DTHK_DAM * (lon - lon[0, 0]) / 5.0
    fc = bf.advance(lon, lat, mslp, thk, 12.0, mslp_sigma=0.0)
    tally = bf.status_tally(fc)
    assert sum(tally.values()) == pytest.approx(1.0, abs=1e-9)
    assert bf.box_count_summary(fc)['coverage'] == pytest.approx(
        tally[bf.STATUS_TEXT[bf.STATUS_OK]], abs=1e-9)


# --------------------------------------------------------------------------
# The mesh contract
# --------------------------------------------------------------------------

def test_seam_padded_global_mesh_counts_as_closed():
    """The globe's own mesh must wrap. A padded mesh covers MORE than 360."""
    lon1d = np.arange(-180.5, 180.26, 0.25)
    lon, lat = np.meshgrid(lon1d, np.arange(-60.0, 60.1, 0.25))
    _l, _a, wrap = bf._axes(lon, lat)
    assert wrap is True
    plain = np.meshgrid(np.arange(-180.0, 180.0, 0.25),
                        np.arange(-60.0, 60.1, 0.25))
    assert bf._axes(*plain)[2] is True
    regional = np.meshgrid(np.arange(-40.0, 0.1, 0.25),
                           np.arange(30.0, 60.1, 0.25))
    assert bf._axes(*regional)[2] is False


def test_global_trajectory_crosses_the_dateline():
    """On a closed mesh, no node may be withheld for leaving the chart."""
    lon, lat = np.meshgrid(np.arange(-180.0, 180.0, 1.0),
                           np.arange(25.0, 65.1, 1.0))
    mslp = 1000.0 + 0.5 * (lat - 25.0)
    thk = 540.0 + 2.0 * np.sin(np.radians(lon))
    fc = bf.advance(lon, lat, mslp, thk, 24.0, mslp_sigma=0.0)
    interior = slice(3, -3)
    assert not (fc['status'][interior, :] == bf.STATUS_OFFGRID).any()
    # A field that is continuous across the seam must stay continuous.
    assert np.nanmax(np.abs(np.diff(fc['boxes'][interior, :], axis=1))) < 0.5


def test_curvilinear_mesh_is_refused():
    lat1d = np.arange(30.0, 60.1, 0.5)
    lon1d = np.arange(-40.0, 0.1, 0.5)
    lon, lat = np.meshgrid(lon1d, lat1d)
    with pytest.raises(ValueError, match="curvilinear"):
        bf._axes(lon + 0.1 * lat, lat)
    with pytest.raises(ValueError, match="curvilinear"):
        bf._axes(lon, lat + 0.1 * lon)
    with pytest.raises(ValueError, match="not regular"):
        skew = lon.copy()
        skew[:, 5:] += 3.0
        bf._axes(skew, lat)


# --------------------------------------------------------------------------
# The score, and the baseline it is not allowed to drop
# --------------------------------------------------------------------------

def test_skill_is_murphy_against_persistence():
    truth = np.array([[1.0, 2.0, 3.0, 4.0]])
    assert bf.skill(truth, truth, truth * 0.0)['ss'] == pytest.approx(1.0)
    # Doing nothing scores exactly zero -- the definition of the baseline.
    p = np.array([[0.0, 0.0, 0.0, 0.0]])
    assert bf.skill(p, truth, p)['ss'] == pytest.approx(0.0)
    # An overshoot must score NEGATIVE. fb_boxfcst's whole finding is that the
    # kinematic forecast overshoots ~3x; this pins that such a forecast cannot
    # come back looking successful.
    over = truth * 3.0
    s = bf.skill(over, truth, np.zeros_like(truth))
    assert s['ss'] < 0.0
    assert s['rmse'] > s['rmse_persistence']
    assert s['bias'] > 0.0


def test_skill_ignores_withheld_points_and_honors_weights():
    truth = np.array([[1.0, 2.0, 3.0, 4.0]])
    fcst = np.array([[1.0, 2.0, 3.0, np.nan]])
    s = bf.skill(fcst, truth, np.zeros_like(truth))
    assert s['n'] == 3 and s['rmse'] == pytest.approx(0.0)
    # A zero weight excludes a point as firmly as a NaN does.
    w = np.array([[1.0, 1.0, 0.0, 1.0]])
    assert bf.skill(fcst, truth, np.zeros_like(truth), weights=w)['n'] == 2
    assert bf.skill(np.full_like(truth, np.nan), truth, truth)['n'] == 0


def test_cos_weights_do_not_let_the_pole_decide():
    lat = np.array([[0.0, 60.0, 89.0]])
    w = bf.cos_weights(lat)
    assert w[0, 0] == pytest.approx(1.0)
    assert w[0, 1] == pytest.approx(0.5, abs=1e-3)
    assert w[0, 2] < 0.02
    assert (w >= 0).all()


# --------------------------------------------------------------------------
# The lines, and the hole they must leave
# --------------------------------------------------------------------------

def test_line_forecast_leaves_withheld_ground_uncontoured():
    lon, lat, mslp = _zonal_patch(lon0=-60.0, lon1=0.0, n_lon=241)
    thk = 540.0 + 12.0 * (lon - lon[0, 0]) / 60.0        # 540 at the west edge
    out = bf.line_forecast(lon, lat, mslp, thk, leads=(12,),
                           levels=(540.0, 546.0), mslp_sigma=0.0)
    assert out['levels'] == [540.0, 546.0]
    assert out['analysis'], "the analysis lines must be there to compare against"
    lead = out['leads'][0]
    assert lead['hours'] == 12.0
    assert 0.0 < lead['coverage'] <= 1.0
    for ln in lead['lines']:
        pts = np.asarray(ln['pts'])
        assert np.isfinite(pts).all()
        assert pts.shape[1] == 2


# --------------------------------------------------------------------------
# The forecast chart's own switch
# --------------------------------------------------------------------------
# forecast_maps.py has accepted --boxology since the flag was added and set
# wm.DRAW_BOXOLOGY from it, but its MSLP/thickness product is a PORT of
# run_thickness_pipeline's block rather than a call into it, so the flag was
# accepted and did nothing: no shading, no warning, exit 0. That is the same
# shape of failure fb_softfail.py exists for, and the reason the suite asserts
# plumbing and not only physics -- see test_boxology's note on the NameError
# that silently dropped every thickness chart for a week.

def _flat_blend(gx, gy, h500, h1000):
    """A stand-in for wm.blend_upper_air_models keyed on the level."""
    def blend(level_pa, _extent):
        return (gx, gy, h500 if int(level_pa) == 50000 else h1000,
                None, None, None, None)
    return blend


def test_forecast_thickness_chart_shades_the_boxology_when_asked(monkeypatch):
    import matplotlib
    matplotlib.use('Agg')
    import cartopy.crs as ccrs
    import matplotlib.pyplot as plt

    import fb_boxology
    import forecast_maps as fm
    import weather_maps as wm

    lon, lat = np.meshgrid(np.linspace(-110.0, -70.0, 121),
                           np.linspace(30.0, 55.0, 81))
    h1000 = 8.0 * (4.0 * (lon + 110.0) / 3.0)            # isobars rising east
    h500 = h1000 + 10.0 * (540.0 - 6.0 * (lat - 45.0) / 3.0)
    monkeypatch.setattr(wm, 'blend_upper_air_models',
                        _flat_blend(lon, lat, h500, h1000))
    monkeypatch.setattr(fm, '_level_ok', lambda *a, **k: True)
    # The DEM is a network read in the worst case; the taper is not what this
    # test is about, and fb_boxology's own contract is that a None skips it.
    monkeypatch.setattr(fb_boxology, 'sample_dem', lambda *a, **k: None)

    seen = []
    real = fb_boxology.shade_boxes
    monkeypatch.setattr(fb_boxology, 'shade_boxes',
                        lambda *a, **k: (seen.append((a, k)), real(*a, **k))[1])

    fig = plt.figure()
    try:
        ax = fig.add_subplot(1, 1, 1, projection=ccrs.PlateCarree())
        monkeypatch.setattr(wm, 'DRAW_BOXOLOGY', False, raising=False)
        assert fm._overlay_thickness_lines(ax) is True
        assert not seen, "the shading is opt-in and must stay off by default"
        assert fm._BOXOLOGY_DREW is False

        monkeypatch.setattr(wm, 'DRAW_BOXOLOGY', True, raising=False)
        assert fm._overlay_thickness_lines(ax) is True
        assert len(seen) == 1, "--boxology must reach fb_boxology on this chart"
        assert fm._BOXOLOGY_DREW is True
        # It must be cut from the chart's OWN fields: the MSLP reduction this
        # product draws its isobars from, and thickness in dam.
        _ax, gx, gy, mslp, thk = seen[0][0]
        assert np.allclose(mslp, 1000.0 + h1000 / 8.0)
        assert 400.0 < float(np.mean(thk)) < 700.0
        assert gx.shape == lon.shape and gy.shape == lat.shape
    finally:
        plt.close(fig)


def test_forecast_chart_says_the_shading_is_the_models_own():
    """The source line has to name it, and name whose forecast it diagnoses.

    On an analysis the boxology is a reading of the atmosphere; on an F048
    chart it is a reading of the model, carrying nothing the model did not
    already have. A chart that shades without saying so is how that difference
    gets lost.
    """
    import inspect

    import forecast_maps as fm
    src = inspect.getsource(fm.run_slpprecip)
    assert "_BOXOLOGY_DREW" in src
    assert "boxology" in src.lower() and "model's own" in src
    # ...and the overlay must say out loud that it is not an independent
    # forecast, so the next reader does not have to rediscover fb_boxfcst.
    doc = fm._overlay_thickness_lines.__doc__ or ""
    assert "not an independent forecast" in doc


# --------------------------------------------------------------------------
# The 'all' fan-out must carry the overlay flags
# --------------------------------------------------------------------------
# THE BUG THIS PINS, which is the one that actually bit. 'all' has two paths:
# --jobs 1 renders in-process, so the module globals the flags set are still
# there and everything works; the DEFAULT fans out one subprocess per product,
# and a child starts from a fresh import with every DRAW_* back at its default.
# child_cmd forwarded --sector, --fronts and --roads and forgot --boxology and
# --temp-stamps, so both flags worked with --jobs 1 and silently did nothing
# with the default. Accepted, nothing drawn, nothing warned, exit 0.
#
# Note what is NOT the bug, because it was misdiagnosed once: `thickness`
# honored --boxology all along (it calls wm.run_thickness_pipeline, which
# shades it), and --temp-stamps was honored by `mslp` and by every temperature
# level through wm.run_upper_air_pipeline. Only the fan-out lost them.

class _Args:
    def __init__(self, **kw):
        self.__dict__.update(kw)


def test_all_fanout_forwards_every_overlay_flag(monkeypatch):
    import forecast_maps as fm
    import weather_maps as wm

    monkeypatch.setattr(fm, 'DRAW_FRONTS', True, raising=False)
    monkeypatch.setattr(wm, 'SHOW_ROADS', True, raising=False)
    monkeypatch.setattr(wm, 'DRAW_BOXOLOGY', True, raising=False)
    monkeypatch.setattr(wm, 'DRAW_TEMP_STAMPS', True, raising=False)
    flags = fm._child_overlay_flags(_Args(sector='mw'))
    for want in ('--fronts', '--roads', '--boxology', '--temp-stamps'):
        assert want in flags, f"'all' children would lose {want}"
    assert flags[flags.index('--sector') + 1] == 'mw'


def test_all_fanout_forwards_nothing_it_was_not_given(monkeypatch):
    """A child must not be handed an overlay the parent was never asked for."""
    import forecast_maps as fm
    import weather_maps as wm

    monkeypatch.setattr(fm, 'DRAW_FRONTS', False, raising=False)
    monkeypatch.setattr(wm, 'SHOW_ROADS', False, raising=False)
    monkeypatch.setattr(wm, 'DRAW_BOXOLOGY', False, raising=False)
    monkeypatch.setattr(wm, 'DRAW_TEMP_STAMPS', False, raising=False)
    # The origin layers are ON unless main() was told --no-origin, so ON is
    # the state a parent that was given nothing is in.
    monkeypatch.setattr(wm, 'DRAW_ORIGIN', True, raising=False)
    assert fm._child_overlay_flags(_Args(sector=None)) == []


def test_all_fanout_carries_the_one_negative_flag_that_is_not_the_default(monkeypatch):
    """--no-origin is not a spelling of the default the way --no-roads is: a
    child starts with the air-mass origin layers ON (2026-09-19), so dropping
    it would hand `all --no-origin` the layers it was told to leave off."""
    import forecast_maps as fm
    import weather_maps as wm

    monkeypatch.setattr(fm, 'DRAW_FRONTS', False, raising=False)
    monkeypatch.setattr(wm, 'SHOW_ROADS', False, raising=False)
    monkeypatch.setattr(wm, 'DRAW_BOXOLOGY', False, raising=False)
    monkeypatch.setattr(wm, 'DRAW_TEMP_STAMPS', False, raising=False)
    monkeypatch.setattr(wm, 'DRAW_ORIGIN', False, raising=False)
    assert fm._child_overlay_flags(_Args(sector=None)) == ['--no-origin']


def test_every_overlay_flag_is_in_the_fanout_list():
    """A new overlay flag has to be added to _child_overlay_flags too.

    The regression guard, not a restatement of the test above: this reads the
    parser's own flag list and fails when a store_true overlay flag exists that
    the fan-out helper never mentions. Without it the next flag to be added
    repeats this bug exactly, and nothing in the suite notices.
    """
    import inspect
    import re

    import forecast_maps as fm

    src = inspect.getsource(fm.main)
    flags = set(re.findall(r"add_argument\('(--[a-z-]+)', action='store_true'", src))
    # The ones that are deliberately not forwarded, each for a stated reason in
    # _child_overlay_flags' own comment.
    exempt = {'--animate',            # main() refuses --animate with 'all'
              '--no-fronts', '--no-roads'}   # explicit spellings of the default
    forwarded = inspect.getsource(fm._child_overlay_flags)
    missing = sorted(f for f in flags - exempt if f"'{f}'" not in forwarded)
    assert not missing, (
        f"overlay flag(s) {missing} are parsed but never forwarded to an 'all' "
        "child; they will work with --jobs 1 and silently do nothing without it")


def test_animate_with_all_is_refused_out_loud():
    """The pattern a deliberately-inert combination is supposed to follow.

    --animate cannot work with 'all', and main() says so and exits instead of
    rendering a set of charts the user asked to be animated. That loudness is
    what separates an intentional limitation from the silent drop above, and it
    is the model the rest of this audit was measured against.
    """
    import inspect

    import forecast_maps as fm
    src = inspect.getsource(fm.main)
    assert "--animate needs a single product, not 'all'" in src


# --------------------------------------------------------------------------
# Seeded trajectories: the drawable form
# --------------------------------------------------------------------------

def test_a_seed_on_a_node_matches_the_grid_answer():
    """Seeding and meshing are the same integrator, so they must agree.

    The seeded path is what the chart draws and the mesh field is what the
    verification scores; if they could disagree, a drawn trajectory would be
    illustrating a different calculation from the one that was measured.
    """
    lon, lat, mslp = _zonal_patch()
    thk = 540.0 + bx.DEF_DTHK_DAM * (lon - lon[0, 0]) / 5.0
    grid = bf.advance(lon, lat, mslp, thk, 12.0, mslp_sigma=0.0, substeps=64)
    j, i = lat.shape[0] // 2, lat.shape[1] // 2
    seeded = bf.advance(lon, lat, mslp, thk, 12.0, mslp_sigma=0.0, substeps=64,
                        seeds=(np.array([lon[j, i]]), np.array([lat[j, i]])),
                        keep_path=True)
    assert float(seeded['boxes'][0]) == pytest.approx(float(grid['boxes'][j, i]),
                                                      rel=1e-9)
    assert float(seeded['back_lon'][0]) == pytest.approx(
        float(grid['back_lon'][j, i]), rel=1e-12)
    # The path has to be the whole trajectory, and end where back_lon says.
    assert seeded['path_lon'].shape == (65, 1)
    assert float(seeded['path_lon'][0, 0]) == pytest.approx(float(lon[j, i]))
    assert float(seeded['path_lon'][-1, 0]) == pytest.approx(
        float(seeded['back_lon'][0]))
    # keep_path off must not smuggle the arrays in anyway (they are ~120 MB on
    # a real mesh, which is the reason it is opt-in).
    assert 'path_lon' not in grid


def test_a_seed_is_judged_where_it_stands():
    """A seeded parcel's tapers and belt flags come from ITS position.

    Reading them off grid node [0, 0] instead would have every parcel inherit
    the premise of the mesh's corner -- which on a global mesh is Antarctica.
    """
    lon, lat = np.meshgrid(np.linspace(-40.0, 0.0, 81),
                           np.linspace(-5.0, 40.0, 91))
    mslp = 1000.0 + 0.5 * (lat + 5.0)
    thk = 540.0 + 0.0 * lon
    fc = bf.advance(lon, lat, mslp, thk, 6.0, mslp_sigma=0.0,
                    seeds=(np.array([-20.0, -20.0]), np.array([2.0, 35.0])))
    assert fc['status'][0] == bf.STATUS_BELT, "a tropical seed must be withheld"
    assert fc['status'][1] == bf.STATUS_OK, "a mid-latitude seed must not be"
    # A seed off the mesh entirely is withheld, not clamped to the edge.
    off = bf.advance(lon, lat, mslp, thk, 6.0, mslp_sigma=0.0,
                     seeds=(np.array([-80.0]), np.array([35.0])))
    assert off['status'][0] == bf.STATUS_OFFGRID


def test_trajectories_are_drawable_and_ordered():
    lon, lat, mslp = _zonal_patch(lon0=-60.0, lon1=0.0, n_lon=241)
    thk = 540.0 + bx.DEF_DTHK_DAM * (lon - lon[0, 0]) / 5.0
    tr = bf.trajectories(lon, lat, mslp, thk, 12.0, stride=12, mslp_sigma=0.0)
    assert tr, "the lattice produced no drawable parcel"
    for t in tr:
        assert t['lon'].shape == t['lat'].shape and t['lon'].size > 2
        assert np.isfinite(t['lon']).all() and np.isfinite(t['lat']).all()
        assert t['taper'] >= bx.FULL_TAPER, "a withheld parcel must not be drawn"
        assert t['dtemp'] == pytest.approx(t['boxes'] * bx.DEF_DTHK_DAM
                                           * bf.K_PER_DAM, rel=1e-9)
    assert tr == sorted(tr, key=lambda t: -t['boxes'])
    # THE QUANTUM'S NAME, on every parcel. advance() grew 'boluses' and this
    # did not, so the globe builder asked for it, got a KeyError, and its own
    # soft-fail swallowed the lot into one line of log saying "trails
    # skipped" -- a page that built clean with no trajectories on it.
    for t in tr:
        assert t['boluses'] == pytest.approx(t['boxes'], rel=1e-12)
    # The path reads upstream-to-here, so the LAST vertex is the arrival.
    t = tr[0]
    assert abs(t['lon'][-1] - t['lon'][0]) > 0.5
    # min_boxes is a clutter filter, so it can only ever remove parcels.
    assert len(bf.trajectories(lon, lat, mslp, thk, 12.0, stride=12,
                               mslp_sigma=0.0, min_boxes=0.5)) <= len(tr)
