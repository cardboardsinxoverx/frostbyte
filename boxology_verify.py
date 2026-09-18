#!/usr/bin/env python3
"""boxology_verify.py — the boxology measured against real GFS grids.

WHY THIS EXISTS, and what it found. fb_boxology derives its advection in closed
form, and docs/theory ch. 21 asserts the derivation. Neither says whether the
shortcut survives contact with a real atmosphere, and the answer turned out to
be worth having in three separate pieces -- two of which are good news for the
technique and one of which kills an obvious product nobody should build.

  1. FIDELITY. Does reading the advection off two contour families actually
     measure the advection? Against the model's OWN layer-mean wind, on its own
     grid: correlation +0.94. The identity holds on real data. The amplitude
     runs about 1.39x strong, and that is explained rather than mysterious --
     the geostrophic wind at 1000 hPa is 7.4 m/s rms where the model's actual
     1000 hPa wind is 5.2, because the real near-surface wind is frictionally
     retarded and backed across the isobars. Notably the boxology's V0 lands
     almost exactly on the model's 850 mb wind (7.2 m/s), which is the first
     level above the friction layer -- so what the two contour families are
     really measuring is the 850 mb thermal advection, the field the chart
     already draws barbs for.

  2. ATTRIBUTION. Is that advection the local temperature tendency? No, and not
     nearly. Against a centered 6-hour thickness tendency the regression slope
     is 0.31: advection over-predicts the actual change by more than three
     times, consistently across smoothing scales from 40 to 330 km. Roughly two
     thirds of every advective signal is canceled -- adiabatic cooling by the
     ascent that the warm advection itself forces, the compensation the QG
     omega equation ties together. This is a property of the atmosphere, not a
     defect of the boxology: the model's own full-wind advection is canceled
     just as hard (slope 0.33).

     The pleasant surprise inside it: the boxology's GEOSTROPHIC advection
     tracks the net tendency BETTER than the model's total advection does
     (correlation +0.50 against +0.41). Restricting the identity to the
     geostrophic wind is not a compromise -- the ageostrophic advection it
     leaves out is disproportionately the part that gets adiabatically
     canceled, so throwing it away moves the answer closer to the truth.

  3. CONSEQUENCE. A kinematic forecast -- take the advection rate, multiply by
     a time step, call it a temperature forecast -- therefore has NEGATIVE
     skill against persistence at every lead tested (SS -0.74 at 6 h, -0.87 at
     12 h, -2.3 at 24 h). It is not a small error; it is a forecast three times
     too large. This harness prints that row on purpose, so the next person to
     have the idea can read the number instead of rediscovering it.

     Scaled by the measured compensation the same operator turns slightly
     positive (SS about +0.12 at 6 h), and that scaling is NOT applied anywhere
     in the suite. A coefficient regressed against GFS is exactly the corrected
     guess fb_boxology refuses when it fades rather than applying a
     gradient-wind ratio; it is reported here as a measurement and left out of
     the module.

HOW IT IS SCORED. On the points where the technique agreed to speak --
fb_boxfcst withholds an answer wherever the premise fails along a trajectory --
with coverage printed beside every number, because a score on 70% of a window
is a different claim from a score on all of it. Weighted by cos(lat), or the
poleward rows decide a continental score. The tendency is a CENTERED difference
about the analysis hour, not a one-sided one: a forward difference charges the
advection for half a step of pattern motion it never claimed.

    python boxology_verify.py                       # the whole report
    python boxology_verify.py --window europe
    python boxology_verify.py --skip-skill --json out.json
"""
import argparse
import json
import logging
import sys

import numpy as np
from scipy.ndimage import gaussian_filter

import fb_boxfcst as bf
import fb_boxology as bx
import fb_gfsbox as gb

log = logging.getLogger("boxology_verify")

