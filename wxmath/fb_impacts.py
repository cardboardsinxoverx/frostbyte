#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""Operational impacts band for FrostByte meteograms.

Scores every forecast hour 0..1 for each impact category, then draws the
categories as horizontal stoplight strips that share the meteogram's time
axis -- green through amber to red, blended smoothly so the gradient shifts
with the timing of the impact rather than snapping at block edges (the old
II MEF PowerPoint matrix, computed instead of eyeballed).

Categories and their drivers (thresholds are the amber onset -> full red):

PERSONNEL  -- anyone working or standing outside
  HEAT  heat index 85 -> 103 F          COLD  wind chill 25 -> -10 F
                                              (dry bulb backs it in calm air)
  WIND  gusts 25 -> 45 kt (sus 20->35)  TSTM  thunder prob 10 -> 60 %
  RAIN  0.05 -> 0.35 in/hr (caps amber-high: rain alone soaks, not injures)
  SNOW  0.10 -> 1.00 in/hr (same cap)   ICE   any glaze -> 0.08 in/hr, or
                                              freezing precip in the wx blocks

LOGISTICS  -- surface movement: convoys, trucking, the commute
  FOG   vis 5 -> 0.5 SM                 RAIN  0.15 -> 0.50 in/hr (hydroplaning)
  SNOW  0.10 -> 0.75 in/hr              ICE   any glaze -> 0.04 in/hr
  WIND  gusts 30 -> 50 kt (high-profile vehicles)

AVIATION   -- terminal-area ops at the meteogram's field
  IFR   ceiling 3500/3000/1000/500/200 ft and vis 6/5/3/1/0.5 SM stepped
        through MVFR/IFR/LIFR severities  TSTM  thunder prob 10 -> 50 %
  WIND  gusts 20 -> 35 kt (sus 18->30)  SNOW  0.05 -> 0.50 in/hr (deice/braking)
  ICING cloud >= 60% and -12..+2 C and moist -> amber; freezing precip -> red

UTILITIES  -- the civilian add: the grid, the lines, low-lying roads
  WIND  gusts 35 -> 55 kt               ICE   6-hr accretion 0.10 -> 0.40 in
  TSTM  thunder prob 20 -> 70 %         FLOOD 6-hr QPF 1.5 -> 3.0 in
  HEAT  heat index 98 -> 112 F (capped amber: strain, not failure)

MARINE     -- boat ops, harbor movement, deck work; drawn ONLY when the
             caller flags the site coastal (is_coastal), so an inland
             meteogram never grows a Marine row off a windy front
  WIND  the small-craft ladder, not a straight ramp: SCA at 22 kt sustained
        is amber, gale (34) 0.78, storm force (48) red; gusts walk 30/43/58
  FOG   vis 3 -> 0.5 SM (pilotage/harbor transit)
  TSTM  thunder prob 10 -> 60 % (deck, crane, and fueling ops)
  SPRAY freezing spray: air <= 28 F with wind 15 -> 34 kt (red by the heavy
        freezing-spray criterion, so cold gales read SPRAY, not WIND)

The severity for a category is the max over its rules, and the winning rule is
stamped on the strip wherever an amber-or-worse run persists -- as METAR/TAF
coding, so the band reads like a forecast: the issued group straight from the
nearest active TAF when the hour is inside its validity (TSRA, -SHRA, OVC006,
G28KT), a METAR-style synthesis from the grid beyond it, and plain HEAT / COLD
/ FLOOD tags for the hazards METAR has no code for.

Everything degrades gracefully: a column the grid didn't serve scores zero
through that rule, never raises.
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

import numpy as np
import pandas as pd
import matplotlib.colors as mcolors
import matplotlib.dates as mdates
from matplotlib.patches import Patch, Rectangle

# Green -> yellow-green -> amber -> orange -> red. The intermediate stops keep
# the blend rich (a straight green->red lerp muddies to brown in the middle).
IMPACT_CMAP = mcolors.LinearSegmentedColormap.from_list(
    'fb_impact', ['#1FA75A', '#7FBF3F', '#F2C037', '#EF7B2E', '#E03C3C'])

# Severity at/above which a run of hours earns a driver tag on the strip.
TAG_THRESH = 0.45

