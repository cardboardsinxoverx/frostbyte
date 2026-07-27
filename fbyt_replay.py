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
             'ANNULUS_NM_BY_CLASS': None,   # pre-2026-07-26 fixed annulus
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

    # ================= WP11 2026 (Guangdong landfall) experiment block =============
    # WP11 verified RIGHT of track on 10/10 cycles: xt +110.9 nm @24 h, +188.2 @48 h.
    # Unlike AL02 Bertha this was a MATURE storm (60-85 kt = 'mid' class, beta factor
    # saturated at 1.0), so the V-scaled beta fix could not touch it. Beta at 4.3 kt
    # toward 315 projects only cos(315-30) = 0.26 onto the cross-track axis of a
    # 300-deg-moving storm -> ~27 nm @24 h, ~53 @48 h, i.e. only ~25% of the observed
    # error. The other ~75% must be the steering flow itself. ZB00 measures that split
    # directly; the rest bracket depth/annulus in BOTH directions so truth picks.
    'ZB00': {'BETA_DRIFT_KT': 0.0},                        # diagnostic: pure steering
    'ZB25': {'BETA_DRIFT_KT': 2.5},                        # weaker drift, same bearing
    'ZD28': {'BETA_DRIFT_DIR': 285.0},                     # bearing W of the track heading
    # --- steering column depth, bracketed both ways (all rows sum to 1.0) ---
    'ZSLO': {'STEER_WEIGHTS': {                            # shallower: weight to 850/700
        'weak': (0.40, 0.32, 0.22, 0.06, 0.00, 0.00),
        'mid':  (0.36, 0.30, 0.22, 0.09, 0.03, 0.00),
        'deep': (0.28, 0.26, 0.24, 0.12, 0.06, 0.04)}},
    'ZSHI': {'STEER_WEIGHTS': {                            # deeper: weight aloft
        'weak': (0.24, 0.23, 0.25, 0.16, 0.08, 0.04),
        'mid':  (0.20, 0.21, 0.24, 0.17, 0.10, 0.08),
        'deep': (0.16, 0.18, 0.23, 0.17, 0.13, 0.13)}},
    # --- steering annulus radius, bracketed both ways ---
    'ZATT': {'ANNULUS_NM': (120.0, 330.0)},                # tighter, more core-proximal
    'ZAWW': {'ANNULUS_NM': (240.0, 520.0)},                # wider, more environmental

    # --- round 2: bracket the two winners + combine -------------------------------
    # Round 1 on WP11 (12 cycles): ZD28 -37.3% and ZATT -34.5% at 48 h; ZB00 (beta OFF)
    # only -2.0% with xt UNCHANGED (+239 vs +233) -- so the drift MAGNITUDE was never the
    # problem, its BEARING was. 315 deg puts cos(315-30)=0.26 of the drift on the
    # cross-track axis but 315 is also what supplies forward speed: killing beta made the
    # track 80 nm too SLOW (at48 -79.5). Rotating toward 285 keeps the westward push
    # (sin285 = -0.97) while halving the poleward one. ZSLO (shallower) was WORSE (+4.7%),
    # so the column depth is NOT the error -- hypothesis rejected.
    'ZD30': {'BETA_DRIFT_DIR': 300.0},
    'ZD95': {'BETA_DRIFT_DIR': 295.0},
    'ZA15': {'ANNULUS_NM': (150.0, 380.0)},                # intermediate annulus
    'ZC1':  {'BETA_DRIFT_DIR': 285.0, 'ANNULUS_NM': (120.0, 330.0)},
    'ZC2':  {'BETA_DRIFT_DIR': 295.0, 'ANNULUS_NM': (150.0, 380.0)},
    'ZC3':  {'BETA_DRIFT_DIR': 300.0, 'ANNULUS_NM': (150.0, 380.0)},

    # --- round 3: cross-validated bearing scan ------------------------------------
    # Round 2 cross-validation REJECTED ZC1: it was -68% on WP11 and -36% on EP06 but
    # +197% on AL02, because the control's cross-track bias SIGN differs per storm
    # (WP11 +233, EP06 +129, AL02 -29 nm at 48 h). A single global constant cannot fix a
    # sign-flipping bias, so ZC1 was a bias-cancelling hack, not a physics fix.
    # BUT: AL02 was the IN-SAMPLE storm for the 2026-07-24 round, while WP11 and EP06 are
    # both out-of-sample and both right-biased -- evidence the true global bias is mildly
    # rightward and AL02's left bias is the in-sample artifact. Scan for the bearing that
    # minimizes POOLED error over all three storms rather than winning any single one.
    'ZD05': {'BETA_DRIFT_DIR': 305.0},
    'ZD10': {'BETA_DRIFT_DIR': 310.0},

    # --- round 4: class-conditional annulus --------------------------------------
    # Round 3 verdict: bearing rotation pools to only ~-7% because AL02 pays back what
    # WP11/EP06 gain. But ZATT's per-storm pattern lines up with FORECAST-WINDOW storm
    # strength, not basin: it helped the storms that were strong while integrating
    # (WP11 spins up to 60-85 kt by tau 24, EP06 rides 70-80 kt) and hurt the one that
    # stayed weak (AL02, 20-50 kt). That is annulus contamination by the storm's own
    # resolved outer circulation -- which scales with the vortex. So condition the
    # annulus on the SAME intensity class the steering weights already use: weak keeps
    # the stock (180,420) ring (AL02 untouched), mid/deep sample tighter/differently.
    'ZAC1': {'ANNULUS_NM_BY_CLASS': {'mid': (120.0, 330.0), 'deep': (120.0, 330.0)}},
    'ZAC2': {'ANNULUS_NM_BY_CLASS': {'mid': (150.0, 380.0), 'deep': (120.0, 330.0)}},
    # ZAC1 pooled (n-wt, 27 fc): trk48 -15%, int48 -18%, trk24 flat; only cost is AL02
    # +15.7% at 48 h -- and XOLD showed AL02's control is in-sample-inflated (the 07-24
    # tuning bought -40% on AL02 but just -6% WP11 / -0% EP06 out-of-sample). Stack test:
    'ZX1': {'ANNULUS_NM_BY_CLASS': {'mid': (120.0, 330.0), 'deep': (120.0, 330.0)},
            'BETA_DRIFT_DIR': 300.0},
    'ZX2': {'ANNULUS_NM_BY_CLASS': {'mid': (120.0, 330.0), 'deep': (120.0, 330.0)},
            'BETA_DRIFT_DIR': 305.0},

    # --- round 5: does ZAC1 reduce error, or just inject a LEFT bias? ---------------
    # EP07 Genevieve (140 kt, 06z 27 Jul) exposed the failure mode live: the tight ring
    # steered SW (243 deg at tau 48) while every other aid went WNW. Traced to the ring's
    # 120-nm inner edge re-entering the GFS's OWN resolved vortex once the integrated
    # center separates from it -- at tau 48 the offset was 163 nm, so the ring's east
    # side sat on the vortex's west flank, whose cyclonic flow is southward. That is a
    # POSITIVE FEEDBACK: track error -> ring clips the vortex -> spurious left steering
    # -> more track error. It also inverts the round-4 rationale: to escape the storm's
    # own circulation the ring has to move OUT, not in. ZAOF reverts ONLY the annulus
    # (everything else stays live) so xt48 isolates bias injection from error reduction.
    'ZAOF': {'ANNULUS_NM_BY_CLASS': None},
    # The 'deep' half of ZAC1 was adopted on 50 of 10080 integration steps (0.5%) -- no
    # storm in the validation set passed 99 kt, so the >90-kt branch is untested, while
    # 'mid' carries 30.4% and the real WP11/EP06 gains. ZADP keeps mid tight and reverts
    # deep to stock: if the pooled scores hold, the gains were never the deep branch's.
    'ZADP': {'ANNULUS_NM_BY_CLASS': {'mid': (120.0, 330.0)}},

    # --- round 6: vortex-separation guard -------------------------------------------
    # The tight ring is valid only while it clears the environment's own resolved vortex;
    # past that the rotational flow aliases in and, since the geometry rotates as the
    # center orbits, the residual rotates too (FBYT-e drew a closed LOOP). fbyt.py now
    # widens the ring back toward stock as separation approaches r_in. FBXC = guard ON
    # (live). ZGOF pins it OFF so the pair isolates the guard's cost on the storms the
    # tight ring was adopted for -- if the WP11/EP06 gains survive, the guard is free.
    'ZGOF': {'VORTEX_GUARD': False},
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
