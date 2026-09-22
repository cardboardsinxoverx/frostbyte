"""Regression tests for the host-vortex follower, vortex removal and VORTEX_FOLLOW.

The 2026-09-18 vortex round found three things worth pinning:

  * follow_vortex / devortexed work mechanically (the circulation really goes, the far
    field really stays), so a future "removal doesn't help" is a finding about steering,
    not a bug in the inversion;
  * VORTEX_FOLLOW moves the REPORTED centre with the host model's own vortex, falls back to
    steering + beta the moment that vortex is lost, and never jumps when it does;
  * under VORTEX_FOLLOW_INTENSITY = 'steer' the intensity trace is the legacy one, bit for
    bit. INTENSITY_CAL was fitted on that pipeline; this is the guarantee that lets the
    track change without silently invalidating it.

Everything runs on a synthetic environment whose vortex position is prescribed, so the right
answer is known exactly. No network, no plotting.
Run: ./.venv-1/bin/python3 test_fbyt_vortex.py"""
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
from datetime import datetime, timezone

import numpy as np

import fbyt
from fbyt import Environment, run_model, STEER_LEVELS

FAIL = 0


def check(name, ok, detail=""):
    global FAIL
    print(f"  [{'PASS' if ok else 'FAIL'}] {name}" + (f"  ({detail})" if detail else ""))
    if not ok:
        FAIL += 1


LAT = np.arange(0.0, 40.01, 0.5)
LON = np.arange(-100.0, -39.99, 0.5)
TIMES = np.arange(0.0, 121.0, 12.0)
U_BG, V_BG = -4.0, 0.0                      # m/s: uniform easterlies, everywhere, all levels
VTX0 = (14.0, -60.0)                        # vortex centre at frame 0
VTX_STEP = (0.9, -1.5)                      # deg per 12 h: NW at ~10.4 kt, NOT the steering


def vortex_at(k):
    return VTX0[0] + VTX_STEP[0] * k, VTX0[1] + VTX_STEP[1] * k


def make_env(last_vortex_frame=None, jump_at=None, vmax_ms=30.0, rmax_deg=0.75):
    """Easterlies + a modified-Rankine cyclone whose centre moves as prescribed."""
    LO, LA = np.meshgrid(LON, LAT)
    shape = (len(TIMES), len(LAT), len(LON))
    u = {l: np.full(shape, U_BG) for l in STEER_LEVELS}
    v = {l: np.full(shape, V_BG) for l in STEER_LEVELS}
    for k in range(len(TIMES)):
        if last_vortex_frame is not None and k > last_vortex_frame:
            continue
        cla, clo = vortex_at(k)
        if jump_at is not None and k >= jump_at:
            clo -= 14.0                                      # a different vortex, far away
        cl = math.cos(math.radians(cla))
        dx, dy = (LO - clo) * cl, (LA - cla)
        r = np.maximum(np.hypot(dx, dy), 1e-6)
        vt = np.where(r < rmax_deg, vmax_ms * r / rmax_deg, vmax_ms * (rmax_deg / r) ** 0.6)
        vt = vt * np.exp(-(r / 9.0) ** 4)                    # finite: nothing beyond ~10 deg
        for l in STEER_LEVELS:
            u[l][k] += -vt * dy / r
            v[l][k] += vt * dx / r
    env = Environment(TIMES, LAT, LON, u, v, np.full(shape, 65.0),
                      np.full(shape[1:], 28.5), np.zeros(shape[1:], bool))
    return env


def _run(env, init, **ov):
    saved = {k: getattr(fbyt, k) for k in ov}
    try:
        for k, val in ov.items():
            setattr(fbyt, k, val)
        return run_model(env, init, verbose=False)
    finally:
        for k, val in saved.items():
            setattr(fbyt, k, val)


print("-- follow_vortex finds the prescribed centres --")
env = make_env()
trk = env.follow_vortex(*VTX0)
check("every frame found", all(x is not None for x in trk), f"{sum(x is not None for x in trk)}/{len(trk)}")
worst = max(math.hypot(x[1] - vortex_at(k)[0], (x[2] - vortex_at(k)[1]) * 0.95)
            for k, x in enumerate(trk) if x is not None)
