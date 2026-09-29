"""The 3D radar volume (nexrad_vol3d + gui_web/radar_volume.html).

Backlog item 7 (2026-09-24): a whole Level II volume gridded into a capped
uint8 cube in Python and ray-marched in WebGL2 in the page. These pin the
beam geometry, the between-tilt blend (reflectivity tapers, the others take
the nearer valid gate, nothing past half a beam), the voxel cap, the payload
the page reads, the page itself (baked, self-contained, credited) and the
page's own arithmetic against Python's under node.

No network: the fixture volume in testdata/ and synthetic tilts.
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
import base64
import json
import os
import re
import shutil
import subprocess
import zlib
from datetime import datetime, timezone

import numpy as np
import pytest

import nexrad_l2
import nexrad_vol3d as V

HERE = os.path.dirname(os.path.abspath(__file__))
FIXTURE = os.path.join(HERE, "testdata", "nexrad_l2_trim.ar2")
T0 = datetime(2026, 9, 24, 19, 0, tzinfo=timezone.utc)


def _tilt(el, values, moment="REF", gate_km=0.25, first=2.125):
    """A _Tilt from a fake sweep: `values` [720, ngate] float32 (NaN = no
    data) in the moment's unit (m/s for VEL/SW, as the radar sends)."""
    class Sw:
        pass
    sw = Sw()
    sw.values = lambda: np.asarray(values, dtype=np.float32)
    sw.gate_km, sw.first_gate_km = gate_km, first
    sw.elevation, sw.tilt = el, el
    sw.t0 = sw.t1 = T0
    return V._Tilt(sw, moment, dxy_km=gate_km)


def _flat(v, ngate=800):
    return np.full((720, ngate), v, dtype=np.float32)


# --------------------------------------------------------------- geometry
def test_beam_coords_inverts_beam_height():
    h0 = 0.35
    for r, el in ((10.0, 0.5), (120.0, 0.5), (60.0, 4.0), (30.0, 19.5)):
        z = float(V.beam_height(r, el, h0))
        # ground range of that point, Doviak & Zrnic 2.28b
        e = np.radians(el)
        s = V.AE_KM * np.arcsin(r * np.cos(e) / (V.AE_KM + z))
        r2, el2 = V.beam_coords(s, z, h0)
        assert r2 == pytest.approx(r, abs=1e-6)
        assert el2 == pytest.approx(el, abs=1e-7)


def test_the_half_degree_beam_is_where_forecasters_expect_it():
    # 0.5 deg at 100 nm (185 km) is ~12 kft over the radar, the WSR-88D
    # beam-height chart's number: r sin e + r^2 / 2ae = 1.62 + 2.02 km.
    z = float(V.beam_height(185.2, 0.5, 0.0))
    assert 11.5 < z / 0.3048 < 12.3


def test_grid_shape_holds_the_cap_and_the_250_m_vertical():
    for radius in V.RADII:
        n, nz, dxy, dz = V.grid_shape(radius, 0.3)
        assert n * n * nz <= V.MAX_VOXELS
        assert n % 2 == 0
        assert dz == pytest.approx(0.25, abs=0.01)
        assert dxy == pytest.approx(2 * radius / n)
        assert dxy >= V.MIN_DXY_KM - 1e-9
    # a small cap trades the horizontal, never the vertical
    n, nz, _dxy, dz = V.grid_shape(150, 0.0, max_voxels=200_000)
    assert n * n * nz <= 200_000 and nz == 80


def test_codes_round_trip_to_half_a_step():
    for m, (lo, hi, _u, _t) in V.SCALES.items():
        v = np.linspace(lo, hi, 101, dtype=np.float32)
        c = V.to_codes(v, m)
        assert c.min() >= 1
        back = V.code_values(m)[c]
        assert np.max(np.abs(back - v)) <= (hi - lo) / 254 / 2 + 1e-4
    c = V.to_codes(np.array([np.nan, -99, 200], np.float32), "REF")
    assert list(c) == [0, 1, 255]


