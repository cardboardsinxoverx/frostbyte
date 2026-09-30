"""Level II analysis (nexrad_l2_analysis): dealiasing, SRV, the column
products and the cross-section, on synthetic sweeps and a synthetic volume
-- nothing here touches the network. Plus the plumbing that carries the new
codes through radar_nexrad (rows, styles, cache slots, the slice picture).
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
import math
import os
from datetime import datetime, timezone

import numpy as np
import pytest

import nexrad_l2 as L
import nexrad_l2_analysis as A

T0 = datetime(2024, 5, 7, 2, 52, 45, tzinfo=timezone.utc)


def make_sweep(moment, data, el_num=1, tilt=0.5, gate_km=0.25,
               first_km=2.125, nyq=float("nan"), codes=None):
    nrow = (codes if codes is not None else data).shape[0]
    spacing = 360.0 / nrow
    return L.Sweep(
        icao="KTST", moment=moment, el_num=el_num, tilt=tilt,
        az_spacing=spacing, first_gate_km=first_km, gate_km=gate_km,
        az=((np.arange(nrow) + 0.5) * spacing).astype(np.float32),
        elev=np.full(nrow, tilt, dtype=np.float32),
        dt_s=np.zeros(nrow, dtype=np.float32), t0=T0, t1=T0,
        codes=codes, data=None if codes is not None else
        np.asarray(data, dtype=np.float32),
        scale=2.0, offset=129.0, unit="m/s", nyquist_ms=nyq,
        vcp=212, lat=36.175, lon=-95.564, alt_m=250.0)


def vel_sweep(v_true, vn, tilt=0.5):
    """A VEL sweep whose codes hold `v_true` folded into +/-vn, at the
    radar's own 0.5 m/s steps (NaN -> code 0, no data)."""
    folded = v_true - 2 * vn * np.round(v_true / (2 * vn))
    codes = np.where(np.isfinite(folded),
                     np.clip(np.rint(np.nan_to_num(folded) * 2 + 129), 2, 255),
                     0).astype(np.uint8)
    return make_sweep("VEL", None, tilt=tilt, nyq=vn, codes=codes)


def grid(nrow=720, ng=800, gate_km=0.25, first_km=2.125):
    az = np.radians((np.arange(nrow) + 0.5) * 360.0 / nrow)[:, None]
    r = (first_km + np.arange(ng) * gate_km)[None, :]
    return az, r


# --- 0. codes ------------------------------------------------------------------
def test_analysis_codes_ride_the_level_ii_grammar():
    assert L.parse_code("L2DV@0.5") == ("DV", 0.5)
    assert L.parse_code("l2srv@3.1") == ("SRV", 3.1)
    # A column product is made off the whole volume: no tilt, and a tilt on
    # one is not a code.
    assert L.parse_code("L2MESH") == ("MESH", None)
    assert L.parse_code("L2VILD") == ("VILD", None)
    for bad in ("L2MESH@0.5", "L2DV", "L2SRV@", "L2XX", "L2ETOP"):
        assert L.parse_code(bad) is None, bad
    assert L.make_code("posh") == "L2POSH"
    assert L.make_code("dv", 1.3) == "L2DV@1.3"
    assert L.with_tilt("L2VIL", 3.1) == "L2VIL"
    assert L.with_tilt("L2SRV@0.5", 3.1) == "L2SRV@3.1"
    assert L.slug("L2ET") == "L2ET" and L.slug("L2DV@0.5") == "L2DV_E005"
    assert L.is_volume_product("L2ET") and not L.is_volume_product("L2DV@0.5")
    assert set(L.PRODUCT_TITLES) == set(L.SWEEP_PRODUCTS + L.VOLUME_PRODUCTS)


# --- 1. geometry ----------------------------------------------------------------
def test_beam_geometry_round_trips():
    ground = np.array([10e3, 50e3, 150e3])
    for e in (0.5, 3.1, 19.5):
        slant, h = A.ground_to_slant(ground, e)
        assert np.allclose(A.beam_height_m(slant, e), h, atol=1.0)
        assert np.allclose(A.elevation_of(ground, h), e, atol=1e-6)
    # 0.5 deg at 100 km: the textbook ~1.46 km (4/3 earth).
    _s, h = A.ground_to_slant(100e3, 0.5)
    assert 1.35e3 < float(h) < 1.55e3


