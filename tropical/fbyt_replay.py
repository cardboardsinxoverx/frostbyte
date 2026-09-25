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

              Variant vs FBXC is the clean apples-to-apples physics comparison.

    FBXC vs banked FBYT IS NOT A HARNESS CHECK -- corrected 2026-07-31. The banked rows
    were produced by whatever fbyt.py was installed on the day the forecast ran, so for
    any storm predating a physics change the two differ by the CHANGE, not by harness
    error. AL02 made this concrete: its control read +10.0 kt bias at f048 against a
    banked -10.2, a 20-kt sign flip that looked like a broken harness. It was not. AL02
    ran 2026-07-18..07-24, entirely before the 07-22 shear-cliff fix, the 07-24 weak-class
    steering/beta round, the 07-26 class-conditional annulus and the 07-27 vortex guard.
    Replaying it under XPRE (the pre-07-22 model) reproduces the live record closely --
    bias -13.5 vs -10.2 at f048, track 146.0 vs 147.3 nm -- while today's physics does not.
    So FBXC was correct all along and the banked rows are simply a different model.
    PHYSICS_EPOCH below makes cmd_run say so out loud instead of leaving it to be
    rediscovered. Compare variants to FBXC; compare FBXC to banked FBYT only for storms
    that ran entirely after the last physics change.

    Init fixes come from the banked FBYT tau-0 rows (fbyt.dat + the render-time
    fb_adeck_archive snapshots), NOT from today's revised b-deck -- so replays start
    from byte-identical initial conditions to the live runs.

USAGE
    ./.venv-1/bin/python3 fbyt_replay.py fetch AL022026            # cache archived envs
    ./.venv-1/bin/python3 fbyt_replay.py run   AL022026            # all variants
    ./.venv-1/bin/python3 fbyt_replay.py run   AL022026 --variants FBXC,XB26
    ./.venv-1/bin/python3 fbyt_replay.py list  AL022026            # banked init cycles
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
import os
import re
import sys
import glob
import time
import argparse
from datetime import datetime, timezone, timedelta

import numpy as np

import fbyt
from fbyt import Environment, run_model, to_atcf, STEER_LEVELS, mpi_coeffs_for_basin
import fbyt_verify as fv


# Date of the newest change to fbyt.py's forecast physics, UTC. Banked FBYT rows from
# inits BEFORE this were produced by a different model, so FBXC cannot reproduce them and
# a disagreement is expected, not a bug. Bump this whenever run_model or any constant it
# reads changes behavior (a no-op refactor does not count). Kept as a literal rather than
# read from git so it still holds in an installed tree with no repo.
PHYSICS_EPOCH = '2026091818'      # fbyt.VORTEX_FOLLOW on (track). The 12Z cycle the same
                                  # day brought INTENSITY_CAL and BETA_DRIFT_KT 4.3 -> 3.0.