# Row-stack geometry (axes fraction). The gap between strips is an absolute
# fraction so the meteogram's four-or-five category band breathes -- but the
# stack pays n+1 of them, so a fixed 0.10 eats the whole panel by NINE rows
# (height lands on exactly 0.0 and every strip silently vanishes) and goes
# negative past that. Capping the gap at a share of the row pitch keeps the
# strips at half the panel no matter how many rows a storm board earns; the cap
# only binds beyond five rows, so the meteogram band is untouched.
STRIP_GAP = 0.10
STRIP_GAP_BUDGET = 0.50        # total gap space, ceiling on n+1 gaps


def strip_geometry(n):
    """(gap, height) in axes fraction for a stack of `n` impact strips, so the
    panel renderer and anything aligning to its rows share one source."""
    n = max(int(n), 1)
    gap = min(STRIP_GAP, STRIP_GAP_BUDGET / (n + 1))
    return gap, (1.0 - gap * (n + 1)) / n


# Category wind sensitivities (kt), shared with the TC landfall products
# (tc_impacts) so the meteogram band and the storm boards can never disagree
# on when wind alone moves a category. Ramp pairs are (amber-onset, full-red)
# fed to _ramp. Marine instead walks fixed severity stops down the
# small-craft -> gale -> storm ladder, because one linear ramp cannot put SCA
# at amber AND storm force at red.
WIND_RAMPS = {
    'Personnel': {'gust': (25, 45), 'sustained': (20, 35)},
    'Logistics': {'gust': (30, 50)},
    'Aviation':  {'gust': (20, 35), 'sustained': (18, 30)},
    'Utilities': {'gust': (35, 55)},
}
MARINE_WIND_SUS = ([12.0, 22.0, 34.0, 48.0], [0.0, TAG_THRESH, 0.78, 1.0])
MARINE_WIND_GST = ([20.0, 30.0, 43.0, 58.0], [0.0, TAG_THRESH, 0.78, 1.0])

# Flight-restriction severities on the standard MVFR/IFR/LIFR breaks. Module
# constants so the Aviation score and the tag that explains it can never drift
# apart.
_CIG_BREAKS = ([200, 500, 1000, 3000, 3500], [1.0, 0.8, 0.55, 0.30, 0.0])
_VIS_BREAKS = ([0.5, 1.0, 3.0, 5.0, 6.0], [1.0, 0.8, 0.55, 0.30, 0.0])


def _ramp(x, start, full):
    """Piecewise-linear severity: 0 at/below `start`, 1 at/beyond `full`.
    `start` > `full` flips the sense for lower-is-worse variables (visibility,
    wind chill). NaN scores 0 -- missing data is never an impact."""
    x = np.asarray(x, dtype=float)
    with np.errstate(invalid='ignore'):
        sev = (x - start) / (full - start)
    sev = np.where(np.isnan(sev), 0.0, np.clip(sev, 0.0, 1.0))
    return sev


def _ladder(x, breaks):
    """np.interp over fixed (kt, severity) stops with NaN scoring 0 -- interp
    would otherwise propagate NaN, and missing data is never an impact."""
    x = np.asarray(x, dtype=float)
    return np.interp(np.where(np.isnan(x), -1e9, x), *breaks)


def wind_rule_severity(name, gust, sustained=None):
    """Severity 0..1 that wind ALONE gives category `name` -- the single
    source of truth behind both the meteogram band and tc_impacts' landfall
    boards. Ramp categories take the worse of their gust/sustained ramps;
    Marine takes the worse of its two ladders."""
    if name == 'Marine':
        sev = _ladder(gust, MARINE_WIND_GST)
        if sustained is not None:
            sev = np.maximum(sev, _ladder(sustained, MARINE_WIND_SUS))
        return sev
    r = WIND_RAMPS[name]
    sev = _ramp(gust, *r['gust'])
    if sustained is not None and 'sustained' in r:
        sev = np.maximum(sev, _ramp(sustained, *r['sustained']))
    return sev


_COASTAL_CACHE = {}
_LAND_TEST = None      # lazy: STRtree-backed point-over-land test, or False


def _own_land_test():
    """Build (once) a land test from the cartopy-cached Natural Earth 10m land
    polygons. Returns a callable or None; never raises -- without geometry the
    Marine row simply stays off."""
    global _LAND_TEST
    if _LAND_TEST is not None:
        return _LAND_TEST or None
    try:
        import cartopy.io.shapereader as shpreader
        from shapely.strtree import STRtree
        from shapely.geometry import Point
        path = shpreader.natural_earth(resolution='10m', category='physical',
                                       name='land')
        tree = STRtree([g for g in shpreader.Reader(path).geometries()
                        if g is not None])

        def _test(lat, lon):
            lon = ((float(lon) + 180.0) % 360.0) - 180.0
            return len(tree.query(Point(lon, float(lat)),
                                  predicate='intersects')) > 0
        _LAND_TEST = _test
    except Exception:
        _LAND_TEST = False
    return _LAND_TEST or None