# --------------------------------------------------------------- gridding
def _grid(tilts, moment="REF", radius=60.0, h0=0.3, max_voxels=400_000):
    z0 = 0.25
    n, nz, dxy, dz = V.grid_shape(radius, z0, max_voxels=max_voxels)
    cube = V.grid_tilts(tilts, moment, radius, h0, z0, n, nz, dxy, dz)
    return cube, dict(n=n, nz=nz, dxy=dxy, dz=dz, z0=z0, h0=h0, r=radius)


def _voxel(g, x_km, y_km, z_km):
    i = int((x_km + g["r"]) / g["dxy"])
    j = int((y_km + g["r"]) / g["dxy"])
    k = int((z_km - g["z0"]) / g["dz"])
    return j, i, k


def test_a_uniform_echo_fills_between_the_tilts_and_nowhere_past_them():
    tilts = [_tilt(0.5, _flat(40.0)), _tilt(1.5, _flat(40.0)),
             _tilt(3.0, _flat(40.0))]
    cube, g = _grid(tilts)
    v40 = V.to_codes(np.float32([40.0]), "REF")[0]
    # 40 km east, a height inside the 0.5-3.0 wedge
    s = 40.0
    z_mid = float(V.beam_height(s, 1.8, g["h0"]))
    j, i, k = _voxel(g, s, 0.0, z_mid)
    assert abs(int(cube[k, j, i]) - int(v40)) <= 1
    # far above the top tilt (+ half a beam): the cone of silence
    z_hi = float(V.beam_height(s, 3.0 + V.HALF_BEAM + 1.0, g["h0"]))
    j, i, k = _voxel(g, s, 0.0, z_hi)
    assert cube[k, j, i] == 0
    # right over the radar, high up: empty
    assert cube[-1, g["n"] // 2, g["n"] // 2] == 0


def test_reflectivity_tapers_between_an_echo_and_no_echo():
    tilts = [_tilt(0.5, _flat(50.0)), _tilt(2.5, _flat(np.nan))]
    cube, g = _grid(tilts)
    s = 40.0
    vals = V.code_values("REF")
    got = []
    for el in (0.7, 1.5, 2.3):
        z = float(V.beam_height(s, el, g["h0"]))
        j, i, k = _voxel(g, s, 0.0, z)
        c = cube[k, j, i]
        got.append(float(vals[c]) if c else -99.0)
    # 50 dBZ fading toward the no-echo tilt, monotonically
    assert got[0] > got[1] > got[2]
    assert got[0] > 40 and got[1] < 50


def test_velocity_takes_the_nearer_valid_gate_and_never_averages_nothing():
    tilts = [_tilt(0.5, _flat(20.0), "VEL"),        # 20 m/s ~ 39 kt
             _tilt(2.5, _flat(np.nan), "VEL")]
    cube, g = _grid(tilts, moment="VEL")
    vals = V.code_values("VEL")
    s = 40.0
    near = float(V.beam_height(s, 1.0, g["h0"]))
    far = float(V.beam_height(s, 2.2, g["h0"]))
    j, i, k = _voxel(g, s, 0.0, near)
    assert vals[cube[k, j, i]] == pytest.approx(20.0 * V.MS_TO_KT, abs=0.6)
    j, i, k = _voxel(g, s, 0.0, far)
    assert cube[k, j, i] == 0


def test_the_cube_is_z_then_north_then_east():
    # echo only in the northeast quadrant (azimuths 0-90)
    v = _flat(np.nan)
    v[0:180, :] = 45.0
    cube, g = _grid([_tilt(0.5, v), _tilt(1.5, v)])
    z = float(V.beam_height(30.0, 1.0, g["h0"]))
    ne = _voxel(g, 20.0, 20.0, z)
    sw = _voxel(g, -20.0, -20.0, z)
    se = _voxel(g, 20.0, -20.0, z)
    assert cube[ne[2], ne[0], ne[1]] > 0
    assert cube[sw[2], sw[0], sw[1]] == 0
    assert cube[se[2], se[0], se[1]] == 0


def test_gate_pooling_keeps_a_small_core():
    # one 250 m gate of 60 dBZ in a ring of 20: a 1.3 km column must still
    # see the 60, not the neighbor the nearest gate happens to be
    v = _flat(20.0)
    v[:, 200] = 60.0
    t = _tilt(0.5, v)
    class Sw:
        pass
    sw = Sw()
    sw.values = lambda: v
    sw.gate_km, sw.first_gate_km = 0.25, 2.125
    sw.elevation = sw.tilt = 0.5
    sw.t0 = sw.t1 = T0
    pooled = V._Tilt(sw, "REF", dxy_km=1.4)
    assert pooled.codes.shape[1] < t.codes.shape[1]
    assert pooled.codes.max() == V.to_codes(np.float32([60.0]), "REF")[0]


# --------------------------------------------------------------- payload
def _fixture_payload(**kw):
    vol = nexrad_l2.Volume(path=FIXTURE)
    return V.build(vol, kw.pop("moment", "REF"), kw.pop("radius", 60),
                   max_voxels=kw.pop("max_voxels", 300_000), **kw)


def test_the_fixture_volume_builds_a_payload_the_page_can_read():
    p = _fixture_payload()
    m = p["meta"]
    raw = zlib.decompress(base64.b64decode(p["volume"]))
    assert len(raw) == m["n"] * m["n"] * m["nz"]
    assert m["n"] * m["n"] * m["nz"] <= 300_000
    assert m["icao"] == "KMPX" and m["vcp"] == 215
    assert m["tilts"] and m["tilts"][0] < 0.6       # the trim holds 0.5 only
    assert m["complete"] is True                    # a bare file is whole
    # the VCP planned 15 tilts; the trim kept one (the page's AVSET note
    # reads exactly this: complete, fewer scanned than planned)
    assert m["planned"] == 15 and len(m["tilts"]) == 1
    assert len(p["lut"]) == 256 * 3 * 2
    assert m["filter"] == "linear"
    cube = np.frombuffer(raw, np.uint8)
    assert (cube > 0).any()
    json.dumps(p, allow_nan=False)                  # the page's JSON.parse
    for k in ("states", "coast", "counties", "towns"):
        assert k in p["map"]


def test_colors_are_the_panes_own():
    import radar_nexrad
    lut = bytes.fromhex(V.lut_hex("REF"))
    st = radar_nexrad.product_style("L2REF@0.5")
    c = V.to_codes(np.float32([47.0]), "REF")[0]
    want = np.asarray(st["cmap"](st["norm"](47.0)))[:3] * 255
    got = np.frombuffer(lut, np.uint8).reshape(256, 3)[c]
    assert np.max(np.abs(got - want)) <= 1


def test_map_lines_pack_to_the_box_and_back():
    lat0, lon0 = 35.0, -97.0
    # a meridian through the radar, 2 deg long, and one far away
    lines = [(np.full(21, lon0), np.linspace(34.0, 36.0, 21)),
             (np.full(5, -80.0), np.linspace(30.0, 31.0, 5))]
    s = V.pack_lines(lines, lat0, lon0, 60.0)
    v = np.frombuffer(base64.b64decode(s), "<i2").reshape(-1, 2)
    pts = v[v[:, 0] != -32768] * V.MAP_UNIT_KM
    assert len(pts) >= 2
    assert np.all(np.abs(pts) <= 60.0 * 1.02 + 0.05)
    assert np.all(np.abs(pts[:, 0]) < 0.1)          # due north-south
    assert V.pack_lines([lines[1]], lat0, lon0, 60.0) == ""


def test_aeqd_distances_are_great_circle_distances():
    x, y = V.aeqd_km(35.0, -97.0, np.array([36.0]), np.array([-97.0]))
    assert y[0] == pytest.approx(111.19, abs=0.1) and abs(x[0]) < 1e-6


# --------------------------------------------------------------- the page
def _baked(tmp_path, **kw):
    p = _fixture_payload(**kw)
    out = str(tmp_path / "vol.html")
    V.write_page(p, out)
    with open(out, encoding="utf-8") as f:
        return f.read(), p


def test_the_page_is_baked_self_contained_and_credited(tmp_path):
    html, _p = _baked(tmp_path)
    assert V.PLACEHOLDER not in html
    assert "</script" not in html.split('id="fb-vol3d"', 1)[1] \
        .split("</script>", 1)[0]
    # no CDN, no fetch: the page runs off a thumb drive
    assert not re.search(r'<(script|link)[^>]+(src|href)="(https?:)?//', html)
    assert "fetch(" not in html
    import fb_banner
    m = re.search(r'var FB_CREDIT = (".*?");', html)
    assert m and json.loads(m.group(1)) == fb_banner.LITE_BRAND


def test_a_partial_volume_gets_its_own_page_name(tmp_path):
    vol = nexrad_l2.Volume(path=FIXTURE)
    whole = V.page_path(vol, "REF", 150, root=str(tmp_path))
    vol._idx = dict(vol.index(), complete=False)
    part = V.page_path(vol, "REF", 150, root=str(tmp_path))
    assert whole != part
    assert whole.endswith(f"_REF_R150_{V.viewer_tag()}.html")


def test_a_changed_viewer_bakes_a_new_page(tmp_path):
    a, b = tmp_path / "a.html", tmp_path / "b.html"
    a.write_text("viewer one " + V.PLACEHOLDER)
    b.write_text("viewer two " + V.PLACEHOLDER)
    assert V.viewer_tag(str(a)) != V.viewer_tag(str(b))
    assert len(V.viewer_tag()) == 8


def test_the_cli_bakes_and_says_where(tmp_path, capsys):
    out = str(tmp_path / "cli.html")
    rc = V.main(["KMPX", "--volume", FIXTURE, "--radius", "60",
                 "--max-voxels", "200000", "--out", out])
    said = capsys.readouterr().out
    assert rc == 0 and os.path.exists(out)
    assert f"VOL3D_PAGE {out}" in said
    # asked again, the baked page answers without a rebuild
    mt = os.path.getmtime(out)
    assert V.main(["KMPX", "--volume", FIXTURE, "--radius", "60",
                   "--out", out]) == 0
    assert os.path.getmtime(out) == mt


def test_the_cli_says_why_when_there_is_nothing(tmp_path, capsys):
    rc = V.main(["KMPX", "--volume", FIXTURE, "--moment", "PHI",
                 "--out", str(tmp_path / "x.html")])
    said = capsys.readouterr().out
    # the trimmed fixture carries PHI on its one surveillance cut; either a
    # page or a reason, never silence
    assert ("VOL3D_PAGE" in said) or ("VOL3D_ERROR" in said)
    assert rc in (0, 1)


# ---------------------------------------------- the page's own arithmetic
NODE = shutil.which("node")

_HARNESS = r"""
const vm = require('vm');
const fs = require('fs');
const html = fs.readFileSync(process.argv[2], 'utf8');
const scripts = [...html.matchAll(/<script>([\s\S]*?)<\/script>/g)].map(m => m[1]);
let src = scripts[scripts.length - 1].replace(/\nboot\(\);\s*$/, '\n');
const stub = () => ({style: {}, classList: {toggle() {}, add() {}, remove() {}},
                     addEventListener() {}, textContent: '', innerHTML: ''});
const ctx = {document: {getElementById: stub, querySelectorAll: () => [],
                        createElement: stub, body: {appendChild() {}}},
             window: {}, atob: s => Buffer.from(s, 'base64').toString('binary'),
             Math, JSON, Float32Array, Uint8Array, Int16Array, console,
             performance: {now: () => 0}};
vm.createContext(ctx);
vm.runInContext(src, ctx);
const payload = JSON.parse(fs.readFileSync(process.argv[3], 'utf8'));
vm.runInContext('P = ' + JSON.stringify(payload) + '; M = P.meta;', ctx);
const out = {};
out.lines = Array.from(vm.runInContext('lines16(P.map.test)', ctx));
out.values = [1, 2, 100, 255].map(c => vm.runInContext('codeValue(' + c + ')', ctx));
vm.runInContext('S.thr = 30; S.sense = "abs"; buildAlpha();', ctx);
out.alpha = Array.from(vm.runInContext('ALPHA', ctx));
out.code30 = vm.runInContext('valueCode(30)', ctx);
out.codem30 = vm.runInContext('valueCode(-30)', ctx);
process.stdout.write(JSON.stringify(out));
"""


@pytest.mark.skipif(NODE is None, reason="node is not installed")
def test_the_page_reads_codes_lines_and_thresholds_as_python_writes_them(
        tmp_path):
    html_path = os.path.join(_fb_sources.ROOT, "gui_web", V.TEMPLATE_NAME)
    lines = [(np.array([-97.0, -97.0, -96.8]), np.array([34.9, 35.1, 35.1]))]
    packed = V.pack_lines(lines, 35.0, -97.0, 60.0)
    meta = {"moment": "VEL", "lo": V.SCALES["VEL"][0],
            "hi": V.SCALES["VEL"][1], "unit": "kt"}
    pay = tmp_path / "p.json"
    pay.write_text(json.dumps({"meta": meta,
                               "map": {"unit_km": V.MAP_UNIT_KM,
                                       "test": packed}}))
    js = tmp_path / "h.js"
    js.write_text(_HARNESS)
    got = json.loads(subprocess.run(
        [NODE, str(js), html_path, str(pay)], check=True,
        capture_output=True, text=True, timeout=60).stdout)
    # two segments: (p0,p1) and (p1,p2)
    v = np.frombuffer(base64.b64decode(packed), "<i2").reshape(-1, 2)
    pts = v[v[:, 0] != -32768] * V.MAP_UNIT_KM
    assert np.allclose(np.reshape(got["lines"], (-1, 2)),
                       [pts[0], pts[1], pts[1], pts[2]], atol=1e-4)
    py = V.code_values("VEL")
    assert np.allclose(got["values"], py[[1, 2, 100, 255]], atol=1e-4)
    a = np.array(got["alpha"])
    assert a[0] == 0
    # |V| >= 30 kt shows, symmetric, stronger reads more opaque
    assert a[got["code30"]] > 0 and a[got["codem30"]] > 0
    assert a[V.to_codes(np.float32([29.0]), "VEL")[0]] == 0
    assert a[V.to_codes(np.float32([-29.0]), "VEL")[0]] == 0
    assert a[V.to_codes(np.float32([80.0]), "VEL")[0]] > a[got["code30"]]


# ---------------------------------------------- the window's mirrors
def test_the_windows_pickers_mirror_the_engine():
    import fb_radar3d_gui as G
    assert tuple(m for m, _t in G.MOMENTS) == V.MOMENTS
    assert dict(G.MOMENTS) == {m: nexrad_l2.MOMENT_TITLES[m]
                               for m in V.MOMENTS}
    assert G.RADII == V.RADII and G.DEFAULT_RADIUS == V.DEFAULT_RADIUS
    assert G.SCRIPT.replace(os.sep, "/") == "engine/nexrad_vol3d.py"
    assert os.path.exists(os.path.join(_fb_sources.ROOT, G.SCRIPT))


@pytest.mark.parametrize("code,moment", [
    ("N0B", "REF"), ("N1B", "REF"), ("N0G", "VEL"), ("N0S", "VEL"),
    ("N2U", "VEL"), ("N0X", "ZDR"), ("N3C", "RHO"), ("N0K", "KDP"),
    ("L2VEL@0.5", "VEL"), ("L2RHO@1.3", "RHO"), ("L2SRV@0.5", "VEL"),
    ("L2MESH", "REF"), ("DVL", "REF"), ("", "REF")])
def test_the_window_opens_on_what_the_pane_shows(code, moment):
    import fb_radar3d_gui as G
    assert G.moment_for(code) == moment


_SOFT_HARNESS = r"""
const vm = require('vm');
const fs = require('fs');
const html = fs.readFileSync(process.argv[2], 'utf8');
const scripts = [...html.matchAll(/<script>([\s\S]*?)<\/script>/g)].map(m => m[1]);
let src = scripts[scripts.length - 1].replace(/\nboot\(\);\s*$/, '\n');
const stub = () => ({style: {}, classList: {toggle() {}, add() {}, remove() {}},
                     addEventListener() {}, textContent: '', innerHTML: '',
                     clientWidth: 64, clientHeight: 48});
const ctx = {document: {getElementById: stub, querySelectorAll: () => [],
                        createElement: stub, body: {appendChild() {}}},
             window: {}, atob: s => Buffer.from(s, 'base64').toString('binary'),
             Math, JSON, Float32Array, Uint8Array, Int16Array,
             Uint8ClampedArray, console, performance: {now: () => 0}};
vm.createContext(ctx);
vm.runInContext(src, ctx);
/* a 32 x 32 x 16 cube: a 50 dBZ block in the middle, nothing else */
vm.runInContext(`
  M = {moment: 'REF', lo: -30, hi: 97, n: 32, nz: 16, dxy: 2, dz: 0.5,
       radius_km: 32, z0_km: 0, filter: 'linear', unit: 'dBZ'};
  VOL = new Uint8Array(32 * 32 * 16);
  for (var k = 4; k < 12; k++) for (var j = 12; j < 20; j++)
    for (var i = 12; i < 20; i++) VOL[(k * 32 + j) * 32 + i] = valueCode(50);
  LUT = new Uint8Array(768); for (var q = 3; q < 768; q++) LUT[q] = 200;
  S.thr = 20; S.sense = 'ge'; S.ex = 3;
  CANVAS = document.getElementById('gl');
  SOFT = {nb: [4, 4, 2]};
  buildAlpha();
  S.yaw = 0; S.pitch = 0.6; S.dist = 110; S.target = [0, 0, 6];
  camera();
`, ctx);
const out = {occ: Array.from(vm.runInContext('SOFT.occ', ctx))};
for (const mode of [0, 1, 2]) {
  vm.runInContext('S.mode = ' + mode, ctx);
  const px = new Uint8ClampedArray(40 * 30 * 4);
  ctx.PX = px;
  vm.runInContext('softMarch(PX, 40, 30)', ctx);
  const a = []; for (let q = 3; q < px.length; q += 4) a.push(px[q]);
  out['m' + mode] = {center: px[(15 * 40 + 20) * 4 + 3],
                     corner: px[3], lit: a.filter(v => v > 0).length};
  /* the sharp pass: the same picture a row at a time, read smooth */
  const whole = new Uint8ClampedArray(40 * 30 * 4);
  ctx.PX = whole;
  vm.runInContext('softMarch(PX, 40, 30, 0, 30, true)', ctx);
  const rows = new Uint8ClampedArray(40 * 30 * 4);
  for (let y = 0; y < 30; y++) {
    ctx.PX = rows.subarray(y * 40 * 4);
    ctx.Y = y;
    vm.runInContext('softMarch(PX, 40, 30, Y, Y + 1, true)', ctx);
  }
  out['m' + mode].banded = whole.every((v, i) => v === rows[i]);
  out['m' + mode].smooth = whole[(15 * 40 + 20) * 4 + 3];
}
process.stdout.write(JSON.stringify(out));
"""


@pytest.mark.skipif(NODE is None, reason="node is not installed")
def test_the_cpu_path_draws_every_look_where_the_gpu_is_off(tmp_path):
    """Chromium gives no WebGL at all under --disable-gpu, which is how
    FrostByte runs on a machine that failed its GPU probe (and offscreen):
    the page ray-marches on the CPU instead. A block of echo in the middle
    of the box must show at the center of the picture, in each look, and
    nowhere near the corner; empty blocks are marked skippable."""
    html_path = os.path.join(_fb_sources.ROOT, "gui_web", V.TEMPLATE_NAME)
    js = tmp_path / "soft.js"
    js.write_text(_SOFT_HARNESS)
    got = json.loads(subprocess.run(
        [NODE, str(js), html_path], check=True, capture_output=True,
        text=True, timeout=120).stdout)
    # 4 x 4 x 2 blocks of 8: the echo spans the middle four columns, both
    # layers; the rest are empty and get stepped over
    assert sum(got["occ"]) == 8 and len(got["occ"]) == 32
    for mode in ("m0", "m1", "m2"):
        assert got[mode]["center"] > 0, mode
        assert got[mode]["corner"] == 0, mode
        assert 0 < got[mode]["lit"] < 40 * 30, mode
    assert got["m1"]["center"] == 255 and got["m2"]["center"] == 255
    # held still, the page marches the picture again at full size, a band
    # of rows per frame and read smooth: the bands add up to the whole
    for mode in ("m0", "m1", "m2"):
        assert got[mode]["banded"], mode
        assert got[mode]["smooth"] > 0, mode
