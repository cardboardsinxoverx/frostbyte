"""
fbyt.py -- FBYT, the FrostByte house tropical cyclone aid (ATCF tech id: FBYT)
================================================================================

A simple but honest dynamical-statistical TC aid in the classic operational mold,
built to be spliced into the FrostByte a-deck exactly like the HAFS / GFS-tracker /
COAMPS-TC merges. One import in tropical_wpac.py, ATCF lines out, and it becomes a
first-class citizen of the registry, spaghetti map, and intensity chart.

TRACK  -- beta-advection model (BAM lineage: Marks 1992; steering-depth idea per
          Velden & Leslie 1991; beta drift per Holland 1983 / Fiorino & Elsberry 1989).
          The storm is advected by the GFS deep-layer-mean wind, annulus-averaged
          (3-7 deg) around the center so the storm's OWN vortex doesn't steer itself,
          with the steering depth chosen by current intensity (weak storms ride the
          low-level flow; deep storms feel the whole troposphere), plus an empirical
          poleward-and-westward beta-drift vector, itself scaled by intensity (weak
          vortices drift less, and the annulus already samples part of the resolved
          gyres). Weak-class depth + beta scaling validated 2026-07-24 on the AL02
          Bertha hindcast (fbyt_replay.py): 48-h track error -40% vs the old config.

INTENSITY -- LGEM-style relaxation ODE (DeMaria 2009), relaxing V toward a target
          built from an empirical maximum potential intensity (DeMaria & Kaplan 1994
          form, locally re-fit; see FBYT_MODEL_NOTES.md) of the local sea-surface
          temperature, discounted for 850-200 hPa shear and mid-level dryness, with
          a crude ocean-cooling feedback for slow/intense storms, and Kaplan &
          DeMaria (1995) exponential decay over land. The UPWARD relaxation rate is
          organization-gated (SPINUP_*) AND hard rate-capped (RI_CAP_*: genesis pace
          for a seedling, RI pace for an organized core) so a weak invest cannot spin
          up at an organized storm's rate no matter how high the warm-SST target sits,
          and the MPI ceiling is basin-tuned (hot WPac / cooler AL-EP-CP).

DATA   -- one GFS 0.25-deg OpenDAP dataset from NOMADS supplies EVERYTHING:
          steering winds (ugrdprs/vgrdprs), shear, 600-hPa RH (rhprs), SST proxy
          (tmpsfc over ocean = the GFS SST analysis), and the land mask (landsfc).
          xarray does the server-side subsetting, so the download is a few MB.

The physics core is pure numpy and takes an injectable `Environment`, so the whole
model is testable offline with synthetic fields (see demo_fbyt.py).

Contract mirrors coamps_tc-style fetchers: `fetch_fbyt_atcf(storm_id, init)` returns
raw ATCF text or '' and NEVER raises. All tuning knobs live in the CONSTANTS block.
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
import time
import numpy as np
from datetime import datetime, timedelta, timezone

# ============================== CONSTANTS / KNOBS ==============================
TECH_ID = 'FBYT'
FCST_HOURS = 120          # integrate to tau 120 (ATCF emitted 6-hourly)
DT_H = 1.0                # integrator step (h)

# --- steering ---
STEER_LEVELS = (850, 700, 500, 300, 250, 200)           # hPa
# Velden & Leslie-inspired intensity-dependent steering depth: column weights per class.
STEER_WEIGHTS = {                                       # sums to 1.0 each
    # 'weak' DEEPENED 2026-07-24 (was 0.36/0.30/0.24/0.10/0/0): the AL02 Bertha hindcast
    # (fbyt_replay.py, 22 cycles) verified the shallow layer was missing ridge-driven
    # steering aloft -- deepening cut 48-h track error 12% alone and 40% combined with
    # the V-scaled beta drift below. Mature-storm classes unchanged.
    'weak':   (0.30, 0.27, 0.25, 0.13, 0.05, 0.00),     # vmax <  50 kt : shallow-ish layer
    'mid':    (0.26, 0.25, 0.24, 0.14, 0.06, 0.05),     # 50-90 kt      : medium layer
    'deep':   (0.20, 0.21, 0.24, 0.15, 0.10, 0.10),     # vmax >  90 kt : deep layer
}
# --- regime-dependent steering depth (round 7, 2026-07-31 -- TESTED, NOT ADOPTED) -------
# The class lookup above keys steering depth off vmax ALONE. The 9-storm verification bank
# says that is not enough: the track error is nearly pure systematic bias whose SIGN flips
# per storm (EP06 slow/right, -218/+332 nm at f120; EP07 fast/left, +45/-65 nm), which is
# the signature of a depth that is wrong for the SYNOPTIC regime rather than for the vortex.
# See _regime_depth_shift() for the predictor, which does order the storms by bias sign
# (EP06 0.34, WP11 0.45, EP07 0.44, AL02 0.78 on the ring the integration samples).
#
# VERDICT: rejected, same failure as rounds 3 and 5. Hindcast over 4 storms / 71 cycles
# (fbyt_replay ZRA..ZRK, envcache complete for EP06 30, AL02 22, WP11 12, EP07 28):
#
#   f072 track vs FBXC     EP06     AL02     WP11     EP07    pooled
#   ZRD  (gain -1.5)      +3.0%   -20.4%    -4.0%    -5.6%    -4.2%
#   ZRF  (mid := weak)    -2.9%   -20.8%    +0.8%    +5.6%    -3.9%
#
# Both land near -4% pooled, and they are ANTI-CORRELATED per storm: ZRD wins exactly where
# ZRF loses (EP07) and loses exactly where ZRF wins (EP06). Two mechanisms cannot both be
# the physics; a pooled gain that survives only because the per-storm signs cancel is bias
# cancellation, which is what round 3 rejected ZC1 for and round 5 rejected the tight ring
# for. AL02 carries most of both (it is the in-sample storm of the 2026-07-24 round).
# Supporting scans, all negative: ZRA (gain +0.8) is uniformly WORSE (+12.7% at f048), which
# does at least fix the sign; ZRG (-2.5) is no better than ZRD (-4.0% vs -4.2% at f072,
# worse at f120), so the response saturates by -1.5; ZRE (-0.4) is too weak to matter;
# ZRI/ZRJ/ZRK (asymmetric) collapse to the control on 3 of 4 storms -- see the note on
# STEER_REGIME_SHALLOW_ONLY below, which is also where the annulus trap is recorded.
# What would actually settle it: a storm whose regime CHANGES mid-forecast (recurvature),
# which none of these four do. Until then the machinery stays wired and off.
# GAIN = 0.0 (or STEER_REGIME = False) is an exact no-op -- verified byte-identical to the
# pre-2026-07-31 model over all 59 cached cycles at the time of writing.
STEER_REGIME      = False      # master switch for the regime-dependent depth
STEER_REGIME_GAIN = 0.0        # depth units per unit of (r - ref); + = deeper when upper flow dominates
STEER_REGIME_REF  = 0.50       # r at which the regime term vanishes (upper == lower speed)
STEER_REGIME_MAX  = 0.50       # clamp on |shift| -- at most one class-width either way
# Asymmetric gate: keep only the shallowing half of the response, decline to push deeper.
# TESTED AND REJECTED 2026-07-31 (fbyt_replay ZRI/ZRJ/ZRK). The hypothesis was that the
# 4-storm split ran along the shift's SIGN -- it does not. Measured on the ring the
# integration actually samples, only AL02 has r > ref at all (100%); EP06/WP11/EP07 sit
# below it, so the gate suppresses the shift entirely there and ZRI comes back BYTE-
# IDENTICAL to the control on three of four storms, leaving only the in-sample storm moved.
# That also settles which branch does the work: ZRD differs from control on EP07 while ZRI
# (positive shifts zeroed) does not, so EP07's -6.5% at f072 came from the DEEPER branch,
# not the shallower one. Symmetric ZRD stays the candidate. Kept as a knob because the
# earlier probe that suggested otherwise sampled the stock (180,420) ring rather than the
# class-conditional (120,330) one -- a trap worth leaving a marker on.
STEER_REGIME_SHALLOW_ONLY = False
ANNULUS_NM = (180.0, 420.0)    # steering annulus 3-7 deg -- outside the core, inside the env
# Per-class annulus override {cls: (r_in, r_out)} (ADOPTED 2026-07-26): a strong RESOLVED
# storm's own outer circulation contaminates the fixed ring (rotational flow aliases into
# the steering mean), and the contamination scales with the vortex -- so mid/deep sample a
# TIGHTER ring while weak keeps the stock one. Verified on the WP11 Noul hindcast
# (fbyt_replay.py ZAC1, cross-validated on EP06 + AL02, 27 common forecasts): pooled 48-h
# track error -15%, 48-h intensity -18%, 72-h intensity -40%; the only give-back was +16%
# on AL02 -- the storm the 2026-07-24 round tuned ON (XOLD showed that round bought -40%
# in-sample vs -6%/-0% out-of-sample, so AL02's control score was partly artifact).
# NOT adopted: beta-bearing rotation (ZD28/ZX1) -- huge on WP11 alone (-37%) but the
# cross-track bias SIGN flips per storm, and stacked on ZAC1 it degraded 72-h track +27%.
# Set to None for the pre-2026-07-26 fixed-annulus behavior.
#
# KNOWN RISK, 2026-07-27 -- 'deep' is retained but is NOT actually validated, and it has a
# real failure mechanism. Two findings, which are separate and must not be conflated:
#   (1) Coverage. No storm in the ZAC1 sample passed 99 kt, so the >90-kt branch carried
#       50 of 10080 integration steps (0.5%) while 'mid' carried 30.4% and every measured
#       gain -- re-scoring with deep reverted (fbyt_replay ZADP) reproduces the adopted
#       config to the decimal on EP06/AL02 and to +0.1% on WP11. The deep branch was
#       adopted on essentially no evidence either way.
#   (2) Mechanism. Once the integrated center separates from the GFS's OWN resolved vortex
#       (163 nm at tau 48 on EP07), the 120-nm inner edge re-enters that vortex and its
#       cyclonic flow aliases into the steering mean -- on the vortex's west flank the
#       residual points SOUTH. It is a positive feedback (track error -> ring clips vortex
#       -> spurious left steering -> more error) and it scales with vortex strength. The
#       tell is that it only misbehaves off-center: at tau 48 a (120,330) ring centered on
#       the GFS vortex reads 293 deg, the same ring on the model center reads 243 deg.
# What it is NOT: evidence the deep branch forecasts worse. On EP07 Genevieve (140 kt, the
# only out-of-sample major we have) scored against a 13-aid consensus at matching valid
# times -- global-only and hurricane-only subsets agree to 0.1 deg, so the target is tight
# -- mid+deep tight was CLOSEST at 92 nm mean, mid-only 133 nm, full revert 145 nm and
# 3.5 deg north of a consensus whose whole spread is 2 deg. An ugly mechanism can still
# land in the right place. Consensus is not truth: settle this on Genevieve's best track
# once fbyt_verify banks it (EP072026), which is the deep-class sample WP11 never had.
# NOTE 'mid' shows the SAME left-bias signature (xt48 shifts left in all three hindcast
# storms; helps WP11/EP06 where the bias was right, hurts AL02 where it was already left).
# Both branches ride on the same open question.
ANNULUS_NM_BY_CLASS = {'mid': (120.0, 330.0), 'deep': (120.0, 330.0)}
ANNULUS_AZ, ANNULUS_R = 24, 4  # sampling: 24 azimuths x 4 radii

# --- steering-annulus vortex guard (ADDED 2026-07-27) ---------------------------------
# A tight ring is only valid while it CLEARS the model's own resolved vortex. Measured on
# EP07 Genevieve: at tau 48 a (120,330) ring centered ON the GFS vortex reads 293 deg, the
# same ring centered on the integrated position -- 163 nm away by then -- reads 243 deg.
# Nothing about the environment changed; only the sampling geometry did. The guard widens
# the ring back toward stock as separation approaches the inner radius, so the tight ring
# survives where it is defensible and switches itself off where it is not.
# Thresholds are the PHYSICAL ones: hold the tight ring while separation is inside the
# inner radius (the ring genuinely clears the vortex), start widening exactly when it stops
# clearing, full stock by 1.5x. Swept against the WP11+EP06+AL02 hindcast (fbyt_replay
# ZGOF pins the guard off) and against the EP07 artifacts on BOTH the GFS and ECMWF envs:
#   clear/full   pathology killed?   pooled trk48 vs guard-off
#   0.60 / 1.00        yes                 +8.3%   <- over-eager: engages while still clear
#   1.00 / 1.50        yes                 +2.3%   <- adopted
#   1.20 / 2.00        NO (loop returns)   +1.9%
#   1.50 / 2.50        NO (loop returns)   +1.2%
# The cliff sits right at 1.0-1.2: nothing looser removes the artifact, and tightening past
# 1.0 buys no extra correctness while costing 4x the skill.
# The +2.3% at 48 h is confined to WP11 (+8.4%; EP06 -4.1%, AL02 -0.5%), and at 72 h the
# guard WINS on all three -- WP11 -1.9%, EP06 -18.8%, AL02 -7.4%. That is the shape you
# expect: separation grows with lead time, so the guard does most of its work where the
# contamination is worst. See the ANNULUS_NM_BY_CLASS note above on why part of the tight
# ring's 48-h gain is bias cancellation -- which is precisely what the guard declines to keep.
VORTEX_GUARD      = True       # False restores ungated class-conditional sampling
GUARD_CLEAR_FRAC  = 1.00       # sep <= this x r_in : ring clears the vortex, stay tight
GUARD_FULL_FRAC   = 1.50       # sep >= this x r_in : ring is in the vortex, full stock
VORTEX_MIN_ZETA   = 5e-5       # 1/s; below this there is no resolved vortex to contaminate
VORTEX_SEARCH_DEG = 5.0        # half-width of the 850-mb vorticity search box
VORTEX_SEARCH_N   = 25         # mesh points per side (0.4 deg at a 5 deg half-width)
# --- vortex removal from the steering winds (2026-09-18) --------------------------------
# The guard above only moves the ring off the vortex. This takes the vortex OUT: follow the
# environment's own storm through its frames, and at every steering level subtract the wind
# induced by the relative vorticity and divergence inside VORTEX_R0_DEG of that centre
# (free-space Biot-Savart on a tangent plane, after Galarneau & Davis 2013). What is left is
# the flow the storm is embedded in, which is what a steering average is supposed to see.
# Only the TRACK reads the cleaned winds; shear and everything else in the intensity ODE
# keep the raw fields, so INTENSITY_CAL's fit is untouched. See Environment.devortexed.
#
# BUILT, VERIFIED, AND NOT ADOPTED (2026-09-18). The inversion does its job: on EP06 (90 kt)
# the 850-mb azimuthal-mean tangential wind goes 20 -> 0.1 m/s at 2 deg and 13 -> 0.1 at 4,
# and what is left inside is a steady -6.3 m/s that matches the GFS vortex's own motion at
# that level. It is the STEERING CONCEPT that loses. Mean track error nm, 113 cycles:
#                                                   f024   f048   f072   f096
#     committed (raw winds, stale clock)            43.8   75.3  102.5  131.0
#     removal + aligned clock, today's weights      69.0  133.4  186.4  235.9
#     removal + aligned, weights and drift REFIT    44.3   79.4  113.2  164.9
# Regressing the GFS vortex's own motion on the cleaned layer flow (973 samples, leave-one-
# storm-out) leaves 3.4 kt of mean vector residual under the BEST non-negative weights --
# and the raw winds do exactly as well (3.37) on a ring concentric with the vortex. A real
# storm does not move with a layer mean to better than that; no ring, weight table or
# drift vector closes it. The committed model beats "pure" steering only because the
# un-removed GFS vortex sweeps a drifting FBYT centre back toward itself -- it was riding
# the host model's track by accident. VORTEX_FOLLOW below does it on purpose.
VORTEX_REMOVAL    = False      # master switch
VORTEX_R0_DEG     = 5.0        # removal radius about the environment's vortex centre
VORTEX_TAPER_FRAC = 0.25       # outer fraction of R0 over which the removal fades to zero
VORTEX_TRACK_DEG  = 4.0        # frame-to-frame search radius when following the vortex
VORTEX_SEED_DEG   = 3.0        # first-frame search radius about the observed fix
# --- follow the host model's own vortex (2026-09-18) -------------------------------------
# While the environment has a coherent vortex for this storm, move with THAT vortex's
# motion (so the track is the host model's, carried from the observed fix at a constant
# offset -- what an interpolated aid like AVNI does); wherever it has none, or loses it,
# integrate steering + beta exactly as before. Always time-aligned: the follower reads the
# host vortex at the valid time, so it has none of env_lag_h's contamination problem.
# No tuned parameters: the seed / track radii and the 40-kt guard were set a priori.
# Full-model replay on the GFS cycle each live run used, mean track error nm:
#                                       f012   f024   f036   f048   f072   f096
#     5 July storms, 113 cycles   off   27.3   43.8   59.4   75.3  102.5  131.0
#                                 on    18.7   27.0   34.3   43.9   63.7  102.3
#     7 Sept storms,  66 cycles   off   54.4   90.9  121.9  149.5  179.3  232.9
#     (in no fit of anything)     on    46.5   65.5   81.0   88.6  121.0  162.3
# Better on 8 of 9 storms with an f048 sample (EP97, n=2, worse). The GFS keeps a vortex
# to follow for >= 48 h in 89-100% of cycles, systems under 30 kt included; 77-88% ride it
# the full 120 h. Intensity is unchanged by construction (VORTEX_FOLLOW_INTENSITY below).
# What it costs: FBYT's track stops being an independent opinion and becomes the GFS's own
# carried from the observed fix.
# ON since the 2026-09-18 18Z cycle -- Evan's call -- for the GFS-DRIVEN aids only (FBYT,
# FBYT-dry). The follower has never been run on ECMWF or GEFS fields, there being none
# cached to replay, so fbyt_e and fbyt_ensemble pass run_model(follow=False) and stay
# pure steering until the bank can say otherwise. run_model(follow=...) overrides this.
VORTEX_FOLLOW        = True    # default for callers that do not say
VORTEX_FOLLOW_MAX_KT = 40.0    # a 12-h hop faster than this is the follower changing
                               # vortices, not a storm moving: stop following there
# Which track the INTENSITY equation reads its ocean and shear along, under VORTEX_FOLLOW:
#   'steer'  -- the legacy steering + beta track, integrated in parallel and never
#               reported. INTENSITY_CAL was fitted on the ODE run along THAT track, and its
#               right-of-track bias puts forecast storms over cooler water and into more
#               shear than the real one met (independent storms, f072: 26.3 C / 18 kt there
#               vs 27.3 C / 15 kt on the true track) -- a brake the over-eager ODE was
#               leaning on. Move the ODE onto the better track and its raw warm bias goes
#               +33 -> +48 kt at f072. A statistical correction is tied to the pipeline it
#               was trained on; until there are enough banked forecasts along follow tracks
#               to refit it (12 replayable storms are not: the held-out refit is WORSE,
#               20.9 vs 17.9 kt), the pipeline stays frozen. Land decay still follows the
#               REPORTED track, so a landfall on the map is a landfall in the wind.
#   'follow' -- the reported track. Correct in principle; +15% intensity error today.
VORTEX_FOLLOW_INTENSITY = 'steer'

# --- beta drift ---
# 4.3 -> 3.0 kt, 2026-09-18. The classic BAM figure (~2.2 m/s) was calibrated for steering
# taken from a T25-smoothed analysis with no vortex in it. FBYT steers on 0.25-deg GFS winds
# that RESOLVE the storm, and a resolved storm's beta gyres already ventilate the annulus
# mean -- adding the full classic drift on top counts it twice. Three independent reads:
#   * whole bank, 56 storms / 876 forecasts: strong storms carry a ~2 kt NW motion bias
#     (E -1.5, N +1.6 kt over the first 24 h), the bank as a whole +0.95 kt poleward;
#   * whole bank, first-order (beta displacement rebuilt along each banked track, fitted
#     leave-one-storm-out): best single factor x0.77 = 3.3 kt, the same within +-0.1 for
#     the weak / mid / deep steering classes, so it is ONE number, not a class table;
#   * full replay on the environments the live runs actually used (113 cycles, 5 storms):
#     beta sets the ALONG-track bias almost alone -- f048 +54 nm at 4.3, +9 at 3.0, -8 at
#     2.5, -26 at 2.0 -- and mean error bottoms out flat between 2.5 and 3.0:
#                 f012   f024   f036   f048   f072   f096   f120
#         4.3     32.2   54.8   76.9   97.2  126.7  155.0  202.1
#         3.0     27.3   43.8   59.4   75.3  102.3  130.8  180.6
#     (the first-order bank fit UNDER-states the gain, -8% vs -23% at f048: it cannot see a
#     displaced storm going on to sample the wrong steering, which is most of the damage).
# 3.0 sits where the bank's estimate (3.3) and the replay's zero-bias point (~2.75) overlap.
# Out of sample, storms in neither fit: EP14 (22 cycles) 99 -> 90 nm at f048, 114 -> 96 at
# f072, and 3.0-3.5 best with 2.5 overshooting; WP24 (10 cycles, an erratic hairpin) 114 ->
# 121 at f024. All seven replayable storms, 145 cycles: f024 61.2 -> 52.4, f048 103.9 ->
# 85.2, f072 125.2 -> 101.6; five storms better at f048, AL02 (+4 nm) and WP24 worse.
# BETA_MIN_FRAC was re-tested at 3.0 (0.35 / 0.6 / 1.0): 0.35 stays.
BETA_DRIFT_KT = 3.0            # was 4.3 (classic ~2.2 m/s) until 2026-09-18
BETA_DRIFT_DIR = 315.0         # toward (deg)
# latitude scaling ~ sqrt(cos(lat)/cos(20)) : drift weakens toward the subtropics
# Intensity scaling (ADOPTED 2026-07-24): the beta gyres scale with the vortex, and the
# GFS annulus wind around a RESOLVED storm already contains part of the gyre flow -- a
# full 4.3 kt on top of that double-counts drift for weak systems. Drift factor =
# clip(V/BETA_V_REF, BETA_MIN_FRAC, 1.0); >= 65 kt storms keep the full classic drift.
# Verified on the AL02 Bertha hindcast (with the deeper 'weak' steering above): 48-h
# track error 96.6 -> 58.4 nm, 72-h 227 -> 115 nm vs the unscaled control.
# Set BETA_MIN_FRAC = 1.0 to disable (pre-2026-07-24 behavior).
BETA_V_REF_KT = 65.0
BETA_MIN_FRAC = 0.35
# --- candidate track terms (2026-09-18; see the BETA_DRIFT_KT note for what was adopted) --
# TRACK_V_CALIBRATED: the steering-depth class and the beta V-scaling read the running
#   intensity. True feeds them the calibrated value (INTENSITY_CAL) instead of the raw ODE
#   state, which runs ~2x too fast and so deepens the layer / grows the drift too early.
# MOTION_BLEND_*: relax from the storm's OBSERVED motion at init (init['motion_kt'] =
#   (u, v) kt, e.g. the last 12 h of b-deck fixes) to the model's own, weight
#   W0 * exp(-t / EFOLD_H). W0 = 0 (or no 'motion_kt') is the pure model.
#   TESTED 2026-09-18 AT 0.5 / 12 h, NOT ADOPTED. It looked good everywhere it was fitted:
#   whole bank first-order -7% / -5% / -3% at f012 / f024 / f048, the five cached storms
#   -5%, and EP14 (independent) -20% / -11% / -7%. Then WP24 (independent): stationary,
#   north at 24 kt, hard left to 20 kt west inside two days -- the last 12 h of motion
#   pointed the wrong way at every cycle and the blend cost +25% at f024 (121 -> 151 nm).
#   Pooled over the two independent storms it is a wash (f024 85.3 -> 88.4). A few percent
#   on well-behaved storms is not worth a failure mode on exactly the storms that matter,
#   so no caller passes 'motion_kt' (motion_from_fixes and fbyt_replay's inits exist for
#   the next test). A version worth retrying would gate on the motion being STEADY --
#   compare the last 6 h against the last 12-24 h and blend only when they agree.
TRACK_V_CALIBRATED = False
MOTION_BLEND_W0 = 0.0
MOTION_BLEND_EFOLD_H = 6.0

# --- intensity ---
# Empirical MPI of SST, DeMaria & Kaplan (1994) functional form V = A + B*exp(C*(T-30)).
# TWO basin-tuned fits. The WPac monsoon warm pool genuinely supports super-typhoon MPI,
# but porting that hot curve to the Atlantic/EPac let a warm-Gulf invest relax toward a
# ~178 kt (30.5C) ceiling it could never reach -- AL91 2026 ballooned a 20-kt invest toward
# Cat 2 while every other aid held it <35 kt. AL/EP/CP now use the cooler fit (drops the
# 30.5C ceiling 178 -> ~159 kt); mpi_coeffs_for_basin() picks per storm_id.
MPI_A, MPI_B, MPI_C = -37.5, 202.5, 0.1256          # WPac (hot):     V(26/28/30)=85/120/165 kt
MPI_ATL_A, MPI_ATL_B, MPI_ATL_C = 1.5, 146.5, 0.15  # AL/EP/CP (cool): V(26/28/30)=82/110/148 kt
MPI_MIN_KT, MPI_MAX_KT = 25.0, 185.0
SHEAR_PENALTY_KT_PER_KT = 1.1  # (retired) old LINEAR target loss per kt of 850-200 shear
# Shear now brakes the target MULTIPLICATIVELY and NONLINEARLY, and a weak/forming vortex is
# far more shear-vulnerable than a mature one. The old `- 1.1*shr` term barely dented a warm-SST
# MPI (~150 kt), so FBYT ballooned marginal systems (97W: 25 -> 104 kt / 940 hPa while GFS/ECMWF
# dissipated it).
# RECALIBRATED 2026-07-22 (softened the moderate-shear cliff). The prior knee=4/scale=20/
# floor=0.12 curve, compounded by the weak-storm multiplier below, floored the ceiling at just
# ~15 kt of deep-layer shear for a forming storm -- so a MODERATE, routine-development shear
# value crushed the target below the storm's own intensity and it decayed. Proof it was
# mis-scaled: FBYT-e (fbyt_e.py) runs this SAME run_model/_shear_factor on the ECMWF environment
# and spun WP922026 to 84 kt, while the GFS run stalled at 30 kt -- a normal few-kt GFS-vs-ECMWF
# shear disagreement, amplified by the cliff into a develop/don't-develop bifurcation, when
# HFAI/GDMI/multi-model consensus all took it to 55-59+ kt. New curve lets a developing storm
# still intensify through 12-18 kt shear (WP922026 GFS now peaks ~77 kt, matching FBYT-e and the
# guidance envelope) while genuinely hostile shear (25-40 kt) still hard-caps to the floor. Bavi's
# low-shear RI regime (<=8 kt -> ~1.0) is unchanged, and the weak-invest RI guard is the
# independent SPINUP_* gate (low-shear case), not this brake -- so AL91 stays protected.
# ROUND 8, 2026-07-31 -- the brake is STILL the binding term, and it is doing two jobs.
# Decomposing v_tgt = MPI(sst-cool) * min(rhf,1) * shrF against best track (4 storms, 71
# cycles) shows the weak bias is a CEILING problem, not an approach-rate one: V tracks
# v_tgt faithfully, so no kappa/spinup/RI-cap tuning can reach it. Within the ceiling,
# rhf is pinned at 1.02-1.04 (clipped) and cool is 0.03-0.28 kt on every storm -- both are
# effectively dead. shrF carries the entire dynamic range (0.20-0.93) and collapses exactly
# where the bias appears: EP06 shrF 0.50 at 27 kt shear while the real storm held 69 kt.
# The bank agrees the bias is one-sided: FBYT intensity bias is -16.9 kt at f048 / -19.4 at
# f072 over 69 forecasts, negative on 5 of 5 storms that reach f048.
# BUT the brake is also the only ORGANIZATION limiter in the model. AL02 carries MPI 144
# against an observed 41 kt, and shrF ~0.53 is all that holds it down -- so a global
# loosening (XS5: SHEAR_MULT_MIN 0.65 + B 0.009) buys EP06 -35% at f048 and pays AL02 +65%.
# XS8/XS9 separate the jobs by PIVOTING the multiplier about V=40 rather than lowering it:
# A/B solved so V=40 keeps today's 1.15 exactly, slope tripled so relief arrives at 50-70 kt
# where the under-forecast storms live, and weak systems get slightly MORE braking.
# XS9 (pivot + floor 0.35) is the first change in this file to beat control at EVERY lead.
# Pooled |int err| skill vs FBXC, 4 storms / 92 cycles, matched sample:
#     f012   f024   f036   f048   f072   f096   f120
#    -5.6%  -7.7% -10.4%  -6.5%  -5.7% -12.7% -14.3%
# Per storm at f048 the trade is explicit: EP06 17.6 -> 12.0 kt, EP07 15.3 -> 15.7,
# WP11 37.0 -> 36.4, and AL02 18.8 -> 22.1. AL02's cost is REAL -- an earlier read of this
# file blamed it on a broken control; that was wrong and is corrected below.
#
# ON AL02 AND THE CONTROL (settled 2026-07-31). FBXC reads +16 kt bias at f048 where the
# banked FBYT reads -10, which looked like the harness failing to reproduce the live model.
# It is not. AL02 ran 2026-07-18..07-24, i.e. entirely BEFORE the 07-22 shear-cliff fix, the
# 07-24 weak-class steering/beta round, the 07-26 class-conditional annulus and the 07-27
# vortex guard -- so its banked rows are simply a DIFFERENT MODEL's output. Replaying it
# under fbyt_replay's XPRE (the pre-07-22 physics) reproduces the live record closely:
# bias -13.5 vs -10.2 at f048, track 146.0 vs 147.3 nm, against today's 71.1 nm. The
# env_lag_h hypothesis was tested and REFUTED -- deriving each live run's actual GFS cycle
# from snapshot mtime and replaying that (only AL02 has any lagged inits, 7 of 22) moved
# f048 bias +10.0 -> +15.8, i.e. away from live, not toward it. That fidelity fix was kept
# anyway since it is independently correct; fbyt_replay.PHYSICS_EPOCH now warns when a
# storm's inits predate the current physics so this is not rediscovered a third time.
# Consequence for the 2026-07-24 round: AL02 remains its in-sample storm and that caveat
# stands, but the round's evidence is NOT additionally invalidated by a harness defect.
# REMAINING BLOCKER for adopting XS9: WP11 barely moves (37.0 -> 36.4 at f048) and its
# n is 5, EP07 is flat, so the pooled gain rests mostly on EP06 against AL02's give-back.
# That is a 2-storm decision. Bank another under-forecast storm before flipping it on.
SHEAR_KNEE_KT      = 8.0       # shear below this does ~nothing (was 4; 4-8 kt is benign)
SHEAR_SCALE_KT     = 26.0      # nonlinear e-folding-ish scale (was 20; gentler in the mid-range)
SHEAR_EXP          = 1.5       # >1 => concave: moderate/high shear bites progressively harder
SHEAR_FACTOR_FLOOR = 0.15      # never zero the ceiling out entirely (was 0.12)
SHEAR_WEAK_MULT_A  = 1.35      # weak-storm shear multiplier = clip(A - B*V, MULT_MIN, A)
SHEAR_WEAK_MULT_B  = 0.005     # (was hardcoded in _shear_factor; knobs for replay tuning)
SHEAR_MULT_MIN     = 0.85      # floor on that multiplier -- how much relief a MATURE core gets.
                               # Broken out 2026-07-31 (was hardcoded): the intensity budget
                               # decomposition shows shrF is the term that collapses under the
                               # weak bias, and this floor is what stops a strong storm from
                               # riding out shear the way real ones do. See the SHEAR block note.
RH_REF = 50.0                  # rh factor = clip(0.6 + 0.008*RH, 0.70, 1.04); 1.0 at RH=50
# --- dry-air-aware (FBY2) knobs: OFF by default so baseline FBYT is byte-identical ------
# The moisture predictor blends the annulus mean with the driest/upshear quadrant, so an
# asymmetric dry-air intrusion (which the azimuthal mean washes out) actually suppresses
# the target intensity. DRY_WEIGHT is how much the driest side counts vs the mean.
DRY_WEIGHT = 0.70              # rh_eff = (1-w)*annulus_mean + w*upshear_quadrant
DRY_VENT_PENALTY = 0.6         # extra target-intensity multiplier hit when upshear is very dry
DRY_VENT_RH = 52.0            # upshear-quadrant RH (%) at/below which the vent brake starts to
                              # engage; both the target penalty and the decay boost ramp linearly
                              # from ZERO here down to full strength at 0% RH.
DRY_VENT_MATERIAL_RH = 45.0  # ... and the RH below which that ramp is strong enough to visibly
                              # (>=1 int-kt) move FBY2 off FBYT. The dry-air self-check keys off
                              # THIS, not the onset: just under the onset the ramp is ~0 and rounds
                              # away, so testing "should diverge" at the onset cried false wolf.
# FBY2 is advertised as an INTENSITY variant, but both track terms (_steering_kt's
# depth class, _beta_drift_kt's V scaling) key off the running vmax -- so a braked FBY2
# silently picked a shallower steering layer and a smaller beta drift, moving the TRACK
# too. Verified 2026-07-31 against the 9-storm bank: FBY2's position differed from FBYT
# on 9.8% of the 2436 banked forecast points (218 of them on EP06 alone), which makes the
# paired diff a two-variable experiment -- you cannot attribute a track change to dry air.
# True = FBY2 steers on the BASELINE intensity trace, so the pair differs in intensity
# only and the comparison is clean. Set False for the pre-2026-07-31 coupled behavior.
FBY2_STEER_ON_BASELINE_V = True
KAPPA_UP_PER_DAY = 0.55        # relaxation rate toward target when strengthening
KAPPA_DOWN_PER_DAY = 0.90      # ... and when weakening (storms die faster than they build)
# --- spin-up organization gate (the RI-on-a-weak-invest fix) --------------------------
# The bare relaxation ODE front-loads intensification when V is farthest below target --
# i.e. FASTEST exactly when the storm is a broad, un-organized invest that physically
# CANNOT spin up that fast (AL91 2026: +20 kt in the first 6 h, +66 kt/24h from 20 kt while
# SHIPS/LGEM/consensus held it <35). Real spin-up is slow-then-accelerating. Scale kappa_UP
# by an organization proxy (current V): a marginal invest gets a fraction of the rate,
# ramping to full once it crosses into a real vortex -- so genuine RI of an ALREADY-
# organized system (Bavi WP092026, 25->155 kt) is preserved while a 20-kt seedling can no
# longer rocket toward MPI. Applies in every basin; independent of the shear brake (which
# does nothing here -- AL91's column was low-shear, so _shear_factor==1.0).
SPINUP_V0_KT = 22.0            # at/below: strongly damped spin-up (broad invest)
SPINUP_V1_KT = 50.0            # at/above: organized vortex -> full relaxation rate
SPINUP_FLOOR = 0.25            # floor on the up-rate fraction at invest strength
# --- hard intensification-RATE cap (the genesis-balloon fix, phase 2) -----------------
# The SPINUP_* gate scales the relaxation RATE, but over a 30-31C Gulf the GAP is so big
# (target ~150 kt vs a 20-kt seedling) that even the floored rate compounds to +22/+42 kt
# by 12/36 h (AL02 Bertha genesis-init verification). Rate-cap dV/dt directly: a system
# can only intensify as fast as its organization allows, ramping from genesis pace at
# invest strength to RI pace once a real core exists (Bavi-class RI preserved).
# ADOPTED 2026-07-24 (base 8 / slope 0.9 / max 60): on the AL02 hindcast this cut the
# genesis-init intensity bias +26 -> +12 kt and 24-h |error| 15.1 -> 11.6 kt, while a
# mature storm's RI headroom (>= 55 kt by V=75) stays effectively unlimited in practice.
# RI_CAP_MAX_KT_D = None disables the cap entirely (pre-2026-07-24 behavior).
RI_CAP_BASE_KT_D = 8.0         # max kt/day at/below SPINUP_V0 (genesis consolidation pace)
# --- observed-trend gates (round 9: the phase-decomposition fix) ----------------------
# The 2026-08-03 by-phase decomposition (fbyt_verify report --by-phase, 10 storms / 137
# FBYT forecasts) shows the intensity error is a LAG, not a level: -17/-28 kt bias at
# f036-f048 on records where the storm was OBSERVED intensifying, while WP12's decay
# phase verifies +5..+18 too strong. One brake constant cannot carry both signs at the
# same V -- XS5 (global) and XS9 (V-pivot) proved that empirically. These knobs instead
# gate TRANSIENT corrections on the storm's observed pre-init 24-h trend
# (init['v_trend24'], kt/24h; b-deck in replay, CARQ t-24 operationally), fading with
# lead (e-fold TREND_EFOLD_H) as persistence information dies. All OFF by default
# (None): an init without the key -- every live caller today -- is byte-identical.
TREND_EFOLD_H = 36.0           # persistence e-folding (h) shared by every trend gate
TREND_DEAD_KT24 = 0.0          # |observed trend| at/below which every gate stays CLOSED
                               #   (XDV6: a slow-drifting invest -- AL02 +5-10 kt/24h --
                               #   must not open a gate built for 20-45 kt/24h RI signal)
TREND_FULL_KT24 = 15.0         # |observed trend| at which a gate reaches full strength
TREND_BRAKE_W = None           # XDV1: blend weight toward the XS9-pivot brake, applied
TREND_BRAKE_A = 1.63           #   only while observed intensifying. Endpoint params ==
TREND_BRAKE_B = 0.012          #   XS9 (pivot about V=40, tripled slope, floor 0.35) --
TREND_BRAKE_MIN = 0.65         #   the relief XS9 applied unconditionally, now gated on
TREND_BRAKE_FLOOR = 0.35       #   the storm demonstrating organization. None = off.
TREND_KAPPA_UP = None          # XDV2/4/5: relaxation-rate boost (and RI-cap scale, up
TREND_KAPPA_DOWN = None        #   side only) when the model tendency AGREES with the
                               #   observed trend. Split by branch because the round-9
                               #   replays showed the two halves are different bets: the
                               #   up boost amplifies a WRONG target (AL02 int48 +38%),
                               #   the down boost speeds decay the model already wants
                               #   (WP12/EP07 wins). 1.0 => up to 2x at full trend;
                               #   None = off.
RI_CAP_SLOPE_PER_KT = 0.9      # +kt/day of headroom per kt of V above SPINUP_V0
RI_CAP_MAX_KT_D = 60.0         # absolute ceiling (extreme-RI territory); None = off
COOL_MAX_C = 2.5               # cap on the storm-induced SST cooling feedback
LAND_ALPHA_PER_H = 0.095       # Kaplan-DeMaria (1995) inland decay rate
LAND_VB_KT = 26.7              # ... background decay floor
LAND_R_FACTOR = 0.90           # ... instantaneous reduction applied at landfall
V_FLOOR_KT = 15.0
# --- verified intensity calibration (2026-09-18: the first fix fitted on the WHOLE bank) --
# Rounds 1-9 above each tuned a constant against 1-5 replayable storms and each moved the
# bias somewhere else. By September the verification bank held 56 storms / 8723 scoreable
# FBYT intensity forecasts from the CURRENT physics (init >= 2026-07-27 12Z), enough to ask
# the question the replays could not: is the forecast CHANGE the right size? It is not.
# Regressing observed (V_obs - V0) on forecast (V_fbyt - V0), through the origin:
#     f024 0.45    f048 0.55    f072 0.65    f120 0.86          (IVCN/LGEM/HFAI: 0.8-1.0)
# i.e. the integrator moves about twice as fast as real storms do, both up (slope 0.63
# pooled) and down (0.70), which is why FBYT sat outside an envelope every other aid agreed
# on. Raw FBYT LOST TO PERSISTENCE ("no change") at every lead through 48 h -- 11.7 vs 10.1
# kt at f024. The damage concentrates where the gap to MPI is widest: invests +15.8 kt bias
# at f048, TDs +14.5. FBY2, FBYE and FEMN run this same integrator and fit the same line
# (0.39+0.41, 0.25+0.53, 0.36+0.39), so this is run_model's property, not the GFS's.
#
# The correction is that regression and nothing more:
#     V_out(t) = V0 + (INTENSITY_CAL_A0 + INTENSITY_CAL_A1 * t/120) * (V_raw(t) - V0)
# Scored leave-one-STORM-out (every number below is on storms the fit never saw), MAE kt:
#              f012   f024   f036   f048   f072   f096   f120
#     raw       6.8   11.7   15.8   18.5   21.7   21.8   22.3
#     corrected 5.3    8.6   11.4   13.5   17.6   19.3   21.2
# Invests at f048 16.3 -> 6.7, TDs 18.4 -> 10.2; every basin and every strength class
# improves at 24-72 h. Two numbers beat twenty: a free coefficient per lead scored the same
# (12.55 vs 12.54 all-lead), and every richer form tried -- intercept, V0 term, basin term,
# separate up/down slopes, pre-init persistence -- was WORSE on held-out storms at long
# lead. Exempting inland decay from the shrink was a wash (528 land cases, no consistent
# winner), so it is not special-cased.
#
# The ODE, and therefore the TRACK (steering depth and beta drift read the running V), still
# integrate the raw intensity: tracks are byte-identical to the uncalibrated model, and the
# raw trace rides along in rec['vmax_raw']. Known residuals this does NOT fix -- weak systems
# still +5..+7 kt at f048-f072, WPac +6..+8, EP/CP -14 at f120 -- are target (MPI/shear)
# problems; a slope cannot reach them.
#
# REFIT with `fbyt_verify.py calibrate`. It un-does whichever entry of INTENSITY_CAL_HISTORY
# was in force at each banked row's init, so rows banked before and after a change fit
# together: append a new (dtg, A0, A1) entry when you adopt new numbers, never edit an old
# one. INTENSITY_CAL = False restores the raw model (replay variant XRAW).
INTENSITY_CAL = True
# Banked rows from inits before this came out of a different raw intensity ODE, so the
# refit ignores them. Bump it whenever the RAW intensity changes behavior (the 08-03
# trend gates ship off, so 07-27 still holds); a new calibration entry is not such a change.
INTENSITY_ODE_EPOCH = '2026072712'
# --- the weak-system factor (2026-09-18, second fit on the same bank) -------------------
# The line above fixed the bank as a whole and left its worst corner: systems that START
# weak in the NHC basins. Held out, calibrated FBYT still ran +7.5 kt at f048 and +16.9 at
# f072 on Atlantic / EPac / CPac inits under 35 kt, forecasting twice the intensification
# that verified (+11.6 vs +6.2 kt at f048) and LOSING TO NO CHANGE at every lead (6.75 vs
# 4.52 kt all-lead). The ODE has nothing that tells a seedling that will organize from
# one that will not, so in a warm low-shear column it develops them all; in these basins
# most do not. (IVCN and Decay-SHIPS over-forecast the same cases, +8.8 and +13.8 at f048.)
# One more number: for basin in 'k', the gain is multiplied by
#     1 - w(V0) * (1 - k),   w = 1 at V0 <= v_lo, falling linearly to 0 at V0 >= v_hi
# Leave-one-storm-out, 26 NHC-basin storms / 1089 weak-init forecasts, MAE(bias) kt:
#                 f024        f048        f072        f096      all leads
#     before    5.1(+2.3)   9.5(+7.5)  17.1(+16.9) 15.7(+15.5)    6.75
#     k = 0.31  4.4(-1.4)   6.4(-0.8)   8.5(+3.3)   7.5(+3.1)     4.59
# k is 0.31 +- 0.02 across the folds. 35-kt inits (w = 0.5) go 7.70 -> 6.35; 40 kt and up
# are untouched by construction. A ramp, not a step at 35: a 30-kt and a 35-kt analysis of
# the same system must not be handed to two different models. FBY2, FBYE and FEMN fit
# 0.35 / 0.05 / 0.35 on their own and all improve at 0.31 (FBYE 11.1 -> 6.8 kt).
# NOT the WPac: calibrated FBYT already beats no-change there (7.84 vs 8.12), its best k
# is 0.73 with folds from 0.27 to 0.91, and every k tried ties or hurts. Monsoon-trough
# seedlings do develop.
# WHAT IT COSTS: a class factor damps the real developers too -- 16 storms better, 10 worse,
# CP01 5.2 -> 15.7 kt. The discriminator exists and is not the ODE: where the a-deck carries
# the GFS tracker, its own forecast change correlates 0.69 with what happened at f072
# against the ODE's 0.21. Reading that signal is the next step, not more damping.
INTENSITY_CAL_HISTORY = (
    ('2026091812', 0.350, 0.505),      # first fit: 56 storms, init 2026-07-27..09-18
    ('2026091818', 0.350, 0.505,       # + weak-system factor, NHC basins only
     {'v_lo': 30.0, 'v_hi': 40.0, 'k': {'AL': 0.31, 'EP': 0.31, 'CP': 0.31}}),
)
INTENSITY_CAL_A0, INTENSITY_CAL_A1 = INTENSITY_CAL_HISTORY[-1][1:3]
INTENSITY_CAL_WEAK = INTENSITY_CAL_HISTORY[-1][3] if len(INTENSITY_CAL_HISTORY[-1]) > 3 else None

_ATCF_BASIN_LETTER = {'WP': 'w', 'EP': 'e', 'CP': 'c', 'AL': 'l', 'SH': 's', 'IO': 'b'}


# ================================ ENVIRONMENT ==================================
class Environment:
    """Regular-grid forecast environment. All fields share (time_h, lat, lon) axes:
       u,v: dict level -> (nt, ny, nx) m/s;  rh600: (nt, ny, nx) %;
       sst_c: (ny, nx) degC (NaN over land ok); land: (ny, nx) bool."""

    def __init__(self, times_h, lats, lons, u, v, rh600, sst_c, land):
        self.t = np.asarray(times_h, float)
        self.lat = np.asarray(lats, float)
        self.lon = np.asarray(lons, float)
        self.u, self.v, self.rh600 = u, v, rh600
        self.sst_c, self.land = np.asarray(sst_c, float), np.asarray(land, bool)

    # -- bilinear in space, linear in time (VECTORIZED: la/lo may be arrays) -------------
    def _sp(self, fld2d, la, lo):
        la = np.asarray(la, float); lo = np.asarray(lo, float)
        # Longitude-frame guard: callers integrate in the b-deck's convention -- NEGATIVE
        # deg-E in the EPac/ATL (and for WPac dateline-crossers parsed from "...W"), while
        # every GRIB axis here is 0-360. Un-normalized, a western-hemisphere query lands
        # BEFORE the whole axis, searchsorted clips it to column 0, and the storm is
        # steered/fed by the box's WEST EDGE 27.5 deg away (ELIDA EP052026: trade
        # easterlies at 149W -> the entire FBYT suite ran due west while every real model
        # recurved north). Map each query to its +-360 image nearest the axis midpoint:
        # in-frame queries are untouched, cross-frame ones land inside the axis.
        lo = lo + 360.0 * np.round((0.5 * (self.lon[0] + self.lon[-1]) - lo) / 360.0)
        i = np.clip(np.searchsorted(self.lat, la) - 1, 0, len(self.lat) - 2)
        j = np.clip(np.searchsorted(self.lon, lo) - 1, 0, len(self.lon) - 2)
        fy = np.clip((la - self.lat[i]) / np.maximum(self.lat[i + 1] - self.lat[i], 1e-9), 0, 1)
        fx = np.clip((lo - self.lon[j]) / np.maximum(self.lon[j + 1] - self.lon[j], 1e-9), 0, 1)
        q = (fld2d[i, j] * (1 - fy) * (1 - fx) + fld2d[i + 1, j] * fy * (1 - fx)
             + fld2d[i, j + 1] * (1 - fy) * fx + fld2d[i + 1, j + 1] * fy * fx)
        return q if q.ndim else float(q)

    def sample(self, fld3d, t_h, la, lo):
        k = int(np.clip(np.searchsorted(self.t, t_h) - 1, 0, len(self.t) - 2))
        ft = float(np.clip((t_h - self.t[k]) / max(self.t[k + 1] - self.t[k], 1e-9), 0, 1))
        q = (1 - ft) * self._sp(fld3d[k], la, lo) + ft * self._sp(fld3d[k + 1], la, lo)
        return q

    def _ring_pts(self, la, lo, r0_nm, r1_nm, naz, nr):
        r = np.linspace(r0_nm, r1_nm, nr)[:, None]
        az = np.linspace(0, 2 * math.pi, naz, endpoint=False)[None, :]
        dla = (r / 60.0) * np.cos(az)
        dlo = (r / 60.0) * np.sin(az) / max(0.2, math.cos(math.radians(la)))
        return (la + dla).ravel(), (lo + dlo).ravel()

    def annulus_mean(self, fld3d, t_h, la, lo, r0_nm, r1_nm, naz=ANNULUS_AZ, nr=ANNULUS_R):
        las, los = self._ring_pts(la, lo, r0_nm, r1_nm, naz, nr)
        return float(np.nanmean(self.sample(fld3d, t_h, las, los)))

    def resolved_vortex(self, t_h, la, lo):
        """Where THIS environment puts the storm's own circulation near (la, lo): the
        850-mb relative-vorticity extremum inside VORTEX_SEARCH_DEG. Returns
        (lat, lon, zeta), or (nan, nan, 0.0) if the box holds nothing coherent.

        Signed by hemisphere -- a SH cyclone is a vorticity MINIMUM, and hunting the max
        there would lock onto whatever anticyclone happened to share the box.

        Cached per (time, rounded seed): _steering_kt asks twice per integrator step, and
        the answer depends only on the environment, so the cache is safe to keep for the
        life of the env (including across the replay harness's variant re-runs)."""
        key = (round(float(t_h), 1), round(float(la), 1), round(float(lo), 1))
        cache = getattr(self, '_vtx_cache', None)
        if cache is None:
            cache = self._vtx_cache = {}
        hit = cache.get(key)
        if hit is not None:
            return hit
        n, rad = VORTEX_SEARCH_N, VORTEX_SEARCH_DEG
        las = np.linspace(la - rad, la + rad, n)
        los = np.linspace(lo - rad, lo + rad, n)
        LO, LA = np.meshgrid(los, las)
        u = np.asarray(self.sample(self.u[850], t_h, LA.ravel(), LO.ravel())).reshape(LA.shape)
        v = np.asarray(self.sample(self.v[850], t_h, LA.ravel(), LO.ravel())).reshape(LA.shape)
        dy = (las[1] - las[0]) * 111e3
        dx = (los[1] - los[0]) * 111e3 * max(0.2, math.cos(math.radians(la)))
        zeta = np.gradient(v, axis=1) / dx - np.gradient(u, axis=0) / dy
        zeta = zeta * (1.0 if la >= 0 else -1.0)          # cyclonic-positive in both hemis
        if not np.any(np.isfinite(zeta)):
            out = (float('nan'), float('nan'), 0.0)
        else:
            k = np.unravel_index(np.nanargmax(zeta), zeta.shape)
            out = (float(LA[k]), float(LO[k]), float(zeta[k]))
        cache[key] = out
        return out

    # -- vortex removal (see VORTEX_REMOVAL) -------------------------------------------
    def _vort_div(self, u2d, v2d):
        """(zeta, delta) 1/s on the native grid, spherical metric."""
        a = 6.371e6
        phi = np.radians(self.lat)[:, None]
        cphi = np.maximum(np.cos(phi), 0.05)
        dphi = np.radians(np.gradient(self.lat))[:, None]
        dlam = np.radians(np.gradient(self.lon))[None, :]
        dv_dx = np.gradient(v2d, axis=1) / (a * cphi * dlam)
        du_dx = np.gradient(u2d, axis=1) / (a * cphi * dlam)
        ducos_dy = np.gradient(u2d * cphi, axis=0) / (a * cphi * dphi)
        dvcos_dy = np.gradient(v2d * cphi, axis=0) / (a * cphi * dphi)
        return dv_dx - ducos_dy, du_dx + dvcos_dy

    def _frame_vortex(self, k, la, lo, rad_deg):
        """Low-level (850+700 mb mean) vorticity centre of frame k within rad_deg of
        (la, lo): the zeta-weighted centroid of the 1.5 deg around the smoothed extremum,
        so the answer is not quantized to the grid. (lat, lon, zeta_max) or None."""
        lo = lo + 360.0 * np.round((0.5 * (self.lon[0] + self.lon[-1]) - lo) / 360.0)
        z = 0.5 * (self._vort_div(self.u[850][k], self.v[850][k])[0]
                   + self._vort_div(self.u[700][k], self.v[700][k])[0])
        z = z * (1.0 if la >= 0 else -1.0)                 # cyclonic-positive in both hemis
        n = max(1, int(round(0.5 / max(abs(self.lat[1] - self.lat[0]), 1e-6))))
        if n > 1:                                          # ~1 deg box smoother, numpy only
            pad = np.pad(z, n, mode='edge')
            c = np.cumsum(np.cumsum(pad, 0), 1)
            c = np.pad(c, ((1, 0), (1, 0)))
            w = 2 * n + 1
            z = (c[w:, w:] - c[:-w, w:] - c[w:, :-w] + c[:-w, :-w]) / (w * w)
        LO, LA = np.meshgrid(self.lon, self.lat)
        cl = max(0.2, math.cos(math.radians(la)))
        near = np.hypot((LA - la), (LO - lo) * cl) <= rad_deg
        if not near.any():
            return None
        zz = np.where(near, z, -np.inf)
        i, j = np.unravel_index(np.argmax(zz), zz.shape)
        zmax = float(z[i, j])
        if not np.isfinite(zmax) or zmax < VORTEX_MIN_ZETA:
            return None
        core = (np.hypot(LA - self.lat[i], (LO - self.lon[j]) * cl) <= 1.5) & (z > 0.5 * zmax)
        wgt = np.where(core, z, 0.0)
        tot = float(wgt.sum())
        if tot <= 0:
            return float(self.lat[i]), float(self.lon[j]), zmax
        return float((wgt * LA).sum() / tot), float((wgt * LO).sum() / tot), zmax

    def follow_vortex(self, la0, lo0, track_deg=None, seed_deg=None):
        """Follow this environment's own storm through its frames: [(t_h, lat, lon, zeta)
        or None] per frame. (la0, lo0) seeds the first frame within VORTEX_SEED_DEG; each
        later frame is searched within VORTEX_TRACK_DEG of the previous centre plus its
        last displacement. A frame with nothing coherent (zeta < VORTEX_MIN_ZETA) is None
        and the search point coasts on. Cached per (seed rounded to 0.1 deg, radii)."""
        trk = VORTEX_TRACK_DEG if track_deg is None else float(track_deg)
        seed = VORTEX_SEED_DEG if seed_deg is None else float(seed_deg)
        key = (round(float(la0), 1), round(float(lo0), 1), trk, seed)
        cache = getattr(self, '_follow_cache', None)
        if cache is None:
            cache = self._follow_cache = {}
        if key in cache:
            return cache[key]
        track, guess, step = [], (float(la0), float(lo0)), (0.0, 0.0)
        for k in range(len(self.t)):
            hit = self._frame_vortex(k, guess[0], guess[1], seed if k == 0 else trk)
            if hit is None:
                track.append(None)
                guess = (guess[0] + step[0], guess[1] + step[1])
                continue
            cla, clo, zmax = hit
            if track and track[-1] is not None:
                step = (cla - track[-1][1], clo - track[-1][2])
            track.append((float(self.t[k]), cla, clo, zmax))
            guess = (cla + step[0], clo + step[1])
        cache[key] = track
        return track

    def devortexed(self, la0, lo0, r0_deg=None, taper=None, track_deg=None):
        """A copy of this environment whose steering winds have the storm's own
        circulation taken out, frame by frame, about the centres follow_vortex finds. A
        frame with nothing coherent is left as it is. Everything but u and v is shared
        with the original, by reference.

        The cleaned copy carries .vortex_track = [(t_h, lat, lon, zeta) or None per frame].
        Cached per (seed rounded to 0.1 deg, parameters): the replay harness re-runs many
        variants on one environment."""
        r0 = VORTEX_R0_DEG if r0_deg is None else float(r0_deg)
        tp = VORTEX_TAPER_FRAC if taper is None else float(taper)
        key = (round(float(la0), 1), round(float(lo0), 1), r0, tp, track_deg)
        cache = getattr(self, '_devortex_cache', None)
        if cache is None:
            cache = self._devortex_cache = {}
        if key in cache:
            return cache[key]

        a = 6.371e6
        dlat = abs(float(self.lat[1] - self.lat[0]))
        dlon = abs(float(self.lon[1] - self.lon[0]))
        LO, LA = np.meshgrid(self.lon, self.lat)
        u_new = {l: np.array(f, dtype=float, copy=True) for l, f in self.u.items()}
        v_new = {l: np.array(f, dtype=float, copy=True) for l, f in self.v.items()}
        track = self.follow_vortex(la0, lo0, track_deg=track_deg)
        for k, hit in enumerate(track):
            if hit is None:
                continue
            _t, cla, clo, zmax = hit
            ccl = max(0.2, math.cos(math.radians(cla)))
            x = a * ccl * np.radians(LO - clo)             # tangent plane about the centre
            y = a * np.radians(LA - cla)
            rdeg = np.hypot(LA - cla, (LO - clo) * ccl)
            m = np.clip((r0 - rdeg) / max(r0 * tp, 1e-6), 0.0, 1.0)
            m = 0.5 - 0.5 * np.cos(np.pi * m)              # 1 inside, cosine to 0 at R0
            src = m > 0.0
            if not src.any():
                continue
            area = (a * math.radians(dlat)) * (a * np.cos(np.radians(LA[src])) * math.radians(dlon))
            # targets: every other grid point out to R0 + 9 deg, then bilinear back to the
            # native grid -- the induced wind is smooth where any steering ring samples it
            reach = r0 + 9.0
            ii = np.where(np.abs(self.lat - cla) <= reach)[0]
            jj = np.where(np.abs(self.lon - clo) * ccl <= reach)[0]
            if ii.size < 4 or jj.size < 4:
                continue
            it, jt = ii[::2], jj[::2]
            if it[-1] != ii[-1]:
                it = np.append(it, ii[-1])
            if jt[-1] != jj[-1]:
                jt = np.append(jt, jj[-1])
            xt, yt = x[np.ix_(it, jt)].ravel(), y[np.ix_(it, jt)].ravel()
            dx = xt[:, None] - x[src][None, :]
            dy = yt[:, None] - y[src][None, :]
            r2 = dx * dx + dy * dy + (0.5 * a * math.radians(dlat)) ** 2
            kx, ky = dx / r2, dy / r2
            del dx, dy, r2
            for lev in self.u:
                zeta, delta = self._vort_div(self.u[lev][k], self.v[lev][k])
                gz = (zeta[src] * m[src] * area) / (2.0 * math.pi)
                gd = (delta[src] * m[src] * area) / (2.0 * math.pi)
                ui = (-(ky @ gz) + (kx @ gd)).reshape(it.size, jt.size)
                vi = ((kx @ gz) + (ky @ gd)).reshape(it.size, jt.size)
                # bilinear from the stride-2 target mesh back onto the native sub-box
                fi = np.interp(ii, it, np.arange(it.size))
                fj = np.interp(jj, jt, np.arange(jt.size))
                i0 = np.clip(np.floor(fi).astype(int), 0, it.size - 2)
                j0 = np.clip(np.floor(fj).astype(int), 0, jt.size - 2)
                wy = (fi - i0)[:, None]
                wx = (fj - j0)[None, :]
                def _up(f):
                    return (f[np.ix_(i0, j0)] * (1 - wy) * (1 - wx) + f[np.ix_(i0 + 1, j0)] * wy * (1 - wx)
                            + f[np.ix_(i0, j0 + 1)] * (1 - wy) * wx + f[np.ix_(i0 + 1, j0 + 1)] * wy * wx)
                u_new[lev][k][np.ix_(ii, jj)] -= _up(ui)
                v_new[lev][k][np.ix_(ii, jj)] -= _up(vi)

        out = Environment(self.t, self.lat, self.lon, u_new, v_new, self.rh600, self.sst_c, self.land)
        for extra in ('rh700', 'rh500', 'rh300', 'cycle'):
            if hasattr(self, extra):
                setattr(out, extra, getattr(self, extra))
        out.vortex_track = track
        cache[key] = out
        return out

    def disk_mean_static(self, fld2d, la, lo, r_nm, naz=12, nr=3):
        las, los = self._ring_pts(la, lo, r_nm / nr, r_nm, naz, nr)
        vals = np.concatenate([[self._sp(fld2d, la, lo)], np.atleast_1d(self._sp(fld2d, las, los))])
        return float(np.nanmean(vals))

    def is_land(self, la, lo):
        return self._sp(self.land.astype(float), la, lo) >= 0.5

    # -- loader: NOMADS GRIB FILTER (OpenDAP was retired by SCN 25-81, eff. 2026-02-23) ----
    # One small subsetted GRIB2 per forecast hour via filter_gfs_0p25.pl: UGRD/VGRD on the
    # steering levels, RH (600 mb comes along with the shared level list), surface TMP (the
    # GFS SST analysis over ocean) and LAND, all clipped to a box around the storm. Frames
    # every 12 h (the classic BAM cadence) keep it to 11 polite requests; Environment.sample
    # interpolates linearly between frames. Decoded with cfgrib (already in the FrostByte venv).
    GRIB_STEP_H = 12
    THROTTLE_COOLDOWN_S = 60   # quiet time that lets NOMADS' rolling rate window clear
    _FILTER = "https://nomads.ncep.noaa.gov/cgi-bin/filter_gfs_0p25.pl"

    @classmethod
    def from_gfs(cls, center_lat, center_lon, half_deg=27.5, max_lookback_cycles=4,
                 storm_id=None, cycle=None):
        import requests, tempfile, os
        levs = sorted(set(STEER_LEVELS) | {600, 700})
        lev_q = "".join(f"&lev_{l}_mb=on" for l in levs) + "&lev_surface=on"
        var_q = "&var_UGRD=on&var_VGRD=on&var_RH=on&var_TMP=on&var_LAND=on"
        lo0 = max(0.0, (center_lon % 360.0) - half_deg)
        lo1 = min(359.75, (center_lon % 360.0) + half_deg)
        la0, la1 = max(-85.0, center_lat - half_deg), min(85.0, center_lat + half_deg)
        box_q = f"&subregion=&leftlon={lo0:.2f}&rightlon={lo1:.2f}&toplat={la1:.2f}&bottomlat={la0:.2f}"
        hdrs = {'User-Agent': 'FrostByte-FBYT/1.0'}

        class _Throttled(Exception):
            """NOMADS grib-filter is refusing us (403/429/5xx or an HTML error page) --
            this is NOT missing data. Distinct from 'not posted' so we stop walking
            cycles and hammering the block, and log the truth instead of 'not posted'."""

        def _one(cyc, fhr):
            q = (f"?dir=%2Fgfs.{cyc:%Y%m%d}%2F{cyc:%H}%2Fatmos"
                 f"&file=gfs.t{cyc:%H}z.pgrb2.0p25.f{fhr:03d}{var_q}{lev_q}{box_q}")
            # allow_redirects=False is CRITICAL: when NOMADS rate-limits a heavy request it
            # answers 302 -> a ~700 B HTML holding page. requests would FOLLOW that silently and
            # _one would then see a short/HTML body and mislabel the frame 'not posted' -- the
            # 'can't find the GFS that was there 2 s ago' bug. A lighter/later request returns
            # the real GRIB, so a 302 means "back off and retry", not "missing".
            r = requests.get(cls._FILTER + q, headers=hdrs, timeout=45, allow_redirects=False)
            # Throttle / redirect / server-side / HTML error page -> the endpoint is refusing us,
            # the data is (almost certainly) there. Raise so the caller backs off and retries.
            if 300 <= r.status_code < 400:
                raise _Throttled(f"HTTP {r.status_code} redirect (rate-limit holding page)")
            if r.status_code in (403, 429) or r.status_code >= 500:
                raise _Throttled(f"HTTP {r.status_code}")
            if r.status_code == 200 and r.content[:1] == b'<':
                raise _Throttled("HTTP 200 HTML error page")
            # Genuinely absent / malformed subset -> not posted.
            if r.status_code != 200 or len(r.content) < 5000:
                return None
            tf = tempfile.NamedTemporaryFile(suffix='.grib2', delete=False)
            tf.write(r.content); tf.close()
            try:
                import xarray as xr
                _kw = dict(engine='cfgrib')
                dsp = xr.open_dataset(tf.name, **_kw, backend_kwargs=dict(
                    indexpath='', filter_by_keys={'typeOfLevel': 'isobaricInhPa'}))
                dss = xr.open_dataset(tf.name, **_kw, backend_kwargs=dict(
                    indexpath='', filter_by_keys={'typeOfLevel': 'surface'}))
                out = {'lat': dsp['latitude'].values, 'lon': dsp['longitude'].values,
                       'u': {int(l): dsp['u'].sel(isobaricInhPa=l).values for l in STEER_LEVELS},
                       'v': {int(l): dsp['v'].sel(isobaricInhPa=l).values for l in STEER_LEVELS},
                       'rh600': dsp['r'].sel(isobaricInhPa=600).values,
                       'rh700': dsp['r'].sel(isobaricInhPa=700).values,
                       'rh500': dsp['r'].sel(isobaricInhPa=500).values,
                       'rh300': dsp['r'].sel(isobaricInhPa=300).values,
                       'tsfc': dss['t'].values, 'lsm': dss['lsm'].values}
                dsp.close(); dss.close()
                return out
            finally:
                try: os.unlink(tf.name)
                except Exception: pass

        def _one_resilient(cyc, fhr, tries=5):
            """NOMADS grib-filter is flaky under load: a heavy multi-level subregion request
            (10 levels x 5 vars) often comes back truncated/short (-> _one returns None) or
            429 EVEN WHEN THE DATA IS THERE -- FBYT-ens pulls the same cycle's f000 seconds
            later. Retry with backoff before believing a frame is missing; only bail on a
            PERSISTENT throttle. This is the fix for 'can't find the GFS that was there 2s ago'."""
            thr = None
            for k in range(tries):
                try:
                    fr = _one(cyc, fhr)
                    if fr is not None:
                        return fr
                except _Throttled as e:
                    thr = e
                except requests.exceptions.RequestException as e:
                    thr = _Throttled(f"{type(e).__name__}")   # timeout/conn reset -> transient
                if k < tries - 1:
                    time.sleep(2.0 + 2.0 * k)                  # 2,4,6,8s backoff spans NOMADS window
            if thr is not None:
                raise thr            # persistent throttle/timeout -> caller bails the run
            return None              # genuinely absent after retries -> walk to an older cycle

        if cycle is not None:
            # Replay / hindcast mode (fbyt_replay.py): fetch EXACTLY this past cycle --
            # NOMADS keeps ~10 days of gfs.YYYYMMDD dirs -- and never walk to a different
            # one, so a rerun scores the same atmosphere the live run saw.
            cyc = (cycle if isinstance(cycle, datetime) else
                   datetime.strptime(str(cycle), '%Y%m%d%H').replace(tzinfo=timezone.utc))
            max_lookback_cycles = 1
        else:
            now = datetime.now(timezone.utc)
            cyc = (now - timedelta(hours=4)).replace(minute=0, second=0, microsecond=0)
            cyc = cyc.replace(hour=(cyc.hour // 6) * 6)
        _back = 0
        _cooldowns_left = 1     # one quiet wait-out of the NOMADS rate window per call
        while _back < max_lookback_cycles:
            try:
                print(f"[DEBUG] FBYT: probing GFS {cyc:%Y%m%d/%Hz} via grib filter "
                      f"(f{FCST_HOURS:03d} first)...")
                if _one_resilient(cyc, FCST_HOURS, tries=3) is None:   # cheap completeness probe
                    raise RuntimeError(f"f{FCST_HOURS:03d} not posted")
                fhrs = list(range(0, FCST_HOURS + 1, cls.GRIB_STEP_H))
                frames = []
                for fh in fhrs:
                    fr = _one_resilient(cyc, fh)
                    if fr is None:
                        raise RuntimeError(f"f{fh:03d} fetch failed")
                    frames.append(fr)
                    time.sleep(1.5)                          # pace per NOMADS scripting guidance
                lat_g, lon_g = frames[0]['lat'], frames[0]['lon']
                flip = bool(len(lat_g) > 1 and lat_g[0] > lat_g[-1])   # GRIB lats run N->S
                def _fx(a): return a[::-1] if flip else a
                u = {l: np.stack([_fx(f['u'][l]) for f in frames]) for l in STEER_LEVELS}
                v = {l: np.stack([_fx(f['v'][l]) for f in frames]) for l in STEER_LEVELS}
                rh600 = np.stack([_fx(f['rh600']) for f in frames])
                try:
                    rh700 = np.stack([_fx(f['rh700']) for f in frames])
                except Exception:
                    rh700 = None
                try:
                    rh500 = np.stack([_fx(f['rh500']) for f in frames])
                    rh300 = np.stack([_fx(f['rh300']) for f in frames])
                except Exception:
                    rh500 = rh300 = None
                land = _fx(frames[0]['lsm']) >= 0.5
                sst = np.where(land, np.nan, _fx(frames[0]['tsfc']) - 273.15)
                env = cls(np.asarray(fhrs, float), _fx(lat_g), lon_g, u, v, rh600, sst, land)
                if rh700 is not None:
                    env.rh700 = rh700   # 2nd moisture level for the FBY2 dry-air check
                if rh500 is not None:
                    env.rh500 = rh500   # vertical probe: where does the WV dry slot live?
                    env.rh300 = rh300
                env.cycle = cyc
                print(f"[DEBUG] FBYT: GFS {cyc:%Y%m%d/%Hz} loaded via grib filter -- "
                      f"{len(fhrs)} frames, {len(env.lat)}x{len(env.lon)} grid.")
                # --- Optional: sharpen the dry-air field with HAFS-A storm-nest RH -------
                # GFS 0.25deg RH smooths away dry intrusions WV imagery shows; HAFS-A's
                # ~2km nest resolves them. Overwrites env.rh600/rh700 where the nest covers,
                # keeps GFS elsewhere. Track/steering unchanged (GFS-driven); only moisture
                # sharpens. Set env.hafs_moisture=False (or delete the import) to disable.
                if storm_id and getattr(cls, 'USE_HAFS_MOISTURE', True):
                    try:
                        from hafs_moisture import apply_hafs_rh
                        _dtg = getattr(env, 'cycle', None)
                        _dtg = f"{_dtg:%Y%m%d%H}" if _dtg is not None else None
                        apply_hafs_rh(env, storm_id, _dtg, fhrs)
                    except ImportError:
                        pass  # module not present -> silently keep GFS RH
                    except Exception as _hm:
                        print(f"[DEBUG] HAFS-moisture hook failed ({type(_hm).__name__}); "
                              f"FBY2 keeps GFS RH.")
                return env
            except _Throttled as e:
                # NOMADS is blocking us, not missing data. Walking older cycles just
                # hammers the block (they're all "unavailable" for the same reason),
                # and every request inside the window EXTENDS it -- the only cure is
                # silence. Go quiet once for the length of the rolling rate window and
                # retry this same cycle; a second throttle means the block outlives a
                # full window, so bail cleanly (self-heals next run).
                if _cooldowns_left:
                    _cooldowns_left -= 1
                    print(f"[DEBUG] FBYT: GFS grib filter is throttling us ({e}); "
                          f"NOT a missing cycle. Going quiet {cls.THROTTLE_COOLDOWN_S}s "
                          f"to let the rate window clear, then retrying {cyc:%Y%m%d/%Hz}...")
                    time.sleep(cls.THROTTLE_COOLDOWN_S)
                    continue
                print(f"[DEBUG] FBYT: still throttled after a {cls.THROTTLE_COOLDOWN_S}s "
                      f"cooldown ({e}); skipping FBYT this run (self-heals next run).")
                return None
            except Exception as e:
                print(f"[DEBUG] FBYT: cycle {cyc:%Y%m%d/%Hz} unusable ({e}); trying older.")
                cyc -= timedelta(hours=6)
                _back += 1
        print(f"[DEBUG] FBYT: no complete GFS cycle after {max_lookback_cycles} cycles x retries "
              "(newest cycle's long f-hrs not posted yet AND older cycles' frames kept failing "
              "-- likely NOMADS load; self-heals next run).")
        return None

    # Back-compat alias (the OpenDAP loader this replaced; see SCN 25-81).
    from_gfs_opendap = from_gfs


# ================================== PHYSICS ====================================
def _guarded_annulus(env, t_h, la, lo, ann):
    """Widen a tight steering ring back toward stock once the integrated center has
    drifted off the environment's OWN resolved vortex.

    The class-conditional ring assumes the sampling center sits on that vortex, so the
    ring's near edge clears it and the vortex's rotational flow cancels in the azimuthal
    mean. Nothing enforces that. The integrated center is a beta-advection estimate and the
    resolved vortex is the host model's, so they separate with lead time -- 163 nm by tau 48
    on EP07 Genevieve against a 120-nm inner edge. Past that point the ring's near side is
    INSIDE the resolved circulation, its rotational flow no longer cancels, and because the
    relative geometry rotates as the center orbits the vortex, the spurious residual rotates
    with it. That is a positive feedback (error -> deeper clipping -> more error) and it is
    what bent FBYT 62 deg left of the stock ring at tau 48 and drew an outright LOOP in
    FBYT-e once separation reached 152 nm.

    Blends by RADIUS rather than averaging two annulus means: one sampling pass instead of
    two, and the steering stays continuous in separation. A hard switch would kink the
    track on its own, which is the failure mode we are here to remove.

    No-ops when the class ring is already the stock ring (weak class, or
    ANNULUS_NM_BY_CLASS = None), so the pre-2026-07-26 configuration is untouched.
    """
    r_in, r_out = ann
    if not VORTEX_GUARD or (r_in, r_out) == tuple(ANNULUS_NM):
        return ann
    vla, vlo, zeta = env.resolved_vortex(t_h, la, lo)
    if not math.isfinite(vla) or abs(zeta) < VORTEX_MIN_ZETA:
        return ann                      # no coherent vortex -> nothing to contaminate it
    sep = math.hypot((vla - la) * 60.0,
                     (vlo - lo) * 60.0 * max(0.2, math.cos(math.radians(la))))
    w = ((sep / max(r_in, 1e-6) - GUARD_CLEAR_FRAC)
         / max(GUARD_FULL_FRAC - GUARD_CLEAR_FRAC, 1e-6))
    w = min(1.0, max(0.0, w))
    if w <= 0.0:
        return ann
    return (r_in + w * (ANNULUS_NM[0] - r_in), r_out + w * (ANNULUS_NM[1] - r_out))


_DEPTH_OF_CLASS = {'weak': 0.0, 'mid': 0.5, 'deep': 1.0}


def _blend_weights(d):
    """Column weights at a continuous steering depth d in [0,1], where 0/0.5/1 reproduce
    the weak/mid/deep profiles EXACTLY. Linear between the neighbours, so the classes stay
    the anchors and the regime term below just slides between them."""
    d = float(np.clip(d, 0.0, 1.0))
    if d <= 0.5:
        a, b, f = STEER_WEIGHTS['weak'], STEER_WEIGHTS['mid'], d / 0.5
    else:
        a, b, f = STEER_WEIGHTS['mid'], STEER_WEIGHTS['deep'], (d - 0.5) / 0.5
    return tuple(x + f * (y - x) for x, y in zip(a, b))


def _regime_depth_shift(env, t_h, la, lo, ann):
    """How much DEEPER (+) or SHALLOWER (-) than the intensity class this synoptic regime
    wants, in units of the 0..1 depth coordinate.

    The intensity class alone (Velden & Leslie) says how deep a vortex of a given strength
    is steered, but not whether there is anything up there to steer it. The predictor is
    the upper column's share of the total annulus flow:

        r = |V(250,200)| / (|V(850,700)| + |V(250,200)|)

    r near 0 is a storm under a ridge/col aloft -- the deep weights are then sampling a
    near-calm layer and mostly inject noise, so pull shallower. r large is a jet/trough
    interaction, where the upper flow genuinely does the steering, so push deeper.

    Returns 0.0 when STEER_REGIME is off or the sample is unusable, which makes the whole
    feature an exact no-op against the pre-2026-07-31 class lookup."""
    if not STEER_REGIME:
        return 0.0
    try:
        def _spd(levs):
            u = sum(env.annulus_mean(env.u[l], t_h, la, lo, *ann) for l in levs)
            v = sum(env.annulus_mean(env.v[l], t_h, la, lo, *ann) for l in levs)
            return math.hypot(u, v) / len(levs)
        lo_s, hi_s = _spd((850, 700)), _spd((250, 200))
    except Exception:
        return 0.0
    if not (np.isfinite(lo_s) and np.isfinite(hi_s)) or (lo_s + hi_s) < 1e-6:
        return 0.0
    r = hi_s / (lo_s + hi_s)
    shift = float(np.clip(STEER_REGIME_GAIN * (r - STEER_REGIME_REF),
                          -STEER_REGIME_MAX, STEER_REGIME_MAX))
    if STEER_REGIME_SHALLOW_ONLY and shift > 0.0:
        return 0.0                  # regime says deeper -> decline, hold the class default
    return shift


def _steering_kt(env, t_h, la, lo, vmax_kt):
    cls_ = 'weak' if vmax_kt < 50 else ('mid' if vmax_kt <= 90 else 'deep')
    ann = _guarded_annulus(env, t_h, la, lo,
                           (ANNULUS_NM_BY_CLASS or {}).get(cls_, ANNULUS_NM))
    if STEER_REGIME:
        # Annulus class stays intensity-keyed (that is a vortex-contamination question,
        # not a steering-depth one); only the column weights follow the regime.
        w = _blend_weights(_DEPTH_OF_CLASS[cls_]
                           + _regime_depth_shift(env, t_h, la, lo, ann))
    else:
        w = STEER_WEIGHTS[cls_]
    us = vs = 0.0
    for wi, lev in zip(w, STEER_LEVELS):
        if wi <= 0:
            continue
        us += wi * env.annulus_mean(env.u[lev], t_h, la, lo, *ann)
        vs += wi * env.annulus_mean(env.v[lev], t_h, la, lo, *ann)
    return us * 1.94384, vs * 1.94384          # m/s -> kt


def _beta_drift_kt(la, v_kt=None):
    s = math.sqrt(max(math.cos(math.radians(la)), 0.30) / math.cos(math.radians(20.0)))
    if v_kt is not None and BETA_MIN_FRAC < 1.0:
        # gyres scale with the vortex: a 30-kt system drifts a fraction of a mature TC's rate
        s *= float(np.clip(v_kt / BETA_V_REF_KT, BETA_MIN_FRAC, 1.0))
    th = math.radians(BETA_DRIFT_DIR)
    return BETA_DRIFT_KT * s * math.sin(th), BETA_DRIFT_KT * s * math.cos(th)   # (u,v) kt


def motion_from_fixes(times, lats, lons):
    """Observed storm motion (u, v) kt for init['motion_kt'], from a run of position fixes
    (the b-deck as the caller already holds it): newest fix against the one ~12 h before
    it, else ~6 h. None when there is no usable pair -- a first advisory, a gap, or a
    relocation jump (> 40 kt) -- and run_model then simply runs unblended."""
    try:
        n = len(times)
        if n < 2:
            return None
        t1, la1, lo1 = times[-1], float(lats[-1]), float(lons[-1])
        best = None
        for want, tol in ((12.0, 3.0), (6.0, 1.5)):
            for k in range(n - 2, -1, -1):
                d = t1 - times[k]
                age = d.total_seconds() / 3600.0 if hasattr(d, 'total_seconds') \
                    else float(d / np.timedelta64(1, 'h'))
                if age > want + tol:
                    break
                if abs(age - want) <= tol and (best is None or abs(age - want) < abs(best[0] - want)):
                    best = (age, float(lats[k]), float(lons[k]))
            if best is not None:
                break
        if best is None or not all(np.isfinite([la1, lo1, best[1], best[2]])):
            return None
        age, la0, lo0 = best
        dlon = (lo1 - lo0 + 180.0) % 360.0 - 180.0
        u = dlon * 60.0 * math.cos(math.radians(0.5 * (la0 + la1))) / age
        v = (la1 - la0) * 60.0 / age
        return (u, v) if math.hypot(u, v) <= 40.0 else None
    except Exception:
        return None


def _advect(la, lo, u_kt, v_kt, dt_h):
    dla = v_kt * dt_h / 60.0
    dlo = u_kt * dt_h / 60.0 / max(0.2, math.cos(math.radians(la)))
    return la + dla, lo + dlo


def _shear_kt(env, t_h, la, lo):
    du = (env.annulus_mean(env.u[200], t_h, la, lo, 0.0, 270.0)
          - env.annulus_mean(env.u[850], t_h, la, lo, 0.0, 270.0))
    dv = (env.annulus_mean(env.v[200], t_h, la, lo, 0.0, 270.0)
          - env.annulus_mean(env.v[850], t_h, la, lo, 0.0, 270.0))
    return math.hypot(du, dv) * 1.94384


def _shear_vec_kt(env, t_h, la, lo):
    """Deep-layer shear VECTOR (u,v) in kt -- direction matters for the dry-air upgrade:
    dry air ventilates a TC most effectively when it enters from the upshear side."""
    du = (env.annulus_mean(env.u[200], t_h, la, lo, 0.0, 270.0)
          - env.annulus_mean(env.u[850], t_h, la, lo, 0.0, 270.0))
    dv = (env.annulus_mean(env.v[200], t_h, la, lo, 0.0, 270.0)
          - env.annulus_mean(env.v[850], t_h, la, lo, 0.0, 270.0))
    return du * 1.94384, dv * 1.94384


def _rh_quadrant_min(env, fld3d, t_h, la, lo, r0_nm, r1_nm, upshear_uv=None):
    """RH sampled in four 90-deg sectors of the mid-level annulus, returning
    (annulus_mean, driest_quadrant, upshear_quadrant). The annulus mean is what the
    baseline FBYT uses; the driest/upshear values are what an asymmetric dry-air
    intrusion actually looks like -- a value the azimuthal mean structurally hides.
    upshear_uv is the shear vector (u,v); the upshear direction is OPPOSITE it (where
    the storm's own convection can't replenish moisture)."""
    coslat = max(0.2, math.cos(math.radians(la)))
    r_mid = 0.5 * (r0_nm + r1_nm)
    # centre azimuth of each quadrant (math convention: 0=E, 90=N)
    quad_means = []
    for q_center in (45, 135, 225, 315):
        azs = np.deg2rad(np.linspace(q_center - 45, q_center + 45, 7))
        rs = np.linspace(r0_nm, r1_nm, 3)[:, None]
        dla = (rs / 60.0) * np.sin(azs)[None, :]
        dlo = (rs / 60.0) * np.cos(azs)[None, :] / coslat
        vals = env.sample(fld3d, t_h, (la + dla).ravel(), (lo + dlo).ravel())
        with np.errstate(invalid='ignore'):
            _qm = np.nanmean(vals) if np.any(np.isfinite(vals)) else np.nan
        quad_means.append((q_center, float(_qm)))
    ann_mean = float(np.nanmean([m for _, m in quad_means]))
    driest = min(m for _, m in quad_means)
    upshear = None
    if upshear_uv is not None:
        su, sv = upshear_uv
        if math.hypot(su, sv) > 1e-6:
            up_az = math.degrees(math.atan2(-sv, -su)) % 360.0   # opposite the shear vector
            upshear = min(quad_means, key=lambda qm: abs(((qm[0] - up_az + 180) % 360) - 180))[1]
    return ann_mean, driest, (upshear if upshear is not None else driest)


def mpi_coeffs_for_basin(storm_id):
    """(A,B,C) for the SST->MPI curve. Atlantic / E+C Pacific get the cooler fit; WPac
    (and IO/SH, which also host very intense TCs over huge warm pools) keep the hot one.
    Unknown/blank storm_id -> hot default (byte-identical to pre-basin-tuning behavior)."""
    return (MPI_ATL_A, MPI_ATL_B, MPI_ATL_C) \
        if (storm_id or '')[:2].upper() in ('AL', 'EP', 'CP') \
        else (MPI_A, MPI_B, MPI_C)


def _mpi_kt(sst_c, coeffs=None):
    A, B, C = coeffs if coeffs is not None else (MPI_A, MPI_B, MPI_C)
    if not np.isfinite(sst_c):
        return MPI_MIN_KT
    return float(np.clip(A + B * math.exp(C * (sst_c - 30.0)), MPI_MIN_KT, MPI_MAX_KT))


def _spinup_gain(v_kt):
    """Organization gate on the UPWARD relaxation rate, in [SPINUP_FLOOR, 1]. Linear in V
    from the floor at invest strength (SPINUP_V0_KT) to 1.0 once the storm is a coherent
    vortex (SPINUP_V1_KT). Turns the front-loaded relaxation into a realistic slow-then-
    accelerating spin-up so a weak invest can't relax toward MPI at an organized storm's
    rate. (Weakening is unaffected -- this only scales the strengthening branch.)"""
    f = (v_kt - SPINUP_V0_KT) / max(SPINUP_V1_KT - SPINUP_V0_KT, 1e-6)
    return float(np.clip(SPINUP_FLOOR + (1.0 - SPINUP_FLOOR) * f, SPINUP_FLOOR, 1.0))


def _trend_gate_w(mag_kt24):
    """Round-9 gate weight in [0,1] for an observed-trend magnitude: 0 at/below
    TREND_DEAD_KT24, 1 at/above TREND_FULL_KT24, linear ramp between. The default
    deadband of 0 reduces to the original clip(|trend|/FULL, 0, 1) ramp."""
    span = max(TREND_FULL_KT24 - TREND_DEAD_KT24, 1e-6)
    return min(max((mag_kt24 - TREND_DEAD_KT24) / span, 0.0), 1.0)


def _shear_factor(shr_kt, v_kt, weak_mult=None):
    """Multiplicative shear brake on the target intensity, in [floor, 1].
    Nonlinear in shear and scaled by storm strength: a weak/forming vortex loses more of its
    ceiling per kt of shear than a mature one. The strength multiplier was softened alongside
    the knee/scale (see the SHEAR_* block) -- the old 1.7-0.007V (1.53x at 25 kt) inflated a
    routine 15 kt of shear into an effective ~23 kt and drove the ceiling to the floor, killing
    development the rest of the guidance carried through. Now ~1.23x at 25 kt, ~0.95x at 120.
    weak_mult=(A, B, MIN, FLOOR) overrides the strength-multiplier params for one
    evaluation (the trend gate's relief endpoint); None = the module knobs."""
    if weak_mult is None:
        a, b, mn, fl = (SHEAR_WEAK_MULT_A, SHEAR_WEAK_MULT_B,
                        SHEAR_MULT_MIN, SHEAR_FACTOR_FLOOR)
    else:
        a, b, mn, fl = weak_mult
    mult = float(np.clip(a - b * v_kt, mn, a))   # dflt: V=25->1.23, V=120->clip 0.85
    se = max(shr_kt * mult - SHEAR_KNEE_KT, 0.0)
    return float(np.clip(1.0 - (se / SHEAR_SCALE_KT) ** SHEAR_EXP, fl, 1.0))


def _ri_cap_kt_day(v_kt):
    """Max physically-plausible intensification rate (kt/day) at current intensity:
    genesis pace for a seedling, ramping to RI pace for an organized core."""
    ramp = RI_CAP_BASE_KT_D + RI_CAP_SLOPE_PER_KT * max(v_kt - SPINUP_V0_KT, 0.0)
    return float(np.clip(ramp, RI_CAP_BASE_KT_D, RI_CAP_MAX_KT_D))


_LIVE = object()        # 'use the module's current value' (None has a meaning of its own)


def intensity_cal_weak_factor(v0_kt, basin, weak=_LIVE):
    """The weak-system multiplier on the calibration gain (see INTENSITY_CAL_WEAK): k for a
    listed basin at V0 <= v_lo, rising linearly to 1 at V0 >= v_hi; 1 for every other basin,
    for an unknown one, and when weak is None."""
    w = INTENSITY_CAL_WEAK if weak is _LIVE else weak
    if not w or v0_kt is None or not basin:
        return 1.0
    k = w['k'].get(str(basin)[:2].upper())
    if k is None:
        return 1.0
    wk = 1.0 - float(np.clip((float(v0_kt) - w['v_lo']) / max(w['v_hi'] - w['v_lo'], 1e-6), 0.0, 1.0))
    return 1.0 - wk * (1.0 - float(k))


def intensity_cal_gain(t_h, a0=None, a1=None, v0_kt=None, basin=None, weak=_LIVE):
    """Fraction of the raw forecast CHANGE that verifies at lead t_h (see INTENSITY_CAL).
    Linear in lead, held to [0, 1]: the fit never supports amplifying the model. Given the
    initial intensity and the basin, times the weak-system factor."""
    a0 = INTENSITY_CAL_A0 if a0 is None else a0
    a1 = INTENSITY_CAL_A1 if a1 is None else a1
    return float(np.clip(a0 + a1 * t_h / 120.0, 0.0, 1.0)) * intensity_cal_weak_factor(v0_kt, basin, weak)


def _calibrated_kt(v0_kt, v_raw_kt, t_h, basin=None):
    """The emitted intensity for a raw integrator value at lead t_h."""
    if not INTENSITY_CAL:
        return v_raw_kt
    g = intensity_cal_gain(t_h, v0_kt=v0_kt, basin=basin)
    return max(v0_kt + g * (v_raw_kt - v0_kt), V_FLOOR_KT)


def _fmt_lon(lo):
    """Hemisphere-aware lon for DEBUG lines ('121.6W', not '-121.6E')."""
    e = lo % 360.0
    return f"{e:.1f}E" if e <= 180.0 else f"{360.0 - e:.1f}W"


def _ah_mslp(v_kt):
    """Inverse Atkinson-Holliday: the same wind-pressure relationship the rest of
    tropical_wpac.py leans on, so FBYT's MSLP is consistent with the house blend."""
    return max(870.0, 1010.0 - (max(v_kt, 1.0) / 6.7) ** (1.0 / 0.644))


def _cycle_lag_h(env, init):
    """Hours the forecast init lags the environment's cycle; 0.0 when either is unknown
    or the pairing is garbage (negative, or more than two days)."""
    try:
        cyc = getattr(env, 'cycle', None)
        if cyc is None or not init.get('dtg'):
            return 0.0
        idt = datetime.strptime(str(init['dtg']), '%Y%m%d%H').replace(tzinfo=timezone.utc)
        if isinstance(cyc, str):
            cyc = datetime.strptime(cyc, '%Y%m%d%H')
        if cyc.tzinfo is None:
            cyc = cyc.replace(tzinfo=timezone.utc)
        lag = (idt - cyc).total_seconds() / 3600.0
        return lag if 0.0 <= lag <= 48.0 else 0.0
    except Exception:
        return 0.0


def _follow_table(env, la0, lo0):
    """(t_h, lat, lon-unwrapped) arrays of the host vortex for VORTEX_FOLLOW: the frames
    found contiguously from the first, cut at the first implausibly fast hop. None when
    there are fewer than two."""
    trk = env.follow_vortex(la0, lo0)
    pts = []
    for hit in trk:
        if hit is None:
            break
        pts.append(hit)
    if len(pts) < 2:
        return None
    T = np.array([q[0] for q in pts], float)
    LA = np.array([q[1] for q in pts], float)
    LO = np.degrees(np.unwrap(np.radians([q[2] for q in pts])))
    keep = 1
    for k in range(1, len(T)):
        dt = max(T[k] - T[k - 1], 1e-6)
        cl = max(0.2, math.cos(math.radians(0.5 * (LA[k] + LA[k - 1]))))
        spd = math.hypot((LO[k] - LO[k - 1]) * 60.0 * cl, (LA[k] - LA[k - 1]) * 60.0) / dt
        if spd > VORTEX_FOLLOW_MAX_KT:
            break
        keep = k + 1
    return (T[:keep], LA[:keep], LO[:keep]) if keep >= 2 else None


def run_model(env, init, verbose=True, dry_air_aware=False, mpi_coeffs=None,
              env_lag_h=0.0, steer_v=None, follow=None, follow_intensity=None, basin=None):
    """Integrate track + intensity. init = {'lat','lon','vmax'} (+optional 'mslp','dtg').
    Returns dict of 6-hourly arrays: fhr, lat, lon, vmax, mslp.
    dry_air_aware=True enables the FBY2 upgrade: the moisture predictor sees the
    upshear/driest quadrant instead of only the annulus mean, so asymmetric dry-air
    intrusion (invisible to the azimuthal mean) can suppress intensity.
    mpi_coeffs=(A,B,C) selects the SST->MPI curve (see mpi_coeffs_for_basin); None keeps
    the WPac-hot default. The UPWARD relaxation rate is always organization-gated
    (SPINUP_*) and hard rate-capped (RI_CAP_*), so a weak invest cannot balloon toward MPI.

    env_lag_h -- READ THIS BEFORE "FIXING" THE DEFAULT (2026-09-18). 96% of live runs
    integrate the GFS cycle six hours BEFORE init (the newer one has not posted yet) and,
    at the default 0, sample it unshifted: the atmosphere is 6 h stale at every tau. That
    is wrong on its face and it is also the better model. Replayed on 108 cycles / 5
    storms, mean track error nm:      f024   f048   f072     f048 cross-track bias
        stale cycle, unshifted (live)  53.5   94.6  124.3          +14 nm
        stale cycle, time-aligned      71.6  132.6  178.1          +69 nm
        init's own cycle               73.2  136.0  185.1          (same family)
    Correctly-timed fields put the GFS's own vortex under the steering annulus, and the
    annulus mean then carries a right-of-track (poleward) push that no value of
    BETA_DRIFT_KT removes (+69 / +67 / +71 nm at beta 4.3 / 2.5 / 0). With the stale
    fields the GFS vortex trails ~60 nm behind the storm, and its outer circulation
    pushes LEFT of track, cancelling most of it. Aligning the clock alone makes the
    track 40% worse. (It does help intensity -- see below -- which no longer steers the
    decision now that INTENSITY_CAL exists.)
    CORRECTED LATER THE SAME DAY: this note used to say the real fix was to take the
    resolved vortex out of the steering flow. That was built (VORTEX_REMOVAL) and it is
    not: with the vortex gone and the clock aligned the track is WORSE still (133 nm at
    f048), because pure layer-mean steering is 3.4 kt off the vortex's true motion however
    it is weighted. The contamination was doing FBYT a favor. See VORTEX_REMOVAL and
    VORTEX_FOLLOW.

    Mechanically: hours the environment CYCLE lags the forecast INIT time. When the loader
    fell back to an older model run (GFS f120 not posted yet, ECMWF 00/12z-only...), the
    fields valid at wall-clock init+t live at frame lag+t, and sampling frame t instead
    phase-shifts the whole environmental evolution by the lag. DEFAULT 0 = legacy
    (unshifted) sampling: the AL02 Bertha stale-env A/B (fbyt_replay/lag experiment,
    20 cycles on C-6 environments) showed aligned sampling clearly HELPS intensity
    (19.5 -> 13.2 kt at 48 h) but HURT track on that storm (-35% at 48 h), so alignment
    stays opt-in until multi-storm evidence settles it. Pass 'auto' (or None) to derive
    the lag from env.cycle and init['dtg']; pass a number to force one. Sampling past
    the last frame clips to it -- with a 6-12 h lag the final taus reuse the f120
    fields, a far smaller error than shifting every tau.

    steer_v: optional per-step intensity trace (kt, one entry per DT_H step) to drive the
    TRACK terms -- the steering-depth class and the beta-drift V scaling -- instead of this
    run's own vmax. The returned dict carries its own trace under '_vsteer', so passing a
    baseline run's trace into a variant run (see FBY2_STEER_ON_BASELINE_V) holds the track
    physics fixed and isolates the intensity change. None = self-consistent (legacy).

    follow / follow_intensity: per-call overrides of VORTEX_FOLLOW (True / False) and
    VORTEX_FOLLOW_INTENSITY ('steer' / 'follow'); None takes the module value. An aid
    whose environment the follower was never validated on passes follow=False.

    basin: the storm id's two letters ('AL', 'EP', 'WP' ...), for the calibration's weak-
    system factor (INTENSITY_CAL_WEAK). None = no factor, the pre-2026-09-18-18Z output."""
    la, lo = float(init['lat']), float(init['lon'])
    V = max(float(init.get('vmax', 35.0)), V_FLOOR_KT)
    # Observed pre-init 24-h trend (kt/24h) for the round-9 gates; absent/garbage -> the
    # gates are inert and the integration is byte-identical to pre-round-9 output.
    try:
        trend = init.get('v_trend24')
        trend = float(trend) if trend is not None and np.isfinite(float(trend)) else None
    except (TypeError, ValueError):
        trend = None
    lag = None if isinstance(env_lag_h, str) else env_lag_h
    if lag is None:
        lag = 0.0
        try:
            cyc = getattr(env, 'cycle', None)
            if cyc is not None and init.get('dtg'):
                idt = datetime.strptime(str(init['dtg']), '%Y%m%d%H').replace(tzinfo=timezone.utc)
                if cyc.tzinfo is None:
                    cyc = cyc.replace(tzinfo=timezone.utc)
                lag = (idt - cyc).total_seconds() / 3600.0
                if not (0.0 <= lag <= 48.0):   # garbage dtg/cycle pairing -> don't shift
                    lag = 0.0
        except Exception:
            lag = 0.0
    if lag > 0:
        print(f"[DEBUG] FBYT: env cycle lags init by {lag:.0f} h -> "
              f"sampling fields at t+{lag:.0f} (time-aligned).")
    # Observed motion at init for the MOTION_BLEND relaxation; absent/garbage/implausible
    # (> 40 kt: a relocated invest, not a moving storm) -> the blend is inert.
    motion0 = None
    if MOTION_BLEND_W0 > 0.0:
        try:
            mu, mv = (float(x) for x in init.get('motion_kt'))
            if np.isfinite(mu) and np.isfinite(mv) and math.hypot(mu, mv) <= 40.0:
                motion0 = (mu, mv)
        except (TypeError, ValueError):
            motion0 = None
    # The TRACK steers on winds with the storm's own circulation taken out (VORTEX_REMOVAL);
    # shear, SST and moisture below keep reading the raw environment. Best-effort: any
    # failure in the removal falls back to the raw winds rather than costing the forecast.
    env_trk = env
    if VORTEX_REMOVAL:
        try:
            env_trk = env.devortexed(la, lo)
        except Exception as e:
            print(f"[DEBUG] FBYT: vortex removal failed ({type(e).__name__}: {e}); "
                  f"steering on the raw winds.")
    follow_lag, n_follow = 0.0, 0
    la_s, lo_s = la, lo    # legacy steering track (VORTEX_FOLLOW_INTENSITY == 'steer')
    want_follow = VORTEX_FOLLOW if follow is None else bool(follow)
    follow = None
    if want_follow:
        try:
            follow = _follow_table(env, la, lo)
            follow_lag = _cycle_lag_h(env, init)
        except Exception as e:
            print(f"[DEBUG] FBYT: vortex follower failed ({type(e).__name__}: {e}); "
                  f"steering the whole track.")
            follow = None
    split_env = follow is not None and (
        VORTEX_FOLLOW_INTENSITY if follow_intensity is None else follow_intensity) == 'steer'
    was_land = env.is_land(la, lo)
    V0 = V                 # the calibration shrinks the forecast CHANGE from this
    out = {'fhr': [0], 'lat': [la], 'lon': [lo], 'vmax': [round(V)], 'mslp': [round(_ah_mslp(V))],
           'vmax_raw': [round(V)]}
    vsteer = []            # this run's per-step steering intensity (see steer_v)
    t = 0.0
    while t < FCST_HOURS - 1e-6:
        # --- track: Heun / RK2 with steering + beta drift ------------------------
        # (env sampled at t+lag: fields at the wall-clock-correct valid time)
        # Vs is the intensity the TRACK terms see: this run's own V normally, or the
        # supplied baseline trace when a variant is being held to the same track physics.
        if steer_v is None or not len(steer_v):
            Vs = _calibrated_kt(V0, V, t, basin) if TRACK_V_CALIBRATED else V
        else:
            Vs = float(steer_v[min(len(vsteer), len(steer_v) - 1)])
        vsteer.append(V)
        def _steer_step(la_, lo_):
            u1, v1 = _steering_kt(env_trk, t + lag, la_, lo_, Vs)
            bu, bv = _beta_drift_kt(la_, Vs)
            la_p, lo_p = _advect(la_, lo_, u1 + bu, v1 + bv, DT_H)
            u2, v2 = _steering_kt(env_trk, t + lag + DT_H, la_p, lo_p, Vs)
            um_, vm_ = 0.5 * (u1 + u2) + bu, 0.5 * (v1 + v2) + bv
            if motion0 is not None:
                wm = MOTION_BLEND_W0 * math.exp(-(t + 0.5 * DT_H) / MOTION_BLEND_EFOLD_H)
                um_, vm_ = um_ + wm * (motion0[0] - um_), vm_ + wm * (motion0[1] - vm_)
            return _advect(la_, lo_, um_, vm_, DT_H) + (um_, vm_)

        la_n, lo_n, um, vm = _steer_step(la, lo)
        if follow is not None:
            te0, te1 = t + follow_lag, t + follow_lag + DT_H
            if te0 >= follow[0][0] - 1e-6 and te1 <= follow[0][-1] + 1e-6:
                # the host vortex's own displacement over this step, applied to OUR centre
                dla = float(np.interp(te1, follow[0], follow[1]) - np.interp(te0, follow[0], follow[1]))
                dlo = float(np.interp(te1, follow[0], follow[2]) - np.interp(te0, follow[0], follow[2]))
                la_n, lo_n = la + dla, lo + dlo
                um = dlo * 60.0 * max(0.2, math.cos(math.radians(la + 0.5 * dla))) / DT_H
                vm = dla * 60.0 / DT_H
                n_follow += 1
        # Where the intensity ODE reads its environment (see VORTEX_FOLLOW_INTENSITY): the
        # legacy steering track, carried in parallel, or simply the reported one.
        la_e, lo_e, um_e, vm_e = la_n, lo_n, um, vm
        if split_env:
            la_s, lo_s, um_e, vm_e = _steer_step(la_s, lo_s)
            if not env.is_land(la_s, lo_s):
                la_e, lo_e = la_s, lo_s
            else:
                um_e, vm_e = um, vm          # legacy track ashore: read the reported one
        trans_kt = math.hypot(um_e, vm_e)

        # --- intensity ------------------------------------------------------------
        on_land = env.is_land(la_n, lo_n)
        if on_land:
            if not was_land:
                V *= LAND_R_FACTOR                                  # landfall knockdown
            V = LAND_VB_KT + (V - LAND_VB_KT) * math.exp(-LAND_ALPHA_PER_H * DT_H)
        else:
            sst = env.disk_mean_static(env.sst_c, la_e, lo_e, 60.0)
            cool = min(COOL_MAX_C, 0.55 * (V / 100.0) ** 2
                       * float(np.clip(6.0 / max(trans_kt, 3.0), 0.5, 2.2)))
            vpot = _mpi_kt((sst if np.isfinite(sst) else 26.0) - cool, mpi_coeffs)
            shr = _shear_kt(env, t + lag + DT_H, la_e, lo_e)
            if dry_air_aware:
                # FBY2: sample RH by quadrant and weight the UPSHEAR (driest reachable)
                # side, which the annulus mean structurally hides. An asymmetric dry
                # notch -- exactly Bavi's NW intrusion -- now pulls the target down.
                _suv = _shear_vec_kt(env, t + lag + DT_H, la_e, lo_e)
                # Sample a TIGHTER ring (60-300 nm: where an intrusion actually reaches the
                # core) and the DRIER of 600/700 mb -- dry slots often sit at 700 mb (exactly
                # where the FrostByte RH map shows Bavi's notch) while 600 mb stays moist.
                _ann, _dry, _up = _rh_quadrant_min(env, env.rh600, t + lag + DT_H, la_e, lo_e,
                                                   60.0, 300.0, upshear_uv=_suv)
                _rh7 = getattr(env, 'rh700', None)
                if _rh7 is not None:
                    _a7, _d7, _u7 = _rh_quadrant_min(env, _rh7, t + lag + DT_H, la_e, lo_e,
                                                     60.0, 300.0, upshear_uv=_suv)
                    if np.isfinite(_u7) and (not np.isfinite(_up) or _u7 < _up):
                        _ann, _dry, _up = _a7, _d7, _u7
                rh = (1.0 - DRY_WEIGHT) * (_ann if np.isfinite(_ann) else RH_REF) \
                    + DRY_WEIGHT * (_up if np.isfinite(_up) else RH_REF)
                rhf = float(np.clip(0.6 + 0.008 * rh, 0.70, 1.04))
                # hard ventilation brake: a dry upshear quadrant (below DRY_VENT_RH) caps the
                # target further -- the WISHE feedback can't run when dry air floods the
                # inflow. Scales smoothly (zero at the onset, full at 0% RH) so it only bites
                # materially on genuine intrusions, not on a marginally-moist 50% quadrant.
                if np.isfinite(_up) and _up < DRY_VENT_RH:
                    rhf *= float(np.clip(DRY_VENT_PENALTY + (1 - DRY_VENT_PENALTY) * (_up / DRY_VENT_RH),
                                         DRY_VENT_PENALTY, 1.0))
            else:
                rh = env.annulus_mean(env.rh600, t + lag + DT_H, la_e, lo_e, 120.0, 420.0)
                rhf = float(np.clip(0.6 + 0.008 * (rh if np.isfinite(rh) else RH_REF), 0.70, 1.04))
            # Target = MPI, discounted for moisture (rhf, capped at 1.0 so dry air can only
            # LOWER it -- never a super-MPI bonus) and braked nonlinearly for shear, harder on
            # weak storms. This is what keeps a sheared marginal invest from relaxing toward a
            # warm-SST MPI it can never reach.
            shrF = _shear_factor(shr, V)
            if trend is not None and TREND_BRAKE_W is not None and trend > 0.0:
                # XDV1: blend toward the XS9-pivot brake, weighted by how hard the storm
                # was OBSERVED intensifying and fading as persistence information dies.
                # XS9 unconditional was refuted on AL02/WP12 (decay phase); the bet here
                # is that the relief was right and only the gate was missing.
                w = TREND_BRAKE_W * _trend_gate_w(trend) * math.exp(-t / TREND_EFOLD_H)
                if w > 0.0:
                    relief = _shear_factor(shr, V, weak_mult=(
                        TREND_BRAKE_A, TREND_BRAKE_B, TREND_BRAKE_MIN, TREND_BRAKE_FLOOR))
                    shrF += w * (relief - shrF)
            v_tgt = max(vpot * min(rhf, 1.0) * shrF, V_FLOOR_KT)
            kfac = 1.0
            if v_tgt > V:
                kappa = KAPPA_UP_PER_DAY * _spinup_gain(V)   # organization-gated spin-up
                if trend is not None and TREND_KAPPA_UP is not None and trend > 0.0:
                    # Trend-agreement boost, up branch: the decomposition says the model
                    # LAGS observed intensification -- when its own tendency already
                    # agrees, let it move faster (transiently; persistence fade).
                    kfac = 1.0 + TREND_KAPPA_UP * _trend_gate_w(trend) \
                        * math.exp(-t / TREND_EFOLD_H)
                    kappa *= kfac
            else:
                kappa = KAPPA_DOWN_PER_DAY
                if trend is not None and TREND_KAPPA_DOWN is not None and trend < 0.0:
                    # ...and the down branch: observed weakening + model tendency down =>
                    # faster decay. Separate knob -- this half carried the WP12/EP07 wins
                    # while the up half was what wrecked AL02.
                    kappa *= 1.0 + TREND_KAPPA_DOWN * _trend_gate_w(-trend) \
                        * math.exp(-t / TREND_EFOLD_H)
            if dry_air_aware and np.isfinite(_up) and _up < DRY_VENT_RH and v_tgt < V:
                # Dry air in the upshear inflow doesn't just lower the ceiling, it speeds
                # the collapse toward it (ventilation flushes the warm core). Boost the
                # weakening rate up to ~1.8x as the upshear quadrant dries below the onset.
                kappa *= float(np.clip(1.0 + 0.8 * (DRY_VENT_RH - _up) / DRY_VENT_RH, 1.0, 1.8))
            dV = (v_tgt - V) * (1.0 - math.exp(-kappa * DT_H / 24.0))
            if dV > 0.0 and RI_CAP_MAX_KT_D is not None:
                # Rate cap (see RI_CAP_* block). Scaled by the XDV2 factor so a
                # trend-boosted rate isn't clipped straight back off; kfac == 1.0
                # (x*1.0 bit-exact) whenever the gate is inert.
                dV = min(dV, _ri_cap_kt_day(V) * kfac * DT_H / 24.0)
            V += dV
        V = max(V, V_FLOOR_KT)
        was_land = on_land
        la, lo, t = la_n, lo_n, t + DT_H

        if abs(t / 6.0 - round(t / 6.0)) < 1e-6:
            out['fhr'].append(int(round(t)))
            out['lat'].append(la); out['lon'].append(lo)
            # Emit the verified intensity; V itself (the ODE state, and what steers the
            # track) stays raw. MSLP follows the emitted wind so the pair stays consistent.
            Vc = _calibrated_kt(V0, V, t, basin)
            out['vmax'].append(int(round(Vc))); out['mslp'].append(int(round(_ah_mslp(Vc))))
            out['vmax_raw'].append(int(round(V)))
    out['_vsteer'] = vsteer
    out['follow_h'] = n_follow * DT_H       # hours of the track that rode the host vortex
    if verbose:
        print(f"[DEBUG] FBYT: integrated {len(out['fhr'])} taus; "
              f"end {out['lat'][-1]:.1f}N {_fmt_lon(out['lon'][-1])} {out['vmax'][-1]}kt"
              + (f" (raw {out['vmax_raw'][-1]}kt)." if INTENSITY_CAL else "."))
    return out


# ================================ ATCF OUTPUT ==================================
def to_atcf(storm_id, dtg, rec, tech=TECH_ID):
    m = __import__('re').match(r'([A-Za-z]{2})(\d{2})(\d{4})', storm_id or '')
    if not m:
        return ''
    basin2, num = m.group(1).upper(), m.group(2)
    lines = []
    for k in range(len(rec['fhr'])):
        la, lo = rec['lat'][k], rec['lon'][k]
        lat_s = f"{abs(la) * 10:.0f}{'N' if la >= 0 else 'S'}"
        lon_e = lo % 360.0
        lon_s = f"{lon_e * 10:.0f}E" if lon_e <= 180 else f"{(360 - lon_e) * 10:.0f}W"
        lines.append(f"{basin2}, {num}, {dtg}, 03, {tech:>4s}, {rec['fhr'][k]:3d}, "
                     f"{lat_s}, {lon_s}, {rec['vmax'][k]:3d}, {rec['mslp'][k]:4d}, XX")
    return "\n".join(lines)


def fetch_fbyt_atcf(storm_id, init, budget_s=90.0, include_fby2=True, bank_raw=False):
    """Splice-ready entry point. init={'dtg','lat','lon','vmax',['mslp']}. '' on ANY failure.
    Emits the baseline FBYT and, when include_fby2, the dry-air-aware FBY2 -- both from ONE
    GFS environment load (they read identical fields, so the second run is nearly free)."""
    t0 = time.monotonic()
    try:
        if not init or not all(np.isfinite([init.get('lat', np.nan), init.get('lon', np.nan)])):
            print("[DEBUG] FBYT: no usable initial fix; skipping.")
            return ''
        env = Environment.from_gfs(float(init['lat']), float(init['lon']), storm_id=storm_id)
        # Use a successfully-built env regardless of wall-clock: from_gfs is self-bounded by its
        # own retry/lookback caps, and under NOMADS throttling the backoff retries can legitimately
        # push a GOOD build to ~70-90s. Discarding it for being slow was throwing away the very
        # data the retries just fought to get. Only bail when the build genuinely failed.
        if env is None:
            return ''
        dtg = str(init.get('dtg') or f"{datetime.now(timezone.utc):%Y%m%d%H}")
        _mpi = mpi_coeffs_for_basin(storm_id)   # cooler ceiling for AL/EP/CP; hot for WPac
        _basin = (storm_id or '')[:2].upper()
        rec = run_model(env, init, verbose=False, mpi_coeffs=_mpi, basin=_basin)
        parts = [to_atcf(storm_id, dtg, rec, tech='FBYT')]
        if include_fby2:
            # Run the dry-air-aware variant so the self-check below can compare the two
            # ACTUAL intensity curves (did the brake bite?), not just predict from the
            # environment. It reads identical fields, so the second integration is nearly
            # free. Under FBY2_STEER_ON_BASELINE_V the two runs share a track by
            # construction, so any divergence the check reports is purely the dry air.
            rec2 = run_model(env, init, verbose=False, dry_air_aware=True, mpi_coeffs=_mpi, basin=_basin,
                             steer_v=(rec.get('_vsteer') if FBY2_STEER_ON_BASELINE_V else None))
            try:
                _suv0 = _shear_vec_kt(env, 0.0, float(init['lat']), float(init['lon']))
                _a0, _d0, _u0 = _rh_quadrant_min(env, env.rh600, 0.0, float(init['lat']),
                                                 float(init['lon']), 60.0, 300.0, upshear_uv=_suv0)
                _msg = f"600mb ann {_a0:.0f}%/up {_u0:.0f}%"
                _rh7 = getattr(env, 'rh700', None)
                if _rh7 is not None:
                    _a7, _d7, _u7 = _rh_quadrant_min(env, _rh7, 0.0, float(init['lat']),
                                                     float(init['lon']), 60.0, 300.0, upshear_uv=_suv0)
                    _msg += f"; 700mb ann {_a7:.0f}%/up {_u7:.0f}%"
                print(f"[DEBUG] FBY2 t0 moisture (60-300nm ring): {_msg} "
                      f"(vent brake engages <{DRY_VENT_RH:.0f}% upshear, materially "
                      f"<{DRY_VENT_MATERIAL_RH:.0f}%; rhf caps at RH>=55).")
                las, los = env._ring_pts(float(init['lat']), float(init['lon']),
                                         60.0, 300.0, 48, 6)
                for _lvl in (700, 600, 500, 300):
                    _fld = getattr(env, f'rh{_lvl}', None)
                    if _fld is None:
                        continue
                    _raw = env.sample(_fld, 0.0, las, los)
                    print(f"[DEBUG] ring raw min/p10/mean {_lvl}mb: "
                          f"{np.nanmin(_raw):.0f}/{np.nanpercentile(_raw, 10):.0f}/"
                          f"{np.nanmean(_raw):.0f}%")
                _su, _sv = _suv0
                print(f"[DEBUG] upshear az = "
                      f"{math.degrees(math.atan2(-_sv, -_su)) % 360:.0f}deg "
                      f"(0=E,90=N)")
                # upshear-quadrant distribution (sizes the sampler fix)
                _upaz = math.degrees(math.atan2(-_sv, -_su)) % 360.0
                _qc = min((45, 135, 225, 315),
                          key=lambda c: abs(((c - _upaz + 180) % 360) - 180))
                _cl = max(0.2, math.cos(math.radians(float(init['lat']))))
                _qaz = np.deg2rad(np.linspace(_qc - 45, _qc + 45, 15))
                _qrs = np.linspace(60.0, 300.0, 5)[:, None]
                _qdla = (_qrs / 60.0) * np.sin(_qaz)[None, :]
                _qdlo = (_qrs / 60.0) * np.cos(_qaz)[None, :] / _cl
                for _lvl in (700, 600):
                    _qf = getattr(env, f'rh{_lvl}', None)
                    if _qf is None:
                        continue
                    _q = env.sample(_qf, 0.0, (float(init['lat']) + _qdla).ravel(),
                                    (float(init['lon']) + _qdlo).ravel())
                    _q = _q[np.isfinite(_q)]
                    if _q.size:
                        print(f"[DEBUG] upshear-quad {_lvl}mb (ctr {_qc}deg): "
                              f"min {np.nanmin(_q):.0f}/p10 {np.nanpercentile(_q, 10):.0f}/"
                              f"p25 {np.nanpercentile(_q, 25):.0f}/mean {np.nanmean(_q):.0f}%; "
                              f"{100.0 * np.mean(_q < 50.0):.0f}% of pts <50%")
                # WHERE could the brake fire? Only over water (land taus bypass the
                # dry-air branch entirely), and only meaningfully while the storm's alive.
                _scan = []
                for _k in range(len(rec['fhr'])):
                    _th = float(rec['fhr'][_k])
                    _la, _lo = rec['lat'][_k], rec['lon'][_k]
                    if env.is_land(_la, _lo):
                        continue                      # land branch skips the brake
                    _sv = _shear_vec_kt(env, _th, _la, _lo)
                    _, _, _uu = _rh_quadrant_min(env, env.rh600, _th, _la, _lo,
                                                 60.0, 300.0, upshear_uv=_sv)
                    _r7 = getattr(env, 'rh700', None)
                    if _r7 is not None:
                        _, _, _u7 = _rh_quadrant_min(env, _r7, _th, _la, _lo,
                                                     60.0, 300.0, upshear_uv=_sv)
                        if np.isfinite(_u7) and (not np.isfinite(_uu) or _u7 < _uu):
                            _uu = _u7
                    # raw V: the brake keys off the integrator's own state, and the
                    # calibrated output would shrink a real divergence under 1 kt.
                    _scan.append((int(_th), _uu, int(rec['vmax_raw'][_k])))
                # Count only taus where the brake is MATERIALLY engaged (upshear below
                # DRY_VENT_MATERIAL_RH). Just under the onset (DRY_VENT_RH) the ramp is ~0 and
                # rounds away, so keying this self-check off the onset falsely demanded a
                # divergence the brake was never designed to produce there (a 51% upshear
                # quadrant is moist -- FBY2==FBYT is the correct answer, not a bug).
                _fire = [(t, u, v) for (t, u, v) in _scan
                         if np.isfinite(u) and u < DRY_VENT_MATERIAL_RH]
                _live = [x for x in _fire if x[2] > 40]
                if not _fire:
                    print(f"[DEBUG] brake: upshear never materially dry "
                          f"(<{DRY_VENT_MATERIAL_RH:.0f}%) over water on track "
                          f"-> FBY2==FBYT is correct (no dry-air divergence expected)")
                else:
                    _t, _u, _v = _fire[0]
                    # VERIFY against the two actual runs rather than assuming. Dry air can only
                    # weaken, so a real response shows up as FBY2 below FBYT at the peak and/or
                    # the end (both >= 0). Endpoints often re-converge at the land/floor value,
                    # so a lower FBY2 PEAK is the signal that the brake actually bit. It is only
                    # a bug if the storm was materially dry WHILE ALIVE yet FBY2 never budged.
                    _pk_div = max(rec['vmax_raw']) - max(rec2['vmax_raw'])
                    _end_div = rec['vmax_raw'][-1] - rec2['vmax_raw'][-1]
                    _diverged = (_pk_div >= 1) or (_end_div >= 1)
                    if not _live:
                        _verdict = ("brake only bites once storm already <40kt "
                                    "-> FBY2==FBYT expected")
                    elif _diverged:
                        _verdict = (f"FBY2 responds (peak -{_pk_div} kt, end -{_end_div} kt) "
                                    f"-> brake working as intended")
                    else:
                        _verdict = "REAL BUG (materially dry while alive but FBY2==FBYT)"
                    print(f"[DEBUG] brake materially fires (over water) at {len(_fire)} taus "
                          f"(first f{_t}: up {_u:.0f}%, V {_v}kt); while V>40kt: "
                          f"{len(_live)} taus -> {_verdict}")
            except Exception:
                pass
            parts.append(to_atcf(storm_id, dtg, rec2, tech='FBY2'))
            print(f"[DEBUG] FBYT: FBYT end {rec['vmax'][-1]}kt, "
                  f"FBY2 end {rec2['vmax'][-1]}kt "
                  f"(peak {max(rec['vmax'])} vs {max(rec2['vmax'])}kt).")
        if bank_raw:
            # FBYR, for the verification bank ONLY (the collector asks; no chart does): the
            # RAW intensity behind the FBYT row above -- exactly what INTENSITY_CAL is fitted
            # on. The refit can un-do a banked FBYT row's calibration, but under the weak-
            # system factor the gain is as small as 0.11 and a row rounded to the knot comes
            # back +-4 kt; this is the number itself.
            recr = dict(rec, vmax=list(rec['vmax_raw']),
                        mslp=[int(round(_ah_mslp(v))) for v in rec['vmax_raw']])
            parts.append(to_atcf(storm_id, dtg, recr, tech='FBYR'))
        if bank_raw and rec.get('follow_h', 0.0) > 0.0:
            # FBYX, bank only as well: the RAW intensity ODE run along the reported, vortex-
            # following track. It is what INTENSITY_CAL will have to be refitted on before
            # VORTEX_FOLLOW_INTENSITY can move to 'follow', and like FBYT itself it is gone
            # forever if not banked live.
            recx = run_model(env, init, verbose=False, mpi_coeffs=_mpi, follow_intensity='follow')
            recx = dict(recx, vmax=list(recx['vmax_raw']),
                        mslp=[int(round(_ah_mslp(v))) for v in recx['vmax_raw']])
            parts.append(to_atcf(storm_id, dtg, recx, tech='FBYX'))
        print(f"[DEBUG] FBYT: rode the host vortex for {rec.get('follow_h', 0.0):.0f} of "
              f"{FCST_HOURS} h (steering + beta for the rest).")
        txt = "\n".join(p for p in parts if p)
        print(f"[DEBUG] FBYT: emitted {len(txt.splitlines())} ATCF lines "
              f"(cycle {getattr(env, 'cycle', None)}, {time.monotonic() - t0:.1f}s).")
        return txt
    except Exception as e:
        print(f"[DEBUG] FBYT failed ({type(e).__name__}: {e}); continuing without it.")
        return ''