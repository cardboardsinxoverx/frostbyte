"""
ecmwf_od.py -- ECMWF Open Data (IFS HRES + ENS) cyclone tracks for FrostByte
============================================================================

A-deck-style MERGE (like the CMC / UKMET / NAVGEM lines), not a from-scratch
model like FBYT. Source: ECMWF Open Data (CC-BY-4.0, redistributable with
attribution), 0.25 deg, ~4 h behind the nominal cycle time.

Emits (ATCF, same format as fbyt_ensemble._emit):
  ECMF           -- deterministic. The REAL HRES cyclone tf: published under
                    oper/ at the run's FULL horizon (360 h at 00/12z; verified
                    live 2026-07-19 -- the old "oper tf 404s at every step"
                    note came from probing step 240, which does 404). No oper
                    tf at 06/18z (scda tf genuinely absent), so the det rides
                    the newest 00/12z cycle. Falls back to the ENS control.
  EE00           -- ENS control member (only when the ENS message flags one;
                    genesis features usually carry perturbed members only)
  EP01..EP50     -- ENS perturbed members, keyed by their TRUE member number
  EEMN           -- ENS mean over the members that track OUR storm

Contract mirrors the other fetchers:
  fetch_ecmwf_od_atcf(storm_id, init, existing_deck=...) -> ATCF text or ''
  and NEVER raises. Rows are stamped with the ECMWF CYCLE dtg (never the
  b-deck fix time -- an 18z BUFR must plot as "@18z", and the board's
  freshness gate must see the true age). `existing_deck` enables source
  dedup: NHC/NCEP decks carry official EEMN/EP01..EP50 for CLASSIFIED storms,
  and splicing a second copy at the same-or-older cycle interleaves two
  different tracks per tech = the zigzag EEMN of 2026-07-19. Any tech the
  deck already has at >= our cycle is skipped line-by-line.

FILE STRUCTURE (all verified against live 18z/00z BUFRs, 2026-07-19):
- One message per STORM IDENTITY; subsets are ensemble members (compressed
  for nmem>1). Named/numbered storms use their RSMC number ("05E" ELIDA);
  pre-genesis features are numbered 70+ PER BASIN ("70L", "71L", ...).
- CRITICAL: a genesis id like "71L" is NOT one physical system. It is "the
  Nth low each member tracks in that basin", so one member's 71L is the Gulf
  invest while another's is a Newfoundland low or an African wave (measured:
  71L @18z 2026-07-18 = 16 Gulf + 28 elsewhere). And the deterministic file
  numbers features independently of the ENS file. So: NEVER join by feature
  number -- pool every genesis message in the basin and keep, PER MEMBER,
  the track whose first fix is near our storm (_assemble).
- Data layout is RANK-major (compressed BUFR): each element occurrence
  ("#r#latitude") holds all members' values for that slot. Location blocks
  come as (significance, lat, lon) triples: one OBSERVED-fix block (sig=1,
  all-missing for invests), then per timestep a storm-CENTRE block (sig=4 at
  t0 for the perturbed analysis, sig=1 after) and a MAX-WIND-location block
  (sig=3). pressure ranks pair 1:1 with the centre blocks, wind ranks with
  the timesteps. The pre-2026-07-19 decoder flat-read `latitude` and
  de-interleaved adjacent VALUES -- but the centre/max-wind alternation is
  at the RANK level (blocks of nmem), so with odd nmem the parity flipped
  every block and tracks got stitched from other members' centres and
  far-off max-wind fixes (gap winds etc.). That was the scrambled-spaghetti
  / Bahamas-zigzag-EEMN bug.

Deps: pip install eccodes  (the ecmwf-opendata client is NOT used here: it
retries a 429 up to 500x with no off switch; plain requests against the
Google/AWS buckets first and the ECMWF portal last -- each with a hard
timeout and one shot per mirror -- does the same job predictably).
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
import re
import tempfile
import time
from datetime import datetime, timedelta, timezone

import numpy as np

# ------------------------------- knobs -------------------------------------------------
# TECH IDS -- house convention [X]P## perturbed / [X]C00-ish control / [X]EMN mean
# (GEFS AP../AC00/AEMN, GEPS CP../CC00/CEMN). EP01..EP50 + EEMN are ALSO the official
# ATCF ids NCEP's tracker writes for ECMWF ENS, so the plot registries treat both
# sources identically (and the existing_deck dedup keeps them from colliding).
TECH_DET  = 'ECMF'
TECH_CTRL = 'EE00'
TECH_MEAN = 'EEMN'
def _tech_perturbed(num):
    return f"EP{int(num):02d}"

BUDGET_S = 240.0
FCST_CAP_H = 168                 # trim to the board horizon
LOOKBACK_CYCLES = 6              # walk back this many 6-h cycles for the newest posted tf

# ECMWF 10-m wind is a ~10-min mean; ~1.12 approximates 1-min (NHC/JTWC/ATCF scale).
WIND_1MIN_FACTOR = 1.12

# Member-pool gates (genesis features): a member's track is OURS only if its first
# fix appears within GATE_H hours AND GATE_DEG great-circle-ish degrees of the
# current b-deck fix. Genesis-later far-field members are ambiguous -> dropped.
GATE_DEG = 6.0
GATE_H = 36.0
NAMED_MATCH_DEG = 5.0            # nearest-named-storm acceptance radius
MIN_MEMBERS = 3                  # fewer gated members than this -> no ensemble emit

# ATCF basin -> ECMWF storm-id suffix letters seen in the tf files (genesis pooling
# scans only matching suffixes; IO splits A/B, SHem spans S/P/U).
_BASIN_SUFFIXES = {'AL': ('L',), 'EP': ('E',), 'CP': ('C',), 'WP': ('W',),
                   'IO': ('A', 'B'), 'SH': ('S', 'P', 'U')}

# Open-data mirrors, tried in order for EACH tf. The Google/AWS buckets are replicas that
# are NOT behind the ECMWF portal's 500-simultaneous-connection throttle and (benchmarked
# 2026-07-23) serve the same bytes at least as fast -- Google fastest -- so we hit the
# buckets FIRST and keep the portal only as a last resort. A portal 429 thus becomes a
# cycle we skip past rather than one we stall on. (All three verified serving the identical
# {date}/{H}z/ifs/0p25/{stream}/... layout, 2026-07-24.)
_MIRRORS = (
    'https://storage.googleapis.com/ecmwf-open-data',          # Google bucket (fastest)
    'https://ecmwf-forecasts.s3.eu-central-1.amazonaws.com',   # AWS mirror
    'https://data.ecmwf.int/forecasts',                        # ECMWF portal (throttled; last resort)
)


# ------------------------------- id / cycle helpers ------------------------------------
def _parse_storm(storm_id):
    m = re.match(r'([A-Za-z]{2})(\d{2})(\d{4})', storm_id or '')
    if not m:
        return None, None
    return m.group(1).upper(), m.group(2)


def _floor6(dt):
    dt = dt.replace(minute=0, second=0, microsecond=0)
    return dt.replace(hour=(dt.hour // 6) * 6)


def _ens_step(hour):
    """enfo tf is ONE file at the run's full horizon: 360 h at 00/12z, 144 h at 06/18z."""
    return 360 if hour in (0, 12) else 144