# ============================== experiment grid =================================
# name (== ATCF tech id, <=4 chars) -> fbyt module-constant overrides.
# Keep FBXC = {} as the control; every scoring comparison anchors on it.
VARIANTS = {
    'FBXC': {},                                             # control: current live physics
    # The integrator with the 2026-09-18 verified calibration switched off: what FBYT
    # emitted from 2026-07-27 until that date. Same track as FBXC by construction.
    'XRAW': {'INTENSITY_CAL': False},
    # The calibration as first fitted, before the weak-system factor (12Z of 2026-09-18 only).
    'XWK1': {'INTENSITY_CAL_WEAK': None},
    # The track as it shipped from 2026-07-27 to 2026-09-18: the classic full beta drift.
    'XB43': {'BETA_DRIFT_KT': 4.3, 'VORTEX_FOLLOW': False},
    # --- the 2026-09-18 vortex round (FBXC now FOLLOWS; see the notes in fbyt.py) ---
    'XVRM': {'VORTEX_REMOVAL': True, 'VORTEX_FOLLOW': False},   # steer on de-vortexed winds
    'XVNF': {'VORTEX_FOLLOW': False},                       # pure steering: FBYT before 2026-09-18 18Z
    'XVFF': {'VORTEX_FOLLOW_INTENSITY': 'follow'},          # follow, with the ODE on the new track too
    # Pre-2026-07-24 physics (what shipped before the Bertha hindcast tuning) -- keep as
    # the regression baseline so future experiments can still A/B against the old model.
    'XOLD': {'BETA_MIN_FRAC': 1.0, 'RI_CAP_MAX_KT_D': None,
             'BETA_DRIFT_KT': 4.3, 'INTENSITY_CAL': False,   # both changed 2026-09-18
             'VORTEX_FOLLOW': False,                          # ...as did this
             'ANNULUS_NM_BY_CLASS': None,   # pre-2026-07-26 fixed annulus
             'RI_CAP_BASE_KT_D': 12.0, 'RI_CAP_SLOPE_PER_KT': 0.75,
             'STEER_WEIGHTS': {
                 'weak': (0.36, 0.30, 0.24, 0.10, 0.00, 0.00),
                 'mid':  (0.26, 0.25, 0.24, 0.14, 0.06, 0.05),
                 'deep': (0.20, 0.21, 0.24, 0.15, 0.10, 0.10)}},
    # XPRE: the model as it stood BEFORE 2026-07-22, i.e. what the AL02/AL91 live runs
    # actually executed. XOLD only backs out the 07-24 round; XPRE additionally restores the
    # pre-07-22 shear cliff (knee 4 / scale 20 / floor 0.12 with the old 1.7-0.007V weak
    # multiplier) and pins the 07-27 vortex guard off. Used to test whether the AL02 control
    # gap is a PHYSICS-VINTAGE artifact rather than an environment one.
    'XPRE': {'BETA_MIN_FRAC': 1.0, 'RI_CAP_MAX_KT_D': None,
             'BETA_DRIFT_KT': 4.3, 'INTENSITY_CAL': False,   # both changed 2026-09-18
             'VORTEX_FOLLOW': False,                          # ...as did this
             'ANNULUS_NM_BY_CLASS': None, 'VORTEX_GUARD': False,
             'RI_CAP_BASE_KT_D': 12.0, 'RI_CAP_SLOPE_PER_KT': 0.75,
             'SHEAR_KNEE_KT': 4.0, 'SHEAR_SCALE_KT': 20.0, 'SHEAR_FACTOR_FLOOR': 0.12,
             'SHEAR_WEAK_MULT_A': 1.7, 'SHEAR_WEAK_MULT_B': 0.007,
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

    # --- round 7: regime-dependent steering depth ----------------------------------
    # Every round so far tuned a GLOBAL constant and every one was rejected for the same
    # reason: the cross-track bias sign flips per storm, so no constant can fix it. The
    # 9-storm verification bank (2026-07-31) sharpens that -- the error is nearly PURE
    # systematic bias (EP06 f120: -218 nm along / +332 cross out of 415 total), i.e. a
    # steering depth that is wrong for the REGIME, not a random walk.
    # The predictor is the upper column's share of the annulus flow,
    #     r = |V(250,200)| / (|V(850,700)| + |V(250,200)|),
    # measured over the cached environments as: EP06 0.40, WP11 0.50, AL02 0.84 (pooled
    # p10-p90 0.29-0.88). That ORDERS the storms by their bias sign -- the two right-biased
    # storms sit low, the left-biased one sits high -- which is exactly the per-storm
    # discriminator every previous round lacked. REF = 0.50 sits on the pooled median.
    # Sign convention: GAIN > 0 = deeper when the upper flow dominates.
    'ZRA': {'STEER_REGIME': True, 'STEER_REGIME_GAIN':  0.8},   # deeper when upper flow leads
    'ZRB': {'STEER_REGIME': True, 'STEER_REGIME_GAIN':  1.5},   # ...twice as hard
    'ZRC': {'STEER_REGIME': True, 'STEER_REGIME_GAIN': -0.8},   # shallower when upper flow leads
    'ZRD': {'STEER_REGIME': True, 'STEER_REGIME_GAIN': -1.5},   # ...twice as hard
    'ZRE': {'STEER_REGIME': True, 'STEER_REGIME_GAIN': -0.4},   # gentle, for curvature near 0
    'ZRG': {'STEER_REGIME': True, 'STEER_REGIME_GAIN': -2.5},   # past ZRD: does the trend hold?
    'ZRH': {'STEER_REGIME': True, 'STEER_REGIME_GAIN': -1.5,    # ZRD with a wider clamp
            'STEER_REGIME_MAX': 0.75},
    # Asymmetric: shallowing half only. Storms with r < ref (EP06) fall back to the class
    # default exactly, so ZRI should reproduce FBXC there and keep ZRD's gains elsewhere.
    'ZRI': {'STEER_REGIME': True, 'STEER_REGIME_GAIN': -1.5,
            'STEER_REGIME_SHALLOW_ONLY': True},
    'ZRJ': {'STEER_REGIME': True, 'STEER_REGIME_GAIN': -2.5,
            'STEER_REGIME_SHALLOW_ONLY': True},
    'ZRK': {'STEER_REGIME': True, 'STEER_REGIME_GAIN': -2.5,    # ...and let it reach deeper
            'STEER_REGIME_MAX': 0.75, 'STEER_REGIME_SHALLOW_ONLY': True},

    # --- round 8: the intensity weak bias -------------------------------------------
    # The bank says intensity, not track, is where FBYT has no skill (14.4 kt vs SHF5's
    # 13.8 over 323 forecasts). Decomposing the target budget v_tgt = MPI(sst-cool) *
    # min(rhf,1) * shrF against best track (scratch intdiag) localizes it precisely:
    #
    #   storm  tau48   obs   v_tgt   MPI    rhf    shrF    shear   verdict
    #   EP06     51.2  68.9   36.9   66.0  1.029  0.498   27.0 kt  ceiling 32 kt BELOW obs
    #   WP11     39.0  76.0   61.6  120.7  1.040  0.511   21.7 kt  ceiling collapses mid-run
    #   EP07     89.3 102.0   84.2   93.1  1.040  0.877   13.4 kt  ok early, MPI-limited late
    #   AL02     50.8  40.7   77.5  144.1  1.028  0.530   20.9 kt  ceiling 37 kt ABOVE obs
    #
    # Two facts fall out. (1) The approach rate is NOT the problem -- V tracks v_tgt fine;
    # the CEILING is wrong, so kappa/spinup/RI-cap tuning cannot fix this. (2) rhf is pinned
    # at 1.02-1.04 (clipped) and cool is 0.03-0.28 kt on every storm -- both are effectively
    # dead terms. shrF is the whole dynamic range, swinging 0.20-0.93, and it collapses
    # exactly where the weak bias appears (EP06/WP11 at 21-27 kt shear, where real storms
    # held hurricane intensity).
    # CAUTION, and the reason this is a sweep and not a patch: AL02 over-intensifies with
    # MPI 144 vs obs 41, and shrF=0.53 is the ONLY thing holding it down. The brake is doing
    # double duty as an organization limiter, so loosening it globally should blow AL02 up.
    # XS4/XS5 target the mature-core relief specifically (SHEAR_MULT_MIN) to separate the two
    # jobs; if only the global looseners win, this is another bias-cancelling dead end.
    'XS1': {'SHEAR_SCALE_KT': 34.0},                       # gentler mid-range brake
    'XS2': {'SHEAR_EXP': 1.2},                             # less concave at high shear
    'XS3': {'SHEAR_FACTOR_FLOOR': 0.35},                   # don't floor the ceiling so hard
    'XS4': {'SHEAR_MULT_MIN': 0.65},                       # mature cores shrug off more shear
    'XS5': {'SHEAR_MULT_MIN': 0.65, 'SHEAR_WEAK_MULT_B': 0.009},   # ...reached sooner with V
    'XS6': {'SHEAR_SCALE_KT': 34.0, 'SHEAR_MULT_MIN': 0.65},
    'XS7': {'SHEAR_SCALE_KT': 34.0, 'SHEAR_EXP': 1.2, 'SHEAR_FACTOR_FLOOR': 0.35},
    # XS5 confirmed the mechanism (EP06 -35% at f048) and its cost (AL02 +65%): it relaxed
    # the brake at V=40 too (mult 1.15 -> 0.99), and the brake is the only organization
    # limiter AL02 has. XS8 pivots the multiplier about V=40 instead of lowering it --
    # A - B*V solved so V=40 keeps today's 1.15 exactly, while the slope triples so relief
    # arrives between 50 and 70 kt where EP06/WP11 actually live. Weak systems get slightly
    # MORE braking (V=25: 1.33 vs 1.23), which is the direction AL02 wants.
    'XS8': {'SHEAR_WEAK_MULT_A': 1.63, 'SHEAR_WEAK_MULT_B': 0.012, 'SHEAR_MULT_MIN': 0.65},
    'XS9': {'SHEAR_WEAK_MULT_A': 1.63, 'SHEAR_WEAK_MULT_B': 0.012, 'SHEAR_MULT_MIN': 0.65,
            'SHEAR_FACTOR_FLOOR': 0.35},                   # ...stacked with the XS3 floor
    # Round 9 -- observed-trend gates (2026-08-03). fbyt_verify's by-phase block showed
    # the intensity error is a LAG, not a level: -17/-28 kt while storms are observed
    # intensifying, +5..+18 on WP12's decay. XS9's relief was aimed at the right storms
    # in the wrong phase (WP12: barely helped RI, wrecked decay). XDV1 keeps XS9's
    # relief but gates it on the storm being OBSERVED intensifying at init, fading over
    # TREND_EFOLD_H; XDV2 instead boosts the relaxation rate (and RI cap) whenever the
    # model's tendency agrees with the observed trend -- symmetric, so it also speeds
    # decay; XDV3 stacks both. Trend comes from init['v_trend24'] (harvest_inits).
    'XDV1': {'TREND_BRAKE_W': 1.0},
    'XDV2': {'TREND_KAPPA_UP': 1.0, 'TREND_KAPPA_DOWN': 1.0},
    'XDV3': {'TREND_BRAKE_W': 1.0, 'TREND_KAPPA_UP': 1.0, 'TREND_KAPPA_DOWN': 1.0},
    # First 5-storm pass (2026-08-03): XDV1 neutralizes XS9's harm (AL02 22.1->19.6,
    # WP12 18.5->15.3, ~= control) but loses most of EP06's win (12.0->17.0: EP06's
    # deficit is during observed-STEADY shear resistance, which an intensification
    # gate never opens on). XDV2 split cleanly: big wins where the target is right
    # and only the rate lags (EP07 13.1->9.6, WP12 14.8->12.0) and a blowup where
    # the target itself is wrong (AL02 18.8->25.9 -- boosting the rate toward a bogus
    # MPI-144 target amplifies the target error; scaling the RI cap re-opened the
    # genesis balloon). XDV4/5 tested the halves. An earlier read of this round said
    # the DOWN half carried the wins -- XDV4 refuted that: down-only is a no-op on
    # AL02/WP11, flat on WP12 (14.8->15.0), and the UP half owns both the wins
    # (WP12/WP11/EP07) and the AL02 blowup. What separates them is trend MAGNITUDE:
    # AL02's up-gate opened on a slow +5-10 kt/24h drift, the winners fired on
    # 20-45 kt/24h RI signal. XDV6 adds a deadband (no boost below 10 kt/24h, full
    # at 25) so a drifting invest can't open the gate.
    'XDV4': {'TREND_KAPPA_DOWN': 1.0},
    'XDV5': {'TREND_BRAKE_W': 1.0, 'TREND_KAPPA_DOWN': 1.0},
    # XDV6 five-storm result (same day): the AL02 blowup is gone (int48 25.9 -> 19.6,
    # +4% vs control; track +34.8% -> +3.5%), EP06 is byte-flat (its deficit is
    # steady-phase shear resistance -- no trend gate can see it), EP07 13.1 -> 11.4,
    # WP12 14.8 -> 12.3 (and int24 14.2 -> 11.3), WP11 37.0 -> 33.2 at f048 with an
    # int24 cost (13.0 -> 16.9, n=5). Pooled f048 |int err| -7.2% vs control with no
    # storm paying more than +4% -- a profile XS9 never had (its pooled win rode one
    # storm against two paying big). Best round-9 candidate. The deadband/full points
    # (10/25) were chosen against THIS bank, so it stays OFF pending an out-of-sample
    # under- AND over-forecast storm -- the same bar XS9 was held to.
    'XDV6': {'TREND_KAPPA_UP': 1.0, 'TREND_DEAD_KT24': 10.0, 'TREND_FULL_KT24': 25.0},
    # ZRF isolates the confound: ZRD's win on AL02 is mostly "storms that reached the mid
    # class get steered on the weak profile" (AL02 r=0.84 -> shift clamps to -0.5, and
    # d_base 0.5 - 0.5 = 0.0 == the weak row exactly). If a flat mid->weak demotion scores
    # the same, the regime predictor is doing no work and this is round 4 all over again.
    'ZRF': {'STEER_WEIGHTS': {
        'weak': (0.30, 0.27, 0.25, 0.13, 0.05, 0.00),
        'mid':  (0.30, 0.27, 0.25, 0.13, 0.05, 0.00),           # mid := weak, flat
        'deep': (0.20, 0.21, 0.24, 0.15, 0.10, 0.10)}},
}


# ============================== init harvesting =================================
_LOG_CYCLES = None


def _logged_env_cycles():
    """{(SID, init dtg): env cycle dtg} as the collector itself recorded them.

    collect_fbyt_verify.sh appends every run to fbyt_verify.log: a "running model (init
    ...)" line from fbyt_verify, then fbyt's own "emitted N ATCF lines (cycle ...)". That
    pair is the only first-hand record of which GFS run a banked forecast integrated.
    $FBYT_VERIFY_LOG overrides the path; a missing log just means no entries."""
    global _LOG_CYCLES
    if _LOG_CYCLES is not None:
        return _LOG_CYCLES
    import re
    out, cur = {}, None
    path = os.environ.get('FBYT_VERIFY_LOG') or os.path.join(
        _fb_sources.ROOT, 'fbyt_verify.log')
    try:
        with open(path, 'r', errors='ignore') as fh:
            for line in fh:
                m = re.search(r"\[(\w{8})\] FBYT\s+-> running model \(init (\d{10})", line)
                if m:
                    cur = (m.group(1).upper(), m.group(2))
                    continue
                m = re.search(r"FBYT: emitted \d+ ATCF lines \(cycle (\d{4})-(\d\d)-(\d\d) (\d\d)", line)
                if m and cur:
                    out[cur] = "".join(m.groups())
                    cur = None
    except OSError:
        pass
    _LOG_CYCLES = out
    return out


def _live_env_cycles(sid):
    """{init dtg: (env cycle dtg, provenance)} -- which GFS cycle the LIVE run integrated.

    THIS IS THE CONTROL'S WHOLE POINT. Environment.from_gfs(cycle=None) picks
    floor6(wall_clock - 4h), so the env cycle depends on WHEN the run fired, not on the
    init -- and run_model's default env_lag_h=0 then applies that atmosphere unshifted.

    CORRECTED 2026-09-18. The 2026-07-31 version of this function reasoned that cron rows
    were "deterministically lag 0" and pinned them to the init's own cycle. The collector's
    log says the opposite: 908 of 947 banked runs integrated the cycle SIX HOURS BEFORE
    init (EP06 29/30, EP07 36/38, WP11 12/12, WP12 48/50). The first cron fire after a new
    b-deck fix lands inside the 4 h the GFS needs to post, and the init dedup means that
    first, lagged run is the one that gets banked. So FBXC was scoring a same-cycle model
    the live aid almost never runs. It matters enormously for track: replayed on 108
    cycles, same-cycle sampling carries a +67 nm right-of-track bias at f048 that the live
    (lagged, unshifted) sampling does not (+14) -- 136 vs 95 nm mean error -- so every
    steering experiment scored against the old control was tuning against a bias the live
    model never had. See the env_lag_h note in fbyt.run_model for the mechanism.

      log    -- the cycle the collector recorded for this exact (storm, init). Ground truth.
      cron   -- banked by cron but absent from the log: assume init - 6 h, what 96% of
                logged runs did.
      render -- fb_adeck_archive snapshots, written whenever the USER ran the app: cycle
                from the snapshot mtime (floor6(mtime - 4h)), as before."""
    sid = sid.upper()
    out = {}
    logged = _logged_env_cycles()
    fpath = os.path.join(fv.VERIFY_DIR, 'fbyt', sid, 'fbyt.dat')
    if os.path.exists(fpath):
        with open(fpath, 'r', errors='ignore') as fh:
            for _tech, init in fv.parse_forecasts(fh.read(), techs={'FBYT'}):
                k = f"{init:%Y%m%d%H}"
                if (sid, k) in logged:
                    out[k] = (logged[(sid, k)], 'log')
                else:
                    out[k] = (f"{init - timedelta(hours=6):%Y%m%d%H}", 'cron')
    for p in fv._archive_snapshot_files(sid):
        try:
            mt = datetime.fromtimestamp(os.path.getmtime(p), tz=timezone.utc)
            with open(p, 'r', errors='ignore') as fh:
                fc = fv.parse_forecasts(fh.read(), techs={'FBYT'})
        except OSError:
            continue
        cyc = (mt - timedelta(hours=4)).replace(minute=0, second=0, microsecond=0)
        cyc = cyc.replace(hour=(cyc.hour // 6) * 6)
        for _tech, init in fc:
            k = f"{init:%Y%m%d%H}"
            if k not in out:
                # a render row can never have run on a cycle newer than its own init
                out[k] = (min(f"{cyc:%Y%m%d%H}", k), 'render')
    return out


def _obs_pre_init_trend(best, idt):
    """Observed 24-h intensity change ENDING at init (kt/24h) from the b-deck.
    The operational analog is CARQ's t-24 row, so a live caller could supply the
    same number at run time. One-sided 12/6-h fallback (scaled to /24h); None when
    the deck has no usable pair (first-fix genesis inits). NOTE the mixed
    provenance: tau-0 vmax comes from the working best track AS CAPTURED, this
    trend from today's REVISED deck -- close enough for the gate experiment, but
    a live implementation should derive both from CARQ for consistency."""
    def _v(dt):
        fx = best.get(dt)
        v = fx[2] if fx is not None else np.nan
        return float(v) if np.isfinite(v) and v > 0 else None

    v0 = _v(idt)
    if v0 is None:
        return None
    for back, mult in ((24, 1.0), (12, 2.0), (6, 4.0)):
        vb = _v(idt - timedelta(hours=back))
        if vb is not None:
            return (v0 - vb) * mult
    return None


def harvest_inits(sid):
    """{dtg: init-dict} from the banked FBYT tau-0 rows -- the live runs' own initial
    conditions (b-deck fix as captured then, NOT today's revised best track).

    Each init also carries 'env_dtg' (the GFS cycle the live run actually integrated, see
    _live_env_cycles) and 'env_src', plus 'v_trend24' (observed pre-init 24-h intensity
    change, for the round-9 trend-gated variants; inert for every other variant)."""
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
    envmap = _live_env_cycles(sid)
    bpath = os.path.join(fv.VERIFY_DIR, 'bdeck', sid, f"b{sid.lower()}.latest.dat")
    best = {}
    if os.path.exists(bpath):
        with open(bpath, 'r', errors='ignore') as fh:
            best = fv.parse_best(fh.read())
    inits = {}
    for (_tech, init), taus in fc.items():
        if 0 not in taus:
            continue
        la, lo, vv = taus[0]
        dtg = f"{init:%Y%m%d%H}"
        env_dtg, src = envmap.get(dtg, (dtg, 'assumed'))
        inits[dtg] = {'dtg': dtg, 'lat': float(la), 'lon': float(lo),
                      'vmax': float(vv) if np.isfinite(vv) and vv > 0 else 25.0,
                      'env_dtg': env_dtg, 'env_src': src,
                      'v_trend24': _obs_pre_init_trend(best, init)}
    inits = dict(sorted(inits.items()))
    # Observed motion (fbyt.MOTION_BLEND_*), from the banked inits THEMSELVES -- the fixes
    # the live runs started from -- not from today's revised best track. Inert at W0 = 0.
    dtgs = list(inits)
    for n, dtg in enumerate(dtgs):
        past = [d for d in dtgs[:n + 1]]
        times = [datetime.strptime(d, '%Y%m%d%H') for d in past]
        inits[dtg]['motion_kt'] = fbyt.motion_from_fixes(
            times, [inits[d]['lat'] for d in past], [inits[d]['lon'] for d in past])
    return inits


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
    # The cycle is in the file name (gfs_<dtg>.npz). fbyt.VORTEX_FOLLOW needs it to read the
    # host vortex at the right valid time; env_lag_h stays 0 unless a caller asks for 'auto'.
    m = re.search(r'_(\d{10})\.npz$', os.path.basename(path))
    if m:
        env.cycle = datetime.strptime(m.group(1), '%Y%m%d%H').replace(tzinfo=timezone.utc)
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
    # Fetch the cycles the LIVE runs used, not the init cycles -- for lagged render-time
    # rows those differ, and the init cycle is the one thing the control must NOT use.
    want = {}
    for dtg, init in inits.items():
        want.setdefault(init.get('env_dtg', dtg), init)
    n_lag = sum(1 for d, i in inits.items() if i.get('env_dtg', d) != d)
    if n_lag:
        print(f"[replay] {sid}: {n_lag}/{len(inits)} init(s) ran on a LAGGED environment; "
              f"fetching {len(want)} distinct cycle(s).")
    n_ok = n_skip = n_fail = 0
    for dtg, init in sorted(want.items()):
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
    stale = [d for d in inits if d < PHYSICS_EPOCH]
    if stale:
        print(f"[replay] NOTE: {len(stale)}/{len(inits)} init(s) predate PHYSICS_EPOCH "
              f"{PHYSICS_EPOCH} ({stale[0]}..{stale[-1]}). Their banked FBYT rows came from "
              f"an older model, so FBXC will NOT match them and the gap is not harness "
              f"error. Score variants against FBXC, not against FBYT.")

    lines, n_env, n_lag = [], 0, 0
    t0 = time.monotonic()
    for dtg, init in inits.items():
        # Reproduce the environment the live run integrated. Pinning the init cycle
        # (--pin-init-cycle) is the pre-2026-07-31 behavior and silently hands lagged
        # render-time rows a fresher atmosphere than they actually had -- which is what
        # broke AL02's control by +20.2 kt at f048.
        env_dtg = dtg if args.pin_init_cycle else init.get('env_dtg', dtg)
        path = _env_path(sid, env_dtg, args.cache_dir)
        if not os.path.exists(path) and env_dtg != dtg:
            alt = _env_path(sid, dtg, args.cache_dir)
            if os.path.exists(alt):
                print(f"[replay] {dtg}: live env {env_dtg} not cached "
                      f"(aged off NOMADS?) -- falling back to the init cycle; "
                      f"this cycle is NOT a faithful control.")
                path, env_dtg = alt, dtg
        if not os.path.exists(path):
            print(f"[replay] {dtg}: no cached env (run `fetch` first); skipping cycle.")
            continue
        if env_dtg != dtg:
            n_lag += 1
        env = load_env(path)
        n_env += 1
        for tech in names:
            overrides = VARIANTS[tech]
            saved = {k: getattr(fbyt, k) for k in overrides}
            try:
                for k, v in overrides.items():
                    setattr(fbyt, k, v)
                rec = run_model(env, init, verbose=False, mpi_coeffs=mpi, basin=sid[:2])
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
          f"({n_env} cycles x {len(names)} variants, {n_lag} on a lagged live env) -> {out} "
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
        if name == 'run':
            p.add_argument('--pin-init-cycle', action='store_true',
                           help="pre-2026-07-31 behavior: integrate the env cycle matching "
                                "the init instead of the one the live run actually used. "
                                "Only for reproducing old results -- it is not a control.")
        p.set_defaults(func=fn)
    args = ap.parse_args()
    if not getattr(args, 'func', None):
        ap.print_help()
        return 2
    return args.func(args)


if __name__ == '__main__':
    sys.exit(main())