def is_coastal(lat, lon, ring_nm=12.0, over_land_fn=None):
    """True when open water lies within `ring_nm` of the point -- the gate for
    the Marine impacts row. Probes the point plus an 8-point ring against the
    Natural Earth land polygons. `over_land_fn(lat, lon) -> bool` lets a
    caller that already carries a land index (tc_impacts) inject it instead of
    this module building a second one. No geometry available -> False."""
    try:
        lat, lon = float(lat), float(lon)
    except (TypeError, ValueError):
        return False
    key = (round(lat, 2), round(lon, 2), float(ring_nm))
    if over_land_fn is None and key in _COASTAL_CACHE:
        return _COASTAL_CACHE[key]
    test = over_land_fn or _own_land_test()
    if test is None:
        return False
    try:
        wet = not test(lat, lon)
        if not wet:
            dlat = ring_nm / 60.0
            dlon = dlat / max(np.cos(np.deg2rad(lat)), 0.1)
            for az in range(0, 360, 45):
                a = np.deg2rad(az)
                if not test(lat + dlat * np.cos(a), lon + dlon * np.sin(a)):
                    wet = True
                    break
        if over_land_fn is None:
            _COASTAL_CACHE[key] = wet
        return wet
    except Exception:
        return False


def _col(df, name, default=np.nan):
    # copy=True: to_numpy can hand back a live view of the DataFrame block,
    # which is read-only under pandas 3 copy-on-write and, worse, writable
    # straight into the caller's df under pandas 2.
    if name in df.columns:
        return pd.to_numeric(df[name], errors='coerce').to_numpy(dtype=float, copy=True)
    return np.full(len(df), default, dtype=float)


# NWS coverage qualifiers, scaled to how much of the hour the phenomenon
# actually owns. Anything unrecognized lands mid-scale rather than at zero.
_COVERAGE_W = {
    'definite': 1.0, 'numerous': 0.85, 'likely': 0.85, 'widespread': 1.0,
    'areas': 0.60, 'chance': 0.55, 'scattered': 0.55, 'patchy': 0.45,
    'slight_chance': 0.35, 'isolated': 0.35, 'few': 0.30,
}


def _wx_features(df):
    """Coverage-weighted flags from the gridded present-weather blocks: thunder,
    fog (freezing fog scored worse), and freezing rain/drizzle. These back up
    the numeric grids -- many WFOs leave visibility unpopulated outside events,
    so the word 'fog' in the weather block is often the only vis signal."""
    n = len(df)
    thunder = np.zeros(n)
    fog = np.zeros(n)
    freezing = np.zeros(n)
    kinds = [set() for _ in range(n)]
    wx_col = df['weather'] if 'weather' in df.columns else [None] * n
    for i, wx in enumerate(wx_col):
        if not isinstance(wx, list):
            continue
        for w in wx:
            if not isinstance(w, dict):
                continue
            kind = (w.get('weather') or '')
            kinds[i].add(kind)
            cov = _COVERAGE_W.get(w.get('coverage'), 0.55)
            if 'thunder' in kind:
                thunder[i] = max(thunder[i], cov)
            if 'fog' in kind:
                fog[i] = max(fog[i], 0.9 if 'freezing' in kind else cov * 0.65)
            if 'freezing' in kind and ('rain' in kind or 'drizzle' in kind):
                freezing[i] = max(freezing[i], cov)
            # Sleet glazes less than freezing rain but still ices roads and
            # implies a melting layer aloft, so it rides the same flag, derated.
            if 'ice_pellets' in kind or 'sleet' in kind:
                freezing[i] = max(freezing[i], cov * 0.7)
    return {'thunder': thunder, 'fog': fog, 'freezing': freezing, 'kinds': kinds}