# ------------------------------- fetch --------------------------------------------------
def _download_tf(cyc, stream, step, timeout=45):
    """One tf BUFR -> temp path, or None. A missing tf (404) is NORMAL (no active TC,
    or the cycle isn't posted yet). Buckets first, ECMWF portal last (see _MIRRORS)."""
    import requests
    tf = tempfile.NamedTemporaryFile(suffix='.bufr', delete=False)
    tf.close()
    last = None
    for base in _MIRRORS:
        url = (f"{base}/{cyc:%Y%m%d}/{cyc:%H}z/ifs/0p25/{stream}/"
               f"{cyc:%Y%m%d%H}0000-{step}h-{stream}-tf.bufr")
        try:
            r = requests.get(url, timeout=timeout,
                             headers={'User-Agent': 'FrostByte/1.0 (frostbyte weather graphics)'})
            if r.status_code == 200 and len(r.content) > 200 and r.content[:4] == b'BUFR':
                with open(tf.name, 'wb') as fh:
                    fh.write(r.content)
                return tf.name
            last = f"HTTP {r.status_code}"
        except Exception as e:
            last = type(e).__name__
    print(f"[DEBUG] ECMWF-OD: {stream} tf {cyc:%Y%m%d/%Hz} step{step} unavailable ({last}).")
    try:
        os.unlink(tf.name)
    except Exception:
        pass
    return None