# --- 2. dealiasing ------------------------------------------------------------
def test_a_uniform_wind_folded_twice_over_comes_back_whole():
    az, r = grid()
    u, v, vn = 30.0, 20.0, 12.0            # 36 m/s against a 12 m/s Nyquist
    ce = math.cos(math.radians(0.5))
    v_true = (u * np.sin(az) + v * np.cos(az)) * ce * np.ones_like(r)
    sw = vel_sweep(v_true, vn)
    assert np.nanmax(np.abs(sw.values())) <= vn + 0.5
    dv = A.dealias(sw)
    err = np.abs(dv.values() - v_true)
    assert np.mean(err < 0.6) > 0.995
    assert dv.moment == "DV" and dv.derived.startswith("dealiased")


def test_a_couplet_past_the_nyquist_survives_dealiasing():
    """A 40 m/s Rankine vortex 60 km out, in a 15 m/s wind, at Vn 22: the
    vortex's inbound and outbound both fold, and both come back."""
    az, r = grid()
    x, y = r * np.sin(az), r * np.cos(az)
    env = 15.0 * np.sin(az) * np.ones_like(r)
    cx, cy, rad, vmax = 0.0, 60.0, 2.0, 40.0
    dx, dy = x - cx, y - cy
    d = np.hypot(dx, dy)
    vt = np.where(d < rad, vmax * d / rad, vmax * rad / np.maximum(d, 1e-6))
    # tangential (counterclockwise) wind, projected on the radial
    ux, uy = -vt * dy / np.maximum(d, 1e-6), vt * dx / np.maximum(d, 1e-6)
    radial = (ux * x + uy * y) / r
    v_true = env + radial
    vn = 22.0
    dv = A.dealias(vel_sweep(v_true, vn)).values()
    near = d < 6.0
    assert np.nanmin(v_true[near]) < -vn and np.nanmax(v_true[near]) > vn
    err = np.abs(dv - v_true)
    assert np.mean(err[near] < 1.0) > 0.97
    assert np.mean(err < 1.0) > 0.99


def test_a_speckled_field_at_the_nyquist_unfolds_as_one():
    """True -Vn - 3 with noise: the raw gates flicker between -Vn and +Vn,
    the case a hard region threshold gets wrong."""
    rng = np.random.default_rng(3)
    az, r = grid(nrow=360, ng=400)
    vn = 25.0
    v_true = -vn - 3.0 + rng.normal(0, 2.0, (360, 400)) + 0 * r
    # the wind rotates round the circle so the ring fits have a sine to see
    v_true = v_true * (0.2 + 0.8 * np.abs(np.cos(az)))
    dv = A.dealias(vel_sweep(v_true, vn)).values()
    assert np.mean(np.abs(dv - v_true) < 0.6) > 0.98


def test_no_nyquist_means_no_dealiasing():
    sw = make_sweep("VEL", np.ones((360, 50)))
    dv = A.dealias(sw)
    assert "not dealiased" in dv.derived
    assert np.allclose(dv.values(), 1.0)


def test_the_profile_fills_where_the_sweep_could_not_fit():
    prof = A.WindProfile(np.array([0.0, 10000.0]), np.array([10.0, 10.0]),
                         np.array([0.0, 0.0]))
    az = np.array([90.0, 270.0, 0.0])
    got = prof.radial(az, np.array([50.0]), 0.0, 0.0)
    assert np.allclose(got[:, 0], [10.0, -10.0, 0.0], atol=1e-6)


# --- 3. storm-relative -------------------------------------------------------------
def test_motion_text_round_trips():
    m = A.parse_motion("240/35")
    assert (m.dir_from, m.kt, m.source) == (240.0, 35.0, "user")
    assert A.parse_motion(" 90 @ 20 kt ").kt == 20.0
    for bad in ("", "bunkers", "400/20", "240/200", None):
        assert A.parse_motion(bad) is None
    assert m.text() == "240/35 kt"
    # From 270 at 20 kt: moving east.
    u, v = A.Motion(270.0, 20.0).uv_ms
    assert u == pytest.approx(20 * A.MS_PER_KT) and abs(v) < 1e-9