def _category(name, rules):
    """Collapse [(driver, sev_array), ...] to the per-hour max and the winning
    rule's driver key for each hour."""
    stack = np.vstack([sev for _tag, sev in rules])
    sev = stack.max(axis=0)
    which = stack.argmax(axis=0)
    tags = [rules[k][0] if sev[i] > 0 else '' for i, k in enumerate(which)]
    return {'name': name, 'sev': sev, 'tags': tags}


# --- METAR/TAF coding of the driver tags -------------------------------------

def _pick_tok(tokens, wants, avoid=()):
    """First TAF weather token containing any of `wants` and none of `avoid`,
    heaviest first: '+' beats plain beats '-'.

    VC groups are dropped: 'in the vicinity' means the phenomenon is 5-10 SM
    from the field, NOT at the point whose grid values colored the strip, so a
    VC token must never label the run. Returning None hands the hour to
    _synth_code, which describes the grid (and issues VCTS itself for
    low-severity thunder)."""
    def rank(t):
        return {'+': 0}.get(t[:1], 2 if t.startswith('-') else 1)
    for tok in sorted((t for t in tokens if not t.startswith('VC')), key=rank):
        if any(w in tok for w in wants) and not any(a in tok for a in avoid):
            return tok
    return None


def _taf_code(driver, st, row_name=''):
    """The issued code for this driver from an hourly TAF state, or None.
    Overlay (TEMPO/PROB) tokens are checked first -- that is where the TS
    usually lives."""
    if st is None:
        return None
    toks = list(st.get('ovl_wx') or []) + list(st.get('wx') or [])
    if driver == 'TSTM':
        return _pick_tok(toks, ('TS',))
    if driver == 'RAIN':
        return _pick_tok(toks, ('RA', 'DZ', 'SH'), avoid=('TS', 'FZ'))
    if driver == 'SNOW':
        return _pick_tok(toks, ('SN', 'SG'))
    if driver == 'ICE':
        return _pick_tok(toks, ('FZRA', 'FZDZ', 'PL'))
    if driver == 'FOG':
        return _pick_tok(toks, ('FG',)) or _pick_tok(toks, ('BR', 'HZ'))
    if driver == 'IFR':
        # A TEMPO 1/2SM FG can out-restrict the prevailing group it rides on,
        # so the overlay's vis/ceiling compete with the base values.
        cig, cig_tok = st.get('cig_ft'), st.get('cig_tok')
        ocig = st.get('ovl_cig_ft')
        if ocig is not None and (cig is None or ocig < cig):
            cig, cig_tok = ocig, st.get('ovl_cig_tok')
        vis, vis_tok = st.get('vis_sm'), st.get('vis_tok')
        ovis = st.get('ovl_vis_sm')
        if ovis is not None and (vis is None or ovis < vis):
            vis, vis_tok = ovis, st.get('ovl_vis_tok')
        cig_ok = cig is not None and cig <= 3000 and cig_tok
        vis_ok = vis is not None and vis <= 5 and vis_tok
        if cig_ok and vis_ok:
            # Stamp whichever restriction actually made the hour bad: 1/4SM
            # under a 3000 ft deck must read the visibility.
            return (vis_tok if np.interp(vis, *_VIS_BREAKS) >
                    np.interp(cig, *_CIG_BREAKS) else cig_tok)
        if cig_ok:
            return cig_tok
        if vis_ok:
            return vis_tok
        return _pick_tok(toks, ('FG', 'BR'))
    if driver == 'WIND':
        # The WIND rules score surface wind only, so the gust group is the
        # code that explains the strip. LLWS never feeds the score and is an
        # aviation-only hazard: it tags the Aviation row, and only when the
        # TAF issues no gust group.
        if st.get('gust'):
            return f"G{st['gust']}KT"
        if row_name == 'Aviation' and st.get('llws'):
            return 'LLWS'
        return None
    return None


