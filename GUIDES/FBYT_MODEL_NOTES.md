# FBYT — the FrostByte house tropical cyclone aid

**Tech ID:** `FBYT` · **Type:** dynamical-statistical guidance (track + intensity) · **Horizon:** 120 h, 6-hourly ATCF output · **Runtime:** seconds, one small GFS OpenDAP download

## What it is, in one paragraph

FBYT is a classic-style operational aid, not a numerical weather model. Its track is a
beta-advection model: the storm is carried by the GFS forecast's large-scale steering
flow plus a small empirical drift, the same recipe as the BAMS/BAMM/BAMD aids that sat
in ATCF decks for three decades. Its intensity is a Logistic-Growth-flavored ODE in the
SHIPS/LGEM tradition: the wind relaxes toward a potential intensity set by the sea
surface temperature, discounted for vertical shear and mid-level dryness, and decays
exponentially over land. Everything it needs comes from a single NOMADS GFS 0.25° OpenDAP
dataset (winds, humidity, SST proxy, land mask), so it runs anywhere `tropical_wpac.py`
runs and takes seconds.

## Track: the beta-advection model

At every hour the model samples the GFS forecast wind on an annulus 3–7° from the storm
center — averaging on a ring rather than at a point so the storm's own vortex, which is
in the GFS fields too, doesn't steer itself. The steering wind is a weighted mean over
850/700/500/300/250/200 hPa, and the weights depend on current intensity, following the
Velden & Leslie (1991) result that weak cyclones move with the low-level flow while deep
ones feel the whole troposphere: below 50 kt the layer is essentially 850–500 hPa, above
90 kt it is nearly mass-weighted through 200 hPa, with a middle class between. To this a
beta-drift vector is added — 4.3 kt toward 315°, scaled gently by latitude — representing
the poleward-and-westward propagation a cyclone has relative to its steering flow because
of the planetary vorticity gradient (Holland 1983; Fiorino & Elsberry 1989). Position is
integrated hourly with a two-stage (Heun) step, sampling GFS frames trilinearly in
space and time.

The lineage here is the operational BAM family (shallow/medium/deep), which NHC ran from
the late 1980s until 2022 and which remains the textbook baseline for steering-based
track prediction. FBYT is effectively a BAM whose layer choice adapts to intensity each
hour instead of being fixed per variant.

## Intensity: an LGEM-style relaxation

Over water, the wind obeys one equation: dV/dt = κ · (V_target − V), integrated hourly.
V_target is built in three steps. First, a maximum potential intensity from SST, using
the DeMaria & Kaplan (1994) empirical form V_pot = A + B·exp(C·(SST−30 °C)) — the
coefficients here are re-fit so V_pot(26°) ≈ 85 kt, V_pot(28°) ≈ 120 kt, V_pot(30°) ≈
165 kt, which tracks accepted WPac MPI values; it is deliberately an empirical bound,
not Emanuel's thermodynamic MPI. Second, an ocean-cooling feedback subtracts up to
2.5 °C from the SST before the MPI lookup, growing with the square of intensity and
inversely with translation speed — slow, intense storms upwell their own cold wake; this
stands in for the ocean heat content term a full SHIPS uses. Third, environmental
discounts: the target is multiplied by a 600-hPa humidity factor (1.0 at RH 50 %,
floor 0.70, cap 1.04) and reduced 1.1 kt per knot of 850–200 hPa shear averaged within
~4.5°. The relaxation rate κ is asymmetric — 0.55 day⁻¹ when strengthening, 0.90 day⁻¹
when weakening — encoding that storms die faster than they build. Over land the model
switches entirely to the Kaplan & DeMaria (1995) inland decay: an instantaneous
10 % knockdown at landfall, then exponential decay toward 26.7 kt at 0.095 h⁻¹. A storm
that re-emerges over water resumes the ocean equation and may legitimately
re-intensify — the offline test suite exercises exactly this. MSLP is derived from wind
via the inverse Atkinson–Holliday relationship, the same one the rest of the FrostByte
suite uses, so FBYT's pressures are consistent with the house blend.

The intellectual parents are SHIPS (DeMaria & Kaplan 1994, and successors) for the
predictor set — SST-based potential, shear, mid-level moisture, translation — and LGEM
(DeMaria 2009) for the governing form, a growth equation toward an MPI-referenced target
rather than a multiple regression. FBYT is far simpler than either (no OHC, no
satellite predictors, fixed coefficients rather than seasonally re-derived ones), and
the notes below are honest about what that costs.