def test_srv_takes_the_storm_motion_out():
    az, r = grid(nrow=360, ng=100)
    m = A.Motion(270.0, 30.0)
    u, _v = m.uv_ms
    ce = math.cos(math.radians(0.5))
    dv = make_sweep("DV", (u * np.sin(az) * ce) * np.ones_like(r), nyq=20.0)
    srv = A.storm_relative(dv, m)
    assert np.nanmax(np.abs(srv.values())) < 1e-3
    assert srv.moment == "SRV" and "270/30" in srv.derived


def test_the_environment_reads_a_column():
    p = np.array([1000, 925, 850, 700, 600, 500, 400, 300, 250, 200.0])
    z = np.array([100, 800, 1500, 3100, 4300, 5800, 7500, 9600, 10900, 12400.0])
    t = np.array([28, 22, 18, 8, 0.5, -8, -19, -33, -42, -52.0])
    u = np.array([2, 8, 12, 15, 18, 22, 26, 32, 35, 38.0])
    v = np.array([10, 15, 14, 10, 8, 6, 5, 4, 4, 3.0])
    env = A.environment_from_profile(p, z, t, u, v)
    assert 4300 < env["h0_m"] < 4700
    assert 7400 < env["hm20_m"] < 7700
    d, s = env["bunkers_rm"]
    assert 0 <= d < 360 and 5 < s < 80


# --- 4. column products ---------------------------------------------------------
class FakeVolume:
    """A complete volume of REF cuts built from a function of (az deg,
    ground km, height m above the antenna)."""

    def __init__(self, path, angles, zfun, moment="REF"):
        self.path = str(path)
        self.ref = None
        self.angles = angles
        self.zfun = zfun
        self.moment = moment
        self.idx = {"plan": [[a, "S"] for a in angles], "vcp": 212,
                    "complete": True,
                    "cuts": {str(i + 1): {"m": [moment], "end": True, "a": a}
                             for i, a in enumerate(angles)}}

    def index(self, reload=False):
        return self.idx

    def fetch(self, stop=None, session=None):
        return self.idx

    def read_cut(self, el, moment, idx=None):
        e = self.angles[el - 1]
        nrow, ng = 360, 920
        azd = (np.arange(nrow) + 0.5)[:, None]
        slant = 2.125 + np.arange(ng) * 0.25
        h = A.beam_height_m(slant * 1000.0, e)
        ground = slant * np.cos(np.radians(e))
        z = self.zfun(azd, ground[None, :], h[None, :]).astype(np.float32)
        return make_sweep(moment, z, el_num=el, tilt=e, nyq=25.0)


ANGLES = [0.5, 1.5, 2.4, 3.4, 4.3, 6.0, 8.0, 10.0, 12.5, 15.6, 19.5]


def _storm(azd, gkm, h):
    """A 60 dBZ core to 11 km over az 80-100, 40-60 km out, 20 dBZ light
    rain under 3 km elsewhere."""
    core = (np.abs(azd - 90) < 10) & (np.abs(gkm - 50) < 10)
    z = np.where(core & (h < 11000), 60.0, np.nan)
    z = np.where(np.isnan(z) & (h < 3000) & (gkm < 150), 20.0, z)
    return z * np.ones_like(gkm) * np.ones_like(azd)


