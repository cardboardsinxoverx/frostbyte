"""Analytic sanity tests for the per-class jet logic in weather_maps.py
(classify_jet_airmass, gradient_wind_speed_factor, select_jet_cores).
Synthetic flows with known answers, both hemispheres, no network/plotting."""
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
import io, logging, contextlib
import numpy as np
from scipy.ndimage import gaussian_filter

logging.disable(logging.CRITICAL)

# --- The jet math under test, running with weather_maps' REAL globals ---
# This file used to regex-extract each function's source and exec it into a
# hand-built namespace, so every new module-level constant the jet code grew
# (PFJ_SEED_T500_MAX_C, then EXTENT / JET_GLOBAL_MAX_AXES) broke collection
# with a NameError. Import the module instead; ns is its live __dict__, so
# the ns['...'] lookups below always resolve against the real module state.
import weather_maps

ns = weather_maps.__dict__

AJ, PFJ, STJ = ns['JET_AJ'], ns['JET_PFJ'], ns['JET_STJ']
PARAMS = ns['JET_CLASS_PARAMS']
classify = ns['classify_jet_airmass']
gw_factor = ns['gradient_wind_speed_factor']
select_cores = ns['select_jet_cores']

fails = 0
def check(name, ok, detail=''):
    global fails
    print(f"{'PASS' if ok else 'FAIL'}  {name:58s} {detail}")
    if not ok:
        fails += 1

def grid(lat0, lat1, lon0, lon1, d=0.2):
    lon = np.arange(lon0, lon1 + d / 2, d)
    lat = np.arange(lat0, lat1 + d / 2, d)
    return np.meshgrid(lon, lat)

# ================= T1: classify_jet_airmass ==========================
GX, GY = grid(15, 75, -40, 0)
Z0 = np.zeros_like(GX)