# ------------------------------- BUFR decode -------------------------------------------
def _rank_arrays(m, key, nmem, cap=1600):
    """Every ranked occurrence of `key` -> list of float arrays broadcast to nmem.
    Compressed BUFR collapses ranks whose value is identical across members to a
    single stored value -- broadcast those back out. BUFR missing -> NaN."""
    from eccodes import codes_get_array
    out = []
    for r in range(1, cap + 1):
        try:
            a = np.atleast_1d(codes_get_array(m, f'#{r}#{key}')).astype(float)
        except Exception:
            break
        if a.size == 1 and nmem > 1:
            a = np.full(nmem, a[0])
        a = np.array(a, dtype=float)
        a[np.abs(a) > 1e9] = np.nan          # 1e100 double / 2147483647 int sentinels
        out.append(a)
    return out


def _fmed(a):
    """Median of the finite values, NaN if none (no All-NaN RuntimeWarning noise)."""
    a = np.asarray(a, dtype=float)
    a = a[np.isfinite(a)]
    return float(np.median(a)) if a.size else float('nan')


def _decode_bufr(path):
    """Decode a tf file -> list of storm messages:
       [{'id','name','num','suffix','genesis','ref':(lat,lon)|None,
         'members':{member_number: track-dict}, 'ftype':{member_number: int|None}}]
    Ranked-key parse of the (significance, lat, lon) location blocks; storm-centre
    blocks (sig 1/4) pair in order with the pressure ranks, timesteps with the wind
    ranks. Max-wind LOCATIONS (sig 3) are deliberately ignored."""
    from eccodes import (codes_bufr_new_from_file, codes_set, codes_get,
                         codes_get_array, codes_release)
    storms = []
    with open(path, 'rb') as f:
        while True:
            m = codes_bufr_new_from_file(f)
            if m is None:
                break
            try:
                codes_set(m, 'unpack', 1)
                sid = str(codes_get(m, 'stormIdentifier')).strip()
                try:
                    name = str(codes_get(m, 'longStormName')).strip()
                except Exception:
                    name = ''
                nmem = int(codes_get(m, 'numberOfSubsets'))
                if nmem < 1:
                    continue

                def _subset_arr(key):
                    try:
                        a = np.atleast_1d(codes_get_array(m, key)).astype(float)
                    except Exception:
                        return None
                    if a.size == 1 and nmem > 1:
                        a = np.full(nmem, a[0])
                    a = np.array(a, dtype=float)
                    a[np.abs(a) > 1e9] = np.nan
                    return a

                mems  = _subset_arr('ensembleMemberNumber')
                ftyp  = _subset_arr('ensembleForecastType')
                lats  = _rank_arrays(m, 'latitude', nmem)
                lons  = _rank_arrays(m, 'longitude', nmem)
                sigs  = _rank_arrays(m, 'meteorologicalAttributeSignificance', nmem)
                press = _rank_arrays(m, 'pressureReducedToMeanSeaLevel', nmem)
                winds = _rank_arrays(m, 'windSpeedAt10M', nmem)
                tps   = _rank_arrays(m, 'timePeriod', nmem)
                if not lats or not press or len(lats) != len(lons) or len(lats) != len(sigs):
                    continue

                sigv = []
                for s_arr in sigs:
                    med = _fmed(s_arr)
                    sigv.append(int(med) if np.isfinite(med) else -1)
                cen_idx = [i for i, s in enumerate(sigv) if s in (1, 4)]

                # Leading OBSERVED-fix block: present when there's one more centre-type
                # block than pressure ranks. Real position for named storms (-> ref),
                # all-missing for genesis features.
                obs_ref = None
                if len(cen_idx) == len(press) + 1:
                    i0 = cen_idx.pop(0)
                    la0, lo0 = _fmed(lats[i0]), _fmed(lons[i0])
                    if np.isfinite(la0) and np.isfinite(lo0):
                        obs_ref = (la0, lo0)
                if obs_ref is None:
                    try:
                        la0 = float(codes_get(m, 'localLatitude1'))
                        lo0 = float(codes_get(m, 'localLongitude1'))
                        if abs(la0) <= 90.0 and abs(lo0) <= 360.0:
                            obs_ref = (la0, lo0)
                    except Exception:
                        pass

                # fhr axis: t0 implicit + the timePeriod ranks (constant across members).
                fhr = [0.0] + [_fmed(t) for t in tps]
                n = min(len(cen_idx), len(press), len(fhr))

                members, ftype_map = {}, {}
                for s in range(nmem):
                    if mems is not None and s < mems.size and np.isfinite(mems[s]):
                        memnum = int(mems[s])
                    else:
                        memnum = (s + 1) if nmem > 1 else 0
                    ft = None
                    if ftyp is not None and s < ftyp.size and np.isfinite(ftyp[s]):
                        ft = int(ftyp[s])
                    if ft in (0, 1):
                        memnum = 0        # control -> its own key, can't shadow EP01..EP50
                    rec = {'fhr': [], 'lat': [], 'lon': [], 'vmax': [], 'mslp': []}
                    for k in range(n):
                        i = cen_idx[k]
                        la, lo, fh = lats[i][s], lons[i][s], fhr[k]
                        if not (np.isfinite(la) and np.isfinite(lo) and np.isfinite(fh)):
                            continue
                        if fh < 0 or fh > FCST_CAP_H:
                            continue
                        pv = press[k][s]
                        wv = winds[k][s] if k < len(winds) else np.nan
                        rec['fhr'].append(int(round(fh)))
                        rec['lat'].append(float(la))
                        rec['lon'].append(float(lo))
                        rec['mslp'].append(int(round(pv / 100.0)) if np.isfinite(pv) else 0)
                        rec['vmax'].append(int(round(wv * 1.94384 * WIND_1MIN_FACTOR))
                                           if np.isfinite(wv) else 0)
                    if rec['fhr']:
                        members[memnum] = rec
                        ftype_map[memnum] = ft

                if not members:
                    continue
                mm = re.match(r'(\d{2})([A-Z])$', sid)
                mnum = int(mm.group(1)) if mm else None
                storms.append({'id': sid, 'name': name, 'num': mnum,
                               'suffix': sid[-1:] if sid else '',
                               'genesis': (mnum is None or mnum >= 70),
                               'ref': obs_ref, 'members': members, 'ftype': ftype_map})
            except Exception as e:
                print(f"[DEBUG] ECMWF-OD: skipped a message ({type(e).__name__}: {e}).")
            finally:
                codes_release(m)
    return storms


