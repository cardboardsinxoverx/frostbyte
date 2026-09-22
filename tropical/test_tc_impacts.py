"""Regression tests for the landfall wind-impacts board (tc_impacts.py).

The product is fully DERIVED: given the official forecast the cone already
fetched (track + vmax + 34/50/64-kt quadrant radii), it interpolates the storm
to 1-h steps, models the sustained wind at populated places, detects coastline
crossings, and renders the stoplight board. Nothing here touches the network --
the Natural Earth shapefiles ship in the local cartopy cache, so these tests
drive the REAL geography code against a synthetic Gulf-landfall forecast.

What they lock down:
  * hourly interpolation (including the WPac dateline unwrap),
  * radii handling: issued taus honored, the 72-h -> climatology handoff is
    CONTINUOUS (no step at hour 73), both radii dict orientations accepted,
  * the point-wind profile: vmax at the RMW, 34 kt at R34, the half-vmax eye
    floor, monotonic decay outside,
  * severity calibration: 34 kt == fb_impacts.TAG_THRESH so run tags begin
    exactly at TS force, in both the mapping and the module constants,
  * landfall detection with delta-crossing coalescing, and
  * the render contract: PNG written for a landfalling storm, None (and no
    file) for a fish storm or an empty forecast, never a raise.

Run: ./.venv-1/bin/python3 test_tc_impacts.py   (and ./frostbyte/bin/python)"""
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
import shutil
import asyncio
import tempfile
from datetime import datetime

import numpy as np
import matplotlib
matplotlib.use('Agg')

import fb_impacts
import tc_impacts as I

FAIL = 0


def check(name, ok, detail=""):
    global FAIL
    print(f"  [{'PASS' if ok else 'FAIL'}] {name}" + (f"  ({detail})" if detail else ""))
    if not ok:
        FAIL += 1


demo = I._demo_forecast()

# === 1. hourly interpolation ================================================
trk = I.hourly_track(demo)
check("hourly_track returns a dict", isinstance(trk, dict), f"got {type(trk).__name__}")
check("1-h steps out to the last fhr (120)", trk['hours'].size == 121,
      f"{trk['hours'].size} steps")
mid = trk['lat'][6]
check("h=6 position is midway between the 0 and 12 h points",
      abs(mid - 0.5 * (25.5 + 26.3)) < 1e-6, f"lat(6)={mid:.4f}")
check("vmax interpolates between forecast points",
      abs(trk['vmax'][6] - 95.0) < 1e-6, f"vmax(6)={trk['vmax'][6]:.2f}")
check("motion speed is sane for a 10-12 kt mover",
      5.0 < float(np.median(trk['mspd'])) < 20.0,
      f"median {np.median(trk['mspd']):.1f} kt")

# Dateline: a WPac track stepping 179.5E -> 179.5W must interpolate THROUGH
# 180, not swing the long way around through 0.
wp = {'init': datetime(2026, 8, 1, 0, 0),
      'fhr': np.array([0.0, 12.0]), 'lat': np.array([20.0, 21.0]),
      'lon': np.array([179.5, -179.5]), 'vmax': np.array([80.0, 80.0])}
wtrk = I.hourly_track(wp)
lon6 = wtrk['lon'][6]
check("dateline-crossing track interpolates through 180",
      abs(abs(lon6) - 180.0) < 0.6, f"lon(6)={lon6:.2f}")

# Degenerate forecasts -> None, no raise.
check("single-point forecast -> None",
      I.hourly_track({'init': datetime(2026, 8, 1), 'fhr': [0], 'lat': [25.0],
                      'lon': [-80.0], 'vmax': [50]}) is None)
check("empty forecast -> None", I.hourly_track({}) is None)
check("non-dict forecast -> None", I.hourly_track(None) is None)

# === 2. radii orientation + hourly series ===================================
thr_major = I._radii_thr_major(demo['radii'])
check("thr-major radii dict passes through",
      set(thr_major) == {34, 50, 64} and thr_major[34][0] == [120, 110, 70, 90])
tau_major = {0: {34: [120, 110, 70, 90], 50: [70, 60, 40, 50]},
             24: {34: [140, 130, 80, 100]}}
