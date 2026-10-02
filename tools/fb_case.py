#!/usr/bin/env python3
"""fb_case.py — a past weather event, drawn by the suite's own charts.

The chart engines draw the NEWEST data: forecast_maps reads the GFS off UCAR's
THREDDS (a couple of weeks deep) and the analysis engine reads the RAP (two or
three days). A case study has to go back to the day it happened, so this
driver points forecast_maps' GFS at NOAA's open-data archive instead -- every
0.25 deg GFS cycle since 2021, read a record at a time by byte range off the
.idx sidecar (the same road the CFS takes, see forecast_maps' 'cfs' entry):

    https://noaa-gfs-bdp-pds.s3.amazonaws.com/gfs.YYYYMMDD/HH/atmos/
        gfs.tHHz.pgrb2.0p25.fFFF

Nothing in the engines changes. The GFS entry of forecast_maps.MODELS is
swapped for the archive one IN THIS PROCESS ONLY, the case's frame is added as
a sector, and every product then runs through forecast_maps.main exactly as
the Charts page runs it. Hour 0 of the pinned cycle is the analysis.

THE GUARD. A chart has more feeds than its model: WPC fronts, satellite water
vapor, the 2 PVU tropopause, the upwind margin. Each reads TODAY's data, and
on a 2024 chart that is a wrong layer drawn quietly, not a missing one. So
every host but the archive (and IEM's text archive, for the coded fronts) is
refused at DNS, logged once, and the layer that wanted it drops the way it
does on any outage. `refused:` lines in the log are the census of what did.

    python tools/fb_case.py helene                   # thickness schematic, then the stack
    python tools/fb_case.py helene --only thickness_schematic,vort500
    python tools/fb_case.py chart vort500 --case helene   # one chart, this process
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
import argparse
import logging
import os
import socket
import subprocess
import sys
import time
from datetime import datetime, timezone

import numpy as np

log = logging.getLogger("fb_case")

ARCHIVE_HOST = "noaa-gfs-bdp-pds.s3.amazonaws.com"
# IEM's AFOS archive holds WPC's coded surface bulletin (CODSUS) for the
# case's hour. Natural Earth and NCEI's ETOPO export (the terrain shading)
# are geography: the same answer in 2024 as today.
ALLOWED_HOSTS = {ARCHIVE_HOST, "mesonet.agron.iastate.edu",
                 "naturalearth.s3.amazonaws.com", "gis.ngdc.noaa.gov",
                 "localhost", "127.0.0.1", "::1"}
ALLOWED_SUFFIXES = (".naturalearthdata.com",)

# The GFS as forecast_maps' .idx road reads it (kind 'nomads_filter' with an
# `idx` table: no CGI, byte ranges off the index). One file holds the
# pressure levels and the surface, so prs and sfc name the same file.
_GFS_FILE = "gfs.t{hh:02d}z.pgrb2.0p25.f{fhr:03d}"
ARCHIVE_GFS = dict(
    kind='nomads_filter', label='GFS 0.25°', max_fhr=384,
    cycles=(0, 6, 12, 18), step_h=3, ua_stride=1, profile=True,
    omega=True,           # VVEL rides the isobaric records (omega500/700/850)
    idx=dict(prs=_GFS_FILE, sfc=_GFS_FILE),
    file_tpl=_GFS_FILE,
    pub=f"https://{ARCHIVE_HOST}/gfs.{{ymd}}/{{hh:02d}}/atmos/",
    step_note='NOAA open-data archive (any cycle since 2021)')


# ---------------------------------------------------------------------------
# Cases
# ---------------------------------------------------------------------------
# `cycle` is the analysis every chart is drawn at (F000). `precip_from` is the
# run whose short forecast carries the rain at that hour, because a GFS
# analysis file has no precipitation in it at all: the thickness chart's rain
# layer is that run's rate over the three hours ENDING at the analysis time,
# and the chart says so.
CASES = {
    'helene': dict(
        cycle='2024092618', label='Helene',
        sector=('helene', 'Eastern US & Gulf', [-100.0, -62.0, 17.0, 49.0]),
        precip_from=('2024092612', 6),
        schematic='helene',
        schematic_title="Helene's Moisture Before Landfall \u00b7 MSLP & "
                        "1000-500 hPa Thickness"),
}

# The stack after the thickness chart: forecast_maps products at F000, surface
# first, then up the column. `slpprecip` is the one that is ABOUT rain, so it
# is drawn off the precip run at its own forecast hour and titled that way.
STACK = [
    'mslp', 'surfdew', 'pwat', 'slpprecip', 'gust',
    'wind925', 'dew925', 'wind850', 'dew850', 'thetae850', 'tAdv850',
    'mAdv850', 'fronto850', 'wind700', 'rh700', 'omega700', 'vort500',
    'wind500', 'temp500', 'rh500', 'wind300', 'divcon300', 'wind200',
    'thickness',
]
PRECIP_RUN_PRODUCTS = {'slpprecip'}


def _cyc(text):
    return datetime.strptime(str(text), '%Y%m%d%H').replace(tzinfo=timezone.utc)


# ---------------------------------------------------------------------------
# The guard
# ---------------------------------------------------------------------------
_REFUSED = set()


def install_guard(stamp):
    """Refuse DNS to every host but the archive's. Every HTTP client in the
    suite (requests, urllib, siphon, aiohttp) resolves through
    socket.getaddrinfo, so this is the one door they all share."""
    real = socket.getaddrinfo
    if getattr(real, '_fb_case', False):
        return

    def guarded(host, *a, **k):
        h = (host.decode() if isinstance(host, bytes) else str(host or ''))
        h = h.lower().strip('[]')
        if h and h not in ALLOWED_HOSTS and not h.endswith(ALLOWED_SUFFIXES):
            if h not in _REFUSED:
                _REFUSED.add(h)
                print(f"refused: {h} (live data has no place on a {stamp} "
                      f"chart)", flush=True)
            raise socket.gaierror(socket.EAI_NONAME,
                                  f"fb_case: {h} is live data, not {stamp}")
        return real(host, *a, **k)

    guarded._fb_case = True
    socket.getaddrinfo = guarded


# ---------------------------------------------------------------------------
# The engines, aimed at the archive
# ---------------------------------------------------------------------------
_CODSUS = {}


def wpc_fronts(cycle):
    """WPC's coded fronts for the case hour as forecast_maps' (kind, xs, ys)
    front tuples, off IEM's text archive. Read once a process."""
    if cycle not in _CODSUS:
        import fb_case_schematic as sch
        got, fronts = None, []
        try:
            got = sch.codsus(cycle)
        except Exception as e:                                # noqa: BLE001
            log.warning("WPC coded fronts unavailable (%s)", e)
        kinds = {'cold': 'cold', 'warm': 'warm', 'stnry': 'stationary',
                 'ocfnt': 'occluded'}
        for fr in (got or {}).get('fronts', []):
            if fr['kind'] in kinds:
                xs = [p[0] for p in fr['pts']]
                ys = [p[1] for p in fr['pts']]
                fronts.append((kinds[fr['kind']], xs, ys))
        _CODSUS[cycle] = fronts
    return _CODSUS[cycle]