# ------------------------------- storm assembly ----------------------------------------
def _assemble(storms, init, basin2, min_members=MIN_MEMBERS):
    """Build OUR storm's member set. Named/numbered storms match as whole messages
    (by name, else nearest observed fix <= NAMED_MATCH_DEG). Genesis features pool
    PER MEMBER across every 7x message in the basin, gated on first-fix time and
    distance (see module docstring for why the message ids can't be trusted).
    Returns (members{num:rec}, ftype{num:int|None}, how-string) or (None, None, why)."""
    if not storms:
        return None, None, 'no storms decoded'
    la0, lo0 = float(init['lat']), float(init['lon'])

    def _dist(la, lo):
        return math.hypot(la - la0, ((lo - lo0 + 180.0) % 360.0) - 180.0)

    def _first_ref(s):
        if s['ref']:
            return s['ref']
        r0 = next(iter(s['members'].values()))
        return (r0['lat'][0], r0['lon'][0])

    named = [s for s in storms if not s['genesis']]
    nm = str(init.get('name', '') or '').strip().upper()
    if nm and nm not in ('INVEST', 'TEST', 'GENESIS'):
        for s in named:
            if s['name'].upper() == nm:
                return s['members'], s['ftype'], f"named match {s['id']} {s['name']!r}"
    best, bd = None, 1e9
    for s in named:
        d = _dist(*_first_ref(s))
        if d < bd:
            bd, best = d, s
    if best is not None and bd <= NAMED_MATCH_DEG:
        return best['members'], best['ftype'], f"nearest named {best['id']} ({bd:.1f} deg)"

    sufs = _BASIN_SUFFIXES.get(basin2, ())
    pool, ftypes, src = {}, {}, {}
    for s in storms:
        if not s['genesis'] or s['suffix'] not in sufs:
            continue
        for memnum, rec in s['members'].items():
            f0 = rec['fhr'][0]
            d = _dist(rec['lat'][0], rec['lon'][0])
            if f0 > GATE_H or d > GATE_DEG:
                continue
            cur = pool.get(memnum)
            if cur is None or (f0, d) < cur[0]:
                pool[memnum] = ((f0, d), rec)
                ftypes[memnum] = s['ftype'].get(memnum)
                src[memnum] = s['id']
    if len(pool) >= min_members:
        members = {k: v[1] for k, v in pool.items()}
        from collections import Counter
        cts = Counter(src.values())
        how = "genesis pool " + "+".join(f"{c}x{i}" for i, c in sorted(cts.items()))
        return members, ftypes, how
    return None, None, (f"only {len(pool)} member track(s) near the fix "
                        f"(gate {GATE_DEG:.0f} deg/{GATE_H:.0f} h)")