# The fetch box is deliberately much bigger than the scoring window. A 24-hour
# trajectory at 30 m/s reaches back 2,600 km, so a window scored on its own
# extent would have its whole upwind third flagged "air came from off the
# chart" -- and the operator would then be scored only where the flow was slow,
# which is exactly where advection has least to say.
WINDOWS = {
    'conus': {'fetch': (-170.0, -40.0, 12.0, 72.0),
              'score': (-125.0, -67.0, 25.0, 52.0)},
    'europe': {'fetch': (-70.0, 60.0, 20.0, 75.0),
               'score': (-12.0, 32.0, 36.0, 62.0)},
    'pacific': {'fetch': (110.0, 240.0, 12.0, 72.0),
                'score': (150.0, 205.0, 25.0, 55.0)},
}

LEVELS = (1000, 850, 700, 500)
Z_FIELDS = [gb.isobaric('z500', 'HGT', 'gh', 500),
            gb.isobaric('z1000', 'HGT', 'gh', 1000)]
WIND_FIELDS = Z_FIELDS + [gb.isobaric(f'{c}{lev}', v, c, lev)
                          for lev in LEVELS
                          for c, v in (('u', 'UGRD'), ('v', 'VGRD'))]

# The chart's own recipe, so the technique is measured on the fields a
# forecaster is actually looking at: fb_meso_global.build_thickness_tile's
# thickness (smoothed 1.5 sigma) and weather_maps' MSLP (1000 + Z1000/8).
THK_SIGMA = 1.5
MSLP_SIGMA = 3.0

# The centered tendency's half-window, hours. Six hours centered on the
# analysis is the shortest span GFS posts on both sides at every cycle, and
# short enough that the pattern has not reorganized inside it.
TEND_HALF_H = 3


def _thk(box, sigma=THK_SIGMA):
    return gaussian_filter((np.asarray(box['z500']) - np.asarray(box['z1000']))
                           / 10.0, sigma=sigma)


def _mslp(box):
    return 1000.0 + np.asarray(box['z1000']) / 8.0


def _mesh(box):
    return np.meshgrid(np.asarray(box['lon']), np.asarray(box['lat']))


def _grab(extent, fhr, tag, cycle=None):
    box = gb.fetch(extent, Z_FIELDS, tag, fhr=fhr, cycle=cycle, pad=0.0)
    if box is None:
        raise SystemExit(f"boxology_verify: GFS f{fhr:03d} unavailable; "
                         "try again shortly.")
    return box


def _window_mask(lon2d, lat2d, score):
    lo0, lo1, la0, la1 = score
    lon = np.mod(lon2d - lo0, 360.0) + lo0
    return (lon >= lo0) & (lon <= lo1) & (lat2d >= la0) & (lat2d <= la1)


class _Stats:
    """Weighted correlation, regression slope and rms over one fixed mask.

    One object per comparison region so every number in the report is taken on
    exactly the same points -- the alternative is a table whose rows quietly
    disagree about which grid cells they describe.
    """

    def __init__(self, weights, mask):
        self.w = np.asarray(weights, dtype='float64') * mask

    def pair(self, a, b):
        a = np.asarray(a, dtype='float64')
        b = np.asarray(b, dtype='float64')
        m = (self.w > 0) & np.isfinite(a) & np.isfinite(b)
        if not m.any():
            return {'corr': np.nan, 'slope': np.nan, 'rms_x': np.nan,
                    'rms_y': np.nan, 'n': 0}
        w = self.w[m]
        sw = np.sum(w)
        x, y = a[m], b[m]
        mx, my = np.sum(w * x) / sw, np.sum(w * y) / sw
        vx = np.sum(w * (x - mx) ** 2) / sw
        vy = np.sum(w * (y - my) ** 2) / sw
        cv = np.sum(w * (x - mx) * (y - my)) / sw
        return {'corr': float(cv / np.sqrt(vx * vy)) if vx * vy > 0 else np.nan,
                'slope': float(cv / vx) if vx > 0 else np.nan,
                'rms_x': float(np.sqrt(np.sum(w * x * x) / sw)),
                'rms_y': float(np.sqrt(np.sum(w * y * y) / sw)),
                'n': int(m.sum())}

    def rms(self, a):
        a = np.asarray(a, dtype='float64')
        m = (self.w > 0) & np.isfinite(a)
        if not m.any():
            return np.nan
        return float(np.sqrt(np.sum(self.w[m] * a[m] ** 2) / np.sum(self.w[m])))