def test_column_math_on_one_column():
    H = np.array([1000, 3000, 6000, 9000, 12000.0])[:, None, None]
    Z = np.array([55, 55, 55, 30, 10.0])[:, None, None]
    et = A.echo_top_m(Z, H[:, 0, :])
    # 18 dBZ between 30 at 9 km and 10 at 12 km: 60 % of the way up.
    assert et[0, 0] == pytest.approx(10800, abs=1)
    vil = A.vil_kgm2(Z, H[:, 0, :])[0, 0]
    z55 = 10 ** 5.5
    want = 3.44e-6 * (z55 ** (4 / 7)) * 5000
    assert vil == pytest.approx(want + 3.44e-6 * ((z55 + 1e3) / 2) ** (4 / 7)
                                * 3000 + 3.44e-6 * ((1e3 + 10) / 2) ** (4 / 7)
                                * 3000, rel=1e-4)
    s = A.shi(Z, H[:, 0, :], 4000.0, 7000.0)
    assert s[0, 0] > 0
    assert A.mesh_mm(s)[0, 0] == pytest.approx(2.54 * math.sqrt(s[0, 0]))
    assert A.posh_pct(np.array([1e-6]), 4000.0)[0] == 0.0
    assert A.posh_pct(np.array([1e4]), 4000.0)[0] == 100.0


def test_column_products_off_a_volume(tmp_path):
    vol = FakeVolume(tmp_path / "KTST20240507_025245", ANGLES, _storm)
    env = {"h0_m": 4250.0, "hm20_m": 7550.0}
    cols = A.column_products(vol, env)
    assert cols["why"] == ""
    naz, ns = cols["ET"].shape
    row = 90
    col = int(50 / A.COLUMN_KM)
    # the core's top: the top tilt reaching 11 km is interpolated past it
    assert 34 < cols["ET"][row, col] < 45            # kft MSL
    assert cols["VIL"][row, col] > 40
    assert cols["MESH"][row, col] > 1.0              # in
    # SHI ~250 over H0 4.0 km ARL: Witt gives POSH ~77 %
    assert 60 <= cols["POSH"][row, col] <= 90
    # light rain: a top, no VIL worth painting, no hail
    lite = int(100 / A.COLUMN_KM)
    assert np.isfinite(cols["ET"][row, lite])
    assert np.isnan(cols["VIL"][row, lite])
    assert np.isnan(cols["MESH"][row, lite])
    # cached beside the volume, keyed by the freezing levels
    cached = [n for n in os.listdir(tmp_path) if ".col" in n]
    assert len(cached) == 1 and "_4250_7550" in cached[0]
    again = A.column_products(vol, env)
    assert np.allclose(np.nan_to_num(again["VIL"]), np.nan_to_num(cols["VIL"]),
                       atol=0.1)
    sw = A.column_sweep(again, "MESH")
    assert sw.unit == "in" and sw.gate_km == A.COLUMN_KM
    assert sw.values().shape == (naz, ns)


def test_no_freezing_level_means_no_hail_products(tmp_path):
    vol = FakeVolume(tmp_path / "KTST20240507_025245", ANGLES, _storm)
    cols = A.column_products(vol, {})
    assert "MESH" not in cols and "0 °C" in cols["why"]
    sw, why = A.product_sweep(vol, "POSH", env={})
    assert sw is None and "−20 °C" in why
    sw, why = A.product_sweep(vol, "VIL", env={})
    assert sw is not None and why == ""


def test_ref_cuts_take_one_cut_per_angle():
    idx = {"plan": [[0.48, "S"], [0.48, "D"], [0.88, "S"], [0.88, "D"],
                    [1.8, "B"], [0.48, "S"], [0.48, "D"], [8.0, "D"]],
           "cuts": {}}
    assert A.ref_cuts(idx) == [(1, 0.48), (3, 0.88), (5, 1.8), (8, 8.0)]
    assert A.moment_cuts(idx, "VEL") == [(2, 0.48), (4, 0.88), (5, 1.8),
                                          (8, 8.0)]
    assert A.moment_cuts(idx, "ZDR") == [(1, 0.48), (3, 0.88), (5, 1.8)]