def _synth_code(driver, i, sev, ctx):
    """METAR-style code from the gridded data for hours (or drivers) the TAF
    does not cover. Rain intensity uses the coding breaks (0.10 / 0.30 in/hr);
    snow uses rate proxies for the visibility-based official breaks."""
    if driver == 'TSTM':
        if ctx['rain'][i] >= 0.01:
            return '+TSRA' if ctx['rain'][i] > 0.30 else 'TSRA'
        return 'VCTS' if sev < 0.5 else 'TS'
    if driver == 'RAIN':
        r = ctx['rain'][i]
        k = ctx['kinds'][i]
        if any('freezing' in x for x in k):
            return 'FZRA'
        tw = ctx['twb'][i]
        if any('snow' in x for x in k) or (not np.isnan(tw) and tw <= 32.0):
            # QPF is liquid-equivalent and the snow grid is zero in exactly
            # this case, so the liquid rate has to grade the intensity.
            return '-SN' if r < 0.10 else ('SN' if r <= 0.30 else '+SN')
        return '-RA' if r < 0.10 else ('RA' if r <= 0.30 else '+RA')
    if driver == 'SNOW':
        s = ctx['snow'][i]
        return '-SN' if s < 0.3 else ('SN' if s <= 0.8 else '+SN')
    if driver == 'ICE':
        k = ctx['kinds'][i]
        if any('ice_pellets' in x or 'sleet' in x for x in k):
            return 'PL'
        if any('freezing_drizzle' in x for x in k):
            return 'FZDZ'
        return 'FZRA'
    if driver == 'FOG':
        k = ctx['kinds'][i]
        if any('freezing_fog' in x for x in k):
            return 'FZFG'
        v = ctx['vis'][i]
        if not np.isnan(v) and v <= 0.75:
            return 'FG'
        # The vis grid is unserved at many WFOs and fills to 10 SM, so the
        # weather block is the only signal; BR would claim a 5/8 SM floor
        # nothing ever reported.
        if (np.isnan(v) or v >= 6) and any('fog' in x for x in k):
            return 'FG'
        return 'BR'
    if driver == 'IFR':
        c = ctx['cig'][i]
        if not np.isnan(c) and c <= 3000:
            amt = 'OVC' if ctx['sky'][i] >= 90 else 'BKN'
            return f"{amt}{min(round(c / 100.0), 999):03d}"
        v = ctx['vis'][i]
        if not np.isnan(v) and v <= 6:
            return 'FG' if v <= 0.75 else 'BR'
        k = ctx['kinds'][i]
        if any('freezing_fog' in x for x in k):
            return 'FZFG'
        if any('fog' in x for x in k):
            return 'FG'
        return 'IFR'
    if driver == 'WIND':
        g, s = ctx['gst'][i], ctx['spd'][i]
        if not np.isnan(g) and g > (0 if np.isnan(s) else s) + 5:
            return f"G{g:.0f}KT"
        return f"{s:.0f}KT" if not np.isnan(s) else 'WIND'
    if driver == 'ICING':
        return 'ICG'
    return driver                                # HEAT / COLD / FLOOD / SPRAY


def _apply_codes(rows, times, ctx, taf):
    """Swap each row's internal driver keys for METAR/TAF codes: the issued
    TAF group when the hour falls inside the active TAF and it carries a
    matching phenomenon, the grid synthesis otherwise."""
    hourly = (taf or {}).get('hourly') or {}
    for row in rows:
        coded = []
        for i, driver in enumerate(row['tags']):
            if not driver:
                coded.append('')
                continue
            st = hourly.get(times[i])
            code = _taf_code(driver, st, row['name']) or _synth_code(
                driver, i, row['sev'][i], ctx)
            coded.append(code)
        row['tags'] = coded