check("centres within a grid cell of the truth", worst < 0.5, f"worst {worst:.2f} deg")
seeded_off = env.follow_vortex(VTX0[0] + 1.5, VTX0[1] - 1.5)
check("a seed 2 deg off still locks on", seeded_off[0] is not None
      and abs(seeded_off[0][1] - VTX0[0]) < 0.5)
check("a vortex outside the seed radius is NOT adopted",
      env.follow_vortex(VTX0[0] + 8.0, VTX0[1] + 8.0)[0] is None)
calm = Environment(TIMES, LAT, LON,
                   {l: np.full((len(TIMES), len(LAT), len(LON)), U_BG) for l in STEER_LEVELS},
                   {l: np.zeros((len(TIMES), len(LAT), len(LON))) for l in STEER_LEVELS},
                   np.full((len(TIMES), len(LAT), len(LON)), 65.0),
                   np.full((len(LAT), len(LON)), 28.5), np.zeros((len(LAT), len(LON)), bool))
check("no vortex -> every frame None", all(x is None for x in calm.follow_vortex(*VTX0)))

print("-- devortexed: the circulation goes, the environment stays --")
dv = env.devortexed(*VTX0)
az = np.linspace(0, 2 * np.pi, 72, endpoint=False)


def tangential(e, r_deg, k=0):
    cla, clo = vortex_at(k)
    las = cla + r_deg * np.cos(az)
    los = clo + r_deg * np.sin(az) / math.cos(math.radians(cla))
    uu, vv = e._sp(e.u[850][k], las, los), e._sp(e.v[850][k], las, los)
    return float((-uu * np.cos(az) + vv * np.sin(az)).mean()), float(uu.mean()), float(vv.mean())


for r in (2.0, 3.0):
    before, after = tangential(env, r)[0], tangential(dv, r)[0]
    check(f"tangential wind at {r:.0f} deg is >90% gone", abs(after) < 0.1 * abs(before),
          f"{before:.1f} -> {after:.2f} m/s")
_, ub, vb = tangential(dv, 2.0)
check("what is left inside is the background flow", abs(ub - U_BG) < 0.6 and abs(vb - V_BG) < 0.6,
      f"({ub:+.2f}, {vb:+.2f}) vs ({U_BG:+.1f}, {V_BG:+.1f})")
far = (slice(None), slice(None, 10))                       # the box's western 5 deg
check("the far field is untouched",
      float(np.abs(dv.u[500][0][far] - env.u[500][0][far]).max()) < 1e-9)
check("the original environment is not modified", float(np.abs(env.u[850][0] - U_BG).max()) > 10.0)
check("rh / sst / land are shared, not copied", dv.rh600 is env.rh600 and dv.sst_c is env.sst_c)
check("the track rides along on the copy", dv.vortex_track == trk)
check("second call is the cached object", env.devortexed(*VTX0) is dv)

print("-- VORTEX_FOLLOW: the reported centre moves with the host vortex --")
INIT = {'lat': VTX0[0] + 0.4, 'lon': VTX0[1] + 0.3, 'vmax': 45.0, 'dtg': '2026080100'}
env.cycle = datetime(2026, 8, 1, 0, tzinfo=timezone.utc)   # same cycle as init: lag 0
base = _run(env, INIT, VORTEX_FOLLOW=False)
fol = _run(env, INIT, VORTEX_FOLLOW=True)
k48 = fol['fhr'].index(48)
want = (INIT['lat'] + VTX_STEP[0] * 4, INIT['lon'] + VTX_STEP[1] * 4)
check("f048 = observed fix + the vortex's own displacement (constant offset)",
      abs(fol['lat'][k48] - want[0]) < 0.3 and abs(fol['lon'][k48] - want[1]) < 0.3,
      f"{fol['lat'][k48]:.2f},{fol['lon'][k48]:.2f} vs {want[0]:.2f},{want[1]:.2f}")