def aim(case, out_dir, pre_save=None, thickness_title=None):
    """Import the engines and point them at the case. Returns (wm, fm).

    `pre_save` becomes the thickness chart's PRE_SAVE_HOOK; with
    `thickness_title` the thickness chart is the SCHEMATIC one, titled and
    filed under its own name so it never overwrites the plain chart."""
    import fb_gfsarchive as ga
    import fb_gfsbox as gb
    import weather_maps as wm
    import forecast_maps as fm

    cyc = _cyc(case['cycle'])
    key, label, extent = case['sector']
    fm.MODELS['gfs'] = dict(ARCHIVE_GFS)
    fm.WORLD_SECTORS[key] = dict(label=label, extent=list(extent), rrfs=None)
    wm.OUTPUT_DIR = out_dir

    # Hour 0 of an archived cycle is the analysis, and the title says so.
    real_title = fm._title

    def title(product):
        if fm.FHR == 0:
            return f"{fm._md()['label']} Analysis \u2014 CONUS: {product}"
        return real_title(product)
    fm._title = title

    # ...and so do the charts that write their own titles and key captions
    # ("CONUS Surface F000 Forecast", "Surface Forecast"). The front key
    # names WPC, because on a case chart WPC drew them (see `fronts`).
    real_header, real_key = wm.draw_glass_map_header, wm.draw_key_band

    def header(fig, title, *a, **k):
        if fm.FHR == 0:
            title = title.replace(' Forecast', ' Analysis')
        return real_header(fig, title, *a, **k)

    def key(fig, ax, handles, title=None, *a, **k):
        if fm.FHR == 0 and title:
            title = title.replace(' Forecast', ' Analysis')
        for h in handles or ():
            lab = h.get_label() if hasattr(h, 'get_label') else ''
            if '(synth)' in lab:
                h.set_label(lab.replace('(synth)', '(WPC)'))
        return real_key(fig, ax, handles, title, *a, **k)
    wm.draw_glass_map_header, wm.draw_key_band = header, key

    # The thickness chart's upwind margin (boxology_origin.wide_fields) asks
    # fb_gfsbox for the GFS run valid at the chart's hour, pinned by cycle.
    # NOMADS keeps ten days; the archive keeps them all.
    def box_fetch(extent, fields, cache_tag=None, fhr=0, cycle=None,
                  pad=0.0, **_kw):
        if cycle is None:
            raise RuntimeError("fb_case: an unpinned GFS fetch means 'now'")
        return ga.fetch(extent, fields, fhr=fhr, cycle=cycle, pad=pad)
    gb.fetch = box_fetch

    # The jet classes read the 2 PVU tropopause (STJ_THETA_DT_MIN_K) off
    # UCAR's Best series, which is two days deep. The archive file carries
    # the same +/-2 PVU pair, so the one network read behind the hook is
    # answered from it and the rest of that path runs as it always does.
    def theta_dt(target, south, north, west, east):
        run = target.replace(hour=target.hour // 6 * 6)
        fhr = int((target - run).total_seconds() // 3600)
        out = {}
        for hemi, lev in (('nh', 'PV=2e-06_(Km^2/kg/s)_surface'),
                          ('sh', 'PV=-2e-06_(Km^2/kg/s)_surface')):
            if (hemi == 'nh' and north < 0) or (hemi == 'sh' and south >= 0):
                continue
            box = ga.fetch((west, east, south, north),
                           [gb.Field(f'p_{hemi}', 'PRES', lev, 'pres'),
                            gb.Field(f't_{hemi}', 'TMP', lev, 't')],
                           fhr=fhr, cycle=run)
            if box is None:
                return None
            out[hemi] = (box['lat'], box['lon'],
                         box[f't_{hemi}'] * (100000.0 / box[f'p_{hemi}'])
                         ** 0.2854)
        if not out:
            return None
        lat, lon, _th = next(iter(out.values()))
        nh, sh = out.get('nh'), out.get('sh')
        theta = (np.where(lat[:, None] >= 0.0, nh[2], sh[2]) if nh and sh
                 else (nh or sh)[2])
        lon = ((np.asarray(lon, dtype='float64') + 180.0) % 360.0) - 180.0
        lon, keep = np.unique(lon, return_index=True)
        print(f"2 PVU tropopause: archive GFS {run:%Y-%m-%d %HZ} "
              f"F{fhr:03d}", flush=True)
        return {'lat': np.asarray(lat, dtype='float64'), 'lon': lon,
                'theta': np.asarray(theta, dtype='float64')[:, keep]}
    wm._theta_dt_ncss = theta_dt

    # The surface chart's fronts: WPC's own analysis for the hour, not the
    # model-synthesized ones (the hour IS an analysis, and WPC drew it).
    def fronts(ax, extent, mslp_display, cover=None):
        got = wpc_fronts(cyc)
        if got:
            fm._draw_synth_fronts(ax, got)
            print(f"fronts: WPC coded bulletin, {len(got)} fronts", flush=True)
        return got
    fm._overlay_synth_fronts = fronts

    if thickness_title:
        real_thk = wm.run_thickness_pipeline

        def thk(title=None, file_tag='thickness', run_date=None):
            return real_thk(
                title=(title or '').replace('MSLP & 1000-500 hPa Thickness',
                                            thickness_title),
                file_tag=file_tag.replace('thickness', 'thickness_schematic'),
                run_date=run_date)
        wm.run_thickness_pipeline = thk

    # forecast_maps.main resets the engine before it patches in the model's
    # fetchers, which would wipe anything set here first. So the case's own
    # settings ride the reset: whatever main() does next still applies.
    real_reset = wm.reset_engine

    def reset():
        real_reset()
        # Feeds that only have TODAY: declined up front, rather than refused
        # at DNS after a retry ladder (the guard stays as the backstop).
        wm.fetch_goes_ch9 = lambda *a, **k: None
        wm.fetch_goes_wv_single = lambda *a, **k: None
        wm.fetch_composite_wv = lambda *a, **k: None
        wm._ICON_BLEND = False
        wm.ANALYSIS_DT = cyc
        wm.PRE_SAVE_HOOK = pre_save
    wm.reset_engine = reset
    return wm, fm


def precip_from_prior_run(fm, run, fhr, state):
    """forecast_maps._fcst_precip_rate, answered off `run` at `fhr` -- the
    rain over the model's cadence ENDING at the chart's hour -- for a chart
    drawn at an analysis, which carries none. The layer is kept in `state`
    so the schematic outlines the rain the chart shows."""
    real = fm._fcst_precip_rate

    def rate(extent):
        keep = fm.RUN_DT, fm.FHR
        fm.RUN_DT, fm.FHR = run, int(fhr)
        try:
            got = real(extent)
            step = fm._accum_cadence()
        finally:
            fm.RUN_DT, fm.FHR = keep
        if got is not None:
            state['precip'] = got
            state['precip_note'] = (f"rain: GFS {run:%HZ} F{int(fhr) - step:03d}"
                                    f"\u2013F{int(fhr):03d}")
            print(f"precip layer: GFS {run:%HZ} F{int(fhr):03d}, the {step} h "
                  f"ending at the chart's hour", flush=True)
        return got
    fm._fcst_precip_rate = rate


def chart(case, product, out_dir, schematic=False, look='minimal'):
    """One product, in this process."""
    if look == 'minimal':
        os.environ['FB_LITE'] = '1'       # Evan's Saved look (see fb_banner)
    cyc = _cyc(case['cycle'])
    install_guard(f"{cyc:%Y-%m-%d %HZ}")
    state = {}
    hook = title = None
    if schematic:
        import fb_case_schematic as sch
        hook = sch.hook(case, cyc, state)
        title = case.get('schematic_title') or 'MSLP & 1000-500 hPa Thickness'
    wm, fm = aim(case, out_dir, pre_save=hook, thickness_title=title)
    if schematic:
        state['wm'] = wm
    run, fhr = cyc, 0
    if product in PRECIP_RUN_PRODUCTS:
        run, fhr = _cyc(case['precip_from'][0]), int(case['precip_from'][1])
    elif product == 'thickness':
        precip_from_prior_run(fm, _cyc(case['precip_from'][0]),
                              case['precip_from'][1], state)
    argv = [product, '--model', 'gfs', '--run', f"{run:%Y%m%d%H}",
            '--fhr', str(fhr), '--sector', case['sector'][0], '--jobs', '1']
    if product == 'mslp':
        argv.append('--fronts')
    if schematic:
        # the air-mass trails and the boxes are the plain chart's; under the
        # schematic's layers they are one layer too many
        argv.append('--no-origin')
    t0 = time.time()
    rc = fm.main(argv)
    print(f"{product}{' schematic' if schematic else ''}: "
          f"{time.time() - t0:.0f} s"
          + (f"; refused {', '.join(sorted(_REFUSED))}" if _REFUSED else ""),
          flush=True)
    return rc


def run_case(name, only=None, py=None):
    """The thickness schematic, then the stack, ONE PROCESS A CHART: a fresh
    import per product is how the Charts page runs them, and a chart's
    memory goes back when its process ends."""
    todo = ['thickness_schematic'] + STACK
    if only:
        todo = [p for p in only.split(',') if p]
    py = py or sys.executable
    failed = []
    for product in todo:
        cmd = [py, os.path.abspath(__file__), 'chart', product, '--case', name]
        print(f"\n=== {name}: {product} ===", flush=True)
        if subprocess.call(cmd) != 0:
            failed.append(product)
    if failed:
        print(f"failed: {', '.join(failed)}", flush=True)
    return 1 if failed else 0


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    p.add_argument('case', nargs='?', choices=sorted(CASES) + ['chart'])
    p.add_argument('product', nargs='?')
    p.add_argument('--case', dest='case_name', default=None)
    p.add_argument('--only', default=None,
                   help='comma list of products (thickness_schematic = the '
                        'annotated thickness chart)')
    a = p.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(message)s",
                        stream=sys.stdout)
    if a.case == 'chart':
        name = a.case_name or 'helene'
        case = CASES[name]
        import fb_paths
        out_dir = fb_paths.output_dir('fb_case', when=case['cycle'][:8])
        if a.product == 'thickness_schematic':
            return chart(case, 'thickness', out_dir, schematic=True)
        return chart(case, a.product, out_dir)
    return run_case(a.case, a.only)


if __name__ == "__main__":
    sys.exit(main() or 0)