def _advect(u, v, thk_dam, dx, dy):
    """-V.grad(h) as layer-mean temperature tendency in K/day, for any wind.

    The comparison field: the same quantity fb_boxology derives from the two
    contour families, computed the long way round from a wind the model
    actually carries, so the two can be held against each other in one unit.
    """
    h = np.asarray(thk_dam, dtype='float64') * 10.0
    dhdx = np.gradient(h, axis=1) / dx
    dhdy = np.gradient(h, axis=0) / dy
    return -(np.asarray(u) * dhdx + np.asarray(v) * dhdy) * 86400.0 \
        * bf.K_PER_DAM / 10.0


def fidelity(extent, score, tag):
    """1. Does the two-contour shortcut measure the advection it claims?"""
    box = gb.fetch(extent, WIND_FIELDS, tag + '_w', fhr=0, pad=0.0)
    if box is None:
        raise SystemExit("boxology_verify: GFS winds unavailable; try again shortly.")
    lon2d, lat2d = _mesh(box)
    thk, mslp = _thk(box), _mslp(box)
    elev_m = bx.sample_dem(lon2d, lat2d)
    fc = bf.advance(lon2d, lat2d, mslp, thk, 1.0,
                    mslp_sigma=MSLP_SIGMA, elev_m=elev_m)
    inside = _window_mask(lon2d, lat2d, score)
    st = _Stats(bf.cos_weights(lat2d), (fc['status'] == bf.STATUS_OK) & inside)

    A = np.ma.filled(bx.advection_field(lon2d, lat2d, mslp, thk,
                                        mslp_sigma=MSLP_SIGMA, elev_m=elev_m),
                     np.nan)
    dx, dy = bx._metric(lon2d, lat2d)
    um = np.mean([box[f'u{lev}'] for lev in LEVELS], axis=0)
    vm = np.mean([box[f'v{lev}'] for lev in LEVELS], axis=0)
    ug, vg = bf.geostrophic_flow(lon2d, lat2d, mslp, MSLP_SIGMA)

    out = {'coverage': float(np.mean((fc['status'] == bf.STATUS_OK)[inside])),
           'against': {}, 'wind_speed_rms': {}}
    out['against']['model layer-mean (1000-500) advection'] = st.pair(
        A, _advect(um, vm, thk, dx, dy))
    for lev in LEVELS:
        out['against'][f'model {lev} mb advection'] = st.pair(
            A, _advect(box[f'u{lev}'], box[f'v{lev}'], thk, dx, dy))
    out['wind_speed_rms']['boxology V0 (geostrophic 1000)'] = st.rms(
        np.hypot(np.ma.filled(ug, np.nan), np.ma.filled(vg, np.nan)))
    out['wind_speed_rms']['model layer-mean (1000-500)'] = st.rms(np.hypot(um, vm))
    for lev in LEVELS:
        out['wind_speed_rms'][f'model {lev} mb'] = st.rms(
            np.hypot(box[f'u{lev}'], box[f'v{lev}']))
    out['boxology_advection_rms_kday'] = st.rms(A)
    return out


