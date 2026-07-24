#!/usr/bin/env python3
"""fbyt_replay.py -- hindcast / A-B experiment driver for the FBYT physics.

WHY THIS EXISTS
    fbyt_verify.py told us WHAT is wrong with FBYT on AL02 Bertha (right-of-track,
    slow, genesis balloon, TC-phase weak bias). Tuning the physics blind would just
    move the bias around. This driver RE-RUNS the model for the exact banked init
    cycles against the exact archived GFS runs (NOMADS keeps ~10 days), so a physics
    change is scored against truth on the same atmospheres the live runs saw --
    a controlled A-B experiment, not a vibe check.

HOW IT WORKS
    fetch  -- for every banked FBYT init cycle of a storm, build fbyt.Environment
              from the ARCHIVED GFS cycle (== init DTG) and cache it as an .npz under
              verify/envcache/<SID>/. One-time network cost; experiments are then free.
              The HAFS-moisture sharpening hook is DISABLED for replay so cached
              environments are reproducible pure-GFS (it only affects FBY2-style
              moisture anyway, and its archive rots in days).
    run    -- integrate every VARIANT (dict of fbyt module-constant overrides) from
              the cached environments and write all tracks as ATCF rows (one tech id
              per variant, FBXC = control) to verify/fbyt/<SID>/replay.dat, which
              fbyt_verify.py report picks up automatically:

                  ./.venv-1/bin/python3 fbyt_verify.py report AL022026 \
                        --techs FBYT,FBXC,XB26,OFCL,CLP5,SHF5

              FBXC vs banked FBYT sanity-checks the harness (same code, same cycles;
              differences = init-fix/HAFS-RH parity, expected small). Variant vs FBXC
              is the clean apples-to-apples physics comparison.

    Init fixes come from the banked FBYT tau-0 rows (fbyt.dat + the render-time
    fb_adeck_archive snapshots), NOT from today's revised b-deck -- so replays start
    from byte-identical initial conditions to the live runs.

USAGE
    ./.venv-1/bin/python3 fbyt_replay.py fetch AL022026            # cache archived envs
    ./.venv-1/bin/python3 fbyt_replay.py run   AL022026            # all variants
    ./.venv-1/bin/python3 fbyt_replay.py run   AL022026 --variants FBXC,XB26
    ./.venv-1/bin/python3 fbyt_replay.py list  AL022026            # banked init cycles
"""
import os
import sys
import glob
import time
import argparse
from datetime import datetime, timezone

import numpy as np

import fbyt
from fbyt import Environment, run_model, to_atcf, STEER_LEVELS, mpi_coeffs_for_basin
import fbyt_verify as fv