def compute_impact_rows(df, taf=None, marine=False):
    """Score the hourly forecast DataFrame into the impact categories.
    Returns a list of {'name', 'sev', 'tags'} dicts, display order top-first.
    `taf` is an fb_taf.fetch_nearest_taf() decode (or None): hours inside its
    validity take their tag codes from the issued TAF groups; everything else
    gets a METAR-style synthesis from the grid. `marine=True` (the caller's
    is_coastal verdict) adds the Marine row between Aviation and Utilities --
    surface, air, and sea modes first, then infrastructure."""
    hi = _col(df, 'heat_index')
    wc = _col(df, 'wind_chill')
    spd = _col(df, 'wind_speed')
    gst = _col(df, 'wind_gusts')
    rain = _col(df, 'precip_in', 0.0)
    snow = _col(df, 'snow_in', 0.0)
    ice = _col(df, 'ice_in', 0.0)
    vis = _col(df, 'vis_sm')
    cig = _col(df, 'ceiling_ft')
    pot = _col(df, 'thunder_prob', 0.0)
    sky = _col(df, 'skyCover', 0.0)
    rh = _col(df, 'relativeHumidity', 0.0)
    pop = _col(df, 'probabilityOfPrecipitation', 0.0)
    t_c = _col(df, 'temperature')
    wx = _wx_features(df)

    rain = np.nan_to_num(rain)
    snow = np.nan_to_num(snow)
    ice = np.nan_to_num(ice)
    pot = np.nan_to_num(pot)

    # Rolling 6-hr loads: ice accretion stresses lines by what has ACCUMULATED,
    # and flooding answers to storm-total rate, not any single hour. The window
    # sees only chart hours, so an event already underway at t0 spins up from
    # zero -- the per-hour rate rules still carry those first hours.
    ice6 = pd.Series(ice).rolling(6, min_periods=1).sum().to_numpy()
    rain6 = pd.Series(rain).rolling(6, min_periods=1).sum().to_numpy()

    # Wind chill is undefined in calm air (and above 50 F); calm-air cold
    # exposure is just the dry bulb, so it backs the ramp where WC is NaN.
    t_f = _col(df, 'tempF')
    cold = np.where(np.isnan(wc), t_f, wc)

    personnel = _category('Personnel', [
        ('HEAT', _ramp(hi, 85, 103)),
        ('COLD', _ramp(cold, 25, -10)),
        ('WIND', wind_rule_severity('Personnel', gst, spd)),
        ('TSTM', np.maximum(_ramp(pot, 10, 60), wx['thunder'])),
        ('RAIN', np.minimum(_ramp(rain, 0.05, 0.35), 0.65)),
        ('SNOW', np.minimum(_ramp(snow, 0.10, 1.00), 0.70)),
        ('ICE',  np.maximum(_ramp(ice, 0.0, 0.08), wx['freezing'] * 0.85)),
    ])

    logistics = _category('Logistics', [
        ('FOG',  np.maximum(_ramp(vis, 5.0, 0.5), wx['fog'])),
        ('RAIN', _ramp(rain, 0.15, 0.50)),
        ('SNOW', _ramp(snow, 0.10, 0.75)),
        ('ICE',  np.maximum(_ramp(ice, 0.0, 0.04), wx['freezing'] * 0.9)),
        ('WIND', wind_rule_severity('Logistics', gst, spd)),
    ])

    # Flight category stepped through the standard MVFR/IFR/LIFR breaks; the
    # NaN fill (unlimited / 10 SM) means an unserved grid scores clean VFR and
    # the weather-block fog term carries fog events at vis-silent offices.
    cig_sev = np.interp(np.where(np.isnan(cig), 1e5, cig), *_CIG_BREAKS)
    vis_sev = np.interp(np.where(np.isnan(vis), 10.0, vis), *_VIS_BREAKS)
    icing = np.where((sky >= 60) & (t_c <= 2) & (t_c >= -12) &
                     ((rh >= 80) | (pop >= 40)), 0.55, 0.0)
    icing = np.maximum(icing, np.maximum(wx['freezing'], _ramp(ice, 0.0, 0.03)))

    aviation = _category('Aviation', [
        ('IFR',   np.maximum(np.maximum(cig_sev, vis_sev), wx['fog'])),
        ('TSTM',  np.maximum(_ramp(pot, 10, 50), wx['thunder'])),
        ('WIND',  wind_rule_severity('Aviation', gst, spd)),
        ('ICING', icing),
        ('SNOW',  _ramp(snow, 0.05, 0.50)),
    ])

    # "Utilities", not "Power & Infra": a forecaster read "Infra" as infrared,
    # and next to satellite products that ambiguity is real. Also no wider
    # than "Logistics", so the left margin holds without a two-line wrap.
    infra = _category('Utilities', [
        ('WIND',  wind_rule_severity('Utilities', gst, spd)),
        ('ICE',   _ramp(ice6, 0.10, 0.40)),
        ('TSTM',  np.maximum(_ramp(pot, 20, 70), wx['thunder'] * 0.85)),
        ('FLOOD', _ramp(rain6, 1.5, 3.0)),
        ('HEAT',  np.minimum(_ramp(hi, 98, 112), 0.55)),
    ])

    rows = [personnel, logistics, aviation, infra]
    if marine:
        # Freezing spray needs cold AIR over open water plus wind to loft it;
        # 28 F is where seawater spray starts to accrete on deck steel. The
        # ramp pins red by 34 kt because ~30 kt in sub-28 F air is the heavy
        # freezing-spray criterion (capsize-class icing) -- harsher than the
        # plain wind ladder, so cold-gale hours tag SPRAY, not WIND.
        spray = np.where(np.nan_to_num(t_f, nan=99.0) <= 28.0,
                         _ramp(spd, 15, 34), 0.0)
        marine_cat = _category('Marine', [
            ('WIND',  wind_rule_severity('Marine', gst, spd)),
            ('FOG',   np.maximum(_ramp(vis, 3.0, 0.5), wx['fog'] * 0.9)),
            ('TSTM',  np.maximum(_ramp(pot, 10, 60), wx['thunder'])),
            ('SPRAY', spray),
        ])
        rows.insert(3, marine_cat)      # ground / air / SEA modes, then infra
    times = [t.to_pydatetime() if hasattr(t, 'to_pydatetime') else t
             for t in df['time']] if 'time' in df.columns else [None] * len(df)
    # Wet bulb decides synthesized rain vs snow coding; dry bulb backs it the
    # same way it backs the COLD ramp.
    twb = _col(df, 'wet_bulb')
    twb = np.where(np.isnan(twb), t_f, twb)
    ctx = {'rain': rain, 'snow': snow, 'ice': ice, 'vis': vis, 'cig': cig,
           'sky': sky, 'gst': gst, 'spd': spd, 'twb': twb,
           'kinds': wx['kinds']}
    _apply_codes(rows, times, ctx, taf)
    return rows