flipped = I._radii_thr_major(tau_major)
check("tau-major radii dict is transposed",
      flipped[34][24] == [140, 130, 80, 100] and flipped[50][0] == [70, 60, 40, 50],
      f"got {sorted(flipped)} / {sorted(flipped[34])}")

radii = I.quad_radii_series(demo, trk)
check("hourly radii arrays are (T, 4) per threshold",
      all(radii[t].shape == (trk['hours'].size, 4) for t in (34, 50, 64)))
check("issued radii honored at their taus (34-kt NE @ 48 h = 150)",
      abs(radii[34][48, 0] - 150.0) < 1e-6, f"got {radii[34][48, 0]:.1f}")
check("radii interpolate between taus (34-kt NE @ 6 h = 125)",
      abs(radii[34][6, 0] - 125.0) < 1e-6, f"got {radii[34][6, 0]:.1f}")
# THE seam lock: hour 73 (first climatology hour) must continue hour 72
# (last issued hour), not step to raw climatology.
jump = abs(radii[34][73, 0] - radii[34][72, 0])
check("72->73 h climatology handoff is continuous (jump < 12 nm)",
      jump < 12.0, f"jump {jump:.1f} nm ({radii[34][72, 0]:.0f} -> {radii[34][73, 0]:.0f})")
late = trk['vmax'] <= 34.0
check("34-kt radii zero out once vmax falls to/below 34",
      bool(late.any()) and float(radii[34][late].max(initial=0.0)) == 0.0)
check("64-kt radii zero out for a 50-kt storm hour",
      float(radii[64][trk['vmax'] <= 64.0].max(initial=0.0)) == 0.0)

# === 3. point-wind profile ==================================================
p = I._wind_profile_kt
check("wind = vmax at the RMW", abs(p(20.0, 100.0, 20.0, 45, 80, 150) - 100.0) < 1e-6)
check("wind = 34 kt at R34", abs(p(150.0, 100.0, 20.0, 45, 80, 150) - 34.0) < 1e-6)
check("wind = 64 kt at R64", abs(p(45.0, 100.0, 20.0, 45, 80, 150) - 64.0) < 1e-6)
check("eye floor: half vmax at the center", abs(p(0.0, 100.0, 20.0, 45, 80, 150) - 50.0) < 1e-6)
rr = np.arange(20.0, 400.0, 5.0)
vv = [p(r, 100.0, 20.0, 45, 80, 150) for r in rr]
check("profile decays monotonically outside the RMW",
      all(b <= a + 1e-9 for a, b in zip(vv, vv[1:])))
check("beyond R34 the Rankine tail keeps decaying",
      p(300.0, 100.0, 20.0, 45, 80, 150) < 34.0 - 5.0,
      f"got {p(300.0, 100.0, 20.0, 45, 80, 150):.1f}")
check("zero/collapsed radii anchors are skipped, not crossed",
      p(60.0, 70.0, 15.0, 0.0, 0.0, 120.0) > 34.0,
      f"got {p(60.0, 70.0, 15.0, 0.0, 0.0, 120.0):.1f}")

# === 4. severity calibration locks to the shared stoplight language =========
check("34 kt scores exactly fb_impacts.TAG_THRESH (tags begin at TS force)",
      abs(float(I.wind_severity(34.0)) - fb_impacts.TAG_THRESH) < 1e-9,
      f"{float(I.wind_severity(34.0)):.3f} vs {fb_impacts.TAG_THRESH}")
check("module constants agree (34 -> 0.45 in _SEV_KT/_SEV_VAL)",
      I._SEV_VAL[I._SEV_KT.index(34.0)] == fb_impacts.TAG_THRESH)
check("hurricane force scores deep red (64 kt -> 0.80)",
      abs(float(I.wind_severity(64.0)) - 0.80) < 1e-9)
check("severity is clipped to [0, 1]",
      float(I.wind_severity(200.0)) == 1.0 and float(I.wind_severity(0.0)) == 0.0)