# ============================== experiment grid =================================
# name (== ATCF tech id, <=4 chars) -> fbyt module-constant overrides.
# Keep FBXC = {} as the control; every scoring comparison anchors on it.
VARIANTS = {
    'FBXC': {},                                             # control: current live physics
    # Pre-2026-07-24 physics (what shipped before the Bertha hindcast tuning) -- keep as
    # the regression baseline so future experiments can still A/B against the old model.
    'XOLD': {'BETA_MIN_FRAC': 1.0, 'RI_CAP_MAX_KT_D': None,
             'RI_CAP_BASE_KT_D': 12.0, 'RI_CAP_SLOPE_PER_KT': 0.75,
             'STEER_WEIGHTS': {
                 'weak': (0.36, 0.30, 0.24, 0.10, 0.00, 0.00),
                 'mid':  (0.26, 0.25, 0.24, 0.14, 0.06, 0.05),
                 'deep': (0.20, 0.21, 0.24, 0.15, 0.10, 0.10)}},
    # --- track: beta drift (verified +37..+51 nm RIGHT of track at 24-48 h) ---
    'XB26': {'BETA_DRIFT_KT': 2.6},                         # flat reduction
    'XB34': {'BETA_DRIFT_KT': 3.4},                         # milder flat reduction
    'XBVS': {'BETA_MIN_FRAC': 0.35},                        # V-scaled drift (weak TC drifts less)
    'XD30': {'BETA_DRIFT_DIR': 300.0},                      # more W-ward, less poleward
    # --- track: steering depth for weak storms (verified -22..-46 nm SLOW) ---
    'XW1': {'STEER_WEIGHTS': {
        'weak': (0.30, 0.27, 0.25, 0.13, 0.05, 0.00),       # deepen the weak-class layer
        'mid':  (0.26, 0.25, 0.24, 0.14, 0.06, 0.05),
        'deep': (0.20, 0.21, 0.24, 0.15, 0.10, 0.10)}},
    # --- track: combo of the individually-plausible pieces ---
    'XCMB': {'BETA_MIN_FRAC': 0.35, 'STEER_WEIGHTS': {
        'weak': (0.30, 0.27, 0.25, 0.13, 0.05, 0.00),
        'mid':  (0.26, 0.25, 0.24, 0.14, 0.06, 0.05),
        'deep': (0.20, 0.21, 0.24, 0.15, 0.10, 0.10)}},
    # --- intensity: genesis balloon (+22..+42 kt on DB/LO inits) ---
    'XI1': {'RI_CAP_MAX_KT_D': 60.0},                       # enable the rate cap
    # --- intensity: TC-phase weak bias (-3..-18 kt on TD/TS inits) ---
    'XI2': {'RI_CAP_MAX_KT_D': 60.0, 'KAPPA_DOWN_PER_DAY': 0.70},
    'XI3': {'RI_CAP_MAX_KT_D': 60.0, 'SHEAR_FACTOR_FLOOR': 0.25,
            'SHEAR_WEAK_MULT_A': 1.25, 'SHEAR_WEAK_MULT_B': 0.004},
    'XI4': {'RI_CAP_MAX_KT_D': 60.0, 'RI_CAP_BASE_KT_D': 8.0, 'RI_CAP_SLOPE_PER_KT': 0.9},
    # --- brackets + combined candidates ---
    'XB20': {'BETA_DRIFT_KT': 2.0},
    'XF1': {'BETA_DRIFT_KT': 2.6, 'RI_CAP_MAX_KT_D': 60.0},
    'XF2': {'BETA_MIN_FRAC': 0.35, 'RI_CAP_MAX_KT_D': 60.0},
    'XF3': {'BETA_DRIFT_KT': 2.6, 'RI_CAP_MAX_KT_D': 60.0, 'KAPPA_DOWN_PER_DAY': 0.70,
            'SHEAR_FACTOR_FLOOR': 0.25,
            'SHEAR_WEAK_MULT_A': 1.25, 'SHEAR_WEAK_MULT_B': 0.004},
    # --- winners combined: XCMB track package + XI4 intensity cap ---
    'XF4': {'BETA_MIN_FRAC': 0.35, 'RI_CAP_MAX_KT_D': 60.0,
            'RI_CAP_BASE_KT_D': 8.0, 'RI_CAP_SLOPE_PER_KT': 0.9,
            'STEER_WEIGHTS': {
                'weak': (0.30, 0.27, 0.25, 0.13, 0.05, 0.00),
                'mid':  (0.26, 0.25, 0.24, 0.14, 0.06, 0.05),
                'deep': (0.20, 0.21, 0.24, 0.15, 0.10, 0.10)}},
    'XF5': {'RI_CAP_MAX_KT_D': 60.0,                       # XW1+XI4: no beta scaling
            'RI_CAP_BASE_KT_D': 8.0, 'RI_CAP_SLOPE_PER_KT': 0.9,
            'STEER_WEIGHTS': {
                'weak': (0.30, 0.27, 0.25, 0.13, 0.05, 0.00),
                'mid':  (0.26, 0.25, 0.24, 0.14, 0.06, 0.05),
                'deep': (0.20, 0.21, 0.24, 0.15, 0.10, 0.10)}},
}


# ============================== init harvesting =================================
def harvest_inits(sid):
    """{dtg: init-dict} from the banked FBYT tau-0 rows -- the live runs' own initial
    conditions (b-deck fix as captured then, NOT today's revised best track)."""
    sid = sid.upper()
    fc = {}
    fpath = os.path.join(fv.VERIFY_DIR, 'fbyt', sid, 'fbyt.dat')
    texts = []
    if os.path.exists(fpath):
        with open(fpath, 'r', errors='ignore') as fh:
            texts.append(fh.read())
    for p in fv._archive_snapshot_files(sid):
        try:
            with open(p, 'r', errors='ignore') as fh:
                texts.append(fh.read())
        except OSError:
            continue
    for txt in texts:
        fv._merge_forecasts(fc, fv.parse_forecasts(txt, techs={'FBYT'}))
    inits = {}
    for (_tech, init), taus in fc.items():
        if 0 not in taus:
            continue
        la, lo, vv = taus[0]
        dtg = f"{init:%Y%m%d%H}"
        inits[dtg] = {'dtg': dtg, 'lat': float(la), 'lon': float(lo),
                      'vmax': float(vv) if np.isfinite(vv) and vv > 0 else 25.0}
    return dict(sorted(inits.items()))


# ============================== env cache =======================================
def _env_path(sid, dtg, cache_dir=None):
    base = cache_dir or os.path.join(fv.VERIFY_DIR, 'envcache', sid.upper())
    return os.path.join(base, f'gfs_{dtg}.npz')