# ------------------------------- ATCF emission -----------------------------------------
def _emit(basin2, num, dtg, tech, rec):
    out = []
    for k in range(len(rec['fhr'])):
        la, lo = rec['lat'][k], rec['lon'][k]
        lat_s = f"{abs(la) * 10:.0f}{'N' if la >= 0 else 'S'}"
        lon_e = lo % 360.0
        lon_s = f"{lon_e * 10:.0f}E" if lon_e <= 180 else f"{(360 - lon_e) * 10:.0f}W"
        out.append(f"{basin2}, {num}, {dtg}, 03, {tech}, {rec['fhr'][k]:3d}, "
                   f"{lat_s}, {lon_s}, {rec['vmax'][k]:3d}, {rec['mslp'][k]:4d}, XX")
    return out


def _fold_lons_to(lons, ref):
    """Fold longitudes onto the continuous frame within +/-180 deg of `ref`. Identity
    when every value is already within 180 deg of the reference, so it is a no-op away
    from the dateline."""
    return [ref + ((float(x) - ref + 180.0) % 360.0) - 180.0 for x in lons]


def _ens_mean(members):
    recs = [r for r in members.values() if r['fhr']]
    if not recs:
        return None
    fhrs = sorted({f for r in recs for f in r['fhr']})
    mean = {'fhr': [], 'lat': [], 'lon': [], 'vmax': [], 'mslp': []}
    ref_lon = None                       # running frame anchor: the previous tau's mean
    for fh in fhrs:
        la, lo, v, p = [], [], [], []
        for r in recs:
            if fh in r['fhr']:
                i = r['fhr'].index(fh)
                la.append(r['lat'][i]); lo.append(r['lon'][i])
                # 0 = the ATCF missing sentinel (a member that stopped reporting
                # intensity) -- keep those OUT of the mean or it drags toward 0.
                vv, pp = r['vmax'][i], r['mslp'][i]
                if vv > 0: v.append(vv)
                if pp > 0: p.append(pp)
        if len(la) >= max(2, int(0.25 * len(recs))):
            # The BUFR reports longitude in [-180, 180], so members that have crossed the
            # dateline come back as -172..-179 while the rest of the cloud sits at +176.
            # Averaging those RAW puts the mean thousands of km west of every member it is
            # made of -- WP13 PEILOU @18z 2026-08-09 had 4 of 15 members past 180 at 120 h
            # and the mean landed at 72.7E, drawing a straight line off the west edge of the
            # EPS and model-guidance plates. Fold each member onto one continuous frame
            # first, anchored on the previous tau's mean (a member cannot move 180 deg in
            # 6 h), so the mean stays inside the cloud and simply carries on past 180.
            # _emit re-folds to 0-360 and writes the E/W hemisphere, so a >180 mean is fine.
            base = ref_lon if ref_lon is not None else float(lo[0])
            mean_lon = float(np.mean(_fold_lons_to(lo, base)))
            ref_lon = mean_lon
            mean['fhr'].append(fh)
            mean['lat'].append(float(np.mean(la))); mean['lon'].append(mean_lon)
            mean['vmax'].append(int(round(np.mean(v))) if v else 0)
            mean['mslp'].append(int(round(np.mean(p))) if p else 0)
    return mean