# === 5. landfall detection (real NE 10m land polygons, offline) =============
lf = I.find_landfalls(trk)
check("the Gulf track produces at least one landfall", len(lf) >= 1, f"{len(lf)} events")
if lf:
    h0 = (lf[0]['t'] - demo['init']).total_seconds() / 3600.0
    check("first landfall lands in the SE Louisiana window (h 44-60)",
          44.0 <= h0 <= 60.0, f"h={h0:.1f}")
    check("landfall is labeled with a nearby place", bool(lf[0]['label']),
          f"label={lf[0]['label']!r}")
    check("landfall vmax interpolated from the track (60-115 kt)",
          60.0 <= lf[0]['vmax'] <= 115.0, f"{lf[0]['vmax']:.0f} kt")
    gaps = [(b['t'] - a['t']).total_seconds() / 3600.0 for a, b in zip(lf, lf[1:])]
    check("delta wet/dry flips are coalesced (events >= 9 h apart)",
          all(g >= 9.0 for g in gaps), f"gaps={[f'{g:.1f}' for g in gaps]}")
check("water points are not land (29N 88W open Gulf)",
      not I._over_land(29.0, -88.0))
check("land points are land (Jackson MS)", I._over_land(32.3, -90.2))

# === 6. place selection =====================================================
rows = I.select_places(trk, radii, lf)
check("rows selected for a Gulf hurricane", 5 <= len(rows) <= I.MAX_ROWS,
      f"{len(rows)} rows")
names = [r['name'] for r in rows]
check("New Orleans LA is charted", 'New Orleans LA' in names, f"rows={names}")
no = next((r for r in rows if r['name'] == 'New Orleans LA'), None)
if no is not None:
    check("New Orleans sees hurricane-adjacent wind (>= 60 kt peak)",
          no['peak_kt'] >= 60.0, f"peak {no['peak_kt']:.0f} kt")
    check("New Orleans CPA is a close pass (< 30 nm)", no['cpa_nm'] < 30.0,
          f"{no['cpa_nm']:.0f} nm")
onsets = [r['onset34_h'] for r in rows]
check("rows are ordered by 34-kt onset", onsets == sorted(onsets))
check("every row carries strip arrays sized to the hourly track",
      all(r['sev'].shape == trk['hours'].shape and len(r['tags']) == trk['hours'].size
          for r in rows))
d2 = [I._haversine_nm(a['lat'], a['lon'], b['lat'], b['lon'])
      for i, a in enumerate(rows) for b in rows[i + 1:]]
check("charted places keep the declutter spacing", min(d2) >= I.ROW_DEDUP_NM,
      f"min {min(d2):.0f} nm")

# === 7. board gates =========================================================
board = I.compute_board(demo)
check("landfalling demo -> board", board is not None)
fish = dict(demo)
fish['lat'] = demo['lat'] - 5.0
fish['lon'] = demo['lon'] + 45.0        # mid-Atlantic, nowhere near land
fish['radii'] = demo['radii']
check("fish storm (mid-Atlantic) -> None (no slide)", I.compute_board(fish) is None)
check("no usable forecast -> None", I.compute_board({'init': None}) is None)

# === 8. render contract (end-to-end, offline) ===============================
_tmp = tempfile.mkdtemp(prefix='tc_impacts_test_')
try:
    out = asyncio.run(I.render_tc_impacts(
        basin='atl', storm_id='AL072026', storm_name='Demo', storm_type='Hurricane',
        official_forecast=demo, output_dir=_tmp))
    check("render returns a path for a landfalling storm", bool(out), f"got {out!r}")
    check("the PNG exists and is non-trivial",
          bool(out) and os.path.isfile(out) and os.path.getsize(out) > 100_000,
          f"{os.path.getsize(out) if out and os.path.isfile(out) else 0} bytes")
    check("filename carries the storm id + product tag",
          bool(out) and os.path.basename(out).startswith('AL072026_landfall_impacts_'))

    n0 = len(os.listdir(_tmp))
    out2 = asyncio.run(I.render_tc_impacts(
        basin='atl', storm_id='AL992026', storm_name='Fish', storm_type='Tropical Storm',
        official_forecast=fish, output_dir=_tmp))
    check("fish storm -> None and no file written",
          out2 is None and len(os.listdir(_tmp)) == n0)
    out3 = asyncio.run(I.render_tc_impacts(
        basin='atl', storm_id='AL982026', storm_name='Invest', storm_type='Invest',
        official_forecast=None, output_dir=_tmp))
    check("missing forecast -> None, never a raise", out3 is None)