def save_env(env, path):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    kw = {'t': env.t, 'lat': env.lat, 'lon': env.lon,
          'sst': env.sst_c.astype(np.float32), 'land': env.land}
    for l in STEER_LEVELS:
        kw[f'u{l}'] = env.u[l].astype(np.float32)
        kw[f'v{l}'] = env.v[l].astype(np.float32)
    kw['rh600'] = env.rh600.astype(np.float32)
    for extra in ('rh700', 'rh500', 'rh300'):
        fld = getattr(env, extra, None)
        if fld is not None:
            kw[extra] = np.asarray(fld).astype(np.float32)
    tmp = path + '.tmp.npz'
    np.savez_compressed(tmp, **kw)
    os.replace(tmp, path)


def load_env(path):
    z = np.load(path)
    u = {l: z[f'u{l}'].astype(float) for l in STEER_LEVELS}
    v = {l: z[f'v{l}'].astype(float) for l in STEER_LEVELS}
    env = Environment(z['t'].astype(float), z['lat'].astype(float), z['lon'].astype(float),
                      u, v, z['rh600'].astype(float), z['sst'].astype(float),
                      z['land'].astype(bool))
    for extra in ('rh700', 'rh500', 'rh300'):
        if extra in z.files:
            setattr(env, extra, z[extra].astype(float))
    return env


# ============================== commands ========================================
def cmd_list(args):
    inits = harvest_inits(args.storm)
    print(f"[replay] {args.storm.upper()}: {len(inits)} banked FBYT init cycles")
    for dtg, ii in inits.items():
        cached = "cached" if os.path.exists(_env_path(args.storm, dtg, args.cache_dir)) else "-"
        print(f"  {dtg}  {ii['lat']:6.1f} {ii['lon']:7.1f}  {ii['vmax']:3.0f}kt   [{cached}]")
    return 0


def cmd_fetch(args):
    sid = args.storm.upper()
    inits = harvest_inits(sid)
    if not inits:
        print(f"[replay] no banked FBYT cycles for {sid}; nothing to fetch.")
        return 1
    # Reproducible pure-GFS environments: no HAFS moisture sharpening in replay.
    Environment.USE_HAFS_MOISTURE = False
    n_ok = n_skip = n_fail = 0
    for dtg, init in inits.items():
        path = _env_path(sid, dtg, args.cache_dir)
        if os.path.exists(path):
            n_skip += 1
            continue
        print(f"[replay] {sid} {dtg}: fetching archived GFS cycle...")
        try:
            env = Environment.from_gfs(init['lat'], init['lon'], storm_id=None, cycle=dtg)
        except Exception as e:
            print(f"[replay] {dtg}: loader raised {type(e).__name__}: {e}")
            env = None
        if env is None:
            n_fail += 1
            print(f"[replay] {dtg}: FAILED (cycle likely aged off NOMADS or throttle).")
        else:
            save_env(env, path)
            n_ok += 1
            print(f"[replay] {dtg}: cached -> {path}")
        time.sleep(args.pause)
    print(f"[replay] fetch done: {n_ok} new, {n_skip} already cached, {n_fail} failed.")
    return 0 if (n_ok + n_skip) else 1


def cmd_run(args):
    sid = args.storm.upper()
    names = [v.strip() for v in args.variants.split(',')] if args.variants else list(VARIANTS)
    unknown = [n for n in names if n not in VARIANTS]
    if unknown:
        print(f"[replay] unknown variant(s): {', '.join(unknown)}; "
              f"known: {', '.join(VARIANTS)}")
        return 2
    inits = harvest_inits(sid)
    mpi = mpi_coeffs_for_basin(sid)
    lines, n_env = [], 0
    t0 = time.monotonic()
    for dtg, init in inits.items():
        path = _env_path(sid, dtg, args.cache_dir)
        if not os.path.exists(path):
            print(f"[replay] {dtg}: no cached env (run `fetch` first); skipping cycle.")
            continue
        env = load_env(path)
        n_env += 1
        for tech in names:
            overrides = VARIANTS[tech]
            saved = {k: getattr(fbyt, k) for k in overrides}
            try:
                for k, v in overrides.items():
                    setattr(fbyt, k, v)
                rec = run_model(env, init, verbose=False, mpi_coeffs=mpi)
            finally:
                for k, v in saved.items():
                    setattr(fbyt, k, v)
            lines.append(to_atcf(sid, dtg, rec, tech=tech))
        print(f"[replay] {dtg}: {len(names)} variant(s) integrated.")
    if not lines:
        print("[replay] nothing integrated (no cached environments?).")
        return 1
    out = os.path.join(fv.VERIFY_DIR, 'fbyt', sid, 'replay.dat')
    fv._atomic_write(out, "\n".join(lines))
    print(f"[replay] wrote {sum(len(l.splitlines()) for l in lines)} ATCF rows "
          f"({n_env} cycles x {len(names)} variants) -> {out} "
          f"[{time.monotonic() - t0:.0f}s]")
    print(f"[replay] score with:  ./.venv-1/bin/python3 fbyt_verify.py report {sid} "
          f"--techs FBYT,{','.join(names)},OFCL,CLP5,SHF5")
    return 0