check("...which is NOT where steering + beta goes",
      math.hypot(base['lat'][k48] - want[0], base['lon'][k48] - want[1]) > 1.0)
check("the whole track rode the vortex", fol['follow_h'] >= 119.0, f"{fol['follow_h']:.0f} h")
check("switch off -> follow_h is 0 and the track is the steering one",
      base['follow_h'] == 0.0)

print("-- the frozen intensity pipeline --")
check("'steer': intensity is the legacy trace, bit for bit",
      fol['vmax'] == base['vmax'] and fol['vmax_raw'] == base['vmax_raw'] and fol['mslp'] == base['mslp'])
cold = make_env()
cold.cycle = env.cycle
cold.sst_c = np.where(np.arange(len(LAT))[:, None] * 0.5 > 17.0, 23.0, 28.5) * np.ones((len(LAT), len(LON)))
b2 = _run(cold, INIT, VORTEX_FOLLOW=False)
f2s = _run(cold, INIT, VORTEX_FOLLOW=True)
f2f = _run(cold, INIT, VORTEX_FOLLOW=True, VORTEX_FOLLOW_INTENSITY='follow')
check("'steer' ignores the cold water only the NEW track reaches", f2s['vmax_raw'] == b2['vmax_raw'])
check("'follow' feels it", f2f['vmax_raw'][-1] < f2s['vmax_raw'][-1],
      f"{f2f['vmax_raw'][-1]} vs {f2s['vmax_raw'][-1]} kt at f120")
check("both report the same track", f2s['lat'] == f2f['lat'] and f2s['lon'] == f2f['lon'])

print("-- land decay follows the REPORTED track --")
shore = make_env()
shore.cycle = env.cycle
land = np.zeros((len(LAT), len(LON)), bool)
land[LAT > 17.5, :] = True                                  # a coast only the NW track reaches
shore.land = land
bs = _run(shore, INIT, VORTEX_FOLLOW=False)
fs = _run(shore, INIT, VORTEX_FOLLOW=True)
check("the steering track stays at sea and keeps its wind", bs['vmax_raw'][-1] > 40)
check("the followed track goes ashore and decays", fs['vmax_raw'][-1] < bs['vmax_raw'][-1] - 10,
      f"{fs['vmax_raw'][-1]} vs {bs['vmax_raw'][-1]} kt at f120")

print("-- the clock: a 6-h-old cycle is read 6 h ahead --")
stale = dict(INIT, dtg='2026080106')                        # init 6 h after the env's cycle
fl = _run(env, stale, VORTEX_FOLLOW=True)
k12 = fl['fhr'].index(12)
check("first 12 h use the vortex's motion from +6 to +18 h (same here: steady mover)",
      abs(fl['lat'][k12] - (INIT['lat'] + VTX_STEP[0])) < 0.15)
check("the last 6 h have no host frame and fall back to steering", 113.0 <= fl['follow_h'] <= 115.0,
      f"{fl['follow_h']:.0f} h followed")
check("a garbage / missing cycle means lag 0, not a crash",
      fbyt._cycle_lag_h(calm, INIT) == 0.0 and fbyt._cycle_lag_h(env, {'dtg': 'junk'}) == 0.0)

print("-- losing the vortex: fall back without a jump --")
lost = make_env(last_vortex_frame=4)                        # nothing after f048
lost.cycle = env.cycle
fo = _run(lost, INIT, VORTEX_FOLLOW=True)
check("followed exactly while it existed", 47.0 <= fo['follow_h'] <= 49.0, f"{fo['follow_h']:.0f} h")
steps = [math.hypot(fo['lat'][i + 1] - fo['lat'][i], (fo['lon'][i + 1] - fo['lon'][i]) * 0.95) * 60 / 6
         for i in range(len(fo['fhr']) - 1)]
check("no hop at the hand-over", max(steps) < 20.0, f"max 6-h speed {max(steps):.1f} kt")
i60 = fo['fhr'].index(60)
check("after the hand-over it moves with the easterlies again",
      (fo['lon'][-1] - fo['lon'][i60]) < -3.0 and abs(fo['lat'][-1] - fo['lat'][i60]) < 3.0)