finally:
    shutil.rmtree(_tmp, ignore_errors=True)

# === 9. shared wind rules (fb_impacts <-> tc boards single source) ==========
wrs = fb_impacts.wind_rule_severity
check("Personnel pins red at 45-kt gusts", float(wrs('Personnel', 45.0)) == 1.0)
check("Personnel clean below 25-kt gusts", float(wrs('Personnel', 25.0)) == 0.0)
check("Personnel sustained backstop (35 kt sus alone pins)",
      float(wrs('Personnel', 0.0, 35.0)) == 1.0)
check("refactor parity: gust 40 / sus 25 scores the old max-of-ramps 0.75",
      abs(float(wrs('Personnel', 40.0, 25.0)) - 0.75) < 1e-9,
      f"{float(wrs('Personnel', 40.0, 25.0)):.3f}")
check("Aviation stirs before Utilities at the same wind",
      float(wrs('Aviation', 32.0)) > float(wrs('Utilities', 32.0)))
check("Marine ladder: SCA sustained (22 kt) is exactly amber",
      abs(float(wrs('Marine', 0.0, 22.0)) - fb_impacts.TAG_THRESH) < 1e-9)
check("Marine ladder: gale (34 kt sus) scores 0.78",
      abs(float(wrs('Marine', 0.0, 34.0)) - 0.78) < 1e-9)
check("Marine ladder: storm force (48 kt sus) is red",
      float(wrs('Marine', 0.0, 48.0)) == 1.0)
check("Marine gust ladder backstops (43-kt gusts -> 0.78)",
      abs(float(wrs('Marine', 43.0)) - 0.78) < 1e-9)
check("NaN wind scores zero, never NaN",
      float(wrs('Marine', np.nan, np.nan)) == 0.0
      and float(wrs('Personnel', np.nan, np.nan)) == 0.0)

# === 10. Marine category in compute_impact_rows =============================
import pandas as pd

idf = pd.DataFrame({
    'time': pd.date_range('2026-01-15 00:00', periods=6, freq='h'),
    'wind_speed': [10.0, 20.0, 32.0, 32.0, 44.0, 12.0],
    'wind_gusts': [15.0, 28.0, np.nan, np.nan, 58.0, 18.0],
    'tempF': [40.0, 40.0, 15.0, 15.0, 15.0, 40.0],
})
legacy = fb_impacts.compute_impact_rows(idf)
check("default call still returns the four familiar rows",
      [r['name'] for r in legacy] == ['Personnel', 'Logistics', 'Aviation', 'Utilities'])
rows5 = fb_impacts.compute_impact_rows(idf, marine=True)
check("marine=True inserts Marine between Aviation and Utilities",
      [r['name'] for r in rows5] == ['Personnel', 'Logistics', 'Aviation',
                                     'Marine', 'Utilities'])
mar = rows5[3]
check("cold gale, no gust data: freezing SPRAY out-scores the wind ladder",
      'SPRAY' in (mar['tags'][2], mar['tags'][3]), f"tags={mar['tags']}")
check("storm-force gusts still explain their own red (G58KT tag)",
      mar['tags'][4] == 'G58KT', f"tag={mar['tags'][4]!r}")
check("Marine severity red in the cold-gale hours", float(mar['sev'][2]) >= 0.85)
check("other categories unchanged by the marine flag",
      all(np.allclose(a['sev'], b['sev']) for a, b in zip(legacy,
          [r for r in rows5 if r['name'] != 'Marine'])))

# === 11. coastal gate =======================================================
check("Biloxi is coastal (injected land test)",
      fb_impacts.is_coastal(30.396, -88.885, over_land_fn=I._over_land))
check("Denver is not coastal",
      not fb_impacts.is_coastal(39.74, -104.99, over_land_fn=I._over_land))