def _tag_runs(ax, x, row, y0, y1, text_outline):
    """Stamp the driver tag once per contiguous amber-or-worse run (2 h+ so a
    single-hour blip doesn't earn a label), centered on the run."""
    sev = row['sev']
    above = sev >= TAG_THRESH
    n = len(sev)
    i = 0
    while i < n:
        if not above[i]:
            i += 1
            continue
        j = i
        while j + 1 < n and above[j + 1]:
            j += 1
        if j > i:
            k = i + int(np.argmax(sev[i:j + 1]))
            ax.text(x[(i + j) // 2], (y0 + y1) / 2.0, row['tags'][k],
                    ha='center', va='center', fontsize=8.5, fontweight='bold',
                    color='white', path_effects=text_outline, zorder=4,
                    clip_on=True)
        i = j + 1


def draw_impacts_panel(ax, times, rows, accent='#00BFFF', text_outline=None):
    """Render the impact rows as gradient strips on `ax` (which shares the
    meteogram's time axis). Returns (handles, labels) for a caption legend."""
    x = mdates.date2num([t.to_pydatetime() if hasattr(t, 'to_pydatetime') else t
                         for t in times])
    # Pad the extent by half a sample step so each pixel's CENTER lands on its
    # hour -- otherwise the strip colors sit up to 30 minutes off the traces in
    # the panels below. No set_xlim here: the axis is shared with the whole
    # panel stack, and pinning it would strip everyone's x margins.
    half = (x[-1] - x[0]) / (len(x) - 1) / 2.0 if len(x) > 1 else 1.0 / 48.0
    t0, t1 = float(x[0]) - half, float(x[-1]) + half
    n = len(rows)
    gap, h = strip_geometry(n)
    ax.set_ylim(0, 1)

    centers = []
    for i, row in enumerate(rows):
        y1 = 1.0 - gap * (i + 1) - h * i
        y0 = y1 - h
        # Bilinear interpolation is the gradient: hourly scores blend into each
        # other so the color shifts with the timing of the impact.
        ax.imshow(row['sev'][None, :], aspect='auto', extent=[t0, t1, y0, y1],
                  cmap=IMPACT_CMAP, vmin=0.0, vmax=1.0,
                  interpolation='bilinear', zorder=2)
        ax.add_patch(Rectangle((t0, y0), t1 - t0, h, fill=False,
                               edgecolor='#0B1622', linewidth=1.2, zorder=3))
        centers.append((y0 + y1) / 2.0)
        _tag_runs(ax, x, row, y0, y1, text_outline)

    ax.set_yticks(centers)
    ax.set_yticklabels([r['name'] for r in rows], fontsize=9,
                       fontweight='bold', color='white')
    if text_outline:
        for lbl in ax.get_yticklabels():
            lbl.set_path_effects(text_outline)
    ax.tick_params(axis='y', length=0)
    ax.tick_params(axis='x', labelbottom=False, length=0)

    handles = [Patch(facecolor=IMPACT_CMAP(v), edgecolor='#0B1622')
               for v in (0.0, 0.5, 1.0)]
    labels = ['Low impact', 'Moderate impact', 'Severe impact']
    return handles, labels