def cls_at(t500, latv, hgt, curv, level=30000, wind=None):
    """Classify a uniform field, sample at the row nearest latv."""
    wk = None if wind is None else np.full_like(GX, float(wind))
    c = classify(np.full_like(GX, t500), np.full_like(GX, curv), GY,
                 np.full_like(GX, hgt), level, wind_kts=wk)
    iy = int(np.argmin(np.abs(GY[:, 0] - latv)))
    return int(c[iy, GX.shape[1] // 2])

check('warm/anticyc/30N/high-hgt -> STJ',
      cls_at(-10, 30, 9500, -1e-9) == STJ)
check('warm but CYCLONIC (R<2750km) -> demoted PFJ',
      cls_at(-10, 30, 9500, 1.0 / 2000e3) == PFJ)
check('warm, gentle cyclonic (R>2750km) keeps STJ',
      cls_at(-10, 30, 9500, 1.0 / 4000e3) == STJ)
check('warm at 55N -> PFJ (lat gate)',
      cls_at(-10, 55, 9500, 0.0) == PFJ)
check('warm 42N summer jet -> PFJ (STJ gate stops at 40)',
      cls_at(-10, 42, 9500, 0.0) == PFJ)
check('warm at 30N but LOW heights (trough column) -> PFJ',
      cls_at(-10, 30, 9000, 0.0) == PFJ)
check('arctic (-36C) at 60N cyclonic -> AJ',
      cls_at(-36, 60, 8800, 1.0 / 2000e3) == AJ)
check('arctic (-36C) at 60N ANTICYCLONIC (R<3000km) -> demoted PFJ',
      cls_at(-36, 60, 8800, -1.0 / 2000e3) == PFJ)
check('arctic air but 45N -> PFJ (lat gate)',
      cls_at(-36, 45, 8800, 0.0) == PFJ)
check('-30C at 60N -> PFJ (new -34C AJ boundary)',
      cls_at(-30, 60, 8800, 0.0) == PFJ)
check('arctic air but 95 kt -> PFJ (AJ is shallow/weak; strength demotion)',
      cls_at(-36, 60, 8800, 1.0 / 2000e3, wind=95) == PFJ)
check('arctic air at 60 kt keeps AJ (below PFJ core floor)',
      cls_at(-36, 60, 8800, 1.0 / 2000e3, wind=60) == AJ)
check('200 hPa: warm/30N, hgt 12000 < floor -> PFJ',
      cls_at(-10, 30, 12000, 0.0, 20000) == PFJ)
check('200 hPa: warm/30N, hgt 12200 -> STJ',
      cls_at(-10, 30, 12200, 0.0, 20000) == STJ)

# Southern hemisphere (abs-lat gates; curvature field is sign-normalised
# upstream, so cyclonic is STILL positive here)
GXs, GYs = grid(-75, -15, 100, 140)
def cls_at_sh(t500, latv, hgt, curv, level=30000):
    c = classify(np.full_like(GXs, t500), np.full_like(GXs, curv), GYs,
                 np.full_like(GXs, hgt), level)
    iy = int(np.argmin(np.abs(GYs[:, 0] - latv)))
    return int(c[iy, GXs.shape[1] // 2])

check('SH: warm/anticyc/-28S -> STJ',
      cls_at_sh(-10, -28, 9500, -1e-9) == STJ)
check('SH: arctic/-60S cyclonic -> AJ',
      cls_at_sh(-36, -60, 8800, 1.0 / 2000e3) == AJ)
check('SH: arctic/-60S anticyclonic -> PFJ',
      cls_at_sh(-36, -60, 8800, -1.0 / 2000e3) == PFJ)

# ================= T2: gradient_wind_speed_factor ====================
GX2, GY2 = grid(5, 60, -40, 0)
lat_rad = np.deg2rad(GY2)
# Height ramp giving Vg ~ 50 m/s at 45N: dZ/dy = -f*Vg/G
f45 = 2 * ns['OMEGA'] * np.sin(np.deg2rad(45.0))
dz_dlat = -f45 * 50.0 / ns['G'] * 111320.0          # m per deg lat
HGT = 9200.0 + dz_dlat * (GY2 - 45.0)
W100 = np.full_like(GX2, 100.0)                     # 100 kt everywhere

fac_straight = gw_factor(HGT, GX2, GY2, np.zeros_like(GX2), W100)
iy45 = int(np.argmin(np.abs(GY2[:, 0] - 45.0)))
check('straight flow -> factor ~ 1',
      abs(float(fac_straight[iy45, 100]) - 1.0) < 0.02,
      f"got {float(fac_straight[iy45, 100]):.3f}")

fac_cyc = gw_factor(HGT, GX2, GY2, np.full_like(GX2, 1.0 / 1500e3), W100)
v = float(fac_cyc[iy45, 100])
check('cyclonic trough base (R=1500km) -> subgeostrophic relief (<1)',
      0.75 <= v < 0.95, f"got {v:.3f}")

fac_ant = gw_factor(HGT, GX2, GY2, np.full_like(GX2, -1.0 / 1500e3), W100)
v = float(fac_ant[iy45, 100])
check('anticyclonic ridge crest -> supergeostrophic penalty (>1)',
      1.02 < v <= 1.15, f"got {v:.3f}")

# tight anticyclonic + strong gradient: no balanced solution -> capped, finite
fac_cap = gw_factor(HGT, GX2, GY2, np.full_like(GX2, -1.0 / 300e3), W100)
check('anticyclonic existence limit capped (finite, within clamp)',
      np.isfinite(fac_cap).all() and float(fac_cap.max()) <= 1.1500001)

iy7 = int(np.argmin(np.abs(GY2[:, 0] - 7.0)))
check('deep tropics (7N) -> taper forces factor = 1',
      abs(float(fac_cyc[iy7, 100]) - 1.0) < 1e-9)

W30 = np.full_like(GX2, 30.0)
fac_weak = gw_factor(HGT, GX2, GY2, np.full_like(GX2, 1.0 / 1500e3), W30)
check('sub-jet flow (30 kt) -> factor = 1 (no correction)',
      abs(float(fac_weak[iy45, 100]) - 1.0) < 1e-9)

check('factor grid globally finite and clamped',
      np.isfinite(fac_cyc).all() and fac_cyc.min() >= 0.7499999 and
      fac_cyc.max() <= 1.1500001)

# ================= T3: select_jet_cores ==============================
GX3, GY3 = grid(20, 60, -40, 0)
EXT = [-40, 0, 20, 60]

def bump(lon0, lat0, amp, w=1.6):
    return amp * np.exp(-(((GX3 - lon0) * np.cos(np.deg2rad(lat0))) ** 2 +
                          (GY3 - lat0) ** 2) / w ** 2)

def mk_cls():
    """STJ south of 35N, PFJ 35-50, AJ north of 50 (class grid built
    directly — classification itself is covered by T1)."""
    c = np.full(GX3.shape, PFJ, dtype=np.uint8)
    c[GY3 < 35] = STJ
    c[GY3 >= 50] = AJ
    return c

def core_thr_for(c, level=30000):
    p = PARAMS[level]
    return np.select([c == AJ, c == PFJ, c == STJ],
                     [float(p['core'][AJ]), float(p['core'][PFJ]),
                      float(p['core'][STJ])])

def mask_thr_for(c, level=30000):
    p = PARAMS[level]
    return np.select([c == AJ, c == PFJ, c == STJ],
                     [float(p['mask'][AJ]), float(p['mask'][PFJ]),
                      float(p['mask'][STJ])])

def run_cores(wind, cls_c, u=None, v=None, vortex=None, tcs=(), t500=None):
    u = wind if u is None else u
    v = np.zeros_like(wind) if v is None else v
    vortex = np.zeros(wind.shape, bool) if vortex is None else vortex
    t500 = np.full_like(wind, -20.0) if t500 is None else t500
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        cores = select_cores(GX3, GY3, wind, u, v, cls_c, core_thr_for(cls_c),
                             vortex, list(tcs), t500, 30000, extent=EXT,
                             mask_thr_eff=mask_thr_for(cls_c))
    return cores, buf.getvalue()

CLS = mk_cls()

cores, _ = run_cores(20.0 + bump(-20, 30, 90), CLS)          # 110 kt STJ max
check('single 110-kt STJ max -> 1 STJ core',
      len(cores) == 1 and cores[0]['cls'] == STJ and not cores[0]['superposed'],
      f"got {len(cores)}")

# The STJ floor was a winter 100 kt; the 21 Sep 2026 Pacific STJ (62 kt at
# 300 hPa, 28N 142W) went unmarked under it. Now 60 kt seeds, 55 does not.
cores, _ = run_cores(20.0 + bump(-20, 30, 75), CLS)          # 95 kt STJ max
check('95-kt warm max -> 1 STJ core (under the old 100-kt winter floor: none)',
      len(cores) == 1 and cores[0]['cls'] == STJ, f"got {len(cores)}")

cores, _ = run_cores(20.0 + bump(-20, 30, 42), CLS)          # 62 kt STJ max
check('62-kt autumn STJ max -> 1 STJ core',
      len(cores) == 1 and cores[0]['cls'] == STJ, f"got {len(cores)}")

# A jet max is RELATIVE (JET_MAX_PROMINENCE_KT above its col), not a speed:
# 55 kt standing 35 kt clear of the air around it is a max; the 50-kt jet
# floor is the only absolute left, and 45 kt is below it.
cores, log = run_cores(20.0 + bump(-20, 30, 35), CLS)        # 55 kt, clear
check('55-kt warm max standing clear of 20-kt air -> 1 STJ core',
      len(cores) == 1 and cores[0]['cls'] == STJ, f"got {len(cores)}")
cores, log = run_cores(20.0 + bump(-20, 30, 25), CLS)        # 45 kt < 50 floor
check('45-kt warm max -> below the STJ jet floor, no seed',
      len(cores) == 0 and 'below STJ jet floor' in log)

# A shoulder bump on a faster jet is not a max: a 150-kt core with a bump
# 6 deg down its flank whose col sits < 10 kt under it.
_river = 20.0 + 110.0 * np.exp(-((GY3 - 30) / 2.0) ** 2)     # 130-kt jet band
_shoulder = _river + bump(-26, 30, 20) + bump(-20, 30, 8)
cores, _ = run_cores(_shoulder, CLS)
check('150-kt max + 138-kt shoulder bump on one jet -> one star',
      len(cores) == 1 and abs(cores[0]['lon'] + 26) < 1.0,
      f"got {[(round(c['lon'], 1), round(c['kt'])) for c in cores]}")
# ...but the same bump standing 10+ kt above the col is its own max.
_twin = _river + bump(-30, 30, 30) + bump(-20, 30, 22)
cores, _ = run_cores(_twin, CLS)
check('160-kt and 152-kt maxima with a 130-kt col -> two stars',
      len(cores) == 2, f"got {len(cores)}")

# A world grid overlaps past +-180: a max on the dateline is ONE star.
_wx, _wy = np.meshgrid(np.arange(-180.5, 180.26, 0.25),
                       np.arange(20.0, 50.0, 0.25))
_ww = 20.0 + 100.0 * np.exp(-(((((_wx - 179.9 + 180) % 360) - 180)
                                 * np.cos(np.deg2rad(35))) ** 2
                                + (_wy - 35) ** 2) / 2.0 ** 2)
_wc = np.full(_wx.shape, PFJ, dtype=np.uint8)
with contextlib.redirect_stdout(io.StringIO()):
    _wcores = select_cores(_wx, _wy, _ww, _ww, np.zeros_like(_ww), _wc,
                           np.full(_ww.shape, 60.0),
                           np.zeros(_ww.shape, bool), [], None, 30000,
                           extent=[-180, 180, 20, 50])
check('a 120-kt max on the dateline -> exactly one star',
      len(_wcores) == 1, f"got {[(c['lon'], c['lat']) for c in _wcores]}")

cores, _ = run_cores(20.0 + bump(-20, 55, 50), CLS)          # 70-kt arctic max
check('70-kt AJ max -> SEEDED (impossible under old flat 80-kt gate)',
      len(cores) == 1 and cores[0]['cls'] == AJ)

# parallel different-class jets 4 deg apart: BOTH must seed
wind_par = 20.0 + bump(-20, 31, 90) + bump(-20, 35.5, 65)    # 110 STJ + 85 PFJ
cores, _ = run_cores(wind_par, CLS)
check('parallel STJ+PFJ 4.5 deg apart -> BOTH seeded (split flow)',
      len(cores) == 2 and {c['cls'] for c in cores} == {STJ, PFJ},
      f"got {len(cores)}")

# same-class maxima 3 deg apart on one streak: merge to one seed
wind_same = 20.0 + bump(-24, 40, 65) + bump(-20, 40, 62)
cores, _ = run_cores(wind_same, CLS)
check('same-class maxima 3 deg apart -> merged to 1 seed',
      len(cores) == 1 and cores[0]['cls'] == PFJ, f"got {len(cores)}")

# superposition: STJ+PFJ 1.5 deg apart, thermally fused, anomalously strong.
# Bumps must be NARROW (w=0.8) and comparable — broad/unequal Gaussians that
# close together sum to a unimodal field with a single local max.
wind_sup = 20.0 + bump(-20, 34, 112, w=0.8) + bump(-20, 35.5, 108, w=0.8)
t500_sup = np.where(GY3 < 34.5, -10.0, -28.0)
cores, log = run_cores(wind_sup, CLS, t500=t500_sup)
check('tight STJ+PFJ couplet, fused T500, 132 kt -> SUPERPOSED',
      len(cores) == 1 and cores[0]['superposed'],
      f"got {len(cores)} sup={[c['superposed'] for c in cores]}")

# superposition candidate but too weak: merged, NOT superposed
wind_wk = 20.0 + bump(-20, 34, 85, w=0.8) + bump(-20, 35.5, 82, w=0.8)
cores, log = run_cores(wind_wk, CLS, t500=t500_sup)
check('tight couplet at 105 kt -> merged but NOT superposed',
      len(cores) == 1 and not cores[0]['superposed'] and
      'NOT confirmed' in log)

# strong core but NO thermal fusion (uniform polar airmass): not superposed
wind_st = 20.0 + bump(-20, 42, 112)                          # 132-kt PFJ
cores, _ = run_cores(wind_st, CLS, t500=np.full_like(GX3, -22.0))
check('132-kt core without airmass fusion -> NOT superposed',
      len(cores) == 1 and not cores[0]['superposed'])

# easterly max: rejected
wind_e = 20.0 + bump(-20, 30, 90)
cores, log = run_cores(wind_e, CLS, u=-wind_e)
check('easterly 110-kt max -> rejected (no backwards jets)',
      len(cores) == 0 and 'easterly' in log)

# meridional blocking leg: u ~ 0 slightly negative, strong v -> ACCEPTED
wind_m = 20.0 + bump(-20, 42, 90)
cores, _ = run_cores(wind_m, CLS, u=np.full_like(wind_m, -2.0),
                     v=np.full_like(wind_m, -105.0))
check('meridional 110-kt max (u ~ -2 kt) -> kept (blocking leg)',
      len(cores) == 1)

# jet max in the grid fringe just outside the map frame: still seeds
wind_f = 20.0 + bump(-39.5, 40, 90)
buf_f = io.StringIO()
with contextlib.redirect_stdout(buf_f):
    cores = select_cores(GX3, GY3, wind_f, wind_f, np.zeros_like(wind_f),
                         CLS, core_thr_for(CLS), np.zeros(GX3.shape, bool),
                         [], np.full_like(GX3, -20.0), 30000,
                         extent=[-38.0, 0.0, 22.0, 60.0])
check('jet max in off-frame grid fringe -> still seeds an axis',
      len(cores) == 1)

# vortex-cell max: rejected
vort = np.zeros(GX3.shape, bool)
vort[(np.abs(GY3 - 30) < 4) & (np.abs(GX3 + 20) < 4)] = True
cores, log = run_cores(20.0 + bump(-20, 30, 90), CLS, vortex=vort)
check('max inside TC/vortex cell -> rejected',
      len(cores) == 0 and 'vortex' in log)

# TC outflow: radial flow away from a centre within 8 deg -> rejected;
# an upstream (inflow-side) core survives
wind_of = 20.0 + bump(-16, 28, 90)
u_of = np.full_like(wind_of, 60.0)
v_of = np.full_like(wind_of, 35.0)          # blowing NE, away from the TC
cores, log = run_cores(wind_of, CLS, u=u_of, v=v_of, tcs=[(-20.0, 25.0)])
check('radial TC outflow max 4 deg downstream -> rejected',
      len(cores) == 0 and 'outflow' in log)

wind_up = 20.0 + bump(-28, 27, 90)          # west (upstream) of the TC
cores, log = run_cores(wind_up, CLS, tcs=[(-20.0, 25.0)])
check('same distance UPSTREAM of TC (flow toward it) -> kept',
      len(cores) == 1)

# ================= T4: SH mirror of core selection ===================
GX3, GY3 = grid(-60, -20, 100, 140)          # reuse module-level names
EXT = [100, 140, -60, -20]
CLS_S = np.full(GX3.shape, PFJ, dtype=np.uint8)
CLS_S[GY3 > -35] = STJ
CLS_S[GY3 <= -50] = AJ
cores, _ = run_cores(20.0 + bump(120, -30, 90), CLS_S)
check('SH: 110-kt STJ max at 30S -> 1 STJ core',
      len(cores) == 1 and cores[0]['cls'] == STJ)
cores, _ = run_cores(20.0 + bump(120, -55, 50), CLS_S)
check('SH: 70-kt AJ max at 55S -> seeded',
      len(cores) == 1 and cores[0]['cls'] == AJ)

# ============ T5: regime trimming + the 2026-07-29 truncation ==========
# These guard the failure mode where a summer chart rendered as a flat cyan
# wash with no streak contours, no axis past 6 deg, and one lone star.
streak_levels = ns['jet_streak_levels']
fill_levels = ns['jet_fill_levels']

# The bottom rung is the class MEMBERSHIP floor (what the legend advertises),
# not the core floor -- a 70-kt field used to clear NO rung at all and the
# whole ladder was skipped.
lv = streak_levels(30000, PFJ, 70.3)
check('weak regime (70 kt peak) -> PFJ ladder is non-empty',
      len(lv) >= 1, f"got {lv}")
check('weak-regime ladder starts at the PFJ membership floor (60 kt)',
      lv and lv[0] == 60.0, f"got {lv}")
check('weak-regime ladder subdivides so it is not one lonely ring',
      len(lv) >= 2, f"got {lv}")
check('every rung sits at or below the observed peak',
      all(r <= 70.3 for r in lv), f"got {lv}")
check('field below the class floor -> no ladder at all (honest empty)',
      streak_levels(30000, PFJ, 45.0) == [], f"got {streak_levels(30000, PFJ, 45.0)}")
strong = streak_levels(30000, PFJ, 175.0)
check('strong regime keeps the full designed ladder',
      all(r in strong for r in (80.0, 100.0, 120.0, 140.0, 160.0)), f"got {strong}")

# Fill ceiling follows the regime; a January field still gets the full ramp.
f_weak = fill_levels(np.array([[20.0, 70.3]]), 200)
check('weak regime trims the fill ceiling below the 200-kt design max',
      f_weak[-1] < 200, f"got top {f_weak[-1]}")
check('weak-regime fill still spans the observed peak',
      f_weak[-1] >= 70.3, f"got top {f_weak[-1]}")
f_str = fill_levels(np.array([[20.0, 195.0]]), 200)
check('strong regime keeps the full 200-kt ramp',
      f_str[-1] == 200, f"got top {f_str[-1]}")
check('fill ceiling never collapses on a calm field',
      fill_levels(np.array([[10.0, 22.0]]), 200)[-1] >= 80, "min_ceiling breached")

# The turning-radius retune must not weaken TC rejection. Rankine vortex,
# 100 kt at RMW 50 km -- the thing the test exists to reject.
LOt, LAt = np.meshgrid(np.arange(-70, -50, 0.1), np.arange(10, 30, 0.1))
dxt = (LOt + 60.0) * 111.32 * np.cos(np.deg2rad(LAt))
dyt = (LAt - 20.0) * 111.32
rt = np.hypot(dxt, dyt)
vt = 100.0 * np.where(rt < 50, rt / 50.0, (50.0 / np.maximum(rt, 1)) ** 0.5)
cyc_tc = ns['compute_cyclonic_curvature'](
    -vt * dyt / np.maximum(rt, 1e-6) / 1.94384,
    vt * dxt / np.maximum(rt, 1e-6) / 1.94384, LAt, LOt)
ring = (rt >= 40) & (rt <= 300) & (vt >= 45)
flagged = ((cyc_tc > 1.0 / ns['TC_CURV_RADIUS_M']) & (vt >= 45) & ring)
check('retuned turning-radius bar still flags the whole TC ring',
      flagged.sum() == ring.sum(),
      f"{100.0*flagged.sum()/ring.sum():.1f}% flagged")
check('turning-radius bar is tight enough to spare a curved jet',
      ns['TC_CURV_RADIUS_M'] <= 500e3, f"got {ns['TC_CURV_RADIUS_M']}")

# Secondary maxima along one jet keep a star but never a second axis.
GX3, GY3 = grid(20, 50, -125, -66)
EXT = [-125, -66, 20, 50]
CLS = np.full(GX3.shape, PFJ, dtype=np.uint8)
# ~5.6 deg apart: inside the 6-deg same-class merge (so the weaker one is
# folded and never seeds a second axis) but outside JET_STAR_MIN_SEP_DEG
# (so it still earns a star). This is the upstream/downstream streak pair.
wind_two = 20.0 + bump(-92, 37, 65) + bump(-85, 37, 68)
cores, _ = run_cores(wind_two, CLS)
seeds = [c for c in cores if c.get('seed', True)]
stars = [c for c in cores if not c.get('seed', True)]
check('two maxima on one jet -> both keep a star',
      len(cores) == 2, f"got {len(cores)}")
check('...but only one of them seeds an axis',
      len(seeds) == 1 and len(stars) == 1,
      f"{len(seeds)} seeds / {len(stars)} stars")
check('a secondary star never lands on top of the seeded core',
      all(np.hypot((s['lon'] - k['lon']) * np.cos(np.deg2rad(s['lat'])),
                   s['lat'] - k['lat']) >= ns['JET_STAR_MIN_SEP_DEG']
          for s in stars for k in seeds))

# Weak regime: there is no fallback any more because there is no absolute
# core floor to fall back from. A 68-kt jet standing clear of 20-kt air is a
# jet max outright (the old 80-kt PFJ floor left it bare); flow under the
# membership floor still is not.
wind_weak = 20.0 + bump(-90, 38, 48)          # peaks ~68 kt
cores_w, _ = run_cores(wind_weak, CLS)
check('68-kt PFJ max standing clear -> a jet max, no fallback needed',
      len(cores_w) == 1, f"got {len(cores_w)}")
cores_lo, _ = run_cores(20.0 + bump(-90, 38, 25), CLS)
check('45-kt bump -> below the PFJ jet floor, no star', len(cores_lo) == 0)

print()
print(f"{'ALL PASS' if fails == 0 else str(fails) + ' FAILURES'}")


def test_jets():
    """The checks above ran at import; surface their verdict to pytest."""
    assert fails == 0, f"{fails} jet check(s) failed — see captured stdout"


if __name__ == '__main__':
    raise SystemExit(1 if fails else 0)