# --- 5. cross-section -----------------------------------------------------------
def test_a_slice_through_the_core(tmp_path):
    vol = FakeVolume(tmp_path / "KTST20240507_025245", ANGLES, _storm)
    from pyproj import Proj
    p = Proj(proj="aeqd", lat_0=36.175, lon_0=-95.564, datum="WGS84")
    # west to east through the core at az 90, 30 to 70 km out
    lo_a, la_a = p(30e3, 0.0, inverse=True)
    lo_b, la_b = p(70e3, 0.0, inverse=True)
    xs = A.cross_section(vol, "REF", (la_a, lo_a), (la_b, lo_b), n=81)
    d, z, dist = xs["data"], xs["z_m"], xs["dist_km"]
    assert dist[-1] == pytest.approx(40.0, abs=0.2)
    mid = 40                                  # 50 km out: the core
    col = d[:, mid]
    alt = 250.0
    in_core = (z > 3000 + alt) & (z < 9000 + alt)
    assert np.nanmin(col[in_core]) == pytest.approx(60.0)
    assert np.all(np.isnan(col[z > 13000 + alt]))
    # outside the core (35 km out) only the light rain low down
    edge = d[:, 5]
    assert np.nanmax(edge) == pytest.approx(20.0)
    assert len(xs["tilts"]) == len(ANGLES)
    # without the fill, the gaps between the upper tilts stay open
    xs2 = A.cross_section(vol, "REF", (la_a, lo_a), (la_b, lo_b), n=81,
                          fill=False)
    assert np.isnan(xs2["data"][:, mid]).sum() > np.isnan(col).sum()


# --- 6. the renderer's side -------------------------------------------------------
@pytest.fixture(scope="module")
def R():
    import radar_nexrad
    return radar_nexrad


def test_the_new_codes_have_rows_styles_and_slots(R):
    for code in ("L2DV@0.5", "L2SRV@0.5", "L2ET", "L2VIL", "L2VILD",
                 "L2MESH", "L2POSH"):
        assert R.known_code(code)
        st = R.product_style(code)
        assert st["key"] in R.THRESHOLD_KEYS
        assert len(st["bounds"]) == st["cmap"].N + 1
    assert R.product_row("L2SRV@0.5")[2] == "vel"
    m = A.Motion(240.0, 35.0)
    a = R.panel_frame_path("KINX", "L2SRV@0.5", T0, True, stamp="x")
    b = R.panel_frame_path("KINX", "L2SRV@0.5", T0, True, stamp="x",
                           motion=m)
    assert a != b and b.endswith("_m240_35.png")
    assert os.path.basename(R.panel_dir("KINX", "L2MESH")) == "L2MESH"
    assert R.l2_base("SRV") == "VEL" and R.l2_base("REF") == "REF"


def test_xsect_moment_follows_the_pane(R):
    assert R.xsect_moment("L2ZDR@1.3") == "ZDR"
    assert R.xsect_moment("L2VIL") == "REF"
    assert R.xsect_moment("L2VEL@0.5") == "VEL"
    assert R.xsect_moment("N0G") == "DV"
    assert R.xsect_moment("N0C") == "RHO"
    assert R.xsect_moment("N0S") == "SRV"
    assert R.xsect_moment("L2PHI@0.5") == "KDP"
    assert R.xsect_moment("DVL") == "REF"
    assert R.xsect_moment("srv") == "SRV"


def test_level_ii_analysis_decodes_in_knots_and_columns_have_no_angle(R):
    az, r = grid(nrow=360, ng=40)
    dv = make_sweep("DV", 10.0 * np.ones((360, 40)), nyq=20.0)
    d = R.l2_decoded(dv)
    assert np.allclose(d["data"], 10.0 * R.MS_TO_KT)
    assert "Vn" in d["bar"]
    cols = {"ET": np.full((360, 20), 30.0, np.float32), "meta": dv,
            "edges_km": np.arange(21) * 0.5, "ntilt": 11}
    col = A.column_sweep(cols, "ET")
    d = R.l2_decoded(col)
    assert d["el"] is None and np.allclose(d["data"], 30.0)
    assert d["rng"][0] == 0.0 and d["rng"][-1] == pytest.approx(10.0)


def test_the_slice_draws(R, tmp_path):
    vol = FakeVolume(tmp_path / "KTST20240507_025245", ANGLES, _storm)
    xs = A.cross_section(vol, "REF", (36.17, -95.2), (36.18, -94.9), n=60)
    out = R.render_xsect(xs, "KINX", str(tmp_path / "xs.png"), dpi=40,
                         env={"h0_m": 4200.0, "hm20_m": 7300.0})
    assert os.path.getsize(out) > 5000