def _dedup_against_deck(lines, existing_deck):
    """Drop any emitted line whose TECH the deck already carries at >= that line's dtg
    (official NCEP/NHC tracker rows for classified storms; also makes re-merges
    idempotent). Returns (kept_lines, n_dropped)."""
    if not existing_deck or not lines:
        return lines, 0
    have = {}
    for ln in existing_deck.splitlines():
        p = ln.split(',')
        if len(p) > 5:
            t = p[4].strip().upper()
            try:
                d = int(p[2].strip())
            except ValueError:
                continue
            if t:
                have[t] = max(have.get(t, 0), d)
    kept = []
    for ln in lines:
        p = ln.split(',')
        t = p[4].strip().upper()
        d = int(p[2].strip())
        if t in have and have[t] >= d:
            continue
        kept.append(ln)
    return kept, len(lines) - len(kept)


# --------------------------------- entry point -----------------------------------------
def fetch_ecmwf_od_atcf(storm_id, init, budget_s=BUDGET_S, existing_deck=''):
    """Splice-ready. init = {'dtg','lat','lon','vmax',['mslp'],['name']}. '' on ANY
    failure. Rows are stamped with the ECMWF cycle dtg (the init['dtg'] b-deck time is
    NOT used for stamping -- see module docstring). Pass the already-assembled a-deck
    text as existing_deck so official EEMN/EP## rows (classified storms) win."""
    t0 = time.monotonic()
    try:
        import eccodes  # noqa: F401
    except Exception as e:
        print(f"[DEBUG] ECMWF-OD: deps missing ({e}); pip install eccodes. Skipping.")
        return ''
    try:
        if not init or not np.isfinite(init.get('lat', np.nan)):
            print("[DEBUG] ECMWF-OD: no usable initial fix; skipping.")
            return ''
        basin2, num = _parse_storm(storm_id)
        if not basin2:
            print(f"[DEBUG] ECMWF-OD: unparseable storm_id {storm_id!r}; skipping.")
            return ''

        # Newest posted ENS cycle (posting lags the nominal time ~4 h).
        ens_path = chosen = None
        cyc = _floor6(datetime.now(timezone.utc) - timedelta(hours=4))
        for _ in range(LOOKBACK_CYCLES):
            if time.monotonic() - t0 > budget_s:
                break
            ens_path = _download_tf(cyc, 'enfo', _ens_step(cyc.hour))
            if ens_path:
                chosen = cyc
                break
            cyc -= timedelta(hours=6)
        if not chosen:
            print("[DEBUG] ECMWF-OD: no ENS tf posted in lookback window "
                  "(no active ECMWF TC, or feed lagging). Skipping.")
            return ''
        print(f"[DEBUG] ECMWF-OD: ENS cycle {chosen:%Y%m%d/%Hz}.")

        lines = []
        ens_members = ftypes = None
        n_mem = 0
        try:
            ens_members, ftypes, how = _assemble(_decode_bufr(ens_path), init, basin2)
            if ens_members:
                dtg_e = f"{chosen:%Y%m%d%H}"
                for memnum in sorted(ens_members):
                    ft = (ftypes or {}).get(memnum)
                    tech = TECH_CTRL if (ft in (0, 1) or memnum == 0) else _tech_perturbed(memnum)
                    lines += _emit(basin2, num, dtg_e, tech, ens_members[memnum])
                    n_mem += 1
                mean = _ens_mean(ens_members)
                if mean and mean['fhr']:
                    lines += _emit(basin2, num, dtg_e, TECH_MEAN, mean)
                print(f"[DEBUG] ECMWF-OD: ENS {how}; {n_mem} member tracks.")
            else:
                print(f"[DEBUG] ECMWF-OD: ENS storm not matched ({how}).")
        except Exception as e:
            print(f"[DEBUG] ECMWF-OD: ensemble decode failed ({type(e).__name__}: {e}).")
        finally:
            try: os.unlink(ens_path)
            except Exception: pass

        # REAL HRES deterministic: oper tf at the newest 00/12z cycle at/behind the ENS
        # cycle (no oper/scda tf exists at 06/18z). Feature numbering in the oper file is
        # independent of the ENS file, so it goes through the same position-gated assembly.
        det_src = None
        det_cyc = chosen if chosen.hour in (0, 12) else chosen - timedelta(hours=6)
        if time.monotonic() - t0 <= budget_s:
            det_path = _download_tf(det_cyc, 'oper', 360)
            if det_path:
                try:
                    dm, _dft, dhow = _assemble(_decode_bufr(det_path), init, basin2,
                                               min_members=1)
                    if dm:
                        rec = dm[sorted(dm)[0]]
                        lines += _emit(basin2, num, f"{det_cyc:%Y%m%d%H}", TECH_DET, rec)
                        det_src = f"HRES {det_cyc:%Hz} ({dhow})"
                except Exception as e:
                    print(f"[DEBUG] ECMWF-OD: deterministic decode failed "
                          f"({type(e).__name__}: {e}).")
                finally:
                    try: os.unlink(det_path)
                    except Exception: pass
        if not det_src and ens_members:
            ctrl = next((k for k in ens_members
                         if (ftypes or {}).get(k) in (0, 1) or k == 0), None)
            if ctrl is not None:
                lines += _emit(basin2, num, f"{chosen:%Y%m%d%H}", TECH_DET,
                               ens_members[ctrl])
                det_src = 'ENS-ctrl proxy'

        if not lines:
            print("[DEBUG] ECMWF-OD: storm not found in ECMWF tracks this cycle.")
            return ''
        lines, n_dropped = _dedup_against_deck(lines, existing_deck)
        if n_dropped:
            print(f"[DEBUG] ECMWF-OD: deck already carries {n_dropped} rows for these "
                  f"techs at >= our cycle (official tracker feed wins); spliced the rest.")
        if not lines:
            print("[DEBUG] ECMWF-OD: nothing to add (deck's official ECMWF rows are fresher).")
            return ''
        print(f"[DEBUG] ECMWF-OD: emitted {len(lines)} ATCF lines "
              f"(ECMF={det_src or 'absent'} + {n_mem} ENS members + mean; "
              f"{time.monotonic() - t0:.0f}s).")
        return "\n".join(lines)
    except Exception as e:
        print(f"[DEBUG] ECMWF-OD failed ({type(e).__name__}: {e}); continuing without it.")
        return ''