print("-- a follower that changes vortices is cut off, not believed --")
jumpy = make_env(jump_at=5)
tab_ok = fbyt._follow_table(env, *VTX0)
saved_trk = fbyt.VORTEX_TRACK_DEG
fbyt.VORTEX_TRACK_DEG = 30.0                                # let the follower make the mistake
try:
    tab = fbyt._follow_table(jumpy, *VTX0)
finally:
    fbyt.VORTEX_TRACK_DEG = saved_trk
check("clean track keeps all 11 frames", tab_ok is not None and len(tab_ok[0]) == 11)
check("the 14-deg hop ends the table at the frame before it", tab is not None and len(tab[0]) == 5,
      f"{None if tab is None else len(tab[0])} frames kept")
check("fewer than two frames -> None", fbyt._follow_table(calm, *VTX0) is None)

print("-- who follows: the GFS-driven aids do, FBYT-e and the ensemble do not --")
# Evan's call, 2026-09-18: the follower is validated on GFS fields only, so FBYT / FBYT-dry
# ride the host vortex by default and the ECMWF- and GEFS-driven aids opt out explicitly.
check("the module default is ON", fbyt.VORTEX_FOLLOW is True)
dflt = run_model(env, INIT, verbose=False)
check("run_model with no argument follows", dflt['follow_h'] >= 119.0 and dflt['lat'] == fol['lat'])
optout = run_model(env, INIT, verbose=False, follow=False)
check("follow=False is the steering track, whatever the module says",
      optout['follow_h'] == 0.0 and optout['lat'] == base['lat'] and optout['lon'] == base['lon'])
saved_sw = fbyt.VORTEX_FOLLOW
fbyt.VORTEX_FOLLOW = False
try:
    optin = run_model(env, INIT, verbose=False, follow=True)
finally:
    fbyt.VORTEX_FOLLOW = saved_sw
check("follow=True follows, whatever the module says", optin['lat'] == fol['lat'])

import fbyt_e
_saved_loader = fbyt_e._load_env
fbyt_e._load_env = lambda la, lo, t0, budget: env          # no network: hand it the vortex env
try:
    txt = fbyt_e.fetch_fbyt_e_atcf('EP992026', dict(INIT))
finally:
    fbyt_e._load_env = _saved_loader
row48 = [r for r in txt.splitlines() if r.split(',')[5].strip() == '48'][0].split(',')
lat48 = float(row48[6].strip()[:-1]) / 10.0
check("FBYT-e end to end: its f048 is the STEERING position, not the vortex's",
      abs(lat48 - base['lat'][k48]) < 0.06 and abs(lat48 - fol['lat'][k48]) > 0.5,
      f"{lat48:.1f}N vs steer {base['lat'][k48]:.1f} / follow {fol['lat'][k48]:.1f}")

import ast
import os
_src = open(_fb_sources.source('fbyt_ensemble')).read()
_calls = [n for n in ast.walk(ast.parse(_src))
          if isinstance(n, ast.Call) and getattr(n.func, 'id', '') == 'run_model']
check("every ensemble run_model call passes follow=False",
      bool(_calls) and all(any(k.arg == 'follow' and isinstance(k.value, ast.Constant) and k.value.value is False
                               for k in c.keywords) for c in _calls), f"{len(_calls)} call(s)")

print("-- the off switches are byte-identical --")
off = _run(env, INIT, VORTEX_REMOVAL=False, VORTEX_FOLLOW=False)
check("both off == the model without them", off['lat'] == base['lat'] and off['vmax'] == base['vmax'])
rem = _run(env, INIT, VORTEX_REMOVAL=True, VORTEX_FOLLOW=False)
check("VORTEX_REMOVAL changes the track only", rem['lat'] != base['lat'] or rem['lon'] != base['lon'])

print(f"\n{'ALL PASS' if FAIL == 0 else f'{FAIL} FAILURE(S)'}")
raise SystemExit(1 if FAIL else 0)