check("garbage coordinates -> False, never a raise",
      not fb_impacts.is_coastal(None, 'x'))

# === 12. per-place category rows + locations figure =========================
board = I.compute_board(demo)
coastal_row = next(r for r in board['rows'] if r['name'] == 'Gulfport MS')
inland_row = next(r for r in board['rows'] if r['name'] == 'Jackson MS')
check("Gulfport flags coastal, Jackson does not",
      coastal_row.get('coastal') is True and inland_row.get('coastal') is False)
cr = I.category_rows_for(coastal_row)
check("coastal place carries five category strips (Marine 4th)",
      [r['name'] for r in cr] == ['Personnel', 'Logistics', 'Aviation',
                                  'Marine', 'Utilities'])
ci = I.category_rows_for(inland_row)
check("inland place carries four (no Marine)",
      [r['name'] for r in ci] == ['Personnel', 'Logistics', 'Aviation', 'Utilities'])
pers = cr[0]
runs = [t for t in pers['tags'] if t]
if runs:
    peak_gust = I._round5(float(np.nanmax(coastal_row['wind'])) * I.GUST_FACTOR)
    check("run tags carry the run's PEAK gust, not first saturation",
          f"G{peak_gust}KT" in runs, f"expected G{peak_gust}KT in {sorted(set(runs))}")

_tmp = tempfile.mkdtemp(prefix='tc_impacts_loc_')
try:
    out = asyncio.run(I.render_tc_impacts(
        basin='atl', storm_id='AL072026', storm_name='Demo', storm_type='Hurricane',
        official_forecast=demo, output_dir=_tmp))
    pngs = sorted(os.listdir(_tmp))
    check("bundled render now writes BOTH figures", len(pngs) == 2, f"{pngs}")
    check("locations figure carries its own tag",
          any('_landfall_impacts_locations_' in p for p in pngs), f"{pngs}")
finally:
    shutil.rmtree(_tmp, ignore_errors=True)

# === 13. strip geometry never collapses =====================================
# A nine-row board used to price n+1 gaps of 0.10 out of a 1.0-tall panel and
# leave EXACTLY zero height: every strip, and every table chip sized from the
# same number, silently vanished while the labels and the storm band still
# drew. Any row count a storm can earn must leave real height.
heights = {n: fb_impacts.strip_geometry(n)[1] for n in range(1, I.MAX_ROWS + 3)}
check("every row count keeps positive strip height",
      all(h > 0 for h in heights.values()),
      f"min {min(heights, key=heights.get)} rows -> {min(heights.values()):.4f}")
check("the nine-row board that collapsed now has real rows",
      heights[9] > 0.04, f"h={heights[9]:.4f}")
check("rows never fall below half the panel",
      all(n * h >= 0.499 for n, h in heights.items()),
      f"min fill {min(n * h for n, h in heights.items()):.3f}")
check("stack always fits the panel (gaps + rows == 1)",
      all(abs(fb_impacts.strip_geometry(n)[0] * (n + 1) + n * h - 1.0) < 1e-9
          for n, h in heights.items()))
check("the meteogram's four-category band is untouched",
      abs(heights[4] - 0.125) < 1e-9 and
      abs(fb_impacts.strip_geometry(4)[0] - 0.10) < 1e-9,
      f"gap={fb_impacts.strip_geometry(4)[0]:.4f} h={heights[4]:.4f}")

_tmp = tempfile.mkdtemp(prefix='tc_impacts_9row_')
try:
    _sel = I.select_places
    I.select_places = lambda *a, **k: _sel(*a, **k)[:9]
    out = asyncio.run(I.render_tc_impacts(
        basin='atl', storm_id='AL072026', storm_name='Nine', storm_type='Hurricane',
        official_forecast=demo, output_dir=_tmp))
    check("a nine-row board still renders", bool(out) and os.path.isfile(out))
finally:
    I.select_places = _sel
    shutil.rmtree(_tmp, ignore_errors=True)

print(f"\n{'ALL PASS' if FAIL == 0 else f'{FAIL} FAILURE(S)'}")
raise SystemExit(1 if FAIL else 0)
