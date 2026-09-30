"""FrostByte's own TVSs off Level II velocity (nexrad_tvs).

WHAT THIS PINS. The radar's TVS has left the public feed (NTV, 2022) and the
MDA's TVS column fires rarely -- one TVS at KAMA in half an hour on the
evening of 2026-09-29 with twenty-odd tornado warnings out -- so Evan's "TVS
icon to track supercells" needed a detector of FrostByte's own. Tuned on that
evening's KAMA volumes, where the rules below took the candidates from a
field of near-radar clutter and a wind farm down to 17 detections, 15 of them
inside a tornado warning in effect at that volume:

- a couplet is the strongest outbound clockwise of the strongest inbound,
  across a TVS-sized window, on dealiased and despeckled velocity;
- a circulation is deep (three cuts, or 1.5 km) and in rain (a CC that says
  precipitation, or three cuts -- clutter does not reach the third);
- 70 kt with 50 kt at its base is a TVS (the TDA's own thresholds); a deep
  40 kt couplet is ROTATION, which keeps a supercell tracked between TVSs;
- a couplet that stays put while its storm moves is a fixed target.

Synthetic Rankine vortices in real nexrad_l2 Sweeps: no network.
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
from datetime import datetime, timedelta, timezone

import numpy as np
import pytest

import nexrad_l2
import nexrad_tvs as T

T0 = datetime(2026, 9, 30, 1, 22, tzinfo=timezone.utc)
ROWS, GATES, GATE_KM, FIRST_KM = 720, 560, 0.25, 2.125
VORTEX = (0.0, 40.0)                 # km east/north: 40 km due north
CELL = {"id": "Q6", "x": 0.0, "y": 40.0, "spd_kt": 30.0, "dbz": 60}


def _grid(el):
    az = (np.arange(ROWS) + 0.5) * 0.5
    rng = FIRST_KM + np.arange(GATES) * GATE_KM
    ground = rng * math.cos(math.radians(el))
    a = np.radians(az)[:, None]
    return ground[None, :] * np.sin(a), ground[None, :] * np.cos(a)


def _vortex(el, vmax, center=VORTEX, core_km=0.6, env=(8.0, 4.0)):
    """Radial velocity (m/s): a cyclonic Rankine vortex at `center` in a
    uniform wind `env` (u, v)."""
    gx, gy = _grid(el)
    dx, dy = gx - center[0], gy - center[1]
    r = np.hypot(dx, dy)
    vt = np.where(r <= core_km, vmax * r / core_km,
                  vmax * core_km / np.maximum(r, 1e-6))
    with np.errstate(invalid="ignore", divide="ignore"):
        u = env[0] - vt * dy / np.where(r > 0, r, 1.0)
        v = env[1] + vt * dx / np.where(r > 0, r, 1.0)
    ground = np.hypot(gx, gy)
    return ((u * gx + v * gy) / np.maximum(ground, 1e-6)).astype(np.float32)


def _sweep(moment, el, data, el_num=1, nyq=60.0):
    return nexrad_l2.Sweep(
        icao="KAMA", moment=moment, el_num=el_num, tilt=el, az_spacing=0.5,
        first_gate_km=FIRST_KM, gate_km=GATE_KM,
        az=((np.arange(ROWS) + 0.5) * 0.5).astype(np.float32),
        elev=np.full(ROWS, el, np.float32), dt_s=np.zeros(ROWS, np.float32),
        t0=T0, t1=T0, data=np.asarray(data, np.float32), nyquist_ms=nyq,
        alt_m=1100.0)


def _field(value):
    return np.full((ROWS, GATES), value, np.float32)


PLAN = [[0.5, "S"], [0.5, "D"], [0.9, "S"], [0.9, "D"], [1.3, "B"],
        [1.8, "B"], [2.4, "B"]]


def _hole(field, value, center=VORTEX, r_km=0.8, el=0.5):
    """`field` with `value` inside `r_km` of `center` (km east/north)."""
    gx, gy = _grid(el)
    out = np.array(field, np.float32)
    out[np.hypot(gx - center[0], gy - center[1]) <= r_km] = value
    return out


class _Volume:
    """A volume that hands back synthetic cuts by (el_num, moment). `hole`
    (cc, dbz) makes a debris core at the vortex on every surveillance cut:
    CC and REF set to those inside 0.8 km."""

    def __init__(self, vmax_by_tilt, cc=0.98, center=VORTEX, hole=None,
                 zdr=None):
        self.idx = {"plan": PLAN, "cuts": {}}
        self.cuts = {}
        for el_num, (angle, kind) in enumerate(PLAN, start=1):
            if kind in ("S", "B"):
                ref, rho = _field(50.0), _field(cc)
                if hole:
                    rho = _hole(rho, hole[0], center, el=angle)
                    ref = _hole(ref, hole[1], center, el=angle)
                self.cuts[(el_num, "REF")] = _sweep("REF", angle, ref, el_num)
                self.cuts[(el_num, "RHO")] = _sweep("RHO", angle, rho, el_num)
                if zdr is not None:
                    self.cuts[(el_num, "ZDR")] = _sweep(
                        "ZDR", angle, _field(zdr), el_num)
            if kind in ("D", "B"):
                vmax = vmax_by_tilt.get(angle, 0.0)
                self.cuts[(el_num, "VEL")] = _sweep(
                    "VEL", angle, _vortex(angle, vmax, center), el_num)

    def ensure_cut(self, moment, tilt, session=None):
        return len(PLAN), self.idx

    def read_cut(self, el, moment, idx=None):
        return self.cuts.get((el, moment))


def test_the_couplet_is_twice_the_vortex_across_its_core():
    dv = _sweep("VEL", 0.5, _vortex(0.5, 25.0))
    f = T.features(dv, cells=[CELL])
    assert f, "the vortex was not found"
    top = f[0]
    assert math.hypot(top["x"] - VORTEX[0], top["y"] - VORTEX[1]) < 1.0
    assert 2 * 25.0 * 0.8 <= top["dv_ms"] <= 2 * 25.0 + 1.0


def test_nothing_is_looked_for_away_from_the_radars_storms():
    dv = _sweep("VEL", 0.5, _vortex(0.5, 25.0))
    far = {"id": "Z9", "x": 60.0, "y": -60.0}
    assert T.features(dv, cells=[far]) == []
    assert T.features(dv, cells=[]) == []


def test_a_dealiasing_slip_is_not_a_couplet():
    """One gate two Nyquists off, in a smooth wind: the despeckle drops it,
    and no feature is left."""
    v = _vortex(0.5, 0.0)
    v[10, 150] -= 2 * 26.0                # az 5 deg, 40 km: near a cell
    cell = {"id": "S1", "x": 40.0 * math.sin(math.radians(5.25)),
            "y": 40.0 * math.cos(math.radians(5.25))}
    dv = _sweep("VEL", 0.5, v, nyq=26.0)
    assert T.features(dv, cells=[cell]) == []


def test_a_deep_strong_couplet_is_a_tvs_and_a_weaker_one_rotation():
    tvs = T.detect(_Volume({0.5: 26.0, 0.9: 24.0, 1.3: 22.0, 1.8: 20.0}),
                   [CELL])
    assert [d["kind"] for d in tvs] == ["tvs"]
    d = tvs[0]
    assert d["dv_kt"] >= 70 and d["low_dv_kt"] >= 50 and not d["etvs"]
    assert d["tilts"] >= 3 and d["src"] == "fb"
    assert math.hypot(d["x"] - VORTEX[0], d["y"] - VORTEX[1]) < 1.0
    rot = T.detect(_Volume({0.5: 13.0, 0.9: 13.0, 1.3: 12.0}), [CELL])
    assert [d["kind"] for d in rot] == ["rot"]
    assert 40 <= rot[0]["dv_kt"] < 70
    # Shallow -- two cuts at 40 km, a few hundred metres -- is neither.
    assert T.detect(_Volume({0.5: 26.0, 0.9: 24.0}), [CELL]) == []


def test_one_cut_without_it_is_stepped_over():
    """KAMA 01:28Z: 95 kt at 0.5, 65 at 0.9, nothing at 1.3 (range
    folded), 40 at 1.8 -- one circulation, three cuts deep."""
    got = T.detect(_Volume({0.5: 26.0, 0.9: 20.0, 1.3: 0.0, 1.8: 12.0}),
                   [CELL])
    assert [d["kind"] for d in got] == ["tvs"] and got[0]["tilts"] == 3


def test_clutter_shallow_and_out_of_rain_is_dropped_but_debris_is_not():
    """Two cuts 1.6 km apart at 115 km are deep enough -- unless the CC
    says the couplet is not in precipitation. Three cuts deep, a CC blanked
    by debris does not stop it."""
    far = (0.0, 115.0)
    cell = dict(CELL, x=far[0], y=far[1])
    v = {0.5: 26.0, 1.3: 24.0}
    got = T.detect(_Volume(v, center=far), [cell])
    assert got and got[0]["tilts"] == 2 and got[0]["kind"] == "tvs"
    assert T.detect(_Volume(v, cc=0.5, center=far), [cell]) == []
    deep = {0.5: 26.0, 0.9: 24.0, 1.3: 22.0}
    assert T.detect(_Volume(deep, cc=0.5), [CELL])


def test_a_debris_core_inside_rain_is_still_rain():
    cc = np.full((40, 40), 0.98, np.float32)
    assert T.precip_at(cc, 20, 20)
    cc[19:22, 18:23] = 0.55                 # a compact debris signature
    assert T.precip_at(cc, 20, 20)
    assert not T.precip_at(np.full((40, 40), 0.6, np.float32), 20, 20)


def test_a_fixed_couplet_under_a_moving_storm_is_dropped():
    """KAMA's wind farm east of Amarillo made a 74-120 kt 'couplet' in
    every volume at 95 deg / 15 km while the storms went past."""
    fixed = {"x": 14.9, "y": -1.3, "dv_kt": 81}
    moving = [{"x": -8.0 + k * 1.3, "y": -30.0 + k * 3.0, "dv_kt": 60}
              for k in range(4)]
    storm = {"id": "Q6", "x": 10.0, "y": -5.0, "spd_kt": 25.0}
    run = [(T0 + timedelta(minutes=6 * k), [dict(fixed), moving[k]],
            {"Q6": dict(storm)}) for k in range(4)]
    kept = T.drop_fixed(run)
    for k in range(4):
        assert kept[k] == [moving[k]], k
    # Under a storm that barely moves, still is what a slow tornado looks
    # like too: kept.
    slow = [(t, c, {"Q6": dict(storm, spd_kt=4.0)}) for t, c, _ in run]
    assert all(len(v) == 2 for v in T.drop_fixed(slow).values())
    # Two volumes five minutes apart under a slow storm are not enough to
    # call it fixed: it would only have gone a couple of km.
    near = [(T0, [dict(fixed)], {"Q6": dict(storm, spd_kt=10.0)}),
            (T0 + timedelta(minutes=5), [dict(fixed)],
             {"Q6": dict(storm, spd_kt=10.0)})]
    assert all(len(v) == 1 for v in T.drop_fixed(near).values())
    # Under a fast one they are: the storm went four km, the couplet none.
    fast = [(t, c, {"Q6": dict(storm, spd_kt=25.0)}) for t, c, _ in near]
    assert all(v == [] for v in T.drop_fixed(fast).values())


def test_a_wind_farm_hops_between_turbines_and_is_still_fixed():
    """KAMA 2026-09-30, 02:14Z: the same target came up 1.8-2.7 km from
    where it had been 11-17 minutes before while the cell it was pinned
    to went 12 km; the 1.5 km rule missed it and a 155 kt 'TVS' took the
    timing zone. A couplet nearer than a third of the way its storm moved
    is fixed; one near a fixed one is the next turbine; a real one moving
    with its storm is kept."""
    storm = {"id": "O7", "x": 12.0, "y": -9.0, "spd_kt": 38.0}
    hops = [(15.3, -1.3), (16.3, -1.7), (17.8, -1.7), (18.0, -1.7)]
    real = [(-25.2, -21.9), (-23.8, -19.6), (-22.2, -17.3), (-20.0, -15.0)]
    run = []
    for k, m in enumerate((0, 11, 17, 23)):
        cands = [{"x": hops[k][0], "y": hops[k][1], "dv_kt": 120},
                 {"x": real[k][0], "y": real[k][1], "dv_kt": 55}]
        if k == 3:
            # A neighbour 3 km off the farm, seen once: guilt by association.
            cands.append({"x": 21.0, "y": -1.5, "dv_kt": 50})
        run.append((T0 + timedelta(minutes=m), cands,
                    {"O7": dict(storm), "U9": {"id": "U9", "x": real[k][0],
                                               "y": real[k][1] + 2.0,
                                               "spd_kt": 18.0}}))
    kept = T.drop_fixed(run)
    for k in range(4):
        assert [d["dv_kt"] for d in kept[k]] == [55], k
    # A cell with no track yet (NEW) does not shelter the farm: the other
    # volume's cell moved.
    run[0] = (run[0][0], run[0][1], {"O7": {"id": "O7", "x": 12.0, "y": -9.0},
                                     "U9": run[0][2]["U9"]})
    assert [d["dv_kt"] for d in T.drop_fixed(run)[0]] == [55]


def test_the_radar_remembers_its_fixed_targets():
    """What the run dropped is learned per spot, by volume; a spot seen in
    two volumes drops the next couplet there on its own -- so the farm is
    known on the first volume of the night -- and a run settled twice is
    counted once."""
    storm = {"id": "Q6", "x": 10.0, "y": -5.0, "spd_kt": 25.0}
    farm = {"x": 14.9, "y": -1.3, "dv_kt": 81}
    run = [(T0 + timedelta(minutes=12 * k), [dict(farm)], {"Q6": dict(storm)})
           for k in range(2)]
    mem = T.learn_fixed([], run)
    assert len(mem) == 1 and mem[0]["n"] == 2
    assert T.learn_fixed(mem, run) == mem
    assert T.remembered(mem[0], now=T0 + timedelta(days=1))
    assert not T.remembered(mem[0], now=T0 + timedelta(days=60))
    assert not T.remembered(dict(mem[0], n=1), now=T0)
    # A lone volume, nothing to compare against: the memory drops it.
    lone = [(T0 + timedelta(hours=5), [dict(farm), {"x": -30.0, "y": 20.0,
                                                    "dv_kt": 70}],
             {"Q6": dict(storm)})]
    assert [d["dv_kt"] for d in T.drop_fixed(lone, mem)[0]] == [70]
    assert [d["dv_kt"] for d in T.drop_fixed(lone)[0]] == [81, 70]


def test_a_volume_without_velocity_says_so():
    class Empty(_Volume):
        def ensure_cut(self, moment, tilt, session=None):
            return None, self.idx
    assert T.detect(Empty({}), [CELL]) is None
    assert T.detect(_Volume({0.5: 26.0}), []) == []


def test_debris_in_the_couplet_is_a_tornado_on_the_ground():
    """A CC hole (0.6) in 50 dBZ echo on the couplet is a TDS; the same
    hole with the echo gone is not (no debris without a storm to loft
    it); a hole off the couplet is nobody's; high ZDR there says the low
    CC is not debris; and a TDS goes first among the volume's
    detections, before a stronger plain couplet."""
    deep = {0.5: 26.0, 0.9: 24.0, 1.3: 22.0}
    plain = T.detect(_Volume(deep), [CELL])
    assert plain and not plain[0]["tds"] and plain[0]["tds_cc"] is None
    got = T.detect(_Volume(deep, hole=(0.6, 50.0)), [CELL])
    assert got and got[0]["tds"] and got[0]["tds_cc"] == 0.6
    assert got[0]["kind"] == "tvs"
    # Weak echo in the hole: not a debris ball.
    assert not T.detect(_Volume(deep, hole=(0.6, 25.0)), [CELL])[0]["tds"]
    # The hole 6 km from the couplet: not on it.
    far = _Volume(deep, hole=(0.6, 50.0))
    for k in list(far.cuts):
        if k[1] in ("RHO", "REF"):
            angle = PLAN[k[0] - 1][0]
            base = _field(50.0 if k[1] == "REF" else 0.98)
            far.cuts[k] = _sweep(k[1], angle, _hole(
                base, 0.6 if k[1] == "RHO" else 50.0,
                (VORTEX[0] + 6.0, VORTEX[1]), el=angle), k[0])
    assert not T.detect(far, [CELL])[0]["tds"]
    # Big ZDR through the hole: melting hail or biology, not debris.
    assert not T.detect(_Volume(deep, hole=(0.6, 50.0), zdr=3.5),
                        [CELL])[0]["tds"]
    assert T.detect(_Volume(deep, hole=(0.6, 50.0), zdr=0.3),
                    [CELL])[0]["tds"]
    # A 45 kt couplet with debris is a tornado; drop_fixed and the
    # storms lane rank it first.
    weak = T.detect(_Volume({0.5: 14.0, 0.9: 13.0, 1.3: 13.0},
                            hole=(0.6, 50.0)), [CELL])
    assert weak and weak[0]["kind"] == "rot" and weak[0]["tds"]


def test_the_rotation_swath_is_every_strong_couplet_gate_binned():
    """The lowest cut's gates with a 40 kt+ couplet, near the storms and
    on echo, one per half-km bin, strongest first, capped; detect hands
    them back through `swath`; a quiet sweep gives none."""
    dv = _sweep("VEL", 0.5, _vortex(0.5, 25.0))
    pts = T.shear_points(dv, cells=[CELL])
    assert pts and all(len(p) == 3 for p in pts)
    assert all(p[2] >= 40 for p in pts)
    assert pts == sorted(pts, key=lambda p: -p[2])
    assert all(math.hypot(p[0] - VORTEX[0], p[1] - VORTEX[1]) < 4.0
               for p in pts)
    bins = {(math.floor(p[0] / 0.5), math.floor(p[1] / 0.5)) for p in pts}
    assert len(bins) == len(pts)
    assert T.shear_points(dv, cells=[CELL], max_points=3) == pts[:3]
    assert T.shear_points(_sweep("VEL", 0.5, _vortex(0.5, 5.0)),
                          cells=[CELL]) == []
    sw = {}
    got = T.detect(_Volume({0.5: 26.0, 0.9: 24.0, 1.3: 22.0}), [CELL],
                   swath=sw)
    # Off the dealiased sweep: the same bins, within a few knots.
    assert got and sw["shear"]
    assert {(math.floor(p[0] / 0.5), math.floor(p[1] / 0.5))
            for p in sw["shear"]} == bins
    assert abs(sw["shear"][0][2] - pts[0][2]) <= 6