def attribution(extent, score, tag, scales=(1.5, 3.0, 6.0, 12.0)):
    """2. Is that advection the local tendency? (centered difference)"""
    box = gb.fetch(extent, WIND_FIELDS, tag + '_w', fhr=TEND_HALF_H, pad=0.0)
    before = _grab(extent, 0, tag)
    after = _grab(extent, 2 * TEND_HALF_H, tag)
    if box is None:
        raise SystemExit("boxology_verify: GFS winds unavailable; try again shortly.")
    lon2d, lat2d = _mesh(box)
    mslp = _mslp(box)
    elev_m = bx.sample_dem(lon2d, lat2d)
    fc = bf.advance(lon2d, lat2d, mslp, _thk(box), 1.0,
                    mslp_sigma=MSLP_SIGMA, elev_m=elev_m)
    inside = _window_mask(lon2d, lat2d, score)
    st = _Stats(bf.cos_weights(lat2d), (fc['status'] == bf.STATUS_OK) & inside)
    dx, dy = bx._metric(lon2d, lat2d)
    um = np.mean([box[f'u{lev}'] for lev in LEVELS], axis=0)
    vm = np.mean([box[f'v{lev}'] for lev in LEVELS], axis=0)

    rows = []
    for s in scales:
        thk = _thk(box, s)
        # K/day, centered on the analysis hour.
        tend = ((_thk(after, s) - _thk(before, s)) / (2.0 * TEND_HALF_H)
                * bf.K_PER_DAM * 24.0)
        A = np.ma.filled(bx.advection_field(lon2d, lat2d, mslp, thk,
                                            mslp_sigma=MSLP_SIGMA,
                                            elev_m=elev_m), np.nan)
        rows.append({'sigma': float(s), 'scale_km': float(s * 0.25 * 111.0),
                     'boxology_vs_tendency': st.pair(A, tend),
                     'true_advection_vs_tendency': st.pair(
                         _advect(um, vm, thk, dx, dy), tend),
                     'boxology_vs_true_advection': st.pair(
                         A, _advect(um, vm, thk, dx, dy))})
    return {'rows': rows, 'half_window_h': TEND_HALF_H}


def forecast_skill(extent, score, tag, leads=(6, 12, 24)):
    """3. What the kinematic forecast is worth against persistence."""
    a = _grab(extent, 0, tag)
    lon2d, lat2d = _mesh(a)
    thk, mslp = _thk(a), _mslp(a)
    elev_m = bx.sample_dem(lon2d, lat2d)
    inside = _window_mask(lon2d, lat2d, score)
    w = bf.cos_weights(lat2d) * inside
    rows = []
    for h in leads:
        truth = _thk(_grab(extent, int(h), tag))
        fc = bf.advance(lon2d, lat2d, mslp, thk, h,
                        mslp_sigma=MSLP_SIGMA, elev_m=elev_m)
        raw = bf.skill(fc['thk'], truth, thk, weights=w)
        # The same operator scaled by the compensation measured in step 2 --
        # a MEASUREMENT of what calibration would buy, not a calibration. It
        # is not applied in fb_boxfcst and must not be.
        st = _Stats(bf.cos_weights(lat2d), inside & np.isfinite(fc['dthk']))
        slope = st.pair(fc['dthk'], truth - thk)['slope']
        scaled = bf.skill(thk + slope * fc['dthk'], truth, thk, weights=w)
        rows.append({'lead_h': float(h), 'skill': raw,
                     'fitted_slope': slope, 'skill_if_scaled': scaled,
                     'coverage': float(np.mean((fc['status'] == bf.STATUS_OK)[inside])),
                     'status': bf.status_tally(fc),
                     'boxes': bf.box_count_summary(fc)})
    return {'rows': rows, 'cycle': a['cycle'].strftime('%Y-%m-%d %HZ')}