def cmd_score(args):
    """One compact row per variant vs the FBXC control, on the common verified sample.
    All replay variants share identical (init, tau) coverage by construction, so the
    means are directly comparable; the banked FBYT row (if present) sanity-checks the
    harness. Signs: xt+ = right of track, ib+ = too strong."""
    sid = args.storm.upper()
    names = ([v.strip() for v in args.variants.split(',')] if args.variants
             else list(VARIANTS))
    techs = set(names) | {'FBXC', 'FBYT'}
    recs = fv._score_storm(sid, techs, tc_only=False)
    by = {}
    for r in recs:
        by.setdefault(r.tech, {})[(r.init, r.tau)] = r
    ctrl = by.get('FBXC')
    if not ctrl:
        print("[replay] no scored FBXC control rows — run `run` first (and check the b-deck).")
        return 1

    def _m(vals):
        vals = [v for v in vals if np.isfinite(v)]
        return float(np.mean(vals)) if vals else np.nan

    def _fmt(v, signed=False):
        return (format(v, '+.1f' if signed else '.1f') if np.isfinite(v) else '-')

    hdr = (f"  {'tech':<6}{'n':>4}{'trk24':>8}{'trk48':>8}{'trk72':>8}{'d48%':>7}"
           f"{'xt48':>8}{'at48':>8}{'int24':>7}{'int48':>7}{'ibTC':>7}{'ibGEN':>7}")
    print(f"\n[replay] {sid} variants vs FBXC "
          f"(trk nm / int kt; ibTC = tc-init bias 24-48h, ibGEN = genesis bias 12-36h):")
    print(hdr)
    print("  " + "-" * (len(hdr) - 2))
    c48 = _m([r.terr for (i, t), r in ctrl.items() if t == 48])
    for tech in (['FBYT'] if 'FBYT' in by else []) + [n for n in names if n in by]:
        m = by[tech]
        common = [k for k in m if k in ctrl] if tech != 'FBXC' else list(m)
        row = {t: [m[k] for k in common if k[1] == t] for t in (12, 24, 36, 48, 72)}
        t48 = _m([r.terr for r in row[48]])
        d48 = ((t48 - c48) / c48 * 100.0) if np.isfinite(t48) and np.isfinite(c48) and c48 > 0 else np.nan
        ib_tc = _m([r.ibias for t in (24, 36, 48) for r in row[t] if r.phase in fv.TC_STATES])
        ib_gen = _m([r.ibias for t in (12, 24, 36) for r in row[t] if r.phase not in fv.TC_STATES])
        print(f"  {tech:<6}{len(row[48]):>4}"
              f"{_fmt(_m([r.terr for r in row[24]])):>8}{_fmt(t48):>8}"
              f"{_fmt(_m([r.terr for r in row[72]])):>8}"
              f"{_fmt(d48, True):>7}"
              f"{_fmt(_m([r.xte for r in row[48]]), True):>8}"
              f"{_fmt(_m([r.ate for r in row[48]]), True):>8}"
              f"{_fmt(_m([r.ierr for r in row[24]])):>7}{_fmt(_m([r.ierr for r in row[48]])):>7}"
              f"{_fmt(ib_tc, True):>7}{_fmt(ib_gen, True):>7}")
    return 0


def main():
    ap = argparse.ArgumentParser(description="FBYT hindcast / A-B experiment driver.")
    sub = ap.add_subparsers(dest='cmd')
    for name, fn in (('list', cmd_list), ('fetch', cmd_fetch), ('run', cmd_run),
                     ('score', cmd_score)):
        p = sub.add_parser(name)
        p.add_argument('storm', help="storm id, e.g. AL022026")
        p.add_argument('--cache-dir', help="env cache dir (default verify/envcache/<SID>)")
        if name == 'fetch':
            p.add_argument('--pause', type=float, default=3.0,
                           help="seconds between cycle fetches (NOMADS-polite)")
        if name in ('run', 'score'):
            p.add_argument('--variants', help=f"comma list (default all: {','.join(VARIANTS)})")
        p.set_defaults(func=fn)
    args = ap.parse_args()
    if not getattr(args, 'func', None):
        ap.print_help()
        return 2
    return args.func(args)


if __name__ == '__main__':
    sys.exit(main())