## Data plumbing

One `xarray.open_dataset` against `nomads.ncep.noaa.gov/dods/gfs_0p25/gfs{YYYYMMDD}/
gfs_0p25_{HH}z`, server-side subset to a ±27.5° box around the storm and the first
~126 h: `ugrdprs`/`vgrdprs` at six levels for steering and shear, `rhprs` at 600 hPa,
`tmpsfc` at t=0 masked to ocean as the SST field (the GFS skin temperature over ocean
is its SST analysis), and `landsfc` as the land mask — so the land model and the ocean
model can never disagree about where the coastline is. If the newest cycle isn't posted
yet it steps back 6 h at a time, up to four cycles. The initial fix (position, Vmax,
DTG) comes from the RAL b-deck your script has already fetched by the time the splice
runs. The physics core is pure numpy behind an injectable `Environment` class, which is
how the offline test drives it with synthetic fields.

## How it enters the suite

`fetch_fbyt_atcf()` is spliced in `fetch_jtwc_atcf` right after the COAMPS-TC merge,
appending standard ATCF lines under tech `FBYT` to the raw a-deck. From there your
existing machinery does everything: the audit reports it as "FBYT (house)", the
deterministic registry maps `FBYT` to its own display slot, the track map draws it, and
the intensity chart shows it in violet (`#8B5CF6`) — it survives the hurricane-scale
scope filter automatically since it isn't a coarse global. It is deliberately NOT in
`MSLP_MODEL_DONORS`: its pressure is AH-derived, not vortex-resolved, and shouldn't
influence the pressure blend.

## Tuning knobs (all at the top of fbyt.py)

`STEER_WEIGHTS` and the intensity class breakpoints (50/90 kt); `ANNULUS_NM` for the
steering ring; `BETA_DRIFT_KT`/`BETA_DRIFT_DIR` (raise toward 5–6 kt if FBYT tracks
right-of and slower-than the consensus poleward, a common BAM bias); the MPI fit
`MPI_A/B/C`; `SHEAR_PENALTY_KT_PER_KT` (1.1 default — raise if FBYT over-intensifies in
sheared environments); the asymmetric `KAPPA_UP/DOWN`; and `COOL_MAX_C` for the wake
feedback. Every one is a plain constant with the physics commented beside it.

## Honest limitations

Track: a beta-advection model cannot represent binary interaction, monsoon-gyre
capture, or its own feedback on the steering flow, and its skill degrades exactly when
steering is weak — expect it to be respectable in firm easterlies and mediocre in
col regions. It will roughly track the GFS ensemble mean's regime because GFS is its
only steering source. Intensity: no ocean heat content (a warm-wake SST is not the same
as deep warm water), no inner-core physics, so rapid intensification will be muted and
late — the relaxation form structurally cannot jump 50 kt in 24 h unless the target is
already far above the state. Eyewall replacement, dry-air intrusion timing, and
asymmetric interactions are all invisible to it. It is a *baseline you fully
understand*, which is precisely its value.

## Verifying it like a real aid

Because the suite already parses b-decks, verification is nearly free: after each storm,
interpolate FBYT's forecast positions to the verifying best-track times and log
great-circle error at 24/48/72/96/120 h, plus mean absolute Vmax error, alongside the
same numbers for GFS/HAFS-A from the same deck. A season of WPac storms is enough to see
whether the beta-drift constant and shear penalty need a nudge. Rough expectations from
the BAM literature: something like 1.3–1.8× the GFS track error is a normal result for
this class of model; beating CLIPER (persistence-climatology) is the bar for "has skill."

## References the design leans on

Marks (1992) — the operational BAM description · Velden & Leslie (1991) —
intensity-dependent steering depth · Holland (1983), Fiorino & Elsberry (1989) — beta
drift · DeMaria & Kaplan (1994) — SHIPS and the empirical MPI form · DeMaria (2009) —
LGEM · Kaplan & DeMaria (1995) — inland decay · Atkinson & Holliday (1977) — the
wind-pressure relationship shared with the rest of FrostByte · Emanuel et al. (2004) —
CHIPS, the coupled intensity-model tradition FBYT's ODE philosophy descends from.