def report(res):
    """The report, printed the way the findings actually rank."""
    log.info("BOXOLOGY ON REAL DATA — GFS %s, %s window",
             res.get('cycle', '?'), res['window'])
    f = res.get('fidelity')
    if f:
        log.info("")
        log.info("1. FIDELITY — does reading it off two contour families measure "
                 "the advection?")
        log.info("   boxology advection rms %.2f K/day, on %.0f%% of the window",
                 f['boxology_advection_rms_kday'], 100.0 * f['coverage'])
        for nm, p in f['against'].items():
            log.info("     vs %-38s corr %+0.3f   slope %+0.3f   rms %.2f",
                     nm, p['corr'], p['slope'], p['rms_y'])
        log.info("   advecting wind, rms m/s:")
        for nm, v in f['wind_speed_rms'].items():
            log.info("     %-40s %5.2f", nm, v)
    a = res.get('attribution')
    if a:
        log.info("")
        log.info("2. ATTRIBUTION — is that advection the local tendency? "
                 "(centered %dh)", 2 * a['half_window_h'])
        log.info("   %-12s %-22s %-22s %s", "smoothing",
                 "boxology vs tendency", "true adv vs tendency",
                 "boxology vs true adv")
        for r in a['rows']:
            log.info("   %4.0f km     corr %+0.3f slope %+0.3f   "
                     "corr %+0.3f slope %+0.3f   corr %+0.3f slope %+0.3f",
                     r['scale_km'],
                     r['boxology_vs_tendency']['corr'],
                     r['boxology_vs_tendency']['slope'],
                     r['true_advection_vs_tendency']['corr'],
                     r['true_advection_vs_tendency']['slope'],
                     r['boxology_vs_true_advection']['corr'],
                     r['boxology_vs_true_advection']['slope'])
        sl = a['rows'][0]['boxology_vs_tendency']['slope']
        if np.isfinite(sl) and sl > 0:
            log.info("   => advection over-predicts the tendency %.1fx; "
                     "about %.0f%% of it is canceled", 1.0 / sl, 100.0 * (1.0 - sl))
    s = res.get('skill')
    if s:
        log.info("")
        log.info("3. CONSEQUENCE — the kinematic forecast against persistence")
        for r in s['rows']:
            log.info("   +%3.0f h   RMSE %5.2f dam   persistence %5.2f   "
                     "SS %+0.3f   (scaled by %.2f: SS %+0.3f)   cover %3.0f%%",
                     r['lead_h'], r['skill']['rmse'],
                     r['skill']['rmse_persistence'], r['skill']['ss'],
                     r['fitted_slope'], r['skill_if_scaled']['ss'],
                     100.0 * r['coverage'])
        log.info("   The scaling is a MEASUREMENT, not a correction: it is "
                 "deliberately not applied in fb_boxfcst.")


def run(window='conus', leads=(6, 12, 24), do_fidelity=True,
        do_attribution=True, do_skill=True):
    win = WINDOWS[window]
    ext, score = win['fetch'], win['score']
    # fb_gfsbox keys its cache on (tag, cycle, fhr) and deliberately not on the
    # extent, so the tag has to carry the window or the Europe run would be
    # handed the Pacific's grid and score it without complaint.
    tag = f"boxfcst_{window}"
    res = {'window': window, 'score_extent': list(score)}
    if do_fidelity:
        res['fidelity'] = fidelity(ext, score, tag)
    if do_attribution:
        res['attribution'] = attribution(ext, score, tag)
    if do_skill:
        res['skill'] = forecast_skill(ext, score, tag, leads)
        res['cycle'] = res['skill']['cycle']
    report(res)
    return res


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    p.add_argument('--window', default='conus', choices=sorted(WINDOWS))
    p.add_argument('--leads', default='6,12,24')
    p.add_argument('--skip-fidelity', action='store_true')
    p.add_argument('--skip-attribution', action='store_true')
    p.add_argument('--skip-skill', action='store_true')
    p.add_argument('--json', help="write the full result dict here")
    a = p.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(message)s", stream=sys.stdout)
    res = run(a.window, tuple(int(v) for v in a.leads.split(',') if v.strip()),
              not a.skip_fidelity, not a.skip_attribution, not a.skip_skill)
    if a.json:
        with open(a.json, 'w') as fh:
            json.dump(res, fh, indent=1, default=str)
        log.info("wrote %s", a.json)
    return res


if __name__ == "__main__":
    main()