# --------------------------------- diagnostics -----------------------------------------
def sanity_check(path, init_lat, init_lon, basin2='AL'):
    """Decode a downloaded tf and print every message + the assembled member set for a
    fix at (init_lat, init_lon), so you can eyeball it against the board BEFORE trusting
    the aid. Usage: python ecmwf_od.py <tf.bufr> <lat> <lon> [AL]"""
    storms = _decode_bufr(path)
    print(f"messages decoded: {len(storms)}")
    for s in storms:
        print(f"  id={s['id']:>5s} name={s['name']!r:>10} genesis={s['genesis']} "
              f"ref={s['ref']} members={len(s['members'])}")
    members, ftypes, how = _assemble(storms, {'lat': init_lat, 'lon': init_lon},
                                     basin2, min_members=1)
    if not members:
        print(f"no members assembled ({how})."); return
    print(f"\nassembled: {how} -> {len(members)} member(s)")
    memnum = sorted(members)[0]
    rec = members[memnum]
    print(f"member {memnum}, first taus (fhr, lat, lon, vmax_kt, mslp_hPa):")
    for k in range(min(6, len(rec['fhr']))):
        print(f"  {rec['fhr'][k]:3d}  {rec['lat'][k]:5.1f}  {rec['lon'][k]:6.1f}  "
              f"{rec['vmax'][k]:3d}  {rec['mslp'][k]:4d}")
    mean = _ens_mean(members)
    if mean and mean['fhr']:
        pts = '  '.join(f"{f}h({la:.1f},{lo:.1f})"
                        for f, la, lo in list(zip(mean['fhr'], mean['lat'], mean['lon']))[:8])
        print(f"EEMN: {pts}")
    print("--> t0 should match your fix; the member cloud should hug the real storm.")


if __name__ == '__main__':
    import sys
    if len(sys.argv) >= 4:
        sanity_check(sys.argv[1], float(sys.argv[2]), float(sys.argv[3]),
                     sys.argv[4].upper() if len(sys.argv) > 4 else 'AL')
    else:
        print("usage: python ecmwf_od.py <tf.bufr> <init_lat> <init_lon> [basin2]")