def test_the_rail_offers_every_analysis_product():
    """frostbyte_gui's Level II Analysis band, read off its source (the rail
    never imports the render stack)."""
    import ast
    src = os.path.join(_fb_root, "frostbyte_gui.py")
    with open(src, encoding="utf-8") as f:
        tree = ast.parse(f.read())
    got = {}
    for node in tree.body:
        if isinstance(node, ast.Assign):
            for t in node.targets:
                if isinstance(t, ast.Name) and t.id in (
                        "NEXRAD_L2_ANALYSIS", "_NEXRAD_L2_FAMILY"):
                    got[t.id] = ast.literal_eval(node.value)
    assert [m for m, _b in got["NEXRAD_L2_ANALYSIS"]] == list(
        L.SWEEP_PRODUCTS + L.VOLUME_PRODUCTS)
    import radar_nexrad
    for m, fam in got["_NEXRAD_L2_FAMILY"].items():
        assert radar_nexrad.L2_PRODUCTS[m][2] == fam, m



def test_the_probe_reads_every_moment_over_a_spot_from_the_cache_only():
    """One row per elevation the cuts on disk cover, every moment the
    cut carries at that gate, velocity in knots, RF where it folded, the
    beam's height; a spot past the last gate reads nothing; and the
    cached volumes are found by name, nearest one to a time."""
    import math
    import os
    import numpy as np
    fixture = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                           "testdata", "nexrad_l2_trim.ar2")
    vol = L.Volume(path=fixture)
    sw = vol.read_cut(1, "REF")
    vals = sw.values()
    r, g = np.unravel_index(int(np.nanargmax(np.nan_to_num(vals, nan=-99.0))),
                            vals.shape)
    az = (r + 0.5) * sw.az_spacing
    rng = sw.first_gate_km + g * sw.gate_km
    x, y = rng * math.sin(math.radians(az)), rng * math.cos(math.radians(az))
    got = A.probe(vol, x, y)
    assert got["az"] == pytest.approx(az, abs=0.3)
    assert got["rng_km"] == pytest.approx(rng, abs=0.3)
    assert [row["tilt"] for row in got["rows"]] == [0.5]
    row = got["rows"][0]
    assert row["vals"]["REF"] == pytest.approx(float(vals[r, g]), abs=0.6)
    assert row["vals"]["VEL"] == "RF" and row["vals"]["SW"] == "RF"
    assert 0.9 <= row["vals"]["RHO"] <= 1.05
    assert row["h_kft"] > 5.0                     # 163 km out at 0.5 deg
    assert got["moments"] == ["REF", "VEL", "SW", "ZDR", "RHO", "KDP"]
    far = A.probe(vol, 0.0, 600.0)
    assert all(v is None for v in far["rows"][0]["vals"].values())
    assert far["moments"] == []
    # The cache lister: names alone, an index beside each, nearest in time.
    import tempfile
    from datetime import datetime, timedelta, timezone
    with tempfile.TemporaryDirectory() as root:
        d = os.path.join(root, "KAMA")
        os.makedirs(d)
        for key in ("KAMA20260930_031200", "KAMA20260930_031800",
                    "KAMA20260930_032400"):
            open(os.path.join(d, key), "wb").close()
            open(os.path.join(d, key + ".json"), "w").write("{}")
        open(os.path.join(d, "KAMA20260930_033000"), "wb").close()  # no index
        open(os.path.join(d, "junk.txt"), "w").close()
        refs = L.cached_volumes("kama", root=root)
        assert [r.key[-6:] for r in refs] == ["031200", "031800", "032400"]
        t = datetime(2026, 9, 30, 3, 20, tzinfo=timezone.utc)
        v = L.cached_volume_at("KAMA", t, root=root)
        assert v is not None and v.path.endswith("031800") and v.ref is None
        assert L.cached_volume_at("KAMA", t + timedelta(hours=2),
                                          root=root) is None
        assert L.cached_volumes("KTLX", root=root) == []
