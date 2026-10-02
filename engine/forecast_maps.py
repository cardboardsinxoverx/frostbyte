#!/usr/bin/env python3
"""
=====================================================================
 FROSTBYTE — CONUS FORECAST CHARTS  (multi-model, F000–F384)
=====================================================================
Same product suite and FROSTBYTE glass styling as weather_maps.py, but
driven by *forecast* fields from any of five freely available models:

  gfs    GFS 0.25°           UCAR THREDDS NCSS      F000–F384 (3-hourly)
  nam    NAM 12 km           UCAR THREDDS NCSS      F000–F084
  nam3k  NAM 3 km CONUS nest NOMADS grib filter     F000–F060 (hourly)
         (NOMADS retired OPeNDAP per SCN 25-81; the grib-filter CGI is the
          surviving subsetting service, same one meso_wpac.py uses)
  hrrr   HRRR 2.5 km         UCAR THREDDS NCSS      F000–F048 (F19+ only
                                                    on 00/06/12/18z runs)
  ecmwf  ECMWF IFS 0.25°     ECMWF open data        F000–F360 (3-hourly to
         (the free open-data feed COD plots;        F144, then 6-hourly;
          read off its Google/AWS mirrors first,    00z/12z cycles)
          the throttled portal last: fb_ecmwf_open)

The rendering engine is weather_maps.py, untouched: this script only
swaps wm.fetch_upper_air_model for a model-aware forecast fetcher (the
same trick weather_maps_wpac.py / au_weather_maps.py use for regions),
then reuses wm.run_upper_air_pipeline / wm.generate_upper_air_map.

USAGE
  forecast_maps.py wind300   --model gfs   --fhr 96
  forecast_maps.py vort500   --model nam3k --fhr 0-36/6
  forecast_maps.py mslp      --model ecmwf --fhr 24,48,72
  forecast_maps.py all       --model hrrr  --fhr 12
  forecast_maps.py slpprecip --model gfs   --fhr 24        (QPF suite: also
                             cprecip / ptotal / p6 / p12 / p24 / clouds)
  forecast_maps.py refc      --model hrrr  --fhr 1-18/1 --animate
                             (CAM imagery: refc + simsat hrrr/nam3k,
                              simwv hrrr; refc carries 10 m wind arrows)
  forecast_maps.py runs      --model hrrr                 (list posted cycles)
  forecast_maps.py refc      --model hrrr  --fhr 6 --run 2026071519
                             (pin any posted cycle instead of the newest)

DEPENDENCIES beyond weather_maps.py's: netCDF4 (nam3k OPeNDAP) and
eccodes or cfgrib+xarray (ecmwf grib decode) — both already required by
meso_wpac.py, so nothing new for the FrostByte venv.

NOTE ON SATELLITE: 500wv always uses the RH-simulated water-vapor
background here. Real GOES imagery is an observation and has no meaning
at forecast valid times.
=====================================================================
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
import io
import json
import logging
import os
import time
import re
import shutil
import subprocess
import sys
import argparse
import tempfile
from datetime import datetime, timedelta, timezone
import concurrent.futures
import functools

import numpy as np
import matplotlib
matplotlib.use('Agg')
import matplotlib.pyplot as plt
import matplotlib.colors as mcolors
import matplotlib.lines as mlines
import matplotlib.patches as mpatches
import matplotlib.patheffects as pe
import cartopy.crs as ccrs
import cartopy.feature as cfeature
import contextlib
import requests
from scipy.interpolate import griddata
from scipy.ndimage import gaussian_filter
from siphon.catalog import TDSCatalog

# The CONUS engine, untouched — we only override the data source.
import weather_maps as wm
import fb_prs_profile                 # CAM full-depth profiles (wrfprs/nest)
import fb_softfail            # records a layer this file draws but loses
try:
    from fb_watermark import draw_dynamic_background
except Exception:
    draw_dynamic_background = None

logging.basicConfig(level=logging.INFO, format='%(asctime)s %(levelname)s %(message)s')

# ====================================================================
# 1. MODEL REGISTRY
# ====================================================================
# CONUS fetch box: matches wm.fetch_upper_air_model's RAP request exactly.
BOX = dict(north=55.0, south=15.0, west=-130.0, east=-60.0)

# --- The United States outside the CONUS box -------------------------------
# The parts of the country the CONUS window above cannot hold: Alaska, Hawaii,
# Puerto Rico, and the frame that shows all of them at once. Same boxes as
# us_weather_maps.US_SECTORS -- one set of edges for the country, so the
# analysis adapter and this forecast engine frame Alaska identically -- but
# restated here rather than imported, because us_weather_maps imports
# weather_maps and this module already does; a third edge in that triangle is
# an import cycle waiting for someone to move a line.
#
# `rrfs` names the RRFS domain that covers the box, or None where there is
# none. NOMADS posts the RRFS as four separate domains -- conus and ak at
# 3 km, hi and pr at 2.5 km -- so a convection-allowing Alaska forecast is a
# different FILE, not a different crop of the CONUS one. The overview spans
# all of them and has no single domain, so no model row entry but a global
# one draws it. Under --blend its tier is ALL FOUR files, laid over the GFS
# one after another (`rrfs_more`; SECTOR_RRFS_DOM stays None, which is the
# CONUS file). Evan, 2026-09-21, on the overview's radar drawn over the lower
# 48 alone: "does that not cover alaska and hawaii as well? i thought the
# RRFS did". It does.
US_OCONUS_SECTORS = {
    'alaska':  dict(label='Alaska', extent=[-180.0, -129.0, 51.0, 72.0],
                    rrfs='ak'),
    'hawaii':  dict(label='Hawaii', extent=[-163.0, -152.0, 16.5, 24.5],
                    rrfs='hi'),
    'prcarib': dict(label='Puerto Rico & Caribbean',
                    extent=[-85.0, -58.0, 0.0, 27.0], rrfs='pr'),
    'us':      dict(label='United States Overview',
                    extent=[-170.0, -52.0, 7.0, 75.0], rrfs=None,
                    rrfs_more=('ak', 'hi', 'pr')),
}

# --- The rest of the world ---------------------------------------------------
# The forecast row's other regions, for every model that is not the GFS. Evan,
# 2026-09-21, on an East Pacific jet chart with ECMWF grayed out: "shouldnt
# the ECMWF cover this part of earth too" -- and the CFS, the GEFS, "all of
# them", "all world sectors too". The GFS still draws these through each
# region's own adapter (epac_weather_maps and the rest); a global model is a
# lon/lat box that moves, the same as it does for Alaska, so the other models
# draw them here.
#
# Same edges as each adapter's own EXTENT (EPAC_EXTENT, AUNZ_EXTENT's DOMAINS,
# us_weather_maps' 'global'), restated for the reason given above. No RRFS
# domain covers any of them.
WORLD_SECTORS = {
    'atl':     dict(label='Atlantic', extent=[-100.0, -16.0, 0.0, 50.0]),
    'epac':    dict(label='East Pacific', extent=[-140.0, -75.0, 0.0, 35.0]),
    'cpac':    dict(label='Central Pacific',
                    extent=[-180.0, -140.0, 0.0, 35.0]),
    'wpac':    dict(label='West Pacific', extent=[100.0, 180.0, 0.0, 40.0]),
    'eu':      dict(label='Europe', extent=[-25.0, 45.0, 35.0, 71.0]),
    'mideast': dict(label='Middle East', extent=[22.0, 68.0, 8.0, 44.0]),
    'au':      dict(label='Australia / New Zealand',
                    extent=[105.0, 180.0, -50.0, 0.0]),
    'au_sy':   dict(label='Sydney / New South Wales',
                    extent=[138.0, 157.0, -38.0, -26.0]),
    'au_me':   dict(label='Melbourne / Victoria & Tasmania',
                    extent=[135.0, 152.0, -44.0, -33.0]),
    'au_bn':   dict(label='Brisbane / Queensland',
                    extent=[135.0, 156.0, -30.0, -10.0]),
    'au_ad':   dict(label='Adelaide / South Australia',
                    extent=[126.0, 143.0, -40.0, -25.0]),
    'au_ph':   dict(label='Perth / Western Australia',
                    extent=[108.0, 130.0, -37.0, -13.0]),
    'au_dn':   dict(label='Darwin / Top End',
                    extent=[123.0, 140.0, -22.0, -8.0]),
    'au_r':    dict(label='Tasman Sea / New Zealand',
                    extent=[160.0, 180.0, -50.0, -28.0]),
    'global':  dict(label='Global', extent=[-180.0, 180.0, -85.0, 85.0]),
}
for _w in WORLD_SECTORS.values():
    _w['rrfs'] = None

# How far outside the plotted frame the fetch window reaches, in degrees.
# Contours and wind vectors in the outermost cells are drawn from neighbors
# that have to exist, and a box cut exactly at the frame edge has none.
_US_BOX_CUSHION = 2.0

# The models that can actually draw an OCONUS United States sector. Everything
# global is here because its fetch is a lon/lat box and the box moved; the
# CONUS-gridded regionals (the NAM and its nest, the NBM's CONUS tile, the
# Canadian RDPS, the RRFS ensemble's conus-only members) are not, and neither
# is the HRRR, whose Alaska domain is a separate product line this engine does
# not read. The RRFS is here because it posts the domain (see above).
_US_OCONUS_MODELS = frozenset({
    'gfs', 'ecmwf', 'icon', 'gdps', 'geps', 'gefs', 'aigfs', 'aigefs',
    'aifs', 'cfs', 'rrfs', 'ecens', 'aifsens', 'ukmo',
})


def _apply_sector(key):
    """Point the whole suite at one sector; False (having said why) when this
    model cannot draw it.

    SECTOR_RRFS_DOM is the RRFS grid that covers this box ('ak', 'hi', 'pr'),
    or None for CONUS, an SPC zoom, and the United States Overview. The blend
    reads it when it fetches the tier; the base model does not.

    An SPC sector is the analysis engine's own, and nothing else moves: it is
    a zoom INSIDE the CONUS box every fetcher already asks for. A United
    States sector outside that box is a different piece of the planet, so the
    fetch window moves with the frame (BOX, mutated in place for the same
    reason wm.EXTENT is -- ten fetchers captured or copied it long before
    this) and the RRFS is pointed at the domain that covers it."""
    global MODEL_DOMAIN, SECTOR_RRFS_DOM, SECTOR_RRFS_MORE
    us = US_OCONUS_SECTORS.get(key) or WORLD_SECTORS.get(key)
    SECTOR_RRFS_MORE = ()
    if us is None:
        SECTOR_RRFS_DOM = None
        MODEL_DOMAIN = None
        wm.apply_sector(key)
        return True
    # A model is allowed here if it is global, or if it posts a domain that
    # covers this box. The RRFS is the second kind, which is why the
    # overview -- which spans all four of its domains and matches none --
    # refuses it: there is no one RRFS file that draws that frame.
    dom = us['rrfs'] if MODELS.get(MODEL, {}).get('domains') else None
    # ...except where a partial frame IS the chart. Simulated radar under the
    # blend is the tier alone, "blank past its domain, which is the truth"
    # (_BLEND_TIER_ALONE) -- and on the overview that truth is the CONUS file
    # over the lower 48, then the Alaska, Hawaii and Puerto Rico files each on
    # its own mesh (_mosaic_domains). Refused, the blend's reflectivity drew
    # nothing there at all, and said so only in a lane's log.
    partial = (MODEL == BLEND_TIER_MODEL and not dom
               and COMMAND in _BLEND_TIER_ALONE)
    if partial:
        logging.info(f"{MODELS[MODEL]['label']}: no one domain frames "
                     f"{us['label']}; drawing each of its domains where it "
                     f"reaches and leaving the rest blank.")
    if MODEL not in _US_OCONUS_MODELS or (
            MODELS.get(MODEL, {}).get('domains') and not dom
            and not partial):
        alt = ("GFS, ECMWF, ICON, GDPS, UKMET, the AI models"
               + (", or the RRFS, which posts its own domain there"
                  if us['rrfs'] else ""))
        logging.error(
            f"The {_md()['label']} has no grid over {us['label']}. "
            f"Draw this sector with a model that reaches it: {alt}.")
        return False
    SECTOR_RRFS_DOM = us.get('rrfs')
    SECTOR_RRFS_MORE = tuple(us.get('rrfs_more') or ())
    wm.apply_sector(key, spec=(us['label'], list(us['extent'])))
    w, e, s_, n_ = us['extent']
    c = _US_BOX_CUSHION
    # Clamped at the poles and at the antimeridian. A cushion that ran past
    # -180 would be a box no feed can answer in signed degrees -- it reads as
    # the OTHER side of the planet -- and the far Aleutians lose the 2 degree
    # pad there, which is the same trade us_weather_maps._fetch_box makes.
    BOX.update(west=max(-180.0, w - c), east=min(180.0, e + c),
               south=max(-90.0, s_ - c), north=min(90.0, n_ + c))
    MODEL_DOMAIN = dom
    if dom:
        logging.info(f"{MODELS[MODEL]['label']}: the '{dom}' domain covers "
                     f"{us['label']}.")
    return True

MODELS = {
    'gfs': dict(
        kind='thredds', label='GFS 0.25\u00b0', max_fhr=384, stride=1, range_cache=True,
        profile=True,     # full-troposphere isobaric T/RH stack for parcel products
        cat='https://thredds.ucar.edu/thredds/catalog/grib/NCEP/GFS/Global_0p25deg/latest.xml',
        step_note='every 3 hours out to hour 384'),
    'nam': dict(
        kind='thredds', label='NAM 12 km', max_fhr=84, stride=1, range_cache=True,
        profile=True,     # T/Z/u/v to 100 hPa; RH on its own set to 300 hPa
        rh_own_levels=True,   # mixed NCSS request is a guaranteed 400; split up front
        cat='https://thredds.ucar.edu/thredds/catalog/grib/NCEP/NAM/CONUS_12km/latest.xml',
        step_note='every hour out to hour 36, then every 3 hours out to '
                  'hour 84 (humidity is stored on a different set of levels, '
                  'so it is downloaded separately)'),
    'hrrr': dict(
        kind='thredds', label='HRRR 2.5 km', max_fhr=48, stride=3, dx_km=2.5,
        range_cache=True,
        cat='https://thredds.ucar.edu/thredds/catalog/grib/NCEP/HRRR/CONUS_2p5km/latest.xml',
        # The UCAR feed is the NOAAPort/IDD HRRR subset: TMP/DPT/UGRD/VGRD on
        # the five mandatory levels 1000-500 hPa ONLY (no 300/250!), with
        # dewpoint instead of RH -- RH is reconstructed exactly from T + Td.
        plevels=(100000, 92500, 85000, 70000, 50000),
        # HGT sits on its OWN 4-level coordinate WITHOUT 925 (verified against
        # the live NCSS descriptor 2026-07-28): 925 products get their height
        # field log-p interpolated from the 1000/850 bracket in _thredds_load.
        hgt_plevels=(100000, 85000, 70000, 50000),
        # The plotted isobaric charts above are all this feed can serve. The
        # parcel/profile products (CAPE integrals, effective shear, the
        # composites, MU LI, ducting) need RH through the whole troposphere,
        # so they DON'T come from THREDDS at all: fb_prs_profile pulls a 26-level
        # 1000-100 hPa stack straight out of NCEP's own wrfprs files by byte
        # range. That path is what makes profile=True honest here.
        profile=True,
        prs_profile=True,
        # The THREDDS NOAAPort subset stops at F18 on EVERY cycle (verified:
        # even fully-posted synoptic runs end at run+18h). F19-F48 exist only
        # in the NOMADS wrfsfc files, and only for 00/06/12/18z cycles.
        thredds_max_fhr=18,
        # NOMADS grib-filter side door for fields the NOAAPort feed drops
        # entirely (simulated GOES brightness temps SBT113/114/123/124 live
        # only in the full wrfsfc files). Same CGI machinery as nam3k.
        filt='filter_hrrr_2d.pl',
        file_tpl='hrrr.t{hh:02d}z.wrfsfcf{fhr:02d}.grib2',
        dir_tpl='/hrrr.{ymd}/conus',
        pub='https://nomads.ncep.noaa.gov/pub/data/nccf/com/hrrr/prod/hrrr.{ymd}/conus/',
        step_note='every hour out to hour 18 — that is as far as most HRRR '
                  'products go, on any run. Rain/snow totals, simulated '
                  'reflectivity and satellite, smoke and the severe-weather '
                  'parameters reach hour 48, but only on the 00Z, 06Z, 12Z '
                  'and 18Z runs. '
                  'Plotted upper-air charts are limited to 1000, 925, 850, '
                  '700 and 500 mb (there is no 300 mb chart in this data)'),
    # Served through the NOMADS grib filter, not OPeNDAP -- the OPeNDAP
    # endpoint was retired (SCN 25-81).
    'nam3k': dict(
        kind='nomads_filter', label='NAM 3 km CONUS Nest', max_fhr=60, cycles=(0, 6, 12, 18),
        filt='filter_nam_conusnest.pl',
        file_tpl='nam.t{hh:02d}z.conusnest.hiresf{fhr:02d}.tm00.grib2',
        dir_tpl='/nam.{ymd}',
        pub='https://nomads.ncep.noaa.gov/pub/data/nccf/com/nam/prod/nam.{ymd}/',
        # The grib filter is fine for one level at a time (the plotted upper-
        # air charts) but takes minutes to grind the whole isobaric ladder out
        # of a 1 GB file. The parcel/profile products therefore byte-range the
        # nest's own pressure-level file instead — 42 levels to 10 hPa, RH
        # included — via fb_prs_profile.
        prs_profile=True,
        step_note='every hour out to hour 60'),
    'ecmwf': dict(
        kind='ecmwf', label='ECMWF IFS 0.25\u00b0 (open data)', max_fhr=360, cycles=(0, 12),
        base='https://data.ecmwf.int/forecasts',
        step_note='every 3 hours out to hour 144, then every 6 hours out to '
                  'hour 360 (00Z and 12Z runs only)'),
    # THE RAPID REFRESH FORECAST SYSTEM, NOAA's 3 km successor to the NAM nest
    # (and, in time, to the rest of the regional family). Operational on
    # NOMADS since v1.0, as whole-domain GRIB files with .idx sidecars and NO
    # grib-filter CGI -- so it is the NAM nest's 'nomads_filter' kind with a
    # different ROAD to the same messages: `idx` names the two files a
    # request is split across, and _nomads_grib_blob reads byte ranges out of
    # them instead of asking a CGI to crop (see _nomads_idx_blob). Everything
    # built on that one function -- upper air, surface, precip buckets,
    # reflectivity, gusts -- follows without knowing which road it took.
    # Hourly cycles exist to F18; the four synoptic ones reach F60 and are
    # the ones offered, as with the nest.
    'rrfs': dict(
        kind='nomads_filter', label='RRFS 3 km', max_fhr=60,
        cycles=(0, 6, 12, 18), cam=True,
        ua_sigma=4.0,     # cells of the stride-2 (6 km) upper-air mesh
        idx=dict(prs='rrfs.t{hh:02d}z.prslev.3km.f{fhr:03d}.conus.grib2',
                 sfc='rrfs.t{hh:02d}z.2dfld.3km.f{fhr:03d}.conus.grib2'),
        file_tpl='rrfs.t{hh:02d}z.prslev.3km.f{fhr:03d}.conus.grib2',
        pub='https://nomads.ncep.noaa.gov/pub/data/nccf/com/rrfs/v1.0/'
            'rrfs.{ymd}/{hh:02d}/',
        # THE OTHER THREE DOMAINS. The RRFS is not one grid with a crop in
        # it: the same cycle posts CONUS and Alaska at 3 km and Hawaii and
        # Puerto Rico at 2.5 km, each in its own pair of files, each to F60.
        # `domains` is read by _md() against the active sector
        # (US_OCONUS_SECTORS' 'rrfs'), so every fetcher built on the .idx
        # road follows without knowing a domain exists -- the file names
        # change under it and nothing else does.
        domains={
            'conus': dict(),          # the entry above, unchanged
            'ak': dict(
                label='RRFS 3 km Alaska',
                idx=dict(prs='rrfs.t{hh:02d}z.prslev.3km.f{fhr:03d}.ak.grib2',
                         sfc='rrfs.t{hh:02d}z.2dfld.3km.f{fhr:03d}.ak.grib2'),
                file_tpl='rrfs.t{hh:02d}z.prslev.3km.f{fhr:03d}.ak.grib2'),
            'hi': dict(
                label='RRFS 2.5 km Hawaii', ua_sigma=3.0,
                idx=dict(prs='rrfs.t{hh:02d}z.prslev.2p5km.f{fhr:03d}.hi.grib2',
                         sfc='rrfs.t{hh:02d}z.2dfld.2p5km.f{fhr:03d}.hi.grib2'),
                file_tpl='rrfs.t{hh:02d}z.prslev.2p5km.f{fhr:03d}.hi.grib2'),
            'pr': dict(
                label='RRFS 2.5 km Puerto Rico', ua_sigma=3.0,
                idx=dict(prs='rrfs.t{hh:02d}z.prslev.2p5km.f{fhr:03d}.pr.grib2',
                         sfc='rrfs.t{hh:02d}z.2dfld.2p5km.f{fhr:03d}.pr.grib2'),
                file_tpl='rrfs.t{hh:02d}z.prslev.2p5km.f{fhr:03d}.pr.grib2'),
        },
        step_note='every hour out to hour 60 (00Z, 06Z, 12Z and 18Z runs)'),
    # DWD's ICON, the global model on the ICOSAHEDRAL mesh (13 km triangles,
    # no pole problem), read off DWD's open data: one bz2 GRIB per variable
    # per level per hour. weather_maps already reads it as the OCONUS
    # analyses' high-res tier; here it is a MODEL, with a run of its own
    # (wm.fetch_icon_upper / fetch_icon_surface with run=, wm.icon_field for
    # single fields). Scattered points, so the 2-D products grid them first
    # (_icon_mesh). 00Z and 12Z reach F180; 06/18Z stop at F120 and are left
    # off rather than offered with a shorter horizon under the same button.
    'icon': dict(
        kind='icon', label='ICON 13 km (DWD)', max_fhr=180, cycles=(0, 12),
        latency_h=4,
        step_note='every hour out to hour 78, then every 3 hours to hour 180 '
                  '(00Z and 12Z runs)'),
    # CANADA'S MODELS, off the MSC Datamart (open, no key): one GRIB per
    # variable per level per hour, named for what it holds --
    #   <date>/WXO-DD/model_gdps/15km/HH/hhh/<date>THHZ_MSC_GDPS_<Var>_<Level>_
    #   LatLon0.15_PThhhH.grib2
    # -- which is DWD's ICON layout in other words, so the 'msc' kind is the
    # 'icon' kind's shape (a named run, single-field fetches) without the
    # gridding step, because these come on a regular (GDPS) or rotated (RDPS)
    # lat/lon grid. The GDPS is global at 0.15 degrees to F240; the RDPS is
    # North America at 10 km to F84. The 2.5 km HRDPS is left out on purpose:
    # its grid is Canada and the northern tier, and a CONUS chart that is
    # blank south of Kansas is not a CONUS chart.
    'gdps': dict(
        kind='msc', label='GDPS 15 km (Canada)', max_fhr=240, cycles=(0, 12),
        latency_h=5, step_h=3, omega=True,
        msc=dict(path='model_gdps/15km', sys='GDPS', grid='LatLon0.15'),
        step_note='every 3 hours out to hour 240 (00Z and 12Z runs)'),
    'rdps': dict(
        kind='msc', label='RDPS 10 km (Canada)', max_fhr=84,
        cycles=(0, 6, 12, 18), latency_h=4, step_h=3, omega=True,
        msc=dict(path='model_rdps/10km', sys='RDPS', grid='RLatLon0.09'),
        step_note='every 3 hours out to hour 84 (00Z, 06Z, 12Z and 18Z runs)'),
    # CANADA'S ENSEMBLE (GEPS: 20 perturbed members and a control, 0.5 deg).
    # The Datamart posts no mean and no spread for it -- it posts the MEMBERS,
    # all of them in one file per field -- so both are computed here
    # (_msc_members). Its files still wear the Datamart's OLD names
    # (HGT_ISBL_0500, not GeopotentialHeight_IsbL-0500): 'style' picks the
    # spelling, _MSC_GEPS_NAMES the words. Posted 3-hourly to F192 and
    # 6-hourly after; drawn 6-hourly throughout.
    'geps': dict(
        kind='msc', label='GEPS 0.5\u00b0 ensemble mean (Canada)', max_fhr=384,
        cycles=(0, 12), latency_h=6, step_h=6, ens=True, n_members=21,
        msc=dict(path='ensemble/geps/grib2/raw', style='geps'),
        step_note='every 6 hours out to hour 384 (00Z and 12Z runs), '
                  '21 members'),
    # THE MET OFFICE'S GLOBAL MODEL (UKMET), off its open-data bucket on AWS:
    # one NetCDF per field per hour on a regular 2560 x 1920 lat/lon grid
    # (0.14 x 0.09 degrees, ~10 km), read a level and a box at a time (see
    # the 'ukmo' section). 00Z and 12Z reach F168; 06/18Z stop at F069 and
    # are left off, as with ICON. CC BY-SA 4.0: 'credit' goes on every chart.
    'ukmo': dict(
        kind='ukmo', label='UKMET 10 km (Met Office)', max_fhr=168,
        cycles=(0, 12), latency_h=6, omega=True,
        ukmo=dict(path='global-deterministic-10km'),
        credit='© Crown copyright, Met Office · CC BY-SA 4.0',
        step_note='every hour out to hour 54, every 3 hours to hour 144, '
                  'then every 6 hours to hour 168 (00Z and 12Z runs)'),
    # THE NATIONAL BLEND OF MODELS. Not a model: a statistically calibrated
    # blend of dozens of them, posted as the NWS's own best guess at the
    # SENSIBLE WEATHER -- temperature, moisture, wind and gusts, sky, ceiling
    # and visibility, rain, snow (by its own blended snow ratio) and ice (the
    # FRAM accretion model). So it is SURFACE ONLY: no pressure levels, no
    # sea-level pressure, and every upper-air, parcel and shear chart refuses
    # it in words. Read down the .idx road like the RRFS, with three quirks
    # the table names: there is no F000 (first_fhr), wind is posted as speed
    # and direction (wind_sd), and every field has probability and percentile
    # siblings under the same name, which the road leaves out by default.
    # Hourly to F36, 3-hourly to F192, 6-hourly to F264.
    'nbm': dict(
        kind='nomads_filter', label='NBM 2.5 km', max_fhr=264,
        cycles=(0, 6, 12, 18), surface_only=True, first_fhr=1, wind_sd=True,
        step_h=6,         # the ACCUMULATION cadence: its 6-hour buckets
        gust_level='10_m_above_ground', tcdc_level='lev_surface',
        idx=dict(sfc='blend.t{hh:02d}z.core.f{fhr:03d}.co.grib2'),
        file_tpl='blend.t{hh:02d}z.core.f{fhr:03d}.co.grib2',
        pub='https://nomads.ncep.noaa.gov/pub/data/nccf/com/blend/prod/'
            'blend.{ymd}/{hh:02d}/core/',
        step_note='every hour out to hour 36, every 3 hours to hour 192, '
                  'then every 6 hours to hour 264 (surface fields only)'),
    # NOAA's MACHINE-LEARNED GFS (AIGFS: GraphCast trained on and started from
    # the GFS's own analysis), operational on NOMADS beside the RRFS and read
    # down the same .idx road. It posts GraphCast's thirteen levels and very
    # little else: no humidity but q aloft (RH is derived), no 2 m moisture at
    # all, no clouds, no precipitation type. Same 0.25 degree grid as the GFS
    # it learned from -- a different KIND of forecast to lay beside it, like
    # the AIFS beside the IFS.
    'aigfs': dict(
        kind='nomads_filter', label='AIGFS 0.25\u00b0 (AI)', max_fhr=384,
        cycles=(0, 6, 12, 18), step_h=6, ua_stride=1, q_not_rh=True,
        omega=True,
        plevels=(100000, 92500, 85000, 70000, 60000, 50000, 40000, 30000,
                 25000, 20000, 15000, 10000, 5000),
        idx=dict(prs='aigfs.t{hh:02d}z.pres.f{fhr:03d}.grib2',
                 sfc='aigfs.t{hh:02d}z.sfc.f{fhr:03d}.grib2'),
        file_tpl='aigfs.t{hh:02d}z.pres.f{fhr:03d}.grib2',
        pub='https://nomads.ncep.noaa.gov/pub/data/nccf/com/aigfs/prod/'
            'aigfs.{ymd}/{hh:02d}/model/atmos/grib2/',
        step_note='every 6 hours out to hour 384 (00Z, 06Z, 12Z and 18Z runs)'),
    # THE RRFS ENSEMBLE: five 3 km members, F60, each in its own folder with
    # every record marked ENS=+n. Five convection-allowing runs are not a
    # thing to average -- a mean of five storms is a smear where no storm is
    # -- so this entry serves the ENSEMBLE products only (ens_only: paintballs,
    # QPF mean-and-max, max gust) and sends everything else to the RRFS.
    'rrfsens': dict(
        kind='nomads_filter', label='RRFS 3 km ensemble', max_fhr=60,
        cycles=(0, 6, 12, 18), cam=True, ens=True, ens_only=True,
        members=(1, 2, 3, 4, 5), idx_extra=r'^ENS=',
        idx=dict(prs='m{mem:03d}/rrfs.t{hh:02d}z.m{mem:03d}.prslevnomads.3km.'
                     'f{fhr:03d}.conus.grib2',
                 sfc='m{mem:03d}/rrfs.t{hh:02d}z.m{mem:03d}.2dfldnomads.3km.'
                     'f{fhr:03d}.conus.grib2'),
        file_tpl='m001/rrfs.t{hh:02d}z.m001.2dfldnomads.3km.f{fhr:03d}.'
                 'conus.grib2',
        pub='https://nomads.ncep.noaa.gov/pub/data/nccf/com/rrfs/v1.0/'
            'rrfsens.{ymd}/{hh:02d}/',
        step_note='every hour out to hour 60 (00Z, 06Z, 12Z and 18Z runs), '
                  'five members'),
    # THE HREF (v3.1): NCEP's storm-scale ensemble of opportunity, ten members
    # (HRRR, the NAM nest, the FV3 and the HiRes Windows, each with its
    # 12-hour-old twin), boiled down by NCEP itself into ready-made products
    # on the 5 km NDFD grid. Nothing here reads a member: the ENSPROD files
    # are the product, one per KIND of statistic, each with an .idx --
    #   mean  weighted mean (2 m T/Td, CAPE/CIN, MSLP, winds, clouds, ...)
    #   pmmn  probability-matched mean (REFC, UH, 1-h and 3-h QPF)
    #   lpmm  LOCALIZED PMM, QPF only
    #   avrg  plain mean QPF
    #   prob  neighborhood and point probabilities, 114 records an hour
    # -- so a chart is ONE byte range out of ONE of them (_href_field). The
    # directory has no cycle folder (href.{ymd}/ensprod/), hours are two
    # digits, and there is no F00: the ensemble starts at F01, which is
    # `first_fhr`. Checked against the live listing 2026-09-24: 00/06/12/18Z,
    # F01-F48, CONUS (ak/hi/pr also post and are left off -- no sector here
    # asks for them yet). Like the RRFS Ensemble it draws its own charts and
    # nothing else (href_only, _HREF_CMDS).
    'href': dict(
        kind='nomads_filter', label='HREF 3 km ensemble', max_fhr=48,
        cycles=(0, 6, 12, 18), cam=True, ens=True, href_only=True,
        first_fhr=1, idx_extra=r'ens mean',
        idx=dict(prs='href.t{hh:02d}z.conus.mean.f{fhr:02d}.grib2',
                 sfc='href.t{hh:02d}z.conus.mean.f{fhr:02d}.grib2'),
        idx_alt={k: dict(prs=f'href.t{{hh:02d}}z.conus.{k}.f{{fhr:02d}}.grib2',
                         sfc=f'href.t{{hh:02d}}z.conus.{k}.f{{fhr:02d}}.grib2',
                         extra=r'^prob ' if k == 'prob' else r'ens mean')
                 for k in ('pmmn', 'lpmm', 'avrg', 'prob')},
        file_tpl='href.t{hh:02d}z.conus.mean.f{fhr:02d}.grib2',
        pub='https://nomads.ncep.noaa.gov/pub/data/nccf/com/href/prod/'
            'href.{ymd}/ensprod/',
        step_note='every hour from hour 1 to hour 48 (00Z, 06Z, 12Z and 18Z '
                  'runs), ten members as NCEP\'s own mean, PMM and '
                  'probability products'),
    # THE SREF (v7.1): NCEP's 26-member short-range ensemble (13 FV3 + 13
    # ARW, 03/09/15/21Z), and the HREF's elder -- the same idea, NCEP's own
    # ENSPROD statistics and one .idx record per chart, but ONE FILE PER
    # RUN: every hour F00-F87 of a statistic is in the same grib2, 300-650 MB
    # of it, so a record is picked by the .idx TIME column as well as by
    # variable and level (`idx_all_hours`, _nomads_idx_blob). The 16 km CONUS
    # grid (pgrb132, 3-hourly); the 40 km one (pgrb212) adds hours between,
    # at a resolution no chart here wants. Checked against the live listing
    # 2026-09-24:
    #   mean    'wt ens mean' (winds, heights, T/Td, CAPE/CIN, APCP, SNOL)
    #   spread  'ens std dev' of the same (the Ensemble group's spread charts)
    #   prob    point probabilities, the share of the 26 members
    #   max     the member maximum (NCEP labels it 'wt ens mean' too)
    # APCP and SNOL post 3-, 6-, 12- and 24-h windows ending at every hour.
    # The p10-p90, min and mode files, the _SPC probabilities (NCEP-local
    # codes this suite cannot name honestly), and the Alaska/Pacific grids
    # are left off. Like the HREF it draws its own charts -- plus the mean-
    # and-spread three, off its own spread file (sref_only, _SREF_CMDS).
    'sref': dict(
        kind='nomads_filter', label='SREF 16 km ensemble', max_fhr=87,
        cycles=(3, 9, 15, 21), step_h=3, ens=True, sref_only=True,
        idx_all_hours=True, n_members=26, idx_extra=r'^wt ens mean$',
        idx=dict(prs='sref.t{hh:02d}z.pgrb132.mean_3hrly.grib2',
                 sfc='sref.t{hh:02d}z.pgrb132.mean_3hrly.grib2'),
        idx_alt={k: dict(prs=f'sref.t{{hh:02d}}z.pgrb132.{f}_3hrly.grib2',
                         sfc=f'sref.t{{hh:02d}}z.pgrb132.{f}_3hrly.grib2',
                         extra=x)
                 for k, f, x in (('spr', 'spread', r'^ens std dev$'),
                                 ('prob', 'prob', r'^prob '),
                                 ('max', 'max', r'^wt ens mean$'))},
        file_tpl='sref.t{hh:02d}z.pgrb132.mean_3hrly.grib2',
        pub='https://nomads.ncep.noaa.gov/pub/data/nccf/com/sref/prod/'
            'sref.{ymd}/{hh:02d}/ensprod/',
        step_note='every 3 hours out to hour 87 (03Z, 09Z, 15Z and 21Z '
                  'runs), 26 members as NCEP\'s own mean, spread and '
                  'probability products'),
    # NOAA's MACHINE-LEARNED ENSEMBLE (AIGEFS: 31 GraphCast members), as its
    # MEAN, with the spread files beside it. Nothing here is new: the AIGFS's
    # files (13 levels, q for humidity, omega, no 2 m moisture) posted the
    # GEFS's way (ens mean / ens std dev, pres and sfc apart, 6-hour
    # precipitation buckets and no run total). A table row.
    'aigefs': dict(
        kind='nomads_filter', label='AIGEFS 0.25\u00b0 ensemble mean (AI)',
        max_fhr=384, cycles=(0, 6, 12, 18), step_h=6, ua_stride=1,
        q_not_rh=True, omega=True, ens=True, bucket6=True,
        plevels=(100000, 92500, 85000, 70000, 60000, 50000, 40000, 30000,
                 25000, 20000, 15000, 10000, 5000),
        idx=dict(prs='aigefs.t{hh:02d}z.pres.avg.f{fhr:03d}.grib2',
                 sfc='aigefs.t{hh:02d}z.sfc.avg.f{fhr:03d}.grib2'),
        idx_extra=r'^ens mean$',
        idx_alt=dict(spr=dict(
            prs='aigefs.t{hh:02d}z.pres.spr.f{fhr:03d}.grib2',
            sfc='aigefs.t{hh:02d}z.sfc.spr.f{fhr:03d}.grib2',
            extra=r'^ens std dev$')),
        file_tpl='aigefs.t{hh:02d}z.pres.avg.f{fhr:03d}.grib2',
        pub='https://nomads.ncep.noaa.gov/pub/data/nccf/com/aigefs/prod/'
            'aigefs.{ymd}/{hh:02d}/ensstat/products/atmos/grib2/',
        step_note='every 6 hours out to hour 384 (00Z, 06Z, 12Z and 18Z runs)'),
    # ECMWF's MACHINE-LEARNED forecast (AIFS single), on the same open-data
    # portal and mirrors as the IFS, in the same files with a different
    # product folder -- so it is the IFS path with three numbers changed: four
    # cycles a day instead of two, every 6 hours the whole way out, and
    # humidity as q (which the fetch already turns into RH). Same 0.25 degree
    # grid, so nothing here is sharper than the IFS; it is a different KIND of
    # forecast to lay beside it.
    'aifs': dict(
        kind='ecmwf', product='aifs-single', step_h=6, latency_h=5,
        tp_to_mm=1.0,     # AIFS tp is kg m-2; the IFS's is metres
        label='ECMWF AIFS 0.25\u00b0 (AI, open data)', max_fhr=360,
        cycles=(0, 6, 12, 18),
        base='https://data.ecmwf.int/forecasts',
        step_note='every 6 hours out to hour 360 (00Z, 06Z, 12Z and 18Z runs)'),
    # ECMWF'S TWO ENSEMBLES, off the same open data as the two runs above,
    # read MEMBER BY MEMBER (fb_ecmwf_ens). Unlike the GEFS, ECMWF posts no
    # ready-made mean or spread file -- only the members, each field of each
    # one its own 0.4-0.9 MB message -- so every chart here streams fifty
    # messages of the one field it shows through running float32
    # accumulators (mean, variance, exceedance counts) and keeps only that.
    # Which is also why these two draw the ENSEMBLE charts and nothing else
    # (`ens_system`, _ECENS_CMDS): a thickness chart off the mean would be
    # five fields of fifty members a frame, ~8 GB for one fan, for a picture
    # smoother than the deterministic run beside it.
    #   IFS ENS   50 perturbed members (the open data carries no control), 3-h
    #             to F144 and 6-h to F360 on 00/12Z (06/18Z stop at F144 and
    #             are left off, as the oper run's are).
    #   AIFS ENS  control + 50, 6-hourly to F360 on all four cycles.
    'ecens': dict(
        kind='ecmwf', product='ifs', ens_system='ifs', ens=True,
        n_members=50, latency_h=8,
        label='ECMWF ENS 0.25° (IFS, 50 members)', max_fhr=360,
        cycles=(0, 12),
        base='https://data.ecmwf.int/forecasts',
        step_note='every 3 hours out to hour 144, then every 6 hours out to '
                  'hour 360 (00Z and 12Z runs), 50 members'),
    'aifsens': dict(
        kind='ecmwf', product='aifs-ens', ens_system='aifs-ens', ens=True,
        n_members=51, step_h=6, latency_h=6,
        label='ECMWF AIFS ENS 0.25° (AI, 51 members)', max_fhr=360,
        cycles=(0, 6, 12, 18),
        base='https://data.ecmwf.int/forecasts',
        step_note='every 6 hours out to hour 360 (00Z, 06Z, 12Z and 18Z '
                  'runs), 51 members'),
    # THE GEFS, AS ITS MEAN. UCAR's Global_1p0deg_Ensemble collection this
    # entry used to read is gone (404 on every catalog under grib/NCEP/GEFS,
    # found 2026-09-19), so "GEFS Ensemble" drew nothing. NCEP posts the 31
    # members' MEAN (geavg) and STANDARD DEVIATION (gespr) as ready-made
    # 0.5 degree files with .idx sidecars, so the mean rides the .idx road as a
    # model like any other -- `idx_extra` because every record in those files
    # is marked 'ens mean', which the road otherwise takes for a statistical
    # sibling and leaves out -- and the spread files feed the mean-and-spread
    # charts (`idx_alt`, run_spread*). A mean is SMOOTHER than any member by
    # construction and gets smoother with lead: that is what it is for, and
    # why the spread chart exists beside it.
    'gefs': dict(
        kind='nomads_filter', label='GEFS 0.5\u00b0 ensemble mean',
        max_fhr=384, cycles=(0, 6, 12, 18), ens=True, ua_stride=1,
        step_h=6, bucket6=True,
        plevels=(100000, 92500, 85000, 70000, 50000, 30000, 25000, 20000,
                 10000, 5000, 1000),
        idx=dict(prs='geavg.t{hh:02d}z.pgrb2a.0p50.f{fhr:03d}',
                 sfc='geavg.t{hh:02d}z.pgrb2a.0p50.f{fhr:03d}'),
        idx_extra=r'^ens mean$',
        idx_alt=dict(spr=dict(
            prs='gespr.t{hh:02d}z.pgrb2a.0p50.f{fhr:03d}',
            sfc='gespr.t{hh:02d}z.pgrb2a.0p50.f{fhr:03d}',
            extra=r'^ens std dev$')),
        file_tpl='geavg.t{hh:02d}z.pgrb2a.0p50.f{fhr:03d}',
        pub='https://nomads.ncep.noaa.gov/pub/data/nccf/com/gens/prod/'
            'gefs.{ymd}/{hh:02d}/atmos/pgrb2ap5/',
        step_note='every 3 hours out to hour 240, then every 6 hours to hour '
                  '384 (00Z, 06Z, 12Z and 18Z runs)'),
    # NCEP's CLIMATE FORECAST SYSTEM v2 at its 6-hourly resolution. UCAR
    # retired its CFS collection exactly as it retired the GEFS's -- every
    # catalog under grib/NCEP/CFS answers 404 and the IDD forecast-model list
    # carries no CFS at all (checked 2026-09-20) -- so this model drew nothing
    # at all until it was moved here, onto NCEP's own files down the .idx road
    # the rest of the NOMADS family already rides.
    #
    # THE FILE NAMES ARE THE UNUSUAL PART, and the reason _nomads_path_args
    # exists: every other model here names a file by its cycle and forecast
    # HOUR, the CFS by its cycle and the VALID TIME, with the member in the
    # directory rather than in the file name.
    #
    # TWO FILES, which is the shape the road already expects: `pgbf` is the
    # pressure file (37 isobaric levels of HGT/TMP/UGRD/VGRD/RH, and MSLP,
    # APCP, CAPE/CIN, PWAT and helicity with them) and `flxf` the surface and
    # flux file (2 m temperature, 10 m wind, PRATE, cloud). `idx_probe_both`
    # is what routes a record between them: the CFS keeps its MSLP, its
    # accumulation buckets and its precipitation types in the PRESSURE file
    # under the same 'surface' and 'mean sea level' names the flux file uses
    # for other fields, so the level alone cannot say which file to open.
    #
    # MEMBER 01 is the one that runs the full nine months -- the other three
    # members of a cycle stop earlier -- so it is the member the road reads.
    # 720 hours is a month, which is as far as a 6-hourly synoptic chart is
    # worth drawing from a seasonal model. The SEASONAL products (monthly
    # means, anomalies against CFSv2's own hindcast climatology, the Nino-3.4
    # plume) are a separate suite and always were: cfs_common.py with
    # cfs_maps.py and cfs_plume.py, behind the Climate tab.
    'cfs': dict(
        kind='nomads_filter', label='CFS v2 1° (seasonal)', max_fhr=720,
        cycles=(0, 6, 12, 18), step_h=6, ua_stride=1,
        # No run total: rain arrives as one 6-hour bucket per file
        # ('18-24 hour acc fcst'), which is the GEFS's and the NBM's shape.
        bucket6=True,
        # THE PARCEL FAMILY, off its own pressure file. The 3 km models needed
        # fb_prs_profile because their FEEDS were thin; the CFS needs it
        # because its ladder lives in a GRIB file rather than on THREDDS --
        # and that ladder is 37 levels deep with RH on all of them, more than
        # the GFS carries. Its own CAPE and CIN records ride along, so the
        # layer-CAPE charts come back with the parcel ones.
        prs_profile=True,
        idx=dict(prs='6hrly_grib_{mem:02d}/pgbf{valid}.{mem:02d}.{init}.grb2',
                 sfc='6hrly_grib_{mem:02d}/flxf{valid}.{mem:02d}.{init}.grb2'),
        idx_probe_both=True,
        file_tpl='6hrly_grib_{mem:02d}/pgbf{valid}.{mem:02d}.{init}.grb2',
        pub='https://nomads.ncep.noaa.gov/pub/data/nccf/com/cfs/prod/'
            'cfs.{ymd}/{hh:02d}/',
        step_note='every 6 hours out to hour 720 (00Z, 06Z, 12Z and 18Z runs)'),
}

# --- Run state (set in main) ----------------------------------------
MODEL = 'gfs'      # active model key
MODEL_DOMAIN = None  # a model's own domain for the active sector ('ak' ...)
# The sector's RRFS domain, remembered even when the chart's own model is
# the GFS. The FrostByte Blend fetches the RRFS as a tier (_as_tier); without
# this, Alaska was laid over with the CONUS file, because the domain was
# chosen from the base model and the GFS has none.
SECTOR_RRFS_DOM = None
# ...and the REST of the RRFS grids inside the frame, on the one sector that
# holds more than one (the overview: 'ak', 'hi', 'pr' after the CONUS file).
SECTOR_RRFS_MORE = ()
DRAW_FRONTS = False  # opt-in via --fronts: synthesized fronts on mslp
FHR = 0            # forecast hour currently being generated
RUN_DT = None      # model cycle time (UTC)
VALID_DT = None    # RUN_DT + FHR
RUN_PIN = None     # --run YYYYMMDDHH: pin a specific cycle instead of latest
_PIN_CAT = None    # resolved per-run THREDDS catalog URL when RUN_PIN is set
HRRR_NOMADS_RUN = False   # active HRRR cycle is one THREDDS doesn't carry yet


def _run_stamp_text():
    """This chart's model INIT cycle, as the header says it — 'GFS INIT 12Z'.

    A forecast's sub-bar shows the VALID time, so the run is the official clock
    that isn't on the chart yet. None until a fetcher has resolved a cycle, and
    read at DRAW time (wm.RUN_STAMP_HOOK, installed in main) because that is
    the first moment every frame has one.

    A BLENDED frame names both runs -- 'RRFS/GFS INIT 12Z', or each model's
    own cycle when the tier's is not the base's. It said only the base's
    while the RRFS drew most of the frame, and read as a GFS-only chart
    (Evan, 2026-09-28: "it only says GFS at the top")."""
    if RUN_DT is None:
        return None
    base = f"{MODEL.upper()} INIT {RUN_DT:%H}Z"
    tier = None
    if VALID_DT is not None and blend_label():
        tier = _tier_run_cache.get(
            (BLEND_TIER_MODEL,
             VALID_DT.replace(minute=0, second=0, microsecond=0)))
    if not tier:
        return base
    name = BLEND_TIER_MODEL.upper()
    if tier[0] == RUN_DT:
        return f"{name}/{MODEL.upper()} INIT {RUN_DT:%H}Z"
    return f"{name} INIT {tier[0]:%H}Z/{base}"


def _banner_run_stamp():
    """Announce the INIT cycle for the broadcast banner's chip by hand.

    The hook in main() does this for every product now; this stays for the one
    caller that always did it explicitly, and both go through the same text."""
    text = _run_stamp_text()
    if text:
        wm.set_banner_stamp(text)

_DSNAME_RE = re.compile(r'(\d{8})_(\d{4})')

# THE GFS, HOURLY, UNDER THE BLEND. UCAR's 0.25 degree collection -- the road
# every GFS chart here reads -- carries the run every THIRD hour, so the CONUS
# Blend, whose base is the GFS, was snapped onto F000, F003, F006... and its
# RRFS tier, which posts every hour to F060, lost two frames in three. Evan,
# 2026-09-28: "i thought the RRFS would give it one step instead of three
# steps until 60 hours out". NOMADS posts the same run EVERY hour to F120, so
# a Blend frame between UCAR's steps reads its base off those files instead
# (GFS_HOURLY_ON, set per frame in main's _set_hour; _gfs_hourly_hour says
# which hours). Same model, same cycle, same name on the chart: only the
# road changes, and it is the .idx road the RRFS and the AIGFS already ride,
# because the grib filter's precipitation reader walks the NAM nest's 3-hour
# buckets and the GFS file carries a run total ('0-7 hour acc') beside its
# 6-hour-resetting bucket (checked against the live .idx, 2026-09-28).
GFS_HOURLY = dict(
    kind='nomads_filter', ua_stride=1, max_fhr=120, cycles=(0, 6, 12, 18),
    omega=True,           # VVEL on every mandatory level, as UCAR's has
    idx=dict(prs='gfs.t{hh:02d}z.pgrb2.0p25.f{fhr:03d}',
             sfc='gfs.t{hh:02d}z.pgrb2.0p25.f{fhr:03d}'),
    file_tpl='gfs.t{hh:02d}z.pgrb2.0p25.f{fhr:03d}',
    pub='https://nomads.ncep.noaa.gov/pub/data/nccf/com/gfs/prod/'
        'gfs.{ymd}/{hh:02d}/atmos/')
GFS_HOURLY_ON = False   # this frame's GFS is read off GFS_HOURLY


def _md():
    """The active model's table -- its DOMAIN's, where it has one.

    A model with a `domains` table posts the same cycle as several separate
    grids (the RRFS: CONUS and Alaska at 3 km, Hawaii and Puerto Rico at
    2.5 km). MODEL_DOMAIN is set from the sector in main(), and the overlay
    here is what makes every fetcher follow -- they all read `_md()` for the
    file names, so none of them has to know. The GFS's hourly road under the
    Blend (GFS_HOURLY) is an overlay of the same kind."""
    md = MODELS[MODEL]
    over = (md.get('domains') or {}).get(MODEL_DOMAIN or '')
    if over:
        md = dict(md, **over)
    if MODEL == 'gfs' and GFS_HOURLY_ON:
        md = dict(md, **GFS_HOURLY)
    return md


def _model_tag():
    """MODEL for anything that keys by it -- the disk caches above all. The
    domain belongs in that key: the ak and conus files of one cycle hold the
    same variables at the same hour over different ground, so without it the
    second one asked for would be served the first one's bytes. So does the
    GFS's hourly road: its crop is not UCAR's."""
    if MODEL == 'gfs' and GFS_HOURLY_ON:
        return 'gfs.1h'
    return MODEL if not MODEL_DOMAIN else f"{MODEL}.{MODEL_DOMAIN}"


def _active_catalog():
    """The THREDDS catalog every fetch should open: latest.xml normally, or
    the pinned cycle's own per-run catalog when --run is in effect. UCAR grib
    collections expose each run as a catalogRef named like
    'HRRR_CONUS_2p5km_20260715_2200.grib2' whose catalog holds exactly that
    run's dataset — so pinning is just swapping the catalog URL, and it flows
    through the engine's CAPE/shear/composite fetchers untouched (they all do
    TDSCatalog(url).datasets[0]).

    None for models with no THREDDS collection at all (the NAM 3 km nest):
    their profile products read the model's own pressure-level files, so the
    catalog argument is carried through the engine signatures and never
    opened. Also None on an HRRR cycle THREDDS hasn't relayed yet — falling
    back to 'latest.xml' there would quietly draw the PREVIOUS cycle's fields
    under this one's title, which is the failure the per-run pin exists to
    prevent."""
    if HRRR_NOMADS_RUN:
        return None
    return _PIN_CAT or _md().get('cat')


def _thredds_run_refs():
    """Available cycles on the active model's THREDDS collection, newest
    first -> [(run_dt, ref_name), ...] (UCAR keeps ~2-3 days; hourly HRRR)."""
    base = _md()['cat'].replace('latest.xml', 'catalog.xml')
    cat = _retry(lambda: TDSCatalog(base), f"{_md()['label']} collection catalog")
    runs = []
    for name in cat.catalog_refs:
        m = _DSNAME_RE.search(name)
        if m:
            runs.append((datetime.strptime(m.group(1) + m.group(2), '%Y%m%d%H%M')
                         .replace(tzinfo=timezone.utc), name))
    runs.sort(reverse=True)
    return runs


# --- HRRR: NCEP posts a cycle about an hour before UCAR relays it -----
# The UCAR collection is fed by the NOAAPort/IDD broadcast, so its newest
# HRRR run trails NCEP's own site by roughly a cycle (measured 2026-08-13:
# at 1644Z the newest run on THREDDS was 14Z while 15Z had been complete
# through F18 on NOMADS since ~1550Z). Products that read the wrfsfc files
# end to end have no reason to wait for the relay — they resolve 'latest'
# against NOMADS instead. Anything drawn off the THREDDS feed still does.


def _hrrr_nomads_posted(run, fhr=0):
    """Has NOMADS or AWS S3 posted this HRRR cycle out to hour ``fhr``? HEADs the
    file's .idx — a few kB against the wrfsfc file's ~130 MB, and NCEP writes
    it only once the grib2 beside it is complete."""
    md = MODELS['hrrr']
    url = (md['pub'].format(ymd=run.strftime('%Y%m%d'))
           + md['file_tpl'].format(hh=run.hour, fhr=int(fhr)) + '.idx')
    s3_url = f"https://noaa-hrrr-bdp-pds.s3.amazonaws.com/hrrr.{run.strftime('%Y%m%d')}/conus/hrrr.t{run.hour:02d}z.wrfsfcf{int(fhr):02d}.grib2.idx"
    for target in (url, s3_url):
        try:
            if _retry(lambda u=target: requests.head(u, timeout=10,
                                                    allow_redirects=True).status_code,
                      'HRRR cycle probe', tries=1) == 200:
                return True
        except Exception:
            continue
    return False


def _hrrr_nomads_latest(need_fhr=0):
    """Newest HRRR cycle NOMADS carries THROUGH hour ``need_fhr`` -> run
    datetime, or None when the site answers nothing at all. Probes cycles concurrently."""
    now = datetime.now(timezone.utc).replace(minute=0, second=0, microsecond=0)
    need = max(0, min(int(need_fhr), 18))
    candidates = [now - timedelta(hours=back) for back in range(0, 8)]

    def _check(run):
        return run if _hrrr_nomads_posted(run, need) else None

    with concurrent.futures.ThreadPoolExecutor(max_workers=min(len(candidates), 8)) as ex:
        results = list(ex.map(_check, candidates))
        for r in results:
            if r is not None:
                return r
    return None


def _hrrr_nomads_run_refs(limit=30, newer_than=None):
    """HRRR cycles on NOMADS that THREDDS hasn't relayed yet, newest first.
    Walked back hourly from the newest complete cycle and stopped at
    ``newer_than`` (the newest run the THREDDS catalog already lists), so the
    run picker only pays for the gap between the two feeds — usually one
    cycle, occasionally two."""
    newest = _hrrr_nomads_latest(18)
    if newest is None:
        return []
    out = []
    for back in range(0, limit):
        run = newest - timedelta(hours=back)
        if newer_than is not None and run <= newer_than:
            break
        out.append(run)
    return out


def _apply_run_pin(command=None, need_fhr=0):
    """Aim the process at the --run cycle (validating it actually exists on
    the model's feed) instead of resolving 'latest'. Raises RuntimeError with
    a `runs`-command hint when the cycle isn't posted / already purged."""
    global RUN_DT, _PIN_CAT, HRRR_NOMADS_RUN
    md = _md()
    hint = f"; `forecast_maps.py runs --model {MODEL}` lists what's available"
    if md['kind'] == 'thredds':
        want = f"{RUN_PIN:%Y%m%d}_{RUN_PIN:%H%M}"
        for run_dt, name in _thredds_run_refs():
            if run_dt == RUN_PIN:
                _PIN_CAT = md['cat'].replace('latest.xml', name + '/catalog.xml')
                RUN_DT = RUN_PIN
                logging.info(f"Pinned {md['label']} cycle {RUN_PIN:%Y-%m-%d %HZ} "
                             f"({name}).")
                return
        # The newest HRRR cycle or two live on NOMADS before UCAR relays
        # them, and the run picker offers them (flagged). Honor the pin for
        # the products that read those files anyway; for the rest, say which
        # feed is missing it rather than 'not posted yet'.
        if MODEL == 'hrrr':
            need = max(0, min(int(need_fhr), 18))
            if _hrrr_nomads_only(command) and _hrrr_nomads_posted(RUN_PIN, need):
                RUN_DT = RUN_PIN
                HRRR_NOMADS_RUN = True
                logging.info(f"Pinned {md['label']} cycle "
                             f"{RUN_PIN:%Y-%m-%d %HZ} (NOMADS wrfsfc — UCAR's "
                             f"feed hasn't relayed this cycle yet).")
                return
            if _hrrr_nomads_posted(RUN_PIN):
                raise RuntimeError(
                    f"The {RUN_PIN:%HZ} HRRR is posted at NCEP but hasn't "
                    f"reached UCAR's feed yet, and this chart is drawn from "
                    f"that feed (it usually relays about an hour behind). "
                    f"Pick the newest unflagged cycle for this product, or "
                    f"use {RUN_PIN:%HZ} for simulated reflectivity/satellite, "
                    f"smoke or the precip totals.")
        raise RuntimeError(f"{md['label']} has no {want} run on THREDDS "
                           f"(not posted yet, or already purged){hint}.")
    if RUN_PIN.hour not in md.get('cycles', range(24)):
        raise RuntimeError(f"{md['label']} only runs at "
                           f"{'/'.join(f'{c:02d}Z' for c in md['cycles'])}; "
                           f"{RUN_PIN:%HZ} isn't a cycle{hint}.")
    if md['kind'] == 'nomads_filter':
        _pin_args = _nomads_path_args(RUN_PIN, md.get('first_fhr', 0))
        url = (md['pub'].format(**_pin_args)
               + md['file_tpl'].format(**_pin_args) + '.idx')
        ok = _retry(lambda: requests.head(url, timeout=20,
                                          allow_redirects=True).status_code,
                    'run-pin probe', tries=2) == 200
    elif md['kind'] == 'icon':      # DWD's own tree, not ECMWF's mirrors
        ok = _icon_posted(RUN_PIN)
    elif md['kind'] == 'msc':       # the Datamart fills a run hour by hour
        step = int(md.get('step_h') or 1)
        ok = _msc_posted(RUN_PIN, min(int(need_fhr or 0) // step * step,
                                      md['max_fhr']))
    elif md['kind'] == 'ukmo':
        ok = _ukmo_posted(RUN_PIN, min((h for h in _ukmo_ladder()
                                        if h >= int(need_fhr or 0)),
                                       default=md['max_fhr']))
    else:   # ecmwf: any mirror, the throttled portal last
        ok = _ecmwf_posted(RUN_PIN)
    if not ok:
        raise RuntimeError(f"{md['label']} {RUN_PIN:%Y-%m-%d %HZ} isn't "
                           f"reachable (not posted yet, or purged){hint}.")
    RUN_DT = RUN_PIN
    logging.info(f"Pinned {md['label']} cycle {RUN_PIN:%Y-%m-%d %HZ}.")


def list_runs():
    """Print the model's available cycles as machine-readable 'RUN <stamp>
    <label>' lines (the GUI's run-picker refresh parses these). THREDDS
    models read one collection catalog; nam3k/ecmwf probe their posting
    sites cycle-by-cycle (HEAD requests, throttled)."""
    md = _md()
    runs = []
    notes = {}
    if md['kind'] == 'thredds':
        if MODEL == 'hrrr':
            # The relay lag leaves the newest cycle or two on NOMADS only.
            # They're real, complete runs and the imagery/precip products
            # draw them fine, so list them — flagged, because the upper-air
            # charts and the parcel products can't reach them yet. UCAR being
            # unreachable is not a reason to list nothing: the cycles NCEP has
            # are still worth offering, all of them flagged.
            try:
                runs = [dt for dt, _ in _thredds_run_refs()][:30]
            except Exception as e:
                logging.warning(f"UCAR's HRRR catalog didn't answer ({e}); "
                                f"listing the cycles NCEP has instead.")
            ahead = _hrrr_nomads_run_refs(
                newer_than=runs[0] if runs else None)
            notes = {r: ' (imagery/precip only)' for r in ahead}
            runs = sorted(set(ahead) | set(runs), reverse=True)[:30]
        else:
            runs = [dt for dt, _ in _thredds_run_refs()][:30]
    else:
        now = datetime.now(timezone.utc)
        days = 3 if md['kind'] == 'ecmwf' else 2
        candidates = []
        for back in range(0, days):
            day = now - timedelta(days=back)
            for hh in sorted(md['cycles'], reverse=True):
                run = day.replace(hour=hh, minute=0, second=0, microsecond=0)
                if run > now:
                    continue
                if md['kind'] == 'nomads_filter':
                    _a = _nomads_path_args(run, md.get('first_fhr', 0))
                    url = (md['pub'].format(**_a)
                           + md['file_tpl'].format(**_a) + '.idx')
                    # The NAM nest's S3 mirror, and ONLY the nest's: asked
                    # for every model on this road, it listed a cycle of
                    # the HREF (or the NBM, or the GEFS) as posted the
                    # moment the NAM had it.
                    fb_url = (f"https://noaa-nam-pds.s3.amazonaws.com/nam.{run.strftime('%Y%m%d')}/nam.t{hh:02d}z.conusnest.gef00.tm00.grib2.idx"
                              if MODEL == 'nam3k' else None)
                else:
                    url = _ecmwf_index_url(_ecmwf_url(run, 0))
                    fb_url = None
                candidates.append((run, url, fb_url))

        def _probe_cand(item):
            run, u, fb = item
            if md['kind'] == 'icon':
                return run if _icon_posted(run) else None
            if md['kind'] == 'msc':
                return run if _msc_posted(run) else None
            if md['kind'] == 'ukmo':
                return run if _ukmo_posted(run) else None
            if md['kind'] == 'ecmwf':
                # buckets first: six throttled HEADs at the portal is how a
                # busy afternoon listed "no cycles found"
                return run if _ecmwf_posted(run) else None
            targets = [u]
            if fb:
                targets.append(fb)
            for t in targets:
                try:
                    if _retry(lambda target=t: requests.head(
                            target, timeout=10, allow_redirects=True).status_code,
                            'runs probe', tries=1) == 200:
                        return run
                except Exception:
                    continue
            return None

        with concurrent.futures.ThreadPoolExecutor(max_workers=min(len(candidates), 8)) as ex:
            results = list(ex.map(_probe_cand, candidates))
            for r in results:
                if r is not None:
                    runs.append(r)
    if not runs:
        # Raise instead of returning: the GUI's run-picker refresh reads the
        # exit code, and a zero-cycle listing that exits 0 reads as "the model
        # has no runs" rather than "the probe failed".
        raise RuntimeError("no cycles found (posting site unreachable, or "
                           "collection empty)")
    for run in runs:
        print(f"RUN {run:%Y%m%d%H} {run:%d %b %HZ}{notes.get(run, '')}",
              flush=True)


def _parse_fhr_spec(spec, max_fhr):
    """'24' | '0,24,48' | '0-120/24' (range step defaults to 6) -> sorted list,
    clamped to [0, max_fhr]."""
    hours = []
    for part in str(spec).split(','):
        part = part.strip()
        if not part:
            continue
        m = re.match(r'^(\d+)\s*-\s*(\d+)(?:\s*/\s*(\d+))?$', part)
        if m:
            a, b = int(m.group(1)), int(m.group(2))
            step = int(m.group(3) or 6) or 6
            hours.extend(range(min(a, b), max(a, b) + 1, step))
        elif part.isdigit():
            hours.append(int(part))
        else:
            logging.warning(f"Ignoring unrecognized --fhr token '{part}'")
    return sorted({min(max(h, 0), max_fhr) for h in hours}) or [0]


def _snap_ecmwf(fhr):
    """ECMWF oper open data posts 3-hourly steps to F144, 6-hourly F150-F360.
    Snaps to the NEAREST legal step (the 145-149 gap goes to whichever of
    F144/F150 is closer, not blindly up to F150)."""
    step = _md().get('step_h')
    if step:                                 # AIFS: one cadence, start to end
        return min(_md()['max_fhr'], int(round(fhr / float(step))) * int(step))
    if fhr <= 144:
        return int(round(fhr / 3.0)) * 3
    if fhr < 150:
        return 144 if (fhr - 144) <= (150 - fhr) else 150
    return min(360, int(round(fhr / 6.0)) * 6)


# ====================================================================
# 2. UPPER-AIR FETCHERS  (each returns wm.fetch_upper_air_model's dict)
# ====================================================================
def _meshgrid_coords(lon, lat, field_shape):
    """Promote 1-D lat/lon axes to the 2-D (ny, nx) mesh the wm blender
    expects (copied from weather_maps_wpac.py; regular-grid models hand
    back 1-D axes where RAP hands back 2-D auxiliaries)."""
    lon = np.asarray(lon)
    lat = np.asarray(lat)
    if lon.ndim == 2 and lat.ndim == 2:
        return lon, lat
    ny, nx = field_shape
    lon1d, lat1d = lon.ravel(), lat.ravel()
    if lon1d.size == nx and lat1d.size == ny:
        return np.meshgrid(lon1d, lat1d)
    if lon1d.size == ny and lat1d.size == nx:
        LON, LAT = np.meshgrid(lon1d, lat1d)
        return LON.T, LAT.T
    return np.broadcast_to(lon1d[:nx], field_shape).copy(), \
           np.broadcast_to(lat1d[:ny][:, None], field_shape).copy()


def _unmask(a):
    """netCDF4/OPeNDAP hand back masked arrays with 9.999e20 fills; the wm
    blender wants plain float arrays with NaN holes."""
    if a is None:
        return None
    a = np.ma.masked_invalid(np.ma.masked_greater(np.ma.asarray(a), 1e19))
    return np.ma.filled(a.astype('float64'), np.nan)


def _log_actual_valid(data):
    """Best-effort: read the time coordinate of an NCSS reply and log the
    valid time the server actually returned (it snaps to nearest available,
    e.g. when a run is only partially posted). Returns the actual valid
    datetime (or None) so callers can refuse to render a mislabeled frame."""
    try:
        import netCDF4
        tvars = [n for n in data.variables if n.startswith('time')]
        if not tvars:
            return None
        tv = data.variables[tvars[0]]
        val = netCDF4.num2date(np.ravel(tv[:])[0], tv.units)
        actual = datetime(val.year, val.month, val.day, val.hour,
                          tzinfo=timezone.utc)
        if VALID_DT is not None and abs((actual - VALID_DT).total_seconds()) > 1800:
            logging.warning(f"    Server returned valid {actual:%Y-%m-%d %HZ} "
                            f"(requested {VALID_DT:%Y-%m-%d %HZ}) — run may not "
                            f"extend to F{FHR:03d} yet.")
        else:
            logging.info(f"    Valid {actual:%Y-%m-%d %HZ} confirmed.")
        return actual
    except Exception:
        return None


# ---------------------- polite HTTP client ---------------------------
# UCAR THREDDS and NOMADS both rate-limit bursty clients (the connection/443
# errors seen mid-animation are temporary auto-throttles, not bans, and lift
# on their own). Two defenses here: (1) every outbound request is spaced
# REQUEST_GAP_S apart and retried with backoff on transient failures; and
# (2) multi-hour THREDDS runs fetch each level's ENTIRE time window in one
# NCSS request and slice frames locally, collapsing ~80 requests into ~2.
REQUEST_GAP_S = 1.2
_LAST_HIT = 0.0


def _throttle():
    global _LAST_HIT
    wait = _LAST_HIT + REQUEST_GAP_S - time.time()
    if wait > 0:
        time.sleep(wait)
    _LAST_HIT = time.time()


def _structural_400(msg):
    """Server replies that describe the request, not the weather of the
    network: retrying these verbatim can never succeed. Includes NOMADS
    404s / 'file is not present' — a forecast file that isn't posted won't
    appear on a 4-12 s backoff cadence, and animations past a cycle's
    horizon would otherwise burn 3 doomed requests per frame."""
    return ('different vertical levels' in msg
            or 'is not contained' in msg
            or 'does not intersect' in msg
            or '404 Client Error' in msg
            or 'is not present' in msg)


def _retry(fn, what, tries=3, pace=True):
    last = None
    for k in range(tries):
        try:
            if pace:
                _throttle()
            return fn()
        except Exception as e:
            last = e
            if _structural_400(str(e)):
                raise
            if k < tries - 1:
                back = 4 * (k + 1)
                logging.warning(f"{what} hiccup ({str(e)[:120]}); retrying in {back}s...")
                time.sleep(back)
    raise last


# ---------------------- THREDDS (gfs / nam / hrrr) -------------------
_ISO_CORE = ['Geopotential_height_isobaric', 'u-component_of_wind_isobaric',
             'v-component_of_wind_isobaric', 'Temperature_isobaric']
_ISO_RH = 'Relative_humidity_isobaric'
_ISO_Q = 'Specific_humidity_isobaric'
_ISO_DPT = 'Dewpoint_temperature_isobaric'

# (MODEL, level) -> {'times': [datetime...], 'fields': {name: float32 [t,y,x]},
#                    'lat2d': ..., 'lon2d': ...}
_TR_CACHE = {}
# ...and the HEIGHTS-ONLY windows (wm.UA_WANT_FIELDS == ('hgt',)), kept
# apart: a full window answers a heights-only ask, never the other way --
# a window of heights alone served to a product wanting the winds would be
# a chart of zeros. Same (MODEL, level) keys, so the prefetch child can
# replay these under the channel too.
_TR_CACHE_HGT = {}


def _ua_heights_only():
    return tuple(wm.UA_WANT_FIELDS or ()) == ('hgt',)
HOURS_SPAN = None   # (first_valid, last_valid); set by main() for multi-hour runs


def _thredds_resolve_run(command=None, need_fhr=0):
    global RUN_DT, _PIN_CAT, HRRR_NOMADS_RUN
    # HRRR products served entirely off NOMADS take NCEP's newest cycle
    # rather than UCAR's, which is a cycle older (see _hrrr_nomads_latest).
    # A miss here is not fatal: fall through to the relay and draw the run
    # THREDDS does have.
    if _hrrr_nomads_only(command):
        run = _hrrr_nomads_latest(need_fhr)
        if run is not None:
            newest_relayed = None
            try:
                newest_relayed = (_thredds_run_refs() or [(None, '')])[0][0]
            except Exception:
                pass
            if newest_relayed is None or run > newest_relayed:
                RUN_DT, _PIN_CAT, HRRR_NOMADS_RUN = run, None, True
                ahead = ('' if newest_relayed is None else
                         f" — UCAR's feed is still on "
                         f"{newest_relayed:%HZ}")
                logging.info(f"HRRR cycle {run:%Y-%m-%d %HZ} off NOMADS"
                             f"{ahead}. This product reads NCEP's wrfsfc "
                             f"files, so it doesn't wait for the relay.")
                return
    try:
        def go():
            # WHICH RUN IS NEWEST is believed for two and a half minutes
            # (fb_ncss_cache's memo, shared with the analysis engines). A fan
            # is built a block at a time, a block every twenty seconds or so,
            # and each block is a new process that opened UCAR's catalog to
            # learn what the block before it had just learned: 1.5 s of a
            # 9 s first frame (2026-09-20). A cycle that posts meanwhile is
            # noticed that much later, which the rota's own check absorbs.
            url = _md()['cat']
            try:
                import fb_ncss_cache as _nc
                hit = _nc.memo_get('fcst-latest:' + url, 150.0)
                if hit:
                    return str(hit)
            except Exception:
                _nc = None
            cat = TDSCatalog(url)
            name = getattr(cat.datasets[0], 'name', '') or ''
            if name and _nc is not None:
                try:
                    _nc.memo_put('fcst-latest:' + url, name)
                except Exception:
                    pass
            return name
        name = _retry(go, f"{_md()['label']} catalog")
        m = _DSNAME_RE.search(name)
        if m:
            RUN_DT = datetime.strptime(m.group(1) + m.group(2),
                                       '%Y%m%d%H%M').replace(tzinfo=timezone.utc)
            # Pin the process to THIS cycle's own per-run catalog. 'latest.xml'
            # is re-opened by every fetch, so without the pin a new cycle
            # posting mid-run silently flips later fetches (and later LEVELS
            # of the same chart) onto the newer run while titles/filenames
            # still claim this one.
            try:
                _PIN_CAT = _md()['cat'].replace('latest.xml',
                                                name + '/catalog.xml')
            except Exception:
                _PIN_CAT = None
            return
    except Exception as e:
        logging.warning(f"Could not read {_md()['label']} cycle from catalog: {e}")
    guess = datetime.now(timezone.utc) - timedelta(hours=3)
    RUN_DT = guess.replace(hour=(guess.hour // 6) * 6, minute=0,
                           second=0, microsecond=0)
    logging.warning(f"Assuming {_md()['label']} cycle {RUN_DT:%Y-%m-%d %HZ}.")


def _ncss_times(data):
    """Decode the time coordinate of an NCSS reply into UTC datetimes."""
    import netCDF4
    for name in data.variables:
        if name.startswith('time') and hasattr(data.variables[name], 'units'):
            tv = data.variables[name]
            out = []
            for t in np.ravel(netCDF4.num2date(tv[:], tv.units)):
                out.append(datetime(t.year, t.month, t.day, t.hour, t.minute,
                                    tzinfo=timezone.utc))
            return out
    return []


def _ncss_iso_key(varnames, level, time_sel):
    """Disk key for one isobaric NCSS reply. Identical to the 2026-09-19
    key: a GFS window already on disk must still be found."""
    if time_sel is None:
        return None
    md = _md()
    st = int(md.get('stride', 1))
    return _fc_cache().key(
        _model_tag(), RUN_DT, 'ncssiso',
        {'cat': _active_catalog(), 'vars': sorted(varnames),
         'level': level, 'stride': st, 'box': BOX,
         'span': ([HOURS_SPAN[0], HOURS_SPAN[1]]
                  if time_sel == 'range' else None),
         'valid': None if time_sel == 'range' else time_sel},
        ext='nc')


def _ncss_parallel():
    """How many NCSS windows to download at once. UCAR will serve three
    (measured 2026-09-19: 18.5 s -> 11.6 s). netCDF parse is not thread-safe,
    so only the socket lives on the worker. FB_NCSS_PARALLEL=1 is serial."""
    try:
        n = int(os.environ.get("FB_NCSS_PARALLEL", "3"))
    except ValueError:
        n = 3
    return max(1, min(n, 3))


# Bytes a prefetch worker already pulled, keyed so _ncss_fetch can parse them
# on the main thread. Popped on use so a later miss cannot serve a stale pull.
_NCSS_RAW = {}


def _ncss_raw_key(varnames, level, time_sel):
    span = (HOURS_SPAN if time_sel == 'range' else time_sel)
    return (tuple(varnames), level, span)


def _ncss_get_raw(varnames, level, time_sel, pace=True):
    """One NCSS isobaric request -> (raw bytes, names actually asked)."""
    md = _md()
    st = int(md.get('stride', 1))

    def go():
        ds = TDSCatalog(_active_catalog()).datasets[0].subset()
        avail = set(ds.variables)
        use = [v for v in varnames if v in avail]
        if _ISO_RH in use:
            # Q and DPT are read for one thing, rebuilding RH on a feed that
            # has none (fetch_thredds_upper). A feed that carries RH was
            # being asked to cut two more fields per level for nobody.
            use = [v for v in use if v not in (_ISO_Q, _ISO_DPT)]
        if not use:
            return None, []
        query = ds.query()
        query.lonlat_box(**BOX)
        query.accept('netcdf4')
        query.add_lonlat(True)
        query.variables(*use)
        query.vertical_level([level])
        if st > 1:
            query.add_query_parameter(horizStride=st)
        if time_sel == 'range':
            query.time_range(HOURS_SPAN[0], HOURS_SPAN[1])
        elif time_sel is not None:
            query.time(time_sel)
        return ds.get_data_raw(query), use     # raw bytes, so they can be kept

    return _retry(go, f"{md['label']} NCSS", pace=pace)


def _ncss_prefetch(groups, level, time_sel, ahead=()):
    """Pull pending isobaric groups side by side. Parse stays in _ncss_fetch
    on this thread (netCDF4 is not safe across threads).

    ``ahead`` is the OTHER levels this product is about to want (see
    _levels_ahead): their groups join the same pool, behind this level's, so
    a thickness frame waits out one window instead of two in a row. Nothing
    is left running when this returns -- the engine forks (frame workers, the
    next-piece child) and a download thread alive across a fork is a child
    holding a lock no thread of its own will ever release."""
    todo, seen = [], set()
    for lv in [level] + [v for v in ahead if v != level]:
        for g in (groups if lv == level else _iso_request_groups(lv)[0]):
            if not g:
                continue
            k = _ncss_raw_key(g, lv, time_sel)
            if k in _NCSS_RAW or k in seen:
                continue
            raw = _fc_cache().lookup(_ncss_iso_key(g, lv, time_sel),
                                     min_bytes=1024)
            if raw is not None:
                continue
            seen.add(k)
            todo.append((lv, g))
    if not todo:
        return
    n = _ncss_parallel()
    md = _md()
    if n > 1 and len(todo) > 1:
        lvs = sorted({lv for lv, _g in todo})
        where = " + ".join(f"{int(v / 100)}" for v in lvs) + " hPa"
        logging.info(f"    {md['label']}: downloading {len(todo)} "
                     f"{where} windows side by side.")

    def one(job):
        lv, g = job
        try:
            return job, _ncss_get_raw(g, lv, time_sel, pace=False), None
        except Exception as e:                                 # noqa: BLE001
            return job, None, e

    if n <= 1 or len(todo) == 1:
        got = [one(j) for j in todo]
    else:
        with concurrent.futures.ThreadPoolExecutor(
                max_workers=min(n, len(todo))) as ex:
            got = list(ex.map(one, todo))
    for (lv, g), pair, err in got:
        if pair is not None and pair[0]:
            _NCSS_RAW[_ncss_raw_key(g, lv, time_sel)] = pair
        elif err is not None and 'different vertical levels' not in str(err):
            # Leave it for _ncss_fetch to retry with pacing; a structural
            # 400 is what the caller splits on.
            pass


# ------------------------- the levels a product reads ----------------
# A MULTI-LEVEL PRODUCT ASKED FOR ITS LEVELS ONE AFTER THE OTHER. Thickness
# reads 500, then 1000, then 850; the lapse rates 700 and 500; and UCAR takes
# 4-18 s to cut one window. So frame 0 of a cold piece waited out the first
# window, rendered nothing, waited out the second, rendered nothing -- while
# _ncss_prefetch was already pulling one level's variable GROUPS side by side.
# Measured 2026-09-20: a cold GFS thickness piece showed its first frame at
# 25.0 s and, with the three windows asked for together, at 17.3 s.
#
# WHICH LEVELS a product reads is not tabulated here. That is a property of
# weather_maps' pipelines, a module away, and a table would go stale the first
# time one of them grew a layer. It is LEARNED: the levels a run loads are
# written to a small memo (fb_ncss_cache's, the same one that remembers which
# cycle is newest) under this model and this product, and the next run of that
# product asks for all of them at the first level it wants.
#
# THE MEMO IS REPLACED, NOT ADDED TO. A union would remember a level the
# pipeline stopped reading for as long as the cache lives; the last run's own
# set self-corrects in one run. A killed lane records what it got to, which
# under-guesses the next run -- never over-guesses it.
_LEVELS_TTL_S = 14 * 86400      # the level set is code, not weather
_LEVELS_AHEAD_MAX = 3           # windows a guess may put in flight
_LEVELS_MEMO = None             # what the last run read: read once per process
_LEVELS_SEEN = []               # ...and what THIS one has
_LEVELS_ASKED = False           # the hint is spent on the first level


def _levels_memo_name():
    """The memo this product's levels are remembered under, or None when
    nothing says which product is being drawn (an import, a bare test)."""
    return f"fcst-levels:{_model_tag()}:{COMMAND}" if COMMAND else None


def _levels_known():
    """The levels the last run of this product read, or []."""
    global _LEVELS_MEMO
    if _LEVELS_MEMO is None:
        _LEVELS_MEMO = []
        name = _levels_memo_name()
        if name:
            try:
                import fb_ncss_cache as _nc
                got = _nc.memo_get(name, _LEVELS_TTL_S)
                if isinstance(got, list):
                    _LEVELS_MEMO = sorted({int(v) for v in got})
            except Exception:                                 # noqa: BLE001
                pass
    return list(_LEVELS_MEMO)


def _levels_seed(levels):
    """Say what this process is going to read, for a process that already
    knows (the next-piece child replays frame 0's levels). Beats the memo."""
    global _LEVELS_MEMO, _LEVELS_ASKED
    _LEVELS_MEMO = sorted({int(v) for v in levels})
    _LEVELS_ASKED = False


def _levels_learn(level):
    """Remember that this product reads ``level``. Written only when the run
    has read something the memo does not already say, so the common case --
    every chart of a single-level product -- writes nothing.

    THE PROCESS'S OWN COPY MOVES WITH THE MEMO. It did not, and the memo of
    a two-level product ended up holding ONE level (live, 2026-09-20): the
    first level wrote [1000], the second compared its [500, 1000] against the
    copy read at startup -- which still said [500, 1000] -- and called it
    already written. Every run then guessed one level short, and the run
    after it repaired the memo, forever."""
    level = int(level)
    if level in _LEVELS_SEEN:
        return
    _LEVELS_SEEN.append(level)
    name = _levels_memo_name()
    if not name:
        return
    global _LEVELS_MEMO
    mine = sorted(_LEVELS_SEEN)
    if mine == _levels_known():
        return
    try:
        import fb_ncss_cache as _nc
        _nc.memo_put(name, mine)
        _LEVELS_MEMO = mine
    except Exception:                                         # noqa: BLE001
        pass


def _levels_ahead(level):
    """The other levels to pull alongside the one being asked for now.

    Once per process: after the first level, whatever is left was either
    fetched with it or is already in hand. A level this process has already
    loaded, or one the memo does not know, is not asked for."""
    global _LEVELS_ASKED
    if _LEVELS_ASKED or os.environ.get('FB_LEVEL_PREFETCH') == '0':
        return []
    _LEVELS_ASKED = True
    out = [lv for lv in _levels_known()
           if lv != level and (MODEL, lv) not in _TR_CACHE]
    return out[:_LEVELS_AHEAD_MAX]


def _iso_request_groups(level):
    """NCSS variable groups for one isobaric level.

    NAM keeps Relative_humidity_isobaric on a different vertical-level set
    than height/wind/temp. A mixed request is a guaranteed 'different
    vertical levels' 400, and waiting for it was the cold NAM window
    (~80 s, 2026-09-20): the doomed combined ask, then one request per
    variable. Split humidity off up front. HRRR's HGT sits on its own
    set too (hgt_plevels); that split was already here.

    GFS still goes as one group — an extra round trip for nothing."""
    md = _md()
    _Z = 'Geopotential_height_isobaric'
    rh_group = [_ISO_RH, _ISO_Q, _ISO_DPT]
    hgt_lv = md.get('hgt_plevels')
    hgt_here = (not hgt_lv) or (level in hgt_lv)
    split_rh = bool(md.get('rh_own_levels'))
    if _ua_heights_only():
        # the thickness lines read nothing else (wm.UA_WANT_FIELDS); a
        # level not posting its own heights still brackets them below
        return ([[_Z]] if hgt_here else []), hgt_here, hgt_lv
    groups = []
    if hgt_lv:
        if hgt_here:
            groups.append([_Z])
        rest = [v for v in _ISO_CORE if v != _Z]
        if not split_rh:
            rest = rest + rh_group
        if rest:
            groups.append(rest)
        if split_rh:
            groups.append(list(rh_group))
    elif split_rh:
        groups.append(list(_ISO_CORE))
        groups.append(list(rh_group))
    else:
        groups.append(list(_ISO_CORE) + rh_group)
    return groups, hgt_here, hgt_lv


def _ncss_fetch(varnames, level, time_sel):
    """One NCSS request for ``varnames`` at ``level``. time_sel is 'range'
    (HOURS_SPAN window), a datetime, or None (dataset default). Returns
    (netCDF data, [vars actually requested]) — vars missing from the dataset
    are dropped up front so one absent field can't 400 the whole request
    (the HRRR isobaric-RH case).

    KEPT ON DISK (fb_fcst_cache), like the surface series always were. These
    windows were the one reply this suite threw away: UCAR takes 7-30 s to
    cut one (measured 2026-09-19, GFS 12-hour windows), a thickness frame
    needs three, and every product asks for the same variable group -- so the
    500 mb window the thickness fan paid for was paid for again by the
    vorticity fan a minute later, and frame 0 of every piece of every fan sat
    half a minute on the server with five cores idle behind it. A reply is
    only kept (and only believed) when it COVERS what was asked: a cycle
    mid-post answers a window short, and the nearest hour instead of the
    asked-for one."""
    md = _md()
    ck = _ncss_iso_key(varnames, level, time_sel)
    pulled = _NCSS_RAW.pop(_ncss_raw_key(varnames, level, time_sel), None)
    cached = None if pulled else _fc_cache().lookup(ck, min_bytes=1024)
    raw = pulled[0] if pulled else cached
    if raw is not None:
        try:
            data = _ncss_open(raw)
            if _ncss_covers(data, time_sel):
                used = (pulled[1] if pulled
                        else [v for v in varnames if v in data.variables])
                if pulled:
                    _fc_cache().store(ck, raw, min_bytes=1024)
                else:
                    logging.info(f"    Reusing the cached {md['label']} "
                                 f"{int(level / 100)} hPa reply "
                                 f"({len(raw) / 1e6:.1f} MB).")
                return data, used
            if not pulled:
                # (a reply the prefetch pulled a moment ago is not "cached",
                # and is not downloaded again: see below)
                logging.info(f"    Cached {md['label']} {int(level / 100)} hPa "
                             f"reply was written before the run finished "
                             f"posting; downloading it again.")
        except Exception as e:
            logging.debug(f"fcst_cache: cached isobaric reply unreadable ({e}).")

    if pulled:
        # Prefetch just pulled these bytes; asking again cannot grow the window.
        raw, use = pulled
        if raw is None:
            return None, []
        data = _ncss_open(raw)
        if _ncss_covers(data, time_sel):
            _fc_cache().store(ck, raw, min_bytes=1024)
        return data, use
    raw, use = _ncss_get_raw(varnames, level, time_sel)
    if raw is None:
        return None, []
    data = _ncss_open(raw)
    if _ncss_covers(data, time_sel):
        _fc_cache().store(ck, raw, min_bytes=1024)
    return data, use


_DS_VARS = {}             # catalog URL -> the dataset's variable names


def _ds_variables(fresh=False):
    """The active dataset's variable names: memory, then disk, then UCAR
    (``fresh`` goes straight to UCAR and keeps what it learns). See
    _thredds_series for why the list is worth keeping."""
    cat = _active_catalog()
    if not fresh and cat in _DS_VARS:
        return _DS_VARS[cat]
    ck = _fc_cache().key(_model_tag(), RUN_DT, 'dsvars', {'cat': cat}, ext='json')
    names = None
    if not fresh:
        raw = _fc_cache().lookup(ck, min_bytes=2)
        if raw:
            try:
                names = set(json.loads(raw.decode('utf-8')))
            except Exception:                                 # noqa: BLE001
                names = None
    if not names:
        ds = _retry(lambda: TDSCatalog(cat).datasets[0].subset(),
                    f"{_md()['label']} catalog")
        names = set(ds.variables)
        if names:
            _fc_cache().store(ck, json.dumps(sorted(names)).encode('utf-8'),
                              min_bytes=2)
    _DS_VARS[cat] = names
    return names


def _ncss_open(raw):
    """netCDF4 Dataset over an NCSS reply's bytes, left open for the caller
    to read. On a build that cannot open HDF5 from memory the temp file is
    unlinked at once (the open handle keeps it readable)."""
    data, tmp = _open_nc_bytes(raw)
    if tmp:
        try:
            os.unlink(tmp)
        except OSError:
            pass
    return data


def _ncss_coords(data, ref_shape):
    """One NCSS reply's grid as (lon2d, lat2d) on ``ref_shape``, or
    (None, None) when the reply carries no coordinate variables."""
    for cand in ('lat', 'latitude'):
        if cand in data.variables:
            lat = _unmask(data.variables[cand][:])
            lon = _unmask(data.variables['lon' if cand == 'lat'
                                         else 'longitude'][:])
            return _meshgrid_coords(lon, lat, ref_shape)
    return None, None


def _ncss_covers(data, time_sel):
    """Does this isobaric reply hold what was asked of it? A window has to
    reach its far end, an hour has to BE that hour (NCSS hands back the
    nearest one it has, which for a cycle still posting is an earlier one)."""
    if time_sel is None:
        return False
    times = _ncss_times(data)
    if not times:
        return False
    if time_sel == 'range':
        return times[-1] >= HOURS_SPAN[1] - timedelta(seconds=5400)
    return min(abs((t - time_sel).total_seconds()) for t in times) <= 5400


def _thredds_load(level):
    """Load (and, for multi-hour runs, CACHE) every isobaric field this
    product suite needs at ``level``. Two THREDDS quirks are absorbed here:

    * NAM keeps Relative_humidity_isobaric on a different vertical-level set
      than height/wind/temp, and NCSS rejects mixed-set requests with
      'different vertical levels'. On that 400 the request is re-issued
      per-variable (a handful of extra hits, once per level per run).
    * HRRR has no isobaric RH at all; _ncss_fetch drops absent variables and
      fetch_thredds_upper later derives RH from specific humidity instead."""
    md = _md()
    key = (MODEL, level)
    only_hgt = _ua_heights_only()
    rangemode = bool(HOURS_SPAN) and md.get('range_cache', True)
    if rangemode and key in _TR_CACHE:
        return _TR_CACHE[key]          # a full window answers either ask
    if rangemode and only_hgt and key in _TR_CACHE_HGT:
        return _TR_CACHE_HGT[key]
    time_sel = 'range' if rangemode else (VALID_DT if VALID_DT is not None else None)

    fields, times, lat2d, lon2d = {}, None, None, None
    _Z = 'Geopotential_height_isobaric'
    groups, hgt_here, hgt_lv = _iso_request_groups(level)
    if md.get('rh_own_levels'):
        logging.info(f"    {md['label']}: humidity sits on its own "
                     f"vertical-level set; downloading it separately.")
    _ncss_prefetch(groups, level, time_sel, ahead=_levels_ahead(level))
    queue = list(groups)
    while queue:
        group = queue.pop(0)
        try:
            data, used = _ncss_fetch(group, level, time_sel)
        except Exception as e:
            msg = str(e)
            if 'different vertical levels' in msg and len(group) > 1:
                logging.info(f"    {md['label']}: variables sit on different "
                             f"vertical-level sets; re-requesting per variable.")
                queue = [[v] for v in group] + queue
                continue
            raise
        if data is None:
            continue
        t_g = _ncss_times(data)
        if times is None and t_g:
            times = t_g
        nt = max(len(times or t_g or [0]), 1)
        for name in used:
            try:
                v = _unmask(data.variables[name][:]).astype('float32')
            except Exception:
                continue
            v = v.reshape((-1,) + v.shape[-2:])       # (t*lev, y, x); lev == 1
            if times and t_g and v.shape[0] == len(t_g) and t_g != times:
                # This group came back on its own time cadence (NAM's RH can be
                # 3-hourly where the core vars are hourly): align it onto the
                # master axis by nearest valid time.
                idx = [int(np.argmin([abs((a - b).total_seconds()) for a in t_g]))
                       for b in times]
                v = v[idx]
            elif v.shape[0] != nt:
                v = np.repeat(v[:1], nt, axis=0)
            fields[name] = v
        if lat2d is None and fields:
            lon2d, lat2d = _ncss_coords(
                data, next(iter(fields.values())).shape[-2:])

    if not hgt_here and (fields or only_hgt):
        # Height for a level HGT's own set doesn't carry (HRRR 925): log-p
        # interpolate between the bracketing levels it DOES carry. Geopotential
        # is near-linear in ln(p) over one mandatory-level gap, so the error is
        # a few metres — versus plotting 850 heights under a 925 title.
        # Heights alone (the thickness lines) asked for nothing else at this
        # level, so the bracket replies are the whole answer: the time axis
        # and the grid come off them too.
        lo_p = min((p for p in hgt_lv if p > level), default=None)   # below
        hi_p = max((p for p in hgt_lv if p < level), default=None)   # above

        def _z_at(pb):
            nonlocal times, lat2d, lon2d
            try:
                dat, _ = _ncss_fetch([_Z], pb, time_sel)
                if dat is None or _Z not in dat.variables:
                    return None
                v = _unmask(dat.variables[_Z][:]).astype('float32')
                v = v.reshape((-1,) + v.shape[-2:])
                if times is None:
                    times = _ncss_times(dat) or None
                nt = max(len(times or [0]), 1)
                idx = np.clip(np.arange(nt), 0, v.shape[0] - 1)
                v = v[idx]
                if lat2d is None:
                    lon2d, lat2d = _ncss_coords(dat, v.shape[-2:])
                return v
            except Exception as e:
                logging.warning(f"    Bracket height fetch at "
                                f"{int(pb / 100)} hPa failed: {e}")
                return None

        z_lo = _z_at(lo_p) if lo_p else None
        z_hi = _z_at(hi_p) if hi_p else None
        if z_lo is not None and z_hi is not None:
            w = np.log(lo_p / float(level)) / np.log(lo_p / float(hi_p))
            fields[_Z] = ((1.0 - w) * z_lo + w * z_hi).astype('float32')
            logging.info(f"    {md['label']}: {int(level / 100)} hPa heights "
                         f"log-p interpolated from {int(lo_p / 100)}/"
                         f"{int(hi_p / 100)} hPa (feed carries no "
                         f"{int(level / 100)} hPa HGT).")
        else:
            logging.warning(f"    {md['label']}: no {int(level / 100)} hPa "
                            f"heights on this feed and bracket interpolation "
                            f"failed; skipping (heights are part of every "
                            f"upper-air product).")

    if not fields or lat2d is None:
        return None
    _levels_learn(level)
    entry = {'times': times or [], 'fields': fields,
             'lat2d': lat2d, 'lon2d': lon2d}
    if rangemode:
        (_TR_CACHE_HGT if only_hgt else _TR_CACHE)[key] = entry
        span = f"{entry['times'][0]:%d %HZ}..{entry['times'][-1]:%d %HZ}"                if entry['times'] else "?"
        logging.info(f"    Cached {md['label']} {int(level/100)} hPa window "
                     f"({len(entry['times'])} times, {span}); further frames "
                     f"slice locally with no new requests.")
    return entry


def fetch_thredds_upper(level):
    """Model-aware forecast fetch returning wm.fetch_upper_air_model's dict,
    sliced from the (possibly cached) time window at the current VALID_DT."""
    md = _md()
    logging.info(f"Fetching {md['label']} isobaric data for {level} Pa (F{FHR:03d})...")
    try:
        entry = _thredds_load(level)
    except Exception as e:
        msg = str(e)
        if 'does not intersect' in msg:
            logging.error(f"{md['label']}: F{FHR:03d} is beyond this cycle's "
                          f"posted range{_beyond_run_hint(msg)}; skipping.")
        else:
            logging.error(f"{md['label']} fetch failed at {level} Pa: {msg}")
        return None
    if entry is None or 'Geopotential_height_isobaric' not in entry['fields']:
        logging.error(f"{md['label']} fetch returned no usable fields.")
        return None

    times = entry['times']
    i = 0
    if VALID_DT is not None and times:
        diffs = [abs((t - VALID_DT).total_seconds()) for t in times]
        i = int(np.argmin(diffs))
        if diffs[i] > 5400:
            logging.warning(f"    F{FHR:03d} (valid {VALID_DT:%d %b %HZ}) is not in "
                            f"this run (last posted valid {times[-1]:%d %b %HZ}); "
                            f"skipping frame.")
            return None
        logging.info(f"    Using valid {times[i]:%Y-%m-%d %HZ}.")

    F = entry['fields']

    def sl(name):
        a = F.get(name)
        return None if a is None else np.asarray(a[min(i, a.shape[0] - 1)],
                                                 dtype='float64')

    hgt = sl('Geopotential_height_isobaric')
    temp = sl('Temperature_isobaric')
    rh = sl(_ISO_RH)
    if _ua_heights_only():
        # heights alone were asked for: stand in zeros for the rest, as the
        # 3 km fetcher does (the gridder masks on temperature and the
        # feather mixes every field), and say nothing about humidity
        z = np.zeros_like(hgt)
        u, v = sl('u-component_of_wind_isobaric'), sl('v-component_of_wind_isobaric')
        return {'lat': entry['lat2d'], 'lon': entry['lon2d'], 'hgt': hgt,
                'u': z if u is None else u, 'v': z if v is None else v,
                'temp': z if temp is None else temp,
                'rh': z if rh is None else rh}
    if rh is None and temp is not None:
        dpt = sl(_ISO_DPT)
        if dpt is not None:
            rh = _rh_from_dewpoint(temp, dpt)
            logging.info("    RH reconstructed exactly from T + dewpoint (this "
                         "feed carries isobaric DPT instead of RH).")
    if rh is None and temp is not None:
        q = sl(_ISO_Q)
        if q is not None:
            rh = _rh_from_q(q, temp, level / 100.0)
            logging.info("    RH derived from specific humidity.")
    if rh is None:
        rh = np.full_like(hgt, 50.0)
        logging.warning("    No RH, DPT, or Q at this level; using a flat 50% "
                        "placeholder (humidity products won't be meaningful).")
    logging.info(f"\u2705 {md['label']} {int(level/100)} hPa ready ({hgt.shape}).")
    out = {'lat': entry['lat2d'], 'lon': entry['lon2d'], 'hgt': hgt,
           'u': sl('u-component_of_wind_isobaric'),
           'v': sl('v-component_of_wind_isobaric'),
           'temp': temp, 'rh': rh}
    if wm.UA_WANT_OMEGA:
        # The vertical-velocity side channel (wm.UA_WANT_OMEGA): its own
        # series and possibly its own mesh, so it names its own lat/lon.
        om = _thredds_at_valid([wm.OMEGA_VAR], vlevel=float(level))
        if om is not None:
            out.update(omega=om[0], omega_lat=om[1], omega_lon=om[2])
    return out


# ---------------------- NOMADS grib filter (nam3k) -------------------
# NOMADS retired its OPeNDAP/GDS service (Service Change Notice 25-81); the
# grib-filter CGI is the consolidated subsetting service that remains, and the
# NAM 3 km CONUS nest is served through filter_nam_conusnest.pl with
# server-side variable/level/box subsetting.
NOMADS_CGI = 'https://nomads.ncep.noaa.gov/cgi-bin/'


# The hour the active NOMADS cycle has posted THROUGH when it was taken
# part-posted (see _nomads_resolve_run); None when the whole ask is on the
# wire. main() drops the hours past it and announces them as ANIM_PENDING.
POSTED_TO = None


def _rota_lane():
    """Is this process a fan rota lane? The rota sets FB_FRAMES_LIVE, and it
    is the one caller that can file part of a piece and ask for the rest."""
    return bool(os.environ.get("FB_FRAMES_LIVE"))


def _nomads_hour_posted(run, fhr):
    """Is this cycle's file for hour ``fhr`` on NOMADS? HEADs the .idx."""
    md = _md()
    args = _nomads_path_args(run, fhr)
    url = (md['pub'].format(**args)
           + md['file_tpl'].format(**args) + '.idx')
    return _nomads_posted(url, run)


def _nomads_posted(url, run, tries=2):
    """Is this index on NOMADS? A yes is kept on disk: a posted file does
    not unpost within the cache's window, and every worker, lane and
    prefetch child of a fan used to HEAD it again for every hour."""
    ck = _fc_cache().key('nomads', run, 'posted', {'url': url}, ext='ok')
    if ck and _fc_cache().lookup(ck, min_bytes=1):
        return True
    try:
        def go():
            return requests.head(url, timeout=20,
                                 allow_redirects=True).status_code
        # unpaced by this process: the machine-wide gate meters the host
        ok = _retry(go, 'NOMADS probe', tries=tries, pace=False) == 200
    except Exception:                                         # noqa: BLE001
        return False
    if ok and ck:
        _fc_cache().store(ck, b'1', min_bytes=1)
    return ok


def _nomads_posted_to(run, lo, hi, step):
    """The last hour of ``run`` on the wire, knowing ``lo`` is posted and
    ``hi`` is not: a binary search of .idx HEADs on the model's ladder, so a
    24-hour piece costs five probes, not twenty-four."""
    lo, hi = int(lo), int(hi)
    while hi - lo > step:
        mid = lo + ((hi - lo) // 2) // step * step
        if mid <= lo:
            break
        if _nomads_hour_posted(run, mid):
            lo = mid
        else:
            hi = mid
    return lo


def _nomads_resolve_run(need_fhr=0, first_fhr=None):
    """Newest cycle whose file FOR THE HOUR BEING ASKED is posted (probe the
    tiny .idx). The first hour used to stand for the whole run, which is true
    of a model that lands all at once and false of one that posts for two
    hours: the GEFS mean's F000 is up long before its F108, and "latest"
    picked a cycle that could not answer the chart. Only models read down the
    .idx road are asked about the far hour; the filter models keep the probe
    they have always had.

    IN A ROTA LANE, PART OF A CYCLE IS WORTH HAVING. The rota builds a fan a
    piece at a time, each piece resolving 'Latest' for itself, and refuses a
    piece drawn off an older cycle than the hours already filed. So while the
    12Z RRFS was posting (F033 up at 1431Z) its F013-F036 piece resolved to
    the 06Z, was refused, and waited ten minutes -- twice -- with twenty-one
    of its hours on the wire the whole time (Evan, 2026-10-01: "its stuck
    loading"). A lane that asks for a window whose FIRST hour the newest
    cycle has posted takes that cycle, finds how far it reaches
    (_nomads_posted_to -> POSTED_TO), and main() files what is there and
    announces the rest as pending. Every other caller keeps the old answer:
    a hand-run loop wants the cycle that has its last hour."""
    global RUN_DT, POSTED_TO
    md = _md()
    POSTED_TO = None
    probe = md.get('first_fhr', 0)
    partial = _rota_lane() and first_fhr is not None and need_fhr
    step = max(1, _feed_step(int(need_fhr))) if need_fhr else 1
    if (md.get('idx') or partial) and need_fhr:
        probe = max(probe, min(int(need_fhr) // step * step, md['max_fhr']))
    now = datetime.now(timezone.utc)
    for back in range(0, 2):
        day = now - timedelta(days=back)
        for hh in sorted(md['cycles'], reverse=True):
            run = day.replace(hour=hh, minute=0, second=0, microsecond=0)
            if run > now - timedelta(hours=2):
                continue
            if _nomads_hour_posted(run, probe):
                RUN_DT = run
                logging.info(f"{md['label']} cycle: {run:%Y-%m-%d %HZ} (NOMADS)")
                return
            first = max(int(md.get('first_fhr', 0) or 0), int(first_fhr or 0))
            if partial and first < probe and _nomads_hour_posted(run, first):
                RUN_DT = run
                POSTED_TO = _nomads_posted_to(run, first, probe, step)
                logging.info(f"{md['label']} cycle: {run:%Y-%m-%d %HZ} "
                             f"(NOMADS), posted through F{POSTED_TO:03d} so "
                             f"far -- the hours past it are left for the "
                             f"next ask rather than drawn off an older run.")
                return
    raise RuntimeError(f"No recent {md['label']} cycle reachable on NOMADS.")


_FC_CACHE_MOD = None


def _fc_cache():
    """Lazy handle on the on-disk forecast cache (fb_fcst_cache). When the
    module can't be imported, a stub with the same entry points stands in and
    every lookup is a miss — so no fetcher has to branch on whether caching
    exists."""
    global _FC_CACHE_MOD
    if _FC_CACHE_MOD is None:
        try:
            import fb_fcst_cache as _m
        except Exception:
            class _m:
                @staticmethod
                def key(*a, **k):
                    return None

                @staticmethod
                def lookup(*a, **k):
                    return None

                @staticmethod
                def store(*a, **k):
                    return False
        _FC_CACHE_MOD = _m
    return _FC_CACHE_MOD


def _open_nc_bytes(raw):
    """netCDF4 Dataset over an in-memory NCSS reply. Falls back to a temp file
    on builds whose libnetcdf can't open HDF5 from memory."""
    import netCDF4
    try:
        return netCDF4.Dataset('inmemory.nc', memory=raw), None
    except Exception:
        tf = tempfile.NamedTemporaryFile(suffix='.nc', delete=False)
        tf.write(raw)
        tf.close()
        return netCDF4.Dataset(tf.name), tf.name


def _cached_series_ok(times):
    """Is a CACHED series still good for what we are about to ask of it?

    A cycle that was mid-post when the entry was written answers a time-range
    query with fewer records than it will an hour later. Accepting that
    forever would pin an animation to whatever happened to exist the first
    time it ran, which is worse than not caching at all — so a short series
    is ignored, refetched live, and written back over the top."""
    if not times:
        return False
    need = HOURS_SPAN[1] if HOURS_SPAN else VALID_DT
    if need is None:
        return True
    return times[-1] >= need - timedelta(seconds=5400)


# ---------------------- the .idx road (RRFS) --------------------------
# A filter request is a set of 'lev_*' and 'var_*' switches. The same request
# against a model with no filter CGI is answered from the file's .idx sidecar:
# one line a message (number:offset:date:VAR:level:time:), so the switches
# become a match on VAR and level, and the matches become byte ranges.
# The whole column goes by two names in NCEP's indexes -- and in ONE file:
# the GFS's pgrb2.0p25 posts PWAT at 'entire atmosphere (considered as a
# single layer)' and TCDC at plain 'entire atmosphere' (checked 2026-09-28) --
# so a request for either spelling matches both.
_IDX_WHOLE_COLUMN = ('entire atmosphere (considered as a single layer)',
                     'entire atmosphere')
_IDX_LEVEL_ALIASES = {
    'entire atmosphere': _IDX_WHOLE_COLUMN,
    'entire atmosphere (considered as a single layer)': _IDX_WHOLE_COLUMN,
    'entire atmosphere \\(considered as a single layer\\)': _IDX_WHOLE_COLUMN,
}
# MSLP goes by three names across NCEP's models; a request for one is a
# request for whichever this model posts (the RRFS posts MSLET).
_IDX_VAR_ALIASES = {'PRMSL': ('PRMSL', 'MSLMA', 'MSLET'),
                    'MSLMA': ('MSLMA', 'PRMSL', 'MSLET')}
_IDX_GAP = 3_000_000       # wanted messages this close ride one request
_IDX_MEMBER = 1            # which ensemble member the road reads ({mem})
_IDX_TEXT = {}             # url -> parsed index, for the process


def _nomads_path_args(run_dt, fhr, mem=None):
    """Every name a NOMADS path template may ask for, for one (cycle, hour).

    Nearly every model here names its files by the CYCLE and the forecast
    HOUR, which is what {ymd}, {hh} and {fhr} are. The CFS names its by the
    cycle and the VALID TIME instead, with the member in the directory rather
    than the file --

        cfs.{ymd}/{hh}/6hrly_grib_{mem}/pgbf{valid}.{mem}.{init}.grb2

    -- so {init}, {valid} and {mem} are here too. str.format ignores the names
    a template does not mention, so every other model's entry means exactly
    what it meant before this existed."""
    if run_dt is None:
        run_dt = RUN_DT
    valid = run_dt + timedelta(hours=int(fhr))
    return dict(ymd=run_dt.strftime('%Y%m%d'), hh=run_dt.hour, fhr=int(fhr),
                mem=_IDX_MEMBER if mem is None else int(mem),
                init=run_dt.strftime('%Y%m%d%H'),
                valid=valid.strftime('%Y%m%d%H'))


def _idx_entries(url):
    """[(var, level, offset, length|None, time, extra)] for one GRIB file's
    index. `extra` is whatever follows the time column: empty for a plain
    field, 'ens std dev' / '10% level' / 'prob >0.254:...' for the NBM's
    statistical siblings of it."""
    if url in _IDX_TEXT:
        return _IDX_TEXT[url]
    # Kept on disk as well as in this process: NCEP writes the index after
    # the file, so a posted index never changes, and every frame worker,
    # prefetch child and lane of the same hour used to spend a NOMADS slot
    # reading it again.
    ck = _fc_cache().key('nomads', RUN_DT, 'idx', {'url': url}, ext='txt')
    text = None
    if ck:
        raw = _fc_cache().lookup(ck, min_bytes=16)
        if raw:
            text = raw.decode('ascii', 'replace')
    if text is None:
        def go():
            r = requests.get(url + '.idx', timeout=60)
            r.raise_for_status()
            return r.text
        text = _retry(go, 'NOMADS index')
        if ck and text:
            _fc_cache().store(ck, text.encode('ascii', 'replace'), min_bytes=16)

    rows = []
    for ln in text.splitlines():
        part = ln.split(':')
        if len(part) >= 6 and part[1].isdigit():
            rows.append([part[3], part[4], int(part[1]), None, part[5],
                         ':'.join(part[6:]).strip(':')])
    for a, b in zip(rows, rows[1:]):
        a[3] = b[2] - a[2]
    _IDX_TEXT[url] = [tuple(r) for r in rows]
    return _IDX_TEXT[url]


def _idx_plan(extra_params, fhr):
    """[(url, off, end|None)]: the byte ranges a filter request names on the
    .idx road, in file order, neighbours within _IDX_GAP already one span.
    The index reads are the only requests this makes."""
    md = _md()
    levels, wanted = set(), set()
    for k, v in extra_params.items():
        if v != 'on':
            continue
        if k.startswith('lev_'):
            lev = k[4:].replace('_', ' ')
            levels.update(_IDX_LEVEL_ALIASES.get(lev, (lev,)))
        elif k.startswith('var_'):
            wanted.update(_IDX_VAR_ALIASES.get(k[4:], (k[4:],)))
    # '_time_re' narrows by the index's time column, for the one case a
    # variable and a level are not enough: APCP's bucket vs its run total.
    # A model whose file holds EVERY hour (the SREF) needs it always: left
    # open, the request is the record at all thirty hours, and the decoder
    # keys by name -- the last hour in would be drawn as this one.
    time_re = extra_params.get('_time_re')
    if not time_re and md.get('idx_all_hours'):
        time_re = '^anl$' if int(fhr) == 0 else rf'^{int(fhr)} hour fcst$'
    # '_file' names an alternate file set of the same model (the GEFS's
    # spread files beside its mean files), with its own record marking.
    alt = md.get('idx_alt', {}).get(extra_params.get('_file')) or {}
    files = alt or md['idx']
    args = _nomads_path_args(RUN_DT, fhr)
    base = md['pub'].format(**args)
    # WHICH OF THE TWO FILES HOLDS A RECORD. Normally the level says it: an
    # isobaric level is in the pressure file and everything else is in the
    # surface one. The CFS breaks that rule -- it keeps its MSLP, its
    # accumulation buckets and its precipitation types in the PRESSURE file,
    # at the same 'surface' and 'mean sea level' names the flux file uses for
    # other fields -- so `idx_probe_both` asks each file's own index instead.
    # The pressure file is asked first and `seen` keeps the surface pass from
    # asking again, so the one record both files carry (CRAIN at the surface)
    # is downloaded once, from the file that also has the rest of the set.
    probe_both = bool(md.get('idx_probe_both'))
    seen = set()
    jobs = []
    for which, is_prs in (('prs', True), ('sfc', False)):
        levs = (set(levels) if probe_both else
                {l for l in levels
                 if bool(re.fullmatch(r'\d+ mb', l)) == is_prs})
        if files.get('prs') == files.get('sfc'):
            # one file holds both (the GEFS): ask it once, for everything
            if which == 'sfc':
                continue
            levs = set(levels)
        if not levs or which not in files:
            continue
        url = base + files[which].format(**args)
        # PLAIN FIELDS ONLY unless asked ('_extra_re'): the NBM posts a
        # temperature, its ensemble spread and its percentiles all as TMP at
        # 2 m, and the decoder keys by name -- the last one in would win.
        extra_re = (extra_params.get('_extra_re') or alt.get('extra')
                    or md.get('idx_extra'))
        hits = [e for e in _idx_entries(url)
                if e[0] in wanted and e[1] in levs
                and (e[0], e[1]) not in seen
                and (not time_re or re.search(time_re, e[4]))
                and (re.search(extra_re, e[5]) if extra_re else not e[5])]
        seen |= {(e[0], e[1]) for e in hits}
        # one request per run of neighbors
        spans = []
        for _v, _l, off, ln, _t, _x in sorted(hits, key=lambda e: e[2]):
            end = None if ln is None else off + ln
            if spans and spans[-1][1] is not None \
                    and off - spans[-1][1] <= _IDX_GAP:
                spans[-1][1] = end
            else:
                spans.append([off, end])
        for off, end in spans:
            jobs.append((url, off, end))
    return jobs


def _nomads_idx_blob(extra_params, fhr):
    """The messages a filter request names, by byte range -> raw GRIB bytes.
    Whole-domain messages: nothing crops them server-side, so _grib_subset
    does it after the decode, as it does for the ECMWF files."""
    md = _md()
    jobs = _idx_plan(extra_params, fhr)
    # The machine-wide NOMADS gate (fb_nomads, hooked into requests) meters
    # the host, so the ranges here go unpaced by this process. Nothing is
    # left running on return: the engine forks after frame 0.
    blob = b''.join(_idx_pull_spans(jobs)) if jobs else b''
    if not blob.startswith(b'GRIB'):
        asked = sorted(k[4:] for k in extra_params if k.startswith('var_'))
        at = sorted(k[4:].replace('_', ' ') for k in extra_params
                    if k.startswith('lev_'))
        raise RuntimeError(f"{md['label']}: the index for F{int(fhr):03d} "
                           f"lists none of {asked} at {at}.")
    return blob


_IDX_MULTI_MAX = 32     # ranges in one request (Apache's own cap is 200)
_IDX_MULTI_OK = True    # cleared when the server answers a multi-range ask
                        # with something else; then one range a request


def _idx_pull_spans(jobs):
    """[(url, off, end|None)] -> the bytes of each, in order.

    ONE REQUEST A FILE. The NOMADS gate meters requests, not bytes, and a
    Blend frame spent a slot on each of its ~17 ranges while the wire sat at
    a third of the line. A file's spans go down together ('Range: bytes=a-b,
    c-d, ...' -> 206 multipart/byteranges; NOMADS answers it, probed
    2026-10-02). A server that answers with anything else gets the ranges
    one at a time, as before, and is remembered for the process."""
    if not jobs:
        return []
    out = [None] * len(jobs)
    by_url = {}
    for i, (url, _off, _end) in enumerate(jobs):
        by_url.setdefault(url, []).append(i)

    def one(i):
        url, off, end = jobs[i]

        def go(off=off, end=end):          # defaults: tests read the range here
            r = requests.get(url, timeout=180, headers={
                'Range': f"bytes={off}-{'' if end is None else end - 1}"})
            r.raise_for_status()
            return r.content
        return _retry(go, 'NOMADS byte range', pace=False)

    def whole_file(url, idx):
        if len(idx) > 1 and _IDX_MULTI_OK:
            for k in range(0, len(idx), _IDX_MULTI_MAX):
                chunk = idx[k:k + _IDX_MULTI_MAX]
                parts = _idx_pull_multi(
                    url, [(jobs[i][1], jobs[i][2]) for i in chunk])
                if parts is None:
                    break
                for i, b in zip(chunk, parts):
                    out[i] = b
        for i in idx:
            if out[i] is None:
                out[i] = one(i)

    if len(by_url) <= 1:
        for url, idx in by_url.items():
            whole_file(url, idx)
    else:
        with concurrent.futures.ThreadPoolExecutor(
                max_workers=min(4, len(by_url))) as ex:
            list(ex.map(lambda kv: whole_file(*kv), by_url.items()))
    return out


def _idx_pull_multi(url, spans):
    """[(off, end|None)] of one file, in ONE request -> [bytes] in the same
    order; None when the server would not (nothing of its reply is read: a
    200 here is the whole file), or did not cover a span."""
    global _IDX_MULTI_OK
    hdr = 'bytes=' + ', '.join(
        f"{off}-{'' if end is None else end - 1}" for off, end in spans)

    def go():
        r = requests.get(url, timeout=180, headers={'Range': hdr},
                         stream=True)
        try:
            ctype = str((getattr(r, 'headers', None) or {})
                        .get('Content-Type', '') or '')
            if (getattr(r, 'status_code', None) != 206
                    or 'multipart/byteranges' not in ctype.lower()):
                return None, None
            m = re.search(r'boundary="?([^";]+)"?', ctype)
            return r.content, (m.group(1) if m else None)
        finally:
            try:
                r.close()
            except Exception:                                 # noqa: BLE001
                pass
    body, boundary = _retry(go, 'NOMADS byte ranges', pace=False)
    if body is None or not boundary:
        _IDX_MULTI_OK = False
        logging.info("NOMADS answered a multi-range request with something "
                     "else; asking one range at a time.")
        return None
    parts = _split_byteranges(body, boundary)
    out = []
    for off, end in spans:
        for a, b, total, data in parts:
            if a <= off and (b + 1 >= end if end is not None
                             else total is not None and b + 1 >= total):
                out.append(data[off - a:None if end is None else end - a])
                break
        else:
            return None
    return out


def _split_byteranges(body, boundary):
    """A multipart/byteranges body -> [(first, last, total|None, bytes)],
    one per part, by its Content-Range."""
    out = []
    sep = b'--' + str(boundary).encode('ascii', 'replace')
    pos = 0
    while True:
        i = body.find(sep, pos)
        if i < 0:
            break
        i += len(sep)
        if body[i:i + 2] == b'--':
            break                          # the closing boundary
        h_end = body.find(b'\r\n\r\n', i)
        if h_end < 0:
            break
        head = body[i:h_end].decode('ascii', 'replace')
        m = re.search(r'Content-Range:\s*bytes\s+(\d+)-(\d+)/(\d+|\*)',
                      head, re.I)
        if not m:
            break
        a, b = int(m.group(1)), int(m.group(2))
        total = int(m.group(3)) if m.group(3).isdigit() else None
        start = h_end + 4
        out.append((a, b, total, body[start:start + (b - a + 1)]))
        pos = start + (b - a + 1)
    return out


# What this process asked the NOMADS roads for, as (hours from FHR, params,
# box). Frame 0 fills it; the next piece's prefetch child replays it over
# its own hours (_prefetch_child), the way the THREDDS windows and the ECMWF
# requests are replayed -- the NOMADS models had nothing replayed, so every
# piece of a NAM nest or RRFS fan started cold and every worker fetched its
# own frame.
_NOMADS_REQS = []


_WIN_RE = re.compile(r'(\d+)-(\d+) (hour|day) acc')


def _time_re_relative(time_re, fhr):
    """A window regex spelled in hours ('^6-12 hour acc fcst$' asked at
    F012, '^(0-24 hour acc|0-1 day acc)' at F024) -> the same window as a
    template relative to `fhr`: a list of literal pieces and (from, to,
    unit) offsets in hours. None when nothing in it names an hour (the
    run-total pattern '0-\\d+ ... acc' goes as it is)."""
    s = str(time_re or '')
    if not _WIN_RE.search(s):
        return None
    out, pos = [], 0
    for m in _WIN_RE.finditer(s):
        if m.start() > pos:
            out.append(s[pos:m.start()])
        a, b, unit = int(m.group(1)), int(m.group(2)), m.group(3)
        if unit == 'day':
            a, b = a * 24, b * 24
        out.append((a - int(fhr), b - int(fhr), unit))
        pos = m.end()
    if pos < len(s):
        out.append(s[pos:])
    return out


def _time_re_at(rel, fhr):
    """The template back as the window regex for hour `fhr`. A 'day'
    alternative that does not fall on whole days at this hour is spelled
    as a pattern that matches nothing, so the alternation still parses."""
    out = []
    for piece in rel:
        if isinstance(piece, str):
            out.append(piece)
            continue
        da, db, unit = piece
        a, b = int(fhr) + da, int(fhr) + db
        if unit == 'day':
            out.append(f'{a // 24}-{b // 24} day acc'
                       if a % 24 == 0 and b % 24 == 0 else '(?!)')
        else:
            out.append(f'{a}-{b} hour acc')
    return ''.join(out)


def _record_params_at(params, fhr):
    """A recorded request's params as the fetcher will spell them at hour
    `fhr`: a window kept relative ('_time_rel') is spelled for this hour,
    so the batch files it under the key the fetcher then asks for."""
    rel = params.get('_time_rel')
    if rel is None:
        return params
    out = {k: v for k, v in params.items() if k != '_time_rel'}
    out['_time_re'] = _time_re_at(rel, fhr)
    return out


def _note_nomads_request(extra_params, fhr, box):
    try:
        d = int(fhr) - int(FHR)
    except (TypeError, ValueError):
        return
    params = dict(extra_params)
    # A window spelled for THIS hour ('4-5 hour acc fcst') is kept relative
    # to it, so the next piece's prefetch and the frame batch can ask for
    # the same window at their own hours (before 2026-10-02 it was skipped,
    # and every rain window went down alone).
    rel = _time_re_relative(params.get('_time_re'), fhr)
    if rel is not None:
        params['_time_rel'] = rel
        del params['_time_re']
    rec = (d, params, dict(box) if box else None, _model_tag())
    if rec not in _NOMADS_REQS:
        _NOMADS_REQS.append(rec)


def _nomads_replayable(tag=None):
    """The recorded requests the prefetch child may ask for another hour,
    as (d, params, box): those made as model `tag` (every model's when
    None). A window is recorded RELATIVE to its hour ('_time_rel', see
    _note_nomads_request) and goes; a `_time_re` that still spells one
    hour's window outright is that hour's alone and is skipped; the
    run-total pattern ('0-\\d+ ... acc') names no hour and goes."""
    out = []
    for d, params, box, rtag in _NOMADS_REQS:
        if tag is not None and rtag != tag:
            continue
        if re.search(r'\d+-\d+', str(params.get('_time_re') or '')):
            continue
        out.append((d, params, box))
    return out


def _nomads_replay_plan():
    """{model tag: [(d, params, box)]} -- what frame 0 asked each model for,
    the base's and the tier's apart, so the prefetch child can ask each
    under the right one."""
    plan = {}
    for tag in {r[3] for r in _NOMADS_REQS}:
        recs = _nomads_replayable(tag)
        if recs:
            plan[tag] = recs
    return plan


_IDX_BATCHED = set()    # (model tag, cycle, hour) this process pulled as one


def _idx_key(extra_params, fhr):
    """The disk-cache key of one .idx-road request at one hour."""
    md = _md()
    return _fc_cache().key(_model_tag(), RUN_DT, 'grib',
                           dict(extra_params, fhr=int(fhr), road='idx',
                                **({'mem': _IDX_MEMBER}
                                   if md.get('members') else {})),
                           ext='grib2')


def _nomads_idx_batch(fhr):
    """Every request frame 0 recorded for this model at this hour, pulled as
    ONE multi-range request a file and filed under each request's own key,
    so the frame's fetchers find theirs on disk.

    The gate meters requests: a Blend surface frame asked its two models
    for MSLP, two heights, the precipitation types and the rain window one
    request each, ~17 slots a frame at 1.8 a second, which was most of a
    61-hour fan. Once per (model, cycle, hour) in this process; frame 0 of
    a cold fan has nothing recorded yet and goes field by field."""
    tag = _model_tag()
    mark = (tag, str(RUN_DT), int(fhr))
    if mark in _IDX_BATCHED or FHR is None:
        return
    _IDX_BATCHED.add(mark)
    want = []
    for d, params, box, rtag in _NOMADS_REQS:
        if rtag != tag or int(FHR) + int(d) != int(fhr):
            continue
        if re.search(r'\d+-\d+', str(params.get('_time_re') or '')):
            continue
        params = _record_params_at(params, fhr)
        ck = _idx_key(params, fhr)
        if not ck:
            continue
        hit = _fc_cache().lookup(ck, min_bytes=64)
        if hit is not None and hit.startswith(b'GRIB'):
            continue
        try:
            jobs = _idx_plan(params, fhr)
        except Exception:                                     # noqa: BLE001
            continue        # the field's own request will say what is wrong
        if jobs:
            want.append((ck, jobs))
    if sum(len(j) for _ck, j in want) < 2:
        return                           # nothing to put together
    by_url = {}
    for _ck, jobs in want:
        for url, off, end in jobs:
            by_url.setdefault(url, set()).add((off, end))
    merged = []                          # [url, off, end]: one entry a range
    for url, spans in by_url.items():
        for off, end in sorted(spans, key=lambda s: (s[0], s[1] is None,
                                                      s[1] or 0)):
            last = merged[-1] if merged and merged[-1][0] == url else None
            if last and last[2] is not None and off - last[2] <= _IDX_GAP:
                last[2] = None if end is None else max(last[2], end)
            else:
                merged.append([url, off, end])
    try:                                 # one request a file, files abreast
        got = _idx_pull_spans([tuple(m) for m in merged])
    except Exception as e:                                    # noqa: BLE001
        logging.info(f"    F{int(fhr):03d}: the frame's fields did not "
                     f"come down together ({e}); one at a time.")
        return
    parts = {}                           # url -> [(off, end, bytes)]
    for (url, a, b), blob in zip(merged, got):
        parts.setdefault(url, []).append((a, b, blob))
    for ck, jobs in want:
        pieces = []
        for url, off, end in jobs:
            for a, b, blob in parts.get(url, ()):
                if a <= off and (b is None or (end is not None and end <= b)):
                    pieces.append(blob[off - a:None if end is None
                                       else end - a])
                    break
            else:
                pieces = None
                break
        if pieces:
            blob = b''.join(pieces)
            if blob.startswith(b'GRIB'):
                _fc_cache().store(ck, blob, min_bytes=64)


def _nomads_grib_blob(extra_params, fhr, box=None):
    """Server-side-subset GRIB2 from the NOMADS filter CGI -> raw bytes.

    The CGI crops geographically as well as subsetting variables/levels, which
    is why the profile path prefers it over byte ranges for the NAM nest: a
    regional sector's whole isobaric ladder comes down as 77 MB instead of
    190. `box` overrides the standard CONUS window for callers that know the
    map area up front — worth doing when the request is 26 levels deep."""
    md = _md()
    _note_nomads_request(extra_params, fhr, box)
    if md.get('idx'):
        ck = _idx_key(extra_params, fhr)
        hit = _fc_cache().lookup(ck, min_bytes=64)
        if hit is not None and hit.startswith(b'GRIB'):
            logging.info(f"    Reusing the cached F{int(fhr):03d} GRIB "
                         f"({len(hit) / 1e6:.1f} MB).")
            return hit
        _nomads_idx_batch(fhr)
        hit = _fc_cache().lookup(ck, min_bytes=64)
        if hit is not None and hit.startswith(b'GRIB'):
            logging.info(f"    F{int(fhr):03d} came down with the frame's "
                         f"other fields ({len(hit) / 1e6:.1f} MB).")
            return hit
        blob = _nomads_idx_blob(extra_params, fhr)
        _fc_cache().store(ck, blob, min_bytes=64)
        return blob
    box = box or BOX
    params = _filter_params(extra_params, fhr, box)

    # Immutable once the cycle is posted, and this CGI is the per-frame cost of
    # every NOMADS product (one request per hour, no range trick available), so
    # it is the fetch that most repays a disk cache.
    ck = _filter_key(params)
    hit = _fc_cache().lookup(ck, min_bytes=64)
    if hit is not None and hit.startswith(b'GRIB'):
        logging.info(f"    Reusing the cached F{int(fhr):03d} GRIB "
                     f"({len(hit) / 1e6:.1f} MB) instead of downloading it "
                     f"again.")
        return hit
    _nomads_filter_batch(fhr, box)
    hit = _fc_cache().lookup(ck, min_bytes=64)
    if hit is not None and hit.startswith(b'GRIB'):
        logging.info(f"    F{int(fhr):03d} came down with the frame's other "
                     f"fields ({len(hit) / 1e6:.1f} MB).")
        return hit
    blob = _filter_fetch(params)
    _fc_cache().store(ck, blob, min_bytes=64)
    return blob


def _filter_params(extra_params, fhr, box):
    """The grib-filter CGI's query for one request at one hour over `box`."""
    md = _md()
    params = {'file': md['file_tpl'].format(hh=RUN_DT.hour, fhr=int(fhr)),
              'dir': md['dir_tpl'].format(ymd=RUN_DT.strftime('%Y%m%d')),
              'subregion': '',
              'leftlon': box['west'], 'rightlon': box['east'],
              'toplat': box['north'], 'bottomlat': box['south']}
    params.update(extra_params)
    return params


def _filter_key(params):
    return _fc_cache().key(_model_tag(), RUN_DT, 'grib',
                           {k: v for k, v in params.items() if k != 'dir'},
                           ext='grib2')


def _filter_fetch(params):
    """One grib-filter request -> raw GRIB bytes (retried, metered by the
    machine-wide NOMADS gate through the requests hook)."""
    md = _md()

    def go():
        r = requests.get(NOMADS_CGI + md['filt'], params=params, timeout=180)
        r.raise_for_status()
        if not r.content.startswith(b'GRIB'):
            snippet = r.content[:200].decode('utf-8', 'replace')
            raise RuntimeError(f"NOMADS filter returned non-GRIB reply: {snippet}")
        return r.content
    return _retry(go, 'NOMADS grib filter')


def _split_grib_messages(blob):
    """A GRIB2 file's bytes -> [bytes] one message each, by the length in
    each indicator section; None if the bytes are not a clean run of them."""
    out, pos, n = [], 0, len(blob)
    while pos < n:
        if blob[pos:pos + 4] != b'GRIB' or pos + 16 > n:
            return None
        ln = int.from_bytes(blob[pos + 8:pos + 16], 'big')
        if ln < 16 or pos + ln > n or blob[pos + ln - 4:pos + ln] != b'7777':
            return None
        out.append(blob[pos:pos + ln])
        pos += ln
    return out


def _filter_switches(extra_params):
    """(vars, levels) a filter request names, in the index's own words."""
    levels, wanted = set(), set()
    for k, v in extra_params.items():
        if v != 'on':
            continue
        if k.startswith('lev_'):
            lev = k[4:].replace('\\', '').replace('_', ' ')
            levels.update(_IDX_LEVEL_ALIASES.get(lev, (lev,)))
        elif k.startswith('var_'):
            wanted.add(k[4:])
    return wanted, levels


def _nomads_filter_batch(fhr, box):
    """Every request frame 0 recorded for this model at this hour over this
    box, as ONE grib-filter request, split back into each request's own
    messages and filed under its own key.

    The CGI answers a request with the matching messages in the file's
    order and nothing else, so the file's index (the .idx, read once a
    machine) says which message is which: the rows the union of switches
    matches, in order, ARE the messages that come back. A reply with any
    other count is not split -- the fields then come down one request each,
    as before. Once per (model, cycle, hour, box) in this process."""
    tag = _model_tag()
    mark = (tag, str(RUN_DT), int(fhr), 'cgi',
            tuple(sorted((k, float(v)) for k, v in box.items())))
    if mark in _IDX_BATCHED or FHR is None:
        return
    _IDX_BATCHED.add(mark)
    want = []
    for d, params, rbox, rtag in _NOMADS_REQS:
        if rtag != tag or int(FHR) + int(d) != int(fhr):
            continue
        if (rbox or BOX) != box:
            continue
        params = _record_params_at(params, fhr)
        ck = _filter_key(_filter_params(params, fhr, box))
        if not ck:
            continue
        hit = _fc_cache().lookup(ck, min_bytes=64)
        if hit is not None and hit.startswith(b'GRIB'):
            continue
        wanted, levels = _filter_switches(params)
        if wanted and levels:
            want.append((ck, wanted, levels))
    if len(want) < 2:
        return
    md = _md()
    args = _nomads_path_args(RUN_DT, fhr)
    try:
        rows = _idx_entries(md['pub'].format(**args)
                            + md['file_tpl'].format(**args))
    except Exception as e:                                    # noqa: BLE001
        logging.info(f"    F{int(fhr):03d}: no index to split one request "
                     f"by ({e}); the fields come down one at a time.")
        return
    all_vars = set().union(*(w for _ck, w, _l in want))
    all_levs = set().union(*(l for _ck, _w, l in want))
    matched = [(v, l) for v, l, _o, _n, _t, _x in rows
               if v in all_vars and l in all_levs]
    if not matched:
        return
    union = {f'var_{v}': 'on' for v in all_vars}
    union.update({f"lev_{l.replace(' ', '_')}": 'on' for l in all_levs})
    try:
        blob = _filter_fetch(_filter_params(union, fhr, box))
    except Exception as e:                                    # noqa: BLE001
        logging.info(f"    F{int(fhr):03d}: the frame's fields did not come "
                     f"down together ({e}); one at a time.")
        return
    msgs = _split_grib_messages(blob)
    if msgs is None or len(msgs) != len(matched):
        logging.info(f"    F{int(fhr):03d}: the filter answered the frame's "
                     f"{len(matched)} fields with "
                     f"{'bytes it could not split' if msgs is None else len(msgs)}"
                     f"; one at a time.")
        return
    for ck, wanted, levels in want:
        mine = b''.join(m for (v, l), m in zip(matched, msgs)
                        if v in wanted and l in levels)
        if mine.startswith(b'GRIB'):
            _fc_cache().store(ck, mine, min_bytes=64)


def _nomads_grib(extra_params, fhr, box=None):
    """Same request, spilled to a temp file for the pygrib/eccodes readers."""
    tf = tempfile.NamedTemporaryFile(suffix='.grib2', delete=False)
    tf.write(_nomads_grib_blob(extra_params, fhr, box=box))
    tf.close()
    return tf.name


def fetch_nomads_upper(level):
    """NAM 3 km nest isobaric fetch via the grib filter. The nest runs on a
    Lambert grid; the reader hands back true 2-D lat/lon so no regular-grid
    assumption is made. Strided by 2 (~6 km) — the engine's display mesh is
    0.1\u00b0, so native 3 km only buys a heavier decode."""
    md = _md()
    logging.info(f"Fetching {md['label']} isobaric data for {level} Pa (F{FHR:03d})...")
    path = None
    try:
        # Heights alone when the caller says so (wm.UA_WANT_FIELDS): the
        # thickness lines on a surface chart read nothing else, and a
        # level's five messages are 3.5 MB on the nest's sector crop and
        # 30 MB on the RRFS's whole-domain road.
        only = tuple(wm.UA_WANT_FIELDS or ())
        full = not only
        params = {f'lev_{int(level / 100)}_mb': 'on', 'var_HGT': 'on'}
        if full or 'temp' in only:
            params['var_TMP'] = 'on'
        if full or 'u' in only or 'v' in only:
            params['var_UGRD'] = params['var_VGRD'] = 'on'
        if full or 'rh' in only:
            params['var_RH'] = 'on'
            if md.get('q_not_rh'):
                params['var_SPFH'] = 'on'    # no RH on this feed; q instead
        want_omega = bool(wm.UA_WANT_OMEGA and md.get('omega'))
        if want_omega:
            params['var_VVEL'] = 'on'        # the side channel (wm.UA_WANT_OMEGA)
        path = _nomads_grib(params, FHR, box=_fetch_box())
        msgs = _read_grib_messages(path)
        if 'gh' not in msgs:
            logging.error(f"{md['label']} reply missing geopotential height.")
            return None
        extent = [BOX['west'], BOX['east'], BOX['south'], BOX['north']]
        s = int(md.get('ua_stride', 2))      # 2 for the 3 km models; 1 for a
                                             # quarter-degree one

        def sub(name):
            if name not in msgs:
                return None
            v, la, lo = _grib_subset(*msgs[name], extent)
            return v[::s, ::s]

        hgt = sub('gh')
        _, la, lo = _grib_subset(*msgs['gh'], extent)
        lat2d, lon2d = la[::s, ::s], lo[::s, ::s]
        temp = _phys(sub('t'), 150.0, 340.0)
        rh = _phys(sub('r'), 0.0, 105.0)
        u = _phys(sub('u'), -175.0, 175.0)
        v = _phys(sub('v'), -175.0, 175.0)
        hgt = _phys(hgt, -800.0, 35000.0)
        if not full:
            # stand-ins for what was not asked for: the gridder masks on
            # temperature and the feather mixes every field
            temp = np.zeros_like(hgt) if temp is None else temp
            u = np.zeros_like(hgt) if u is None else u
            v = np.zeros_like(hgt) if v is None else v
            rh = np.zeros_like(hgt) if rh is None else rh
        if temp is None or rh is None:
            # A level the file posts only PART of. The GEFS mean's pgrb2a
            # carries HGT/UGRD/VGRD at 300 mb and no TMP or RH at all (checked
            # against the live .idx 2026-09-21), so the 300 mb suite handed
            # the interpolator a None temperature and drew nothing. Both are
            # posted at the levels either side, so fill them linearly in
            # ln p from that bracket -- on the same file, grid and crop.
            ft, fr = _bracket_fill(level, extent, s, temp is None,
                                   rh is None and 'q' not in msgs)
            if temp is None and ft is not None and ft.shape == hgt.shape:
                temp = _phys(ft, 150.0, 340.0)
            if rh is None and fr is not None and fr.shape == hgt.shape:
                rh = _phys(fr, 0.0, 105.0)
        if temp is None:
            logging.error(f"{md['label']} posts no temperature at "
                          f"{int(level / 100)} hPa, nor either side of it.")
            return None
        if rh is None and 'q' in msgs and temp is not None:
            rh = _rh_from_q(sub('q'), temp, level / 100.0)
            logging.info("    RH derived from specific humidity (no RH on "
                         "this feed).")
        if rh is None:
            rh = np.full_like(hgt, 50.0)
            logging.warning("    Nest reply had no RH; using flat 50% placeholder.")
        sig = md.get('ua_sigma')
        if sig:
            # An UPPER-AIR chart is read at synoptic scale, and 3 km winds at
            # 500 mb are convective noise at that scale: vorticity off them is
            # a hundred maxima and no trough. Smoothed to ~25 km here, where
            # the model is known, so every product downstream agrees.
            hgt, temp, rh, u, v = (None if a is None else wm._nan_gaussian(a, sig)
                                   for a in (hgt, temp, rh, u, v))
        logging.info(f"\u2705 {md['label']} {int(level/100)} hPa fetched ({hgt.shape}).")
        return {'lat': lat2d, 'lon': lon2d, 'hgt': hgt,
                'u': u, 'v': v, 'temp': temp, 'rh': rh,
                'omega': (_phys(sub('w'), -50.0, 50.0) if want_omega
                          else None)}
    except Exception as e:
        logging.error(f"{md['label']} fetch failed at {level} Pa: {e}")
        return None
    finally:
        if path:
            try:
                os.unlink(path)
            except OSError:
                pass


def _bracket_fill(level, extent, stride, want_t, want_rh):
    """(temp, rh) at `level` Pa, each interpolated linearly in ln p between
    the nearest declared plevels above and below that post it, or None. For a
    feed that posts a level's heights and winds but not its thermodynamics."""
    if not (want_t or want_rh):
        return None, None
    levs = sorted(int(p) for p in _md().get('plevels', ()))
    up = [p for p in levs if p < level]
    dn = [p for p in levs if p > level]
    if not up or not dn:
        return None, None
    names = (['t'] if want_t else []) + (['r'] if want_rh else [])
    params = {'var_TMP': 'on'} if want_t else {}
    if want_rh:
        params['var_RH'] = 'on'
    got = {}
    for p in (up[-1], dn[0]):
        path = None
        try:
            path = _nomads_grib(dict(params, **{f'lev_{p // 100}_mb': 'on'}), FHR, box=_fetch_box())
            msgs = _read_grib_messages(path)
            for nm in names:
                if nm in msgs:
                    v, _, _ = _grib_subset(*msgs[nm], extent)
                    got[(nm, p)] = np.asarray(v, dtype='float64')[::stride,
                                                                  ::stride]
        except Exception as e:
            logging.warning(f"    Bracket fetch at {p // 100} hPa failed: {e}")
        finally:
            if path:
                try:
                    os.unlink(path)
                except OSError:
                    pass
    w = (np.log(level) - np.log(up[-1])) / (np.log(dn[0]) - np.log(up[-1]))

    def lerp(nm):
        a, b = got.get((nm, up[-1])), got.get((nm, dn[0]))
        if a is None or b is None or a.shape != b.shape:
            return None
        logging.info(f"    {'Temperature' if nm == 't' else 'RH'} is not "
                     f"posted at {int(level) // 100} hPa; interpolated in ln p "
                     f"from {up[-1] // 100} and {dn[0] // 100} hPa.")
        return a + w * (b - a)

    return (lerp('t') if want_t else None), (lerp('r') if want_rh else None)


def _nomads_surface(extent):
    """NAM nest surface fields via the grib filter (2 m T/Td, 10 m wind, PRMSL)."""
    params = {'lev_2_m_above_ground': 'on', 'lev_10_m_above_ground': 'on',
              'lev_mean_sea_level': 'on',
              'var_TMP': 'on', 'var_DPT': 'on', 'var_RH': 'on',
              'var_UGRD': 'on', 'var_VGRD': 'on', 'var_PRMSL': 'on'}
    wind_sd = bool(_md().get('wind_sd'))
    if wind_sd:
        # the NBM: wind as SPEED and DIRECTION, and no pressure at all
        params = {'lev_2_m_above_ground': 'on', 'lev_10_m_above_ground': 'on',
                  'var_TMP': 'on', 'var_DPT': 'on', 'var_RH': 'on',
                  'var_WIND': 'on', 'var_WDIR': 'on'}
    # THE SECTOR, not the CONUS BOX. This asked the grib filter for the whole
    # nest every frame and cropped at home: 18.5 MB and ~20 s of CGI time a
    # frame on the NAM nest (measured 2026-10-01), paid by every frame
    # worker, where the Southeast sector is 4.8 MB and 3.5 s. Same cushion
    # the HRRR wrfsfc side door (_hrrr_wrfsfc) and the THREDDS series use;
    # the .idx road ignores the box (whole-domain messages) and is unchanged.
    path = _nomads_grib(params, FHR, box=_fetch_box())
    try:
        msgs = _read_grib_messages(path)

        # Every third point of a 3 km grid is 9 km, under a 0.1 degree chart.
        # Every third point of a QUARTER-DEGREE one (the AIGFS) is 0.75
        # degrees, wider than the coverage radius _surface_to_display allows
        # a source point: its first surface chart was a lattice of diamonds.
        k = 3 if _md().get('ua_stride', 2) > 1 else 1

        def pick(*names):
            for nm in names:
                if nm in msgs:
                    v, la, lo = _grib_subset(*msgs[nm], extent)
                    return v[::k, ::k], la[::k, ::k], lo[::k, ::k]
            return None, None, None

        t_k, lat2d, lon2d = pick('2t', 't2m', 't')

        def aligned(*names):
            """A field on the SAME mesh as the 2 m temperature above.

            One model's two files need not share a grid: the CFS keeps its
            MSLP in the pressure file, which is a regular 1 degree lat/lon,
            and its 2 m and 10 m fields in the flux file, which is the
            Gaussian T126 mesh. They arrive here as (31, 59) and (32, 63),
            and every caller downstream broadcasts them against each other --
            'operands could not be broadcast together' was the whole surface
            suite on this model. The odd one out is interpolated onto the
            reference instead. Where the grids already agree, which is every
            other model here, the field is handed back untouched."""
            v, la, lo = pick(*names)
            if v is None or lat2d is None or v.shape == lat2d.shape:
                return v
            ok = np.isfinite(v)
            if not ok.any():
                return None
            logging.info(f"    {names[0]} is on the {v.shape} mesh, not the "
                         f"{lat2d.shape} one this chart is built on; "
                         f"interpolating it across.")
            return griddata(np.column_stack((lo[ok], la[ok])), v[ok],
                            (lon2d, lat2d), method='linear')

        dp_k = aligned('2d', 'd2m')
        rh = aligned('2r', 'r2', 'r')
        if wind_sd:
            spd, _, _ = pick('10si', 'ws', 'wind')
            wdir, _, _ = pick('10wdir', 'wdir')
            u_ms = v_ms = None
            if spd is not None and wdir is not None:
                rad = np.radians(wdir)          # FROM which it blows
                u_ms, v_ms = -spd * np.sin(rad), -spd * np.cos(rad)
            p_pa = None
        else:
            u_ms = aligned('10u', 'u10', 'u')
            v_ms = aligned('10v', 'v10', 'v')
            p_pa = aligned('prmsl', 'msl', 'mslet')
        return dict(t_k=t_k, dp_k=dp_k, rh=rh, u_ms=u_ms, v_ms=v_ms, p_pa=p_pa,
                    lon2d=lon2d, lat2d=lat2d)
    finally:
        try:
            os.unlink(path)
        except OSError:
            pass


# ---------------------- ICON (DWD open data) --------------------------
def _icon_posted(run):
    try:
        return requests.head(wm._icon_url('icon', run, 0, 'fi', 'FI', 500),
                             timeout=15, allow_redirects=True).status_code == 200
    except Exception:                                          # noqa: BLE001
        return False


def _icon_resolve_run():
    global RUN_DT
    md = _md()
    now = datetime.now(timezone.utc)
    for back in range(0, 3):
        day = now - timedelta(days=back)
        for hh in sorted(md['cycles'], reverse=True):
            run = day.replace(hour=hh, minute=0, second=0, microsecond=0)
            if run > now - timedelta(hours=md.get('latency_h', 4)):
                continue
            if _icon_posted(run):
                RUN_DT = run
                logging.info(f"{md['label']} cycle: {run:%Y-%m-%d %HZ} "
                             f"(DWD open data)")
                return
    raise RuntimeError("No recent ICON cycle reachable on DWD's open data.")


def _icon_box():
    return [BOX['west'], BOX['east'], BOX['south'], BOX['north']]


def fetch_icon_upper_fcst(level):
    """ICON isobaric fields of THIS run at F{FHR}, in the engine's dict."""
    # (No omega: DWD posts the global model's vertical motion only as w on
    # model levels, so the vertical-velocity charts decline ICON in words.)
    return wm.fetch_icon_upper(level, _icon_box(), run=(RUN_DT, int(FHR)))


def _icon_surface(extent):
    """ICON 2 m T/Td, 10 m wind and MSLP in _surface_to_display's raw units
    (the engine's reader hands them back in chart units; turned back here so
    one regrid serves every model)."""
    got = wm.fetch_icon_surface(extent, run=(RUN_DT, int(FHR)))
    if got is None:
        return dict(t_k=None, dp_k=None, rh=None, u_ms=None, v_ms=None,
                    p_pa=None, lon2d=None, lat2d=None)

    def back(a, f):
        return None if a is None else f(np.asarray(a, dtype='float64'))
    return dict(t_k=back(got['temp_f'], lambda a: (a - 32.0) * 5.0 / 9.0 + 273.15),
                dp_k=back(got['dp_f'], lambda a: (a - 32.0) * 5.0 / 9.0 + 273.15),
                rh=None,
                u_ms=back(got['u_kt'], lambda a: a / 1.94384),
                v_ms=back(got['v_kt'], lambda a: a / 1.94384),
                p_pa=back(got['mslp_hpa'], lambda a: a * 100.0),
                lon2d=got['lon'], lat2d=got['lat'])


_ICON_MESH = {}


def _icon_mesh(var_dir, var_up, fhr=None, res=0.125):
    """One ICON single-level field as a regular lat/lon mesh over the fetch
    box -> (field2d, lat2d, lon2d) or None. The icosahedral points cannot be
    contoured as they come; 0.125 degrees is the mesh's own spacing, so
    nothing is invented and nothing is lost. Kept for the process: a fan
    revisits the same hour's precipitation for every window that ends on it."""
    fhr = int(FHR if fhr is None else fhr)
    ck = (var_up, fhr)
    if ck in _ICON_MESH:
        return _ICON_MESH[ck]
    got = wm.icon_field(RUN_DT, fhr, var_dir, var_up, _icon_box())
    out = None
    if got is not None:
        v, la, lo = got
        ok = np.isfinite(v)
        if ok.sum() >= 50:
            b = _icon_box()
            gx, gy = np.meshgrid(np.arange(b[0], b[1] + res, res),
                                 np.arange(b[2], b[3] + res, res))
            f = griddata(np.column_stack((lo[ok], la[ok])), v[ok], (gx, gy),
                         method='linear')
            out = (f, gy, gx)
    else:
        logging.error(f"ICON posted no {var_up} at F{fhr:03d} for this run.")
    _ICON_MESH[ck] = out
    return out


# ---------------------- MSC Datamart (GDPS / RDPS) ---------------------
_MSC_ROOT = 'https://dd.weather.gc.ca/'
_MSC_FIELDS = {}          # (var, level, fhr) -> (field2d, lat2d, lon2d) | None


_MSC_SPREAD = {}          # same key -> member std dev (GEPS only)
# the new Datamart words -> the ones the GEPS files still use
_MSC_GEPS_NAMES = {'GeopotentialHeight': 'HGT', 'AirTemp': 'TMP',
                   'RelativeHumidity': 'RH', 'WindU': 'UGRD', 'WindV': 'VGRD',
                   'VerticalVelocity': 'VVEL', 'Pressure': 'PRMSL',
                   'Precip-Accum': 'APCP', 'SnowDepth': 'SNOD',
                   'TotalCloudCover': 'TCDC'}


def _msc_geps_level(level):
    """'IsbL-0500' -> 'ISBL_0500', 'AGL-2m' -> 'TGL_2m', 'Sfc' -> 'SFC_0'."""
    if level.startswith('IsbL-'):
        return 'ISBL_' + level[5:]
    if level.startswith('AGL-'):
        return 'TGL_' + level[4:]
    return {'Sfc': 'SFC_0', 'MSL': 'MSL_0'}.get(level, level)


def _msc_url(var, level, fhr, run=None):
    run = run or RUN_DT
    m = _md()['msc']
    if m.get('style') == 'geps':
        return (f"{_MSC_ROOT}{run:%Y%m%d}/WXO-DD/{m['path']}/{run:%H}/"
                f"{int(fhr):03d}/CMC_geps-raw_{_MSC_GEPS_NAMES.get(var, var)}_"
                f"{_msc_geps_level(level)}_latlon0p5x0p5_{run:%Y%m%d%H}_"
                f"P{int(fhr):03d}_allmbrs.grib2")
    return (f"{_MSC_ROOT}{run:%Y%m%d}/WXO-DD/{m['path']}/{run:%H}/{int(fhr):03d}/"
            f"{run:%Y%m%d}T{run:%H}Z_MSC_{m['sys']}_{var}_{level}_{m['grid']}_"
            f"PT{int(fhr):03d}H.grib2")


def _msc_posted(run, fhr=0):
    try:
        return requests.head(
            _msc_url('GeopotentialHeight', 'IsbL-0500', fhr, run=run),
            timeout=15, allow_redirects=True).status_code == 200
    except Exception:                                          # noqa: BLE001
        return False


def _msc_resolve_run(need_fhr=0):
    """Newest cycle whose file for the hour being drawn is up (the Datamart
    fills a run in hour by hour, like the GEFS mean)."""
    global RUN_DT
    md = _md()
    step = int(md.get('step_h') or 1)
    probe = min(int(need_fhr or 0) // step * step, md['max_fhr'])
    now = datetime.now(timezone.utc)
    for back in range(0, 3):
        day = now - timedelta(days=back)
        for hh in sorted(md['cycles'], reverse=True):
            run = day.replace(hour=hh, minute=0, second=0, microsecond=0)
            if run > now - timedelta(hours=md.get('latency_h', 4)):
                continue
            if _msc_posted(run, probe):
                RUN_DT = run
                logging.info(f"{md['label']} cycle: {run:%Y-%m-%d %HZ} "
                             f"(MSC Datamart)")
                return
    raise RuntimeError(f"No recent {md['label']} cycle reachable on the MSC "
                       f"Datamart.")


def _msc_members(path):
    """Every message of an all-members file -> (mean, std, lat2d, lon2d).
    _read_grib_messages keys by shortName, and twenty-one members share one:
    it would hand back the last member and call it the field."""
    import eccodes as ec
    stack, la, lo = [], None, None
    with open(path, 'rb') as f:
        while True:
            gid = ec.codes_grib_new_from_file(f)
            if gid is None:
                break
            try:
                ni, nj = ec.codes_get(gid, 'Ni'), ec.codes_get(gid, 'Nj')
                v = np.asarray(ec.codes_get_array(gid, 'values'),
                               dtype='float64').reshape(nj, ni)
                v[np.abs(v) > 1e15] = np.nan
                if la is None:
                    la = ec.codes_get_array(gid, 'latitudes').reshape(nj, ni)
                    lo = ec.codes_get_array(gid, 'longitudes').reshape(nj, ni)
                if v.shape == la.shape:
                    stack.append(v)
            finally:
                ec.codes_release(gid)
    if len(stack) < 2:
        return None
    a = np.stack(stack)
    return a.mean(axis=0), a.std(axis=0, ddof=1), la, lo, len(stack)


def _msc_field(var, level, fhr=None, quiet=False):
    """One Datamart field, cropped to the fetch box -> (field2d, lat2d,
    lon2d) or None. Kept for the process and on disk: a run's files never
    change once posted."""
    fhr = int(FHR if fhr is None else fhr)
    ck = (var, level, fhr)
    if ck in _MSC_FIELDS:
        return _MSC_FIELDS[ck]
    url = _msc_url(var, level, fhr)
    key = _fc_cache().key(_model_tag(), RUN_DT, 'grib',
                          {'var': var, 'level': level, 'fhr': fhr},
                          ext='grib2')
    blob = _fc_cache().lookup(key, min_bytes=64)
    out = None
    try:
        if blob is None or not blob.startswith(b'GRIB'):
            def go():
                r = requests.get(url, timeout=120)
                if r.status_code == 404:
                    return None
                r.raise_for_status()
                return r.content
            blob = _retry(go, 'MSC Datamart')
            if blob:
                _fc_cache().store(key, blob, min_bytes=64)
        if blob and blob.startswith(b'GRIB'):
            tf = tempfile.NamedTemporaryFile(suffix='.grib2', delete=False)
            tf.write(blob); tf.close()
            box = [BOX['west'], BOX['east'], BOX['south'], BOX['north']]
            try:
                if _md()['msc'].get('style') == 'geps':
                    got = _msc_members(tf.name)
                    msgs = None
                    if got is not None:
                        mean, std, la_, lo_, _n = got
                        out = _grib_subset(mean, la_, lo_, box)
                        _MSC_SPREAD[ck] = _grib_subset(std, la_, lo_, box)
                else:
                    msgs = _read_grib_messages(tf.name)
            finally:
                os.unlink(tf.name)
            if msgs:
                out = _grib_subset(*next(iter(msgs.values())), box)
        elif not quiet:
            logging.error(f"The {_md()['label']} posted no {var} at {level} "
                          f"for F{fhr:03d}.")
    except Exception as e:                                     # noqa: BLE001
        logging.error(f"{_md()['label']} {var} {level} F{fhr:03d} failed: {e}")
    _MSC_FIELDS[ck] = out
    return out


def fetch_msc_upper(level):
    """GDPS / RDPS isobaric fields of this run at F{FHR}, in the engine's dict
    -- five small files, and a sixth (omega) when a chart raises the flag."""
    md = _md()
    lev = f"IsbL-{int(level / 100):04d}"
    logging.info(f"Fetching {md['label']} isobaric data for {level} Pa "
                 f"(F{FHR:03d})...")
    gh = _msc_field('GeopotentialHeight', lev)
    if gh is None:
        return None
    hgt, lat2d, lon2d = gh

    def f(var, lo, hi):
        got = _msc_field(var, lev, quiet=True)
        return None if got is None or got[0].shape != hgt.shape \
            else _phys(got[0], lo, hi)
    rh = f('RelativeHumidity', 0.0, 105.0)
    if rh is None:
        rh = np.full_like(hgt, 50.0)
        logging.warning("    No RH at this level; using a flat 50% placeholder.")
    out = {'lat': lat2d, 'lon': lon2d, 'hgt': _phys(hgt, -800.0, 35000.0),
           'u': f('WindU', -175.0, 175.0), 'v': f('WindV', -175.0, 175.0),
           'temp': f('AirTemp', 150.0, 340.0), 'rh': rh}
    if wm.UA_WANT_OMEGA:
        out['omega'] = f('VerticalVelocity', -50.0, 50.0)
    logging.info(f"\u2705 {md['label']} {int(level / 100)} hPa fetched "
                 f"({hgt.shape}).")
    return out


def _msc_surface(extent):
    t = _msc_field('AirTemp', 'AGL-2m')
    if t is None:
        return dict(t_k=None, dp_k=None, rh=None, u_ms=None, v_ms=None,
                    p_pa=None, lon2d=None, lat2d=None)

    def f(var, level):
        got = _msc_field(var, level, quiet=True)
        return None if got is None or got[0].shape != t[0].shape else got[0]
    dp = f('DewPoint', 'AGL-2m')
    # the GEPS posts 2 m humidity as RH and no dewpoint
    rh = f('RelativeHumidity', 'AGL-2m') if dp is None else None
    return dict(t_k=t[0], dp_k=dp, rh=rh,
                u_ms=f('WindU', 'AGL-10m'), v_ms=f('WindV', 'AGL-10m'),
                p_pa=f('Pressure', 'MSL'), lon2d=t[2], lat2d=t[1])


# ---------------------- Met Office global (UKMET), on AWS -------------
# THE MET OFFICE'S GLOBAL MODEL, off its own open-data bucket (no key):
#   global-deterministic-10km/<run>/<valid>-PT<hhhh>H00M-<field>.nc
# -- one NetCDF4 file per field per hour, named for what it holds, which is
# the Datamart's shape again with HDF5 in place of GRIB. The surface files are
# a few MB; the pressure-level ones hold all 37 levels in one file (120-225
# MB), but they are stored in (1 level x 128 x 128) chunks, so a level --
# and inside it just the fetch box -- is a handful of HTTP ranges read
# through h5py (_UkmoRanges). Nothing here downloads a whole file.
#
# THE LICENSE IS CC BY-SA 4.0 (British Crown copyright). Every chart drawn
# from it carries the credit in the model table ('credit'), which main()
# hands to weather_maps (CREDIT_HOOK) so the upper-air charts carry it too.
_UKMO_ROOT = ('https://met-office-atmospheric-model-data.s3.eu-west-2.'
              'amazonaws.com/')
_UKMO_FIELDS = {}         # (name, level, fhr) -> (field2d, lat2d, lon2d) | None


def _ukmo_ladder():
    """Every step the global run posts: hourly to F054, 3-hourly to F144,
    6-hourly to F168 (listed off the bucket, 2026-09-24)."""
    return (list(range(0, 55)) + list(range(57, 145, 3))
            + list(range(150, 169, 6)))


def _ukmo_bucket(fhr):
    """Hours in the precipitation bucket posted AT step fhr -- the gap back
    to the step before it, which is how the files are named (PT01H/03H/06H)."""
    return 1 if fhr <= 54 else 3 if fhr <= 144 else 6


def _ukmo_url(name, fhr, run=None):
    run = run or RUN_DT
    valid = run + timedelta(hours=int(fhr))
    return (f"{_UKMO_ROOT}{_md()['ukmo']['path']}/{run:%Y%m%dT%H%MZ}/"
            f"{valid:%Y%m%dT%H%MZ}-PT{int(fhr):04d}H00M-{name}.nc")


class _UkmoRanges(io.RawIOBase):
    """A read-only file over HTTP ranges, for h5py. Reads come in 1 MB
    blocks and are kept for the file's life: HDF5 asks for its metadata a few
    hundred bytes at a time, and a request per ask would be hundreds."""

    _BLOCK = 1 << 20

    def __init__(self, url, session):
        super().__init__()
        self.url, self._s, self._pos, self._blocks = url, session, 0, {}
        r = self._get(0, self._BLOCK - 1)
        rng = r.headers.get('Content-Range', '')
        self.size = (int(rng.rsplit('/', 1)[1]) if '/' in rng
                     else len(r.content))
        self._blocks[0] = r.content

    def _get(self, a, b):
        r = self._s.get(self.url, headers={'Range': f'bytes={a}-{b}'},
                        timeout=60)
        if r.status_code == 404:
            raise FileNotFoundError(self.url)
        r.raise_for_status()
        return r

    def _block(self, k):
        if k not in self._blocks:
            a = k * self._BLOCK
            self._blocks[k] = self._get(
                a, min(a + self._BLOCK, self.size) - 1).content
        return self._blocks[k]

    def readable(self):
        return True

    def seekable(self):
        return True

    def tell(self):
        return self._pos

    def seek(self, off, whence=io.SEEK_SET):
        base = {io.SEEK_SET: 0, io.SEEK_CUR: self._pos,
                io.SEEK_END: self.size}[whence]
        self._pos = max(0, base + off)
        return self._pos

    def readinto(self, buf):
        n = min(len(buf), max(0, self.size - self._pos))
        got = 0
        while got < n:
            k, off = divmod(self._pos + got, self._BLOCK)
            piece = self._block(k)[off:off + n - got]
            if not piece:
                break
            buf[got:got + len(piece)] = piece
            got += len(piece)
        self._pos += got
        return got


_UKMO_SESSION = (None, None)      # (pid, session)


def _ukmo_session():
    """One kept-alive session per PROCESS: the frame pool forks, and a child
    that inherited its parent's pooled sockets would read the parent's
    replies."""
    global _UKMO_SESSION
    if _UKMO_SESSION[0] != os.getpid():
        _UKMO_SESSION = (os.getpid(), requests.Session())
    return _UKMO_SESSION[1]


def _ukmo_posted(run, fhr=0):
    try:
        return _ukmo_session().head(
            _ukmo_url('pressure_at_mean_sea_level', fhr, run=run),
            timeout=15).status_code == 200
    except Exception:                                          # noqa: BLE001
        return False


def _ukmo_resolve_run(need_fhr=0):
    """Newest cycle whose file for the hour being drawn is up (the bucket
    fills a run in hour by hour, like the Datamart)."""
    global RUN_DT
    md = _md()
    probe = min((h for h in _ukmo_ladder() if h >= int(need_fhr or 0)),
                default=md['max_fhr'])
    now = datetime.now(timezone.utc)
    for back in range(0, 3):
        day = now - timedelta(days=back)
        for hh in sorted(md['cycles'], reverse=True):
            run = day.replace(hour=hh, minute=0, second=0, microsecond=0)
            if run > now - timedelta(hours=md.get('latency_h', 6)):
                continue
            if _ukmo_posted(run, probe):
                RUN_DT = run
                logging.info(f"{md['label']} cycle: {run:%Y-%m-%d %HZ} "
                             f"(Met Office open data on AWS)")
                return
    raise RuntimeError(f"No recent {md['label']} cycle reachable on the Met "
                       f"Office's AWS bucket.")


def _ukmo_read(url, level, box):
    """One field out of one file, cut to `box` -> (float32 field2d, lat 1-D,
    lon 1-D), or None when the file has no such level. `level` is Pa for a
    pressure-level file, None for a single-level one."""
    import h5py
    with _UkmoRanges(url, _ukmo_session()) as raw, h5py.File(raw, 'r') as h:
        name = next(k for k, v in h.items()
                    if isinstance(v, h5py.Dataset) and v.ndim >= 2
                    and k not in ('flag', 'latitude_bnds', 'longitude_bnds'))
        var = h[name]
        lat, lon = h['latitude'][:], h['longitude'][:]
        # Rows and columns inside the box, one cell of margin each way; the
        # grid runs south to north and -180 to 180, so both are one slice.
        j0 = max(int(np.searchsorted(lat, box[2])) - 1, 0)
        j1 = min(int(np.searchsorted(lat, box[3], side='right')) + 1, lat.size)
        i0 = max(int(np.searchsorted(lon, box[0])) - 1, 0)
        i1 = min(int(np.searchsorted(lon, box[1], side='right')) + 1, lon.size)
        if j1 <= j0 or i1 <= i0:
            raise RuntimeError("Requested box does not intersect the grid.")
        if var.ndim == 3:
            p = np.asarray(h['pressure'][:], dtype='float64')
            hit = np.where(np.abs(p - float(level)) < 1.0)[0]
            if not hit.size:
                return None
            a = var[int(hit[0]), j0:j1, i0:i1]
        else:
            a = var[j0:j1, i0:i1]
        a = np.asarray(a, dtype=np.float32)
        for key in ('_FillValue', 'missing_value'):
            if key in var.attrs:
                a[a == np.float32(np.ravel(var.attrs[key])[0])] = np.nan
        return a, lat[j0:j1].astype(np.float32), lon[i0:i1].astype(np.float32)


def _ukmo_field(name, level=None, fhr=None, quiet=False):
    """One Met Office field, cut to the fetch box -> (float32 field2d, lat2d,
    lon2d) or None. Kept for the process and on disk (the cut, not the file):
    a run's files never change once posted."""
    fhr = int(FHR if fhr is None else fhr)
    ck = (name, level, fhr)
    if ck in _UKMO_FIELDS:
        return _UKMO_FIELDS[ck]
    box = [BOX['west'], BOX['east'], BOX['south'], BOX['north']]
    key = _fc_cache().key(_model_tag(), RUN_DT, 'ukmo',
                          {'name': name, 'level': level, 'fhr': fhr,
                           'box': box}, ext='npz')
    blob = _fc_cache().lookup(key, min_bytes=64)
    out = None
    try:
        got = None
        if blob is not None:
            try:
                z = np.load(io.BytesIO(blob))
                got = (z['a'], z['lat'], z['lon'])
            except Exception:                                  # noqa: BLE001
                got = None
        if got is None:
            def go():
                try:
                    return _ukmo_read(_ukmo_url(name, fhr), level, box)
                except FileNotFoundError:     # not posted: no retry for it
                    return None
            got = _retry(go, 'Met Office AWS', pace=False)
            if got is not None:
                b = io.BytesIO()
                np.savez(b, a=got[0], lat=got[1], lon=got[2])
                _fc_cache().store(key, b.getvalue(), min_bytes=64)
        if got is not None:
            lon2d, lat2d = np.meshgrid(got[2], got[1])
            out = (got[0], lat2d, lon2d)
        elif not quiet:
            lev = '' if level is None else f" at {int(level / 100)} hPa"
            logging.error(f"The {_md()['label']} posted no {name}{lev} "
                          f"for F{fhr:03d}.")
    except Exception as e:                                     # noqa: BLE001
        logging.error(f"{_md()['label']} {name} F{fhr:03d} failed: {e}")
    _UKMO_FIELDS[ck] = out
    return out


def _ukmo_phys(field, lo, hi):
    """_phys, kept in float32: these grids are 2560 x 1920 at full size."""
    if field is None:
        return None
    f = np.asarray(field, dtype=np.float32)
    return np.where(np.isfinite(f) & (f >= lo) & (f <= hi), f,
                    np.float32(np.nan))


def _ukmo_uv(speed, from_deg):
    """Speed and the direction it blows FROM (CF wind_from_direction, true
    north on this regular grid) -> u, v."""
    rad = np.deg2rad(from_deg)
    return (-speed * np.sin(rad)).astype(np.float32), \
           (-speed * np.cos(rad)).astype(np.float32)


def _ukmo_wind(where, level=None):
    """u, v (m/s) off the speed and direction files, or (None, None)."""
    s = _ukmo_field(f'wind_speed_{where}', level, quiet=True)
    d = _ukmo_field(f'wind_direction_{where}', level, quiet=True)
    if s is None or d is None or s[0].shape != d[0].shape:
        return None, None
    return _ukmo_uv(_ukmo_phys(s[0], 0.0, 175.0), d[0])


def fetch_ukmo_upper(level):
    """UKMET isobaric fields of this run at F{FHR}, in the engine's dict --
    one level out of five files, and a sixth (vertical velocity) when a chart
    raises the omega flag. Winds come as speed and direction; the vertical
    motion as w (m/s), turned into omega hydrostatically."""
    md = _md()
    logging.info(f"Fetching {md['label']} isobaric data for {level} Pa "
                 f"(F{FHR:03d})...")
    gh = _ukmo_field('geopotential_height_on_pressure_levels', level)
    if gh is None:
        return None
    hgt, lat2d, lon2d = gh

    def f(name, lo, hi):
        got = _ukmo_field(name, level, quiet=True)
        return None if got is None or got[0].shape != hgt.shape \
            else _ukmo_phys(got[0], lo, hi)
    rh = f('relative_humidity_on_pressure_levels', 0.0, 105.0)
    if rh is None:
        rh = np.full_like(hgt, 50.0)
        logging.warning("    No RH at this level; using a flat 50% placeholder.")
    temp = f('temperature_on_pressure_levels', 150.0, 340.0)
    u, v = _ukmo_wind('on_pressure_levels', level)
    out = {'lat': lat2d, 'lon': lon2d, 'hgt': _ukmo_phys(hgt, -800.0, 35000.0),
           'u': None if u is None else _ukmo_phys(u, -175.0, 175.0),
           'v': None if v is None else _ukmo_phys(v, -175.0, 175.0),
           'temp': temp, 'rh': rh}
    if wm.UA_WANT_OMEGA:
        w = f('wind_vertical_velocity_on_pressure_levels', -50.0, 50.0)
        # omega = -rho g w, rho off the level's own pressure and temperature
        out['omega'] = (None if w is None or temp is None else
                        _ukmo_phys(-(float(level) / (287.05 * temp))
                                   * 9.80665 * w, -50.0, 50.0))
    logging.info(f"✅ {md['label']} {int(level / 100)} hPa fetched "
                 f"({hgt.shape}).")
    return out


def _ukmo_surface(extent):
    t = _ukmo_field('temperature_at_screen_level')
    if t is None:
        return dict(t_k=None, dp_k=None, rh=None, u_ms=None, v_ms=None,
                    p_pa=None, lon2d=None, lat2d=None)

    def f(name):
        got = _ukmo_field(name, quiet=True)
        return None if got is None or got[0].shape != t[0].shape else got[0]
    u, v = _ukmo_wind('at_10m')
    return dict(t_k=t[0], dp_k=f('temperature_of_dew_point_at_screen_level'),
                rh=None, u_ms=u, v_ms=v,
                p_pa=f('pressure_at_mean_sea_level'), lon2d=t[2], lat2d=t[1])


def _ukmo_accum(h0, h1):
    """Precipitation over (h0, h1] -> (mm2d, lat2d, lon2d) or None. The run
    posts no running total, only the bucket that ENDS at each step, so a
    window is the sum of the buckets inside it -- and it has to start and
    end on a posted step to be one."""
    ladder = _ukmo_ladder()
    a, b = int(round(h0)), int(round(h1))
    if (abs(a - h0) > _BND_TOL or abs(b - h1) > _BND_TOL
            or (a and a not in ladder) or b not in ladder):
        logging.error(f"The {_md()['label']} posts a step every hour to hour "
                      f"54, every 3 hours to hour 144 and every 6 after that, "
                      f"so a total covering hour {h0:g} to hour {h1:g} can't "
                      f"be built from it.")
        return None
    total, la, lo = None, None, None
    for s in (h for h in ladder if a < h <= b):
        got = _ukmo_field(f'precipitation_accumulation-PT{_ukmo_bucket(s):02d}H',
                          fhr=s)
        if got is None:
            return None
        if total is None:
            total, la, lo = np.zeros_like(got[0]), got[1], got[2]
        elif got[0].shape != total.shape:
            return None
        total += np.nan_to_num(got[0], nan=0.0)
    if total is None:
        return None
    return np.clip(total * np.float32(1000.0), 0.0, None), la, lo  # m -> mm


# ---------------------- ECMWF open data ------------------------------
def _ecmwf_resolve_run():
    """Find the newest 00z/12z IFS oper cycle whose open-data files exist.
    Posting latency is ~7-9 h, so probe the .index for step 0 newest-first."""
    global RUN_DT
    md = _md()
    now = datetime.now(timezone.utc)
    for back in range(0, 3):
        day = now - timedelta(days=back)
        for hh in sorted(md['cycles'], reverse=True):
            run = day.replace(hour=hh, minute=0, second=0, microsecond=0)
            if run > now - timedelta(hours=md.get('latency_h', 7)):
                continue
            # Any mirror, buckets first (fb_ecmwf_open): the portal alone
            # answers a busy fan with 429s, and a throttled probe here read
            # as "no cycle reachable" for a run that was up everywhere.
            if _ecmwf_posted(run):
                RUN_DT = run
                logging.info(f"{md['label']} cycle: {run:%Y-%m-%d %HZ}")
                return
    raise RuntimeError("No recent ECMWF open-data cycle reachable on any mirror.")


def _ecmwf_posted(run):
    """Is this cycle's step 0 up on ANY open-data mirror? (For an ensemble,
    its own enfo file's.)"""
    try:
        if _md().get('ens_system'):
            import fb_ecmwf_ens
            return fb_ecmwf_ens.posted(run, _md()['ens_system'])
        import fb_ecmwf_open
        return fb_ecmwf_open.posted(run)
    except Exception as e:                                    # noqa: BLE001
        logging.debug(f"ECMWF posting probe failed for {run:%Y%m%d%H}: {e}")
        return False


def _ecmwf_url(run, fhr):
    return (f"{_md()['base']}/{run:%Y%m%d}/{run:%H}z/"
            f"{_md().get('product', 'ifs')}/0p25/oper/"
            f"{run:%Y%m%d%H}0000-{fhr}h-oper-fc.grib2")


def _ecmwf_index_url(url):
    """The open-data index sidecar REPLACES the '.grib2' suffix:
    '...-oper-fc.grib2' -> '...-oper-fc.index'. (The portal used to also
    answer 'url + .index'; that spelling 404s now, which silently broke
    every ECMWF product until 2026-07-15.)"""
    return (url[:-len('.grib2')] if url.endswith('.grib2') else url) + '.index'


def _ecmwf_fetch_grib(run, fhr, selectors):
    """The GRIB messages of step ``fhr`` that match ``selectors`` (dicts
    matched against the open-data index: param / levtype / levelist),
    concatenated into a temp .grib2 the caller unlinks.

    The fetching is fb_ecmwf_open's: cloud mirrors before the throttled
    portal, the ranges side by side on one kept-alive session, and every
    message kept on disk for the cycle's life. This used to be one fresh
    connection per message against data.ecmwf.int, each behind the 1.2 s
    politeness gap -- about 25 a frame -- and with six frame workers at it the
    portal answered 429 to most of them. A frame of an ECMWF fan was 96 s of
    wall clock for 14 s of work (measured 2026-09-19); see that module."""
    import fb_ecmwf_open

    def _go():
        return fb_ecmwf_open.fetch(run, fhr, selectors)
    # One retry, and no politeness gap (it spaces requests to UCAR and
    # NOMADS; a bucket needs none). _structural_400 still stops a step that
    # is not posted from being asked for twice.
    try:
        blob = _go()
    except Exception as e:
        if _structural_400(str(e)):
            raise
        logging.warning(f"ECMWF fetch hiccup ({str(e)[:120]}); retrying in 3s...")
        time.sleep(3)
        blob = _go()
    tf = tempfile.NamedTemporaryFile(suffix='.grib2', delete=False)
    tf.write(blob)
    tf.close()
    return tf.name


def _ecmwf_level_has(fhr, param, lev):
    """Does step ``fhr``'s index list ``param`` on pressure level ``lev``?
    False when the index cannot be read (the caller then asks for the
    fallback too, as it always used to)."""
    try:
        import fb_ecmwf_open
        return any(str(e.get('param')) == param
                   and str(e.get('levtype')) == 'pl'
                   and str(e.get('levelist')) == str(lev)
                   for e in fb_ecmwf_open.index(RUN_DT, fhr))
    except Exception:                                         # noqa: BLE001
        return False


def _ecmwf_ladder():
    """Every step the oper open data posts (see _snap_ecmwf)."""
    return list(range(0, 145, 3)) + list(range(150, 361, 6))


# ---------------------- the next piece, fetched ahead ----------------
# THE PARENT IS IDLE WHILE ITS POOL RENDERS. A fan is built a piece at a time
# (frostbyte_gui's rota, twelve hours to the first piece and two dozen to
# every one after it), and every piece began the same way: frame 0 alone in
# the parent, waiting on the network -- half a
# minute of UCAR cutting three 12-hour windows for a GFS thickness piece --
# with the five other cores idle behind it; then eleven frames through the
# pool in under thirty seconds while the PARENT idled. Measured 2026-09-19: a
# GFS piece whose windows were already on disk took 39 s, not 73, and showed
# its first hour at 17 s, not 45.
#
# So the rota says what the piece after this one will be (FB_FAN_NEXT, an
# --fhr spec) and, once frame 0 has shown what this product reads, a forked
# child asks for the same things over the next window: into the on-disk
# caches and nowhere else (fb_fcst_cache for the THREDDS windows,
# fb_ecmwf_open for ECMWF's messages). The next piece is a new process that
# knows nothing of this; it just finds its replies on disk. A guess that is
# wrong -- the rota re-aimed, a frame failed and the next window shifted --
# costs one unused download and nothing else.
_PREFETCH_PID = None


def _start_next_piece_prefetch(next_spec, command, hour0):
    """Fork the child that fetches the next piece's data. The pid, or None
    when there is nothing to do (no hint, no fork, nothing replayable)."""
    global _PREFETCH_PID
    if not next_spec or not hasattr(os, 'fork') or _PREFETCH_PID:
        return None
    if os.environ.get('FROSTBYTE_APP_PID') == str(os.getpid()):
        return None       # never fork the app itself (an in-process render)
    try:
        hours2 = _preflight_hours(
            _parse_fhr_spec(next_spec, MODELS[MODEL]['max_fhr']), command)
        if POSTED_TO is not None:
            hours2 = [h for h in hours2 if h <= POSTED_TO]
    except Exception:                                         # noqa: BLE001
        return None
    levels = [lv for (m, lv) in _TR_CACHE if m == MODEL]
    hgt_levels = [lv for (m, lv) in _TR_CACHE_HGT
                  if m == MODEL and (MODEL, lv) not in _TR_CACHE]
    # need_bounds series carry no window in their key (the whole posted axis
    # comes down once and is already on disk); the instantaneous ones do.
    series = [k for k in _S2D_CACHE if k[0] == MODEL and not k[3]]
    ec = []
    if _md()['kind'] == 'ecmwf':
        try:
            import fb_ecmwf_open
            ec = list(fb_ecmwf_open.REQUESTS)
        except Exception:                                     # noqa: BLE001
            ec = []
    nm = _nomads_replay_plan()
    if not hours2 or not (levels or hgt_levels or series or ec or nm):
        return None
    sys.stdout.flush()
    sys.stderr.flush()
    try:
        pid = os.fork()
    except OSError:
        return None
    if pid:
        _PREFETCH_PID = pid
        logging.info(f"Fetching the next piece's data (F{hours2[0]:03d}-"
                     f"F{hours2[-1]:03d}) in the background while this one "
                     f"renders.")
        return pid
    code = 0
    try:                                  # ---- the child; never returns ----
        wm._frame_worker_dies_with(os.getppid())
        # Silent: the rota parses this process's output line by line.
        logging.disable(logging.CRITICAL)
        sys.stdout = open(os.devnull, 'w')
        _prefetch_child(hours2, levels, series, ec, hour0, nm,
                        hgt_levels=hgt_levels)
    except BaseException:                                     # noqa: BLE001
        code = 1
    finally:
        os._exit(code)


def _nomads_replay_hour(plan, h):
    """Ask for every recorded request of the active model at hour h (and
    the untagged ones: a plain list of records means every model)."""
    for d, params, box in (plan.get(None, []) + plan.get(_model_tag(), [])):
        fh = int(h) + int(d)
        if fh < 0:
            continue
        try:
            _nomads_grib_blob(_record_params_at(params, fh), fh, box=box)
        except Exception:                                     # noqa: BLE001
            pass


def _prefetch_child(hours2, levels, series, ec, hour0, nm=(), hgt_levels=()):
    global HOURS_SPAN, FHR, VALID_DT, GFS_HOURLY_ON
    # The NOMADS frames first, in hour order: the next piece renders them in
    # that order, and the child has the piece's render time plus 25 s. Each
    # hour is set up the way the renderer's _set_hour does it -- under the
    # Blend the road the GFS base takes is per hour -- and the tier's own
    # requests are asked under the tier, which nothing did before: a Blend
    # piece started with its RRFS cold.
    plan = nm if isinstance(nm, dict) else {None: list(nm)}
    save = (FHR, VALID_DT, GFS_HOURLY_ON)
    try:
        for h in hours2:
            if FHR_UNIT != 'min':
                FHR = int(h)
                VALID_DT = (RUN_DT + timedelta(hours=int(h))) if RUN_DT else None
                GFS_HOURLY_ON = _gfs_hourly_hour(h)
            _nomads_replay_hour(plan, h)
            tier = blend_tier()
            if tier is not None and any(t for t in plan if t):
                try:
                    with _as_tier(tier) as on:
                        if on:
                            _nomads_replay_hour(plan, FHR)
                except Exception:                             # noqa: BLE001
                    pass
    finally:
        FHR, VALID_DT, GFS_HOURLY_ON = save
    if (levels or hgt_levels or series) and len(hours2) > 1 and RUN_DT is not None:
        HOURS_SPAN = (RUN_DT + timedelta(hours=hours2[0]),
                      RUN_DT + timedelta(hours=hours2[-1]))
        _TR_CACHE.clear()
        _TR_CACHE_HGT.clear()
        _S2D_CACHE.clear()
        # This child KNOWS the levels -- frame 0 read them. Said up front,
        # they come down side by side instead of one window at a time.
        if levels:
            _levels_seed(levels)
        for lv in levels:
            try:
                _thredds_load(lv)
            except Exception:                                 # noqa: BLE001
                pass
        if hgt_levels:
            # the thickness lines' levels, heights alone, as frame 0 asked
            wm.UA_WANT_FIELDS = ('hgt',)
            try:
                for lv in hgt_levels:
                    try:
                        _thredds_load(lv)
                    except Exception:                         # noqa: BLE001
                        pass
            finally:
                wm.UA_WANT_FIELDS = None
        _series_prefetch([(list(v), st, vl) for (_m, v, st, _nb, vl) in series])
        for (_m, varnames, st, _nb, vlevel) in series:
            try:
                _thredds_series(list(varnames), need_bounds=False,
                                stride=st, vlevel=vlevel)
            except Exception:                                 # noqa: BLE001
                pass
    if ec:
        import fb_ecmwf_open
        ladder = _ecmwf_ladder()
        i0 = ladder.index(_snap_ecmwf(hour0))
        # what frame 0 asked for, as steps RELATIVE to its own (the rain is
        # differenced against the step before)
        asks = {(ladder.index(f) - i0, json.dumps(sels, sort_keys=True))
                for f, sels in ec if f in ladder}
        for h in hours2:
            i = ladder.index(_snap_ecmwf(h))
            for d, sels in sorted(asks):
                if 0 <= i + d < len(ladder):
                    try:
                        fb_ecmwf_open.fetch(RUN_DT, ladder[i + d],
                                            json.loads(sels))
                    except Exception:                         # noqa: BLE001
                        pass


def _finish_next_piece_prefetch(wait_s=25.0):
    """Give the prefetch child a bounded while to finish what it is asking
    for. Waiting costs the fan nothing: whatever is cut short here is what
    the next piece would sit and fetch itself, first thing, with the pool
    idle. Past the bound the child is left; it dies with this process."""
    global _PREFETCH_PID
    pid, _PREFETCH_PID = _PREFETCH_PID, None
    if not pid:
        return
    end = time.time() + wait_s
    while True:
        try:
            done, _st = os.waitpid(pid, os.WNOHANG)
        except OSError:
            return
        if done or time.time() >= end:
            return
        time.sleep(0.25)


def _no_grib_messages(path):
    """The error for a GRIB reply that decodes to nothing, naming the file."""
    try:
        size = f"{os.path.getsize(path):,} bytes"
    except OSError:
        size = "unreadable"
    return (f"no GRIB messages in {os.path.basename(path)} ({size}) -- the "
            f"download was empty or cut short")


def _pygrib_or_raise():
    """pygrib, for a machine with no eccodes; otherwise say that neither
    GRIB reader is installed rather than naming only the fallback."""
    try:
        import pygrib
    except ImportError:
        raise RuntimeError("cannot read GRIB: neither eccodes nor pygrib is "
                           "installed") from None
    return pygrib


def _read_grib_messages(path):
    """Decode every message in a small GRIB file -> {shortName: (vals2d, lats,
    lons)}. Lat/lon come from eccodes' 'latitudes'/'longitudes' arrays, so this
    works for ANY grid — the ECMWF regular 0.25° lat/lon AND the NAM nest's
    Lambert conformal projection — with no regular-grid assumption. eccodes
    (already a FrostByte dep via meso_wpac.py), or pygrib where eccodes is
    not installed at all."""
    out = {}
    try:
        import eccodes as ec
    except ImportError:
        ec = None
    if ec is not None:
        # MULTI-FIELD MESSAGES. NCEP packs a wind PAIR into a single GRIB2
        # message with two fields in it, and both records then share one byte
        # offset in the .idx -- which is what the CFS's index looks like at
        # every isobaric level (UGRD and VGRD at the same offset, the first of
        # them computed as zero bytes long). eccodes hands back only the FIRST
        # field of such a message unless this is on, so the reply decoded as a
        # u with no v beside it and every upper-air chart died one step later
        # on a None. It is a global eccodes setting, it is idempotent, and for
        # the single-field messages every other model posts it changes
        # nothing: strictly more of the file is read than before.
        ec.codes_grib_multi_support_on()
        with open(path, 'rb') as f:
            while True:
                gid = ec.codes_grib_new_from_file(f)
                if gid is None:
                    break
                try:
                    sn = ec.codes_get(gid, 'shortName')
                    ni = ec.codes_get(gid, 'Ni')
                    nj = ec.codes_get(gid, 'Nj')
                    vals = ec.codes_get_array(gid, 'values').reshape(nj, ni)
                    # GRIB bitmap-missing cells come back as the message's
                    # missingValue (often 9999 or ~1e20) — the NOMADS filter's
                    # subregion crop codes everything outside the requested box
                    # this way. np.isfinite(9999) is TRUE, so without this they
                    # masquerade as real data (e.g. 9999 m/s "winds" rendering
                    # as solid-black pennant stacks). Convert to NaN here.
                    vals = np.asarray(vals, dtype='float64')
                    try:
                        mv = float(ec.codes_get(gid, 'missingValue'))
                        vals[vals == mv] = np.nan
                    except Exception:
                        pass
                    vals[np.abs(vals) > 1e15] = np.nan
                    lats = ec.codes_get_array(gid, 'latitudes').reshape(nj, ni)
                    lons = ec.codes_get_array(gid, 'longitudes').reshape(nj, ni)
                    out[sn] = (vals, lats, lons)
                finally:
                    ec.codes_release(gid)
        if not out:
            # eccodes READ the file and found no messages in it: an empty or
            # cut-off download. pygrib cannot find messages eccodes did not,
            # and the shipped env does not carry it, so falling through to it
            # reported a bad download as "No module named 'pygrib'" -- which
            # reads as a broken install.
            raise RuntimeError(_no_grib_messages(path))
        return out
    pygrib = _pygrib_or_raise()
    with pygrib.open(path) as g:
        for msg in g:
            lats, lons = msg.latlons()
            vals = np.ma.filled(np.ma.masked_invalid(
                np.ma.asarray(msg.values, dtype='float64')), np.nan)
            vals[np.abs(vals) > 1e15] = np.nan
            out[msg.shortName] = (vals, lats, lons)
    return out


def _grib_subset(vals, lats, lons, extent):
    """Cut a lat/lon box out of any decoded GRIB field. Accepts 1-D axes
    (regular grids) or 2-D coordinate arrays (Lambert/other projections),
    and handles 0..360 longitudes (ECMWF open data) by shifting the west
    hemisphere to negative degrees. Returns (vals, lat2d, lon2d)."""
    lats = np.asarray(lats)
    lons = np.asarray(lons)
    if lats.ndim == 1 or lons.ndim == 1:
        lon2d, lat2d = np.meshgrid(np.ravel(lons), np.ravel(lats))
    else:
        lat2d, lon2d = lats, lons
    lo = np.where(lon2d > 180.0, lon2d - 360.0, lon2d)
    # A REGULAR 0..360 grid folded to -180..180 is no longer in order: its
    # columns run 0 -> 180, then -180 -> 0. A box on one side of the seam
    # does not care, but Europe (-25..45) and the whole planet do -- the cut
    # below is a rectangle of columns, and on that grid it took every column
    # between 0 and 360 and handed back a mesh that jumps 360 degrees in the
    # middle. Put the columns back in longitude order first. Curvilinear
    # grids (rows that differ) are left alone; none of them reaches 0 E.
    if lo.ndim == 2 and lo.shape[1] > 1 and np.array_equal(lo[0], lo[-1]):
        order = np.argsort(lo[0], kind='stable')
        if (np.diff(lo[0]) < 0).any():
            vals, lat2d, lo = (np.asarray(vals)[:, order], lat2d[:, order],
                               lo[:, order])
    inbox = ((lo >= extent[0]) & (lo <= extent[1])
             & (lat2d >= extent[2]) & (lat2d <= extent[3]))
    if not inbox.any():
        raise RuntimeError("Requested box does not intersect the GRIB grid.")
    rows = np.where(inbox.any(axis=1))[0]
    cols = np.where(inbox.any(axis=0))[0]
    j0, j1, i0, i1 = rows[0], rows[-1] + 1, cols[0], cols[-1] + 1
    return (vals[j0:j1, i0:i1], lat2d[j0:j1, i0:i1],
            _unwrap_lon(lo[j0:j1, i0:i1], extent))


def _unwrap_lon(lo, extent):
    """Keep a cut that reaches the dateline on ONE side of it.

    The box test above is exact, but the cut is a RECTANGLE of rows and
    columns, and on a curvilinear grid (the RRFS's Alaska domain, a rotated
    lat/lon mesh whose far Aleutians run past 180E) its corners carry points
    the box itself excluded. Folded to -180..180 those corners land at +179
    beside a frame that ends at -180, so the mesh jumps 359 degrees across
    one cell: contours drawn on it wrap the planet, and projecting the filled
    ones throws (cartopy hands back a GeometryCollection the polygon builder
    cannot read). Carrying them as -181 instead puts them just off the west
    edge, where they are, and the mesh stays monotonic.

    Only for a frame that lives in the western hemisphere and touches the
    dateline; every other cut comes back untouched."""
    if extent[1] > 0 or extent[0] > -170.0:
        return lo
    far = lo > 90.0
    return np.where(far, lo - 360.0, lo) if far.any() else lo


def _rh_from_q(q, t_k, p_hpa):
    """RH (%) from specific humidity when a feed lacks 'r'."""
    es = 6.112 * np.exp(17.67 * (t_k - 273.15) / (t_k - 29.65))
    qs = 0.622 * es / np.maximum(p_hpa - 0.378 * es, 1e-3)
    return np.clip(100.0 * q / np.maximum(qs, 1e-10), 0.0, 100.0)


def _rh_from_dewpoint(t_k, td_k):
    """Exact RH (%) from temperature + dewpoint (Bolton 1980). The HRRR
    NOAAPort feed carries isobaric DPT instead of RH, so this recovers the
    real humidity field rather than a placeholder."""
    es = 6.112 * np.exp(17.67 * (t_k - 273.15) / (t_k - 29.65))
    e = 6.112 * np.exp(17.67 * (td_k - 273.15) / (td_k - 29.65))
    return np.clip(100.0 * e / np.maximum(es, 1e-6), 0.0, 105.0)


def fetch_ecmwf_upper(level):
    """ECMWF IFS 0.25\u00b0 open-data isobaric fetch at F{FHR}. Requests gh/t/u/v/r
    (plus q as an RH fallback) for the single level via index byte-ranges."""
    md = _md()
    fhr = _snap_ecmwf(FHR)
    if fhr != FHR:
        logging.warning(f"The ECMWF only posts a forecast every 3 hours out "
                        f"to hour 144 and every 6 hours after that, so hour "
                        f"{FHR} was moved to hour {fhr}.")
    lev = str(int(level / 100))
    logging.info(f"Fetching {md['label']} isobaric data for {level} Pa (F{fhr:03d})...")
    path = None
    try:
        # q is the RH fallback and nothing else: it is asked for only when
        # the index says this level has no 'r' (about a megabyte a level
        # saved on a line where a thickness fan is 1.4 GB of messages).
        want = ['gh', 't', 'u', 'v', 'r']
        if not _ecmwf_level_has(fhr, 'r', lev):
            want.append('q')
        sels = [dict(param=p, levtype='pl', levelist=lev) for p in want]
        path = _ecmwf_fetch_grib(RUN_DT, fhr, sels)
        msgs = _read_grib_messages(path)
        if 'gh' not in msgs:
            logging.error("ECMWF reply missing geopotential height.")
            return None
        extent = [BOX['west'], BOX['east'], BOX['south'], BOX['north']]
        hgt, lat2d, lon2d = _grib_subset(*msgs['gh'], extent)

        def sub(name):
            if name not in msgs:
                return None
            return _grib_subset(*msgs[name], extent)[0]

        temp = sub('t')
        rh = sub('r')
        if rh is None and 'q' in msgs and temp is not None:
            rh = _rh_from_q(sub('q'), temp, float(lev))
            logging.info("    RH derived from specific humidity (no 'r' in feed).")
        logging.info(f"\u2705 {md['label']} {lev} hPa fetched ({hgt.shape}).")
        return {'lat': lat2d, 'lon': lon2d, 'hgt': hgt,
                'u': sub('u'), 'v': sub('v'), 'temp': temp, 'rh': rh}
    except Exception as e:
        logging.error(f"{md['label']} fetch failed at {level} Pa: {e}")
        return None
    finally:
        if path:
            try:
                os.unlink(path)
            except OSError:
                pass


def _ecmwf_surface(extent):
    """ECMWF open-data surface fields (msl, 2t, 2d, 10u, 10v)."""
    fhr = _snap_ecmwf(FHR)
    sels = [dict(param=p, levtype='sfc')
            for p in ('msl', '2t', '2d', '10u', '10v')]
    path = _ecmwf_fetch_grib(RUN_DT, fhr, sels)
    try:
        msgs = _read_grib_messages(path)

        def sub(name):
            if name not in msgs:
                return None
            return _grib_subset(*msgs[name], extent)[0]

        t_k = sub('2t')
        _, lat2d, lon2d = _grib_subset(*msgs['msl'], extent)
        return dict(t_k=t_k, dp_k=sub('2d'), rh=None,
                    u_ms=sub('10u'), v_ms=sub('10v'), p_pa=sub('msl'),
                    lon2d=lon2d, lat2d=lat2d)
    finally:
        try:
            os.unlink(path)
        except OSError:
            pass


# ---------------------- THREDDS surface ------------------------------
def _find_var(available, options):
    for opt in options:
        if opt in available:
            return opt
    return None


# The fields the THREDDS surface charts read: the name each feed spells
# them under, and the height each sits at. NCSS pins the height axis -- without
# the pin the 10/80 m wind reply interleaves both heights into the time axis
# (see _thredds_series). The MSLP has no height axis at all.
_SFC_SERIES = (
    ('t_k', ['Temperature_height_above_ground'], 2.0),
    ('dp_k', ['Dewpoint_temperature_height_above_ground'], 2.0),
    ('rh', ['Relative_humidity_height_above_ground'], 2.0),
    ('u_ms', ['u-component_of_wind_height_above_ground'], 10.0),
    ('v_ms', ['v-component_of_wind_height_above_ground'], 10.0),
    ('p_pa', ['Pressure_reduced_to_MSL_msl', 'MSLP_Eta_model_reduction_msl',
              'MSLP_MAPS_System_Reduction_msl'], None),
)
_SFC_CHECKED = set()    # catalogs whose variable list was re-read for this set


def _thredds_surface(extent):
    """Surface fields off the active THREDDS run at VALID_DT -- 2 m T/Td/RH,
    10 m wind, MSLP -- each read as a WINDOWED SERIES through _thredds_series.

    This was one NCSS request a frame for the whole CONUS BOX at the model's
    native mesh: no stride, no window, no disk cache -- the one surface fetch
    in this file still built that way. On the HRRR that request is 40 MB and
    UCAR takes ~48 s to cut it (measured 2026-10-01), paid again by every
    frame worker, so a sector fan lit one square every few minutes and the
    Charts page read as "won't load" (Evan, same day). The same six fields
    for one hour of the sector box at the model stride are 1.6 MB and 1.4 s;
    one variable's whole 18-hour window is 2 MB and 3.5 s, pulled once per
    piece, kept on disk and sliced by every frame after -- the road the rest
    of this file's instantaneous fields already ride. The display regrid is
    0.1 deg (_surface_to_display), so the stride loses nothing that was ever
    drawn. The windows come down side by side (_series_prefetch), and the
    next piece's child replays them while this one renders.

    Candidate-name lists absorb the GFS/NAM/HRRR MSLP naming differences. A
    field the feed does not post (the HRRR has no 2 m RH) is None, as
    before; an hour the run does not reach raises the same 'skipping frame'
    error a time-snapped reply used to."""
    md = _md()
    names = _ds_variables()
    cat = _active_catalog()
    if (cat not in _SFC_CHECKED
            and any(_find_var(names, c) is None for _k, c, _v in _SFC_SERIES)):
        # Once per catalog per process: a kept list is re-read when it lacks
        # a name (a cycle still posting grows variables) -- but not once a
        # frame in every worker for a field this feed will never carry.
        names = _ds_variables(fresh=True)
        _SFC_CHECKED.add(cat)
    present = [(k, c, v) for k, c, v in _SFC_SERIES if _find_var(names, c)]
    _series_prefetch([(c, None, v) for _k, c, v in present])
    out = {k: None for k, _c, _v in _SFC_SERIES}
    out.update(lon2d=None, lat2d=None)
    actual = None
    for key, cands, vlevel in present:
        entry = _thredds_series(cands, need_bounds=False, vlevel=vlevel)
        if entry is None or not entry['times']:
            continue
        i = 0
        if VALID_DT is not None:
            diffs = [abs((t - VALID_DT).total_seconds()) for t in entry['times']]
            i = int(np.argmin(diffs))
            if diffs[i] > 5400:
                # The run does not reach this hour: refuse to render another
                # hour's data under the requested F-label (same skip rule as
                # the upper-air path in fetch_thredds_upper).
                if key == 't_k':
                    raise RuntimeError(
                        f"F{FHR:03d} (valid {VALID_DT:%d %b %HZ}) is not in "
                        f"this run — the server returned "
                        f"{entry['times'][i]:%d %b %HZ}; skipping frame")
                continue
        if actual is None:
            actual = entry['times'][i]
            logging.info(f"    {md['label']} surface fields valid "
                         f"{actual:%Y-%m-%d %HZ}.")
        out[key] = np.asarray(
            entry['fields'][min(i, entry['fields'].shape[0] - 1)],
            dtype='float64')
        if out['lat2d'] is None:
            out['lat2d'], out['lon2d'] = entry['lat2d'], entry['lon2d']
    return out


# ====================================================================
# 3. SURFACE PIPELINE  (shared post-processing + FROSTBYTE renderer,
#    ported from weather_maps_wpac.run_mslp for the CONUS box)
# ====================================================================
def _phys(field, lo, hi):
    """NaN anything outside a physically possible range. Last line of defense
    against coded-missing values or unit mix-ups reaching the plot (a 9999
    that slipped past decode would otherwise render as, e.g., a 19,000-kt
    wind barb — the solid-black sawtooth artifacts)."""
    if field is None:
        return None
    f = np.asarray(field, dtype='float64')
    return np.where(np.isfinite(f) & (f >= lo) & (f <= hi), f, np.nan)


def _surface_to_display(raw, extent):
    """Units + 0.1\u00b0 display regrid, mirroring the regional adapters so the
    surface chart matches the upper-air charts for smoothing/barb density."""
    t_k, dp_k, rh = raw['t_k'], raw['dp_k'], raw['rh']
    t_k = _phys(t_k, 180.0, 340.0)
    dp_k = _phys(dp_k, 150.0, 320.0)
    rh = _phys(rh, 0.0, 105.0)
    u_ms = _phys(raw['u_ms'], -125.0, 125.0)
    v_ms = _phys(raw['v_ms'], -125.0, 125.0)
    p_pa = _phys(raw['p_pa'], 87000.0, 109000.0)
    if dp_k is None:
        rh = raw['rh'] if rh is not None else np.full_like(t_k, 60.0)
        dp_c = wm.compute_dewpoint(t_k, rh)
        dp_f = dp_c * 9.0 / 5.0 + 32.0
    else:
        dp_f = (dp_k - 273.15) * 9.0 / 5.0 + 32.0
    temp_f = (t_k - 273.15) * 9.0 / 5.0 + 32.0
    u_kt = u_ms * 1.94384
    v_kt = v_ms * 1.94384
    mslp = None if p_pa is None else p_pa / 100.0     # the NBM posts none

    # The half-degree pad is CLAMPED at the antimeridian: on the Alaska
    # frame, whose west edge IS -180, a grid starting at -180.5 makes every
    # filled contour a polygon that wraps the planet, and projecting one
    # throws (cartopy hands back a GeometryCollection). The pad exists so
    # contours do not stop short of the frame; there is nothing past -180 to
    # reach for.
    grid_lon = np.arange(max(-180.0, extent[0] - 0.5),
                         min(180.0, extent[1] + 0.5), 0.1)
    grid_lat = np.arange(extent[2] - 0.5, extent[3] + 0.5, 0.1)
    grid_x, grid_y = np.meshgrid(grid_lon, grid_lat)
    pts = np.column_stack((raw['lon2d'].ravel(), raw['lat2d'].ravel()))

    # --- Coverage mask: regional models (HRRR, NAM nest) don't span the full
    # display box, and the NOMADS filter pads its subregion rectangle with
    # coded-missing cells. Coverage therefore counts only source points that
    # carry a VALID temperature (coded-missing/garbage cells are not
    # coverage), and the resulting mask is eroded a few cells so thin ribbons
    # of junk hugging a Lambert domain boundary can't survive at the edge.
    from scipy.spatial import cKDTree
    from scipy.ndimage import binary_erosion
    okpts = np.isfinite(pts).all(axis=1) & np.isfinite(
        np.asarray(t_k, dtype='float64').ravel())
    tree = cKDTree(pts[okpts])
    dist, _ = tree.query(np.column_stack((grid_x.ravel(), grid_y.ravel())), k=1)
    # THE RADIUS HAS TO CLEAR THE SOURCE GRID'S OWN SPACING. A fixed 0.4 deg
    # is wider than every model this started with (the quarter-degree globals
    # and the kilometer-scale CAMs), but on a grid spaced 1 deg -- the CFS --
    # the farthest a display cell can sit from its nearest source point is
    # 0.71 deg, so two thirds of the frame fell outside the mask and the
    # surface chart came out as a lattice of discs with gaps between them and
    # no continuous field for the isobars to follow. Half the diagonal of the
    # source mesh is the distance that has to be reachable; 0.75 of the
    # spacing clears it with a margin, and the 0.4 floor keeps every finer
    # model exactly where it was.
    if okpts.sum() > 1:
        near, _ = tree.query(pts[okpts], k=2)
        step = float(np.median(near[:, 1]))
    else:
        step = 0.25
    cover = (dist <= max(0.4, step * 0.75)).reshape(grid_x.shape)
    # ...and the erosion is in 0.1 deg display cells, so on a coarse source
    # it must not eat more than the mask just gained.
    cover = binary_erosion(cover, iterations=2 if step <= 0.5 else 1,
                           border_value=0)

    def regrid(field, sigma=1.0):
        vals = np.asarray(field, dtype='float64').ravel()
        good = okpts & np.isfinite(vals)
        res = griddata(pts[good], vals[good], (grid_x, grid_y), method='linear')
        nanmask = np.isnan(res)
        if nanmask.any():
            res[nanmask] = griddata(pts[good], vals[good],
                                    (grid_x[nanmask], grid_y[nanmask]),
                                    method='nearest')
        res = gaussian_filter(res, sigma=sigma)
        res[~cover] = np.nan
        return res

    return (grid_y, grid_x, regrid(temp_f), regrid(dp_f),
            regrid(u_kt), regrid(v_kt),
            None if mslp is None else regrid(mslp, 2.0), cover)


def run_mslp():
    """CONUS surface FORECAST: MSLP isobars, temperature fill, 10 m barbs —
    FROSTBYTE glass theme. Dewpoint lives on its own chart (surfdew), so no Td
    contours here. The WPC fronts / pressure-center overlays are analysis
    products and absent at forecast valid times; the H/L stamps are the
    model's own, found in the MSLP field under the closed-isobar rule."""
    md = _md()
    extent = list(wm.EXTENT)
    logging.info(f"CONUS surface forecast ({md['label']}, F{FHR:03d})...")
    try:
        raw = {'thredds': _thredds_surface,
               'nomads_filter': _nomads_surface,
               'ecmwf': _ecmwf_surface,
               'icon': _icon_surface,
               'msc': _msc_surface,
               'ukmo': _ukmo_surface}[md['kind']](extent)
    except Exception as e:
        msg = str(e)
        if 'does not intersect' in msg:
            logging.error(f"F{FHR:03d} is beyond this cycle's posted "
                          f"range{_beyond_run_hint(msg)}; no surface map.")
        else:
            logging.error(f"Surface fetch failed: {msg}")
        return
    if raw.get('t_k') is None or (raw.get('p_pa') is None
                                  and not md.get('surface_only')):
        logging.error("No surface data; aborting surface map.")
        return
    (grid_y, grid_x, g_temp, g_dp, g_u, g_v, g_p,
     g_cover) = _surface_to_display(raw, extent)
    (g_temp, g_dp, g_u, g_v, g_p) = blend_surface_over(
        extent, (g_temp, g_dp, g_u, g_v, g_p))
    run_date = VALID_DT or datetime.now(timezone.utc)

    # Room under the map for the surface key, same band the analysis plate
    # reserves (wm.key_plate) — the two products are read side by side. Four
    # layer entries fill one row; the synthetic fronts' four more take a second.
    _key_rows = 2 if DRAW_FRONTS else 1
    fig_size, map_rect = wm.key_plate(extent, rect=(0.085, 0.16, 0.855, 0.75),
                                      rows=_key_rows)
    fig = plt.figure(figsize=fig_size, facecolor=wm.FIG_BG_COLOR)
    ax = fig.add_axes(map_rect, projection=ccrs.PlateCarree())
    ax.set_extent(extent, crs=ccrs.PlateCarree())

    # Surface-analysis boundary theme: cyan-over-black, heavier than the shared
    # dotted default, so the geography survives the temperature fill (see
    # wm.draw_geo_cyan). Matches the CONUS + regional surface analyses.
    wm.draw_geo_cyan(ax)

    gl = ax.gridlines(draw_labels=True, linewidth=1.0, color=wm.GRIDLINE_COLOR,
                      alpha=0.4, linestyle='--')
    gl.top_labels = False
    gl.right_labels = False
    gl.xlabel_style = wm.LABEL_STYLE
    gl.ylabel_style = wm.LABEL_STYLE

    _tray = wm.add_map_glass_tray(fig, ax, extent=extent)

    temp_cmap = wm.get_ga_temp_cmap()
    norm = mcolors.Normalize(vmin=-40.0, vmax=120.0)
    cf_temp = ax.contourf(grid_x, grid_y, g_temp, levels=np.arange(-40, 121, 2.0),
                          cmap=temp_cmap, norm=norm, transform=ccrs.PlateCarree(),
                          extend='both', alpha=0.85, zorder=1.5)

    if g_p is not None:
        wm.draw_isobars(ax, grid_x, grid_y, g_p, np.arange(940, 1064, 4),
                        fmt='%d mb')
    # THE HIGHS AND LOWS, out of the field the isobars were just drawn from.
    # This chart had none at all: WPC's hand-analyzed centers stop at analysis
    # time, and nothing took their place at a forecast hour -- so when the
    # surface charts took the thickness chart's rule (6771a0b) there was no
    # stamp here for the rule to land on, and the one surface chart a reader
    # steps through day by day stayed bare (Evan, 2026-09-19: "nothings
    # here"). draw_isobars has left its note on the axes, so the finder runs
    # that rule: a stamp only inside a closed DRAWN isobar, on the contoured
    # surface's own extremum, never on high ground. Before the cities, which
    # move their names off a stamp.
    if g_p is not None:
        wm.mark_pressure_centers(ax, grid_x, grid_y, g_p, extent=extent)
    wm.draw_labeled_isotherms(ax, grid_x, grid_y, g_temp, temp_cmap, norm, interval=5)

    # The surface analysis's barb count on every frame, whatever its width:
    # twice the thickness chart's (wm.surface_barb_skip), about 34 across. A
    # fixed 1.3 deg spacing put ninety barbs across the whole-country
    # overview, and 45 across on every frame buried the isobars (Evan,
    # 2026-09-27).
    skip = wm.surface_barb_skip(grid_x, extent)
    wm.barb_style(ax.barbs(grid_x[::skip, ::skip], grid_y[::skip, ::skip],
                           g_u[::skip, ::skip], g_v[::skip, ::skip],
                           transform=ccrs.PlateCarree(), length=wm.BARB_LEN, linewidth=wm.BARB_LW, color='black', zorder=2.5), 'black')

    wm.draw_major_cities(ax)

    fronts = (_overlay_synth_fronts(ax, extent, g_p, cover=g_cover)
              if DRAW_FRONTS and g_p is not None else [])

    # Gridded temperature values over the fill, opt-in (--temp-stamps / the
    # GUI's Temps switch). LAST of the in-map furniture, and that is the whole
    # contract: a stamp drops itself where a label or a dot already is, so
    # everything it has to miss has to be on the axes before it runs.
    if wm.DRAW_TEMP_STAMPS and g_temp is not None:
        # MEASURED first, model second. The METAR numbers claim their slots,
        # then the lattice fills whatever is left -- which over land is the
        # gaps between stations and over water is everything. Guarded to F000
        # for the same reason the assimilation is: an ob is valid NOW, and
        # stamping this hour's temperature on a chart valid in two days would
        # be a lie told in the most convincing possible place.
        # The ramp comes off the FILL ITSELF rather than being rebuilt here:
        # every number is coloured by its own value, and reading cf_temp's own
        # cmap/norm is the only way that cannot drift from what was drawn.
        _ink = dict(cmap=getattr(cf_temp, 'cmap', None),
                    norm=getattr(cf_temp, 'norm', None))
        if FHR <= 0:
            wm.stamp_metar_temperatures(ax, extent=extent, **_ink)
        else:
            # Said out loud, the way the WPC fronts and pressure centers say
            # it: half of this overlay is deliberately inert on a forecast
            # frame, and the chart still comes back covered in numbers, so
            # nothing on it would tell you the measured half was dropped.
            logging.info(f"METAR temperature stamps skipped at F{FHR:03d}: an "
                         f"ob is valid at analysis time. The model lattice is "
                         f"stamped instead.")
        wm.stamp_temperatures(ax, grid_x, grid_y, g_temp, extent=extent, **_ink)

    # Every layer on the map gets its entry, not only the isobars: the H/L
    # stamps, the isotherms hued off this fill, the barbs (wm.KeyGlyph).
    handles = ([wm.isobar_key(4)] if g_p is not None else []) \
        + wm.surface_layer_keys(cf_temp, centers=g_p is not None)
    if fronts:
        FRONT_LEGEND = {'cold': ('blue', 'Cold Front (synth)'),
                        'warm': ('red', 'Warm Front (synth)'),
                        'stationary': ('magenta', 'Stationary (synth)'),
                        'occluded': ('purple', 'Occluded (synth)')}
        for kind in ('cold', 'warm', 'stationary', 'occluded'):
            if any(k == kind for k, _, _ in fronts):
                col, lab = FRONT_LEGEND[kind]
                handles.append(mlines.Line2D(
                    [], [], color=col, linewidth=2.5, label=lab,
                    path_effects=[pe.Stroke(linewidth=4.0, foreground='black'),
                                  pe.Normal()]))
    # Banner chip: the model INIT cycle. The sub-bar carries the VALID time, so
    # the run behind the forecast is the official clock that isn't shown yet.
    _banner_run_stamp()
    wm.draw_glass_map_header(
        fig, f"CONUS Surface F{FHR:03d} Forecast \u2014 "
             f"{'MSLP, ' if g_p is not None else ''}Temperature & Winds "
             f"({_label()})",
        # "valid" LEADS the time rather than trailing it: the header expands
        # the stamp into weekday + Z + local clock (fb_valid_time), and a
        # qualifier tacked on the far end of that would sit three fields away
        # from the time it qualifies.
        "valid " + run_date.strftime('%d %B %Y %H:%MZ'), x0=map_rect[0],
        width=map_rect[2], tray=_tray, badge_text="FROSTBYTE", ax=ax)

    # The key goes in the band under the map \u2014 after the header, which is the
    # last thing that can move the map's bottom edge.
    wm.draw_key_band(fig, ax, handles, "Surface Forecast", fontsize=10,
                     rows=_key_rows)

    wm.add_clean_colorbar(fig, ax, cf_temp, 'Surface Temperature (\u00b0F)')

    os.makedirs(wm.OUTPUT_DIR, exist_ok=True)
    out_path = os.path.join(
        wm.OUTPUT_DIR,
        wm.sector_filename(
            f"fcst_{MODEL}_mslp_temp_f{FHR:03d}_{run_date.strftime('%Y%m%d_%H%M')}.png"))
    if draw_dynamic_background:
        draw_dynamic_background(fig, panels=None)
    plt.savefig(out_path, dpi=wm.FIG_DPI, facecolor=fig.get_facecolor())
    plt.close(fig)
    fb_softfail.attach(out_path)   # not saved through wm.save_map_buf
    if callable(wm.POST_SAVE_HOOK):
        try:
            wm.POST_SAVE_HOOK(out_path)   # --sector side-crop parity
        except Exception as _e:
            logging.warning(f"POST_SAVE_HOOK failed on {out_path}: {_e}")
    logging.info(f"\u2705 Generated {os.path.basename(out_path)}")
    print(f"\u2705 Saved: {out_path}", flush=True)


def _fcst_surface_fields(product_label):
    """Fetch + display-regrid the model's 2 m surface fields for the surface
    products (RH / dewpoint), sharing the MSLP surface path so it works for every
    forecast model (GFS/NAM/HRRR/ECMWF) at any valid hour. Returns
    (grid_y, grid_x, temp_f, dp_f, u_kt, v_kt, mslp, run_date) on the display
    grid, or None if the fetch fails or F-hr is beyond the posted range."""
    md = _md()
    extent = list(wm.EXTENT)
    logging.info(f"CONUS surface {product_label} forecast ({md['label']}, F{FHR:03d})...")
    try:
        raw = {'thredds': _thredds_surface,
               'nomads_filter': _nomads_surface,
               'ecmwf': _ecmwf_surface,
               'icon': _icon_surface,
               'msc': _msc_surface,
               'ukmo': _ukmo_surface}[md['kind']](extent)
    except Exception as e:
        msg = str(e)
        if 'does not intersect' in msg:
            logging.error(f"F{FHR:03d} is beyond this cycle's posted "
                          f"range{_beyond_run_hint(msg)}; no surface {product_label} map.")
        else:
            logging.error(f"Surface {product_label} fetch failed: {msg}")
        return None
    if raw.get('t_k') is None:
        logging.error(f"No surface data; aborting surface {product_label} map.")
        return None
    if raw.get('dp_k') is None and raw.get('rh') is None:
        # Every caller of THIS function charts 2 m moisture (dewpoint, RH, the
        # heat index). _surface_to_display stands a flat 60 % in for a missing
        # field so the MSLP chart, which draws none of it, can still be made;
        # here that placeholder would BE the chart.
        logging.error(f"The {md['label']} posts no 2 m dewpoint or humidity, "
                      f"so there is no surface {product_label} chart from it "
                      f"— its temperature, pressure and wind are on the "
                      f"surface forecast (MSLP) chart.")
        return None
    (grid_y, grid_x, g_temp, g_dp, g_u, g_v, g_p,
     g_cover) = _surface_to_display(raw, extent)
    (g_temp, g_dp, g_u, g_v, g_p) = blend_surface_over(
        extent, (g_temp, g_dp, g_u, g_v, g_p))
    run_date = VALID_DT or datetime.now(timezone.utc)
    return grid_y, grid_x, g_temp, g_dp, g_u, g_v, g_p, run_date


def _fcst_save_surface(buf, tag, run_date):
    """Write a surface-product buffer with the fcst filename convention + hook."""
    if not buf:
        return
    os.makedirs(wm.OUTPUT_DIR, exist_ok=True)
    out_path = os.path.join(
        wm.OUTPUT_DIR,
        wm.sector_filename(
            f"fcst_{MODEL}_{tag}_f{FHR:03d}_{run_date.strftime('%Y%m%d_%H%M')}.png"))
    with open(out_path, 'wb') as f:
        f.write(buf.getbuffer())
    fb_softfail.attach(out_path)   # not saved through wm.save_map_buf
    if callable(wm.POST_SAVE_HOOK):
        try:
            wm.POST_SAVE_HOOK(out_path)   # --sector side-crop parity
        except Exception as _e:
            logging.warning(f"POST_SAVE_HOOK failed on {out_path}: {_e}")
    logging.info(f"\u2705 Generated {os.path.basename(out_path)}")
    print(f"\u2705 Saved: {out_path}", flush=True)


def run_surfrh():
    """CONUS surface 2 m RH FORECAST \u2014 RH fill (from the model's 2 m T + Td) with
    MSLP isobars and 10 m barbs. HRRR carries 2 m DPT so its RH is exact."""
    fields = _fcst_surface_fields('RH')
    if fields is None:
        return
    grid_y, grid_x, g_temp, g_dp, g_u, g_v, g_p, run_date = fields
    buf = wm.render_surface_rh(grid_x, grid_y, g_temp, g_dp, g_u, g_v, g_p,
                               run_date, _title('Surface 2 m Relative Humidity'))
    _fcst_save_surface(buf, 'surfrh', run_date)


def run_surfdew():
    """CONUS surface 2 m DEWPOINT FORECAST \u2014 Td fill (the model's 2 m dewpoint)
    with MSLP isobars and 10 m barbs, sharing the MSLP surface path."""
    fields = _fcst_surface_fields('dewpoint')
    if fields is None:
        return
    grid_y, grid_x, g_temp, g_dp, g_u, g_v, g_p, run_date = fields
    buf = wm.render_surface_dewpoint(grid_x, grid_y, g_temp, g_dp, g_u, g_v, g_p,
                                     run_date, _title('Surface 2 m Dewpoint'))
    _fcst_save_surface(buf, 'surfdew', run_date)


def run_apptemp():
    """CONUS WIND CHILL / HEAT INDEX FORECAST: the model's 2 m T, Td and 10 m
    wind through wm.apparent_temperature_f, on the MSLP surface path."""
    fields = _fcst_surface_fields('apparent temperature')
    if fields is None:
        return
    grid_y, grid_x, g_temp, g_dp, g_u, g_v, g_p, run_date = fields
    buf = wm.render_apparent_temp(grid_x, grid_y, g_temp, g_dp, g_u, g_v, g_p,
                                     run_date, _title('Wind Chill / Heat Index'))
    _fcst_save_surface(buf, 'apptemp', run_date)


# ====================================================================
# 3b. SYNTHESIZED SURFACE FRONTS  (all models, any forecast hour)
# ====================================================================
# WPC's drawn fronts are analysis products and don't exist at forecast valid
# times, so fronts here are LOCATED ALGORITHMICALLY from the model's own
# fields, Hewson (1998)-style:
#
#   * locate:   fronts live where the 850 hPa theta-e gradient is strong and
#               the Thermal Front Parameter TFP = -grad|grad(theta_e)| . n
#               crosses zero (the warm edge of the baroclinic zone). 850 is
#               used because surface fronts are LOW-LEVEL baroclinic features;
#               the 300 mb jet / 500 mb shortwaves are their upper-level
#               signatures, not their position.
#   * classify: 850 theta-e advection by the full 850 flow, -V.grad(theta_e).
#               Cold advection along the line -> cold front; warm advection ->
#               warm front; near-zero -> stationary; mixed-sign segments
#               wrapped close to a closed MSLP low -> occluded.
#               The FULL advection and not the front-normal component, which
#               these lines claimed for a year and the code never computed.
#               Measured, when the discrepancy was found: against this hour's
#               coded bulletin the total reproduces the analyst's label on
#               13 of 25 cold/warm/stationary fronts (6 of 10 cold fronts) and
#               the front-normal component on 10 of 25 (1 of 10 cold fronts,
#               seven of them collapsing to stationary) -- because along the
#               analysts' own lines the normal component runs a median
#               +0.003 K/hr against the total's -0.513. The normal component
#               is the more physical quantity and the worse classifier at this
#               resolution: the TFP line is located on TEMPERATURE and the
#               advection read on theta-e, so the two are tilted a few degrees
#               apart and the normal of the drawn line is not the normal of
#               the theta-e gradient. FRONT_ADV_SPLIT is calibrated on the
#               total; moving to the normal would need its own calibration.
#
# Every backend already fetches 850 hgt/T/RH/u/v for the upper-air products,
# so this costs one extra 850 fetch per frame (free after the first frame of
# an animation thanks to the range cache).
# THE NUMBERS BELOW WERE CALIBRATED, NOT GUESSED. On 9 Sep 2026 the detector
# was run on the GFS 06Z analysis over the whole northern hemisphere and
# scored against the WPC/OPC/NHC coded surface bulletin for the same hour
# (53 analysed fronts, troughs excluded; "reached" = an analysed front with a
# detected one within two degrees). The old design -- a theta-e locator gated
# on an absolute theta-e gradient of 6 K/100km -- kept 11 fronts at 45%
# precision and reached 5 of the 53. Along the analysts' own lines the
# smoothed theta-e gradient is a median 2.2 K/100km on cold fronts and 2.7
# on warm; 6 is the background 95th percentile. Cold dry air never gets
# there at all, which is why the Southern Ocean produced nothing in
# September. The findings that set the design:
#
#   * The LOCATOR was never the problem. The fronts the old gates kept sat
#     0.4-1.4 deg from the analysts' lines. A zero of the thermal front
#     parameter on smoothed 850 TEMPERATURE reaches more analysed fronts
#     than one on theta-e (18 vs 10 at the same precision), and the T
#     gradient is the better keep-gate of the two: theta-e conflates the
#     moisture field, which is strong where fronts are not (the subtropics)
#     and weak where they are (the Southern Ocean).
#   * The discriminator the analysts actually use is the WIND SHIFT. A zero
#     of the TFP exists at every local gradient maximum -- sea-ice edges,
#     the Greenland coast, terrain -- and analysts draw only the ones with
#     a cyclonic shift across them. Cyclonic 850 relative vorticity along
#     the line separates the two populations cleanly (median +1.8 on
#     analysed fronts, -0.3 on the rest, 1e-5/s), and no other quantity
#     tried did: not latitude (the false ones run 12N-79N), not gradient
#     strength (the false ones are STRONGER), not the MSLP Laplacian.
#   * The false candidates are LONG (median 1900 km against 940 for the
#     real ones), so the old "strongest gradient x length" ranking kept the
#     junk preferentially: its top ten reached ONE analysed front at 10%
#     precision. Vorticity x sqrt(length) reaches five at 50%.
#   * The old cold/warm split of 0.35 K/hr sat above the cold-front median
#     advection (-0.26), and read three real cold fronts as stationary at
#     -0.20 and -0.23.
#
# Net, on the calibration day: 33 fronts kept at 33% precision reaching 11
# of 53, against 11 at 45% reaching 5 -- twice the analysts' fronts found,
# and the ones found now split, classified and ORIENTED (see _locate_fronts).
FRONT_TGRAD_ZONE = 1.0    # K/100km: 850 T gradient (smoothed) that marks a
                          # candidate baroclinic zone for the TFP contour
FRONT_TGRAD_KEEP = 1.0    # K/100km: segment-mean T gradient needed to keep it
FRONT_TGRAD_JUNK = 12.0   # K/100km: post-smoothing gradients above this are
                          # terrain / coverage-edge artifacts, not fronts
FRONT_VORT_MIN = 1.0      # 1e-5/s: segment-mean CYCLONIC 850 relative
                          # vorticity -- the wind shift the analysts require.
                          # Signed by hemisphere, so cyclonic is positive
                          # both sides of the equator
FRONT_STAT_EXTRA = 0.5    # K/100km: a stationary front must beat KEEP by this
                          # (a still-strong baroclinic zone, or it is not a
                          # front but a weak boundary)
FRONT_ADV_SPLIT = 0.15    # K/hr: |theta-e advection| separating cold / warm
FRONT_SPLIT_MIN_KM = 300.0  # a piece of a front shorter than this after the
                          # advection sign change is a wobble, not a front of
                          # the other kind, and is folded into its neighbour
FRONT_MAX_STRAIGHT = 0.985  # chord/path ratio ceiling for long fronts: real
                            # fronts meander, so a razor-straight long line is
                            # an interpolation-streak artifact, not weather
FRONT_MIN_OPEN = 0.25     # chord/path FLOOR -- the other end of the ratio
                          # FRONT_MAX_STRAIGHT bounds from above, and the
                          # ceiling alone is why this chart drew CIRCLES.
                          # contourpy returns a CLOSED loop (first vertex is
                          # literally the last) wherever the TFP zero line
                          # encircles a thermal lobe, and a ring's chord/path
                          # is 0.0, which is not > 0.985, so the one gate whose
                          # job is implausible geometry waved it through. A
                          # ring is not a front: the same air lies outside it
                          # the whole way round, so it separates nothing -- and
                          # it has no direction of travel for oriented() to
                          # read, which is how a circle front is also a
                          # backwards front. Tested on the emitted PIECE and
                          # not on the traced contour, because one zero line
                          # round a cyclone IS legitimately a closed horseshoe
                          # and pieces_by_advection is what cuts it into a cold
                          # half and a warm half.
                          # A JUDGMENT CALL standing on two measurements, both
                          # on the 14 Sep 2026 06Z analysis. The coded
                          # bulletin's own lines never come near it: the
                          # lowest chord/path an analyst drew that day is
                          # 0.777 (p05 0.829, median 0.975), three times this
                          # floor. And the detector's own pieces fall in two
                          # populations with nothing between them -- 0.018,
                          # 0.021, 0.031, 0.033, 0.184, then 0.299, 0.357 --
                          # so 0.25 sits in the empty space.
FRONT_LOW_ANCHOR_KM = 1250.0  # km from a closed MSLP low within which one END
                          # of a front has to fall. An analyst draws fronts as
                          # the boundaries of a CYCLONE's air masses; a line
                          # that begins and ends with no low near either end is
                          # a standing boundary -- a coastline, a heat trough,
                          # the SPCZ -- and the ranking had no term for it, so
                          # the Australian continental heat trough shipped as a
                          # 3063 km cold front and the West Australian coast as
                          # an 875 km warm front.
                          # CALIBRATED against the analysts, on the same hour:
                          # the nearer endpoint of the coded bulletin's 30
                          # fronts sits a median 179 km from a closed low in
                          # this GFS field (p75 566, p80 676, p85 827, p90
                          # 1096, p95 1258, max 1503). 1250 keeps 93% of what
                          # the analysts drew. Deliberately NOT the 750 that
                          # first scored best: 750 keeps only 80% of their
                          # lines, and a gate that throws away one real front
                          # in five to buy precision is trading the wrong way.
                          # The junk it is aimed at is not close to the line --
                          # 1493, 1617, 1644, 1683, 2370, 2728, 2811 km.
FRONT_OCC_KM = 390.0      # km from a closed low center within which a piece
                          # still carrying both advection signs reads as the
                          # occlusion. Was 3.5 in BARE DEGREES, compared by
                          # np.hypot against a longitude difference that was
                          # also in bare degrees -- so the radius was 389 km
                          # north-south everywhere and 389*cos(lat) km
                          # east-west: 147 km at 67S, where occlusions live.
                          # A units repair, not a retune: 390 km is what the
                          # old number already meant at the equator, so the
                          # test gets stricter nowhere on Earth and simply
                          # stops shrinking east-west. No occlusion-radius
                          # distribution was measured against the bulletin,
                          # so this is a JUDGMENT CALL inheriting an old one.
FRONT_MIN_KM = 500.0      # minimum along-front length
FRONT_SMOOTH_SIGMA = 8    # gaussian sigma (0.1-deg cells) on the 850 fields;
                          # rescaled by the mesh so it is 0.8 deg on any grid
FRONT_ROUGH_MAX = 1.5     # K: small-scale 850 T roughness ceiling; below-
                          # ground extrapolation over high terrain is speckly
                          # at the 3-cell scale where real fronts are smooth,
                          # so rough zones are excluded
FRONT_LAT_MIN = 10.0      # deg: no fronts equatorward of this. A front is an
                          # extratropical feature; the belt at the equator is
                          # the ITCZ layer's, and a T-gradient zero line there
                          # is the monsoon, not a front
FRONT_EDGE_DEG = 0.7      # keep fronts this far off the display-extent frame
FRONT_MAX_COUNT = 5       # busiest maps keep only the N with the strongest
                          # wind shift, weighted mildly by length

# --- THE SCORED MODE: the jet and the tropopause help choose ------------
# Evan, 2026-09-27, of the fronts no desk draws: "could you use this stuff to
# draw the non desk sfc fronts better" -- the stuff being the jet classes off
# the dynamic tropopause (weather_maps.STJ_THETA_DT_MIN_K). Doctrine ties the
# surface front to the polar-front jet (the PFJ rides ~300 nm poleward of a
# cold front, ~600 nm of a warm one) and says the STJ has no surface front
# under it at all.
#
# MEASURED FIRST, and the obvious rules lost. Scored against 15 synoptic
# hours of the coded bulletin (23-27 Sep 2026, 648 analyzed fronts in the
# desk's own domain, 180W-Greenwich north of 10N): "a PFJ on the cold side"
# is WORSE than useless -- the false candidates sit right UNDER the fastest
# cores (the jet's own baroclinic zone reaching 850 mb), and the analysts'
# cold fronts lie a median 2.4 deg equatorward of the nearest polar-jet axis,
# not five, because a young wave's jet crosses its frontal system. Hard
# gates on jet distance or tropopause theta traded a few points of precision
# for as many of reach. What DOES work is using the jet to RANK: a front
# stands nearer a polar-front jet axis than the junk does (median 4.9 vs 8.2
# deg) -- the subtropical boundaries, the heat troughs, the lines under the
# STJ with no polar jet for 25 deg. "Polar-front jet" meaning the traced PFJ
# and superposed axes that stand under a POLAR tropopause (2 PVU theta below
# STJ_THETA_DT_MIN_K), so a cyclonic tropical segment the curvature gate
# files as PFJ never counts.
#
# THE SCORE is a logistic in the detector's own quantities plus that
# distance, fitted on 9 of the 15 hours and tested on the other 6:
#   vort      +0.1222 per 1e-5/s of cyclonic 850 shift (the old gate's own)
#   tgrad     +0.0578 per K/100km of 850 gradient
#   ln_anchor -0.0284 per ln(1 + km) from the nearer end to a closed low --
#             nearly nothing once the jet is in: the jet already says what
#             the anchor was reaching for, and the rule that dropped every
#             line with no low within 1250 km was costing real fronts
#   stationary -1.0512: a stationary line needs much more to be drawn
#   jet_deg   -0.0796 per degree from the nearest polar-front jet axis
# A 2 PVU theta term was fitted too and DROPPED: it took a positive sign
# once jet distance was in (the univariate trend runs the other way, and it
# reverses again within 3 deg of the jet), and a weight whose sign has no
# physical reading does not go in a forecaster's tool for four fronts in 112.
#
# WHAT IT BUYS, measured END TO END through fb_sfc_analysis.detect_fronts
# (its heat-low rule and seam handling included) on all 15 hours -- the
# pool-level numbers flattered it, because that heat-low rule already lifts
# the old gates a long way:
#                             drawn  true  false  precision  reach
#   old gates, 5 per box       180   120    60     66.7%     30.7%
#   old gates, 6 per box       213   134    79     62.9%     33.2%
#   old gates, 7 per box       245   150    95     61.2%     35.2%
#   scored, 6 per box          240   160    80     66.7%     33.6%
# At the old precision, a third more of the analysts' fronts drawn; at the
# count of false lines the old gates make given the same room, about 25 more
# real ones. A moderate gain, not a new detector. On the 6 hours held out of
# the FIT it held (58.3% / 32.6% -> 63.2% / 34.4%); the 6-per-box operating
# point itself was picked looking at all 15, so those 6 are not blind to it.
# A "belongs to a
# cyclone or the polar jet" gate was tried beside it and moved nothing: the
# score already sinks a line far from both.
#
# So when the caller hands over the polar jet's axes (`upper=` in
# _locate_fronts), the candidate pool opens (FRONT_SCORED_*: the gates the
# score replaces are relaxed) and the best FRONT_SCORED_MAX_COUNT pieces
# whose score reaches FRONT_SCORE_KEEP are drawn. Without it -- every
# sector chart, every forecast frame -- nothing below runs and the detector
# is exactly what it was.
FRONT_SCORED_TGRAD = 0.5       # K/100km: the pool's zone and keep floor
FRONT_SCORED_MIN_KM = 300.0    # km: the pool's minimum along-front length
FRONT_JET_DIST_CAP_DEG = 30.0  # "no polar jet anywhere near" saturates here
FRONT_SCORE_COEF = {'bias': 0.0083, 'vort': 0.1222, 'tgrad': 0.0578,
                    'ln_anchor': -0.0284, 'stationary': -1.0512,
                    'jet_deg': -0.0796}
FRONT_SCORE_KEEP = 0.30        # the floor; the per-box count does the choosing
FRONT_SCORED_MAX_COUNT = 6
# Calibration hook: a list here receives every scored piece -- its features,
# score, kind and vertices -- before the bar is applied.
_FRONT_SCORE_SINK = None


def _theta_e(t_k, rh, p_hpa):
    """Bolton (1980) equivalent potential temperature. NaN-hardened: regional
    models leave NaN outside their domain and interpolation edges can carry
    physically absurd values, so inputs are masked to a plausible range and
    the math runs with float warnings suppressed — bad cells simply stay NaN
    and downstream masking drops them."""
    t_k = np.asarray(t_k, dtype='float64')
    ok = np.isfinite(t_k) & (t_k > 180.0) & (t_k < 340.0)
    t = np.where(ok, t_k, np.nan)
    with np.errstate(invalid='ignore', over='ignore', divide='ignore'):
        es = 6.112 * np.exp(17.67 * (t - 273.15) / (t - 29.65))
        e = np.clip(np.nan_to_num(rh, nan=50.0), 1.0, 100.0) / 100.0 * es
        r = np.clip(0.622 * e / np.maximum(p_hpa - e, 1.0), 0.0, 0.04)
        tl = 2840.0 / (3.5 * np.log(t) - np.log(np.maximum(e, 1e-3)) - 4.805) + 55.0
        the = (t * (1000.0 / p_hpa) ** (0.2854 * (1.0 - 0.28 * r))
               * np.exp(r * (1.0 + 0.81 * r) * (3376.0 / np.maximum(tl, 150.0) - 2.54)))
    return np.where(np.isfinite(the) & (the > 200.0) & (the < 420.0), the, np.nan)


def _find_mslp_lows(grid_x, grid_y, mslp, cell_deg=0.1):
    """Closed-low centers: local MSLP minima below 1008 hPa. Window sizes are
    fixed in DEGREES (0.3° smooth, 2.5° minimum search) and scaled to the
    mesh — sector runs hand this a finer grid than the 0.1° CONUS display."""
    from scipy.ndimage import minimum_filter
    sig = max(1, int(round(0.3 / cell_deg)))
    size = max(9, int(round(2.5 / cell_deg)))
    p = gaussian_filter(np.nan_to_num(mslp, nan=1050.0), sig)
    m = (p == minimum_filter(p, size=size)) & (p < 1008.0)
    return list(zip(grid_x[m].ravel(), grid_y[m].ravel()))


def _anchored(piece, lows, within_km=None):
    """Does either END of this piece lie within FRONT_LOW_ANCHOR_KM of a
    closed low? The lows come off the same grid as the piece, so both are in
    the one longitude frame and no seam wrap is needed here."""
    r = FRONT_LOW_ANCHOR_KM if within_km is None else within_km
    for px, py in ((piece[0][0], piece[0][1]), (piece[-1][0], piece[-1][1])):
        for lx, ly in lows:
            if np.hypot((lx - px) * 111.0
                        * np.cos(np.radians((ly + py) / 2.0)),
                        (ly - py) * 111.0) <= r:
                return True
    return False


def _anchor_km(piece, lows):
    """km from the nearer END of a piece to the nearest closed low (9999 with
    no low at all) -- the anchor rule's own distance, kept as a number for
    the scored mode instead of being cut at FRONT_LOW_ANCHOR_KM."""
    best = 9999.0
    for px, py in ((piece[0][0], piece[0][1]), (piece[-1][0], piece[-1][1])):
        for lx, ly in lows:
            best = min(best, float(np.hypot(
                ((lx - px + 180.0) % 360.0 - 180.0) * 111.0
                * np.cos(np.radians((ly + py) / 2.0)), (ly - py) * 111.0)))
    return best


def _jet_dist_deg(xs, ys, axes):
    """Median distance, deg (longitude scaled by cos lat), from a front's
    drawn vertices to the nearest point of a polar-jet axis; capped at
    FRONT_JET_DIST_CAP_DEG, which is also the answer with no axis at all."""
    if axes is None or len(axes) == 0:
        return FRONT_JET_DIST_CAP_DEG
    ax = np.asarray(axes, dtype='float64')
    xs = np.asarray(xs, dtype='float64')
    ys = np.asarray(ys, dtype='float64')
    dl = ((xs[:, None] - ax[None, :, 0] + 180.0) % 360.0) - 180.0
    d = np.hypot(dl * np.cos(np.radians(ys))[:, None],
                 ys[:, None] - ax[None, :, 1]).min(axis=1)
    return float(min(np.median(d), FRONT_JET_DIST_CAP_DEG))


def _front_score(f):
    """Probability that a scored-mode piece is a front an analyst draws,
    from its FRONT_SCORE_COEF features (see the block above the FRONT_*
    constants)."""
    c = FRONT_SCORE_COEF
    z = c['bias'] + sum(c[k] * f[k] for k in c if k != 'bias')
    return float(1.0 / (1.0 + np.exp(-z)))


def _locate_fronts(grid_x, grid_y, u850, v850, t850, rh850, mslp=None,
                   cover=None, extent=None, upper=None):
    """Fronts in an 850 hPa field, as a list of (kind, xs, ys) with kind in
    cold / warm / stationary / occluded and the vertices ORIENTED so that the
    front symbols fall on the side they belong on.

    How it reads the field (the calibration that chose this is above the
    constants):

      locate    a zero of the thermal front parameter on smoothed 850 hPa
                TEMPERATURE -- the warm edge of the baroclinic zone -- inside
                the ground where the T gradient is at least FRONT_TGRAD_ZONE
      keep      length, meander, a segment-mean T gradient of
                FRONT_TGRAD_KEEP, and the WIND SHIFT: cyclonic 850 relative
                vorticity along the line of at least FRONT_VORT_MIN. The last
                is what separates a front from every other gradient maximum
                on the planet
      split     one zero line often runs round a cyclone, cold on one side
                of the low and warm on the other. It is cut where the
                theta-e advection changes sign (pieces under
                FRONT_SPLIT_MIN_KM fold into their neighbour), and each piece
                is classified on its own
      shape     a piece has to be OPEN (FRONT_MIN_OPEN) and ANCHORED
                (FRONT_LOW_ANCHOR_KM): a closed ring separates nothing and
                has no direction of travel, and a line with no cyclone near
                either end is a standing boundary, not a front
      classify  theta-e advection by the 850 flow: cold advection is a cold
                front, warm a warm front, neither a stationary one -- which
                has to be a stronger zone to count -- and a piece still
                carrying both signs within FRONT_OCC_KM of a closed MSLP
                low is an occlusion
      orient    the vertex order decides which side a drawn front's pips go
                on, and a contour tracer's order is arbitrary. Each piece
                is turned so that the left-hand side of travel (the side
                MetPy and the globe draw the symbols on) faces the WARM air
                for a cold, occluded or stationary front and the COLD air
                for a warm one, i.e. the way the front is going.
                Stationary sits with the cold fronts and not with the warm
                ones, which is where it used to sit: measured on this hour's
                coded bulletin, all five analyzed STNRY lines carry the warm
                air on the left of travel, the same order WPC codes a cold
                front in. That is the symbology -- a stationary front's blue
                triangles face the warm air exactly as a cold front's do, and
                the red semicircles face the cold air -- and the detector was
                the only thing in the suite reading it the other way.
                The side is decided by a LINE INTEGRAL over the piece, not by
                its end-to-end chord; see oriented() for why a chord is a
                coin flip on the curved pieces this detector emits.
      rank      by cyclonic vorticity times the square root of length, and
                only the top FRONT_MAX_COUNT ride: the longest lines are the
                junk, the strongest shifts are the fronts

    Works in either hemisphere: the vorticity is signed by hemisphere so
    "cyclonic" means the same thing both sides of the equator, and the
    advection sign is physics, not geometry. Works on a mesh handed over with
    latitude descending (the GFS's own order) as well as ascending.

    ``cover`` is the model-domain coverage mask from the surface regrid: the
    engine's 850 blend extrapolates in streaks beyond a regional model's
    footprint (the parallel 'phantom fronts' seen off the NAM nest's SE
    corner), so detection is confined to genuinely covered cells.

    ``upper`` switches on the SCORED MODE (see the block above
    FRONT_SCORED_TGRAD): {'axes': (N, 2) lon/lat points of the polar-front
    jet's axes, the ones under a polar tropopause}. The pool opens and
    FRONT_SCORE_COEF chooses; without it nothing changes.
    """
    import contourpy
    from scipy.ndimage import gaussian_filter1d, uniform_filter1d

    grid_x = np.asarray(grid_x, dtype='float64')
    grid_y = np.asarray(grid_y, dtype='float64')
    scored = upper is not None and FRONT_SCORE_COEF is not None
    # A mesh that runs north-to-south (the GFS's own order) is flipped here
    # once rather than trusted to every gradient sign and index below.
    if grid_y.shape[0] > 1 and grid_y[1, 0] < grid_y[0, 0]:
        flip = (lambda a: None if a is None
                else np.asarray(a)[::-1] if np.asarray(a).shape == grid_y.shape
                else a)
        grid_x, grid_y = grid_x[::-1], grid_y[::-1]
        u850, v850, t850, rh850 = (flip(u850), flip(v850), flip(t850),
                                   flip(rh850))
        mslp, cover = flip(mslp), flip(cover)
    # The scored mode's opened pool (FRONT_SCORED_*): the floors the score
    # replaces come down, and the wind shift and the anchor stop being gates
    # and become two of the numbers it weighs.
    zone_floor = FRONT_SCORED_TGRAD if scored else FRONT_TGRAD_ZONE
    keep_floor = FRONT_SCORED_TGRAD if scored else FRONT_TGRAD_KEEP
    min_km = FRONT_SCORED_MIN_KM if scored else FRONT_MIN_KM

    # The 850 blend mesh is NOT always the 0.1 deg display mesh the MSLP /
    # cover fields ride (sector zooms use a finer blend grid), so derive the
    # cell size from the grid itself and index-resample the display-mesh
    # inputs onto it. Hardcoding 0.1 deg here crashed every --sector fronts
    # overlay (shape-mismatched boolean index) and halved gradient
    # magnitudes.
    dlat = float(np.median(np.abs(np.diff(grid_y[:, 0])))) or 0.1
    dlon = float(np.median(np.abs(np.diff(grid_x[0, :])))) or 0.1
    sig_scale = 0.1 / dlat        # keep smoothing lengths constant in DEGREES

    def _fit(field, what):
        if field is None or field.shape == grid_x.shape:
            return field
        logging.info(f"    Fronts: resampling {what} {field.shape} -> "
                     f"{grid_x.shape}.")
        jj = np.clip((np.arange(grid_x.shape[0]) * field.shape[0])
                     // grid_x.shape[0], 0, field.shape[0] - 1)
        ii = np.clip((np.arange(grid_x.shape[1]) * field.shape[1])
                     // grid_x.shape[1], 0, field.shape[1] - 1)
        return field[np.ix_(jj, ii)]

    mslp = _fit(mslp, 'MSLP')
    cover = _fit(cover, 'coverage mask')
    t850 = np.asarray(t850, dtype='float64')
    u850 = np.nan_to_num(np.asarray(u850, dtype='float64'))
    v850 = np.nan_to_num(np.asarray(v850, dtype='float64'))

    # NaN-aware smoothing (wm._nan_gaussian renormalises by valid weight) so
    # a regional model's coverage edge doesn't bleed NaN 3-4 sigma inward and
    # shave usable area off the front analysis.
    sm = FRONT_SMOOTH_SIGMA * sig_scale
    t_ok = np.where(np.isfinite(t850) & (t850 > 180.0) & (t850 < 340.0),
                    t850, np.nan)
    ts = wm._nan_gaussian(t_ok, sm)
    the = wm._nan_gaussian(_theta_e(t850, rh850, 850.0), sm)

    # Below-ground 850 extrapolation over high terrain is SPECKLY at the
    # few-cell scale where real atmospheric fields are smooth; measure that
    # small-scale roughness and exclude rough zones from the search.
    rough = wm._nan_gaussian(np.abs(t_ok - wm._nan_gaussian(t_ok, 3 * sig_scale)),
                             3 * sig_scale)
    smooth_enough = ~(rough > FRONT_ROUGH_MAX)   # NaN-safe: NaN rough -> keep

    with np.errstate(invalid='ignore', over='ignore', divide='ignore'):
        dx_km = 111.0 * dlon * np.clip(np.cos(np.radians(grid_y)), 0.2, 1.0)
        dy_km = 111.0 * dlat
        # the thermal locator
        dtdy, dtdx = np.gradient(ts)
        dtdx, dtdy = dtdx / dx_km, dtdy / dy_km                # K/km
        tmag = np.hypot(dtdx, dtdy)
        tmag100 = tmag * 100.0                                 # K/100km
        nhx = dtdx / np.maximum(tmag, 1e-9)
        nhy = dtdy / np.maximum(tmag, 1e-9)
        dmdy, dmdx = np.gradient(wm._nan_gaussian(tmag, 2 * sig_scale))
        dmdx, dmdy = dmdx / dx_km, dmdy / dy_km
        tfp = -(dmdx * nhx + dmdy * nhy)                       # K/km^2
        # theta-e for the classification and the orientation: + warm, - cold
        dedy, dedx = np.gradient(the)
        dedx, dedy = dedx / dx_km, dedy / dy_km
        adv = -(u850 * dedx + v850 * dedy) * 3.6               # K/hr
        # the wind shift: 850 relative vorticity, cyclonic POSITIVE in both
        # hemispheres
        us = wm._nan_gaussian(u850, 2 * sig_scale)
        vs = wm._nan_gaussian(v850, 2 * sig_scale)
        dvdy, dvdx = np.gradient(vs)
        dudy, dudx = np.gradient(us)
        vort = ((dvdx / (dx_km * 1000.0) - dudy / (dy_km * 1000.0)) * 1e5
                * np.where(grid_y < 0.0, -1.0, 1.0))

        zone = ((tmag100 >= zone_floor) & (tmag100 <= FRONT_TGRAD_JUNK)
                & smooth_enough & (np.abs(grid_y) >= FRONT_LAT_MIN))
        if cover is not None:
            if cover.shape == zone.shape:
                zone &= cover
            else:
                logging.warning(f"Front coverage mask shape {cover.shape} != "
                                f"analysis grid {zone.shape}; resampling.")
                jj = np.clip((np.arange(zone.shape[0]) * cover.shape[0])
                             // zone.shape[0], 0, cover.shape[0] - 1)
                ii = np.clip((np.arange(zone.shape[1]) * cover.shape[1])
                             // zone.shape[1], 0, cover.shape[1] - 1)
                zone &= cover[np.ix_(jj, ii)]
        if extent is not None:
            # keep fronts off the map frame (edge-of-domain gradient artifacts
            # otherwise draw a front hugging the axes border)
            zone &= ((grid_x >= extent[0] + FRONT_EDGE_DEG)
                     & (grid_x <= extent[1] - FRONT_EDGE_DEG)
                     & (grid_y >= extent[2] + FRONT_EDGE_DEG)
                     & (grid_y <= extent[3] - FRONT_EDGE_DEG))
        masked = np.where(zone, tfp, np.nan)

    # contourpy is matplotlib's own contour engine, without the figure the
    # old code built and threw away for every call.
    cg = contourpy.contour_generator(grid_x[0, :], grid_y[:, 0],
                                     np.ma.masked_invalid(masked))
    segs = [np.asarray(seg, dtype='float64') for seg in cg.lines(0.0)]

    lat0, lon0 = grid_y[0, 0], grid_x[0, 0]
    ny, nx = grid_x.shape
    lows = (_find_mslp_lows(grid_x, grid_y, mslp, cell_deg=dlat)
            if mslp is not None else [])
    # Is this domain big enough to ASK whether a front has a cyclone?
    # The anchor rule below drops a line with no low near either end, and on
    # a small frame that is not a statement about the weather -- it is a
    # statement about the edge of the map, because the low the front belongs
    # to is simply outside it. So the rule applies only where the frame is
    # comfortably wider than the radius it tests, in BOTH directions: the
    # hemispheric basin boxes are 6600 km and more on their short side and
    # qualify; a CONUS sector is about 2900 km north-south and does not, so
    # the sector charts keep exactly the behaviour they had.
    _span_km = min(float(np.ptp(grid_y)) * 111.0,
                   float(np.ptp(grid_x)) * 111.0
                   * float(np.cos(np.radians(np.nanmean(grid_y)))))
    anchor_applies = bool(lows) and _span_km >= 3.0 * FRONT_LOW_ANCHOR_KM

    def sample(field, seg):
        jj = np.clip(np.round((seg[:, 1] - lat0) / dlat).astype(int), 0, ny - 1)
        ii = np.clip(np.round((seg[:, 0] - lon0) / dlon).astype(int), 0, nx - 1)
        return field[jj, ii]

    def steps_km(seg):
        return np.hypot(np.diff(seg[:, 0]) * 111.0
                        * np.cos(np.radians(seg[:-1, 1])),
                        np.diff(seg[:, 1]) * 111.0)

    def pieces_by_advection(seg, a):
        """Cut a segment where the smoothed along-front advection changes
        sign, folding pieces under FRONT_SPLIT_MIN_KM into a neighbour."""
        d = steps_km(seg)
        cum = np.concatenate([[0.0], np.cumsum(d)])
        step = max(float(np.median(d)), 1e-3)
        win = max(3, int(round(FRONT_SPLIT_MIN_KM / step)) | 1)
        sa = uniform_filter1d(np.nan_to_num(a), win, mode='nearest')
        sign = np.where(sa <= -FRONT_ADV_SPLIT, -1,
                        np.where(sa >= FRONT_ADV_SPLIT, 1, 0))
        # neutral vertices take the sign of the last decided one
        for i in range(1, len(sign)):
            if sign[i] == 0:
                sign[i] = sign[i - 1]
        for i in range(len(sign) - 2, -1, -1):
            if sign[i] == 0:
                sign[i] = sign[i + 1]
        cuts = [0] + [i for i in range(1, len(sign)) if sign[i] != sign[i - 1]] \
            + [len(sign)]
        bounds = list(zip(cuts[:-1], cuts[1:]))
        # fold the short pieces into whichever neighbour is there
        merged = []
        for b in bounds:
            if merged and (cum[b[1] - 1] - cum[b[0]]) < FRONT_SPLIT_MIN_KM:
                merged[-1] = (merged[-1][0], b[1])
            else:
                merged.append(b)
        if len(merged) > 1 and (cum[merged[0][1] - 1] - cum[merged[0][0]]) \
                < FRONT_SPLIT_MIN_KM:
            merged = [(merged[0][0], merged[1][1])] + merged[2:]
        out = []
        for i0, i1 in merged:
            i1 = min(len(seg), i1 + 1)      # share the cut vertex
            if i1 - i0 >= 2:
                out.append(seg[i0:i1])
        return out

    def oriented(kind, xs, ys):
        """The vertex order MetPy and the globe both draw the symbols by:
        the left-hand side of travel in map coordinates (x east, y north).

        Cold, occluded AND stationary fronts advance into the warm air, so
        their pips point up the theta-e gradient; only a warm front's bulges
        point into the cold air, down it. Stationary belongs on this side of
        the line and not the other -- see the docstring above for the five
        analyzed STNRY lines that say so.

        THE SIDE IS A LINE INTEGRAL, not a chord. This used to reduce the
        whole piece to one end-to-end tangent and one mean gradient, and that
        is a coin flip on the pieces a contour tracer actually hands over:
        77 of the 115 emitted on the 14 Sep 2026 06Z analysis turn more than
        90 degrees end to end (median 147, max 347), and on those the chord
        is not the direction of travel of anything -- on a piece that wraps a
        low the two limbs cancel and the answer falls out of the residue. On
        a CLOSED piece it was worse than under-determined: the chord is zero
        by construction, but the gaussian_filter1d + [::3] at the bottom of
        this function reflects rather than wraps at the ends, which pulled
        the two coincident endpoints 49 km apart and handed this function a
        heading made of filter noise. Rolling such a ring's start vertex --
        a choice contourpy makes, not the atmosphere -- flipped the pip side
        on half the rotations. FRONT_MIN_OPEN now rejects the rings outright,
        and the vote below is what makes the answer independent of curvature
        and of where the tracer started on every other piece.

        Each vertex votes with its OWN local tangent against its OWN local
        gradient, and the votes are weighted by the step length they stand
        for -- which the tangent already carries, so the sum is the integral
        of (left normal . grad theta_e) ds along the piece. No new constant:
        a magnitude gate that dropped near-along-front vertices was tried at
        0.0 through 0.5 of |grad| and moved not one front.
        """
        xs = np.asarray(xs, dtype='float64')
        ys = np.asarray(ys, dtype='float64')
        seg = np.column_stack([xs, ys])
        gx = sample(dedx, seg)
        gy = sample(dedy, seg)
        # local tangent, longitude scaled to real distance at each vertex
        dx = np.gradient(xs) * np.cos(np.radians(ys))
        dy = np.gradient(ys)
        left = -dy * gx + dx * gy           # left normal (-dy, dx) . grad
        ok = np.isfinite(left)
        vote = float(np.sum(left[ok])) if ok.any() else 0.0
        if not np.isfinite(vote) or vote == 0.0:
            return xs, ys
        want_warm_on_left = kind != 'warm'
        if (vote > 0) != want_warm_on_left:
            return xs[::-1], ys[::-1]
        return xs, ys

    fronts = []
    for seg in segs:
        if len(seg) < 8:
            continue
        d = steps_km(seg)
        path_km = float(d.sum())
        if path_km < min_km:
            continue
        # Straightness rejector: a long, dead-straight "front" is the
        # signature of an interpolation streak or grid artifact (chord/path
        # of 1.0 means zero meander), never a real baroclinic zone.
        chord_km = float(np.hypot(
            (seg[-1, 0] - seg[0, 0]) * 111.0
            * np.cos(np.radians(seg[:, 1].mean())),
            (seg[-1, 1] - seg[0, 1]) * 111.0))
        if path_km > 700.0 and chord_km / max(path_km, 1e-6) > FRONT_MAX_STRAIGHT:
            continue
        mean_g = float(np.nanmean(sample(tmag100, seg)))
        if not np.isfinite(mean_g) or mean_g < keep_floor:
            continue
        mean_vort = float(np.nanmean(sample(vort, seg)))
        if not np.isfinite(mean_vort) or (not scored
                                          and mean_vort < FRONT_VORT_MIN):
            continue                      # no wind shift: not a front
        a_all = sample(adv, seg)
        if not np.isfinite(a_all).any():
            continue
        for piece in pieces_by_advection(seg, a_all):
            pk = float(steps_km(piece).sum())
            if pk < FRONT_SPLIT_MIN_KM:
                continue
            # Openness: the other end of the ratio the straightness rejector
            # bounds from above, tested on the piece that is actually drawn.
            # A piece whose ends meet is a closed loop of the TFP zero round a
            # thermal lobe, not a boundary between two air masses -- and a
            # closed line has no direction of travel, so oriented() below
            # would be choosing its pip side from whatever vertex the contour
            # tracer happened to open the loop at. This is where the circle
            # fronts were coming from.
            p_chord = float(np.hypot(
                (piece[-1, 0] - piece[0, 0]) * 111.0
                * np.cos(np.radians(piece[:, 1].mean())),
                (piece[-1, 1] - piece[0, 1]) * 111.0))
            if p_chord / max(pk, 1e-6) < FRONT_MIN_OPEN:
                continue
            a = sample(adv, piece)
            mean_a = float(np.nanmean(a))
            frac_cold = float(np.nanmean(a < -FRONT_ADV_SPLIT))
            frac_warm = float(np.nanmean(a > FRONT_ADV_SPLIT))
            kind = 'stationary'
            if mean_a <= -FRONT_ADV_SPLIT:
                kind = 'cold'
            elif mean_a >= FRONT_ADV_SPLIT:
                kind = 'warm'
            # A stationary zone has to be a decisively strong one, or every
            # weak boundary turns into red/blue spaghetti.
            pg = float(np.nanmean(sample(tmag100, piece)))
            if kind == 'stationary' and pg < keep_floor + FRONT_STAT_EXTRA:
                continue
            # Both signs still present after the split, wrapped close to a
            # closed low -> the occlusion. In KILOMETRES: this compared a
            # longitude difference in bare degrees against a latitude one,
            # so its reach collapsed east-west with cos(lat) exactly where
            # occlusions live -- 147 km at 67S against 389 km north-south.
            if lows and frac_cold > 0.25 and frac_warm > 0.25:
                mid = piece[len(piece) // 2]
                if any(np.hypot((mid[0] - lx) * 111.0
                                * np.cos(np.radians(mid[1])),
                                (mid[1] - ly) * 111.0) < FRONT_OCC_KM
                       for lx, ly in lows):
                    kind = 'occluded'
            # Cyclone anchor: a front is the boundary of a cyclone's air
            # masses, so one of its ENDS belongs near a low. A line that
            # begins and ends with nothing cyclonic near either is a standing
            # boundary -- a coastline, a continental heat trough, the SPCZ --
            # and the ranking had no term that could tell the difference.
            # See anchor_applies above for the frames this is allowed to run
            # on, and _find_mslp_lows for what counts as a low.
            if not scored and anchor_applies and not _anchored(piece, lows):
                continue
            xs = gaussian_filter1d(piece[:, 0], 5)[::3]
            ys = gaussian_filter1d(piece[:, 1], 5)[::3]
            if len(xs) < 2:
                continue
            xs, ys = oriented(kind, xs, ys)
            pv = float(np.nanmean(sample(vort, piece)))
            if not scored:
                fronts.append((pv * np.sqrt(pk), kind, xs, ys))
                continue
            # The score: the detector's own quantities, and how far the piece
            # stands from the polar-front jet.
            feat = {'vort': pv, 'tgrad': pg,
                    'ln_anchor': float(np.log1p(_anchor_km(piece, lows))),
                    'stationary': float(kind == 'stationary'),
                    'jet_deg': _jet_dist_deg(xs, ys, upper.get('axes'))}
            p = _front_score(feat)
            if _FRONT_SCORE_SINK is not None:
                _FRONT_SCORE_SINK.append({'kind': kind, 'xs': xs, 'ys': ys,
                                          'feat': feat, 'p': p})
            if p >= FRONT_SCORE_KEEP:
                fronts.append((p, kind, xs, ys))

    fronts.sort(key=lambda f: -f[0])
    cap = FRONT_SCORED_MAX_COUNT if scored else FRONT_MAX_COUNT
    return [(k, xs, ys) for _, k, xs, ys in fronts[:cap]]


def _draw_synth_fronts(ax, fronts):
    """MetPy front symbology with the engine's screen-space black halo (same
    technique as wm.fetch_and_plot_wpc_fronts). Falls back to plain colored
    lines if metpy is unavailable."""
    import math
    from matplotlib.transforms import offset_copy
    try:
        from metpy.plots import (ColdFront, WarmFront, StationaryFront,
                                 OccludedFront)
        STYLES = {
            'cold': (ColdFront, 'blue', {'color': 'black'}),
            'warm': (WarmFront, 'red', {'color': 'black'}),
            'stationary': (StationaryFront, 'red', {'colors': ('black', 'black')}),
            'occluded': (OccludedFront, 'purple', {'color': 'black'}),
        }
    except ImportError:
        STYLES = None

    if STYLES is None:
        colors = {'cold': 'blue', 'warm': 'red',
                  'stationary': 'magenta', 'occluded': 'purple'}
        for kind, xs, ys in fronts:
            ax.plot(xs, ys, transform=ccrs.PlateCarree(), color=colors[kind],
                    lw=2.5, zorder=15,
                    path_effects=[pe.Stroke(linewidth=5.0, foreground='black'),
                                  pe.Normal()])
        return

    HALO_R = 1.4
    HALO_RING = [(math.cos(a) * HALO_R, math.sin(a) * HALO_R)
                 for a in [i * math.pi / 4.0 for i in range(8)]]
    geo_disp = ccrs.PlateCarree()._as_mpl_transform(ax)
    for kind, xs, ys in fronts:
        FrontClass, line_color, black_kw = STYLES[kind]
        size, spacing, lw, z = 6.0, 1.0, 2.5, 15
        for dxp, dyp in HALO_RING:
            tr = offset_copy(geo_disp, fig=ax.figure, x=dxp, y=dyp, units='points')
            ax.plot(xs, ys, transform=tr, color='black', lw=lw,
                    path_effects=[FrontClass(size=size, spacing=spacing, **black_kw)],
                    zorder=z - 0.1)
        ax.plot(xs, ys, transform=ccrs.PlateCarree(), color=line_color, lw=lw,
                path_effects=[pe.Stroke(linewidth=lw + 2.5, foreground='black'),
                              FrontClass(size=size, spacing=spacing)],
                zorder=z)


def _overlay_synth_fronts(ax, extent, mslp_display, cover=None):
    """Fetch 850 hPa off the active model, locate + classify + draw fronts.
    Any failure degrades to a warning; the surface map itself is unaffected."""
    try:
        gx, gy, hgt, u, v, temp, rh = wm.blend_upper_air_models(85000, extent)
        if gx is None:
            logging.warning("Front synthesis skipped: no 850 hPa data.")
            return []
        fronts = _locate_fronts(gx, gy, u, v, temp, rh, mslp=mslp_display,
                                cover=cover, extent=extent)
        if fronts:
            _draw_synth_fronts(ax, fronts)
            kinds = {}
            for k, _, _ in fronts:
                kinds[k] = kinds.get(k, 0) + 1
            logging.info("    Synthesized fronts: "
                         + ", ".join(f"{v} {k}" for k, v in sorted(kinds.items())))
        else:
            logging.info("    No frontal zones met the synthesis criteria.")
        return fronts
    except Exception as e:
        logging.warning(f"Front synthesis failed (map continues without): {e}")
        return []


# ====================================================================
# 3c. PRECIP / CLOUD / RADAR / SIMULATED-SATELLITE PRODUCTS
# ====================================================================
# The QPF family (slpprecip / cprecip / ptotal / p6 / p12 / p24), average
# cloud cover, and the convection-allowing-model imagery (refc simulated
# reflectivity, simsat simulated IR) — all driven by the same per-model
# accumulation engine. What each feed actually carries (probed 2026-07-15):
#
#   gfs    TDS posts BOTH a run-total (0,F) record AND the native 6-h-reset
#          bucket at every 3-h step all the way to F384, for APCP and ACPCP
#          alike -> accumulations are pure record differencing. (Past F240
#          the feed was once 12-hourly; re-probed 2026-09-17 on the 16 Sep 18Z
#          run: (0,243), (240,243), (0,246) ... (0,384), (378,384).)
#          TCDC comes as a Mixed_intervals_Average (the true "avg cloud").
#   nam    Uniform 3-h buckets (0-3, 3-6, ...) for APCP/ACPCP -> windows
#          tile exactly. TCDC instantaneous. (NOAAPort NAM has REFC too,
#          but simulated radar is deliberately HRRR/nam3k-only.)
#   hrrr   Uniform 1-h buckets, REFC + TCDC on THREDDS. NO ACPCP anywhere
#          (convection-allowing: all precip is explicit) and NO simulated
#          brightness temps on the NOAAPort feed -> simsat rides the NOMADS
#          grib filter (wrfsfc SBT113/114/123/124, keys added to MODELS).
#   nam3k  One APCP record per hourly file, reset every 3 h (f01=0-1,
#          f05=3-5, f13=12-13): cum(F) = sum of the 3-h closers + the
#          partial. NCPCP rides the same buckets -> convective = APCP-NCPCP.
#          REFC + TCDC + BRTMP (11 um simulated Tb) per frame via the filter.
#   ecmwf  tp = run-total from F0 (metres!) at every step -> differencing;
#          tcc 0-1. No convective precip / radar / Tb in open data.
_BND_TOL = 0.51    # hours: bucket-edge matching tolerance (records are integer
                   # hours; 0.51 also absorbs any bounds float noise)

# Candidate TDS variable names, first-present-wins (absorbs the per-model
# interval spellings; _Mixed_intervals covers gfs, 3_Hour nam, 1_Hour hrrr).
_APCP_CANDS = ['Total_precipitation_surface_Mixed_intervals_Accumulation',
               'Total_precipitation_surface_3_Hour_Accumulation',
               'Total_precipitation_surface_1_Hour_Accumulation']
_ACPCP_CANDS = ['Convective_precipitation_surface_Mixed_intervals_Accumulation',
                'Convective_precipitation_surface_3_Hour_Accumulation',
                'Convective_precipitation_surface_1_Hour_Accumulation']
_TCDC_CANDS = ['Total_cloud_cover_entire_atmosphere_Mixed_intervals_Average',
               'Total_cloud_cover_entire_atmosphere_single_layer',
               'Total_cloud_cover_entire_atmosphere']
_REFC_CANDS = ['Composite_reflectivity_entire_atmosphere',
               'Composite_reflectivity_entire_atmosphere_single_layer']
_MSLP_CANDS = ['Pressure_reduced_to_MSL_msl', 'MSLP_Eta_model_reduction_msl',
               'MSLP_MAPS_System_Reduction_msl']

_S2D_CACHE = {}    # (MODEL, cands, stride, need_bounds) -> _thredds_series entry
_N3K_CACHE = {}    # (model tag, cycle, what, fhr) -> (mm2d, lat2d, lon2d)
_EC_SFC_CACHE = {}  # (param, snapped_fhr) -> (field2d, lat2d, lon2d)


_HIRES_REPLY_MB = 80.0    # ceiling on ONE range-mode NCSS reply (uncompressed;
                          # the wire is deflated netCDF4, so this is the safe
                          # side of what a CONUS 0-48 loop already costs)


def _fetch_box(cushion=1.5):
    """NCSS lon/lat box for the ACTIVE domain. --sector zooms the plot, but
    the series fetch used to ask for the whole CONUS BOX every time and then
    throw ~90% of the reply away at the extent clip. Clipping the REQUEST to
    the sector is what buys the resolution budget back; the cushion keeps
    contours and vectors honest in the outermost cells of the frame."""
    if not getattr(wm, 'SECTOR_KEY', None):
        return dict(BOX)
    w, e, s, n = wm.EXTENT
    return dict(north=min(BOX['north'], n + cushion),
                south=max(BOX['south'], s - cushion),
                west=max(BOX['west'], w - cushion),
                east=min(BOX['east'], e + cushion))


def _hi_res_stride():
    """Horizontal stride for imagery products in ANIMATION mode, where the
    range request pulls every frame in ONE reply and the bill is bytes-per-
    frame x frames — the reason imagery was pinned to the model stride and
    every sector loop came out in ~7.5 km blocks.

    Size the reply instead of guessing: points scale as box area / stride^2,
    so take the finest stride whose whole-window payload fits _HIRES_REPLY_MB
    (float32), never coarser than the model's own stride. A CONUS loop lands
    right back on stride 3 — nothing changes there — while an SPC sector, a
    fifth of the area, affords native 2.5 km for well under the cap."""
    md = _md()
    ms = int(md.get('stride', 1))
    dx = float(md.get('dx_km', 0.0))
    if ms <= 1 or dx <= 0:
        return ms
    b = _fetch_box()
    midlat = np.radians(0.5 * (b['north'] + b['south']))
    ny = (b['north'] - b['south']) * 111.0 / dx
    nx = (b['east'] - b['west']) * 111.0 * np.cos(midlat) / dx
    frames = 1.0
    if HOURS_SPAN:
        frames += (HOURS_SPAN[1] - HOURS_SPAN[0]).total_seconds() / 3600.0
    for st in range(1, ms):
        if nx * ny / (st * st) * 4.0 * frames <= _HIRES_REPLY_MB * 1e6:
            return st
    return ms


# Bytes _series_prefetch already pulled, under _thredds_series' own key, for
# that function to decode on the main thread (netCDF4 is not safe across
# threads). Popped on use, so a later miss cannot serve a stale pull.
_S2D_RAW = {}


def _series_query(ds, var, st, vlevel, need_bounds, box):
    """The NCSS query one _thredds_series request sends: the fetch box, the
    stride, the pinned height, and the window -- the variable's whole posted
    axis (need_bounds), the animation window (HOURS_SPAN), or one hour."""
    q = ds.query()
    q.lonlat_box(**box)
    q.accept('netcdf4')
    q.add_lonlat(True)
    q.variables(var)
    if vlevel is not None:
        q.vertical_level([vlevel])
    if st > 1:
        q.add_query_parameter(horizStride=st)
    if need_bounds:
        q.all_times()
    elif HOURS_SPAN:
        q.time_range(HOURS_SPAN[0], HOURS_SPAN[1])
    elif VALID_DT is not None:
        q.time(VALID_DT)
    return q


def _series_ck(var, st, vlevel, need_bounds, box):
    """Disk key for one _thredds_series reply. Unchanged from the 2026-09-19
    key: a window already on disk must still be found."""
    return _fc_cache().key(
        _model_tag(), RUN_DT, 'ncss',
        {'cat': _active_catalog(), 'var': var, 'stride': st, 'box': box,
         'vlevel': vlevel, 'bounds': bool(need_bounds),
         'span': ([HOURS_SPAN[0], HOURS_SPAN[1]] if HOURS_SPAN and not
                  need_bounds else None),
         'valid': (None if (need_bounds or HOURS_SPAN) else VALID_DT)},
        ext='nc')


def _series_prefetch(specs):
    """Pull the instantaneous series a product is about to read SIDE BY SIDE.
    ``specs`` is [(varnames, stride | None, vlevel), ...]; the bytes wait in
    _S2D_RAW for _thredds_series, which decodes them on this thread and keeps
    them on disk as if it had pulled them itself. Same shape as
    _ncss_prefetch, for the same reason: UCAR serves three windows at once,
    and a surface chart reads five or six one after another. Nothing is left
    running when this returns -- the engine forks after frame 0."""
    n = _ncss_parallel()
    md = _md()
    names = _ds_variables()
    box = _fetch_box()
    todo, seen = [], set()
    for varnames, stride, vlevel in specs:
        var = _find_var(names, varnames)
        if var is None:
            continue
        st = int(stride if stride is not None else md.get('stride', 1))
        key = (MODEL, tuple(varnames), st, False, vlevel)
        if key in _S2D_CACHE or key in _S2D_RAW or key in seen:
            continue
        if _fc_cache().lookup(_series_ck(var, st, vlevel, False, box),
                              min_bytes=1024) is not None:
            continue
        seen.add(key)
        todo.append((key, var, st, vlevel))
    if n <= 1 or len(todo) < 2:
        return
    logging.info(f"    {md['label']}: downloading {len(todo)} series side "
                 f"by side.")

    def one(job):
        key, var, st, vlevel = job
        try:
            ds = TDSCatalog(_active_catalog()).datasets[0].subset()
            q = _series_query(ds, var, st, vlevel, False, box)
            return key, ds.get_data_raw(q), None
        except Exception as e:                                 # noqa: BLE001
            return key, None, e

    with concurrent.futures.ThreadPoolExecutor(
            max_workers=min(n, len(todo))) as ex:
        got = list(ex.map(one, todo))
    for key, raw, _err in got:
        if raw:
            _S2D_RAW[key] = raw
        # a miss is left to _thredds_series, which retries with pacing


def _thredds_series(varnames, need_bounds=False, stride=None, vlevel=None):
    """Level-free 2-D variable series off the active THREDDS model.
    ``varnames`` is a candidate list (first present in the dataset wins).
    ``vlevel`` pins a height coordinate for variables that carry one (10 m
    winds sit on a 10/80 m height_above_ground axis — WITHOUT the pin the
    reply interleaves both levels into the time axis and the slicer would
    hand back the wrong one).

    * need_bounds=True (accumulations / interval averages): the variable's
      ENTIRE posted time axis comes down in one NCSS request and is cached
      for the process. All interval logic downstream keys off the time
      coordinate's *bounds* arrays, never the coordinate values — TDS
      coordinates interval records inconsistently (end vs midpoint), the
      bounds are exact.
    * need_bounds=False (instantaneous fields): with HOURS_SPAN set the
      whole animation window is fetched once and cached (the _thredds_load
      trick); single frames issue one time-targeted request, uncached.

    Returns {'var', 'times', 'bounds' [(s_hr, e_hr) since RUN_DT] | None,
    'fields' float32 [t, y, x], 'lat2d', 'lon2d'} or None if the feed has
    no candidate."""
    import netCDF4
    md = _md()
    st = int(stride if stride is not None else md.get('stride', 1))
    box = _fetch_box()
    rangemode = need_bounds or bool(HOURS_SPAN)
    key = (MODEL, tuple(varnames), st, need_bounds, vlevel)
    if rangemode and key in _S2D_CACHE:
        return _S2D_CACHE[key]

    # WHICH spelling this feed uses, WITHOUT opening UCAR's catalog when it
    # can be helped. This used to open the catalog and the dataset description
    # first and look at its own disk cache second, so a series that was
    # already on disk still cost two round trips to a server that takes
    # anywhere from one second to twenty over them (measured 2026-09-19:
    # twenty, on a piece whose every reply was cached). A name a run has
    # carried it goes on carrying, so a kept list is believed when it HAS the
    # variable and re-read when it does not (a cycle still posting grows new
    # ones -- the accumulations are not there at F000).
    var = _find_var(_ds_variables(), varnames)
    if var is None:
        var = _find_var(_ds_variables(fresh=True), varnames)
    if var is None:
        return None
    _ds = []

    def go():
        if not _ds:
            _ds.append(TDSCatalog(_active_catalog()).datasets[0].subset())
        ds = _ds[0]
        q = _series_query(ds, var, st, vlevel, need_bounds, box)
        return ds.get_data_raw(q)          # raw bytes, so they can be cached

    def decode(data):
        v = data.variables[var]
        tname = next((d for d in v.dimensions if d.startswith('time')), None)
        times, bounds = [], None
        if tname and tname in data.variables:
            tv = data.variables[tname]
            for t in np.ravel(netCDF4.num2date(tv[:], tv.units)):
                times.append(datetime(t.year, t.month, t.day, t.hour, t.minute,
                                      tzinfo=timezone.utc))
            bname = getattr(tv, 'bounds', None)
            if bname and bname in data.variables and RUN_DT is not None:
                tb = np.asarray(data.variables[bname][:], dtype='float64')

                def _hrs(cft):
                    dt = datetime(cft.year, cft.month, cft.day, cft.hour,
                                  cft.minute, tzinfo=timezone.utc)
                    return (dt - RUN_DT).total_seconds() / 3600.0
                b0 = np.ravel(netCDF4.num2date(tb[:, 0], tv.units))
                b1 = np.ravel(netCDF4.num2date(tb[:, 1], tv.units))
                bounds = [(_hrs(a), _hrs(b)) for a, b in zip(b0, b1)]
        fields = _unmask(data.variables[var][:]).astype('float32')
        fields = fields.reshape((-1,) + fields.shape[-2:])
        lat = _unmask(data.variables['lat' if 'lat' in data.variables
                                     else 'latitude'][:])
        lon = _unmask(data.variables['lon' if 'lon' in data.variables
                                     else 'longitude'][:])
        lon = np.where(lon > 180.0, lon - 360.0, lon)  # GFS NCSS serves 0-360
        lon2d, lat2d = _meshgrid_coords(lon, lat, fields.shape[-2:])
        return {'var': var, 'times': times, 'bounds': bounds,
                'fields': fields, 'lat2d': lat2d, 'lon2d': lon2d}

    def decode_bytes(raw):
        data, tmp = _open_nc_bytes(raw)
        try:
            return decode(data)
        finally:
            try:
                data.close()
            except Exception:
                pass
            if tmp:
                try:
                    os.unlink(tmp)
                except OSError:
                    pass

    ck = _series_ck(var, st, vlevel, need_bounds, box)
    entry = None
    raw = _fc_cache().lookup(ck, min_bytes=1024)
    if raw is not None:
        try:
            cand = decode_bytes(raw)
        except Exception as e:
            logging.debug(f"fcst_cache: cached {var} unreadable ({e}).")
            cand = None
        if cand is not None and _cached_series_ok(cand['times']):
            entry = cand
            logging.info(f"    Reusing the cached {md['label']} {var} "
                         f"({len(raw) / 1e6:.1f} MB, "
                         f"{entry['fields'].shape[0]} record(s)).")
        else:
            logging.info(f"    Cached {md['label']} {var} was written before "
                         f"the run finished posting; downloading it again.")
    pulled = _S2D_RAW.pop(key, None)
    if entry is None and pulled is not None:
        # _series_prefetch pulled these bytes a moment ago; asking again
        # cannot grow the window, so they are decoded here and kept as if
        # this call had pulled them.
        try:
            entry = decode_bytes(pulled)
            _fc_cache().store(ck, pulled, min_bytes=1024)
        except Exception as e:
            logging.debug(f"fcst_cache: prefetched {var} unreadable ({e}).")
            entry = None
    if entry is None:
        raw = _retry(go, f"{md['label']} {var} NCSS")
        entry = decode_bytes(raw)
        _fc_cache().store(ck, raw, min_bytes=1024)
    if rangemode:
        _S2D_CACHE[key] = entry
        shp = entry['fields'].shape
        logging.info(f"    Cached {md['label']} {var} "
                     f"({shp[0]} records, {shp[-1]}x{shp[-2]} at stride "
                     f"{st}); further frames slice locally with no new "
                     f"requests.")
    return entry


def _thredds_at_valid(varnames, stride=None, hi_res=False, vlevel=None):
    """Instantaneous 2-D field at VALID_DT -> (field2d, lat2d, lon2d) or None.
    hi_res=True lifts the model stride for imagery products: single frames go
    straight to native, animations get the largest resolution their fetch box
    can afford (_hi_res_stride) — full CONUS still rides the model stride,
    where the range cache would otherwise pull hundreds of MB in one request,
    but a --sector loop drops to native for the same bytes."""
    if hi_res and stride is None:
        stride = 1 if not HOURS_SPAN else _hi_res_stride()
    entry = _thredds_series(varnames, need_bounds=False, stride=stride,
                            vlevel=vlevel)
    if entry is None:
        return None
    i = 0
    if VALID_DT is not None and entry['times']:
        diffs = [abs((t - VALID_DT).total_seconds()) for t in entry['times']]
        i = int(np.argmin(diffs))
        if diffs[i] > 5400:
            logging.warning(f"    F{FHR:03d} (valid {VALID_DT:%d %b %HZ}) is not "
                            f"in this run's {entry['var']} series; skipping.")
            return None
    f = np.asarray(entry['fields'][min(i, entry['fields'].shape[0] - 1)],
                   dtype='float64')
    return f, entry['lat2d'], entry['lon2d']


def _rec_by_bounds(entry, s_hr, e_hr):
    """Index of the record whose interval == (s_hr, e_hr) within tolerance."""
    for i, (s, e) in enumerate(entry['bounds'] or []):
        if abs(s - s_hr) <= _BND_TOL and abs(e - e_hr) <= _BND_TOL:
            return i
    return None


def _thredds_accum_window(varnames, h0, h1):
    """Accumulation over the forecast window (h0, h1] hours from a TDS
    interval variable -> (amount2d, lat2d, lon2d) or None.

    Strategy 1 — run-total differencing: GFS posts (0, F) records at every
    step, so window = rec(0,h1) - rec(0,h0). Strategy 2 — exact bucket
    tiling for the uniform-bucket feeds (NAM 3-h, HRRR 1-h): each bucket
    must START precisely where coverage ends. The strict chaining matters:
    GFS's overlapping mixed records would double-count under any looser
    'sum what intersects' rule, so a gap aborts loudly instead of summing
    wrong."""
    entry = _thredds_series(varnames, need_bounds=True)
    if entry is None:
        logging.error(f"{_md()['label']}'s feed carries none of {varnames[0]} "
                      f"and friends.")
        return None
    if not entry['bounds']:
        logging.error(f"{entry['var']} came back with no interval bounds; "
                      f"cannot build accumulations from it.")
        return None
    F = entry['fields']
    i1 = _rec_by_bounds(entry, 0.0, h1)
    if i1 is not None and (h0 <= _BND_TOL
                           or _rec_by_bounds(entry, 0.0, h0) is not None):
        amt = np.asarray(F[i1], dtype='float64')
        if h0 > _BND_TOL:
            amt = amt - F[_rec_by_bounds(entry, 0.0, h0)]
        return np.clip(amt, 0.0, None), entry['lat2d'], entry['lon2d']

    # Short buckets only (span <= 12 h) so GFS run-totals can't sneak in.
    recs = sorted((s, e, i) for i, (s, e) in enumerate(entry['bounds'])
                  if s >= h0 - _BND_TOL and e <= h1 + _BND_TOL
                  and 0 < (e - s) <= 12.01)
    total, cur = None, float(h0)
    for s, e, i in recs:
        if e <= cur + _BND_TOL:
            continue                      # already covered (duplicate record)
        if abs(s - cur) > _BND_TOL:
            logging.error(f"{entry['var']}: bucket gap at F{cur:g}->F{s:g}; "
                          f"cannot tile the (F{h0:g}, F{h1:g}] window. Is "
                          f"F{h1:g} on this model's precip cadence?")
            return None
        total = (np.asarray(F[i], dtype='float64') if total is None
                 else total + F[i])
        cur = e
    if total is None or cur < h1 - _BND_TOL:
        logging.error(f"{entry['var']}: records only reach F{cur:g} of the "
                      f"requested (F{h0:g}, F{h1:g}] window"
                      f"{_beyond_run_hint('')}; is the run fully posted?")
        return None
    return np.clip(total, 0.0, None), entry['lat2d'], entry['lon2d']


# ---------------------- NAM-nest bucket walker ------------------------
def _nam3k_field(params, names, fhr=None, what='field'):
    """One grib-filter request for ONE variable -> (field2d, lat2d, lon2d),
    cropped to the display extent at native 3 km. If the decode's shortName
    table doesn't know the NCEP-local field (SBT/BRTMP come back 'unknown'
    on some eccodes builds), a single-message reply is used regardless of
    its name — the request asked for exactly one variable."""
    # Crop the REQUEST to the active domain, not just the decoded result: the
    # nest's CONUS reply is several times the size of a sector's, and every
    # byte past the frame was being decoded and thrown away.
    path = _nomads_grib(params, FHR if fhr is None else fhr, box=_fetch_box())
    try:
        msgs = _read_grib_messages(path)
        got = next((msgs[n] for n in names if n in msgs), None)
        if got is None and len(msgs) == 1:
            got = next(iter(msgs.values()))
        if got is None:
            logging.error(f"The {_md()['label']} file the server sent back "
                          f"has no {what} field in it (it contains: "
                          f"{', '.join(sorted(msgs)) or 'nothing usable'}). "
                          f"This usually means the run is still being "
                          f"posted — try again shortly.")
            return None
        v, la, lo = _grib_subset(*got, list(wm.EXTENT))
        return v, la, lo
    finally:
        try:
            os.unlink(path)
        except OSError:
            pass


# HRRR surface fields off the NOMADS wrfsfc files — the ONLY source that
# reaches past the THREDDS feed's F18 wall. shortNames verified against a live
# 12Z F024 reply (2026-07-31): refc / mslma / 10u / 10v.
_HRRR_SFC_REQ = {
    'refc': ({'lev_entire_atmosphere': 'on', 'var_REFC': 'on'},
             ('refc', 'refd')),
    'mslp': ({'lev_mean_sea_level': 'on', 'var_MSLMA': 'on'},
             ('mslma', 'prmsl', 'msl')),
    'u':    ({'lev_10_m_above_ground': 'on', 'var_UGRD': 'on'},
             ('10u', 'u10', 'u')),
    'v':    ({'lev_10_m_above_ground': 'on', 'var_VGRD': 'on'},
             ('10v', 'v10', 'v')),
    'vis':  ({'lev_surface': 'on', 'var_VIS': 'on'},
             ('vis', 'visib')),
    'gust': ({'lev_surface': 'on', 'var_GUST': 'on'},
             ('gust', 'i10fg', 'fg10')),
}
_HRRR_SFC_CACHE = {}   # ONE hour's fields; reset when the frame moves on


def _hrrr_wrfsfc(need, fhr=None):
    """HRRR surface fields for one hour out of the NOMADS wrfsfc file ->
    {key: (field2d, lat2d, lon2d) | None} for each key in ``need``
    ('refc' | 'mslp' | 'u' | 'v').

    Whatever is still missing for the hour comes down in ONE grib-filter
    request — a reflectivity frame's isobars and wind arrows would otherwise
    cost three more round trips apiece — cropped server-side to the active
    box (10.2 MB -> 2.9 MB on the SE sector). Only the CURRENT hour is held:
    these are full-resolution 2-D fields, and keeping all 48 of an animation
    would run to gigabytes."""
    fhr = int(FHR if fhr is None else fhr)
    if _HRRR_SFC_CACHE.get('fhr') != fhr:
        _HRRR_SFC_CACHE.clear()
        _HRRR_SFC_CACHE['fhr'] = fhr
    miss = [k for k in need if k not in _HRRR_SFC_CACHE]
    if miss:
        params = {}
        for k in miss:
            params.update(_HRRR_SFC_REQ[k][0])
        path = _nomads_grib(params, fhr, box=_fetch_box())
        try:
            msgs = _read_grib_messages(path)
            for k in miss:
                m = next((msgs[n] for n in _HRRR_SFC_REQ[k][1] if n in msgs),
                         None)
                if m is None:
                    logging.warning(f"    The wrfsfc reply for F{fhr:03d} had "
                                    f"no {k.upper()} record (it contains: "
                                    f"{', '.join(sorted(msgs)) or 'nothing'}).")
                _HRRR_SFC_CACHE[k] = (None if m is None
                                      else _grib_subset(*m, list(wm.EXTENT)))
        finally:
            try:
                os.unlink(path)
            except OSError:
                pass
    return {k: _HRRR_SFC_CACHE.get(k) for k in need}


def _hrrr_off_thredds_span():
    """Should THIS REQUEST read HRRR off NOMADS instead of the F18-capped
    THREDDS feed? Decided by the WHOLE request (the animation window), never
    the current frame: a 1-48 loop must not switch feeds at F19, where the
    CONUS THREDDS mesh (stride 3) would visibly sharpen into NOMADS' native
    2.5 km mid-animation. Same rule the APCP router uses."""
    if MODEL != 'hrrr':
        return False
    if HRRR_NOMADS_RUN:
        return True     # THREDDS doesn't carry this cycle at ANY hour yet
    end = float(FHR)
    if HOURS_SPAN and RUN_DT is not None:
        end = max(end, (HOURS_SPAN[1] - RUN_DT).total_seconds() / 3600.0)
    return end > int(_md().get('thredds_max_fhr', _md()['max_fhr']))


# ====================================================================
#  THE FROSTBYTE BLEND  --  a global base with a 3 km tier laid over it
# ====================================================================
# Every other chart this engine draws is ONE model, whole, and the header
# says so. The blend is the exception, and it had to be built rather than
# chosen: "FrostByte Blend" on CONUS used to mean nothing more than picking
# the finest model whose horizon covered the window, so an F048 frame was the
# RRFS alone -- 3 km everywhere it reaches and a hard Lambert domain edge with
# extrapolation streaks hanging off it where it does not. Evan, 2026-09-19,
# pointing at that seam over the western Atlantic: "so what blend is the
# frostbyte blend for the forecast section over CONUS? this just says its the
# RRFS".
#
# So it is a COMPOSITE now, the same shape the analysis side and the OCONUS
# adapters already had: the GFS underneath the whole frame, the RRFS 3 km
# feathered over it wherever the RRFS truly has data (wm.feather_tier_2d),
# and the horizon of the pair is the RRFS's F060 -- the blend goes only as
# far as its shortest model.
#
# HOW A TIER FETCH WORKS. Every field road in this module reads the module's
# own MODEL / RUN_DT / FHR, so the tier is fetched by RUNNING THE SAME ROAD
# AGAIN with those three swapped (_as_tier) to the RRFS cycle whose forecast
# hour lands on the SAME VALID_DT. Nothing else learns a second model: the
# base fetcher, the units, the display regrid and the plot are one code path
# that happens to be called twice.
BLEND = False           # --blend: draw this frame as the FrostByte Blend
COMMAND = None          # the product being drawn; main() sets it
_TIER_DEPTH = 0         # > 0 while a tier fetch is in flight (no recursion)

# The tier is the RRFS. What it cannot build keeps the single model it always
# had -- the parcel and shear family (no profile stack on the RRFS), the
# HRRR's own smoke and synthetic-satellite fields, the sub-hourly fans, and
# vis/ceil, whose fields ARE in the RRFS file but which this engine has no
# RRFS road to yet. On those the blend is the HRRR, whole, and the header
# names it; frostbyte_gui._BLEND_HRRR_ONLY is the same list on the other side.
_BLEND_NO_RRFS = frozenset(
    {'simsat', 'simwv', 'smoke', 'smokecol', 'vis', 'ceil',
     'sbcape', 'mlcape', 'mucape', 'shear1', 'shear3'})
# ...and the products that are a DIFFERENT model outright (air quality, dust),
# where "blend" can only mean the plain base.
_BLEND_FOREIGN = frozenset({'pm25', 'ozone', 'geosdust', 'geosaod', 'dust'})
# ...and the products where there is nothing to lay the tier OVER, because the
# base has no honest version of the field. The GFS parameterizes its
# convection, so its reflectivity is a smooth smear whatever the feed says --
# _need_cam refuses it outright. A composite of a real 3 km storm field and a
# parameterized one would be worse than either: the blend is the tier alone
# here, and blank past its domain, which is the truth about where a
# convection-allowing model has something to say.
_BLEND_TIER_ALONE = frozenset({'refc'})
BLEND_TIER_MODEL = 'rrfs'
BLEND_TIER_MAX_FHR = 60


def blend_tier():
    """The model riding over the base on THIS chart, or None.

    None during a tier fetch, so a road that calls another road cannot start
    a second tier inside the first."""
    if not BLEND or _TIER_DEPTH:
        return None
    cmd = COMMAND
    if cmd in _BLEND_NO_RRFS or cmd in _BLEND_FOREIGN or cmd in _SUBH:
        return None
    if MODEL == BLEND_TIER_MODEL:
        return None                   # already the tier; nothing to lay over
    return BLEND_TIER_MODEL


# The Blend's products whose GFS road is UCAR's and nowhere else: the winter
# totals and the 24-h extremes walk every bucket of the run through THREDDS
# (_winter_feed_ok), and the parcel family reads THREDDS's isobaric profile.
# These stay on the GFS's 3-hour steps; frostbyte_gui.BLEND_3H mirrors it.
_GFS_HOURLY_NO = frozenset(
    {'sn6', 'sn12', 'sn24', 'sntot', 'snk6', 'snk12', 'snk24', 'snktot',
     'fzra', 'snod', 'snowchg', 'tmax24', 'tmin24', 'hgtchg500'})


def _gfs_hourly_hour(h):
    """True when hour `h` of THIS chart is a Blend frame between UCAR's GFS
    steps, whose base is read off NOMADS's hourly files (GFS_HOURLY).

    Only under a tier, and only to the tier's horizon: the point is to keep
    step with the RRFS, and a GFS alone has UCAR's ladder."""
    h = int(h)
    return (MODEL == 'gfs' and BLEND and blend_tier() is not None
            and COMMAND not in _GFS_HOURLY_NO
            and COMMAND not in _PROFILE_CMDS
            and h % 3 != 0
            and 0 < h <= min(GFS_HOURLY['max_fhr'], BLEND_TIER_MAX_FHR))


_tier_run_cache = {}


def _tier_run_for(model, valid_dt):
    """(cycle, fhr) of the newest `model` run whose posted forecast hour
    lands ON valid_dt, or None.

    Walks back from min(valid, now) -- from the valid hour alone a forecast
    target only ever tries cycles that have not run yet -- and probes the
    tiny .idx rather than trusting the clock, because a cycle's far hours
    post for an hour or more after its near ones."""
    key = (model, valid_dt.replace(minute=0, second=0, microsecond=0))
    if key in _tier_run_cache:
        return _tier_run_cache[key]
    md = MODELS[model]
    now = datetime.now(timezone.utc)
    start = min(key[1], now.replace(minute=0, second=0, microsecond=0))
    cycles = md.get('cycles', tuple(range(24)))
    tpl = (md.get('idx') or {}).get('prs') or md.get('file_tpl')
    out = None
    for back in range(0, 30):
        cyc = start - timedelta(hours=back)
        if cyc.hour not in cycles:
            continue
        if cyc > now - timedelta(hours=md.get('latency_h', 2)):
            continue
        fhr = int(round((key[1] - cyc).total_seconds() / 3600.0))
        if not (0 <= fhr <= min(md['max_fhr'], BLEND_TIER_MAX_FHR)):
            continue
        url = (md['pub'].format(ymd=cyc.strftime('%Y%m%d'), hh=cyc.hour)
               + tpl.format(hh=cyc.hour, fhr=fhr) + '.idx')
        if _nomads_posted(url, cyc, tries=1):
            out = (cyc, fhr)
            break
    _tier_run_cache[key] = out
    if out is None:
        logging.info(f"Blend: no {md['label']} run reaches "
                     f"{key[1]:%Y-%m-%d %HZ}; this frame is the base alone.")
    else:
        logging.info(f"Blend tier: {md['label']} {out[0]:%Y-%m-%d %HZ} "
                     f"F{out[1]:03d}, valid {key[1]:%Y-%m-%d %HZ}.")
    return out


@contextlib.contextmanager
def _as_tier(model, dom=None):
    """Run the enclosed fetch AS `model`, on its own cycle, at the same valid
    time. Restores every global on the way out, including after a throw --
    half a swap left behind would title the next chart with the tier's name.

    The RRFS tier also takes the sector's own domain (Alaska, Hawaii, Puerto
    Rico). The base of the blend is the GFS, which has no domain, so
    _apply_sector left MODEL_DOMAIN empty and the tier was reading the CONUS
    file over every box. `dom` names one grid outright -- the overview lays
    all four, one fetch each (_tier_domains)."""
    global MODEL, RUN_DT, FHR, _TIER_DEPTH, HRRR_NOMADS_RUN, MODEL_DOMAIN
    run = _tier_run_for(model, VALID_DT) if VALID_DT is not None else None
    if run is None:
        yield False
        return
    save = (MODEL, RUN_DT, FHR, HRRR_NOMADS_RUN, MODEL_DOMAIN)
    MODEL, RUN_DT, FHR = model, run[0], run[1]
    HRRR_NOMADS_RUN = False
    if (MODELS.get(model, {}).get('domains') is not None
            and (dom or SECTOR_RRFS_DOM)):
        MODEL_DOMAIN = dom or SECTOR_RRFS_DOM
    _TIER_DEPTH += 1
    try:
        yield True
    finally:
        MODEL, RUN_DT, FHR, HRRR_NOMADS_RUN, MODEL_DOMAIN = save
        _TIER_DEPTH -= 1


def _mosaic_domains():
    """Walk the REST of the active model's grids inside this frame, with the
    suite pointed at each in turn -- for a chart that is the RRFS alone on
    the overview. Yields nothing anywhere else, and nothing under the blend
    (there the grids are tiers: _tier_domains). MODEL_DOMAIN is put back
    after every step, a throw in the caller's body included."""
    global MODEL_DOMAIN
    if (not SECTOR_RRFS_MORE or _TIER_DEPTH
            or not MODELS.get(MODEL, {}).get('domains')):
        return
    for dom in SECTOR_RRFS_MORE:
        save, MODEL_DOMAIN = MODEL_DOMAIN, dom
        try:
            yield dom
        finally:
            MODEL_DOMAIN = save


def _tier_domains():
    """Every grid of the tier inside this frame, in the order they are laid:
    the sector's own (None is the CONUS file), then the rest. One entry
    everywhere but the overview."""
    return (SECTOR_RRFS_DOM,) + tuple(
        d for d in SECTOR_RRFS_MORE if d != SECTOR_RRFS_DOM)


def _pct(share):
    """A tier's share of the frame, for the log. Hawaii is a third of a
    percent of the overview, and "0%" reads as a grid that did not land."""
    return "<1%" if 0.0 < share < 0.005 else f"{100.0 * share:.0f}%"


def _tier_name(tier_model, dom):
    md = MODELS[tier_model]
    return ((md.get('domains') or {}).get(dom or '') or {}).get('label') \
        or md['label']


def _each_tier(tier_model, fetch, what):
    """(dom, the tier's answer or None), once per grid of the tier in this
    frame. `fetch` runs INSIDE the swap, so it reads the tier's own MODEL,
    cycle, hour and domain. One grid failing -- Hawaii not posted yet, a
    window its run does not reach -- costs that grid and nothing else."""
    for dom in _tier_domains():
        tier = None
        with _as_tier(tier_model, dom) as on:
            if on:
                try:
                    tier = fetch()
                except Exception as e:                        # noqa: BLE001
                    logging.warning(f"Blend: no {_tier_name(tier_model, dom)}"
                                    f" {what} ({e}); the base carries it.")
        yield dom, tier


def tiered_2d(fetch, *a, **k):
    """`fetch` -> (field2d, lat2d, lon2d), run as the blend.

    The base's answer with the tier's feathered over it, on one display mesh
    (wm.feather_tier_2d). Not blending -- the switch off, this product has no
    tier, no RRFS run reaches the hour, the tier throws -- gives the base's
    own answer back untouched, on its own native mesh, so every caller reads
    one shape and a blend that cannot be made is a chart rather than a hole."""
    base = fetch(*a, **k)
    tier_model = blend_tier()
    if base is None or base[0] is None or tier_model is None:
        return base
    out = base
    for dom, tier in _each_tier(tier_model, lambda: fetch(*a, **k),
                                'field for this frame'):
        out = _over_base(out, tier, tier_model, dom)
    return out


def tiered_accum(fetch, kind, h0, h1):
    """An ACCUMULATION window, blended. Same idea as tiered_2d, except the
    window has to be re-expressed in the TIER's forecast hours: a GFS F048
    six-hour bucket is (42, 48) of the GFS run and some other pair entirely
    of the RRFS cycle that happens to be valid at the same time. The shift
    is the difference between the two runs' hours for this frame, which is
    what _as_tier has just worked out."""
    base = fetch(kind, h0, h1)
    tier_model = blend_tier()
    if base is None or base[0] is None or tier_model is None:
        return base
    base_fhr = FHR

    def _window():
        shift = FHR - base_fhr           # read inside the swap
        lo, hi = float(h0) + shift, float(h1) + shift
        if lo < -_BND_TOL:
            logging.info(f"Blend: this window reaches back before the "
                         f"{MODELS[tier_model]['label']} run began; the "
                         f"base carries it.")
            return None
        return fetch(kind, max(0.0, lo), hi)

    out = base
    for dom, tier in _each_tier(tier_model, _window,
                                'accumulation for this window'):
        out = _over_base(out, tier, tier_model, dom)
    return out


def _over_base(base, tier, tier_model, dom=None):
    """The shared tail of tiered_2d / tiered_accum: feather, log, and fall
    back to the base whenever the tier did not arrive. `base` may be the
    last grid's answer, already on the display mesh -- feather_tier_2d takes
    it as it is, so four grids are not four smoothings of the first."""
    name = _tier_name(tier_model, dom)
    if tier is None or tier[0] is None:
        logging.info(f"Blend: no {name} field for this frame; the "
                     f"{_md()['label']} carries it alone there.")
        return base
    f, gy, gx, share = wm.feather_tier_2d(base, tier, list(wm.EXTENT), res=0.1)
    if f is None:
        return base
    if share <= 0.0:
        return f, gy, gx                 # that grid is not in this frame
    logging.info(f"Blend: {name} over {_md()['label']} "
                 f"({_pct(share)} of frame at full tier).")
    _note_blend(share)
    return f, gy, gx


def blend_surface_over(extent, grids):
    """The blend's SURFACE road: (temp_f, dp_f, u_kt, v_kt, mslp) with the
    tier's laid over them.

    The tier goes through the SAME per-kind fetch and the SAME display
    regrid the base just used, so the two land on one 0.1 deg mesh and the
    blend is arithmetic rather than another interpolation.
    _surface_to_display hands back its own coverage mask, which is eroded a
    few more cells and blurred into the seam's weight -- the domain edge of a
    3 km model is a hard line with extrapolation streaks on it, and this is
    where they stop being drawn."""
    tier_model = blend_tier()
    if tier_model is None:
        return grids

    def _surface():
        traw = {'thredds': _thredds_surface,
                'nomads_filter': _nomads_surface,
                'ecmwf': _ecmwf_surface,
                'icon': _icon_surface,
                'msc': _msc_surface,
                'ukmo': _ukmo_surface}[_md()['kind']](extent)
        if traw and traw.get('t_k') is not None:
            return _surface_to_display(traw, extent)
        return None

    for dom, got in _each_tier(tier_model, _surface, 'surface for this hour'):
        grids = _lay_surface(grids, got, _tier_name(tier_model, dom))
    return grids


def _lay_surface(grids, got, name):
    """One grid of the tier's surface over `grids`; `grids` back when it did
    not arrive or does not reach this frame."""
    if got is None:
        logging.info(f"Blend: no {name} surface this frame; the "
                     f"{_md()['label']} carries it alone there.")
        return grids
    from scipy.ndimage import binary_erosion
    cover = got[7]
    er = binary_erosion(np.asarray(cover, dtype=bool), iterations=4,
                        border_value=0)
    if not np.any(er):
        return grids
    w = np.clip(gaussian_filter(er.astype('float32'), sigma=2.5), 0.0, 1.0)
    out = []
    for base_f, tier_f in zip(grids, got[2:7]):
        if base_f is None or tier_f is None:
            out.append(base_f)
            continue
        t = np.asarray(tier_f, dtype='float64')
        b = np.asarray(base_f, dtype='float64')
        # WHERE THE TIER IS NOT, THE BASE IS -- said with np.where, not with
        # arithmetic. _surface_to_display NaNs everything outside its
        # model's coverage on purpose, and a weighted sum does not care that
        # the weight is zero: 0.0 * nan is nan, so mixing straight punched
        # the RRFS domain's shape out of the GFS underneath it and the chart
        # came back masked to the tier -- exactly the hole the blend exists
        # to fill.
        ww = np.where(np.isfinite(t), w, 0.0)
        out.append(np.where(ww > 0.0,
                            ww * np.nan_to_num(t) + (1.0 - ww) * b, b))
    share = float(np.mean(w > 0.5))
    logging.info(f"Blend: {name} surface over {_md()['label']} "
                 f"({_pct(share)} of frame at full tier).")
    _note_blend(share)
    return tuple(out)


def tierable(fn):
    """Mark a (field2d, lat2d, lon2d) fetcher as one the blend rides.

    A DECORATOR rather than a wrapper at every call site: _fetch_mslp_hpa
    alone is read by nine products, and a road blended at eight of them is
    worse than one blended at none -- the isobars on a 3 km fill would be the
    global's, and only on some charts. tiered_2d is handed the UNdecorated
    function, so the tier fetch cannot re-enter this."""
    @functools.wraps(fn)
    def go(*a, **k):
        return tiered_2d(fn, *a, **k)
    go.base = fn
    return go


def tierable_accum(fn):
    """...and the same for an accumulation fetcher, whose window has to be
    moved into the tier's own forecast hours (see tiered_accum)."""
    @functools.wraps(fn)
    def go(kind, h0, h1):
        return tiered_accum(fn, kind, h0, h1)
    go.base = fn
    return go


def tiered_wind(fn):
    """The 10 m wind pair, blended on ONE seam.

    u and v are feathered with the same weight, which is what keeps the
    direction honest across the seam: mixed independently they can disagree
    and turn the barbs through a band of nonsense a degree wide."""
    @functools.wraps(fn)
    def go(*a, **k):
        base = fn(*a, **k)
        tier_model = blend_tier()
        if base is None or base[0] is None or tier_model is None:
            return base
        ext = list(wm.EXTENT)
        out = base
        for dom, tier in _each_tier(tier_model, lambda: fn(*a, **k),
                                    '10 m wind this hour'):
            if tier is None or tier[0] is None:
                continue
            fu, gy, gx, share = wm.feather_tier_2d(
                (out[0], out[2], out[3]), (tier[0], tier[2], tier[3]), ext,
                res=0.1)
            fv, _, _, _ = wm.feather_tier_2d(
                (out[1], out[2], out[3]), (tier[1], tier[2], tier[3]), ext,
                res=0.1)
            if fu is None or fv is None:
                continue
            out = (fu, fv, gy, gx)
            if share <= 0.0:
                continue
            logging.info(f"Blend: {_tier_name(tier_model, dom)} 10 m wind "
                         f"over {_md()['label']} ({_pct(share)} at "
                         f"full tier).")
            _note_blend(share)
        return out
    go.base = fn
    return go


_BLEND_SHARE = None       # the last frame's tier share, for the header


def _note_blend(share):
    global _BLEND_SHARE
    _BLEND_SHARE = max(_BLEND_SHARE or 0.0, float(share))
    # ...and tell the header what this frame really is, for the products
    # that built their title BEFORE fetching anything (run_thickness hands
    # wm.run_thickness_pipeline a finished string and only then blends). The
    # header is the last thing drawn, so a swap left there is always applied
    # after the data is in. See weather_maps.FRAME_MODEL_SWAP.
    pair = blend_label()
    if pair:
        wm.FRAME_MODEL_SWAP = (_md()['label'], pair)


def _reset_blend_share():
    """A new frame has not blended anything yet. Without this the hour that
    followed a blended one would inherit its title, and a fan whose late
    hours ran past the tier would be titled as the blend the whole way."""
    global _BLEND_SHARE
    _BLEND_SHARE = None
    wm.FRAME_MODEL_SWAP = None


def blend_label():
    """What to call the model on a blended frame, or None when this frame is
    the base alone -- in which case it is titled as the base, which is what
    it is.

    Two ways a frame can have blended, because there are two roads: this
    module's own 2-D tiers (_note_blend), and wm.blend_upper_air_models
    laying UA_EXTRA_TIERS over the base, which reports through its own tag.
    A source line built after an upper-air fetch has to see the second one
    too, or the ~40 charts that go through _pipe would name the base."""
    if not BLEND:
        return None
    if _BLEND_SHARE:
        return f"{MODELS[BLEND_TIER_MODEL]['label']}/{MODELS['gfs']['label']}"
    ua = getattr(wm, '_UA_SOURCE_TAG', '') or ''
    if '/' in ua and ua.rsplit('/', 1)[-1] == _md()['label']:
        return ua
    return None


def _nam3k_bucket(kind, fhr):
    """The nest's native precip bucket ENDING at ``fhr`` (mm since the last
    3-hourly reset). kind 'apcp'|'ncpcp'. Cached per hour — cumulative sums
    and animations revisit the same boundary files repeatedly. Keyed by the
    model and cycle too: under the Blend a frame reads two models' files on
    this road at the same hour."""
    ck = (_model_tag(), RUN_DT, kind, int(fhr))
    if ck in _N3K_CACHE:
        return _N3K_CACHE[ck]
    var = {'apcp': 'var_APCP', 'ncpcp': 'var_NCPCP'}[kind]
    names = {'apcp': ('tp', 'apcp'), 'ncpcp': ('lsp', 'ncpcp')}[kind]
    got = _nam3k_field({'lev_surface': 'on', var: 'on'}, names,
                       fhr=fhr, what=kind.upper())
    if got is not None:
        v, la, lo = got
        got = (np.clip(np.nan_to_num(v, nan=0.0), 0.0, None), la, lo)
    _N3K_CACHE[ck] = got
    return got


def _nam3k_cum(kind, h):
    """Run-cumulative nest precip at hour ``h`` by summing the 3-h bucket
    closers (f03, f06, ...) plus the partial bucket when h isn't a multiple
    of 3. Returns (mm2d, lat2d, lon2d), zeros for h == 0, or None on a
    failed boundary fetch. kind 'total'|'conv' (conv = APCP - NCPCP; the
    nest carries no ACPCP)."""
    h = int(h)
    if h <= 0:
        return 'ZERO'
    if _md().get('idx'):
        # The RRFS posts its RUN TOTAL beside the hourly bucket in every file
        # ("0-12 hour acc fcst" next to "11-12 hour acc fcst"), so hour h is
        # one message, not a walk -- and walking its files as if they were
        # the nest's 3-hour buckets summed totals on top of totals (the first
        # chart read 27.7 inches in twelve hours). The convective share
        # comes down it only for the GFS's hourly road (GFS_HOURLY), whose
        # file keeps ACPCP's run total beside APCP's; every other model on
        # it resolves its convection or posts no ACPCP, and _cprecip_gap()
        # turns their 'conv' request away before this is called.
        conv = kind == 'conv'
        ck = (_model_tag(), RUN_DT, 'cum-conv' if conv else 'cum', h)
        if ck not in _N3K_CACHE:
            var = 'ACPCP' if conv else 'APCP'
            got = _nam3k_field({'lev_surface': 'on', f'var_{var}': 'on',
                                '_time_re': r'^0-\d+ (hour|day) acc'},
                               ('acpcp',) if conv else ('tp', 'apcp'),
                               fhr=h, what=f'{var} run total')
            if got is not None:
                got = (np.clip(np.nan_to_num(got[0], nan=0.0), 0.0, None),
                       got[1], got[2])
            _N3K_CACHE[ck] = got
        return _N3K_CACHE[ck]
    hours = list(range(3, (h // 3) * 3 + 1, 3))
    if h % 3:
        hours.append(h)
    if not hours:
        return 'ZERO'
    if len(hours) > 4:
        logging.info(f"    Summing {len(hours)} {_md()['label']} bucket files "
                     f"for F{h:03d} (one-time; boundary hours are cached)...")
    total = la = lo = None
    for hh in hours:
        got = _nam3k_bucket('apcp', hh)
        if got is None:
            return None
        b, la, lo = got
        if kind == 'conv':
            gotn = _nam3k_bucket('ncpcp', hh)
            if gotn is None:
                return None
            b = np.clip(b - gotn[0], 0.0, None)
        total = b.copy() if total is None else total + b
    return total, la, lo


# ---------------------- ECMWF surface fields --------------------------
def _ecmwf_sfc_field(param, fhr_snapped):
    """One open-data surface param at a (pre-snapped) step, cached."""
    ck = (param, int(fhr_snapped))
    if ck in _EC_SFC_CACHE:
        return _EC_SFC_CACHE[ck]
    path = _ecmwf_fetch_grib(RUN_DT, int(fhr_snapped),
                             [dict(param=param, levtype='sfc')])
    try:
        msgs = _read_grib_messages(path)
        got = next((msgs[n] for n in (param,) if n in msgs), None)
        if got is None and len(msgs) == 1:
            got = next(iter(msgs.values()))
        if got is None:
            logging.error(f"The ECMWF file the server sent back has no "
                          f"'{param}' field in it (it contains: "
                          f"{', '.join(sorted(msgs)) or 'nothing usable'}). "
                          f"This usually means the run is still being "
                          f"posted — try again shortly.")
            out = None
        else:
            out = _grib_subset(*got, list(wm.EXTENT))
        _EC_SFC_CACHE[ck] = out
        return out
    finally:
        try:
            os.unlink(path)
        except OSError:
            pass


# ---------------------- accumulation master switch --------------------
def _accum_cadence():
    """The model's precip-accumulation cadence (hours) at the current FHR."""
    if MODEL == 'gfs':
        return 3            # to F384; see the feed notes above the QPF family
    if MODEL == 'nam':
        return 3            # NOAAPort APCP is 3-hourly even where NAM is hourly
    if MODEL in ('hrrr', 'nam3k', 'rrfs'):
        return 1
    if MODEL == 'ukmo':
        # 3 h windows where it posts hourly too: an hourly bucket chart is
        # 168 frames of noise, and the GDPS beside it draws 3 h
        return 6 if FHR > 144 else 3
    return _md().get('step_h') or (6 if FHR > 144 else 3)   # aifs / ecmwf


def _snap_to_cadence():
    """Precip windows only exist on the accumulation cadence; snap the frame
    hour onto it (the _snap_ecmwf treatment, applied model-wide) and keep
    FHR / VALID_DT / titles / filenames consistent."""
    global FHR, VALID_DT
    # The GFS's hourly road (GFS_HOURLY) posts a run total every hour, so a
    # Blend frame between UCAR's steps IS on its cadence: its window keeps
    # the GFS's 3 hours (_accum_cadence), ending at the frame's own hour.
    step = 1 if (MODEL == 'gfs' and GFS_HOURLY_ON) else _accum_cadence()
    F = min(int(round(FHR / float(step))) * step, _md()['max_fhr'])
    if F != FHR:
        logging.warning(f"{_md()['label']} precip is {step}-hourly here; "
                        f"using F{F:03d} for requested F{FHR:03d}.")
        FHR = F
        if RUN_DT is not None:
            VALID_DT = RUN_DT + timedelta(hours=F)
    return F


_HRRR_TOT_CACHE = {}   # fhr -> (run_total_mm, lat2d, lon2d)


def _hrrr_apcp_nomads(h0, h1):
    """HRRR precip window off NOMADS for hours the UCAR THREDDS feed can't
    reach (the NOAAPort subset stops at F18 on EVERY cycle; the wrfsfc files
    on NOMADS run to F48 on 00/06/12/18Z). Each file carries TWO APCP
    messages — the run-total '0-X hour acc' and the 1-h bucket — with the
    SAME shortName, so this reader keys on stepRange instead of the
    shortName-keyed _read_grib_messages (which would keep whichever came
    last). Window = total(h1) - total(h0); run-totals are cached per hour
    (animations re-difference for free)."""
    def total_at(fhr):
        fhr = int(fhr)
        if fhr == 0:
            return 0.0, None, None
        if fhr in _HRRR_TOT_CACHE:
            return _HRRR_TOT_CACHE[fhr]
        path = _nomads_grib({'var_APCP': 'on', 'lev_surface': 'on'}, fhr, box=_fetch_box())
        try:
            got = None
            try:
                import eccodes as ec
                with open(path, 'rb') as fh:
                    while True:
                        gid = ec.codes_grib_new_from_file(fh)
                        if gid is None:
                            break
                        try:
                            if str(ec.codes_get(gid, 'stepRange')) == f"0-{fhr}":
                                ni = ec.codes_get(gid, 'Ni')
                                nj = ec.codes_get(gid, 'Nj')
                                vals = np.asarray(
                                    ec.codes_get_array(gid, 'values'),
                                    dtype='float64').reshape(nj, ni)
                                # Same coded-missing handling as
                                # _read_grib_messages: the NOMADS subregion
                                # crop marks out-of-box cells with the
                                # message's missingValue (often 9999), which
                                # would survive |v|>1e15 and difference into
                                # phantom 9999-mm precip.
                                try:
                                    mv = float(ec.codes_get(gid, 'missingValue'))
                                    vals[vals == mv] = np.nan
                                except Exception:
                                    pass
                                vals[np.abs(vals) > 1e15] = np.nan
                                lats = ec.codes_get_array(gid, 'latitudes').reshape(nj, ni)
                                lons = ec.codes_get_array(gid, 'longitudes').reshape(nj, ni)
                                got = (vals, lats, lons)
                        finally:
                            ec.codes_release(gid)
            except ImportError:
                pygrib = _pygrib_or_raise()
                with pygrib.open(path) as g:
                    for msg in g:
                        if int(getattr(msg, 'startStep', -1)) == 0 and \
                                int(getattr(msg, 'endStep', -1)) == fhr:
                            lats, lons = msg.latlons()
                            vals = np.ma.filled(np.ma.masked_invalid(
                                np.ma.asarray(msg.values, dtype='float64')), np.nan)
                            got = (vals, lats, lons)
            if got is None:
                raise RuntimeError(f"no 0-{fhr} h APCP record in the reply")
            v, la, lo = _grib_subset(*got, list(wm.EXTENT))
            entry = (np.clip(np.nan_to_num(v, nan=0.0), 0.0, None), la, lo)
            _HRRR_TOT_CACHE[fhr] = entry
            return entry
        finally:
            try:
                os.unlink(path)
            except OSError:
                pass

    t1, la, lo = total_at(h1)
    t0, _, _ = total_at(h0)
    amt = t1 - (t0 if not np.isscalar(t0) else 0.0)
    why = ("UCAR hasn't relayed this cycle yet" if HRRR_NOMADS_RUN
           else "THREDDS feed stops at F18")
    logging.info(f"    HRRR window F{int(h0):03d}→F{int(h1):03d} via NOMADS "
                 f"run-total differencing ({why}).")
    return np.clip(amt, 0.0, None), la, lo


# ---------------------- the NBM's 6-hour buckets ----------------------
# The NBM posts no run total. Rain (APCP), snow (ASNOW, by the blend's own
# snow-to-liquid ratio) and ice (FICEAC, the FRAM accretion model) each come
# as a 1-hour bucket and, at every hour that is a multiple of six, a 6-hour
# one -- so any window on the 6-hour ladder is a sum of those, one small
# message per file, each kept on disk once fetched.
_NBM_BUCKETS = {}


def _bucket6_road():
    """True when the active model's precipitation comes down _nbm_accum's
    6-hour bucket walk rather than a run total.

    ONE expression, read by the dispatch in fetch_accum_precip and by nothing
    else that could disagree with it: the `bucket6` trait, plus the NBM, which
    has the shape without the flag (it posts no run total at all, so every one
    of its products is already on this road)."""
    return bool(_md().get('bucket6')) or MODEL == 'nbm'


def _nbm_accum(var, names, h0, h1, what):
    """Sum of the NBM's 6-h `var` buckets over (h0, h1] -> (field, lat2d,
    lon2d) in the variable's own units, or None (reason logged)."""
    h0, h1 = int(round(h0)), int(round(h1))
    if h0 % 6 or h1 % 6 or h1 <= h0:
        logging.error(f"The {_md()['label']} accumulates in 6-hour buckets, so "
                      f"a window has to start and end on a multiple of 6 "
                      f"(asked: F{h0:03d} to F{h1:03d}).")
        return None
    total = la = lo = None
    for end in range(h0 + 6, h1 + 1, 6):
        ck = (var, end)
        if ck not in _NBM_BUCKETS:
            got = _nam3k_field(
                {'lev_surface': 'on', f'var_{var}': 'on',
                 '_time_re': rf'^{end - 6}-{end} hour acc fcst$'},
                names, fhr=end, what=f'{what} F{end - 6:03d}-F{end:03d}')
            if got is not None:
                got = (np.clip(np.nan_to_num(got[0], nan=0.0), 0.0, None),
                       got[1], got[2])
            _NBM_BUCKETS[ck] = got
        got = _NBM_BUCKETS[ck]
        if got is None:
            return None
        total = got[0].copy() if total is None else total + got[0]
        la, lo = got[1], got[2]
    return total, la, lo


@tierable_accum
def fetch_accum_precip(kind, h0, h1):
    """Accumulated precip over (h0, h1] hours for the ACTIVE model, native
    grid. kind 'total'|'conv'. Returns (mm2d, lat2d, lon2d) or None (reason
    already logged)."""
    md = _md()
    h0, h1 = max(0.0, float(h0)), float(h1)
    if h1 <= h0 + 1e-6:
        logging.error("Empty accumulation window requested.")
        return None
    if kind == 'conv':
        # ONE gate for every road below (see _cprecip_gap): the models that
        # resolve their convection, the feeds that post no convective record
        # and the ones that post it in pieces this suite does not read. It is
        # the same function _unsupported_products() asks, so the refusal and
        # the launcher's table cannot drift apart.
        gap = _cprecip_gap()
        if gap:
            logging.error(gap)
            return None
    if md['kind'] == 'thredds':
        # UCAR's NOAAPort HRRR subset stops at F18 on EVERY cycle AND is
        # fetched at stride 3 (~7.5 km); the NOMADS wrfsfc files carry the
        # full horizon (F48 on synoptic cycles) at native 2.5 km plus
        # run-total APCP records -> difference those. Routing is decided by
        # the WHOLE request (HOURS_SPAN), not the current frame: a 0-48
        # animation must not switch grids mid-loop (frames after F18 would
        # visibly sharpen).
        span_end = h1
        if HOURS_SPAN and RUN_DT is not None:
            span_end = max(span_end,
                           (HOURS_SPAN[1] - RUN_DT).total_seconds() / 3600.0)
        if MODEL == 'hrrr' and (span_end > 18 or HRRR_NOMADS_RUN):
            try:
                return _hrrr_apcp_nomads(h0, h1)
            except Exception as e:
                logging.error(f"Couldn't download the HRRR rainfall data "
                              f"past hour 18: {e}")
                return None
        cands = _ACPCP_CANDS if kind == 'conv' else _APCP_CANDS
        return _thredds_accum_window(cands, h0, h1)
    if md['kind'] == 'msc':
        var = 'ConvectivePrecip-Accum' if kind == 'conv' else 'Precip-Accum'
        g1 = _msc_field(var, 'Sfc', fhr=int(round(h1)))
        if g1 is None:
            return None
        amt = np.asarray(g1[0], dtype='float64')      # kg m-2 since the run began
        if h0 > _BND_TOL:
            g0 = _msc_field(var, 'Sfc', fhr=int(round(h0)))
            if g0 is None or g0[0].shape != amt.shape:
                return None
            amt = amt - g0[0]
        return np.clip(amt, 0.0, None), g1[1], g1[2]
    if md['kind'] == 'ukmo':
        # the convective share was turned away above (_cprecip_gap): the run
        # posts convective RATES and no convective accumulation
        return _ukmo_accum(h0, h1)
    if md['kind'] == 'icon':
        g1 = _icon_mesh('tot_prec', 'TOT_PREC', fhr=int(round(h1)))
        if g1 is None:
            return None
        amt = g1[0]                        # kg m-2 since the run began
        if h0 > _BND_TOL:
            g0 = _icon_mesh('tot_prec', 'TOT_PREC', fhr=int(round(h0)))
            if g0 is None:
                return None
            amt = amt - g0[0]
        return np.clip(amt, 0.0, None), g1[1], g1[2]
    if _bucket6_road():
        # The bucket walk is a VARIABLE and a set of 6-hour windows, so the
        # convective share rides it wherever the model posts one: the CFS
        # keeps ACPCP beside APCP in the same pressure file, in the same
        # '0-6 hour acc fcst' shape (checked against the live .idx,
        # 2026-09-20). The bucket-6 models that post no ACPCP at all never
        # reach this line -- _cprecip_gap() turned them away above.
        if kind == 'conv':
            return _nbm_accum('ACPCP', ('acpcp',), h0, h1,
                              'convective precipitation')
        return _nbm_accum('APCP', ('tp', 'apcp'), h0, h1, 'precipitation')
    if md['kind'] == 'nomads_filter':
        c1 = _nam3k_cum(kind, h1)
        if c1 is None or isinstance(c1, str):   # failed fetch / empty window
            return None
        amt, la, lo = c1
        if h0 > _BND_TOL:
            c0 = _nam3k_cum(kind, h0)
            if c0 is None:
                return None
            if not isinstance(c0, str):          # 'ZERO' -> nothing to subtract
                amt = amt - c0[0]
        return np.clip(amt, 0.0, None), la, lo
    # ecmwf: tp is metres accumulated from F0 at every posted step, and the
    # CONVECTIVE share is the same shape under another name. The AIFS posts
    # 'cp' at every step it posts 'tp' (F006 through F360, checked against the
    # live index 2026-09-20), running from F0 and never above the total; the
    # IFS posts no cp at all, and _cprecip_gap() turned it away before this
    # line, so there is nothing to branch on here but the parameter's name.
    param = 'cp' if kind == 'conv' else 'tp'
    f1, f0 = _snap_ecmwf(h1), _snap_ecmwf(h0)
    if abs(f1 - h1) > _BND_TOL or abs(f0 - h0) > _BND_TOL:
        logging.error(f"The ECMWF only posts a forecast every 3 hours out to "
                      f"hour 144 and every 6 hours after that, so a total "
                      f"covering hour {h0:g} to hour {h1:g} can't be built "
                      f"from it.")
        return None
    got1 = _ecmwf_sfc_field(param, f1)
    if got1 is None:
        return None
    amt, la, lo = np.asarray(got1[0], dtype='float64'), got1[1], got1[2]
    if f0 > 0:
        got0 = _ecmwf_sfc_field(param, f0)
        if got0 is None:
            return None
        amt = amt - got0[0]
    # The IFS posts tp in METRES; the AIFS posts the same parameter in
    # kg m-2, which is millimetres already (its first chart here read a
    # 72-hour maximum of 3,433 inches). The model table says which, and the
    # AIFS's cp is in the same units as its tp -- measured 2026-09-20, a
    # 24-hour convective window peaking at 22 mm, about two thirds of the
    # total, where meters would have read as thousands of inches.
    return np.clip(amt * _md().get('tp_to_mm', 1000.0), 0.0, None), la, lo


@tierable
def _fetch_mslp_hpa():
    """MSLP (hPa) at VALID_DT on the active model's native mesh, for the
    isobar/H-L overlays -> (mslp2d, lat2d, lon2d) or None."""
    md = _md()
    if md.get('surface_only'):
        return None                       # the NBM posts no pressure at all
    if md['kind'] == 'msc':
        g = _msc_field('Pressure', 'MSL')
        return None if g is None else (_phys(g[0] / 100.0, 870.0, 1090.0),
                                       g[1], g[2])
    if md['kind'] == 'ukmo':
        g = _ukmo_field('pressure_at_mean_sea_level')
        return None if g is None else (_ukmo_phys(g[0] / 100.0, 870.0, 1090.0),
                                       g[1], g[2])
    if md['kind'] == 'icon':
        g = _icon_mesh('pmsl', 'PMSL')
        return None if g is None else (_phys(g[0] / 100.0, 870.0, 1090.0),
                                       g[1], g[2])
    try:
        if _hrrr_off_thredds_span():
            # THREDDS stops at F18, so every HRRR product that runs past it
            # (slpprecip, ptotal, simsat, refc) used to lose its isobars
            # there — MSLMA out of the same wrfsfc file keeps them.
            got = _hrrr_wrfsfc(('mslp',))['mslp']
            if got is None:
                return None
            return _phys(got[0] / 100.0, 870.0, 1090.0), got[1], got[2]
        if md['kind'] == 'thredds':
            got = _thredds_at_valid(_MSLP_CANDS)
            if got is None:
                return None
            p, la, lo = got
            return _phys(p / 100.0, 870.0, 1090.0), la, lo
        if md['kind'] == 'nomads_filter':
            got = _nam3k_field({'lev_mean_sea_level': 'on', 'var_PRMSL': 'on'},
                               ('prmsl', 'msl', 'mslet'), what='PRMSL')
            if got is None:
                return None
            return _phys(got[0] / 100.0, 870.0, 1090.0), got[1], got[2]
        got = _ecmwf_sfc_field('msl', _snap_ecmwf(FHR))
        if got is None:
            return None
        return _phys(got[0] / 100.0, 870.0, 1090.0), got[1], got[2]
    except Exception as e:
        logging.warning(f"MSLP overlay unavailable ({e}).")
        return None


@tiered_wind
def _fetch_wind10():
    """10 m u/v (m/s) at VALID_DT on the active model's native-ish mesh for
    the vector overlays -> (u, v, lat2d, lon2d) or None. Model stride is fine
    here — the arrows get decimated far below it anyway."""
    md = _md()
    if md['kind'] == 'msc':
        gu, gv = _msc_field('WindU', 'AGL-10m'), _msc_field('WindV', 'AGL-10m')
        if gu is None or gv is None:
            return None
        return (_phys(gu[0], -125.0, 125.0), _phys(gv[0], -125.0, 125.0),
                gu[1], gu[2])
    if md['kind'] == 'ukmo':
        u, v = _ukmo_wind('at_10m')
        if u is None:
            return None
        g = _ukmo_field('wind_speed_at_10m')
        return (_ukmo_phys(u, -125.0, 125.0), _ukmo_phys(v, -125.0, 125.0),
                g[1], g[2])
    if md['kind'] == 'icon':
        gu = _icon_mesh('u_10m', 'U_10M')
        gv = _icon_mesh('v_10m', 'V_10M')
        if gu is None or gv is None:
            return None
        return (_phys(gu[0], -125.0, 125.0), _phys(gv[0], -125.0, 125.0),
                gu[1], gu[2])
    try:
        if _hrrr_off_thredds_span():
            got = _hrrr_wrfsfc(('u', 'v'))
            if got['u'] is None or got['v'] is None:
                return None
            return (_phys(got['u'][0], -125.0, 125.0),
                    _phys(got['v'][0], -125.0, 125.0),
                    got['u'][1], got['u'][2])
        if md['kind'] == 'thredds':
            gu = _thredds_at_valid(['u-component_of_wind_height_above_ground'],
                                   vlevel=10.0)
            gv = _thredds_at_valid(['v-component_of_wind_height_above_ground'],
                                   vlevel=10.0)
            if gu is None or gv is None:
                return None
            return (_phys(gu[0], -125.0, 125.0), _phys(gv[0], -125.0, 125.0),
                    gu[1], gu[2])
        if md['kind'] == 'nomads_filter' and md.get('wind_sd'):
            # the NBM: speed and direction, turned into the u/v the arrows want
            path = _nomads_grib({'lev_10_m_above_ground': 'on',
                                 'var_WIND': 'on', 'var_WDIR': 'on'}, FHR, box=_fetch_box())
            try:
                msgs = _read_grib_messages(path)
                ms = next((msgs[n] for n in ('10si', 'ws') if n in msgs), None)
                mdir = next((msgs[n] for n in ('10wdir', 'wdir') if n in msgs),
                            None)
                if ms is None or mdir is None:
                    return None
                spd, la, lo = _grib_subset(*ms, list(wm.EXTENT))
                wd, _, _ = _grib_subset(*mdir, list(wm.EXTENT))
                rad = np.radians(wd)
                return (_phys(-spd * np.sin(rad), -125.0, 125.0),
                        _phys(-spd * np.cos(rad), -125.0, 125.0), la, lo)
            finally:
                try:
                    os.unlink(path)
                except OSError:
                    pass
        if md['kind'] == 'nomads_filter':
            path = _nomads_grib({'lev_10_m_above_ground': 'on',
                                 'var_UGRD': 'on', 'var_VGRD': 'on'}, FHR, box=_fetch_box())
            try:
                msgs = _read_grib_messages(path)
                mu = next((msgs[n] for n in ('10u', 'u10', 'u') if n in msgs), None)
                mv = next((msgs[n] for n in ('10v', 'v10', 'v') if n in msgs), None)
                if mu is None or mv is None:
                    return None
                u, la, lo = _grib_subset(*mu, list(wm.EXTENT))
                v, _, _ = _grib_subset(*mv, list(wm.EXTENT))
                return (_phys(u, -125.0, 125.0), _phys(v, -125.0, 125.0), la, lo)
            finally:
                try:
                    os.unlink(path)
                except OSError:
                    pass
        got_u = _ecmwf_sfc_field('10u', _snap_ecmwf(FHR))
        got_v = _ecmwf_sfc_field('10v', _snap_ecmwf(FHR))
        if got_u is None or got_v is None:
            return None
        return (_phys(got_u[0], -125.0, 125.0), _phys(got_v[0], -125.0, 125.0),
                got_u[1], got_u[2])
    except Exception as e:
        logging.warning(f"10 m wind overlay unavailable ({e}).")
        return None


# ---------------------- shared drawing pieces -------------------------
# Short-interval precip ramp (inches) — COD-style fine bins so 1-h HRRR
# cells and 3-h GFS swaths both read. Under 0.01" stays transparent.
_PR_LEVELS = [0.01, 0.05, 0.10, 0.15, 0.25, 0.35, 0.50, 0.75, 1.0, 1.5, 2.0, 3.0, 4.0]
_PR_COLORS = ['#9fd0f7', '#4f9be8', '#1f5fd0', '#8ee08e', '#3fbf3f', '#187f18',
              '#f7f754', '#f2c12e', '#ee7f2a', '#e02a2a', '#a01414', '#a03fd0']

# Storm-total / windowed-accumulation ramp (inches) — keep in sync with
# radar_mrms.py's _QPE_BOUNDS/_QPE_COLORS so model QPF and MRMS QPE read on
# the same scale (radar_mrms itself imports sat.py, too heavy to import here).
_QPF_BOUNDS = [0.01, 0.10, 0.25, 0.50, 0.75, 1.0, 1.5, 2.0,
               3.0, 4.0, 5.0, 6.0, 8.0, 10.0, 15.0, 20.0]
_QPF_COLORS = ['#b3f0b3', '#66e066', '#33cc33', '#009900',
               '#ffff66', '#ffcc33', '#ff9900', '#ff6600',
               '#ff0000', '#cc0000', '#990000',
               '#cc66ff', '#9933ff', '#6600cc', '#ffffff']

# NWS base-reflectivity ramp — keep in sync with radar_mrms.py's _DBZ_*.
_DBZ_BOUNDS = [5, 10, 15, 20, 25, 30, 35, 40, 45, 50, 55, 60, 65, 70, 75]
_DBZ_COLORS = ['#04e9e7', '#019ff4', '#0300f4', '#02fd02', '#01c501', '#008e00',
               '#fdf802', '#e5bc00', '#fd9500', '#fd0000', '#d40000', '#bc0000',
               '#f800fd', '#9854c6']


def _listed_cmap(colors, bounds, over=None):
    cmap = mcolors.ListedColormap(colors)
    cmap.set_under((0, 0, 0, 0))
    cmap.set_bad((0, 0, 0, 0))
    if over:
        cmap.set_over(over)
    return cmap, mcolors.BoundaryNorm(bounds, cmap.N)


def _ir_cmap():
    """The FrostByte IR enhancement — same node ramp as sat.py's
    _goes_ir_wv_cmap (Ch14 branch), so simulated satellite matches the real
    GOES products pixel-for-pixel. Returns (cmap, norm, ticks)."""
    node_levels = np.array([-110, -75, -65, -55, -45, -28, -20, -15,
                            25.999, 26, 56])
    node_colors = [(1., 1., 1.), (0., 0., 0.), (1., 0., 0.), (1., .5, 0.),
                   (0., 1., 0.), (0., 0., 1.), (.5, 0., .5), (1., 1., 1.),
                   (0., 0., 0.), (.7, .7, .7), (0., 0., 0.)]
    nn = (node_levels - node_levels.min()) / (node_levels.max() - node_levels.min())
    nn[0], nn[-1] = 0.0, 1.0
    cmap = mcolors.LinearSegmentedColormap.from_list(
        'fcst_ir_cmap', list(zip(nn, node_colors)))
    norm = mcolors.Normalize(vmin=-110, vmax=56)
    return cmap, norm, [-110, -75, -65, -55, -45, -28, -15, 26, 56]


def _wv_cmap():
    """The FrostByte water-vapor enhancement — same node ramp as sat.py's
    _goes_ir_wv_cmap (WV/Ch9 branch), so simulated WV matches the real GOES
    water-vapor products. Returns (cmap, norm, ticks, ticklabels)."""
    levels = np.array([0, -15.5, -30, -47, -75, -100, -109])
    C_RED, C_YELLOW, C_BLUE = (1., 0., 0.), (1., 1., 0.), (0., 0., 1.)
    C_WHITE, C_GREEN, C_TEAL, C_LB = (1., 1., 1.), (0., .5, 0.), (0., 1., 1.), (.5, .5, 1.)
    vmin_data, vmax_data = levels.min(), levels.max()
    nodes = np.flip((levels - vmin_data) / (vmax_data - vmin_data))
    node_colors = [C_RED, C_YELLOW, C_BLUE, C_WHITE, C_GREEN, C_TEAL, C_LB][::-1]
    nodes[0], nodes[-1] = 0.0, 1.0
    cmap = mcolors.LinearSegmentedColormap.from_list(
        'fcst_wv_cmap', list(zip(nodes, node_colors)))
    norm = mcolors.Normalize(vmin=vmin_data, vmax=vmax_data)
    ticks = np.sort(levels)
    labels = [f'{l:.1f}' if abs(l + 15.5) < 1e-6 else str(int(l)) for l in ticks]
    return cmap, norm, ticks, labels


def _cell_deg(lat2d):
    """Median mesh spacing in degrees (drives smoothing/window sizes so the
    same overlay code behaves on 0.25-deg GFS and 3-km Lambert meshes)."""
    d = np.nanmedian(np.abs(np.diff(np.asarray(lat2d, dtype='float64'), axis=0)))
    return float(d) if np.isfinite(d) and d > 1e-4 else 0.1


def _draw_mslp_overlay(ax, mslp_got, hl=True):
    """White house isobars + field-derived H/L markers on the native mesh.
    Port of the run_thickness_pipeline block with the window/smoothing sizes
    converted from cells to degrees, so 3-km meshes don't sprout a marker on
    every mesoscale wiggle."""
    if mslp_got is None:
        return
    mslp, la, lo = mslp_got
    dcell = _cell_deg(la)
    extra = max(0.0, 0.35 / dcell - 3.0)   # draw_isobars adds its own sigma=3
    p = wm._nan_gaussian(mslp, extra) if extra > 0.5 else mslp
    iso = wm.draw_isobars(ax, lo, la, p, np.arange(940, 1064, 4), fmt='%d mb')
    if not hl:
        return
    try:
        from scipy.ndimage import minimum_filter, maximum_filter

        import fb_pressure_centers as _hl
        ps = gaussian_filter(np.nan_to_num(p, nan=np.nanmedian(p)),
                             sigma=max(2.0, 0.3 / dcell))
        # 7.5-deg extrema window == the engine thickness chart's 75-cell
        # window on its 0.1-deg mesh (5 deg sprayed markers over flat
        # summer pressure fields).
        nb = int(np.clip(round(7.5 / dcell), 15, 301)) // 2 * 2 + 1
        edge = max(3, int(1.2 / dcell))
        found = []
        for flag, filt in (('L', minimum_filter(ps, size=nb)),
                           ('H', maximum_filter(ps, size=nb))):
            yy, xx = np.where(ps == filt)
            for y, x in zip(yy, xx):
                if not (edge <= y < ps.shape[0] - edge
                        and edge <= x < ps.shape[1] - edge):
                    continue
                found.append({'kind': flag, 'j': int(y), 'i': int(x)})
        # ONLY INSIDE A CLOSED ISOBAR, as on the engine's thickness chart (see
        # fb_pressure_centers.closed_isobar_filter). Tested on the surface
        # draw_isobars CONTOURED -- its own sigma=3 over p -- and not on the
        # finder's harder-smoothed copy, so the ring that passes a stamp is a
        # ring on the chart; before the dedupe, so a bump that fails cannot
        # shoulder out the real center beside it. Closure is judged over the
        # whole fetched mesh, which runs a few degrees past the frame, so an
        # isobar the IMAGE cuts off can still close; one the mesh itself cuts
        # counts while it is compact.
        # ...and over ground the sea-level reduction can be trusted on (the
        # terrain guard, fb_pressure_centers.TERRAIN_SOFT_M); no DEM, no guard.
        try:
            import fb_boxology
            elev = fb_boxology.sample_dem(lo, la)
        except Exception:
            elev = None
        closed = _hl.closed_isobar_filter(
            found, gaussian_filter(np.asarray(p, dtype='float64'), sigma=3.0),
            np.asarray(iso.levels, dtype=float), lo, la,
            extent=None, cut_ok=True, elev_m=elev)
        logging.info(f"H/L markers: {len(closed)} of {len(found)} pressure "
                     f"extrema stand inside a closed isobar.")
        placed = []
        for c in closed:
            flag, y, x = c['kind'], c['j'], c['i']
            color = '#FF4536' if flag == 'L' else '#2E7DFF'
            if any(abs(y - py) < nb // 2 and abs(x - px) < nb // 2
                   for py, px in placed):
                continue
            placed.append((y, x))
            ax.text(lo[y, x], la[y, x], flag, color=color, fontsize=26,
                    fontweight='bold', ha='center', va='center', zorder=6,
                    path_effects=wm.TEXT_OUTLINE,
                    transform=ccrs.PlateCarree(), clip_on=True)
            ax.text(lo[y, x], la[y, x] - 0.8, f"{ps[y, x]:.0f}",
                    color='white', fontsize=10, fontweight='bold',
                    ha='center', va='top', zorder=6,
                    path_effects=wm.TEXT_OUTLINE,
                    transform=ccrs.PlateCarree(), clip_on=True)
    except Exception as e:
        logging.warning(f"H/L markers skipped ({e}).")


# Arrow length easing (see _draw_wind_vectors). LEN_REF is the speed whose
# arrow keeps its true linear length; below it arrows are stretched, above it
# compressed, and LEN_MIN is the floor that keeps a near-calm grid point
# readable instead of a 4-pixel nub.
_ARROW_LEN_REF = 25.0        # kt — the pivot, drawn at its literal length
_ARROW_LEN_MIN = 11.0        # kt-equivalent — shortest arrow that still reads


def _draw_wind_vectors(ax, wind_got):
    """COD-style 10 m wind arrows: light gray with a thin black edge so they
    read over both the dark bed and bright echo cores. Decimated to a fixed
    on-screen density regardless of the source mesh.

    Length is EASED, not linear in knots. A straight kt->length mapping tuned
    so a 40 kt jet doesn't overrun the frame leaves the 3-6 kt boundary-layer
    winds that cover most of a daytime land mask drawing at a few pixels —
    they were on the chart all along, just too short to see, so the map read
    as 'arrows over water only'. sqrt easing about _ARROW_LEN_REF pulls the
    light end up without letting the strong end run away (50 kt lands at 35
    kt-equivalent), and _ARROW_LEN_MIN floors the near-calm points. Direction
    is untouched; longer still means stronger, it just isn't a scale you can
    measure a speed off of — which is what the source line now says."""
    if wind_got is None:
        return False
    u_ms, v_ms, la, lo = wind_got
    u_kt, v_kt = np.asarray(u_ms) * 1.94384, np.asarray(v_ms) * 1.94384
    # Decimate against the VISIBLE window, not the fetch mesh — the mesh
    # carries a cushion past the frame (and the whole of CONUS when no sector
    # is set), so counting its columns would thin a --sector zoom to a third
    # of the intended density. This also keeps the arrows put when a product
    # lifts its stride for texture (_hi_res_stride).
    vis = ((np.asarray(lo) >= wm.EXTENT[0]) & (np.asarray(lo) <= wm.EXTENT[1]))
    cols_vis = max(1, int(vis.any(axis=0).sum()))
    # 46 arrows across the FRAME, so a mesh that spans part of it gets that
    # part of them. Counted per mesh, the RRFS's Hawaii grid -- a twelfth of
    # the overview's width -- drew all 46 inside its own box and buried the
    # islands under them.
    lo_vis = np.asarray(lo)[vis]
    part = ((float(lo_vis.max()) - float(lo_vis.min()))
            / max(1e-6, wm.EXTENT[1] - wm.EXTENT[0])) if lo_vis.size else 1.0
    skip = max(1, int(round(cols_vis / max(1.0, 46.0 * min(1.0, part)))))
    u_kt, v_kt = u_kt[::skip, ::skip], v_kt[::skip, ::skip]
    # Re-length each vector along its own direction. Guard the divide so a
    # dead-calm point (spd == 0) has no direction to stretch and stays put.
    spd = np.hypot(u_kt, v_kt)
    eased = np.maximum(_ARROW_LEN_MIN,
                       np.sqrt(np.maximum(spd, 0.0) * _ARROW_LEN_REF))
    gain = np.where(spd > 0.05, eased / np.where(spd > 0.05, spd, 1.0), 0.0)
    ax.quiver(lo[::skip, ::skip], la[::skip, ::skip],
              u_kt * gain, v_kt * gain,
              transform=ccrs.PlateCarree(), color='#d4dae2',
              # Head geometry is in units of shaft WIDTH, so the old fat
              # 0.0015 shaft grew a head longer than a floored arrow — the
              # light-wind points came out as headless darts. A finer shaft
              # with a shorter head leaves a real tail at the floor and still
              # reads at 40 kt; it's also closer to the COD arrow.
              edgecolor='black', linewidth=0.35, width=0.0011,
              scale=1500, scale_units='width', headwidth=3.2,
              # minshaft=1.8 shrank the whole arrow — head and all — below
              # ~17 kt, double-penalizing exactly the light winds the easing
              # above is there to rescue. 1.0 (matplotlib's default) only
              # kicks in under the floor, where nothing is left to shrink.
              headlength=3.4, minshaft=1.0, zorder=2.6, alpha=0.95)
    return True


# Set by _overlay_thickness_lines: whether the boxology shading actually
# drew, so the source line can say so. A module global for the same reason
# weather_maps keeps DRAW_BOXOLOGY as one -- the product functions take no
# arguments, and a chart that silently shades without saying it did is how a
# reader ends up mistaking a diagnosis of the model for a forecast.
_BOXOLOGY_DREW = False


def _overlay_thickness_lines(ax):
    """Dashed 1000-500 hPa thickness contours (classic blue < 540 dam <= red,
    bold 540) via the engine's model-patched blender, and -- under --boxology --
    the advection boxes the two contour families cut the chart into.

    Best-effort: a failed fetch drops the lines, never the chart. Returns True
    when the lines drew; _BOXOLOGY_DREW says whether the shading did.

    WHY THE BOXOLOGY BELONGS ON A FORECAST CHART. --boxology has been accepted
    here since the flag was added and did nothing, because this product is a
    PORT of run_thickness_pipeline's block rather than a call into it, and only
    the analysis chart ever grew the shading. The identity behind it
    (fb_boxology's module doc) is a statement about a pair of plotted fields,
    not about when they are valid, so it reads exactly as well on an F048
    thickness chart as on an analysis -- the two contour families are the two
    contour families.

    WHAT IT MEANS HERE, which is NOT what it means on the analysis. On a
    forecast chart this diagnoses the MODEL's future state: it says where the
    model has put its warm advection, in a quantity a forecaster can audit by
    counting box crossings, so the model's own low-level thermal structure can
    be checked against its hodographs and its precip instead of taken on
    faith. It is not an independent forecast, and it must not be read as one --
    there is no new information in it that the model did not already carry.
    fb_boxfcst's header has the measurements that make that distinction matter.
    """
    global _BOXOLOGY_DREW
    _BOXOLOGY_DREW = False
    if not _level_ok(50000, 100000):
        return False
    try:
        # heights alone off both levels (wm.UA_WANT_FIELDS): nothing here
        # reads the temperature, the winds or the humidity
        wm.UA_WANT_FIELDS = ('hgt',)
        try:
            gx, gy, h500 = wm.blend_upper_air_models(50000, wm.EXTENT)[:3]
            h1000 = wm.blend_upper_air_models(100000, wm.EXTENT)[2]
        finally:
            wm.UA_WANT_FIELDS = None
        if gx is None or h500 is None or h1000 is None:
            return False
        thk = gaussian_filter((np.asarray(h500) - np.asarray(h1000)) / 10.0, 1.5)
        # Opt-in, under the dashed lines and over the precip fill -- the same
        # place and the same call the analysis chart makes, including the same
        # MSLP reduction (1000 + Z1000/8) so the boxes are cut from the field
        # this chart's own isobars are drawn from, and the same ETOPO terrain
        # taper. A failure drops the shading, never the chart.
        if getattr(wm, 'DRAW_BOXOLOGY', False):
            try:
                import fb_boxology
                mslp_box = 1000.0 + np.asarray(h1000) / 8.0
                if fb_boxology.shade_boxes(
                        ax, gx, gy, mslp_box, thk,
                        elev_m=fb_boxology.sample_dem(gx, gy)) is not None:
                    _BOXOLOGY_DREW = True
            except Exception as _e:
                logging.warning(f"Thickness: boxology shading skipped ({_e}).")
        _accent = {528, 540, 570, 600}
        blue_bg = [v for v in np.arange(438, 540, 6) if v not in _accent]
        red_bg  = [v for v in np.arange(546, 649, 6) if v not in _accent]
        line_specs = [
            (blue_bg, '#2E7DFF', 0.9),
            (red_bg,  '#FF4536', 0.9),
            ([528],   '#B84DFF', 1.8),
            ([540],   '#2E7DFF', 2.0),
            ([570],   '#FF8C1A', 1.8),
            ([600],   '#D62728', 2.0),
        ]
        for lv, color, lw in line_specs:
            cs = ax.contour(gx, gy, thk, levels=lv, colors=color,
                            linewidths=lw, linestyles='dashed', zorder=2.2,
                            transform=ccrs.PlateCarree())
            cs.set_path_effects([pe.Stroke(linewidth=lw + 1.0,
                                           foreground='black'), pe.Normal()])
            labels = ax.clabel(cs, fmt='%d', inline=True, inline_spacing=2,
                               fontsize=wm.CONTOUR_LABEL_FS)
            for lb in labels:
                lb.set_fontweight(wm.CONTOUR_LABEL_WEIGHT)
                lb.set_path_effects([pe.withStroke(linewidth=wm.CONTOUR_LABEL_STROKE,
                                                   foreground='black'),
                                     pe.Normal()])
        return True
    except Exception as e:
        logging.warning(f"Thickness lines unavailable ({e}).")
        return False


def _open_chart():
    """Standard FROSTBYTE chart scaffold (figure, glass tray, geo features) —
    the render_pwat_chart opening block, shared by every product below."""
    fig = plt.figure(figsize=wm.SFC_FIG_IN, facecolor=wm.FIG_BG_COLOR)
    ax = fig.add_axes([0.08, 0.16, 0.86, 0.75], projection=ccrs.PlateCarree())
    ax.set_extent(wm.EXTENT, crs=ccrs.PlateCarree())
    wm.draw_geo_cyan(ax)
    gl = ax.gridlines(draw_labels=True, linewidth=1.0, color=wm.GRIDLINE_COLOR,
                      alpha=0.4, linestyle='--')
    gl.top_labels = False
    gl.right_labels = False
    gl.xlabel_style = wm.LABEL_STYLE
    gl.ylabel_style = wm.LABEL_STYLE
    tray = wm.add_map_glass_tray(fig, ax)
    return fig, ax, tray


def _relay_sat_geo(ax, res='10m'):
    """Relay geography in FrostByte cyan over a dark halo for the simulated-
    satellite products (simsat/simwv), whose imagery buries the base map. Same
    tropical_atl.py theme as wm._draw_geo_features -- solid haloed coastline,
    fine DOTTED country + state/province borders -- at 10m so it lines up with
    the base geo _open_chart already drew underneath the imagery."""
    H, C = '#0A141D', wm.GLASS_ACCENT                # dark under-halo, cyan accent
    ax.add_feature(cfeature.COASTLINE.with_scale(res), edgecolor=H, linewidth=2.6, zorder=3.1)
    ax.add_feature(cfeature.COASTLINE.with_scale(res), edgecolor=C, linewidth=1.0, zorder=3.16)
    ax.add_feature(cfeature.BORDERS.with_scale(res), edgecolor=H, linestyle=':', linewidth=1.7, zorder=3.1)
    ax.add_feature(cfeature.BORDERS.with_scale(res), edgecolor=C, linestyle=':',
                   linewidth=0.9, alpha=0.9, zorder=3.16)
    try:
        ax.add_feature(cfeature.STATES.with_scale(res), facecolor='none', edgecolor=C,
                       linestyle=':', linewidth=0.55, alpha=0.6, zorder=3.14)
    except Exception:
        fb_softfail.note_current('map feature (relay sat geo)')
    # US Interstates over the simulated imagery -- same net every other CONUS
    # chart carries. (_relay_sat_geo bypasses wm._draw_geo_features, so the
    # DRAW_US_ROADS flag doesn't reach it; draw them explicitly here.)
    wm.draw_interstates_from_shapefile(ax)


def _glass_cbar(fig, ax, mappable, label, ticks=None, ticklabels=None,
                extend='max'):
    """Horizontal glass colorbar with EXPLICIT (non-uniform) ticks — the
    BoundaryNorm ramps here need their own tick sets, which add_clean_colorbar
    doesn't carry. Same rect geometry + glassify as the engine's bar."""
    try:
        ax.apply_aspect()
    except Exception:
        pass
    pos = ax.get_position()
    cax = fig.add_axes([pos.x0 + 0.004, 0.095, pos.width - 0.008, 0.025])
    cb = fig.colorbar(mappable, cax=cax, orientation='horizontal',
                      extend=extend, extendfrac=0.012)
    cb.set_label(label, fontsize=13, fontweight='bold', color=wm.GLASS_ACCENT,
                 labelpad=10, path_effects=wm.TEXT_OUTLINE)
    cb.ax.xaxis.label.set_path_effects(wm.TEXT_OUTLINE)
    if ticks is not None:
        cb.set_ticks(list(ticks))
        cb.ax.set_xticklabels(
            [f'{t:g}' for t in ticks] if ticklabels is None else ticklabels)
    cb.ax.tick_params(axis='x', length=0, colors='white')
    for tl in cb.ax.get_xticklabels():
        tl.set_fontsize(10)
        tl.set_fontweight('bold')
        tl.set_color('white')
        tl.set_path_effects(wm.TEXT_OUTLINE)
    try:
        wm.glassify_colorbar(fig, cb)
    except Exception:
        pass
    return cb


def _finish_chart(fig, ax, tray, title, file_tag, src_line=None,
                  stamps=None):
    """Cities, source chip, glass header, save via wm.save_map_buf (side-crop
    + the GUI 'Saved:' line). Title passed RAW — draw_glass_map_header
    sector_titles it itself. `stamps`, if given, is _stamp_amounts' argument
    tuple: the field's own values printed over it, placed LAST so they can
    step around the city names and the chip."""
    wm.reset_label_anchors()
    wm.draw_major_cities(ax)
    if src_line:
        ax.text(0.008, 0.012, src_line, transform=ax.transAxes, fontsize=8.5,
                color='white', fontweight='bold', va='bottom', ha='left',
                zorder=10, path_effects=[pe.Stroke(linewidth=2.4,
                                                   foreground='black'),
                                         pe.Normal()],
                bbox=dict(facecolor=wm.LAND_COLOR, edgecolor='black',
                          boxstyle='round,pad=0.35', alpha=0.85))
    if stamps is not None:
        _stamp_amounts(ax, *stamps)
    valid = VALID_DT or datetime.now(timezone.utc)
    _banner_run_stamp()
    wm.draw_glass_map_header(fig, title, valid.strftime('%d %B %Y %H:%MZ'),
                             x0=0.08, width=0.86, tray=tray,
                             badge_text="FROSTBYTE", ax=ax)
    if draw_dynamic_background:
        draw_dynamic_background(fig, panels=None)
    buf = io.BytesIO()
    plt.savefig(buf, format='png', dpi=wm.FIG_DPI, facecolor=fig.get_facecolor())
    plt.close(fig)
    buf.seek(0)
    os.makedirs(wm.OUTPUT_DIR, exist_ok=True)
    out_path = os.path.join(wm.OUTPUT_DIR, wm.sector_filename(
        f"{file_tag}_{valid.strftime('%Y%m%d_%H%MZ')}.png"))
    wm.save_map_buf(buf, out_path)
    return out_path


# ---------------------- the products themselves -----------------------
def _fetch_ptype():
    """Categorical precip at VALID_DT for the active model -> (csnow, cice, cfrzr, lat2d, lon2d) or None.
    Returned arrays are 1 for that precipitation type and 0 otherwise."""
    md = _md()
    try:
        if _hrrr_off_thredds_span():
            got = _hrrr_wrfsfc(('csnow', 'cice', 'cfrzr'))
            if got['csnow'] is None: return None
            return (got['csnow'][0], got['cice'][0], got['cfrzr'][0], got['csnow'][1], got['csnow'][2])
        if md['kind'] == 'thredds':
            # Both spellings: the HRRR feed writes these lower-case, the GFS
            # and NAM feeds capitalize them, and with only the first the two
            # bigger models fell through to the 2 m temperature guess below.
            sn = _thredds_at_valid(_CSNOW_CANDS + ['csnow'])
            ic = _thredds_at_valid(['Categorical_Ice_Pellets_surface',
                                    'Categorical_ice_pellets_surface', 'cice'])
            fz = _thredds_at_valid(_CFRZR_CANDS + ['cfrzr'])
            if sn is None: return None
            return (sn[0], ic[0] if ic else np.zeros_like(sn[0]), fz[0] if fz else np.zeros_like(sn[0]), sn[1], sn[2])
        if md['kind'] == 'nomads_filter':
            sn = _nam3k_field({'lev_surface': 'on', 'var_CSNOW': 'on'}, ('csnow',), what='CSNOW')
            ic = _nam3k_field({'lev_surface': 'on', 'var_CICEP': 'on'}, ('cicep',), what='CICEP')
            fz = _nam3k_field({'lev_surface': 'on', 'var_CFRZR': 'on'}, ('cfrzr',), what='CFRZR')
            if sn is None: return None
            return (sn[0], ic[0] if ic else np.zeros_like(sn[0]), fz[0] if fz else np.zeros_like(sn[0]), sn[1], sn[2])
    except Exception as e:
        pass

    # FALLBACK: a model with no categorical snow/ice/freezing-rain fields
    # still has a 2 m temperature, and the state maps type precipitation off
    # it. The loaders are the SAME three this module's surface pipeline uses
    # (a dict literal is built eagerly, so naming a loader that does not
    # exist raised NameError here for every model, and the handler below
    # swallowed it: the fallback never ran at all).
    try:
        extent = list(wm.EXTENT)
        raw = {'thredds': _thredds_surface,
               'nomads_filter': _nomads_surface,
               'ecmwf': _ecmwf_surface,
               'icon': _icon_surface,
               'msc': _msc_surface,
               'ukmo': _ukmo_surface}.get(md['kind'], lambda _e: None)(extent)
        if raw and raw.get('t_k') is not None:
            t_k = np.asarray(raw['t_k'])
            temp_f = (t_k - 273.15) * 9.0 / 5.0 + 32.0
            sn = np.where(temp_f <= 30, 1.0, 0.0)
            fz = np.where((temp_f > 30) & (temp_f <= 33), 1.0, 0.0) # Wintry Mix / Ice Zone -> cfrzr
            ic = np.where((temp_f > 33) & (temp_f <= 35), 1.0, 0.0) # Sleet Zone -> cice
            return (sn, ic, fz, raw['lat2d'], raw['lon2d'])
    except Exception as e:
        logging.warning(f"P-type fallback unavailable ({e}).")

    return None


def run_slpprecip():
    """MSLP, 1000-500 hPa thickness lines & latest-step precip — the classic
    COD-style surface QPF panel at the forecast valid time. The fill is the
    model's NATIVE accumulation step (1 h for hrrr/nam3k, 3 h gfs/nam/ecmwf,
    stretching to 6 h on ECMWF's far fence), drawn on the native
    mesh so HRRR/nest convective cells keep their texture."""
    F = _snap_to_cadence()
    step = _accum_cadence()
    if MODEL == 'gfs' and GFS_HOURLY_ON and 0 < F < step:
        step = F        # the Blend's F001/F002: all the run has, and titled so
    logging.info(f"CONUS MSLP/thickness/precip forecast "
                 f"({_md()['label']}, F{F:03d})...")
    precip = None
    if F >= step:
        precip = fetch_accum_precip('total', F - step, F)
    else:
        logging.warning("    Nothing has rained yet at forecast hour 0, so "
                        "this frame shows pressure and thickness only.")
    mslp = _fetch_mslp_hpa()
    if precip is None and mslp is None:
        logging.error("Neither the rainfall nor the pressure field came "
                      "back from the server, so there is nothing to draw.")
        return
    
    ptype = _fetch_ptype()
    fig, ax, tray = _open_chart()
    
    pf = None
    if precip is not None:
        mm, la, lo = precip
        inches = np.asarray(mm) / 25.4
        
        # Determine masks based on ptype
        is_snow = is_ice = is_fzra = None
        if ptype is not None:
            cat_snow, cat_ice, cat_fzra, hlat, hlon = ptype
            try:
                from scipy.interpolate import NearestNDInterpolator
                HLAT = np.asarray(hlat, dtype=np.float32)
                HLON = np.asarray(hlon, dtype=np.float32)
                HLON = np.where(HLON > 180, HLON - 360, HLON)
                if HLAT.ndim == 1 and np.asarray(cat_snow).ndim == 2:
                    HLON, HLAT = np.meshgrid(HLON, HLAT)
                pts = np.column_stack([HLON.ravel(), HLAT.ravel()])

                def _interp(cat):
                    v = np.nan_to_num(np.asarray(cat, dtype=np.float32).ravel(), nan=0.0)
                    return NearestNDInterpolator(pts, v)(lo, la)

                is_snow = _interp(cat_snow) >= 0.5
                is_ice  = _interp(cat_ice)  >= 0.5
                is_fzra = _interp(cat_fzra) >= 0.5
            except Exception as e:
                logging.warning(f"P-type interpolation failed ({e}); precip shown as rain only.")
                is_snow = is_ice = is_fzra = None

        finite = (inches >= _PR_LEVELS[0]) & ~np.isnan(inches)
        
        if is_snow is None:
            cats = [(finite, _PR_COLORS, '#e86ae8')]
        else:
            fz = finite & is_fzra
            ic = finite & is_ice  & ~fz
            sn = finite & is_snow & ~fz & ~ic
            rn = finite & ~fz & ~ic & ~sn
            
            # Using discrete palette mapped from matplotlib colormaps
            _SNOW_COLORS = ['#e6f2ff', '#b3d9ff', '#80bfff', '#4da6ff', '#1a8cff', '#0073e6', '#0059b3', '#004080', '#00264d', '#001a33', '#000d1a', '#000000', '#000000', '#000000']
            _ICE_COLORS = ['#f2e6ff', '#d9b3ff', '#bf80ff', '#a64dff', '#8c1aff', '#7300e6', '#5900b3', '#400080', '#26004d', '#1a0033', '#0d001a', '#000000', '#000000', '#000000']
            _FZRA_COLORS = ['#ffe6f2', '#ffb3d9', '#ff80bf', '#ff4da6', '#ff1a8c', '#e60073', '#b30059', '#800040', '#4d0026', '#33001a', '#1a000d', '#000000', '#000000', '#000000']
            
            cats = [
                (rn, _PR_COLORS, '#e86ae8'),
                (sn, _SNOW_COLORS, '#000000'),
                (ic, _ICE_COLORS, '#000000'),
                (fz, _FZRA_COLORS, '#000000'),
            ]

        for mask, colors, over_color in cats:
            if not np.any(mask):
                continue
            arr = np.ma.masked_where(~mask, inches)
            cmap, norm = _listed_cmap(colors, _PR_LEVELS, over=over_color)
            pf_layer = ax.contourf(lo, la, arr, levels=_PR_LEVELS, cmap=cmap,
                                   norm=norm, transform=ccrs.PlateCarree(),
                                   extend='max', alpha=0.92, zorder=1.6)
            if colors == _PR_COLORS:
                pf = pf_layer

    _overlay_thickness_lines(ax)
    _draw_mslp_overlay(ax, mslp)
    src = (f"{_label()} · fill: F{max(F - step, 0):03d}→F{F:03d} "
           f"precip · dashed: 1000-500 thickness (dam) · white: MSLP")
    if _BOXOLOGY_DREW:
        # Said out loud, and said as a diagnosis of THIS MODEL's forecast --
        # the shading carries no information the model did not already have.
        src += " · shaded: boxology advection (model's own)"
           
    if True:
        # Draw 4 side-by-side colorbars for the winter types ALWAYS, even at F=0
        pos = ax.get_position()
        w = (pos.width - 0.02 - 0.008) / 4.0
        labels = ['Rain (in)', 'Snow', 'Ice/Sleet', 'Frz Rain']
        
        _SNOW_COLORS = ['#e6f2ff', '#b3d9ff', '#80bfff', '#4da6ff', '#1a8cff', '#0073e6', '#0059b3', '#004080', '#00264d', '#001a33', '#000d1a', '#000000', '#000000', '#000000']
        _ICE_COLORS = ['#f2e6ff', '#d9b3ff', '#bf80ff', '#a64dff', '#8c1aff', '#7300e6', '#5900b3', '#400080', '#26004d', '#1a0033', '#0d001a', '#000000', '#000000', '#000000']
        _FZRA_COLORS = ['#ffe6f2', '#ffb3d9', '#ff80bf', '#ff4da6', '#ff1a8c', '#e60073', '#b30059', '#800040', '#4d0026', '#33001a', '#1a000d', '#000000', '#000000', '#000000']
        col_list = [_PR_COLORS, _SNOW_COLORS, _ICE_COLORS, _FZRA_COLORS]
        over_list = ['#e86ae8', '#000000', '#000000', '#000000']
        
        for i, (lbl, col, over) in enumerate(zip(labels, col_list, over_list)):
            cax = fig.add_axes([pos.x0 + 0.004 + i*(w + 0.006), 0.095, w, 0.025])
            cmap, norm = _listed_cmap(col, _PR_LEVELS, over=over)
            sm = plt.cm.ScalarMappable(cmap=cmap, norm=norm)
            sm.set_array([])
            cb = fig.colorbar(sm, cax=cax, orientation='horizontal', extend='max', extendfrac=0.012)
            cb.set_label(lbl, fontsize=10, fontweight='bold', color=wm.GLASS_ACCENT, labelpad=2, path_effects=wm.TEXT_OUTLINE)
            cb.set_ticks(list(_PR_LEVELS)[::2])  # Skip every other tick to fit
            cb.ax.tick_params(axis='x', length=0, colors='white')
            for tl in cb.ax.get_xticklabels():
                tl.set_fontsize(8)
                tl.set_fontweight('bold')
                tl.set_color('white')
                tl.set_path_effects(wm.TEXT_OUTLINE)
            try:
                wm.glassify_colorbar(fig, cb)
            except Exception:
                pass

    _finish_chart(fig, ax, tray,
                  _title(f'MSLP, Thickness & {step}-h Precip'),
                  f"fcst_{MODEL}_slpprecip_f{F:03d}", src_line=src)


def run_cprecip():
    """Convective (parameterized) precipitation over the latest step + MSLP.

    gfs/nam ride ACPCP off the THREDDS relay; gdps/rdps their Datamart
    ConvectivePrecip-Accum; the CFS its 6-hour ACPCP buckets; and nam3k
    derives the share as APCP - NCPCP (the nest posts large-scale precip, not
    ACPCP). Every model that has no convective share to give is turned away
    in words by _cprecip_gap(), which is the same answer the launcher's
    MODEL_CANNOT mirrors — so the pair is refused before a lane is spent on
    it rather than after."""
    F = _snap_to_cadence()
    step = _accum_cadence()
    if MODEL == 'gfs' and GFS_HOURLY_ON and 0 < F < step:
        step = F        # the Blend's F001/F002 (see run_slpprecip)
    logging.info(f"CONUS convective-precip forecast ({_md()['label']}, F{F:03d})...")
    if F < step:
        logging.error("Nothing has rained yet at forecast hour 0 — pick "
                      "forecast hour %d or later." % step)
        return
    precip = fetch_accum_precip('conv', F - step, F)
    if precip is None:
        return
    mm, la, lo = precip
    fig, ax, tray = _open_chart()
    inches = np.ma.masked_invalid(np.ma.masked_less(mm / 25.4, _PR_LEVELS[0]))
    cmap, norm = _listed_cmap(_PR_COLORS, _PR_LEVELS, over='#e86ae8')
    pf = ax.contourf(lo, la, inches, levels=_PR_LEVELS, cmap=cmap, norm=norm,
                     transform=ccrs.PlateCarree(), extend='max', alpha=0.92,
                     zorder=1.6)
    _draw_mslp_overlay(ax, _fetch_mslp_hpa())
    # WHICH RECORD THIS CAME OFF, by name. The roads do not agree on one:
    # the nest has no ACPCP and the share is derived, the Datamart spells it
    # out in words, and ECMWF's AIFS calls it 'cp'. A source line that says
    # ACPCP for all of them is wrong about three of the five.
    record = (" (APCP - NCPCP)" if MODEL == 'nam3k' else
              " (cp)" if _md()['kind'] == 'ecmwf' else
              " (ConvectivePrecip-Accum)" if _md()['kind'] == 'msc' else
              " (ACPCP)")
    src = (f"{_label()} · convective share of "
           f"F{F - step:03d}→F{F:03d} precip" + record)
    _glass_cbar(fig, ax, pf, f'{step}-h Convective Precip (in)',
                ticks=_PR_LEVELS, extend='max')
    _finish_chart(fig, ax, tray, _title(f'Convective Precip ({step}-h) & MSLP'),
                  f"fcst_{MODEL}_cprecip_f{F:03d}", src_line=src)


def _cycle_max_fhr():
    """Posted horizon of the ACTIVE cycle — HRRR's off-synoptic hourly runs
    stop at F18 (only 00/06/12/18Z extend to F48); everything else posts its
    registry max."""
    if MODEL == 'hrrr' and RUN_DT is not None and RUN_DT.hour % 6 != 0:
        return 18
    return _md()['max_fhr']


# Rolling-window precip products and their hard floors (the run needs that
# many hours of its own simulated history). Consulted by main()'s one-shot
# preflight and by the 'all' dispatch (which SKIPS under-floor windows
# instead of counting them as failures).
_WINDOW_FLOOR = {'p6': (6, '6-h accumulation'),
                 'p12': (12, '12-h accumulation'),
                 'p24': (24, '24-h accumulation'),
                 'sn6': (6, '6-h snowfall'), 'sn12': (12, '12-h snowfall'),
                 'sn24': (24, '24-h snowfall'),
                 'snk6': (6, '6-h Kuchera snowfall'),
                 'snk12': (12, '12-h Kuchera snowfall'),
                 'snk24': (24, '24-h Kuchera snowfall'),
                 'tmax24': (24, '24-h max temperature'),
                 'tmin24': (24, '24-h min temperature'),
                 'hgtchg500': (12, '12-h height change'),
                 # ECMWF's ensembles: a 24-h window of each member's rain
                 # (not named '... accumulation': that sentence sends the
                 # reader to MRMS and ptotal, which an ensemble has neither of)
                 'spreadqpf': (24, '24-h ensemble QPF'),
                 'probqpf05': (24, '24-h QPF probability'),
                 'probqpf1': (24, '24-h QPF probability'),
                 'probqpf2': (24, '24-h QPF probability')}

# Run totals, F000 -> F: no frame at F000 itself, whatever the model's step
# (so not a floor: the first frame is one step in, F001 on the HRRR, F006 on
# the AIFS). Each run function says so and returns; main() also leaves F000
# off any multi-hour ask, so ANIM_HOURS tells the fan rota the hour was
# DECLINED rather than lost. Mirrored by frostbyte_gui.NO_F000.
_NO_F000 = frozenset({'ptotal', 'cprecip', 'sntot', 'snktot', 'fzra',
                      'snowchg', 'ensqpf'})


# Products computed off the full isobaric T/RH profile stack — gated by
# _profile_ok (gfs/nam off THREDDS, hrrr off NCEP's wrfprs pressure files;
# nam3k/ecmwf have no isobaric humidity path in this suite).
_PROFILE_CMDS = {'ncape', 'dcape', 'cape3', 'tropo', 'eshear', 'shear6',
                 'shear8', 'muli', 'scp', 'scplm', 'sigtor', 'sigtorf',
                 'mueshear', 'mleshear', 'sbshear'}
# ...and the rest of SPC's two pages (wm.PARAM_KINDS), on the forecast side
# since 2026-09-19: every one of them is arithmetic over the same stack.
_PROFILE_CMDS |= set(wm.PARAM_KINDS)


# --- the gates that are also the gap table ----------------------------------
# run_ceil and run_vis each carried their own hand-written model list INSIDE
# the run function, so neither gap was in the table below -- and a gap that is
# not in the table is one the launcher cannot see. It offered both products on
# every model, a background lane spent a slot on the pair, the engine said its
# polite sentence, exited 0 and filed nothing, and the chart never appeared.
#
# So the gate and the table are now the same function: _ceil_gap() / _vis_gap()
# / _cprecip_gap() return the refusal SENTENCE or None, the product prints it
# and returns, and _unsupported_products() tests it for truth. They cannot
# drift, because there is only one of each. (frostbyte_gui.MODEL_CANNOT is the
# launcher's copy of the table -- it does not import this engine -- and
# test_fan_rota.test_the_model_gaps_are_the_engines_own pins the two together.)

# THE CEILING ROAD, by model: the THREDDS relay's cloud-ceiling height (gfs,
# hrrr through F18), the NOMADS two-request reduction (nam3k, hrrr past F18)
# and the NBM's own already-AGL CEIL. Adding a model here admits it to the
# product and stops the launcher refusing it, in one edit.
_CEIL_MODELS = ('hrrr', 'gfs', 'nam3k', 'nbm')
# ...and the models whose FILES carry a ceiling this engine has no road to yet,
# which is a different sentence from "there is none". The RRFS posts both
# CEIL and HGT at cloud ceiling (checked against the live .idx, 2026-09-20);
# what is missing is the fetch, the same gap _BLEND_NO_RRFS names.
_CEIL_NO_ROAD = frozenset({'rrfs', 'rrfsens'})

# THE VISIBILITY ROAD. Every model the suite reads diagnoses a surface
# visibility except two kinds of exception: the feeds that post no such field
# at all (Canada's Datamart, DWD's ICON, ECMWF's open data -- IFS and AIFS),
# and three .idx models whose files simply have no VIS record in them
# (checked against the live indexes, 2026-09-20: the GEFS mean, AIGFS and
# AIGEFS post no visibility at any level). The last three used to fall THROUGH
# to the generic surface request and fail on a missing field rather than
# refuse, which is the noisier half of the same bug.
_VIS_NO_KINDS = frozenset({'msc', 'icon', 'ecmwf'})
_VIS_NO_MODELS = frozenset({'gefs', 'aigfs', 'aigefs', 'cfs'})
# The models to offer instead, in one place so the sentences cannot disagree
# about them (the launcher reads its own list back off MODEL_CANNOT).
_VIS_ALTS = 'HRRR (best for fog), RRFS, NAM 3 km, NAM, GFS, NBM or UKMET'
_CEIL_ALTS = ('HRRR or the NAM 3 km nest (both resolve low stratus), GFS '
              'or the NBM')


def _ceil_gap():
    """Why the active model has no cloud-ceiling chart, or None.

    Both halves of the refusal: the gate run_ceil opens with, and the entry
    _unsupported_products() makes for the launcher to mirror."""
    if MODEL in _CEIL_MODELS:
        return None
    if MODEL in _CEIL_NO_ROAD:
        # Not "it has no ceiling" -- it has one, and saying otherwise would be
        # a lie about a model that resolves low stratus better than any of the
        # four that are admitted.
        return (f"The {_md()['label']} files carry a cloud ceiling, but this "
                f"suite has no road to it yet — the ceiling chart comes from "
                f"{_CEIL_ALTS}.")
    return (f"There's no cloud ceiling in the files this suite reads for the "
            f"{_md()['label']}, so there's no ceiling chart from this model — "
            f"switch the model to {_CEIL_ALTS}.")


def _vis_gap():
    """Why the active model has no surface-visibility chart, or None. The
    gate run_vis opens with, and the entry _unsupported_products() makes."""
    md = _md()
    if md['kind'] == 'msc':
        return (f"The {md['label']} files this suite reads carry no surface "
                f"visibility — switch the model to {_VIS_ALTS}.")
    if md['kind'] == 'icon':
        return (f"ICON's open data posts no surface visibility, so there's no "
                f"fog chart from it — switch the model to {_VIS_ALTS}.")
    if md['kind'] == 'ecmwf':
        return (f"ECMWF's open-data set doesn't include a surface visibility "
                f"field, so there's no fog chart from the {md['label']} — "
                f"switch the model to {_VIS_ALTS}.")
    if MODEL in _VIS_NO_MODELS:
        return (f"The {md['label']} files have no visibility record in them "
                f"at any level, so there's no fog chart from this model — "
                f"switch the model to {_VIS_ALTS}.")
    return None


# THE CONVECTIVE SHARE. run_cprecip draws the PARAMETERIZED half of a model's
# rain, and fetch_accum_precip carried the whole question scattered down its
# own dispatch: a sentence for the HRRR, one for ECMWF, one inside the ICON
# branch, one inside the bucket-6 branch and one more down in _nam3k_cum. Only
# the first two were in the table, so the launcher offered the convective
# chart on the ICON, the RRFS, the AI models, the GEFS and GEPS means and the
# NBM, spent a lane on each, and filed nothing -- the ceiling bug again, five
# times over. All five sentences are this one function now.
#
# THE MODELS THAT RESOLVE THEIR CONVECTION have no convective share at all:
# every millimeter they make is explicit. The NAM 3 km nest is a CAM too and
# is deliberately NOT one of them -- it posts NCPCP, and APCP - NCPCP is an
# honest convective share, which is what run_cprecip's source line says.
def _cprecip_cam():
    """True when the active model resolves its own convection (hrrr, rrfs,
    rrfsens) -- the same `cam` trait the reflectivity gate reads."""
    return MODEL == 'hrrr' or bool(_md().get('cam'))


# ...and the models whose files simply carry NO convective record at any
# level, which is a different sentence from "it resolves its convection".
# Checked against the live indexes, 2026-09-20: the GEFS mean's pgrb2a, both
# NOAA AI models' surface files and the NBM core carry APCP and nothing
# convective, and Canada's GEPS raw members split their rain into ARAIN /
# ASNOW / AFRAIN / AICEP with no ACPCP beside them.
#
# NOTE WHICH CONDITION THIS IS NOT. `bucket6` looks like the right question --
# the refusal used to live in that branch -- but it is the wrong one at both
# ends: the CFS is a bucket-6 model that DOES post ACPCP (same file, same
# '0-6 hour acc fcst' shape), and the AIGFS and GEPS are not bucket-6 models
# and post none. So the honest condition is the record, model by model, the
# way _VIS_NO_MODELS is; and the bucket walk got a convective variant instead
# of a refusal, which is what makes the CFS chart draw.
_CPRECIP_NO_RECORD = frozenset({'gefs', 'aigefs', 'aigfs', 'geps', 'nbm'})
# The models to offer instead, in one place so the sentences cannot disagree.
_CPRECIP_ALTS = 'the GFS, NAM 3 km, NAM, GDPS, RDPS, the ECMWF AIFS or the CFS'


def _cprecip_gap():
    """Why the active model has no convective-precipitation chart, or None.

    The gate fetch_accum_precip opens a 'conv' request with, and the entry
    _unsupported_products() makes for the launcher to mirror."""
    md = _md()
    if _cprecip_cam():
        return (f"The {md['label']} is convection-allowing \u2014 ALL of its "
                f"precipitation is explicit, so there is no convective share "
                f"to separate out. Use slpprecip/ptotal for the QPF, or refc "
                f"for the storms themselves.")
    if MODEL in ('ecmwf', 'ecens'):
        # (the IFS ENS files carry no 'cp' either -- checked 2026-09-24)
        # THE MODEL, NOT THE KIND. The two ECMWF entries differ here and
        # nowhere else in this function: the IFS open data posts no 'cp' at
        # any step, and the AIFS beside it posts one at every step it posts a
        # 'tp' (checked against the live indexes, 2026-09-20). Asking the kind
        # refused the machine-learned run for the physical model's gap.
        return (f"ECMWF's open-data set doesn't include convective "
                f"precipitation (there is no 'cp' in the index), so there's "
                f"no convective chart from the {md['label']} \u2014 switch the "
                f"model to {_CPRECIP_ALTS}.")
    if md['kind'] == 'ukmo':
        return (f"The {md['label']} open data posts its convective rain only "
                f"as an instantaneous rate, never as an accumulation, so "
                f"there is no convective total to draw \u2014 the total is on "
                f"the precip charts, and for the convective share switch the "
                f"model to {_CPRECIP_ALTS}.")
    if md['kind'] == 'icon':
        return (f"ICON posts its convective precipitation as separate rain "
                f"and snow parts this suite does not read \u2014 the total is "
                f"on the precip charts, and for the convective share switch "
                f"the model to {_CPRECIP_ALTS}.")
    if MODEL in _CPRECIP_NO_RECORD:
        return (f"The {md['label']} files carry no convective-precipitation "
                f"record at any level, only the total \u2014 switch the model "
                f"to {_CPRECIP_ALTS}.")
    return None


# THE SURFACE GUST, and the two dust charts that gate on it. run_gust's
# model list was hand-written INSIDE the run function -- "the gust chart runs
# on the FrostByte Blend, the HRRR, the NAM 3 km and the GFS" -- so it was in
# neither table, and the launcher offered the chart on every model on the row.
# The sentence had gone stale in both directions: it named four models where
# eight can draw the chart, and it left out the RRFS, which is the blend's own
# high-res rung.
#
# THE MODELS WHOSE FILES CARRY NO SURFACE GUST AT ALL. Checked against the
# live feeds 2026-09-20, not against that sentence:
#   nam     the NAM 12 km NOAAPort subset UCAR relays carries 59 variables
#           and no gust among them (the full NAM has one; this subset does
#           not, which is also why _dust_fields falls back on this feed)
#   gefs    the ens-mean pgrb2a files: UGRD and VGRD at 10 m, no GUST record
#   aigfs   GraphCast posts six surface fields and a gust is not one of them
#   aigefs  the same six, as the ensemble mean
#   geps    the Datamart's raw GEPS posts WIND -- the SUSTAINED speed -- at
#           10, 40, 80 and 120 m, and no gust at any of them
#   cfs     no gust at any level in either of its two files
#   aifs    ECMWF's machine-learned run posts no 10fg, where the IFS does
_NO_GUST_MODELS = frozenset({'nam', 'gefs', 'aigfs', 'aigefs', 'geps',
                             'cfs', 'aifs',
                             # the AIFS ENS files: no 10fg either (2026-09-24)
                             'aifsens'})
# ...and the reach of the COLLECTOR, which is a different sentence: the field
# is in the files and this suite has no road to it -- the gap _CEIL_NO_ROAD
# names for the RRFS ceiling. EMPTY since 2026-09-20: the ECMWF was the one
# name on it, and _gust_field has an IFS branch now (the same 10fg fetch
# _dust_fields was already making on that very model), so the gap it stood
# for is gone rather than described. The AIFS keeps its refusal, but off
# _NO_GUST_MODELS above, where it belongs: that one is the model's.
_GUST_NO_KINDS = frozenset()
# ...and _dust_fields, which collects its OWN gust rather than calling
# _gust_field, has a road on three kinds only (thredds, nomads_filter,
# ecmwf). On the ICON and the Datamart every request fell past them into the
# ECMWF branch, so a GDPS dust chart downloaded IFS fields and drew them
# under Canada's name -- a wrong chart, which is worse than no chart. That
# branch is named now, and these kinds are refused here -- the UKMET's too,
# which posts all three fields and has no road through the collector yet.
_DUST_NO_KINDS = frozenset({'icon', 'msc', 'ukmo'})
# The models to offer instead, in one place so the sentences cannot disagree
# about them (the launcher reads its own list back off MODEL_CANNOT).
_GUST_ALTS = ("the FrostByte Blend, the HRRR, the RRFS, the NAM 3 km, the "
              "GFS, the NBM, the ECMWF IFS, ICON, Canada's GDPS/RDPS or "
              "the UKMET")
_DUST_ALTS = ('the FrostByte Blend, the HRRR, the RRFS, the NAM 3 km, the '
              'NAM, the GFS, the NBM or the ECMWF IFS')
# ...and the haboob's own list, which is the dust one WITHOUT the IFS: the
# storm-proximity gate needs a reflectivity and ECMWF's open data has none,
# which is the refusal run_haboob has always opened with.
_HABOOB_ALTS = ('the FrostByte Blend, the HRRR, the RRFS, the NAM 3 km, the '
                'NAM, the GFS or the NBM')


def _gust_gap():
    """Why the active model has no 10 m wind-gust chart, or None. The gate
    run_gust opens with, and the entry _unsupported_products() makes for the
    launcher to mirror."""
    md = _md()
    if MODEL in _NO_GUST_MODELS:
        return (f"There's no surface wind gust in the files this suite reads "
                f"for the {md['label']}, so there's no gust chart from this "
                f"model — switch the model to {_GUST_ALTS}.")
    if md['kind'] in _GUST_NO_KINDS:
        # Nothing is on that set today. It stays as the shape a road-side gap
        # takes when there is one, so the next model that has the field and
        # not the fetch is one name rather than a new sentence.
        return (f"The {md['label']} carries a 10 m wind gust and this suite "
                f"has no road to it yet — switch the model to {_GUST_ALTS}.")
    return None


# 300 mb MOISTURE. The GEFS mean's pgrb2a posts HGT/UGRD/VGRD at 300 mb and
# no TMP or RH (checked against the live .idx 2026-09-21). fetch_nomads_upper
# fills both from 250 and 500 mb so the wind and divergence charts draw, but
# an RH chart would then be that fill and nothing else: upper-level moisture
# sits in layers too thin for a 250-500 mb blend to resolve.
_NO_RH300_MODELS = frozenset({'gefs'})


def _rh300_gap():
    """Why the active model has no 300 mb RH chart, or None. The gate
    run_rh300 opens with, and the entry _unsupported_products() makes."""
    if MODEL in _NO_RH300_MODELS:
        return (f"The {_md()['label']} files post no relative humidity at "
                f"300 hPa, so there's no 300 mb RH chart from this model — "
                f"its 500 hPa RH chart draws, or switch the model to the "
                f"GFS.")
    return None


def _dust_gap(haboob=False):
    """Why the active model has no dust or haboob chart, or None.

    A DIFFERENT question from _gust_gap, because _dust_fields collects its
    own gust: on the THREDDS road a feed that posts none falls back to the
    sustained 10 m wind with the thresholds scaled -- which is what keeps
    the NAM 12 km on both dust charts -- and on every other road there is no
    fallback at all, so 'gust' not in parts is the end of the chart.

    `haboob` only picks which models the sentence offers instead: the IFS
    draws the plain dust chart and not the haboob one. What is refused is
    the same for both, because both stand on the same gust."""
    md = _md()
    alts = _HABOOB_ALTS if haboob else _DUST_ALTS
    if md['kind'] == 'thredds':
        return None           # the sustained 10 m wind stands in for a gust
    if MODEL in _NO_GUST_MODELS:
        return (f"The dust charts are gated on the run's own surface gust, "
                f"and there is none in the {md['label']} files this suite "
                f"reads — only the THREDDS feeds can fall back to the "
                f"sustained 10 m wind. Switch the model to {alts}.")
    if md['kind'] in _DUST_NO_KINDS:
        return (f"The {md['label']} draws the gust chart, but the dust "
                f"charts need the gust, a 2 m humidity and a sea-level "
                f"pressure off one feed, and this suite has no road to that "
                f"set on this one yet — the gap is ours, not the "
                f"model's. Switch the model to {alts}.")
    return None


def _unsupported_products():
    """Product names 'all' should SKIP for the active model — the by-design
    gaps every per-product gate would otherwise report as failures (profile
    products on hrrr, CAM imagery on gfs, smoke off hrrr, ...)."""
    md = _md()
    skip = set()
    # A model can reach the profile products two ways: a THREDDS feed that
    # carries the troposphere (gfs/nam), or its own pressure-level files
    # (hrrr/nam3k, via fb_prs_profile). Neither -> skip them.
    if not (md.get('prs_profile')
            or (md['kind'] == 'thredds' and md.get('profile', True))):
        skip |= _PROFILE_CMDS
    if md['kind'] != 'thredds' and not md.get('prs_profile'):
        # No NCSS layer CAPE and no profile stack -> nothing to build the
        # CAPE family or the shallow shear layers out of.
        skip |= {'sbcape', 'mlcape', 'mucape', 'shear1', 'shear3'}
    if not (MODEL in ('hrrr', 'nam3k') or _md().get('cam')):
        skip |= {'refc', 'simsat'}
    if MODEL == 'rrfs':
        # A `cam` with no synthetic satellite in it. The RRFS CONUS files
        # carry REFC (so refc stays), and no BRTMP or SBT1xx at any level --
        # checked against the live .idx, 2026-09-19. run_simsat would ask the
        # index for a field that is not there and report a failure for a gap
        # that is by design, which is exactly what this function is for.
        skip |= {'simsat'}
    # The CFS's own gust gap -- the seasonal model is the opposite shape to
    # the CAMs, a 37-level isobaric ladder over a THIN surface, and neither
    # of its files carries a wind gust at any level -- is no longer written
    # out here: it is one name in _NO_GUST_MODELS, and the gust and dust
    # gates below read it. Its visibility and ceiling come off _vis_gap and
    # _ceil_gap the same way, and cprecip off _cprecip_gap, which now lets
    # the chart draw: the CFS files do carry ACPCP, in the same 6-hour
    # buckets as their APCP, and the bucket walk has a convective variant to
    # read them with.
    if MODEL != 'hrrr':
        skip |= {'simwv', 'smoke', 'smokecol'}
    if MODEL != 'hrrr' or not 1 <= FHR <= 18:
        skip |= set(_SUBH)
    if FHR > 72:                 # the air-quality model's whole run
        skip |= {'pm25', 'ozone'}
    if FHR > 240:                # ...and GEOS's
        skip |= {'geosdust', 'geosaod'}
    if _md()['kind'] == 'ecmwf':
        skip |= {'haboob'}
    # The products whose gap is decided by the very gate the product opens
    # with (see the block above) rather than by a second copy of its model
    # list. The dust pair shares one gate: both charts stand on the gust.
    if _ceil_gap():
        skip |= {'ceil'}
    if _vis_gap():
        skip |= {'vis'}
    if _cprecip_gap():
        skip |= {'cprecip'}
    if _gust_gap():
        skip |= {'gust'}
    if _dust_gap():
        skip |= {'dust', 'haboob'}
    if _rh300_gap():
        skip |= {'rh300'}
    for name, (need, _menu) in _WINDOW_FLOOR.items():
        if FHR < need or need > _cycle_max_fhr():
            skip.add(name)
    return skip


def _explain_window_floor(hours_back, menu_name):
    """The one-time, say-it-properly version of the window-product floor:
    a model run's rain ledger starts at ZERO at F000 (initialization carries
    the atmosphere's state, not a record of past rainfall), so a rolling
    window can only exist once the run has simulated that many hours."""
    cyc_max = _cycle_max_fhr()
    if cyc_max < hours_back:
        reach = (f"And this {RUN_DT:%HZ} run only goes out to hour {cyc_max}, "
                 f"so a {hours_back}-hour total never fits in it — pick a "
                 f"00Z, 06Z, 12Z or 18Z run instead."
                 if RUN_DT is not None else
                 f"And this run only goes out to hour {cyc_max}, so a "
                 f"{hours_back}-hour total never fits in it.")
    else:
        reach = (f"So the earliest forecast hour with enough of the run "
                 f"behind it is hour {hours_back}.")
    if not menu_name.endswith('accumulation'):
        # The snowfall windows, the 24-h temperature extremes and the 12-h
        # height change have the same floor for a plainer reason -- the run
        # has to have LIVED the window -- and none of the rain advice below
        # (MRMS QPE, ptotal) is advice about them.
        logging.error(
            f"The {menu_name} chart covers the {hours_back} hours ending at "
            f"each frame, all of it inside this run. {reach}")
        return
    logging.error(
        f"{menu_name} adds up the rain this run itself forecasts over the "
        f"{hours_back} hours ending at each frame. Every run starts with its "
        f"rain total at zero at hour 0 (what already fell is in the "
        f"observations, not in the model). {reach} For rain that has actually "
        f"fallen in the last {hours_back} hours, use MRMS QPE on the Radar "
        f"card; for this run's total so far, use ptotal.")


class _Inches:
    """Stamp format for an amount in inches: hundredths under an inch, where
    0.25 and 0.30 are different stories, tenths above it, where they are not
    -- and every number five glyphs or fewer, like "100°F"."""
    def format(self, v):
        return f'{v:.2f}"' if v < 1.0 else f'{v:.1f}"'


STAMP_FLOOR_IN = 0.01      # below this the fill is blank, and so is the stamp


def _stamp_amounts(ax, lo, la, inches, cmap, norm, floor=STAMP_FLOOR_IN):
    """The amount the fill shows, printed at spots across the map -- each
    number in its own band's color, wrapped in black: the temperature stamps
    (fb_temp_stamps) on the precip charts (Evan, 2026-09-30, at Total Precip
    Accumulation: "have something similar for precip charts"). Same lattice,
    same collision rules; dry ground gets no number at all rather than a
    field of 0.00s.

    `lo`/`la`/`inches` are what was contoured. The lattice reads a REGULAR
    lat/lon mesh, so a projected grid (the HRRR's and NAM's Lambert) or a
    0-360 longitude axis is put onto a plain 0.05-degree one first, nearest
    neighbour, which keeps every value one the fill actually drew. Never
    raises: a precip chart with no numbers is still the chart."""
    try:
        v = np.ma.filled(np.ma.asarray(inches, dtype='float64'), np.nan)
        v = np.where(v >= floor, v, np.nan)
        lo = np.asarray(lo, dtype='float64')
        la = np.asarray(la, dtype='float64')
        if lo.ndim == 1 and la.ndim == 1:
            lo, la = np.meshgrid(lo, la)
        lo = ((lo + 180.0) % 360.0) - 180.0
        if lo.shape != v.shape or la.shape != v.shape:
            return 0
        regular = (np.allclose(lo, lo[:1, :], equal_nan=True)
                   and np.allclose(la, la[:, :1], equal_nan=True)
                   and np.all(np.diff(lo[0]) > 0))
        if not regular:
            from scipy.interpolate import NearestNDInterpolator
            x0, x1, y0, y1 = ax.get_extent(ccrs.PlateCarree())
            ok = (np.isfinite(lo) & np.isfinite(la)
                  & (lo > x0 - 1) & (lo < x1 + 1) & (la > y0 - 1) & (la < y1 + 1))
            if not ok.any():
                return 0
            near = NearestNDInterpolator(np.column_stack([lo[ok], la[ok]]), v[ok])
            gx, gy = np.meshgrid(np.arange(x0, x1, 0.05), np.arange(y0, y1, 0.05))
            lo, la, v = gx, gy, near(gx, gy)
        return wm.stamp_temperatures(ax, lo, la, v, cmap=cmap, norm=norm,
                                     fmt=_Inches())
    except Exception as e:                                # noqa: BLE001
        logging.warning(f"Amount stamps skipped ({e})")
        return 0


def _run_accum_window(hours_back, tag, menu_name):
    """Shared body for p6/p12/p24: rolling accumulation ENDING at F, MRMS-QPE
    ramp so model QPF reads on the same scale as the radar module's QPE."""
    F = _snap_to_cadence()
    if F < hours_back:
        # Animations with a partially-valid window land here for their early
        # frames — a short skip note; the full explanation is printed ONCE
        # up front by main() when NO requested hour clears the floor.
        logging.info(f"    F{F:03d} skipped — {hours_back}-h window needs "
                     f"F ≥ {hours_back:03d}.")
        return
    logging.info(f"CONUS {menu_name} forecast ({_md()['label']}, F{F:03d})...")
    got = fetch_accum_precip('total', F - hours_back, F)
    if got is None:
        return
    mm, la, lo = got
    fig, ax, tray = _open_chart()
    mx = float(np.nanmax(np.nan_to_num(mm, nan=0.0))) / 25.4   # RAW max
    mm_s, la_s, lo_s = _smooth_for_display(mm, la, lo)
    inches = np.ma.masked_less(mm_s / 25.4, _QPF_BOUNDS[0])
    cmap, norm = _listed_cmap(_QPF_COLORS, _QPF_BOUNDS)
    pf = ax.contourf(lo_s, la_s, inches, levels=_QPF_BOUNDS, cmap=cmap,
                     norm=norm, transform=ccrs.PlateCarree(), alpha=0.92,
                     zorder=1.6, extend='max')
    src = (f"{_label()} · F{F - hours_back:03d}→F{F:03d} "
           f"accumulation · max {mx:.2f}\"")
    _glass_cbar(fig, ax, pf, f'{hours_back}-h Precip Accumulation (in)',
                ticks=[0.1, 0.5, 1.0, 2.0, 4.0, 6.0, 10.0, 20.0], extend='max')
    _finish_chart(fig, ax, tray, _title(f'{hours_back}-h Precip Accumulation'),
                  f"fcst_{MODEL}_{tag}_f{F:03d}", src_line=src,
                  stamps=(lo_s, la_s, inches, cmap, norm))


def run_p6():
    _run_accum_window(6, 'p6', '6-h accumulation')


def run_p12():
    _run_accum_window(12, 'p12', '12-h accumulation')


def run_p24():
    _run_accum_window(24, 'p24', '24-h accumulation')


def _smooth_for_display(field, la, lo, target_deg=0.04, sigma_cells=0.9):
    """Anti-blocking for the ACCUMULATION/COVER fields (ptotal, p6/12/24,
    clouds): spline-refine the mesh until cells are ~target_deg, then a
    light gaussian scaled to the ORIGINAL cell size — hard pcolormesh
    squares (GFS 0.25°, HRRR's stride-3 fetch) melt into the house look
    without shaving real maxima (the max chip is stamped from the RAW field
    anyway). Imagery products (refc/simsat/simwv/smoke) deliberately stay
    native — radar and satellite speckle is signal, not noise."""
    from scipy.ndimage import zoom
    f = np.nan_to_num(np.asarray(field, dtype='float64'), nan=0.0)
    la = np.asarray(la, dtype='float64')
    lo = np.asarray(lo, dtype='float64')
    dcell = _cell_deg(la)
    up = int(np.clip(np.ceil(dcell / max(target_deg, 1e-6)), 1, 6))
    if up > 1:
        # mode='nearest', not the default 'constant' (cval 0): for some
        # shapes the last output row or column lands a hair past the input's
        # edge in floating point and reads the fill. On the coordinates that
        # is latitude 0.0 in the top row, and contourf's polygons fold back
        # across the whole map in straight stripes (the UKMET's 429 x 528
        # Europe box, 2026-09-24).
        f = zoom(f, up, order=1, mode='nearest')
        la = zoom(la, up, order=1, mode='nearest')
        lo = zoom(lo, up, order=1, mode='nearest')
    f = gaussian_filter(f, sigma=sigma_cells * up)
    return f, la, lo


def run_ptotal():
    """Run-total precipitation, F000 -> F. GFS/ECMWF difference their posted
    run-total records; NAM/HRRR tile every bucket (one cached NCSS request);
    the nest walks its 3-h boundary files (cached per hour, so animations
    and later frames come nearly free)."""
    F = _snap_to_cadence()
    if F <= 0:
        logging.error("A run-total needs a forecast hour above 0 — nothing "
                      "has accumulated yet at hour 0.")
        return
    logging.info(f"CONUS total-accumulation forecast ({_md()['label']}, F{F:03d})...")
    got = fetch_accum_precip('total', 0, F)
    if got is None:
        return
    mm, la, lo = got
    fig, ax, tray = _open_chart()
    mx = float(np.nanmax(np.nan_to_num(mm, nan=0.0))) / 25.4   # RAW max
    mm_s, la_s, lo_s = _smooth_for_display(mm, la, lo)
    inches = np.ma.masked_less(mm_s / 25.4, _QPF_BOUNDS[0])
    cmap, norm = _listed_cmap(_QPF_COLORS, _QPF_BOUNDS)
    pf = ax.contourf(lo_s, la_s, inches, levels=_QPF_BOUNDS, cmap=cmap,
                     norm=norm, transform=ccrs.PlateCarree(), alpha=0.92,
                     zorder=1.6, extend='max')
    src = f"{_label()} · F000→F{F:03d} run total · max {mx:.2f}\""
    _glass_cbar(fig, ax, pf, 'Total Precip Accumulation (in)',
                ticks=[0.1, 0.5, 1.0, 2.0, 4.0, 6.0, 10.0, 20.0], extend='max')
    _finish_chart(fig, ax, tray,
                  _title(f'Total Precip Accumulation (F000→F{F:03d})'),
                  f"fcst_{MODEL}_ptotal_f{F:03d}", src_line=src,
                  stamps=(lo_s, la_s, inches, cmap, norm))


# ====================================================================
# WINTER WEATHER (2026-09-19) -- the COD winter menu
# ====================================================================
# Evan's Winter Wx group held two charts (MSLP/thickness/precip and 850 mb
# frontogenesis); NEXLAB's holds the snowfall family. All of it is the model's
# own fields and one piece of arithmetic:
#
#   snowfall, 10:1      every precip bucket the model TYPED AS SNOW at the
#                       bucket's end, times ten
#   snowfall, Kuchera   the same buckets, each times Kuchera's ratio for the
#                       warmest air between the ground and 700 mb at that hour
#                       (wm.kuchera_ratio -- the Kuchera Ratio chart's own
#                       function, so the two cannot disagree). 700 and not 500:
#                       the warm nose that melts snow lives below 700 mb, and
#                       each level is a whole-run series to download.
#   freezing rain QPF   the buckets typed as freezing rain, as liquid
#   depth change        the model's own snow depth now minus at F000, gains only
#   snow depth          the model's own field
#
# BUCKET BY BUCKET, never "total precip x the type at the end": a storm that
# starts as rain and ends as snow is the case a snowfall chart exists for.
#
# THREDDS MODELS ONLY (GFS, NAM 12 km, HRRR to F18): each ingredient is one
# whole-run series off the range cache, so a fan of 129 hours costs the same
# downloads as one frame. The NAM nest and the HRRR past F18 come out of
# per-hour GRIB files -- a hundred fetches a frame -- and ECMWF open data
# types no precipitation; each says so in words instead of drawing a guess.
_CSNOW_CANDS = ['Categorical_Snow_surface', 'Categorical_snow_surface']
_CFRZR_CANDS = ['Categorical_Freezing_Rain_surface',
                'Categorical_freezing_rain_surface']
_SNOD_CANDS = ['Snow_depth_surface']
_T2M_CANDS = ['Temperature_height_above_ground']
_KUCHERA_LEVELS = (92500, 85000, 70000)

_SNOW_BOUNDS = [0.1, 1, 2, 3, 4, 6, 8, 10, 12, 15, 18, 24, 30, 36, 48]
_SNOW_COLORS = ['#d6e9f8', '#a9d0f0', '#6fb0e6', '#3d8bd6', '#1f5fbf',
                '#1b3f9c', '#5a3fb0', '#8a3fc0', '#b83fbf', '#d94fa0',
                '#ea6f8a', '#f39a7c', '#f7c48a', '#fbe6b0']
_FZRA_BOUNDS = [0.01, 0.05, 0.10, 0.25, 0.50, 0.75, 1.0, 1.5, 2.0]
_FZRA_COLORS = ['#f6d5ee', '#eeaadf', '#e37fcd', '#d155b8', '#b4399f',
                '#8f2787', '#6a1a6b', '#47104c']
_DEPTH_BOUNDS = [0.5, 1, 2, 4, 6, 9, 12, 18, 24, 36, 48, 72, 96, 120]
_DEPTH_COLORS = ['#e3eef7', '#c4dcef', '#9cc4e4', '#6fa8d8', '#478bc9',
                 '#2f6db5', '#25529b', '#3c3f9e', '#5d3aa6', '#8238ad',
                 '#a83fae', '#c9559f', '#e0788f']


def _winter_feed_ok(what):
    md = _md()
    if md['kind'] != 'thredds' or MODEL in ('gefs', 'cfs'):
        logging.error(f"{what} is summed from every precipitation bucket of "
                      f"the run and the type the model gave each one, which "
                      f"this suite reads for the GFS, the NAM and the HRRR. "
                      f"Switch the model to one of those.")
        return False
    if _hrrr_off_thredds_span():
        logging.error(f"{what} on the HRRR stops at hour 18 here: past that "
                      f"the run exists only as one file per hour, and a "
                      f"snowfall total would be a hundred downloads a chart. "
                      f"Use the GFS or the NAM for the longer range.")
        return False
    return True


def _series_at(entry, h):
    """The record of an all-times series valid at run hour `h`, or None."""
    if entry is None or not entry['times'] or RUN_DT is None:
        return None
    want = RUN_DT + timedelta(hours=float(h))
    diffs = [abs((t - want).total_seconds()) for t in entry['times']]
    i = int(np.argmin(diffs))
    if diffs[i] > 5400:
        return None
    return np.asarray(entry['fields'][i], dtype='float64')


def _kuchera_tmax(h, shape):
    """Warmest air (K) from 2 m up to 700 mb at run hour `h`, below-ground
    levels left out, or None when the feed cannot say."""
    t2 = _series_at(_thredds_series(_T2M_CANDS, need_bounds=True, vlevel=2.0),
                    h)
    ps = _series_at(_thredds_series(['Pressure_surface'], need_bounds=True),
                    h)
    if t2 is None or t2.shape != shape:
        return None
    tmax = t2.copy()
    for lev in _KUCHERA_LEVELS:
        tl = _series_at(_thredds_series(['Temperature_isobaric'],
                                        need_bounds=True, vlevel=float(lev)),
                        h)
        if tl is None or tl.shape != shape:
            continue
        if ps is not None and ps.shape == shape:
            tl = np.where(ps >= lev, tl, np.nan)
        tmax = np.fmax(tmax, tl)
    return tmax


@tierable_accum
def fetch_accum_frozen(kind, h0, h1):
    """Frozen accumulation over (h0, h1] for the active THREDDS model.
    kind 'ten' | 'kuchera' -> snow depth in mm; 'fzra' -> liquid mm.
    Returns (mm2d, lat2d, lon2d) or None (reason already logged)."""
    step = _accum_cadence()
    cat = _thredds_series(_CFRZR_CANDS if kind == 'fzra' else _CSNOW_CANDS,
                          need_bounds=True)
    if cat is None:
        logging.error(f"The {_md()['label']} feed carries no precipitation-"
                      f"type field, so its precipitation cannot be sorted "
                      f"into snow and not-snow.")
        return None
    total, la, lo, h = None, None, None, float(h0)
    while h < h1 - _BND_TOL:
        e = min(h + step, float(h1))
        got = _thredds_accum_window(_APCP_CANDS, h, e)
        if got is None:
            return None
        mm, la, lo = got
        typed = _series_at(cat, e)
        if typed is None or typed.shape != mm.shape:
            logging.error(f"No precipitation type at hour {e:g} to sort the "
                          f"(F{h:g}, F{e:g}] bucket with.")
            return None
        amt = np.where(typed >= 0.5, mm, 0.0)
        if kind == 'ten':
            amt = amt * 10.0
        elif kind == 'kuchera':
            tmax = _kuchera_tmax(e, mm.shape)
            if tmax is None:
                logging.error(f"No temperature column at hour {e:g} for the "
                              f"Kuchera ratio.")
                return None
            amt = amt * np.nan_to_num(wm.kuchera_ratio(tmax), nan=10.0)
        total = amt if total is None else total + amt
        h = e
    if total is None:
        logging.error("Empty accumulation window requested.")
        return None
    return total, la, lo


def _frame_max(field, la, lo):
    """The field's maximum INSIDE the chart's frame. The fetch box carries a
    margin, and a stamp reading 37 in of snow depth off a Canadian icefield
    north of a frame that shows none is a number about somewhere else."""
    w, e, s_, n = wm.EXTENT
    f = np.nan_to_num(np.asarray(field, dtype='float64'), nan=0.0)
    inside = ((np.asarray(lo) >= w) & (np.asarray(lo) <= e)
              & (np.asarray(la) >= s_) & (np.asarray(la) <= n))
    return float(f[inside].max()) if inside.any() else 0.0


def _draw_inches(mm, la, lo, bounds, colors, cb_label, ticks, title, tag,
                 src, smooth=True):
    fig, ax, tray = _open_chart()
    if smooth:
        mm, la, lo = _smooth_for_display(mm, la, lo)
    inches = np.ma.masked_less(np.asarray(mm, dtype='float64') / 25.4,
                               bounds[0])
    cmap, norm = _listed_cmap(colors, bounds)
    pf = ax.contourf(lo, la, inches, levels=bounds, cmap=cmap, norm=norm,
                     transform=ccrs.PlateCarree(), alpha=0.92, zorder=1.6,
                     extend='max')
    _glass_cbar(fig, ax, pf, cb_label, ticks=ticks, extend='max')
    _finish_chart(fig, ax, tray, _title(title), tag, src_line=src,
                  stamps=(lo, la, inches, cmap, norm, bounds[0]))


_FROZEN = {'ten': ('Snowfall (10:1)', '10:1 ratio', 'sn'),
           'kuchera': ('Snowfall (Kuchera)', 'Kuchera ratio', 'snk'),
           'fzra': ('Freezing Rain QPF', 'as liquid', 'fzra')}


def _run_frozen_nbm(kind, hours_back):
    """The NBM's own snow and ice. It posts ONE snowfall, made with the
    blend's own snow-to-liquid ratio, so it answers the plain snowfall rows
    and declines the Kuchera ones rather than drawing the same field under
    two names; its ice is the FRAM accretion model's flat-ice accumulation --
    COD's 'Total Ice (FRAM est.)' -- on the freezing-rain row."""
    if kind == 'kuchera':
        logging.error("The NBM posts one snowfall, made with its own blended "
                      "snow ratio — it is on the plain Snowfall rows. A "
                      "Kuchera total needs a model's temperature column; use "
                      "the GFS, NAM or HRRR for that.")
        return
    F = _snap_to_cadence()
    h0 = 0 if hours_back is None else F - hours_back
    if F <= 0 or h0 < 0:
        logging.info(f"    F{F:03d} skipped — nothing to sum yet.")
        return
    var, names, what, to_mm = (
        ('FICEAC', ('ficeac', 'unknown'), 'ice accumulation', 1.0)
        if kind == 'fzra' else
        ('ASNOW', ('asnow', 'unknown'), 'snowfall', 1000.0))    # m -> mm
    got = _nbm_accum(var, names, h0, F, what)
    if got is None:
        return
    mm, la, lo = got[0] * to_mm, got[1], got[2]
    mx = _frame_max(mm, la, lo) / 25.4
    span = f'{hours_back}-h' if hours_back else 'Total'
    if kind == 'fzra':
        _draw_inches(mm, la, lo, _FZRA_BOUNDS, _FZRA_COLORS,
                     f'{span} Flat Ice Accumulation (in)',
                     [0.01, 0.10, 0.25, 0.50, 1.0, 2.0],
                     f'{span} Ice Accumulation (FRAM)',
                     f"fcst_{MODEL}_fzratot_f{F:03d}",
                     f"NBM · FRAM flat-ice accretion · F{h0:03d}→F{F:03d} · "
                     f"max {mx:.2f}\"", smooth=False)
    else:
        _draw_inches(mm, la, lo, _SNOW_BOUNDS, _SNOW_COLORS,
                     f'{span} Snowfall (in)',
                     [1, 2, 4, 6, 8, 12, 18, 24, 36, 48],
                     f'{span} Snowfall (NBM blended snow ratio)',
                     (f"fcst_{MODEL}_sn{hours_back}_f{F:03d}" if hours_back
                      else f"fcst_{MODEL}_sntot_f{F:03d}"),
                     f"NBM · snowfall by the blend's own snow-to-liquid "
                     f"ratio · F{h0:03d}→F{F:03d} · max {mx:.1f}\"",
                     smooth=False)


def _run_frozen(kind, hours_back=None):
    """One snowfall / freezing-rain chart: a rolling window ending at F
    (hours_back) or the run total (None)."""
    name, how, stem = _FROZEN[kind]
    if MODEL == 'nbm':
        return _run_frozen_nbm(kind, hours_back)
    if not _winter_feed_ok(name):
        return
    F = _snap_to_cadence()
    h0 = 0 if hours_back is None else F - hours_back
    if F <= 0 or h0 < 0:
        logging.info(f"    F{F:03d} skipped — "
                     + (f"{hours_back}-h window needs F ≥ {hours_back:03d}."
                        if hours_back else
                        "nothing has accumulated yet at hour 0."))
        return
    logging.info(f"CONUS {name} forecast ({_md()['label']}, "
                 f"F{h0:03d}→F{F:03d})...")
    got = fetch_accum_frozen(kind, h0, F)
    if got is None:
        return
    mm, la, lo = got
    mx = _frame_max(mm, la, lo) / 25.4
    span = f'{hours_back}-h' if hours_back else 'Total'
    tag = (f"fcst_{MODEL}_{stem}{hours_back}_f{F:03d}" if hours_back else
           f"fcst_{MODEL}_{stem}tot_f{F:03d}")
    src = (f"{_label()} · F{h0:03d}→F{F:03d} · precip typed "
           f"{'freezing rain' if kind == 'fzra' else 'snow'} bucket by "
           f"bucket, {how} · max {mx:.2f}\"")
    if kind == 'fzra':
        _draw_inches(mm, la, lo, _FZRA_BOUNDS, _FZRA_COLORS,
                     f'{span} Freezing Rain (in, liquid)',
                     [0.01, 0.10, 0.25, 0.50, 1.0, 2.0],
                     f'{span} Freezing Rain QPF', tag, src)
    else:
        _draw_inches(mm, la, lo, _SNOW_BOUNDS, _SNOW_COLORS,
                     f'{span} {name} (in)', [1, 2, 4, 6, 8, 12, 18, 24, 36, 48],
                     f'{span} {name}', tag, src)


def run_sn6(): _run_frozen('ten', 6)
def run_sn12(): _run_frozen('ten', 12)
def run_sn24(): _run_frozen('ten', 24)
def run_sntot(): _run_frozen('ten')
def run_snk6(): _run_frozen('kuchera', 6)
def run_snk12(): _run_frozen('kuchera', 12)
def run_snk24(): _run_frozen('kuchera', 24)
def run_snktot(): _run_frozen('kuchera')
def run_fzra(): _run_frozen('fzra')


_GUST_BOUNDS = [15, 20, 25, 30, 35, 40, 45, 50, 58, 65, 75, 90]
_GUST_COLORS = ['#cfe8f3', '#9fd3e6', '#6fbf9f', '#a8d65f', '#e8e04a',
                '#f5b83d', '#f08a2e', '#e3552a', '#c4262e', '#9c1f6b',
                '#6a1b9a']


def run_gust():
    """10 m wind gusts (kt), COD's surface row: the model's own surface gust
    with its 10 m wind vectors and isobars. 58 kt is on the ladder because it
    is the severe criterion.

    EVERY MODEL THE FROSTBYTE BLEND CAN RESOLVE TO (Evan, 2026-09-19: the GFS
    fill is blocks at CONUS scale, run it on the blend): the HRRR off THREDDS
    to F18 and out of its wrfsfc files past that -- so a pinned synoptic run
    carries the blend's near half to F48 at 3 km -- the NAM nest through the
    grib filter, the GFS beyond.

    WHICH MODELS ARE REFUSED is not written out here any more: it is
    _gust_gap(), the one function _unsupported_products() reads too, so the
    launcher can refuse the pair before it spends a lane on it."""
    md = _md()
    gap = _gust_gap()
    if gap:
        logging.error(gap)
        return

    def _gust_field():
        """This model's surface gust, whichever road it is on."""
        m = _md()
        if m['kind'] == 'msc':
            return _msc_field('WindGust', 'AGL-10m')
        if m['kind'] == 'ukmo':
            return _ukmo_field('wind_gust_at_10m')      # instantaneous
        if m['kind'] == 'icon':
            return _icon_mesh('vmax_10m', 'VMAX_10M')   # since the last post
        if _hrrr_off_thredds_span():
            return _hrrr_wrfsfc(('gust',))['gust']
        if m['kind'] == 'thredds':
            return _thredds_at_valid(['Wind_speed_gust_surface'])
        if m['kind'] == 'nomads_filter':
            return _nam3k_field({'lev_' + m.get('gust_level', 'surface'): 'on',
                                 'var_GUST': 'on'},
                                ('gust', 'i10fg', 'fg10'), what='GUST')
        if m['kind'] == 'ecmwf':
            # The IFS open data posts a 10 m gust (10fg) on levtype sfc, and
            # this is the same one-selector fetch _dust_fields already makes
            # on this model. The AIFS shares the kind and posts no 10fg at
            # any step (checked 2026-09-20), so it is turned away here as
            # well as at the gate -- asking for a field that is not there
            # would be a failure where the honest answer is a gap.
            if MODEL in _NO_GUST_MODELS:
                return None
            path = _ecmwf_fetch_grib(RUN_DT, _snap_ecmwf(FHR),
                                     [dict(param='10fg', levtype='sfc')])
            try:
                msgs = _read_grib_messages(path)
                got = next((msgs[n] for n in ('10fg', 'fg10', 'gust')
                            if n in msgs), None)
                if got is None:
                    return None
                # m/s out, like every other branch: run_gust scales to knots.
                return _grib_subset(*got, list(wm.EXTENT))
            finally:
                try:
                    os.unlink(path)
                except OSError:
                    pass
        return None

    g = tiered_2d(_gust_field)
    if g is None:
        # Past the gate, so this model HAS a road to a gust: the field did
        # not come down. Not a gap -- a fetch that failed at this hour.
        logging.error(f"The {md['label']} has a surface gust this suite "
                      f"reads, but none came down for F{FHR:03d}.")
        return
    kt = np.asarray(g[0], dtype='float64') * 1.94384
    fig, ax, tray = _open_chart()
    cmap, norm = _listed_cmap(_GUST_COLORS, _GUST_BOUNDS)
    # the accumulation charts' anti-blocking; the stamp below reads the RAW max
    kt_s, la_s, lo_s = _smooth_for_display(kt, g[1], g[2])
    pf = ax.contourf(lo_s, la_s, np.ma.masked_less(kt_s, _GUST_BOUNDS[0]),
                     levels=_GUST_BOUNDS, cmap=cmap, norm=norm,
                     transform=ccrs.PlateCarree(), alpha=0.88, zorder=1.6,
                     extend='max')
    _draw_mslp_overlay(ax, _fetch_mslp_hpa(), hl=False)
    _draw_wind_vectors(ax, _fetch_wind10())
    _glass_cbar(fig, ax, pf, '10 m Wind Gust (kt)',
                ticks=[15, 25, 35, 45, 58, 75, 90], extend='max')
    _finish_chart(fig, ax, tray, _title('10 m Wind Gusts'),
                  f"fcst_{MODEL}_gust_f{FHR:03d}",
                  src_line=f"{_label()} · surface gust · max "
                           f"{_frame_max(kt, g[1], g[2]):.0f} kt in frame")


# --- 24-h max / min temperature, 12-h height change (COD rows) -------------
_TMAX_CANDS = ['Maximum_temperature_height_above_ground_Mixed_intervals_Maximum',
               'Maximum_temperature_height_above_ground_6_Hour_Maximum',
               'Maximum_temperature_height_above_ground']
_TMIN_CANDS = ['Minimum_temperature_height_above_ground_Mixed_intervals_Minimum',
               'Minimum_temperature_height_above_ground_6_Hour_Minimum',
               'Minimum_temperature_height_above_ground']


def _window_extreme(which, h0, h1):
    """The 2 m temperature extreme (K) over (h0, h1] -> (field, lat, lon,
    how) or None. The model's own interval maxima/minima where the feed posts
    them with bounds that tile the window (they see every time step);
    otherwise the extreme of the posted 2 m temperatures inside it, which can
    only miss a peak between two posts and says so on the chart."""
    fn = np.fmax if which == 'max' else np.fmin
    ent = _thredds_series(_TMAX_CANDS if which == 'max' else _TMIN_CANDS,
                          need_bounds=True, vlevel=2.0)
    if ent is not None and ent['bounds']:
        recs = sorted((s_, e_, i) for i, (s_, e_) in enumerate(ent['bounds'])
                      if s_ >= h0 - _BND_TOL and e_ <= h1 + _BND_TOL
                      and e_ > s_)
        out, cur = None, float(h0)
        for s_, e_, i in recs:
            if s_ > cur + _BND_TOL:
                out = None                       # a hole: the window is not tiled
                break
            f = np.asarray(ent['fields'][i], dtype='float64')
            out = f if out is None else fn(out, f)
            cur = max(cur, e_)
        if out is not None and cur >= h1 - _BND_TOL:
            return out, ent['lat2d'], ent['lon2d'], "model interval extremes"
    t2 = _thredds_series(_T2M_CANDS, need_bounds=True, vlevel=2.0)
    if t2 is None or RUN_DT is None:
        return None
    out, n = None, 0
    for t, f in zip(t2['times'], t2['fields']):
        h = (t - RUN_DT).total_seconds() / 3600.0
        if h0 - _BND_TOL <= h <= h1 + _BND_TOL:
            f = np.asarray(f, dtype='float64')
            out = f if out is None else fn(out, f)
            n += 1
    if out is None or n < 3:
        return None
    return out, t2['lat2d'], t2['lon2d'], f"{which} of {n} posted 2 m temperatures"


def _run_t24(which):
    name = '24-h Max Temperature' if which == 'max' else '24-h Min Temperature'
    if not _winter_feed_ok(name):
        return
    if FHR < 24:
        logging.info(f"    F{FHR:03d} skipped — a 24-h window needs F ≥ 024.")
        return
    got = _window_extreme(which, FHR - 24, FHR)
    if got is None:
        logging.error(f"No 2 m temperature record covers F{FHR - 24:03d}→"
                      f"F{FHR:03d} on the {_md()['label']} feed.")
        return
    k, la, lo, how = got
    tf = (k - 273.15) * 9.0 / 5.0 + 32.0
    fig, ax, tray = _open_chart()
    tf_s, la_s, lo_s = _smooth_for_display(tf, la, lo)
    pf = ax.contourf(lo_s, la_s, tf_s, levels=np.arange(-40, 121, 2.0),
                     cmap=wm.get_ga_temp_cmap(),
                     norm=mcolors.Normalize(vmin=-40.0, vmax=120.0),
                     transform=ccrs.PlateCarree(), alpha=0.88, zorder=1.6,
                     extend='both')
    _glass_cbar(fig, ax, pf, f'2 m Temperature, 24-h {which.title()} (°F)',
                ticks=list(range(-40, 121, 20)), extend='both')
    _finish_chart(fig, ax, tray, _title(f'2 m {name} (F{FHR - 24:03d}→F{FHR:03d})'),
                  f"fcst_{MODEL}_t{which}24_f{FHR:03d}",
                  src_line=f"{_label()} · {how}")


def run_tmax24(): _run_t24('max')
def run_tmin24(): _run_t24('min')


def run_hgtchg500():
    """500 mb height change over the 12 h ending at F (dam), with the heights
    at F drawn over it: falls ahead of a trough, rises behind it."""
    if not _winter_feed_ok('The 12-h height change') or not _level_ok(50000):
        return
    if FHR < 12:
        logging.info(f"    F{FHR:03d} skipped — a 12-h change needs F ≥ 012.")
        return
    ent = _thredds_series(['Geopotential_height_isobaric'], need_bounds=True,
                          vlevel=50000.0)
    z1, z0 = _series_at(ent, FHR), _series_at(ent, FHR - 12)
    if z1 is None or z0 is None:
        logging.error(f"No 500 mb height at F{FHR - 12:03d} and F{FHR:03d} on "
                      f"the {_md()['label']} feed.")
        return
    la, lo = ent['lat2d'], ent['lon2d']
    d_s, la_s, lo_s = _smooth_for_display((z1 - z0) / 10.0, la, lo)
    z_s, _a, _b = _smooth_for_display(z1 / 10.0, la, lo)
    fig, ax, tray = _open_chart()
    lv = np.arange(-24, 24.1, 2.0)
    # under 2 dam either way is no change: masked, so the terrain shows there
    # (dropping the rung alone would fill -2..+2 as one white band)
    d_s = np.ma.masked_inside(d_s, -2.0, 2.0)
    pf = ax.contourf(lo_s, la_s, d_s, levels=lv, cmap='RdBu_r',
                     norm=mcolors.Normalize(vmin=-24, vmax=24),
                     transform=ccrs.PlateCarree(), alpha=0.85, zorder=1.6,
                     extend='both')
    cs = ax.contour(lo_s, la_s, z_s, levels=np.arange(480, 606, 6),
                    colors='white', linewidths=1.3,
                    transform=ccrs.PlateCarree(), zorder=2.2)
    for lb in ax.clabel(cs, fmt='%d', fontsize=wm.CONTOUR_LABEL_FS, inline=True):
        lb.set_fontweight(wm.CONTOUR_LABEL_WEIGHT)
        lb.set_path_effects([pe.withStroke(linewidth=wm.CONTOUR_LABEL_STROKE,
                                           foreground='black'), pe.Normal()])
    _glass_cbar(fig, ax, pf, '500 mb Height Change, 12 h (dam)',
                ticks=list(range(-24, 25, 6)), extend='both')
    _finish_chart(fig, ax, tray,
                  _title(f'500-hPa 12-h Height Change (F{FHR - 12:03d}→F{FHR:03d})'),
                  f"fcst_{MODEL}_hgtchg500_f{FHR:03d}",
                  src_line=f"{_label()} · heights at F{FHR:03d} in white, "
                           f"6 dam")


# --- ensemble mean AND spread ---------------------------------------------
# The chart an ensemble is FOR: the mean drawn as lines (where the members
# agree the pattern is), the spread filled under it (how much they disagree,
# and where). A tight mean over a quiet fill is a forecast to lean on; the
# same trough over a bright fill is thirty-one opinions.
_SPREAD = {
    'spread500': dict(lev='500_mb', var='HGT', names=('gh',), scale=1.0,
                      msc=('GeopotentialHeight', 'IsbL-0500'),
                      mean=lambda a: a / 10.0,
                      lines=np.arange(480, 606, 6), fmt='%d',
                      levels=[5, 10, 15, 20, 30, 40, 50, 60, 80, 100, 120],
                      label='500 mb Height Spread (m, 1 std dev)',
                      title='500-hPa Height: Ensemble Mean (dam) & Spread'),
    'spreadmslp': dict(lev='mean_sea_level', var='PRMSL',
                       msc=('Pressure', 'MSL'),
                       names=('prmsl', 'msl'), scale=0.01,
                       mean=lambda a: a / 100.0,
                       lines=np.arange(940, 1064, 4), fmt='%d',
                       levels=[0.5, 1, 1.5, 2, 3, 4, 5, 6, 8, 10, 12],
                       label='MSLP Spread (mb, 1 std dev)',
                       title='MSLP: Ensemble Mean (mb) & Spread'),
    'spreadt850': dict(lev='850_mb', var='TMP', names=('t',), scale=1.0,
                       msc=('AirTemp', 'IsbL-0850'),
                       mean=lambda a: a - 273.15,
                       lines=np.arange(-40, 41, 4), fmt='%d',
                       levels=[0.5, 1, 1.5, 2, 2.5, 3, 4, 5, 6, 8],
                       label='850 mb Temperature Spread (\u00b0C, 1 std dev)',
                       title='850-hPa Temperature: Ensemble Mean (\u00b0C) & Spread'),
}


def _run_spread(kind):
    md = _md()
    geps = md.get('msc', {}).get('style') == 'geps'
    ecens = bool(md.get('ens_system'))
    if not (geps or ecens) and not md.get('idx_alt', {}).get('spr'):
        logging.error(f"A mean-and-spread chart needs an ensemble, and the "
                      f"{md['label']} is one forecast. Switch the model to "
                      f"GEFS Ensemble.")
        return
    sp = _SPREAD[kind]
    n_members = md.get('n_members', 31)
    if ecens:
        # ECMWF's members, streamed one at a time into a mean and a spread
        # (fb_ecmwf_ens) -- in the units the GEFS's own files post, so
        # everything below is the same chart.
        red = _ecens_reduce(kind, _snap_ecmwf(FHR))
        if red is None:
            return
        mean, spr = _ecens_crop(red, red.mean), _ecens_crop(red, red.std)
        n_members = red.n
    elif geps:
        # the members' own mean and std dev, off one all-members file
        var, lev = sp['msc']
        mean = _msc_field(var, lev)
        spr = _MSC_SPREAD.get((var, lev, int(FHR)))
    else:
        req = {f"lev_{sp['lev']}": 'on', f"var_{sp['var']}": 'on'}
        mean = _nam3k_field(req, sp['names'],
                            what=f"{sp['var']} ensemble mean")
        spr = _nam3k_field(dict(req, _file='spr'), sp['names'],
                           what=f"{sp['var']} ensemble spread")
    if mean is None or spr is None:
        return
    m2, la, lo = mean
    s2 = np.asarray(spr[0], dtype='float64') * sp['scale']
    fig, ax, tray = _open_chart()
    # NaN-aware, and NOT _smooth_for_display: that one was written for
    # precipitation, where a missing cell is rightly zero. A missing cell of
    # PRESSURE turned to zero is a cliff of isobars down the frame's edge.
    la_s, lo_s = la, lo
    s_s = wm._nan_gaussian(np.asarray(s2, dtype='float64'), 1.0)
    m_s = wm._nan_gaussian(sp['mean'](np.asarray(m2, dtype='float64')), 1.0)
    pf = ax.contourf(lo_s, la_s, np.ma.masked_less(s_s, sp['levels'][0]),
                     levels=sp['levels'], cmap='YlOrRd', extend='max',
                     transform=ccrs.PlateCarree(), alpha=0.85, zorder=1.6)
    # DARK lines with a white halo: the fill under them is pale by design
    # (little spread is most of the map), and a white line there is no line.
    # Only what is inside the frame is contoured -- the fetch margin outside
    # it otherwise stacks a column of labels down the frame's edge.
    w_, e_, s_, n_ = wm.EXTENT
    m_in = np.where((lo_s >= w_) & (lo_s <= e_) & (la_s >= s_) & (la_s <= n_),
                    m_s, np.nan)
    cs = ax.contour(lo_s, la_s, m_in, levels=sp['lines'], colors='#10141c',
                    linewidths=1.7, transform=ccrs.PlateCarree(), zorder=2.2)
    _halo = [pe.Stroke(linewidth=3.4, foreground='white'), pe.Normal()]
    if hasattr(cs, 'set_path_effects'):
        cs.set_path_effects(_halo)
    for c in getattr(cs, 'collections', []) or []:
        c.set_path_effects(_halo)
    for t in ax.clabel(cs, fmt=sp['fmt'], fontsize=wm.CONTOUR_LABEL_FS,
                       inline=True) or []:
        t.set_color('#10141c')
        t.set_fontweight(wm.CONTOUR_LABEL_WEIGHT)
        t.set_path_effects([pe.Stroke(linewidth=wm.CONTOUR_LABEL_STROKE,
                                      foreground='white'),
                            pe.Normal()])
    _glass_cbar(fig, ax, pf, sp['label'], extend='max')
    _finish_chart(fig, ax, tray, _title(sp['title']),
                  f"fcst_{MODEL}_{kind}_f{FHR:03d}",
                  src_line=f"{md['label']} \u00b7 {n_members} "
                           f"members \u00b7 mean as lines, "
                           f"spread filled \u00b7 max spread in frame "
                           f"{_frame_max(s2, la, lo):.1f}")


# --- a convection-allowing ensemble: paintballs, not means -----------------
_MEMBER_INK = ['#ff4d4d', '#ffb02e', '#41e4ff', '#5fd08a', '#c77dff',
               '#f472b4', '#e7e04a']


def _each_member(params, names, what, fhr=None):
    """[(member, field2d, lat2d, lon2d)] for every member that answered."""
    global _IDX_MEMBER
    out, keep = [], _IDX_MEMBER
    try:
        for m in _md()['members']:
            _IDX_MEMBER = m
            got = _nam3k_field(params, names, fhr=fhr, what=f"{what}, member {m}")
            if got is not None:
                out.append((m, got[0], got[1], got[2]))
    finally:
        _IDX_MEMBER = keep
    return out


def _ens_cam_ok(name):
    md = _md()
    if md.get('members') and md.get('cam'):
        return True
    logging.error(f"{name} is drawn from the members of a convection-allowing "
                  f"ensemble, and the {md['label']} is not one. Switch the "
                  f"model to RRFS Ensemble.")
    return False


def _run_paintball(name, params, names, floor, unit, tag):
    """Each member's area at or over `floor`, in its own ink, with a black
    outline where at least three of five agree. The chart for the question a
    storm-scale ensemble answers: not 'how strong on average' but 'do they
    put it in the same place'."""
    if not _ens_cam_ok(name):
        return
    mem = _each_member(params, names, name)
    if len(mem) < 2:
        logging.error(f"Fewer than two members answered for F{FHR:03d}; a "
                      f"paintball of one run is just that run.")
        return
    fig, ax, tray = _open_chart()
    count, handles = None, []
    for k, (m, f, la, lo) in enumerate(mem):
        hit = np.where(np.nan_to_num(f, nan=-1e9) >= floor, 1.0, 0.0)
        ink = _MEMBER_INK[k % len(_MEMBER_INK)]
        if hit.any():
            ax.contourf(lo, la, hit, levels=[0.5, 1.5], colors=[ink],
                        alpha=0.55, transform=ccrs.PlateCarree(), zorder=1.6)
        handles.append(mpatches.Patch(color=ink, alpha=0.7, label=f"m{m:03d}"))
        if count is None:
            count, cla, clo = hit.copy(), la, lo
        elif hit.shape == count.shape:
            count += hit
    need = (len(mem) + 1) // 2
    if count is not None and (count >= need).any():
        ax.contour(clo, cla, gaussian_filter(count, 1.0),
                   levels=[need - 0.5], colors='black', linewidths=1.6,
                   transform=ccrs.PlateCarree(), zorder=2.4)
    handles.append(mlines.Line2D([], [], color='black', linewidth=1.6,
                                 label=f"{need}+ of {len(mem)} agree"))
    leg = ax.legend(handles=handles, loc='lower right', fontsize=9, ncol=2,
                    framealpha=0.85, facecolor=wm.LAND_COLOR,
                    edgecolor='black', labelcolor='white')
    leg.set_zorder(12)
    _finish_chart(fig, ax, tray, _title(f"{name} \u2265 {floor:g} {unit} \u2014 "
                                        f"Member Paintball"),
                  f"fcst_{MODEL}_{tag}_f{FHR:03d}",
                  src_line=f"{_label()} \u00b7 {len(mem)} members \u00b7 each "
                           f"member's footprint in its own ink")


def run_ensrefc():
    _run_paintball('Composite Reflectivity',
                   {'lev_entire_atmosphere_(considered_as_a_single_layer)': 'on',
                    'var_REFC': 'on'}, ('refc', 'refd'), 40.0, 'dBZ', 'ensrefc')


def run_ensuh():
    _run_paintball('2-5 km Updraft Helicity (past hour)',
                   {'lev_5000-2000_m_above_ground': 'on', 'var_MXUPHL': 'on'},
                   ('mxuphl', 'unknown'), 75.0, 'm\u00b2/s\u00b2', 'ensuh')


def run_ensqpf():
    """Run-total precipitation: the members' MEAN filled (the amount to
    expect over an area) and the WETTEST member's 1 in and 3 in lines over it
    (the amount one of them thinks is possible at a point)."""
    if not _ens_cam_ok('Ensemble QPF'):
        return
    F = int(FHR)
    if F <= 0:
        logging.error("Nothing has accumulated at hour 0.")
        return
    mem = _each_member({'lev_surface': 'on', 'var_APCP': 'on',
                        '_time_re': r'^0-\d+ (hour|day) acc'},
                       ('tp', 'apcp'), 'precipitation run total')
    mem = [x for x in mem if x[1].shape == mem[0][1].shape] if mem else []
    if len(mem) < 2:
        logging.error(f"Fewer than two members answered for F{F:03d}.")
        return
    stack = np.stack([np.clip(np.nan_to_num(x[1], nan=0.0), 0.0, None)
                      for x in mem])
    la, lo = mem[0][2], mem[0][3]
    mean_in, max_in = stack.mean(axis=0) / 25.4, stack.max(axis=0) / 25.4
    fig, ax, tray = _open_chart()
    cmap, norm = _listed_cmap(_QPF_COLORS, _QPF_BOUNDS)
    pf = ax.contourf(lo, la, np.ma.masked_less(mean_in, _QPF_BOUNDS[0]),
                     levels=_QPF_BOUNDS, cmap=cmap, norm=norm, alpha=0.9,
                     transform=ccrs.PlateCarree(), zorder=1.6, extend='max')
    # ~20 km: the wettest member's AREA of an inch, not every 3 km cell of it
    mx_s = gaussian_filter(max_in, 6.0)
    for lev, ls in ((1.0, '--'), (3.0, '-')):
        if (mx_s >= lev).any():
            ax.contour(lo, la, mx_s, levels=[lev], colors='black',
                       linewidths=1.5, linestyles=ls,
                       transform=ccrs.PlateCarree(), zorder=2.4)
    _glass_cbar(fig, ax, pf, 'Ensemble-Mean Precip Accumulation (in)',
                ticks=[0.1, 0.5, 1.0, 2.0, 4.0, 6.0, 10.0, 20.0], extend='max')
    _finish_chart(fig, ax, tray,
                  _title(f'Ensemble QPF: Mean & Wettest Member (F000\u2192F{F:03d})'),
                  f"fcst_{MODEL}_ensqpf_f{F:03d}",
                  src_line=f"{_label()} \u00b7 {len(mem)} members \u00b7 fill: "
                           f"mean \u00b7 black: wettest member 1 in (dashed) "
                           f"and 3 in \u00b7 max {_frame_max(max_in, la, lo):.2f}\"",
                  stamps=(lo, la, mean_in, cmap, norm))


def run_ensgust():
    """The strongest gust ANY member makes at each point."""
    if not _ens_cam_ok('Ensemble max gust'):
        return
    mem = _each_member({'lev_surface': 'on', 'var_GUST': 'on'},
                       ('gust', 'i10fg', 'fg10'), 'gust')
    mem = [x for x in mem if x[1].shape == mem[0][1].shape] if mem else []
    if len(mem) < 2:
        logging.error(f"Fewer than two members answered for F{FHR:03d}.")
        return
    kt = np.nanmax(np.stack([x[1] for x in mem]), axis=0) * 1.94384
    la, lo = mem[0][2], mem[0][3]
    fig, ax, tray = _open_chart()
    cmap, norm = _listed_cmap(_GUST_COLORS, _GUST_BOUNDS)
    pf = ax.contourf(lo, la, np.ma.masked_less(kt, _GUST_BOUNDS[0]),
                     levels=_GUST_BOUNDS, cmap=cmap, norm=norm, alpha=0.88,
                     transform=ccrs.PlateCarree(), zorder=1.6, extend='max')
    _glass_cbar(fig, ax, pf, 'Max Member 10 m Gust (kt)',
                ticks=[15, 25, 35, 45, 58, 75, 90], extend='max')
    _finish_chart(fig, ax, tray, _title('Max Gust of Any Member'),
                  f"fcst_{MODEL}_ensgust_f{FHR:03d}",
                  src_line=f"{_label()} \u00b7 {len(mem)} members \u00b7 max "
                           f"{_frame_max(kt, la, lo):.0f} kt in frame")


_ENS_ONLY_CMDS = {'ensrefc', 'ensuh', 'ensqpf', 'ensgust'}


# --- the HREF: NCEP's own ensemble products, one record a chart -----------
# Every chart here is ONE message out of ONE of the ensprod files (see the
# 'href' entry in MODELS): a byte range off its .idx, ~0.2-0.6 MB, cached on
# disk by the road like any other. Nothing is computed from members -- the
# PMM, the LPMM and the neighborhood probabilities are NCEP's, which is the
# point: they are the numbers SPC and WPC forecasters look at.
_HREF_ATM = 'entire atmosphere (considered as a single layer)'

# cmd -> (file, VAR, level, window h or None, title)
_HREF_FIELDS = {
    'hrefrefc': ('pmmn', 'REFC', _HREF_ATM, None,
                 'PMM Composite Reflectivity'),
    'hrefpmm': ('pmmn', 'APCP', 'surface', 1, 'PMM 1-h QPF'),
    'hrefpmm3': ('pmmn', 'APCP', 'surface', 3, 'PMM 3-h QPF'),
    'hreflpmm': ('lpmm', 'APCP', 'surface', 1, 'LPMM 1-h QPF'),
    'hreflpmm3': ('lpmm', 'APCP', 'surface', 3, 'LPMM 3-h QPF'),
    'hrefavg': ('avrg', 'APCP', 'surface', 1, 'Mean 1-h QPF'),
    'hrefavg3': ('avrg', 'APCP', 'surface', 3, 'Mean 3-h QPF'),
    'hreft2m': ('mean', 'TMP', '2 m above ground', None,
                'Mean 2 m Temperature'),
    'hreftd2m': ('mean', 'DPT', '2 m above ground', None,
                 'Mean 2 m Dewpoint'),
    'hrefcape': ('mean', 'CAPE', '90-0 mb above ground', None,
                 'Mean MLCAPE & MLCIN'),
}

# cmd -> (VAR, level, threshold as the .idx writes it, window h or None,
#         neighborhood?, title). The thresholds are the file's own, in its
# own SI units (12192 m is 40 kft, 288.71 K is 60 F); the file posts no
# others, so a row is a choice among these, not a number to invent.
# "Neighborhood" is what the .idx says of the record: NCEP marks the storm
# and QPF fields that way (40 km, smoothed), and the environment ones are
# plain point probabilities -- the fraction of the ten members.
_HREF_PROB = {
    'hrefp_refc40': ('REFC', _HREF_ATM, '>40', None, True,
                     'Composite Reflectivity ≥ 40 dBZ'),
    'hrefp_mxref50': ('MAXREF', '1000 m above ground', '>50', None, True,
                      '1-h Max 1 km Reflectivity ≥ 50 dBZ'),
    'hrefp_uh25': ('MXUPHL', '5000-2000 m above ground', '>25', None, True,
                   '2-5 km Updraft Helicity ≥ 25 m²/s²'),
    'hrefp_uh75': ('MXUPHL', '5000-2000 m above ground', '>75', None, True,
                   '2-5 km Updraft Helicity ≥ 75 m²/s²'),
    'hrefp_uh150': ('MXUPHL', '5000-2000 m above ground', '>150', None, True,
                    '2-5 km Updraft Helicity ≥ 150 m²/s²'),
    'hrefp_etop40': ('RETOP', _HREF_ATM, '>12192', None, True,
                     'Echo Tops ≥ 40 kft'),
    'hrefp_uvv20': ('MAXUVV', '400-1000 mb', '>20', None, False,
                    '1-h Max Updraft ≥ 20 m/s'),
    'hrefp_ltng': ('LTNG', 'surface', '>0.2', None, False,
                   'Lightning (> 0.2 flashes km⁻² per 5 min)'),
    'hrefp_cape1000': ('CAPE', '90-0 mb above ground', '>1000', None, False,
                       'MLCAPE ≥ 1000 J/kg'),
    'hrefp_cape2000': ('CAPE', '90-0 mb above ground', '>2000', None, False,
                       'MLCAPE ≥ 2000 J/kg'),
    'hrefp_srh200': ('HLCY', '3000-0 m above ground', '>200', None, False,
                     '0-3 km SRH ≥ 200 m²/s²'),
    'hrefp_shr40': ('VWSH', '0-6000 m above ground', '>20.6', None, False,
                    '0-6 km Shear ≥ 40 kt'),
    'hrefp_td60': ('DPT', '2 m above ground', '>288.71', None, False,
                   '2 m Dewpoint ≥ 60 °F'),
    'hrefp_pw15': ('PWAT', _HREF_ATM, '>37.5', None, False,
                   'Precipitable Water ≥ 1.5 in'),
    'hrefp_qpf1h05': ('APCP', 'surface', '>12.7', 1, True,
                      '1-h QPF ≥ 0.5 in'),
    'hrefp_qpf1h1': ('APCP', 'surface', '>25.4', 1, True,
                     '1-h QPF ≥ 1 in'),
    'hrefp_qpf3h1': ('APCP', 'surface', '>25.4', 3, True,
                     '3-h QPF ≥ 1 in'),
    'hrefp_qpf6h2': ('APCP', 'surface', '>50.8', 6, True,
                     '6-h QPF ≥ 2 in'),
    'hrefp_qpf24h3': ('APCP', 'surface', '>76.2', 24, True,
                      '24-h QPF ≥ 3 in'),
    'hrefp_sn6h3': ('WEASD', 'surface', '>7.62', 6, True,
                    '6-h Snow ≥ 3 in (0.3 in liquid at 10:1)'),
    'hrefp_fzra': ('CFRZR', 'surface', '>=1 <0', None, False,
                   'Freezing Rain'),
    'hrefp_snow': ('CSNOW', 'surface', '>=1 <0', None, False, 'Snow'),
    'hrefp_wind30': ('WIND', '10 m above ground', '>15.4', None, True,
                     '10 m Wind ≥ 30 kt'),
    'hrefp_frz': ('TMP', '2 m above ground', '<273.15', None, False,
                  '2 m Temperature Below 32 °F'),
    'hrefp_vis1': ('VIS', 'surface', '<1600', None, False,
                   'Visibility < 1 mi'),
    'hrefp_ceil1k': ('HGT', 'cloud ceiling', '<305', None, False,
                     'Ceiling < 1000 ft'),
}
_HREF_CMDS = frozenset(_HREF_FIELDS) | frozenset(_HREF_PROB)


def _href_window(cmd):
    """The accumulation window a command draws, in hours (None: not one)."""
    row = _HREF_FIELDS.get(cmd) or _HREF_PROB.get(cmd)
    return row[3] if row else None       # the 4th column in both tables


# WHICH HOURS A WINDOW IS POSTED AT. The 1-h window ends at every hour; the
# 3-h one at every third; the 6-, 12- and 24-h ones at every sixth (checked
# against the live prob .idx, F01-F48: 0-12 at F12, 6-18 at F18, 12-36 at
# F36). So a window chart has a CADENCE of its own, coarser than the model's,
# and a FLOOR -- its own width -- like p6/p12/p24. _feed_step snaps a fan
# onto the cadence; the launcher mirrors it (frostbyte_gui.FAN_CADENCE) so it
# never asks for the hours between.
_HREF_CADENCE = {c: min(w, 6) for c in _HREF_CMDS
                 for w in (_href_window(c),) if w and w > 1}
# (Not named '... accumulation': that sentence sends the reader to MRMS and
# ptotal, and a probability has neither.)
_WINDOW_FLOOR.update({c: (_href_window(c), f'HREF {_href_window(c)}-h window')
                      for c in _HREF_CADENCE})


def _href_window_re(F, w):
    """The .idx time column of the w-hour window ending at F: '9-12 hour
    acc fcst', or '0-1 day acc fcst' where both ends fall on whole days."""
    a = int(F) - int(w)
    alts = [rf'{a}-{int(F)} hour acc']
    if a % 24 == 0 and int(F) % 24 == 0:
        alts.append(rf'{a // 24}-{int(F) // 24} day acc')
    return '^(' + '|'.join(alts) + ')'


def _href_ok(product):
    if _md().get('href_only'):
        return True
    logging.error(f"{product} is one of NCEP's own HREF ensemble products "
                  f"(its mean, probability-matched mean and probability "
                  f"files), and the {_md()['label']} is not the HREF. Switch "
                  f"the model to HREF.")
    return False


def _href_field(file, var, level, thr=None, window=None, what='field'):
    """One record of one ensprod file at FHR -> (field2d, lat2d, lon2d) or
    None, cropped to the frame. `thr` picks a probability record by the
    threshold its .idx names; `window` an accumulation by its width."""
    params = {'lev_' + level.replace(' ', '_'): 'on', 'var_' + var: 'on'}
    if file != 'mean':
        params['_file'] = file
    if thr:
        params['_extra_re'] = '^' + re.escape('prob ' + thr) + '(:|$)'
    if window:
        params['_time_re'] = _href_window_re(FHR, window)
    try:
        return _nam3k_field(params, (), what=what)
    except Exception as e:                                    # noqa: BLE001
        logging.error(f"{_md()['label']}: {what} for F{FHR:03d}: {e}"
                      f"{_beyond_run_hint(str(e))}")
        return None


def _href_window_says(cmd):
    """None when this hour carries the command's window, or the skip line."""
    w = _href_window(cmd)
    if not w or w == 1:
        return None
    if FHR < w:
        return f"F{FHR:03d} skipped — a {w}-h window needs F ≥ {w:03d}."
    if FHR % _HREF_CADENCE[cmd]:
        return (f"F{FHR:03d} skipped — NCEP posts the HREF's {w}-h "
                f"window every {_HREF_CADENCE[cmd]} hours.")
    return None


def _href_span(w):
    return f" (F{FHR - w:03d}→F{FHR:03d})" if w else ''


def _href_src(what):
    return (f"{_label()} · 10 members · {what} · NCEP HREF "
            f"ensemble products")


# Probability: pale below 30 %, where ten members put a storm somewhere near
# by chance, and saturated from 50 up, with the 50 % line drawn.
_HREF_PROB_BOUNDS = [5, 10, 20, 30, 40, 50, 60, 70, 80, 90, 100]
_HREF_PROB_COLORS = ['#d6ecf7', '#9fcbe6', '#5b9fd3', '#2f6fb8', '#39a85a',
                     '#96cf46', '#f3de45', '#f5a338', '#e4542d', '#a8182a']


def _run_href_prob(cmd):
    var, level, thr, w, nbhd, title = _HREF_PROB[cmd]
    if not _href_ok(f"HREF probability of {title}"):
        return
    skip = _href_window_says(cmd)
    if skip:
        logging.info(f"    {skip}")
        return
    got = _href_field('prob', var, level, thr, w, what=f"P({title})")
    if got is None:
        return
    p, la, lo = got
    p = np.clip(np.asarray(p, dtype='float64'), 0.0, 100.0)
    fig, ax, tray = _open_chart()
    cmap, norm = _listed_cmap(_HREF_PROB_COLORS, _HREF_PROB_BOUNDS)
    pf = ax.contourf(lo, la, np.ma.masked_less(np.nan_to_num(p, nan=0.0),
                                               _HREF_PROB_BOUNDS[0]),
                     levels=_HREF_PROB_BOUNDS, cmap=cmap, norm=norm,
                     alpha=0.88, transform=ccrs.PlateCarree(), zorder=1.6)
    if (np.nan_to_num(p) >= 50).any():
        ax.contour(lo, la, np.nan_to_num(p, nan=0.0), levels=[50],
                   colors='black', linewidths=1.3,
                   transform=ccrs.PlateCarree(), zorder=2.4)
    kind = 'Neighborhood Probability' if nbhd else 'Probability'
    _glass_cbar(fig, ax, pf, f'{kind} (%)', ticks=_HREF_PROB_BOUNDS[1:],
                extend='neither')
    _finish_chart(fig, ax, tray, _title(f"{kind}: {title}{_href_span(w)}"),
                  f"fcst_{MODEL}_{cmd}_f{FHR:03d}",
                  src_line=_href_src(
                      ('40 km neighborhood' if nbhd else 'share of members')
                      + f" · black: 50 % · max "
                        f"{_frame_max(p, la, lo):.0f} % in frame"))


def _run_href_field(cmd):
    file, var, level, w, title = _HREF_FIELDS[cmd]
    if not _href_ok(f"The HREF {title}"):
        return
    skip = _href_window_says(cmd)
    if skip:
        logging.info(f"    {skip}")
        return
    got = _href_field(file, var, level, window=w, what=title)
    if got is None:
        return
    fld, la, lo = got
    tag = f"fcst_{MODEL}_{cmd}_f{FHR:03d}"
    if var == 'APCP':
        mm = np.clip(np.nan_to_num(np.asarray(fld, dtype='float64'),
                                   nan=0.0), 0.0, None)
        how = {'pmmn': 'probability-matched mean',
               'lpmm': 'localized probability-matched mean',
               'avrg': 'ensemble mean'}[file]
        _draw_inches(mm, la, lo, _QPF_BOUNDS, _QPF_COLORS,
                     f'{title} (in)', [0.1, 0.25, 0.5, 1.0, 2.0, 3.0, 5.0],
                     f"{title}{_href_span(w)}", tag,
                     _href_src(f"{how} · max "
                               f"{_frame_max(mm, la, lo) / 25.4:.2f}\" in "
                               f"frame"), smooth=False)
        return
    if var == 'CAPE':
        cin = _href_field('mean', 'CIN', level, what='mean MLCIN')
        wm.render_cape_chart(lo, la, _phys(fld, 0.0, 12000.0), 'mlcape',
                             VALID_DT or datetime.now(timezone.utc),
                             _title(title), tag,
                             cin=(None if cin is None
                                  else _phys(cin[0], -2000.0, 0.0)),
                             src_line=_href_src('weighted mean, 90-0 mb '
                                                'mixed layer'))
        return
    fig, ax, tray = _open_chart()
    if var == 'REFC':
        dbz = _phys(fld, -35.0, 90.0)
        cmap, norm = _listed_cmap(_DBZ_COLORS, _DBZ_BOUNDS)
        pf = ax.pcolormesh(lo, la, np.ma.masked_invalid(
                               np.ma.masked_less(dbz, _DBZ_BOUNDS[0])),
                           cmap=cmap, norm=norm, transform=ccrs.PlateCarree(),
                           zorder=1.6, shading='auto')
        bar, ticks, src = ('PMM Composite Reflectivity (dBZ)',
                           _DBZ_BOUNDS[::2],
                           'probability-matched mean · white: mean MSLP')
    else:
        f_ = (np.asarray(fld, dtype='float64') - 273.15) * 1.8 + 32.0
        if var == 'TMP':
            levels, cmap = np.arange(-40, 122, 2), wm.get_ga_temp_cmap()
            norm = mcolors.Normalize(vmin=-100.0, vmax=130.0)
        else:
            levels, cmap = np.arange(-20, 86, 2), wm.get_dewpoint_cmap()
            norm = mcolors.Normalize(vmin=-20.0, vmax=85.0)
        pf = ax.contourf(lo, la, f_, levels=levels, cmap=cmap, norm=norm,
                         extend='both', alpha=0.85,
                         transform=ccrs.PlateCarree(), zorder=1.6)
        if var == 'TMP' and np.nanmin(f_) < 32.0 < np.nanmax(f_):
            ax.contour(lo, la, f_, levels=[32.0], colors='#1e5bff',
                       linewidths=1.6, transform=ccrs.PlateCarree(),
                       zorder=2.3)
        bar = f"{title} (°F)"
        ticks = list(levels[::10])
        src = ('weighted mean · white: mean MSLP'
               + (' · blue: 32 °F' if var == 'TMP' else ''))
    _draw_mslp_overlay(ax, _fetch_mslp_hpa(), hl=False)
    _glass_cbar(fig, ax, pf, bar, ticks=ticks,
                extend='max' if var == 'REFC' else 'both')
    _finish_chart(fig, ax, tray, _title(title), tag, src_line=_href_src(src))


_HREF_RUNS = {c: (lambda c=c: _run_href_field(c)) for c in _HREF_FIELDS}
_HREF_RUNS.update({c: (lambda c=c: _run_href_prob(c)) for c in _HREF_PROB})


# --- the SREF: the same road, 26 members at 16 km, every hour in one file --
# Each chart is one record of one ensprod file (the 'sref' entry in MODELS),
# fetched by _href_field -- the time column picks the hour. The probabilities
# are POINT probabilities: the share of the 26 members past the threshold,
# no neighborhood, so at 16 km they read as what the ensemble thinks of a
# place rather than of a storm.

# cmd -> (file, VAR, level, window h or None, title)
_SREF_FIELDS = {
    'sreft2m': ('mean', 'TMP', '2 m above ground', None,
                'Mean 2 m Temperature'),
    'sreftd2m': ('mean', 'DPT', '2 m above ground', None,
                 'Mean 2 m Dewpoint'),
    'srefcape': ('mean', 'CAPE', 'surface', None, 'Mean SBCAPE & CIN'),
    'srefqpf3': ('mean', 'APCP', 'surface', 3, 'Mean 3-h QPF'),
    'srefqpf6': ('mean', 'APCP', 'surface', 6, 'Mean 6-h QPF'),
    'srefqpf12': ('mean', 'APCP', 'surface', 12, 'Mean 12-h QPF'),
    'srefqpf24': ('mean', 'APCP', 'surface', 24, 'Mean 24-h QPF'),
    'srefqpfmax24': ('max', 'APCP', 'surface', 24,
                     'Wettest-Member 24-h QPF'),
    'srefsnow24': ('mean', 'SNOL', 'surface', 24, 'Mean 24-h Snowfall'),
}

# cmd -> (VAR, level, threshold as the .idx writes it, window h or None,
#         title). The file's own thresholds in its own units (SNOL is snow
# DEPTH in mm: 101.6 is 4 in; 12.89 m/s is 25 kt; 273 K is freezing).
_SREF_PROB = {
    'srefp_qpf3h01': ('APCP', 'surface', '>0.25', 3, '3-h QPF ≥ 0.01 in'),
    'srefp_qpf6h05': ('APCP', 'surface', '>12.7', 6, '6-h QPF ≥ 0.5 in'),
    'srefp_qpf12h1': ('APCP', 'surface', '>25.4', 12, '12-h QPF ≥ 1 in'),
    'srefp_qpf24h1': ('APCP', 'surface', '>25.4', 24, '24-h QPF ≥ 1 in'),
    'srefp_qpf24h2': ('APCP', 'surface', '>50.8', 24, '24-h QPF ≥ 2 in'),
    'srefp_sn12h1': ('SNOL', 'surface', '>25.4', 12, '12-h Snowfall ≥ 1 in'),
    'srefp_sn24h4': ('SNOL', 'surface', '>101.6', 24,
                     '24-h Snowfall ≥ 4 in'),
    'srefp_sn24h8': ('SNOL', 'surface', '>203.2', 24,
                     '24-h Snowfall ≥ 8 in'),
    'srefp_cape1000': ('CAPE', 'surface', '>1000', None,
                       'SBCAPE ≥ 1000 J/kg'),
    'srefp_cape2000': ('CAPE', 'surface', '>2000', None,
                       'SBCAPE ≥ 2000 J/kg'),
    'srefp_srh200': ('HLCY', '3000-0 m above ground', '>200', None,
                     '0-3 km SRH ≥ 200 m²/s²'),
    'srefp_li4': ('PLI', '30-0 mb above ground', '<-4', None,
                  'Lifted Index ≤ −4'),
    'srefp_wind25': ('WIND', '10 m above ground', '>12.89', None,
                     '10 m Wind ≥ 25 kt'),
    'srefp_wind34': ('WIND', '10 m above ground', '>17.5', None,
                     '10 m Wind ≥ 34 kt'),
    'srefp_frz': ('TMP', '2 m above ground', '<273', None,
                  '2 m Temperature Below 32 °F'),
    'srefp_t850frz': ('TMP', '850 mb', '<273', None,
                      '850 mb Temperature Below 0 °C'),
    'srefp_rain': ('CRAIN', 'surface', '=1', None, 'Rain'),
    'srefp_snow': ('CSNOW', 'surface', '=1', None, 'Snow'),
    'srefp_fzra': ('CFRZR', 'surface', '=1', None, 'Freezing Rain'),
    'srefp_icep': ('CICEP', 'surface', '=1', None, 'Sleet'),
    'srefp_vis1': ('VIS', 'surface', '<1609', None, 'Visibility < 1 mi'),
    'srefp_ceil1k': ('HGT', 'cloud ceiling', '<305', None,
                     'Ceiling < 1000 ft'),
    'srefp_ceil500': ('HGT', 'cloud ceiling', '<152.5', None,
                      'Ceiling < 500 ft'),
}
_SREF_CMDS = frozenset(_SREF_FIELDS) | frozenset(_SREF_PROB)
# Every window ends at every one of the model's own 3-hourly steps, so a
# window has a FLOOR (its width) and no cadence of its own.
_WINDOW_FLOOR.update({c: (row[3], f'SREF {row[3]}-h window')
                      for c, row in (*_SREF_FIELDS.items(),
                                     *_SREF_PROB.items())
                      if row[3]})


def _sref_ok(product):
    if _md().get('sref_only'):
        return True
    logging.error(f"{product} is one of NCEP's own SREF ensemble products "
                  f"(its mean, member-max and probability files), and the "
                  f"{_md()['label']} is not the SREF. Switch the model to "
                  f"SREF.")
    return False


def _sref_window_says(w):
    """None when this hour carries a w-hour window, or the skip line."""
    if w and FHR < w:
        return f"F{FHR:03d} skipped — a {w}-h window needs F ≥ {w:03d}."
    return None


def _sref_src(what):
    return f"{_label()} · 26 members · {what} · NCEP SREF ensemble products"


def _run_sref_prob(cmd):
    var, level, thr, w, title = _SREF_PROB[cmd]
    if not _sref_ok(f"SREF probability of {title}"):
        return
    skip = _sref_window_says(w)
    if skip:
        logging.info(f"    {skip}")
        return
    got = _href_field('prob', var, level, thr, w, what=f"P({title})")
    if got is None:
        return
    p, la, lo = got
    p = np.clip(np.asarray(p, dtype='float64'), 0.0, 100.0)
    fig, ax, tray = _open_chart()
    cmap, norm = _listed_cmap(_HREF_PROB_COLORS, _HREF_PROB_BOUNDS)
    pf = ax.contourf(lo, la, np.ma.masked_less(np.nan_to_num(p, nan=0.0),
                                               _HREF_PROB_BOUNDS[0]),
                     levels=_HREF_PROB_BOUNDS, cmap=cmap, norm=norm,
                     alpha=0.88, transform=ccrs.PlateCarree(), zorder=1.6)
    if (np.nan_to_num(p) >= 50).any():
        ax.contour(lo, la, np.nan_to_num(p, nan=0.0), levels=[50],
                   colors='black', linewidths=1.3,
                   transform=ccrs.PlateCarree(), zorder=2.4)
    _draw_mslp_overlay(ax, _fetch_mslp_hpa(), hl=False)
    _glass_cbar(fig, ax, pf, 'Probability (%)', ticks=_HREF_PROB_BOUNDS[1:],
                extend='neither')
    _finish_chart(fig, ax, tray, _title(f"Probability: {title}"
                                        f"{_href_span(w)}"),
                  f"fcst_{MODEL}_{cmd}_f{FHR:03d}",
                  src_line=_sref_src(
                      f"share of members · black: 50 % · white: mean MSLP · "
                      f"max {_frame_max(p, la, lo):.0f} % in frame"))


def _run_sref_field(cmd):
    file, var, level, w, title = _SREF_FIELDS[cmd]
    if not _sref_ok(f"The SREF {title}"):
        return
    skip = _sref_window_says(w)
    if skip:
        logging.info(f"    {skip}")
        return
    got = _href_field(file, var, level, window=w, what=title)
    if got is None:
        return
    fld, la, lo = got
    tag = f"fcst_{MODEL}_{cmd}_f{FHR:03d}"
    if var in ('APCP', 'SNOL'):
        mm = np.clip(np.nan_to_num(np.asarray(fld, dtype='float64'),
                                   nan=0.0), 0.0, None)
        how = 'member maximum' if file == 'max' else 'weighted mean'
        if var == 'SNOL':
            bounds, colors, ticks = (_SNOW_BOUNDS, _SNOW_COLORS,
                                     [1, 2, 4, 6, 8, 12, 18, 24])
        else:
            bounds, colors, ticks = (_QPF_BOUNDS, _QPF_COLORS,
                                     [0.1, 0.25, 0.5, 1.0, 2.0, 3.0, 5.0])
        _draw_inches(mm, la, lo, bounds, colors, f'{title} (in)', ticks,
                     f"{title}{_href_span(w)}", tag,
                     _sref_src(f"{how} · max "
                               f"{_frame_max(mm, la, lo) / 25.4:.2f}\" in "
                               f"frame"))
        return
    if var == 'CAPE':
        cin = _href_field('mean', 'CIN', level, what='mean SBCIN')
        wm.render_cape_chart(lo, la, _phys(fld, 0.0, 12000.0), 'sbcape',
                             VALID_DT or datetime.now(timezone.utc),
                             _title(title), tag,
                             cin=(None if cin is None
                                  else _phys(cin[0], -2000.0, 0.0)),
                             src_line=_sref_src('weighted mean, surface-'
                                                'based parcel'))
        return
    fig, ax, tray = _open_chart()
    f_ = (np.asarray(fld, dtype='float64') - 273.15) * 1.8 + 32.0
    if var == 'TMP':
        levels, cmap = np.arange(-40, 122, 2), wm.get_ga_temp_cmap()
        norm = mcolors.Normalize(vmin=-100.0, vmax=130.0)
    else:
        levels, cmap = np.arange(-20, 86, 2), wm.get_dewpoint_cmap()
        norm = mcolors.Normalize(vmin=-20.0, vmax=85.0)
    pf = ax.contourf(lo, la, f_, levels=levels, cmap=cmap, norm=norm,
                     extend='both', alpha=0.85,
                     transform=ccrs.PlateCarree(), zorder=1.6)
    if var == 'TMP' and np.nanmin(f_) < 32.0 < np.nanmax(f_):
        ax.contour(lo, la, f_, levels=[32.0], colors='#1e5bff',
                   linewidths=1.6, transform=ccrs.PlateCarree(), zorder=2.3)
    _draw_mslp_overlay(ax, _fetch_mslp_hpa(), hl=False)
    _glass_cbar(fig, ax, pf, f"{title} (°F)", ticks=list(levels[::10]),
                extend='both')
    _finish_chart(fig, ax, tray, _title(title), tag,
                  src_line=_sref_src('weighted mean · white: mean MSLP'
                                     + (' · blue: 32 °F' if var == 'TMP'
                                        else '')))


_SREF_RUNS = {c: (lambda c=c: _run_sref_field(c)) for c in _SREF_FIELDS}
_SREF_RUNS.update({c: (lambda c=c: _run_sref_prob(c)) for c in _SREF_PROB})


def run_spread500(): _run_spread('spread500')
def run_spreadmslp(): _run_spread('spreadmslp')
def run_spreadt850(): _run_spread('spreadt850')


# --- ECMWF's ensembles, member by member ------------------------------------
# The IFS ENS and the AIFS ENS post MEMBERS and nothing reduced, so each chart
# here streams the fifty-odd messages of the one quantity it shows through
# fb_ecmwf_ens (float32 mean and variance, a uint8 count per threshold; a few
# members in memory at a time, only the reduction kept on disk). What each
# quantity is, member by member:
#   * a spread chart's posted field (gh 500, msl, t 850);
#   * 'qpf24', the 24 hours ending at F -- each member's own run total
#     differenced, because the spread of a difference is not the difference
#     of two spreads;
#   * 't2m', the 2 m temperature;
#   * 'wind10', the speed of each member's own 10 m vector (the mean of the
#     speeds, not the speed of the mean wind, which calms where members
#     disagree on direction).
# Every chart off one quantity asks for that quantity's WHOLE threshold set,
# so they share a single pass: the QPF mean-and-spread chart and its three
# probability charts are one download between them.
_ECENS_SPREAD_FIELD = {'spread500': ('gh', 'pl', 500),
                       'spreadmslp': ('msl', 'sfc', None),
                       'spreadt850': ('t', 'pl', 850)}
_KT_MS = 0.514444
_ECENS_THRESHOLDS = {
    'qpf24': (('ge', 12.7), ('ge', 25.4), ('ge', 50.8)),          # mm
    't2m': (('le', 273.15), ('ge', 305.372)),                     # 32, 90 F
    'wind10': (('ge', 25 * _KT_MS), ('ge', 34 * _KT_MS)),         # m/s
}
# subcommand -> (quantity, which of its thresholds, what it asks)
_ECENS_PROB = {
    'probqpf05': ('qpf24', 0, '24-h Precip \u2265 0.50 in'),
    'probqpf1': ('qpf24', 1, '24-h Precip \u2265 1.00 in'),
    'probqpf2': ('qpf24', 2, '24-h Precip \u2265 2.00 in'),
    'probt32': ('t2m', 0, '2 m Temperature \u2264 32\u00b0F'),
    'probt90': ('t2m', 1, '2 m Temperature \u2265 90\u00b0F'),
    'probwind25': ('wind10', 0, '10 m Wind \u2265 25 kt'),
    'probwind34': ('wind10', 1, '10 m Wind \u2265 34 kt'),
}
# What the two ensembles draw, and all they draw (main() refuses the rest).
_ECENS_CMDS = set(_SPREAD) | {'spreadqpf'} | set(_ECENS_PROB)


def _ecens_needs(qty, F):
    """fb_ecmwf_ens needs and the per-member derivation for one quantity."""
    if qty == 'qpf24':
        now, then = (F, 'tp', None), (F - 24, 'tp', None)
        return ([(F, 'tp', 'sfc', None), (F - 24, 'tp', 'sfc', None)],
                lambda d: np.maximum(d[now] - d[then], 0.0))
    if qty == 't2m':
        return [(F, '2t', 'sfc', None)], lambda d: d[(F, '2t', None)]
    if qty == 'wind10':
        return ([(F, '10u', 'sfc', None), (F, '10v', 'sfc', None)],
                lambda d: np.hypot(d[(F, '10u', None)], d[(F, '10v', None)]))
    p, lt, lv = _ECENS_SPREAD_FIELD[qty]
    key = (F, p, None if lv is None else str(lv))
    return [(F, p, lt, lv)], lambda d: d[key]


def _ecens_reduce(qty, F):
    """The active ECMWF ensemble's reduction of ``qty`` at step F, or None
    (having said why)."""
    md = _md()
    import fb_ecmwf_ens
    needs, derive = _ecens_needs(qty, F)
    logging.info(f"Streaming the {md['label']} members for {qty} at "
                 f"F{F:03d}...")
    try:
        return fb_ecmwf_ens.reduce(RUN_DT, md['ens_system'], needs, derive,
                                   tag=qty,
                                   thresholds=_ECENS_THRESHOLDS.get(qty, ()))
    except Exception as e:                                    # noqa: BLE001
        logging.error(f"{md['label']} {qty} F{F:03d} failed: {e}")
        return None


def _ecens_crop(red, field):
    """A reduced global field, cut to the fetch box -> (vals, lat2d, lon2d)."""
    return _grib_subset(field, red.lat, red.lon,
                        [BOX['west'], BOX['east'], BOX['south'], BOX['north']])


def _ecens_ok(name):
    if _md().get('ens_system'):
        return True
    logging.error(f"{name} is counted member by member, and the "
                  f"{_md()['label']} posts no members this suite reads. "
                  f"Switch the model to ECMWF ENS or ECMWF AIFS ENS.")
    return False


def _ecens_window(F):
    """False (having said why) when a 24-h window does not fit before F."""
    if F >= 24:
        return True
    logging.info(f"    F{F:03d} skipped \u2014 a 24-h window needs F \u2265 024.")
    return False


def _dark_lines(ax, cs, fmt):
    """The spread chart's dark contour with a white halo, labelled."""
    halo = [pe.Stroke(linewidth=3.4, foreground='white'), pe.Normal()]
    if hasattr(cs, 'set_path_effects'):
        cs.set_path_effects(halo)
    for c in getattr(cs, 'collections', []) or []:
        c.set_path_effects(halo)
    for t in ax.clabel(cs, fmt=fmt, fontsize=wm.CONTOUR_LABEL_FS,
                       inline=True) or []:
        t.set_color('#10141c')
        t.set_fontweight(wm.CONTOUR_LABEL_WEIGHT)
        t.set_path_effects([pe.Stroke(linewidth=wm.CONTOUR_LABEL_STROKE,
                                      foreground='white'),
                            pe.Normal()])


def run_spreadqpf():
    """24-h QPF: the members' mean filled (the amount to expect over an
    area), their spread as lines over it (how far apart they are about it).
    """
    if not _ecens_ok('24-h QPF Mean & Spread'):
        return
    F = _snap_ecmwf(FHR)
    if not _ecens_window(F):
        return
    red = _ecens_reduce('qpf24', F)
    if red is None:
        return
    mm, la, lo = _ecens_crop(red, red.mean)
    sd_in = _ecens_crop(red, red.std)[0] / 25.4
    fig, ax, tray = _open_chart()
    mm_s, la_s, lo_s = _smooth_for_display(mm, la, lo)
    cmap, norm = _listed_cmap(_QPF_COLORS, _QPF_BOUNDS)
    pf = ax.contourf(lo_s, la_s, np.ma.masked_less(mm_s / 25.4, _QPF_BOUNDS[0]),
                     levels=_QPF_BOUNDS, cmap=cmap, norm=norm, alpha=0.9,
                     transform=ccrs.PlateCarree(), zorder=1.6, extend='max')
    s_s = wm._nan_gaussian(np.asarray(sd_in, dtype='float64'), 1.0)
    lines = [v for v in (0.25, 0.5, 1.0, 2.0, 4.0) if (s_s >= v).any()]
    if lines:
        cs = ax.contour(lo, la, s_s, levels=lines, colors='#10141c',
                        linewidths=1.5, transform=ccrs.PlateCarree(),
                        zorder=2.2)
        _dark_lines(ax, cs, '%g')
    _glass_cbar(fig, ax, pf, 'Ensemble-Mean 24-h Precip (in)',
                ticks=[0.1, 0.5, 1.0, 2.0, 4.0, 6.0, 10.0, 20.0], extend='max')
    _finish_chart(fig, ax, tray,
                  _title(f'24-h QPF: Ensemble Mean & Spread '
                         f'(F{F - 24:03d}\u2192F{F:03d})'),
                  f"fcst_{MODEL}_spreadqpf_f{F:03d}",
                  stamps=(lo_s, la_s, mm_s / 25.4, cmap, norm),
                  src_line=f"{_md()['label']} \u00b7 {red.n} members \u00b7 "
                           f"fill: mean \u00b7 lines: spread (1 std dev, in) "
                           f"\u00b7 max mean "
                           f"{_frame_max(mm / 25.4, la, lo):.2f}\" \u00b7 max "
                           f"spread {_frame_max(sd_in, la, lo):.2f}\"")


def _run_ecens_prob(cmd):
    """The share of the members past one threshold, in percent: filled,
    with the 50% and 90% lines over it."""
    qty, k, what = _ECENS_PROB[cmd]
    if not _ecens_ok(f'Probability of {what}'):
        return
    F = _snap_ecmwf(FHR)
    if qty == 'qpf24' and not _ecens_window(F):
        return
    red = _ecens_reduce(qty, F)
    if red is None:
        return
    pr, la, lo = _ecens_crop(red, red.prob(k))
    fig, ax, tray = _open_chart()
    # the WPC probability ramp (its ten colours), last bin 90-100%
    bounds = [b for b in wm._WPC_PROB_BOUNDS if b < 95] + [100]
    cmap, norm = _listed_cmap(wm._WPC_PROB_COLORS, bounds)
    # a light smooth: a count out of fifty is a staircase at 0.25 deg
    p_s = np.clip(gaussian_filter(np.asarray(pr, dtype='float64'), 0.8),
                  0.0, 100.0)
    pf = ax.contourf(lo, la, np.ma.masked_less(p_s, bounds[0]),
                     levels=bounds, cmap=cmap, norm=norm, alpha=0.88,
                     transform=ccrs.PlateCarree(), zorder=1.6)
    lines = [v for v in (50, 90) if (p_s >= v).any()]
    if lines:
        cs = ax.contour(lo, la, p_s, levels=lines, colors='#10141c',
                        linewidths=1.5, linestyles=['--', '-'][:len(lines)],
                        transform=ccrs.PlateCarree(), zorder=2.2)
        _dark_lines(ax, cs, '%d%%')
    _glass_cbar(fig, ax, pf, f'Probability of {what} (% of members)',
                ticks=[5, 10, 20, 30, 40, 50, 60, 70, 80, 90, 100])
    when = (f' (F{F - 24:03d}\u2192F{F:03d})' if qty == 'qpf24' else '')
    _finish_chart(fig, ax, tray, _title(f'Probability of {what}{when}'),
                  f"fcst_{MODEL}_{cmd}_f{F:03d}",
                  src_line=f"{_md()['label']} \u00b7 share of {red.n} "
                           f"members \u00b7 dashed 50%, solid 90% \u00b7 max "
                           f"{_frame_max(pr, la, lo):.0f}% in frame")


def run_probqpf05(): _run_ecens_prob('probqpf05')
def run_probqpf1(): _run_ecens_prob('probqpf1')
def run_probqpf2(): _run_ecens_prob('probqpf2')
def run_probt32(): _run_ecens_prob('probt32')
def run_probt90(): _run_ecens_prob('probt90')
def run_probwind25(): _run_ecens_prob('probwind25')
def run_probwind34(): _run_ecens_prob('probwind34')


def _snow_depth_at(h):
    if _md()['kind'] != 'thredds' or MODEL in ('gefs', 'cfs') \
            or _hrrr_off_thredds_span():
        return None, None
    entry = _thredds_series(_SNOD_CANDS, need_bounds=True)
    return entry, _series_at(entry, h)


def run_snod():
    """The model's own snow depth at F."""
    if _md()['kind'] == 'msc':
        got = _msc_field('SnowDepth', 'Sfc')
        if got is None:
            return
        d = np.nan_to_num(got[0], nan=0.0)
        _draw_inches(d * 1000.0, got[1], got[2], _DEPTH_BOUNDS, _DEPTH_COLORS,
                     'Snow Depth (in)', [1, 2, 4, 6, 12, 24, 48, 96],
                     'Snow Depth', f"fcst_{MODEL}_snod_f{FHR:03d}",
                     f"{_md()['label']} \u00b7 model snow depth \u00b7 max "
                     f"{_frame_max(d, got[1], got[2]) * 39.3701:.1f}\"",
                     smooth=False)
        return
    if _md()['kind'] == 'icon':
        got = _icon_mesh('h_snow', 'H_SNOW')
        if got is None:
            return
        d = np.nan_to_num(got[0], nan=0.0)
        _draw_inches(d * 1000.0, got[1], got[2], _DEPTH_BOUNDS, _DEPTH_COLORS,
                     'Snow Depth (in)', [1, 2, 4, 6, 12, 24, 48, 96],
                     'Snow Depth', f"fcst_{MODEL}_snod_f{FHR:03d}",
                     f"{_md()['label']} · model snow depth · max "
                     f"{_frame_max(d, got[1], got[2]) * 39.3701:.1f}\"",
                     smooth=False)
        return
    if MODEL == 'nbm':
        got = _nam3k_field({'lev_surface': 'on', 'var_SNOD': 'on'},
                           ('sde', 'snod'), what='snow depth')
        if got is None:
            return
        d, la, lo = got
        _draw_inches(np.nan_to_num(d, nan=0.0) * 1000.0, la, lo,
                     _DEPTH_BOUNDS, _DEPTH_COLORS, 'Snow Depth (in)',
                     [1, 2, 4, 6, 12, 24, 48, 96], 'Snow Depth',
                     f"fcst_{MODEL}_snod_f{FHR:03d}",
                     f"NBM · blended snow depth · max "
                     f"{_frame_max(d, la, lo) * 39.3701:.1f}\"", smooth=False)
        return
    if not _winter_feed_ok('Snow depth'):
        return
    entry, d = _snow_depth_at(FHR)
    if d is None:
        logging.error(f"No snow-depth field at F{FHR:03d} on this feed.")
        return
    mx = _frame_max(d, entry['lat2d'], entry['lon2d']) * 39.3701
    _draw_inches(d * 1000.0, entry['lat2d'], entry['lon2d'], _DEPTH_BOUNDS,
                 _DEPTH_COLORS, 'Snow Depth (in)',
                 [1, 2, 4, 6, 12, 24, 48, 96], 'Snow Depth',
                 f"fcst_{MODEL}_snod_f{FHR:03d}",
                 f"{_md()['label']} · model snow depth · max {mx:.1f}\"",
                 smooth=False)


def run_snowchg():
    """Total snowfall as the model's snow depth GAINED since F000 -- COD's
    'Depth Pos. Change'. Settling and melt make it a floor, not a total."""
    if not _winter_feed_ok('Snow depth change'):
        return
    if FHR <= 0:
        logging.info("    F000 skipped — no depth has changed at hour 0.")
        return
    entry, d1 = _snow_depth_at(FHR)
    _e0, d0 = _snow_depth_at(0)
    if d1 is None or d0 is None:
        logging.error(f"No snow-depth field at F000 and F{FHR:03d} on this "
                      f"feed.")
        return
    gain = np.clip(d1 - d0, 0.0, None)
    mx = _frame_max(gain, entry['lat2d'], entry['lon2d']) * 39.3701
    _draw_inches(gain * 1000.0, entry['lat2d'], entry['lon2d'], _SNOW_BOUNDS,
                 _SNOW_COLORS, 'Snow Depth Gained Since F000 (in)',
                 [1, 2, 4, 6, 8, 12, 18, 24, 36, 48],
                 f'Total Snowfall, Depth Change (F000→F{FHR:03d})',
                 f"fcst_{MODEL}_snowchg_f{FHR:03d}",
                 f"{_md()['label']} · snow depth at F{FHR:03d} minus F000, "
                 f"gains only · max {mx:.1f}\"", smooth=False)


def run_clouds():
    """Total cloud cover. GFS ships a TRUE interval average (TCDC Mixed-
    intervals Average — picked by bounds END == F, shortest window); NAM/
    HRRR/nam3k are valid-time instantaneous; ECMWF tcc is 0-1 -> %."""
    md = _md()
    logging.info(f"CONUS cloud-cover forecast ({md['label']}, F{FHR:03d})...")
    tc = la = lo = None
    note = 'total cloud cover'
    try:
        if md['kind'] == 'thredds':
            entry = _thredds_series(_TCDC_CANDS, need_bounds=True) \
                if MODEL == 'gfs' else None
            if entry and entry.get('bounds'):
                # interval-average var: record ending at F, shortest window
                cands = [(e - s, i) for i, (s, e) in enumerate(entry['bounds'])
                         if abs(e - FHR) <= _BND_TOL and e > s]
                if cands:
                    span, i = min(cands)
                    tc = np.asarray(entry['fields'][i], dtype='float64')
                    la, lo = entry['lat2d'], entry['lon2d']
                    note = f'{span:g}-h average total cloud cover'
            if tc is None:
                got = _thredds_at_valid(_TCDC_CANDS)
                if got is None:
                    logging.error(f"{md['label']}'s feed has no TCDC variable.")
                    return
                tc, la, lo = got
        elif md['kind'] == 'nomads_filter':
            # single lev spelling — the plain 'lev_entire_atmosphere' 500s
            # the nest filter (see run_pwat)
            got = _nam3k_field(
                {md.get('tcdc_level', 'lev_entire_atmosphere_'
                        '(considered_as_a_single_layer)'): 'on',
                 'var_TCDC': 'on'},
                ('tcc', 'tcdc'), what='TCDC')
            if got is None:
                return
            tc, la, lo = got
        elif md['kind'] == 'msc':
            got = _msc_field('TotalCloudCover', 'Sfc')
            if got is None:
                return
            tc, la, lo = got
        elif md['kind'] == 'ukmo':
            got = _ukmo_field('cloud_amount_of_total_cloud')
            if got is None:
                return
            tc, la, lo = got
            tc = tc * np.float32(100.0)                    # fraction -> %
        elif md['kind'] == 'icon':
            got = _icon_mesh('clct', 'CLCT')
            if got is None:
                return
            tc, la, lo = got
        else:
            got = _ecmwf_sfc_field('tcc', _snap_ecmwf(FHR))
            if got is None:
                return
            tc, la, lo = got
            tc = np.asarray(tc, dtype='float64') * 100.0   # fraction -> %
    except Exception as e:
        logging.error(f"Cloud-cover fetch failed: {e}{_beyond_run_hint(str(e))}")
        return
    tc = _phys(tc, 0.0, 100.0)
    # Data-side smoothing only (GFS 0.25° reads as hard tiles otherwise);
    # the render stays a pcolormesh — see the seams note below.
    tc, la, lo = _smooth_for_display(tc, la, lo)
    fig, ax, tray = _open_chart()
    # White with graduated opacity — thin cloud lets the dark map bed show
    # through (the satellite-loop look) instead of burying it in slate.
    # pcolormesh, not contourf: 20 graded translucent bands leave visible
    # marching-squares seams; a continuous mesh doesn't.
    cmap = mcolors.LinearSegmentedColormap.from_list(
        'fcst_clouds', [(0.00, (1.0, 1.0, 1.0, 0.08)),
                        (0.35, (0.94, 0.97, 1.0, 0.36)),
                        (0.70, (0.97, 0.99, 1.0, 0.74)),
                        (1.00, (1.0, 1.0, 1.0, 0.97))])
    cmap.set_bad((0, 0, 0, 0))
    norm = mcolors.Normalize(vmin=5, vmax=100)
    ax.pcolormesh(lo, la, np.ma.masked_invalid(np.ma.masked_less(tc, 5.0)),
                  cmap=cmap, norm=norm, transform=ccrs.PlateCarree(),
                  zorder=1.6, shading='auto')
    # The colorbar can't ride the translucent ramp (it would wash out against
    # the bar's own background): composite it over the land color instead.
    xs = cmap(np.linspace(0.0, 1.0, 256))
    bed = np.asarray(mcolors.to_rgba(wm.LAND_COLOR))
    comp = xs * xs[:, 3:4] + bed * (1.0 - xs[:, 3:4])
    comp[:, 3] = 1.0
    sm = plt.cm.ScalarMappable(cmap=mcolors.ListedColormap(comp), norm=norm)
    src = f"{md['label']} · {note} · clear sky (<5%) left unshaded"
    _glass_cbar(fig, ax, sm, 'Average Total Cloud Cover (%)',
                ticks=list(range(10, 101, 10)), extend='neither')
    _finish_chart(fig, ax, tray, _title('Average Total Cloud Cover'),
                  f"fcst_{MODEL}_clouds_f{FHR:03d}", src_line=src)


def _need_cam(product):
    """Gate the convection-allowing-model imagery to hrrr/nam3k, loudly."""
    if MODEL in ('hrrr', 'nam3k') or _md().get('cam'):
        return True
    logging.error(f"{product} is a convection-allowing-model product — run it "
                  f"with --model hrrr or --model nam3k. ({_md()['label']} "
                  f"parameterizes its convection; the field would be "
                  f"misleadingly smooth even where the feed carries it.)")
    return False


def run_refc():
    """Simulated composite reflectivity (HRRR / NAM nest only), NWS dBZ ramp
    on the native mesh — the model-radar look: what the storms themselves
    should look like, not where the QPF smears. MSLP isobars ride on top for
    synoptic anchoring."""
    if not _need_cam('Simulated reflectivity'):
        return
    logging.info(f"CONUS simulated reflectivity ({_md()['label']}, F{FHR:03d})...")

    def _refc_field():
        """This model's REFC, whichever road it is on. Called twice under
        the blend -- once as the base, once as the tier."""
        if MODEL == 'hrrr':
            if _hrrr_off_thredds_span():
                # Past F18 the NOAAPort feed has nothing; the wrfsfc file
                # does, at native 2.5 km. One request per frame carries the
                # fill AND both overlays (see _hrrr_wrfsfc).
                return _hrrr_wrfsfc(('refc', 'mslp', 'u', 'v'))['refc']
            return _thredds_at_valid(_REFC_CANDS, hi_res=True)
        # single lev spelling — the plain 'lev_entire_atmosphere' 500s
        # the nest filter (see run_pwat)
        return _nam3k_field(
            {'lev_entire_atmosphere_(considered_as_a_single_layer)': 'on',
             'var_REFC': 'on'},
            ('refc', 'refd'), what='REFC')

    try:
        got = tiered_2d(_refc_field)
    except Exception as e:
        logging.error(f"REFC fetch failed: {e}{_beyond_run_hint(str(e))}")
        return
    if got is None:
        return
    refc, la, lo = got
    refc = _phys(refc, -35.0, 90.0)
    fig, ax, tray = _open_chart()
    cmap, norm = _listed_cmap(_DBZ_COLORS, _DBZ_BOUNDS)
    pm = ax.pcolormesh(lo, la, np.ma.masked_invalid(
                           np.ma.masked_less(refc, _DBZ_BOUNDS[0])),
                       cmap=cmap, norm=norm, transform=ccrs.PlateCarree(),
                       zorder=1.6, shading='auto')
    _draw_mslp_overlay(ax, _fetch_mslp_hpa(), hl=False)
    arrows = _draw_wind_vectors(ax, _fetch_wind10())
    # THE OVERVIEW HOLDS FOUR RRFS GRIDS. The first is drawn above; the rest
    # go on beside it, each on its own native mesh -- the radar is the tier
    # ALONE, so there is no base to feather them into and nothing between
    # them to fill.
    for _dom in _mosaic_domains():
        try:
            m_refc, m_la, m_lo = _refc_field()
            ax.pcolormesh(m_lo, m_la, np.ma.masked_invalid(np.ma.masked_less(
                              _phys(m_refc, -35.0, 90.0), _DBZ_BOUNDS[0])),
                          cmap=cmap, norm=norm, transform=ccrs.PlateCarree(),
                          zorder=1.6, shading='auto')
            _draw_mslp_overlay(ax, _fetch_mslp_hpa(), hl=False)
            arrows = _draw_wind_vectors(ax, _fetch_wind10()) or arrows
        except Exception as e:                                # noqa: BLE001
            logging.warning(f"{_md()['label']}: not on this frame ({e}).")
    src = (f"{_label()} · simulated composite reflectivity "
           f"(entire column max) · white: MSLP"
           + (" · arrows: 10 m wind (longer = stronger)" if arrows else ""))
    _glass_cbar(fig, ax, pm, 'Simulated Composite Reflectivity (dBZ)',
                ticks=_DBZ_BOUNDS[::2], extend='max')
    _finish_chart(fig, ax, tray, _title('Simulated Composite Reflectivity'),
                  f"fcst_{MODEL}_refc_f{FHR:03d}", src_line=src)



# ---------------- HRRR at 15 minutes (the wrfsubh files) -------------------
# FOUR PANELS TO THE HOUR. Everything in this suite steps by the hour: the
# --fhr ladder, the fan rota's pieces, the page's time rail. The HRRR also
# posts a file per hour holding that hour's four 15-minute states, and a
# squall line crosses a county between two hourly frames. Rather than teach
# the whole ladder about minutes, the hour's frame carries its four states
# side by side, :15 :30 :45 :00, so stepping the loop an hour still shows
# every quarter hour -- a line's motion reads left to right, top to bottom.
_HRRR_PUB = ('https://nomads.ncep.noaa.gov/pub/data/nccf/com/hrrr/prod/'
             'hrrr.{ymd}/conus/hrrr.t{hh:02d}z.wrfsubhf{fhr:02d}.grib2')
_SUBH = {
    # sub -> (idx record, physical range, what, bar label)
    'refc15': (':REFC:entire atmosphere:', (-35.0, 90.0),
               'Simulated Composite Reflectivity',
               'Simulated Composite Reflectivity (dBZ)'),
    'gust15': (':GUST:surface:', (0.0, 150.0), 'Surface Wind Gust',
               'Wind Gust (kt)'),
}


# ...AND, SINCE THE SAME DAY, THE REAL THING: a fan whose frames are MINUTES.
# Evan, asked which he wanted: "add real 15-minute steps to the Charts page's
# time rail". The number a frame is known by stays an INTEGER all the way
# through -- the rota sorts it, keys its index with it, and hands it back
# after --fhr, and none of that cares what it counts -- and the run declares
# its unit: --fhr-unit min. Only the few places that MEAN hours ask
# (FHR_UNIT): the valid time, the file a frame is read from, the ladder it is
# snapped to. The four-panel frame above is still what an hourly --fhr draws.
FHR_UNIT = 'h'            # 'h' | 'min': what the integers after --fhr count
SUB_MIN = None            # the minute being drawn, on a 'min' run
SUBH_STEP_MIN = 15
SUBH_LAST_MIN = 18 * 60


def subh_minutes(asked):
    """Asked-for minutes -> the ones the sub-hourly files hold: the quarter
    hours from +15 to +18 h. (Minute 0 is the analysis; it is in no wrfsubh
    record and the hourly chart draws it.)"""
    got = {int(round(m / float(SUBH_STEP_MIN))) * SUBH_STEP_MIN for m in asked}
    return sorted(m for m in got if SUBH_STEP_MIN <= m <= SUBH_LAST_MIN)


def subh_file_hour(minute):
    """The wrfsubh file a minute lives in: f03 holds +2:15 to +3:00."""
    return (int(minute) + 59) // 60


def subh_records(idx_text, record):
    """[(minute, offset, end or None)] for one variable's instantaneous
    states in a wrfsubh index, in time order."""
    lines = [ln.split(':') for ln in idx_text.splitlines() if ln.strip()]
    out = []
    for n, parts in enumerate(lines):
        ln = ':'.join(parts)
        m = re.search(r':(\d+) min fcst:', ln)
        if record not in ln or not m:
            continue
        end = int(lines[n + 1][1]) - 1 if n + 1 < len(lines) else None
        out.append((int(m.group(1)), int(parts[1]), end))
    return sorted(out)


def _run_subh(sub):
    record, (lo_ok, hi_ok), what, cb_label = _SUBH[sub]
    if MODEL != 'hrrr':
        logging.error("The 15-minute charts come from the HRRR's sub-hourly "
                      "files \u2014 switch the model to HRRR.")
        return
    if not 1 <= FHR <= 18 or RUN_DT is None:
        logging.error("The HRRR's 15-minute output runs from hour 1 to hour "
                      "18: each hour's frame holds the four quarter hours "
                      "that END at it.")
        return
    if SUB_MIN is not None:
        return _run_subh_minute(sub)
    import requests
    import tempfile
    url = _HRRR_PUB.format(ymd=RUN_DT.strftime('%Y%m%d'), hh=RUN_DT.hour,
                           fhr=FHR)
    hdr = {'User-Agent': 'FrostByte/1.0'}
    try:
        r = requests.get(url + '.idx', headers=hdr, timeout=40)
        r.raise_for_status()
        recs = subh_records(r.text, record)[-4:]
        if len(recs) < 4:
            logging.error(f"HRRR sub-hourly F{FHR:02d} carries {len(recs)} "
                          f"states of {record.strip(':')}; four were expected.")
            return
        panels = []
        for minute, a, b in recs:
            rng = f"bytes={a}-{b}" if b is not None else f"bytes={a}-"
            g = requests.get(url, headers={**hdr, 'Range': rng}, timeout=120)
            g.raise_for_status()
            with tempfile.NamedTemporaryFile(suffix='.grib2',
                                             delete=False) as tf:
                tf.write(g.content)
            try:
                msgs = _read_grib_messages(tf.name)
            finally:
                os.unlink(tf.name)
            if not msgs:
                raise ValueError(f"+{minute} min did not decode")
            vals, la, lo = _grib_subset(*next(iter(msgs.values())),
                                        list(wm.EXTENT))
            vals = _phys(vals, lo_ok, hi_ok)
            if sub == 'gust15':
                vals = vals * 1.94384
            panels.append((minute, vals, la, lo))
    except Exception as e:
        logging.error(f"HRRR sub-hourly fetch failed: {e}")
        return

    fig = plt.figure(figsize=wm.SFC_FIG_IN, facecolor=wm.FIG_BG_COLOR)
    x0, y0, w, h = 0.08, 0.16, 0.86, 0.75
    frame = fig.add_axes([x0, y0, w, h])
    frame.set_axis_off()
    tray = wm.add_map_glass_tray(fig, frame)
    if sub == 'refc15':
        cmap, norm = _listed_cmap(_DBZ_COLORS, _DBZ_BOUNDS)
        floor, ticks = _DBZ_BOUNDS[0], _DBZ_BOUNDS[::2]
    else:
        bounds = [15, 20, 25, 30, 35, 40, 45, 50, 58, 65, 75, 90]
        cmap, norm = _listed_cmap(
            ['#9fd3e6', '#5fb4d8', '#4aa86a', '#9acb4f', '#e6d94a', '#f2b33d',
             '#ee8a35', '#e2552c', '#c22a2a', '#a01c9c', '#5f1a96'], bounds)
        floor, ticks = bounds[0], bounds
    gap, pm = 0.012, None
    pw, ph = (w - gap) / 2.0, (h - gap) / 2.0
    for k, (minute, vals, la, lo) in enumerate(panels):
        col, row = k % 2, k // 2
        ax = fig.add_axes([x0 + col * (pw + gap), y0 + (1 - row) * (ph + gap),
                           pw, ph], projection=ccrs.PlateCarree())
        ax.set_extent(wm.EXTENT, crs=ccrs.PlateCarree())
        wm.draw_geo_cyan(ax)
        pm = ax.pcolormesh(lo, la, np.ma.masked_invalid(
                               np.ma.masked_less(vals, floor)),
                           cmap=cmap, norm=norm, transform=ccrs.PlateCarree(),
                           zorder=1.6, shading='auto')
        when = RUN_DT + timedelta(minutes=minute)
        ax.text(0.012, 0.965, f"{when:%H:%MZ}  (+{minute} min)",
                transform=ax.transAxes, fontsize=13, fontweight='bold',
                color='white', va='top', ha='left', zorder=10,
                path_effects=[pe.Stroke(linewidth=2.6, foreground='black'),
                              pe.Normal()])
    # the source note rides the bottom-left PANEL: the frame axes lie under
    # the four maps, and anything written on them is covered
    note_ax = fig.axes[-2]
    note_ax.text(0.012, 0.02,
                 f"HRRR sub-hourly (wrfsubh) \u00b7 run {RUN_DT:%d %b %HZ} "
                 f"\u00b7 the four quarter hours ending F{FHR:02d}",
                 transform=note_ax.transAxes, fontsize=8.5, color='white',
                 fontweight='bold', va='bottom', ha='left', zorder=12,
                 path_effects=[pe.Stroke(linewidth=2.4, foreground='black'),
                               pe.Normal()],
                 bbox=dict(facecolor=wm.LAND_COLOR, edgecolor='black',
                           boxstyle='round,pad=0.35', alpha=0.85))
    _glass_cbar(fig, frame, pm, cb_label, ticks=ticks, extend='max')
    valid = VALID_DT or datetime.now(timezone.utc)
    _banner_run_stamp()
    wm.draw_glass_map_header(fig, _title(f'{what}, Every 15 Minutes'),
                             valid.strftime('%d %B %Y %H:%MZ'),
                             x0=x0, width=w, tray=tray,
                             badge_text="FROSTBYTE", ax=frame)
    if draw_dynamic_background:
        draw_dynamic_background(fig, panels=None)
    buf = io.BytesIO()
    plt.savefig(buf, format='png', dpi=wm.FIG_DPI,
                facecolor=fig.get_facecolor())
    plt.close(fig)
    buf.seek(0)
    os.makedirs(wm.OUTPUT_DIR, exist_ok=True)
    out_path = os.path.join(wm.OUTPUT_DIR, wm.sector_filename(
        f"fcst_hrrr_{sub}_f{FHR:03d}_{valid.strftime('%Y%m%d_%H%MZ')}.png"))
    wm.save_map_buf(buf, out_path)
    return out_path


def _subh_style(sub):
    if sub == 'refc15':
        cmap, norm = _listed_cmap(_DBZ_COLORS, _DBZ_BOUNDS)
        return cmap, norm, _DBZ_BOUNDS[0], _DBZ_BOUNDS[::2]
    bounds = [15, 20, 25, 30, 35, 40, 45, 50, 58, 65, 75, 90]
    cmap, norm = _listed_cmap(
        ['#9fd3e6', '#5fb4d8', '#4aa86a', '#9acb4f', '#e6d94a', '#f2b33d',
         '#ee8a35', '#e2552c', '#c22a2a', '#a01c9c', '#5f1a96'], bounds)
    return cmap, norm, bounds[0], bounds


def _run_subh_minute(sub):
    """ONE quarter hour as one full-size frame (a --fhr-unit min run)."""
    record, (lo_ok, hi_ok), what, cb_label = _SUBH[sub]
    import requests
    import tempfile
    url = _HRRR_PUB.format(ymd=RUN_DT.strftime('%Y%m%d'), hh=RUN_DT.hour,
                           fhr=FHR)
    hdr = {'User-Agent': 'FrostByte/1.0'}
    try:
        r = requests.get(url + '.idx', headers=hdr, timeout=40)
        r.raise_for_status()
        rec = next((t for t in subh_records(r.text, record)
                    if t[0] == SUB_MIN), None)
        if rec is None:
            logging.error(f"HRRR sub-hourly F{FHR:02d} holds no "
                          f"{record.strip(':')} at +{SUB_MIN} min.")
            return
        _m, a, b = rec
        g = requests.get(url, headers={**hdr, 'Range': (
            f"bytes={a}-{b}" if b is not None else f"bytes={a}-")},
            timeout=120)
        g.raise_for_status()
        with tempfile.NamedTemporaryFile(suffix='.grib2', delete=False) as tf:
            tf.write(g.content)
        try:
            msgs = _read_grib_messages(tf.name)
        finally:
            os.unlink(tf.name)
        vals, la, lo = _grib_subset(*next(iter(msgs.values())),
                                    list(wm.EXTENT))
    except Exception as e:
        logging.error(f"HRRR sub-hourly fetch failed: {e}")
        return
    vals = _phys(vals, lo_ok, hi_ok)
    if sub == 'gust15':
        vals = vals * 1.94384
    cmap, norm, floor, ticks = _subh_style(sub)
    fig, ax, tray = _open_chart()
    pm = ax.pcolormesh(lo, la, np.ma.masked_invalid(
                           np.ma.masked_less(vals, floor)),
                       cmap=cmap, norm=norm, transform=ccrs.PlateCarree(),
                       zorder=1.6, shading='auto')
    _glass_cbar(fig, ax, pm, cb_label, ticks=ticks, extend='max')
    _finish_chart(fig, ax, tray,
                  _title(f"{what}, +{SUB_MIN // 60}:{SUB_MIN % 60:02d}"),
                  f"fcst_hrrr_{sub}_m{SUB_MIN:04d}",
                  src_line=f"HRRR sub-hourly (wrfsubh) \u00b7 run "
                           f"{RUN_DT:%d %b %HZ} \u00b7 +{SUB_MIN} min, the "
                           f"model's state at that quarter hour")


def run_refc15(): _run_subh('refc15')
def run_gust15(): _run_subh('gust15')


def run_simsat():
    """Simulated IR satellite (HRRR / NAM nest only): the model's synthetic
    ~11 um brightness temperature through the FrostByte IR enhancement, so
    forecast frames splice visually into the real GOES loops. HRRR's SBT
    channels exist only in the full NOMADS wrfsfc files (SBT124 = GOES-East
    10.7 um); the nest ships a single BRTMP top-of-atmosphere field."""
    if not _need_cam('Simulated satellite'):
        return
    logging.info(f"CONUS simulated IR satellite ({_md()['label']}, F{FHR:03d})...")
    try:
        if MODEL == 'hrrr':
            got = _nam3k_field({'lev_top_of_atmosphere': 'on',
                                'var_SBT124': 'on'},
                               ('sbt124', 'sbta124'), what='SBT124')
            chan = 'SBT124 (GOES-East 10.7 µm synthetic Tb, NOMADS wrfsfc)'
        else:
            got = _nam3k_field({'lev_top_of_atmosphere': 'on',
                                'var_BRTMP': 'on'},
                               ('btmp', 'brtmp'), what='BRTMP')
            chan = 'BRTMP (11 µm synthetic Tb, top of atmosphere)'
    except Exception as e:
        logging.error(f"Simulated-satellite fetch failed: {e}")
        return
    if got is None:
        return
    tb_c = _phys(np.asarray(got[0], dtype='float64') - 273.15, -120.0, 60.0)
    la, lo = got[1], got[2]
    fig, ax, tray = _open_chart()
    cmap, norm, ticks = _ir_cmap()
    pm = ax.pcolormesh(lo, la, np.ma.masked_invalid(tb_c), cmap=cmap,
                       norm=norm, transform=ccrs.PlateCarree(), zorder=1.6,
                       shading='auto')
    # Imagery swallows the base map; relay coast/state lines in FrostByte
    # cyan over a dark halo (the sat.py treatment) so geography stays legible.
    _relay_sat_geo(ax)
    src = f"{_label()} · {chan}"
    _glass_cbar(fig, ax, pm, 'Simulated Brightness Temperature (°C)',
                ticks=ticks, extend='neither')
    _finish_chart(fig, ax, tray, _title('Simulated IR Satellite'),
                  f"fcst_{MODEL}_simsat_f{FHR:03d}", src_line=src)


def run_simwv():
    """Simulated mid-level water vapor (HRRR only): the model's synthetic
    GOES water-vapor-band brightness temperature (SBT123, ~6.5 µm — the
    mid/upper-tropospheric moisture channel) through the FrostByte WV
    enhancement, so it splices into the real GOES WV loops. HRRR-only by
    data availability: the NAM nest publishes a single 11 µm window Tb
    (BRTMP) and no WV-band channel, and no other backend has one at all."""
    if MODEL != 'hrrr':
        logging.error("Simulated water vapor is only available from the "
                      "HRRR — switch the model to HRRR. It is the only one "
                      "here that publishes a water-vapor-channel image; the "
                      "NAM nest publishes an infrared one only (try "
                      "simulated IR satellite instead).")
        return
    logging.info(f"CONUS simulated WV satellite ({_md()['label']}, F{FHR:03d})...")
    try:
        got = _nam3k_field({'lev_top_of_atmosphere': 'on', 'var_SBT123': 'on'},
                           ('sbt123', 'sbta123'), what='SBT123')
    except Exception as e:
        logging.error(f"Simulated-WV fetch failed: {e}")
        return
    if got is None:
        return
    tb_c = _phys(np.asarray(got[0], dtype='float64') - 273.15, -120.0, 40.0)
    la, lo = got[1], got[2]
    fig, ax, tray = _open_chart()
    cmap, norm, ticks, labels = _wv_cmap()
    pm = ax.pcolormesh(lo, la, np.ma.masked_invalid(tb_c), cmap=cmap,
                       norm=norm, transform=ccrs.PlateCarree(), zorder=1.6,
                       shading='auto')
    _relay_sat_geo(ax)
    src = (f"{_label()} · SBT123 (GOES-East ~6.5 µm synthetic WV Tb, "
           f"NOMADS wrfsfc)")
    _glass_cbar(fig, ax, pm, 'Simulated WV Brightness Temperature (°C)',
                ticks=ticks, ticklabels=labels, extend='neither')
    _finish_chart(fig, ax, tray, _title('Simulated Mid-Level Water Vapor'),
                  f"fcst_{MODEL}_simwv_f{FHR:03d}", src_line=src)


# ---------------- dust / haboob potential ---------------------------------
def _dust_fields(want_refc):
    """Collect gust / 10 m wind / MSLP / 2 m RH / topsoil moisture (and REFC
    for haboob) for the active model at VALID_DT, regridded to wm's 0.1°
    display mesh — wm.render_dust_chart's contract, shared with the CONUS
    analysis version. Per-feed reality (probed):
      gfs   everything incl. 0-10 cm soil moisture
      nam   NO gust -> sustained 10 m wind, thresholds scaled (flagged on map)
      hrrr  gust + REFC, NO 2 m RH -> derived from 2 m T/Td, no soil
      nam3k GUST/RH/SOILW/REFC/PRMSL, one grib-filter fetch
      ecmwf 10fg gust, RH from 2t/2d; no soil, no reflectivity (the IFS
            only: the AIFS posts no 10fg, checked 2026-09-20)
    Missing soil -> the renderer's land-mask gate takes over.

    THREE KINDS AND NO MORE. There is no branch here for the ICON or the
    Datamart models, and no fallback for a nomads_filter model that posts no
    gust -- _dust_gap() is where that is said, and nothing reaches this
    function without a road."""
    md = _md()
    kind = md['kind']
    parts = {}      # name -> (field, lat2d, lon2d)
    sustained = False
    try:
        if kind == 'thredds':
            g = _thredds_at_valid(['Wind_speed_gust_surface'])
            w = _fetch_wind10()
            if g is not None:
                parts['gust'] = (_phys(g[0] * 1.94384, 0.0, 200.0), g[1], g[2])
            elif w is not None:
                sustained = True
                parts['gust'] = (_phys(np.hypot(w[0], w[1]) * 1.94384,
                                       0.0, 200.0), w[2], w[3])
                logging.info(f"    {md['label']} feed has no surface gust; "
                             f"using sustained 10 m wind (thresholds scaled).")
            if w is not None:
                parts['u'] = (w[0] * 1.94384, w[2], w[3])
                parts['v'] = (w[1] * 1.94384, w[2], w[3])
            rh = _thredds_at_valid(['Relative_humidity_height_above_ground'],
                                   vlevel=2.0)
            if rh is None:
                t2 = _thredds_at_valid(['Temperature_height_above_ground'],
                                       vlevel=2.0)
                d2 = _thredds_at_valid(['Dewpoint_temperature_height_above_ground'],
                                       vlevel=2.0)
                if t2 is not None and d2 is not None:
                    parts['rh2m'] = (_rh_from_dewpoint(t2[0], d2[0]), t2[1], t2[2])
                    logging.info("    2 m RH derived from T + dewpoint "
                                 "(no RH_height_above_ground on this feed).")
            else:
                parts['rh2m'] = (_phys(rh[0], 0.0, 105.0), rh[1], rh[2])
            try:
                so = _thredds_at_valid(
                    ['Volumetric_Soil_Moisture_Content_depth_below_surface_layer',
                     'Liquid_Volumetric_Soil_Moisture_non_Frozen_depth_below_surface_layer'],
                    vlevel=0.05)
            except Exception:
                so = None
            if so is not None:
                soil = np.where((so[0] >= 0.0) & (so[0] <= 1.0), so[0], np.nan)
                parts['soil'] = (soil, so[1], so[2])
            if want_refc:
                rf = _thredds_at_valid(
                    ['Composite_reflectivity_entire_atmosphere',
                     'Composite_reflectivity_entire_atmosphere_single_layer'])
                if rf is not None:
                    parts['refc'] = (rf[0], rf[1], rf[2])
            mp = _fetch_mslp_hpa()
            if mp is not None:
                parts['mslp'] = mp
        elif kind == 'nomads_filter':
            params = {'lev_surface': 'on', 'lev_2_m_above_ground': 'on',
                      'lev_10_m_above_ground': 'on', 'lev_mean_sea_level': 'on',
                      'lev_0-0.1_m_below_ground': 'on',
                      'var_GUST': 'on', 'var_RH': 'on', 'var_UGRD': 'on',
                      'var_VGRD': 'on', 'var_PRMSL': 'on', 'var_SOILW': 'on'}
            if want_refc:
                params['lev_entire_atmosphere_(considered_as_a_single_layer)'] = 'on'
                params['var_REFC'] = 'on'
            path = _nomads_grib(params, FHR, box=_fetch_box())
            try:
                msgs = _read_grib_messages(path)

                def pick(*names):
                    m = next((msgs[n] for n in names if n in msgs), None)
                    if m is None:
                        return None
                    v, la, lo = _grib_subset(*m, list(wm.EXTENT))
                    return v, la, lo

                got = pick('gust', 'i10fg', 'fg10')
                if got:
                    parts['gust'] = (_phys(got[0] * 1.94384, 0.0, 200.0),
                                     got[1], got[2])
                got = pick('10u', 'u10', 'u')
                if got:
                    parts['u'] = (got[0] * 1.94384, got[1], got[2])
                got = pick('10v', 'v10', 'v')
                if got:
                    parts['v'] = (got[0] * 1.94384, got[1], got[2])
                got = pick('2r', 'r2', 'r')
                if got:
                    parts['rh2m'] = (_phys(got[0], 0.0, 105.0), got[1], got[2])
                got = pick('prmsl', 'msl', 'mslet')
                if got:
                    parts['mslp'] = (_phys(got[0] / 100.0, 870.0, 1090.0),
                                     got[1], got[2])
                got = pick('soilw', 'swvl1', 'sm')
                if got:
                    soil = np.where((got[0] >= 0.0) & (got[0] <= 1.0),
                                    got[0], np.nan)
                    parts['soil'] = (soil, got[1], got[2])
                if want_refc:
                    got = pick('refc')
                    if got:
                        parts['refc'] = (got[0], got[1], got[2])
            finally:
                try:
                    os.unlink(path)
                except OSError:
                    pass
        elif kind == 'ecmwf':
            # NAMED, not an else. Every kind without a branch of its own --
            # the ICON and the Datamart models -- used to land here and
            # download IFS fields for a run that is not the IFS, then draw
            # them under the other model's name. _dust_gap() turns those
            # away above; this branch now answers only for what it is.
            fhr = _snap_ecmwf(FHR)
            sels = [dict(param=p, levtype='sfc')
                    for p in ('10fg', 'msl', '2t', '2d', '10u', '10v')]
            path = _ecmwf_fetch_grib(RUN_DT, fhr, sels)
            try:
                msgs = _read_grib_messages(path)

                def pick(*names):
                    m = next((msgs[n] for n in names if n in msgs), None)
                    if m is None:
                        return None
                    v, la, lo = _grib_subset(*m, list(wm.EXTENT))
                    return v, la, lo

                got = pick('10fg', 'fg10', 'gust')
                if got:
                    parts['gust'] = (_phys(got[0] * 1.94384, 0.0, 200.0),
                                     got[1], got[2])
                t2 = pick('2t', 't2m')
                d2 = pick('2d', 'd2m')
                if t2 and d2:
                    parts['rh2m'] = (_rh_from_dewpoint(t2[0], d2[0]), t2[1], t2[2])
                got = pick('10u', 'u10')
                if got:
                    parts['u'] = (got[0] * 1.94384, got[1], got[2])
                got = pick('10v', 'v10')
                if got:
                    parts['v'] = (got[0] * 1.94384, got[1], got[2])
                got = pick('msl', 'prmsl')
                if got:
                    parts['mslp'] = (_phys(got[0] / 100.0, 870.0, 1090.0),
                                     got[1], got[2])
            finally:
                try:
                    os.unlink(path)
                except OSError:
                    pass
    except Exception as e:
        logging.error(f"Dust-field fetch failed: {e}{_beyond_run_hint(str(e))}")
        return None
    if 'gust' not in parts:
        logging.error(f"{md['label']}: no gust (or 10 m wind) field; "
                      f"dust/haboob map unavailable.")
        return None

    # Regrid everything onto wm's 0.1° display mesh (fields can sit on
    # DIFFERENT meshes here — e.g. HRRR REFC at model stride vs MSLP).
    extent = list(wm.EXTENT)
    grid_lon = np.arange(max(-180.0, extent[0] - 0.5),
                         min(180.0, extent[1] + 0.5), 0.1)
    grid_lat = np.arange(extent[2] - 0.5, extent[3] + 0.5, 0.1)
    grid_x, grid_y = np.meshgrid(grid_lon, grid_lat)

    def rg(name, sigma=1.0):
        got = parts.get(name)
        if got is None:
            return None
        vals, la, lo = got
        pts = np.column_stack((np.asarray(lo).ravel(), np.asarray(la).ravel()))
        v = np.asarray(vals, dtype='float64').ravel()
        good = np.isfinite(pts).all(axis=1) & np.isfinite(v)
        if not good.any():
            return None
        res = griddata(pts[good], v[good], (grid_x, grid_y), method='linear')
        if sigma:
            res = gaussian_filter(np.ma.filled(np.ma.masked_invalid(res), np.nan),
                                  sigma=sigma)
        return res

    return dict(grid_x=grid_x, grid_y=grid_y,
                gust=rg('gust', 1.0), u=rg('u', 1.0), v=rg('v', 1.0),
                mslp=rg('mslp', 2.0), rh2m=rg('rh2m', 1.0),
                soil=rg('soil', 0), refc=rg('refc', 0),
                gust_is_sustained=sustained)


def run_dust():
    """Dust / blowing-dust potential at F{FHR} — the CONUS port of the
    Mideast shamal chart on every forecast backend (see _dust_fields for
    what each feed can gate on, and _dust_gap for which feeds cannot)."""
    gap = _dust_gap()
    if gap:
        logging.error(gap)
        return
    logging.info(f"CONUS dust potential forecast ({_md()['label']}, F{FHR:03d})...")
    f = _dust_fields(want_refc=False)
    if f is None:
        return
    soil_note = 'soil gate' if f.get('soil') is not None else 'no soil field (land-mask gate)'
    wm.render_dust_chart(f, 'dust', _title('Dust / Blowing-Dust Potential'),
                         f"fcst_{MODEL}_dust_f{FHR:03d}",
                         VALID_DT or datetime.now(timezone.utc),
                         src_note=f"{_label()} · gust + 2 m RH · {soil_note}")


def run_haboob():
    """Haboob (thunderstorm-outflow dust) potential at F{FHR}: the dust gate
    confined to ~80 km of >=35 dBZ simulated cells. Needs a reflectivity
    field, so gfs/nam/hrrr/nam3k; ECMWF open data has none -> clean error.

    Everything the plain dust chart cannot do, it cannot do either: one
    gate, _dust_gap, and the reflectivity is the extra it asks for."""
    gap = _dust_gap(haboob=True)
    if gap:
        logging.error(gap)
        return
    if _md()['kind'] == 'ecmwf':
        # The one haboob gap that is not about the gust, so it is not in
        # _dust_gap: the IFS draws the plain dust chart and has nothing to
        # find the storms with. The model list is _HABOOB_ALTS' so the two
        # sentences cannot come to disagree about who can draw this.
        logging.error(f"ECMWF open data carries no reflectivity (or "
                      f"convective precip) for the storm-proximity gate — "
                      f"the haboob chart runs on {_HABOOB_ALTS}; the plain "
                      f"dust chart works on the ECMWF.")
        return
    logging.info(f"CONUS haboob potential forecast ({_md()['label']}, F{FHR:03d})...")
    f = _dust_fields(want_refc=True)
    if f is None:
        return
    soil_note = 'soil gate' if f.get('soil') is not None else 'no soil field (land-mask gate)'
    wm.render_dust_chart(f, 'haboob', _title('Haboob (Outflow Dust) Potential'),
                         f"fcst_{MODEL}_haboob_f{FHR:03d}",
                         VALID_DT or datetime.now(timezone.utc),
                         src_note=f"{_label()} · gust + REFC proximity "
                                  f"+ 2 m RH · {soil_note}")


# ---------------- HRRR-Smoke forecast -------------------------------------
def _fcst_smoke(kind):
    """HRRR-Smoke at F{FHR} (MASSDEN 8 m or COLMD column) + 10 m transport
    winds off the NOMADS wrfsfc grib filter, rendered through the shared
    wm.render_smoke_chart. HRRR-only: no other backend runs a smoke tracer
    (the UCAR THREDDS HRRR feed doesn't carry these fields either)."""
    if MODEL != 'hrrr':
        logging.error("Smoke charts are only available from the HRRR — "
                      "switch the model to HRRR. It is the only model here "
                      "that forecasts wildfire smoke.")
        return
    logging.info(f"CONUS HRRR-Smoke forecast ({'8 m' if kind == 'sfc' else 'column'}, "
                 f"F{FHR:03d})...")
    path = None
    try:
        params = {'var_UGRD': 'on', 'var_VGRD': 'on',
                  'lev_10_m_above_ground': 'on'}
        if kind == 'sfc':
            params.update({'var_MASSDEN': 'on', 'lev_8_m_above_ground': 'on'})
        else:
            params.update({
                'var_COLMD': 'on',
                'lev_entire_atmosphere_(considered_as_a_single_layer)': 'on',
                'lev_entire_atmosphere_\\(considered_as_a_single_layer\\)': 'on'})
        path = _nomads_grib(params, FHR, box=_fetch_box())
        msgs = _read_grib_messages(path)
        wind_names = {'10u', 'u10', 'u', '10v', 'v10', 'v'}
        mu = next((msgs[n] for n in ('10u', 'u10', 'u') if n in msgs), None)
        mv = next((msgs[n] for n in ('10v', 'v10', 'v') if n in msgs), None)
        sm = next((msgs[n] for n in ('mdens', 'massden', 'colmd', 'tcolmd')
                   if n in msgs), None)
        if sm is None:   # NCEP-local param often decodes as 'unknown'
            sm = next((v for k, v in msgs.items() if k not in wind_names), None)
        if sm is None:
            logging.error("HRRR reply carried no smoke message.")
            return
        smoke, la, lo = _grib_subset(*sm, list(wm.EXTENT))
        scale = 1e9 if kind == 'sfc' else 1e6    # kg/m3 -> ug/m3 | kg/m2 -> mg/m2
        smoke = np.where(np.isfinite(smoke) & (smoke >= 0.0), smoke * scale, np.nan)
        u_kt = v_kt = None
        if mu is not None and mv is not None:
            u_kt = _grib_subset(*mu, list(wm.EXTENT))[0] * 1.94384
            v_kt = _grib_subset(*mv, list(wm.EXTENT))[0] * 1.94384
    except Exception as e:
        logging.error(f"HRRR-Smoke fetch failed: {e}")
        return
    finally:
        if path:
            try:
                os.unlink(path)
            except OSError:
                pass
    prod = ('Near-Surface Smoke (8 m)' if kind == 'sfc'
            else 'Vertically Integrated Smoke')
    tag = 'smoke' if kind == 'sfc' else 'smokecol'
    wm.render_smoke_chart(
        dict(smoke=smoke, u_kt=u_kt, v_kt=v_kt, lat2d=la, lon2d=lo),
        kind, _title(f'HRRR-Smoke {prod}'),
        f"fcst_{MODEL}_{tag}_f{FHR:03d}",
        VALID_DT or datetime.now(timezone.utc),
        src_note=f"HRRR-Smoke · {'MASSDEN 8 m' if kind == 'sfc' else 'COLMD column'} "
                 f"(NOMADS wrfsfc) · F{FHR:03d}")



# ---------------- Air quality (NOAA's AQM) --------------------------------
# NOT ONE OF THE MODELS IN THE ROW. The air-quality model is its own run (06Z
# and 12Z, 72 hours, PM2.5 and ozone and nothing else), so it is not a model a
# suite of fifty charts can be switched to. These two charts are keyed on the
# frame's VALID TIME instead: whatever model the row is on, the hour on screen
# is the hour drawn, from the newest AQM run that reaches it -- and past its
# 72 hours the chart declines in words.
def _fcst_aq(kind):
    import fb_aqm
    valid = VALID_DT or datetime.now(timezone.utc)
    if valid.minute or valid.second:
        valid = valid.replace(minute=0, second=0, microsecond=0)
    f = fb_aqm.hourly(kind, valid=valid)
    if f is None:
        return
    what = fb_aqm.KINDS[kind][3]
    src = (f"{fb_aqm.CREDIT} · AQM run {f['run']:%d %b %HZ} F{f['fhr']:02d} "
           f"· the hour ending {f['valid']:%HZ} · an hour in the daily "
           f"index's colors, not an AQI")
    wm.render_aq_chart(f, f"NOAA Air Quality Model Forecast \u2014 CONUS: "
                          f"{what}", src,
                       f"fcst_aqm_{kind}_f{FHR:03d}", f['valid'], f['valid'])


def run_pm25(): _fcst_aq('pm25')
def run_ozone(): _fcst_aq('ozone')


# NASA GEOS's dust tracer, the same way: the frame's valid time, from the
# newest GEOS run that reaches it (fb_geos; 240 hours on the 00Z run).
def _fcst_geos(sub, what):
    wm.geos_dust_chart(sub, f"NASA GEOS Forecast \u2014 CONUS: {what}",
                       f"fcst_geos_{sub}_f{FHR:03d}",
                       valid=VALID_DT or datetime.now(timezone.utc))


def run_geosdust(): _fcst_geos('geosdust', 'Surface Dust Concentration')
def run_geosaod(): _fcst_geos('geosaod', 'Dust Optical Depth')


# --- Ceiling off the NOMADS grib filter (HRRR wrfsfc / NAM 3 km nest) -----
# THE TWO-REQUEST TRICK. A ceiling has to be reduced from the file's MSL
# geopotential height to height above ground, so the fetch needs BOTH
# HGT:cloud ceiling and HGT:surface. Asked for together they come back as two
# records that both decode to shortName 'gh', and nothing in the message
# distinguishes them -- which is why this product originally stopped at the
# THREDDS feed's F18 wall. Asked for SEPARATELY, one level per request, each
# reply carries exactly one record and there is nothing to disambiguate.
#
# The cost is one extra round trip per frame, and it is paid once per run:
# terrain does not move, so the surface request is cached per (model, box) and
# an animation's remaining frames reuse it.
_TERRAIN_CACHE = {}      # (model tag, box tuple) -> (field, lat2d, lon2d)


def _nomads_terrain(box):
    """HGT:surface for the active model and box -> (field, lat2d, lon2d) or
    None. Cached: the ground is the same at every forecast hour, so a 48-frame
    animation fetches it once rather than 48 times."""
    key = (_model_tag(), tuple(sorted(box.items())))
    if key not in _TERRAIN_CACHE:
        got = _nam3k_field({'lev_surface': 'on', 'var_HGT': 'on'},
                           ('gh', 'orog', 'hgt'), what='surface height')
        _TERRAIN_CACHE[key] = got
    return _TERRAIN_CACHE[key]


def _nomads_ceiling_agl():
    """Cloud ceiling in HUNDREDS OF FEET AGL at F{FHR} off the grib filter,
    for the models whose ceiling is not on the THREDDS relay (HRRR past F18,
    and the NAM 3 km nest at any hour) -> (ceil_hft, lat2d, lon2d) or None.

    Two requests, one level each — see the note above. Both are cropped
    server-side to the active box, so a --sector frame pays for what it draws.

    (_nam3k_field is named for the model it was written for, but it reads the
    file and filter templates off the ACTIVE model like every other NOMADS
    helper here, so it serves the HRRR wrfsfc path unchanged.)
    """
    got = _nam3k_field({'lev_cloud_ceiling': 'on', 'var_HGT': 'on'},
                       ('gh', 'ceil', 'hgt'), what='cloud ceiling')
    if got is None:
        return None
    ter = _nomads_terrain(_fetch_box())
    if ter is None:
        logging.error("The run carries a ceiling field but no surface height "
                      "to reduce it against, so an AGL ceiling can't be built "
                      "— the chart is skipped rather than drawn as MSL.")
        return None
    ceil_msl_m, la, lo = got
    terrain_m = np.asarray(ter[0], dtype='float64')
    ceil_msl_m = np.asarray(ceil_msl_m, dtype='float64')
    if terrain_m.shape != ceil_msl_m.shape:
        logging.error(f"Ceiling mesh {ceil_msl_m.shape} and terrain mesh "
                      f"{terrain_m.shape} disagree; the reduction to AGL would "
                      f"be meaningless. Chart skipped.")
        return None
    no_deck = ~np.isfinite(ceil_msl_m) | (np.abs(ceil_msl_m) > 1e10)
    ceil_hft = np.clip((ceil_msl_m - terrain_m) / wm._CEIL_M_PER_FT / 100.0,
                       0.0, wm._CEIL_MAX_HFT)
    ceil_hft[no_deck] = wm._CEIL_MAX_HFT
    return ceil_hft, la, lo


def _nbm_ceiling():
    """The NBM's ceiling is posted ALREADY above ground (CEIL, metres), so
    there is no terrain to subtract; a sky with no ceiling comes as a very
    large number. -> (hundreds of feet AGL, lat2d, lon2d) or None."""
    got = _nam3k_field({'lev_cloud_ceiling': 'on', 'var_CEIL': 'on'},
                       ('ceil',), what='cloud ceiling')
    if got is None:
        return None
    m, la, lo = got
    m = np.asarray(m, dtype='float64')
    hft = np.clip(m / wm._CEIL_M_PER_FT / 100.0, 0.0, wm._CEIL_MAX_HFT)
    hft[~np.isfinite(m)] = wm._CEIL_MAX_HFT
    return hft, la, lo


def run_ceil():
    """Cloud ceiling & flight category FORECAST — the other half of the flight
    category at F{FHR}, sharing wm.render_ceil_chart (and therefore the ladder,
    palette and key band) with the CONUS analysis.

    THE FOUR MODELS WITH A CEILING ROAD (_CEIL_MODELS, hoisted to module scope
    so the launcher's mirror of this gap reads the same list the gate does).
    GFS and HRRR-through-F18 read the field off the THREDDS relay; HRRR past
    F18 and the NAM 3 km nest read it off the NOMADS grib filter with the
    two-request fetch above, which is what lets the ceiling chart reach the
    same F048 the visibility product does; the NBM posts its own, already AGL.

    Every other model is turned away, for one of two reasons the refusal keeps
    apart: most of them have no cloud ceiling in the data this suite reads
    (the NAM 12 km's THREDDS collection and ECMWF's open data both genuinely
    publish none), while the RRFS posts a ceiling this engine has no road to
    yet. Saying the second is the first would be a lie about the model.

    Every path reduces the model's MSL geopotential height to height above
    ground before drawing (see the ceiling section in weather_maps.py). The
    analysis chart skips that step entirely — RTMA's ceiling is already AGL.

    No ob assimilation: there are no observations at a future valid time."""
    md = _md()
    gap = _ceil_gap()
    if gap:
        logging.error(gap)
        return
    logging.info(f"CONUS cloud ceiling forecast ({md['label']}, F{FHR:03d})...")
    try:
        if MODEL == 'nbm':
            got = _nbm_ceiling()
            if got is None:
                return
            ceil_hft, la, lo = got
        elif MODEL == 'nam3k' or (MODEL == 'hrrr' and _hrrr_off_thredds_span()):
            got = _nomads_ceiling_agl()
            if got is None:
                return
            ceil_hft, la, lo = got
        else:
            raw = _thredds_at_valid(['Geopotential_height_cloud_ceiling'])
            ter = _thredds_at_valid(['Geopotential_height_surface'])
            if raw is None:
                return
            if ter is None:
                logging.error("The run carries a ceiling field but no surface "
                              "height to reduce it against, so an AGL ceiling "
                              "can't be built — the chart is skipped rather "
                              "than drawn as MSL.")
                return
            ceil_msl_m, la, lo = raw
            terrain_m = np.asarray(ter[0], dtype='float64')
            ceil_msl_m = np.asarray(ceil_msl_m, dtype='float64')
            if terrain_m.shape != ceil_msl_m.shape:
                logging.error(f"Ceiling mesh {ceil_msl_m.shape} and terrain "
                              f"mesh {terrain_m.shape} disagree; the reduction "
                              f"to AGL would be meaningless. Chart skipped.")
                return
            # A deckless cell (NaN on HRRR, a cirrus-height value on GFS) lands
            # past the ladder either way.
            no_deck = ~np.isfinite(ceil_msl_m) | (np.abs(ceil_msl_m) > 1e10)
            ceil_hft = np.clip(
                (ceil_msl_m - terrain_m) / wm._CEIL_M_PER_FT / 100.0,
                0.0, wm._CEIL_MAX_HFT)
            ceil_hft[no_deck] = wm._CEIL_MAX_HFT
    except Exception as e:
        logging.error(f"Ceiling fetch failed: {e}{_beyond_run_hint(str(e))}")
        return

    mslp_got, wind_got = _fetch_mslp_hpa(), _fetch_wind10()

    def _overlay(ax):
        _draw_mslp_overlay(ax, mslp_got)
        _draw_wind_vectors(ax, wind_got)

    arrows = wind_got is not None
    src = (f"{md['label']} · cloud ceiling "
           f"({'posted above ground' if MODEL == 'nbm' else 'MSL reduced to AGL'})"
           f" · F{FHR:03d} · "
           f"model diagnostic, no obs"
           + ("  ·  white: MSLP" if mslp_got else "")
           + ("  ·  arrows: 10 m wind (longer = stronger)" if arrows else ""))
    wm.render_ceil_chart(
        lo, la, ceil_hft, VALID_DT or datetime.now(timezone.utc),
        _title('Cloud Ceiling & Flight Category'),
        f"fcst_{MODEL}_ceil_f{FHR:03d}",
        src_note=src,
        overlay=_overlay if (mslp_got is not None or arrows) else None,
        # Current observations over a future valid time; never.
        station_plots=False)


def run_vis():
    """Surface visibility & flight category FORECAST — the fog chart at
    F{FHR}, sharing wm.render_vis_chart (and therefore the exact ladder,
    palette and key band) with the CONUS analysis.

    Most of the models here diagnose a surface visibility field. The ones that
    do not are _VIS_NO_KINDS and _VIS_NO_MODELS, hoisted to module scope with
    their reasons so the launcher's mirror of this gap reads the same list the
    gate does: Canada's Datamart, DWD's ICON and ECMWF's open data post no such
    parameter, and the GEFS mean, AIGFS and AIGEFS have no VIS record in their
    files. Each is turned away with a note rather than left to fail on a
    missing field halfway through the fetch.

    NO OB ASSIMILATION, unlike the analysis: there are no observations at a
    future valid time. What the chart shows is the model's own diagnostic,
    and the source line says so.

    HRRR reaches past the THREDDS feed's F18 wall through the same wrfsfc
    side door the reflectivity and smoke products use."""
    md = _md()
    gap = _vis_gap()
    if gap:
        logging.error(gap)
        return
    logging.info(f"CONUS surface visibility forecast ({md['label']}, F{FHR:03d})...")
    try:
        if MODEL == 'hrrr' and _hrrr_off_thredds_span():
            got = _hrrr_wrfsfc(('vis',))['vis']
        elif md['kind'] == 'thredds':
            got = _thredds_at_valid(['Visibility_surface'])
        elif md['kind'] == 'ukmo':
            got = _ukmo_field('visibility_at_screen_level')
        else:
            got = _nam3k_field({'lev_surface': 'on', 'var_VIS': 'on'},
                               ('vis', 'visib'), what='VIS')
    except Exception as e:
        logging.error(f"Visibility fetch failed: {e}{_beyond_run_hint(str(e))}")
        return
    if got is None:
        return
    vis_m, la, lo = got
    # Metres on every feed. The sanity ceiling is the engine's, not the top of
    # the display ladder — the fill's transparent over-side is what leaves
    # unrestricted air unpainted, and it only fires above the last boundary.
    vis_sm = _phys(np.asarray(vis_m, dtype='float64') * wm._VIS_SM_PER_M,
                   0.0, wm._VIS_MAX_SM)

    mslp_got, wind_got = _fetch_mslp_hpa(), _fetch_wind10()

    def _overlay(ax):
        """The forecast side's own native-mesh overlays: house isobars with
        H/L markers, and the eased 10 m wind arrows. Each rides its own model
        mesh, which is why render_vis_chart takes a callback rather than a
        second set of grids."""
        _draw_mslp_overlay(ax, mslp_got)
        _draw_wind_vectors(ax, wind_got)

    arrows = wind_got is not None
    src = (f"{md['label']} · surface visibility · F{FHR:03d} · model "
           f"diagnostic, no obs" + ("  ·  white: MSLP" if mslp_got else "")
           + ("  ·  arrows: 10 m wind (longer = stronger)" if arrows else ""))
    wm.render_vis_chart(
        lo, la, vis_sm, VALID_DT or datetime.now(timezone.utc),
        _title('Surface Visibility & Flight Category'),
        f"fcst_{MODEL}_vis_f{FHR:03d}",
        src_note=src,
        overlay=_overlay if (mslp_got is not None or arrows) else None,
        # Never: the station models carry CURRENT observations, and this chart
        # is valid in the future.
        station_plots=False)


def run_smoke(): _fcst_smoke('sfc')
def run_smokecol(): _fcst_smoke('col')


def _fcst_precip_rate(extent):
    """Model-aware precip layer for the engine thickness chart: the latest
    native-step accumulation ending at VALID_DT expressed as mm/hr — the
    'true valid-time precip per model' follow-up run_thickness used to
    promise. Returns (lon2d, lat2d, rate) or None, like the engine's."""
    step = _accum_cadence()
    # ...a window has to END on a posted run total: on the cadence for a
    # bucket feed, at any hour on the GFS's hourly road (GFS_HOURLY), where
    # F001/F002 have the run's first hours to give.
    hourly = MODEL == 'gfs' and GFS_HOURLY_ON
    if hourly and 0 < FHR < step:
        step = FHR
    on_cadence = (abs(FHR - round(FHR / float(step)) * step) <= 1e-6
                  or hourly)
    if FHR < step or not on_cadence:
        return None
    got = fetch_accum_precip('total', FHR - step, FHR)
    if got is None:
        return None
    mm, la, lo = got
    return lo, la, np.asarray(mm, dtype='float64') / float(step)


# ====================================================================
# 4. UPPER-AIR PIPELINE RUNNERS  (same product suite as the regionals)
# ====================================================================
def _level_ok(*levels):
    """Guard against plotting a level the model's feed doesn't carry (NCSS
    otherwise silently substitutes the NEAREST level it has -- a 300 mb request
    against HRRR's 1000-500 hPa feed would quietly plot 500 mb data under a
    300 mb title)."""
    if _md().get('surface_only'):
        logging.error(f"The {_md()['label']} is a blend of SURFACE weather — "
                      f"it has no pressure levels, so there is no upper-air "
                      f"chart from it. Pick one of the models it blends.")
        return False
    lv = _md().get('plevels')
    if not lv:
        return True
    bad = [l for l in levels if l not in lv]
    if bad:
        have = "/".join(str(int(p / 100)) for p in sorted(lv, reverse=True))
        want = ", ".join(f"{int(l / 100)} mb" for l in bad)
        logging.error(f"The {_md()['label']} data only includes the {have} "
                      f"mb levels, so a {want} chart isn't available for "
                      f"this model. Switch the model to GFS or NAM.")
        return False
    return True


def _profile_ok(what):
    """Gate for products computed off the full isobaric T/RH profile stack
    (parcel CAPE, effective shear, composites, MU LI, tropo ducting).

    GFS and NAM read that stack from their THREDDS feeds. The 3 km models
    read it from their own pressure-level files instead (registry
    `prs_profile`, fb_prs_profile): the HRRR's THREDDS feed is the NOAAPort
    subset — five levels, no isobaric RH — and the NAM nest has no THREDDS
    collection at all, but both models carry 40-plus levels past 100 hPa in
    NCEP's own GRIB. What's left out is ECMWF open data, which has no
    isobaric humidity path in this suite."""
    md = _md()
    if md.get('prs_profile'):
        return True
    if md['kind'] != 'thredds':
        logging.error(f"{what} is built from a full top-to-bottom "
                      f"temperature and humidity profile, which isn't "
                      f"available for the {md['label']} here. Switch the "
                      f"model to GFS, NAM, HRRR or NAM 3 km.")
        return False
    if not md.get('profile', True):
        logging.error(f"{what} needs temperature and humidity through the "
                      f"whole depth of the atmosphere, which this "
                      f"{md['label']} feed doesn't carry. Switch the model "
                      f"to GFS, NAM, HRRR or NAM 3 km.")
        return False
    return True


def _beyond_run_hint(msg):
    """Parse NCSS's 'does not intersect actual time range ... - END' into a
    friendly 'this cycle only extends to Fxxx' hint."""
    m = re.search(r'actual time range .*? - (\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z)', msg)
    if m and RUN_DT is not None:
        try:
            end = datetime.strptime(m.group(1), '%Y-%m-%dT%H:%M:%SZ').replace(
                tzinfo=timezone.utc)
            return f" (this cycle only extends to F{int((end - RUN_DT).total_seconds() // 3600):03d})"
        except ValueError:
            pass
    return ""


def _label():
    """The model name for a chart's FURNITURE -- its title, its source line.

    The blended pair when this frame really blended, the active model when it
    did not. Every "what made this picture" string reads this rather than
    _md()['label'] directly, so a blend cannot end up labelled as its base on
    the one product whose source line was written before the blend existed."""
    return blend_label() or _md()['label']


def _title(product):
    """The chart's title, naming THE MODEL THAT IS ON SCREEN.

    On a blended frame that is the pair, tier first -- "RRFS 3 km/GFS 0.25°"
    -- which is the same form wm stamps into the upper-air titles, and the
    same promise: the header chip names what you are looking at, never
    "consensus" and never the base alone when it is not. A frame the tier
    could not reach is titled as the base, because that is what it is."""
    return (f"{blend_label() or _md()['label']} F{FHR:03d} Forecast "
            f"\u2014 CONUS: {product}")


def _pipe(level, variable, cmap, product, cb_label, levels=None,
          wv_background=False, plot_vort_max=False, file_tag=None):
    if not _level_ok(level):
        return
    tag = (file_tag or f"fcst_{MODEL}_{variable}") + f"_f{FHR:03d}"
    wm.run_upper_air_pipeline(level, variable, cmap, _title(product), cb_label,
                              levels=levels, wv_background=wv_background,
                              plot_vort_max=plot_vort_max, file_tag=tag,
                              run_date=VALID_DT)


def run_wind300():
    """300 hPa jet with dual-level (500 hPa temp) jet-axis tracing at F{FHR},
    mirroring weather_maps.run_wind300."""
    if not _level_ok(30000, 50000):
        return
    logging.info(f"CONUS 300 hPa forecast pipeline ({_md()['label']}, F{FHR:03d})...")
    gx, gy, hgt, u, v, temp, rh = wm.blend_upper_air_models(30000, wm.EXTENT)
    _, _, _, _, _, temp_500, _ = wm.blend_upper_air_models(50000, wm.EXTENT)
    if gx is None:
        return
    run_date = VALID_DT or datetime.now(timezone.utc)
    buf = wm.generate_upper_air_map(
        gx, gy, hgt, u, v, temp, rh, run_date, 30000, 'wind_speed', 'cool',
        _title('300-hPa Jet Stream, Streaks & Axes'),
        'Wind Speed (knots)', wm.jet_fill_levels(wm.compute_wind_speed(u, v), 200), temp_500=temp_500)
    if buf:
        os.makedirs(wm.OUTPUT_DIR, exist_ok=True)
        fn = wm.sector_filename(
            f"fcst_{MODEL}_wind_speed_f{FHR:03d}_300mb_{run_date.strftime('%Y%m%d_%H%MZ')}.png")
        out_path = os.path.join(wm.OUTPUT_DIR, fn)
        with open(out_path, 'wb') as f:
            f.write(buf.getbuffer())
        # The jet charts that motivated fb_softfail save here, not through
        # wm.save_map_buf, so they attach their own sidecar.
        fb_softfail.attach(out_path)
        if callable(wm.POST_SAVE_HOOK):
            try:
                wm.POST_SAVE_HOOK(out_path)   # --sector side-crop parity
            except Exception as _e:
                logging.warning(f"POST_SAVE_HOOK failed on {out_path}: {_e}")
        logging.info(f"\u2705 Generated {fn}")
        print(f"\u2705 Saved: {out_path}", flush=True)


def run_wind200():
    """200 hPa jet with dual-level (500 hPa temp) jet-axis tracing at F{FHR},
    mirroring run_wind300 one level up (where the jet cores peak)."""
    if not _level_ok(20000, 50000):
        return
    logging.info(f"CONUS 200 hPa forecast pipeline ({_md()['label']}, F{FHR:03d})...")
    gx, gy, hgt, u, v, temp, rh = wm.blend_upper_air_models(20000, wm.EXTENT)
    _, _, _, _, _, temp_500, _ = wm.blend_upper_air_models(50000, wm.EXTENT)
    if gx is None:
        return
    run_date = VALID_DT or datetime.now(timezone.utc)
    buf = wm.generate_upper_air_map(
        gx, gy, hgt, u, v, temp, rh, run_date, 20000, 'wind_speed', 'cool',
        _title('200-hPa Jet Stream, Streaks & Axes'),
        'Wind Speed (knots)', wm.jet_fill_levels(wm.compute_wind_speed(u, v), 230), temp_500=temp_500)
    if buf:
        os.makedirs(wm.OUTPUT_DIR, exist_ok=True)
        fn = wm.sector_filename(
            f"fcst_{MODEL}_wind_speed_f{FHR:03d}_200mb_{run_date.strftime('%Y%m%d_%H%MZ')}.png")
        out_path = os.path.join(wm.OUTPUT_DIR, fn)
        with open(out_path, 'wb') as f:
            f.write(buf.getbuffer())
        # The jet charts that motivated fb_softfail save here, not through
        # wm.save_map_buf, so they attach their own sidecar.
        fb_softfail.attach(out_path)
        if callable(wm.POST_SAVE_HOOK):
            try:
                wm.POST_SAVE_HOOK(out_path)   # --sector side-crop parity
            except Exception as _e:
                logging.warning(f"POST_SAVE_HOOK failed on {out_path}: {_e}")
        logging.info(f"\u2705 Generated {fn}")
        print(f"\u2705 Saved: {out_path}", flush=True)


def run_wind500():
    _pipe(50000, 'wind_speed', 'YlOrBr', '500-hPa Wind Speeds and Heights',
          'Wind Speed (knots)', np.arange(20, 181, 10))


def run_temp500():
    _pipe(50000, 'temperature', 'RdYlBu_r', '500-hPa Temperature and Heights',
          'Temperature (°C)', np.arange(-54, 7, 3))


def run_temp700():
    _pipe(70000, 'temperature', 'RdYlBu_r', '700-hPa Temperature and Heights',
          'Temperature (°C)', np.arange(-33, 22, 3))


def run_temp850():
    _pipe(85000, 'temperature', 'RdYlBu_r', '850-hPa Temperature and Heights',
          'Temperature (°C)', np.arange(-27, 31, 3))


def run_thetae850():
    _pipe(85000, 'theta_e', 'turbo', '850-hPa Theta-E and Heights',
          'Theta-E (K)', np.arange(240, 381, 5))


def run_thetae700():
    _pipe(70000, 'theta_e', 'turbo', '700-hPa Theta-E and Heights',
          'Theta-E (K)', np.arange(250, 361, 5))


def run_vort500():
    _pipe(50000, 'vorticity', 'seismic', '500-hPa Relative Vorticity and Heights',
          'Vorticity ($10^{-5}$ s$^{-1}$)', np.linspace(-20, 20, 41), plot_vort_max=True)


def run_500wv():
    _pipe(50000, 'vorticity', 'RdBu_r', 'Simulated WV / Heights / Vort Max',
          'Vorticity (10\u207b\u2075 s\u207b\u00b9)', np.linspace(-25, 25, 51),
          wv_background=True, plot_vort_max=True, file_tag=f'fcst_{MODEL}_vorticity_wv')


def run_rh925():
    _pipe(92500, 'relative_humidity', 'BuGn', '925-hPa Relative Humidity and Heights',
          'Relative Humidity (%)', np.arange(10, 101, 5))


def run_rh850():
    _pipe(85000, 'relative_humidity', 'BuGn', '850-hPa Relative Humidity and Heights',
          'Relative Humidity (%)', np.arange(10, 101, 5))


def run_rh700():
    _pipe(70000, 'relative_humidity', 'BuGn', '700-hPa Relative Humidity and Heights',
          'Relative Humidity (%)', np.arange(10, 101, 5))


def run_rh500():
    _pipe(50000, 'relative_humidity', 'BuGn', '500-hPa Relative Humidity and Heights',
          'Relative Humidity (%)', np.arange(10, 101, 5))


def run_rh300():
    gap = _rh300_gap()
    if gap:
        logging.error(gap)
        return
    _pipe(30000, 'relative_humidity', 'BuGn', '300-hPa Relative Humidity and Heights',
          'Relative Humidity (%)', np.arange(10, 101, 5))


def run_fronto700():
    _pipe(70000, 'frontogenesis', 'RdBu_r', '700-hPa Frontogenesis and Heights',
          'Frontogenesis (K/100km/3hr)', np.linspace(-6, 6, 41))


def run_wind850():
    _pipe(85000, 'wind_speed', 'GnBu', '850-hPa Wind Speeds and Heights',
          'Wind Speed (knots)', np.arange(20, 141, 10))


def run_dew850():
    _pipe(85000, 'dewpoint', 'BuGn', '850-hPa Dewpoint and Heights',
          'Dewpoint (\u00b0C)', np.arange(-40, 31, 2))


def run_mAdv850():
    _pipe(85000, 'moisture_advection', 'BrBG', '850-hPa Moisture Advection and Heights',
          'Moisture Advection (g/kg/hr)', np.arange(-3, 3.01, 0.2))


def run_tAdv850():
    _pipe(85000, 'temp_advection', 'RdBu_r', '850-hPa Temperature Advection and Heights',
          'Temperature Advection (K/hour)', np.arange(-3, 3.01, 0.25))


def run_divcon300():
    _pipe(30000, 'divergence', 'RdBu_r', '300-hPa Divergence and Heights',
          'Divergence ($10^{-5}$ s$^{-1}$)', np.linspace(-15, 15, 31))


# ---- 925 hPa / extra 850 hPa suite --------------------------------------
# All five mandatory levels (1000/925/850/700/500) exist on every backend
# including HRRR's NOAAPort feed, so these run on every model.
def run_wind925():
    _pipe(92500, 'wind_speed', 'BuPu', '925-hPa Wind Speeds and Heights',
          'Wind Speed (knots)', np.arange(20, 121, 10))


def run_dew925():
    _pipe(92500, 'dewpoint', 'BuGn', '925-hPa Dewpoint and Heights',
          'Dewpoint (\u00b0C)', np.arange(-30, 33, 2))


def run_tAdv925():
    _pipe(92500, 'temp_advection', 'RdBu_r',
          '925-hPa Temperature Advection and Heights',
          'Temperature Advection (K/hour)', np.arange(-3, 3.01, 0.25))


def run_mAdv925():
    _pipe(92500, 'moisture_advection', 'BrBG',
          '925-hPa Moisture Advection and Heights',
          'Moisture Advection (g/kg/hr)', np.arange(-4, 4.01, 0.25))


# --- the rest of the COD upper-air menu (2026-09-19; see weather_maps' block
# of the same name). Literal triples, like every wrapper here, so they can be
# read against the analysis side's.
def run_wind700():
    _pipe(70000, 'wind_speed', 'YlGn', '700-hPa Wind Speeds and Heights',
          'Wind Speed (knots)', np.arange(20, 121, 10))


def run_temp925():
    _pipe(92500, 'temperature', 'RdYlBu_r', '925-hPa Temperature and Heights',
          'Temperature (\u00b0C)', np.arange(-24, 37, 3))


def run_tAdv700():
    _pipe(70000, 'temp_advection', 'RdBu_r',
          '700-hPa Temperature Advection and Heights',
          'Temperature Advection (K/hour)', np.arange(-3, 3.01, 0.25))


def run_vort700():
    _pipe(70000, 'vorticity', 'seismic',
          '700-hPa Relative Vorticity and Heights',
          'Vorticity ($10^{-5}$ s$^{-1}$)', np.linspace(-20, 20, 41))


def run_hgtanom500():
    _pipe(50000, 'height_anomaly', 'RdBu_r',
          '500-hPa Height Anomaly and Heights',
          'Height Anomaly (dam, vs 1991-2020 daily mean)',
          np.arange(-30, 31, 3))


def run_tanom850():
    _pipe(85000, 'temp_anomaly', 'RdBu_r',
          '850-hPa Temperature Anomaly and Heights',
          'Temperature Anomaly (\u00b0C, vs 1991-2020 daily mean)',
          np.arange(-20, 21, 2))


def _run_omega(level):
    if _md()['kind'] not in ('thredds',) and not _md().get('omega'):
        logging.error(f"The vertical-velocity chart reads the model's own "
                      f"omega off the GFS, NAM or HRRR feed; the "
                      f"{_md()['label']} path here carries none.")
        return
    _pipe(level, 'vertical_velocity', 'RdBu',
          f'{level // 100}-hPa Vertical Velocity and Heights',
          'Vertical Velocity (\u03bcb/s, negative = ascent)',
          np.linspace(-30, 30, 31))


def run_omega500(): _run_omega(50000)
def run_omega700(): _run_omega(70000)
def run_omega850(): _run_omega(85000)


def run_vort850():
    _pipe(85000, 'vorticity', 'seismic',
          '850-hPa Relative Vorticity and Heights',
          'Vorticity ($10^{-5}$ s$^{-1}$)', np.linspace(-20, 20, 41))


def run_fronto850():
    _pipe(85000, 'frontogenesis', 'RdBu_r', '850-hPa Frontogenesis and Heights',
          'Frontogenesis (K/100km/3hr)', np.linspace(-8, 8, 41))


def run_thickness():
    """MSLP & 1000–500 hPa thickness at the forecast valid time (engine
    dual-level product; both heights ride the selected model's fetch).

    The precip layer is the ACTIVE MODEL's own valid-time precipitation
    (latest native-step accumulation as mm/hr, via _fcst_precip_rate) — the
    engine default would be RAP *analysis* precip, which would silently
    mislabel analysis rain as forecast rain on an F0xx chart. A frame hour
    off the model's precip cadence just drops the layer, never the chart."""
    _prev_precip = wm.fetch_precip_rate
    wm.fetch_precip_rate = _fcst_precip_rate
    # The run behind the forecast, for the header's blue row: this chart goes
    # straight into the engine's pipeline, so nothing else announces it, and
    # its row read a valid time with no run to count the hour from.
    _banner_run_stamp()
    try:
        wm.run_thickness_pipeline(
            title=_title('MSLP & 1000-500 hPa Thickness'),
            file_tag=f"fcst_{MODEL}_thickness_f{FHR:03d}",
            run_date=VALID_DT)
    finally:
        wm.fetch_precip_rate = _prev_precip


def run_pwat():
    """Total precipitable water at the forecast valid time, rendered with the
    CONUS analysis PWAT styling (wm.render_pwat_chart). Every backend carries
    the column-integrated field: GFS/NAM/HRRR expose
    Precipitable_water_entire_atmosphere_single_layer on THREDDS (yes — even
    HRRR's NOAAPort feed), the NAM nest offers var_PWAT on the grib filter,
    and ECMWF open data ships tcwv (total column water vapour, same kg/m^2)."""
    md = _md()
    logging.info(f"CONUS PWAT forecast ({md['label']}, F{FHR:03d})...")
    kind = md['kind']
    if kind == 'msc':
        logging.error(f"The {md['label']} files on the Datamart carry no "
                      f"column water vapor, so there is no PWAT chart from "
                      f"it — switch the model to GFS, ICON or ECMWF.")
        return
    if kind == 'ukmo':
        logging.error(f"The {md['label']} open data carries no column water "
                      f"vapor, so there is no PWAT chart from it — switch the "
                      f"model to GFS, ICON or ECMWF.")
        return
    if kind == 'icon':
        got = _icon_mesh('tqv', 'TQV')         # column water vapor, kg m-2
        if got is None:
            return
        wm.render_pwat_chart(got[2], got[1], _phys(got[0], 0.0, 120.0),
                             _title('Precipitable Water'),
                             VALID_DT or datetime.now(timezone.utc),
                             f"fcst_{MODEL}_pwat_f{FHR:03d}",
                             src_line=f"{md['label']} column water vapor · "
                                      f"F{FHR:03d}")
        return
    try:
        if kind == 'thredds':
            ds = _retry(lambda: TDSCatalog(_active_catalog()).datasets[0].subset(),
                        f"{md['label']} catalog")
            pw_var = _find_var(set(ds.variables),
                               ['Precipitable_water_entire_atmosphere_single_layer',
                                'Precipitable_water_entire_atmosphere'])
            if not pw_var:
                logging.error(f"{md['label']}'s feed carries no PWAT variable.")
                return
            query = ds.query()
            query.lonlat_box(**BOX)
            query.accept('netcdf4')
            query.add_lonlat(True)
            query.variables(pw_var)
            if VALID_DT is not None:
                query.time(VALID_DT)
            data = _retry(lambda: ds.get_data(query), f"{md['label']} PWAT NCSS")
            _log_actual_valid(data)
            pw = _unmask(data.variables[pw_var][:].squeeze())
            if pw.ndim == 3:
                pw = pw[0]
            lon = _unmask(data.variables['lon' if 'lon' in data.variables
                                         else 'longitude'][:])
            lat = _unmask(data.variables['lat' if 'lat' in data.variables
                                         else 'latitude'][:])
            lon2d, lat2d = _meshgrid_coords(lon, lat, pw.shape)
        elif kind == 'nomads_filter':
            # ONLY the '(considered_as_a_single_layer)' spelling: the nest
            # filter 500s outright on the plain 'lev_entire_atmosphere'
            # param (verified 2026-07-15), and one bad param poisons the
            # whole CGI request rather than being ignored.
            params = {'lev_entire_atmosphere_(considered_as_a_single_layer)': 'on',
                      'var_PWAT': 'on'}
            path = _nomads_grib(params, FHR, box=_fetch_box())
            try:
                msgs = _read_grib_messages(path)
                got = next((msgs[nm] for nm in ('pwat', 'tciwv', 'tcwv') if nm in msgs), None)
                if got is None:
                    logging.error(f"The {md['label']} file the server sent "
                                  f"back has no precipitable-water field in "
                                  f"it (it contains: "
                                  f"{', '.join(sorted(msgs)) or 'nothing usable'}). "
                                  f"The run may still be posting — try "
                                  f"again shortly.")
                    return
                pw, lat2d, lon2d = _grib_subset(*got, list(wm.EXTENT))
            finally:
                try:
                    os.unlink(path)
                except OSError:
                    pass
        else:  # ecmwf
            path = _ecmwf_fetch_grib(RUN_DT, _snap_ecmwf(FHR),
                                     [{'param': 'tcwv', 'levtype': 'sfc'}])
            try:
                msgs = _read_grib_messages(path)
                got = next((msgs[nm] for nm in ('tcwv', 'tciwv', 'pwat') if nm in msgs), None)
                if got is None:
                    logging.error(f"The ECMWF file the server sent back has "
                                  f"no precipitable-water field in it (it "
                                  f"contains: "
                                  f"{', '.join(sorted(msgs)) or 'nothing usable'}). "
                                  f"The run may still be posting — try "
                                  f"again shortly.")
                    return
                pw, lat2d, lon2d = _grib_subset(*got, list(wm.EXTENT))
            finally:
                try:
                    os.unlink(path)
                except OSError:
                    pass
    except Exception as e:
        logging.error(f"PWAT fetch failed: {e}{_beyond_run_hint(str(e))}")
        return
    pw = _phys(pw, 0.0, 120.0)      # kg/m^2 == mm; column max on Earth ~ 80-90
    wm.render_pwat_chart(lon2d, lat2d, pw, _title('Precipitable Water'),
                         VALID_DT or datetime.now(timezone.utc),
                         f"fcst_{MODEL}_pwat_f{FHR:03d}",
                         src_line=f"{md['label']} column PWAT · F{FHR:03d}")


# The RRFS posts the three classic parcels' CAPE and CIN as fields of its own
# (computed on the model's native levels, which no reconstruction off a
# pressure-level stack can better), so those three charts need no stack.
_IDX_CAPE_LAYER = {'sbcape': ('surface', 'surface-based parcel'),
                   'mlcape': ('90-0 mb above ground', '90-0 mb mixed layer'),
                   'mucape': ('255-0 mb above ground',
                              'most unstable, lowest 255 mb')}


def _fcst_cape_native(kind, prod_title):
    layer, words = _IDX_CAPE_LAYER[kind]
    lev = 'lev_' + layer.replace(' ', '_')
    cape = _nam3k_field({lev: 'on', 'var_CAPE': 'on'}, ('cape',), what='CAPE')
    if cape is None:
        return
    cin = _nam3k_field({lev: 'on', 'var_CIN': 'on'}, ('cin',), what='CIN')
    fld, la, lo = cape
    s_ = 2                                   # 6 km is plenty under a 0.1° chart
    wm.render_cape_chart(lo[::s_, ::s_], la[::s_, ::s_],
                         _phys(fld, 0.0, 12000.0)[::s_, ::s_], kind,
                         VALID_DT or datetime.now(timezone.utc),
                         _title(prod_title),
                         f"fcst_{MODEL}_{kind}_f{FHR:03d}",
                         cin=(None if cin is None
                              else _phys(cin[0], -2000.0, 0.0)[::s_, ::s_]),
                         src_line=f"{_label()} native {words}")


def _fcst_cape(kind, prod_title):
    """CAPE-family forecast via wm.generate_cape_map.

    SB/MU/ML ride the model's own layer fields wherever NCSS carries them
    (GFS ML = 90-0 mb; NAM/HRRR fall back to the computed 100-hPa parcel
    where the layer is absent). The NAM 3 km nest has no NCSS collection, so
    all three come off the pressure-level profile stack there — a
    reconstruction, and the chart's source line says so. NCAPE/DCAPE/CAPE3
    always need that stack: GFS and NAM read it off THREDDS, the 3 km models
    off NCEP's own pressure-level files. ECMWF open data has neither."""
    md = _md()
    if kind in _IDX_CAPE_LAYER and md.get('idx'):
        return _fcst_cape_native(kind, prod_title)
    if kind in ('ncape', 'dcape', 'cape3'):
        if not _profile_ok(kind):
            return
    elif not (md['kind'] == 'thredds' or md.get('prs_profile')):
        logging.error(f"CAPE charts aren't available for the {md['label']} "
                      f"in this suite — switch the model to GFS, NAM, HRRR "
                      f"or NAM 3 km.")
        return
    wm.generate_cape_map(kind, catalog=_active_catalog(), valid_dt=VALID_DT,
                         title=_title(prod_title),
                         file_tag=f"fcst_{MODEL}_{kind}_f{FHR:03d}",
                         model_label=md['label'])


def run_sbcape(): _fcst_cape('sbcape', 'Surface-Based CAPE & CIN')
def run_mlcape(): _fcst_cape('mlcape', 'Mixed-Layer CAPE & CIN')
def run_mucape(): _fcst_cape('mucape', 'Most-Unstable CAPE & CIN')
def run_ncape(): _fcst_cape('ncape', 'Normalized CAPE & MUCIN')
def run_dcape(): _fcst_cape('dcape', 'Downdraft CAPE')
def run_cape3(): _fcst_cape('cape3', '0-3 km Mixed-Layer CAPE & CIN')


def run_tropo():
    """Tropospheric ducting index. Needs the isobaric T/RH/Z stack, so
    gfs/nam/hrrr/nam3k (ECMWF open data has no isobaric humidity). The 3 km
    models' 25-hPa low-level ladder resolves the shallow inversions ducts
    live on better than either global model does."""
    if not _profile_ok('tropo'):
        return
    wm.generate_tropo_map(catalog=_active_catalog(), valid_dt=VALID_DT,
                          title=_title('Tropospheric Ducting (VHF/UHF)'),
                          file_tag=f"fcst_{MODEL}_tropo_f{FHR:03d}",
                          model_label=_md()['label'])


def _fcst_shear(kind, prod_title):
    """Bulk-shear forecast via wm.generate_shear_map. All five depths come
    off one isobaric u/v/Z + psfc stack; effective shear additionally runs
    the T/RH parcel scan. gfs/nam read that stack from THREDDS, the HRRR
    from NCEP's wrfprs files (1000-100 hPa, so sfc-6/8 km are real depths
    there now rather than a relabeled sfc-to-500 layer). nam3k/ecmwf lack an
    isobaric path entirely."""
    md = _md()
    if kind == 'eshear':
        if not _profile_ok('eshear'):
            return
    elif kind in ('shear6', 'shear8') and not (
            md.get('prs_profile') or md.get('profile', True)):
        logging.error(f"A surface-to-{kind[-1]} km shear chart needs winds "
                      f"well above 500 mb, and the {md['label']} data stops "
                      f"there (about 18,000 ft). Switch the model to GFS, "
                      f"NAM, HRRR or NAM 3 km.")
        return
    elif md['kind'] != 'thredds' and not md.get('prs_profile'):
        logging.error(f"Shear charts aren't available for the {md['label']} "
                      f"in this suite — switch the model to GFS, NAM, HRRR "
                      f"or NAM 3 km.")
        return
    wm.generate_shear_map(kind, catalog=_active_catalog(), valid_dt=VALID_DT,
                          title=_title(prod_title),
                          file_tag=f"fcst_{MODEL}_{kind}_f{FHR:03d}",
                          model_label=md['label'])


def run_eshear(): _fcst_shear('eshear', 'Effective Bulk Shear')
def run_shear1(): _fcst_shear('shear1', 'Sfc-1 km Bulk Shear')
def run_shear3(): _fcst_shear('shear3', 'Sfc-3 km Bulk Shear')
def run_shear6(): _fcst_shear('shear6', 'Sfc-6 km Bulk Shear')
def run_shear8(): _fcst_shear('shear8', 'Sfc-8 km Bulk Shear')


def run_muli():
    """MU Lifted Index + 850/500 mb winds. Needs the isobaric T/RH stack,
    so gfs/nam/hrrr/nam3k (ECMWF open data has no isobaric humidity)."""
    if not _profile_ok('muli'):
        return
    wm.generate_muli_map(catalog=_active_catalog(), valid_dt=VALID_DT,
                         title=_title('MU Lifted Index & 850/500 mb Winds'),
                         file_tag=f"fcst_{MODEL}_muli_f{FHR:03d}",
                         model_label=_md()['label'])


def _fcst_comp(kind, prod_title):
    """Supercell/sig-tornado composites. Need the isobaric T/RH/wind stack,
    so gfs/nam/hrrr/nam3k (ECMWF open data has no isobaric humidity)."""
    if not _profile_ok(kind):
        return
    wm.generate_composite_map(kind, catalog=_active_catalog(), valid_dt=VALID_DT,
                              title=_title(prod_title),
                              file_tag=f"fcst_{MODEL}_{kind}_f{FHR:03d}",
                              model_label=_md()['label'])


def run_scp(): _fcst_comp('scp', 'Supercell Composite (Right-Moving)')
def run_scplm(): _fcst_comp('scplm', 'Supercell Composite (Left-Moving)')
def run_sigtor(): _fcst_comp('sigtor', 'Significant Tornado (Effective Layer)')
def run_sigtorf(): _fcst_comp('sigtorf', 'Significant Tornado (Fixed Layer)')


def _fcst_capeshear(kind, prod_title):
    """CAPE + effective-shear combo. Same feed needs as the composites:
    isobaric T/RH/winds -> gfs/nam/hrrr/nam3k."""
    if not _profile_ok(kind):
        return
    wm.generate_cape_shear_map(kind, catalog=_active_catalog(), valid_dt=VALID_DT,
                               title=_title(prod_title),
                               file_tag=f"fcst_{MODEL}_{kind}_f{FHR:03d}",
                               model_label=_md()['label'])


def run_mueshear(): _fcst_capeshear('mueshear', 'MUCAPE & Effective Bulk Shear')
def run_mleshear(): _fcst_capeshear('mleshear', 'ML CAPE & Effective Bulk Shear')
def run_sbshear(): _fcst_capeshear('sbshear', 'SBCAPE & Sfc-6 km Bulk Shear')


def _fcst_param(kind):
    """One wm.PARAM_KINDS product at the forecast hour: helicity, storm
    motion, the storm-relative winds, lapse rates, the parcel ingredients
    and the COD instability rows (SB CIN/LCL/LI, sfc-500 mb shear, EHI).
    The analysis side has carried them since 2026-09-17; nothing about them
    is analysis-only -- generate_param_map takes a catalog and a valid time
    like the shear ladder does, and the 3 km models hand it their pressure-
    level stack the same way."""
    if not _profile_ok(kind):
        return
    wm.generate_param_map(kind, catalog=_active_catalog(), valid_dt=VALID_DT,
                          title=_title(wm._PARAM_TITLES[kind]),
                          file_tag=f"fcst_{MODEL}_{kind}_f{FHR:03d}",
                          model_label=_md()['label'])


def _param_runner(kind):
    def run():
        _fcst_param(kind)
    run.__name__ = f"run_{kind}"
    return run


def run_dlshear():
    """200-850 hPa deep-layer shear at F{FHR} -- the tropical-cyclone shear
    chart, in tc_diagnostics' favorability bins (wm.run_dlshear_pipeline)."""
    if not _level_ok(20000, 85000):
        return
    _banner_run_stamp()          # straight into the engine, like thickness
    wm.run_dlshear_pipeline(
        _title('200-850 hPa Deep-Layer Shear & 200-hPa Heights'),
        file_tag=f"fcst_{MODEL}_dl_shear_f{FHR:03d}", run_date=VALID_DT)


# --------------------------------------------------------------------------
# USER PRODUCTS -- a formula over named model fields (fb_user_products)
# --------------------------------------------------------------------------
# Deliberately NOT in COMMANDS: 'all' runs every key there with no options,
# and a user product means nothing without --user-product. main() dispatches
# 'user' itself.
USER_PRODUCT = None      # (name, rev) from --user-product / --user-rev


def _user_regrid(field, lat, lon, tx, ty):
    """One field onto the target display mesh (tx, ty: 2-D lon / lat).

    The upper-air and surface paths already hand back regular 0.1-ish degree
    meshes, which RegularGridInterpolator reads directly; the profile stack
    of a Lambert model (HRRR, NAM) is curvilinear and goes through griddata.
    Same shape and same mesh is a no-op."""
    f = np.asarray(field, dtype='float64')
    lat, lon = np.asarray(lat, dtype='float64'), np.asarray(lon, dtype='float64')
    if lon.ndim == 1 and lat.ndim == 1:
        lon, lat = np.meshgrid(lon, lat)
    if f.shape == tx.shape and np.allclose(lon, tx) and np.allclose(lat, ty):
        return f
    from scipy.interpolate import RegularGridInterpolator
    regular = (lon.ndim == 2 and np.allclose(lon, lon[:1, :])
               and np.allclose(lat, lat[:, :1]))
    if regular:
        xs, ys = lon[0, :], lat[:, 0]
        if xs[0] > xs[-1]:
            xs, f = xs[::-1], f[:, ::-1]
        if ys[0] > ys[-1]:
            ys, f = ys[::-1], f[::-1, :]
        it = RegularGridInterpolator((ys, xs), f, bounds_error=False,
                                     fill_value=np.nan)
        return it(np.column_stack((ty.ravel(), tx.ravel()))).reshape(tx.shape)
    pts = np.column_stack((lon.ravel(), lat.ravel()))
    vals = f.ravel()
    ok = np.isfinite(vals) & np.isfinite(pts).all(axis=1)
    return griddata(pts[ok], vals[ok], (tx, ty), method='linear')


def _user_fetch(names):
    """Fetch ONLY the fields `names` refers to -> ({name: array}, tx, ty)
    on one display mesh, or (None, message) when this model cannot supply
    them. Each group rides the path the built-in charts use, so a user
    product reads the same numbers the temp850 or srh1 chart would."""
    import fb_user_products as up
    need = up.requirements(names)
    md = _md()
    got, grids = {}, []          # grids: (lon2d, lat2d, {name: field})

    if need['ua_levels'] and not _level_ok(*need['ua_levels']):
        return None, None          # _level_ok has said why
    for lev in need['ua_levels']:
        gx, gy, hgt, u, v, temp, rh = wm.blend_upper_air_models(lev, wm.EXTENT)
        if gx is None:
            return None, f"no {lev // 100} hPa data from the {md['label']} at F{FHR:03d}"
        here = {}
        for n in names:
            s = up.FIELDS[n]
            if s['source'] != 'ua' or s['level'] != lev:
                continue
            k = s['key']
            here[n] = {'t': lambda: temp - 273.15,
                       'td': lambda: wm.compute_dewpoint(temp, rh),
                       'rh': lambda: rh,
                       'z': lambda: hgt / 10.0,
                       'u': lambda: u * 1.94384,
                       'v': lambda: v * 1.94384,
                       'wspd': lambda: np.hypot(u, v) * 1.94384}[k]()
        grids.append((gx, gy, here))

    if need['surface']:
        extent = list(wm.EXTENT)
        fetch = {'thredds': _thredds_surface, 'nomads_filter': _nomads_surface,
                 'ecmwf': _ecmwf_surface, 'icon': _icon_surface,
                 'msc': _msc_surface}.get(md['kind'])
        if fetch is None:
            return None, f"the {md['label']} has no surface fields here"
        try:
            raw = fetch(extent)
        except Exception as e:
            msg = str(e)
            if 'does not intersect' in msg:
                return None, (f"F{FHR:03d} is beyond this cycle's posted range"
                              f"{_beyond_run_hint(msg)}")
            return None, f"the surface fetch failed: {msg}"
        if not raw or raw.get('t_k') is None:
            return None, f"the {md['label']} returned no surface fields"
        if ('td2m' in names and raw.get('dp_k') is None
                and raw.get('rh') is None):
            # _surface_to_display stands a flat 60 % in for missing moisture;
            # a dewpoint made from that placeholder would BE the chart
            return None, f"the {md['label']} posts no 2 m dewpoint or humidity"
        if 'mslp' in names and raw.get('p_pa') is None:
            return None, f"the {md['label']} posts no sea-level pressure"
        gy, gx, tf, dpf, ukt, vkt, p, _cover = _surface_to_display(raw, extent)
        tf, dpf, ukt, vkt, p = blend_surface_over(extent, (tf, dpf, ukt, vkt, p))
        sfc = {'t2m': lambda: (tf - 32.0) * 5.0 / 9.0,
               'td2m': lambda: (dpf - 32.0) * 5.0 / 9.0,
               'u10': lambda: ukt, 'v10': lambda: vkt,
               'wspd10': lambda: np.hypot(ukt, vkt), 'mslp': lambda: p}
        grids.append((gx, gy, {n: sfc[up.FIELDS[n]['key']]()
                               for n in names
                               if up.FIELDS[n]['source'] == 'sfc'}))

    if need['profile']:
        if not _profile_ok("This product's CAPE / helicity"):
            return None, None      # _profile_ok has said why
        fams = need['profile']
        stride = 2 if (wm.EXTENT[1] - wm.EXTENT[0]) > 40 else 1
        prof = wm.fetch_profile_stack(wm.EXTENT, catalog=_active_catalog(),
                                      valid_dt=VALID_DT, stride=stride,
                                      want_thermo='parcel' in fams,
                                      want_winds='kine' in fams)
        if not prof:
            return None, f"no profile stack from the {md['label']} at F{FHR:03d}"
        out = {}
        if 'parcel' in fams:
            if not wm._profile_reaches(prof, 30000.0, 'user product'):
                return None, None
            out.update(wm.compute_parcel_fields(prof['p'], prof['T'], prof['RH'],
                                                prof['Z'], prof['psfc']))
        if 'kine' in fams:
            out.update(wm.compute_kinematics(prof['p'], prof['U'], prof['V'],
                                             prof['Z'], prof['psfc'],
                                             lat=prof['lat']))
        here = {}
        for n in names:
            s = up.FIELDS[n]
            if s['source'] != 'prof':
                continue
            if s['key'] not in out:
                return None, f"the profile engine made no '{n}' ({s['desc']})"
            here[n] = out[s['key']]
        plon, plat = np.asarray(prof['lon']), np.asarray(prof['lat'])
        if plon.ndim == 1:
            plon, plat = np.meshgrid(plon, plat)
        grids.append((plon, plat, here))

    # the first group's mesh is the chart's; the rest are laid onto it
    tx, ty = grids[0][0], grids[0][1]
    for lon, lat, fields in grids:
        for n, f in fields.items():
            got[n] = _user_regrid(f, lat, lon, tx, ty)
    return got, (tx, ty)


def _user_ticks(levels, most=12):
    """Colorbar ticks: every level when there are few, an even thinning
    (ends kept) when there are many."""
    if len(levels) <= most:
        return list(levels)
    step = int(np.ceil((len(levels) - 1) / (most - 1)))
    t = list(levels[::step])
    if t[-1] != levels[-1]:
        t.append(levels[-1])
    return t


def run_user():
    """Draw one user product (fb_user_products) at the forecast hour, on the
    same scaffold, header, credit line and file naming as every chart here."""
    import fb_user_products as up
    name, rev = USER_PRODUCT or (None, None)
    rec = up.get_product(name) if name else None
    if rec is None:
        logging.error(f"There is no saved product called '{name}'. It may have "
                      f"been renamed or deleted -- check My Products.")
        return
    rec, errors, _warn = up.validate(rec)
    if errors:
        logging.error(f"'{name}' can't be drawn: " + " ".join(errors))
        return
    if rev and rev != up.revision(rec):
        logging.info(f"'{name}' has been edited since this command was "
                     f"recorded; drawing it as it is saved now.")
    names = rec['fields']
    got, grid = _user_fetch(names)
    if got is None:
        if grid:                       # grid holds the message on a miss
            logging.error(f"'{name}' needs {', '.join(names)}, but {grid}.")
        return
    try:
        val = up.evaluate(rec['formula'], got)
    except up.FormulaError as e:
        logging.error(f"'{name}': {e}")
        return
    if not np.isfinite(val).any():
        logging.error(f"'{name}' came out blank everywhere on the "
                      f"{_md()['label']} at F{FHR:03d}.")
        return
    tx, ty = grid
    levels = rec['levels']
    try:
        cmap = plt.get_cmap(rec['cmap'])
    except ValueError:
        cmap = plt.get_cmap(up.DEFAULT_CMAP)
    fig, ax, tray = _open_chart()
    pf = ax.contourf(tx, ty, val, levels=levels, cmap=cmap,
                     norm=mcolors.BoundaryNorm(levels, cmap.N, extend='both'),
                     extend='both', transform=ccrs.PlateCarree(),
                     alpha=0.88, zorder=1.6)
    label = rec['title'] + (f" ({rec['units']})" if rec['units'] else '')
    _glass_cbar(fig, ax, pf, label, ticks=_user_ticks(levels), extend='both')
    _finish_chart(fig, ax, tray, _title(rec['title']),
                  f"fcst_{MODEL}_user_{up.slug(name)}_f{FHR:03d}",
                  src_line=f"{_label()} · My Product: {rec['formula']}")


COMMANDS = {
    'wind300': run_wind300,
    'dlshear': run_dlshear,
    'wind200': run_wind200,
    'wind500': run_wind500,
    'temp500': run_temp500,
    'temp700': run_temp700,
    'temp850': run_temp850,
    'thetae850': run_thetae850,
    'thetae700': run_thetae700,
    'vort500': run_vort500,
    '500wv': run_500wv,
    '500wvup': lambda: wm.run_wv_band(8, run_500wv),
    '500wvlo': lambda: wm.run_wv_band(10, run_500wv),
    'rh925': run_rh925,
    'rh850': run_rh850,
    'rh700': run_rh700,
    'rh500': run_rh500,
    'rh300': run_rh300,
    'fronto700': run_fronto700,
    'wind850': run_wind850,
    'dew850': run_dew850,
    'mAdv850': run_mAdv850,
    'tAdv850': run_tAdv850,
    'fronto850': run_fronto850,
    'wind700': run_wind700, 'temp925': run_temp925,
    'tAdv700': run_tAdv700, 'vort700': run_vort700, 'vort850': run_vort850,
    'omega500': run_omega500, 'omega700': run_omega700,
    'omega850': run_omega850,
    'hgtanom500': run_hgtanom500, 'tanom850': run_tanom850,
    'wind925': run_wind925,
    'dew925': run_dew925,
    'tAdv925': run_tAdv925,
    'mAdv925': run_mAdv925,
    'divcon300': run_divcon300,
    'mslp': run_mslp,
    'surfrh': run_surfrh,
    'surfdew': run_surfdew,
    'apptemp': run_apptemp,
    'thickness': run_thickness,
    'pwat': run_pwat,
    'slpprecip': run_slpprecip,
    'cprecip': run_cprecip,
    'ptotal': run_ptotal,
    'p6': run_p6, 'p12': run_p12, 'p24': run_p24,
    'clouds': run_clouds,
    'sn6': run_sn6, 'sn12': run_sn12, 'sn24': run_sn24, 'sntot': run_sntot,
    'snk6': run_snk6, 'snk12': run_snk12, 'snk24': run_snk24,
    'snktot': run_snktot, 'fzra': run_fzra,
    'snod': run_snod, 'snowchg': run_snowchg,
    'gust': run_gust,
    'tmax24': run_tmax24, 'tmin24': run_tmin24, 'hgtchg500': run_hgtchg500,
    'spread500': run_spread500, 'spreadmslp': run_spreadmslp,
    'spreadt850': run_spreadt850, 'spreadqpf': run_spreadqpf,
    'probqpf05': run_probqpf05, 'probqpf1': run_probqpf1,
    'probqpf2': run_probqpf2, 'probt32': run_probt32, 'probt90': run_probt90,
    'probwind25': run_probwind25, 'probwind34': run_probwind34,
    'ensrefc': run_ensrefc, 'ensuh': run_ensuh, 'ensqpf': run_ensqpf,
    'ensgust': run_ensgust,
    **_HREF_RUNS,
    **_SREF_RUNS,
    'refc': run_refc,
    'simsat': run_simsat,
    'simwv': run_simwv,
    'vis': run_vis,
    'ceil': run_ceil,
    'dust': run_dust,
    'haboob': run_haboob,
    'smoke': run_smoke,
    'smokecol': run_smokecol,
    'refc15': run_refc15, 'gust15': run_gust15,
    'pm25': run_pm25, 'ozone': run_ozone,
    'geosdust': run_geosdust, 'geosaod': run_geosaod,
    'sbcape': run_sbcape, 'mlcape': run_mlcape,
    'mucape': run_mucape, 'ncape': run_ncape, 'dcape': run_dcape,
    'cape3': run_cape3,
    'tropo': run_tropo,
    'eshear': run_eshear, 'shear1': run_shear1, 'shear3': run_shear3,
    'shear6': run_shear6, 'shear8': run_shear8,
    'muli': run_muli,
    'scp': run_scp, 'scplm': run_scplm,
    'sigtor': run_sigtor, 'sigtorf': run_sigtorf,
    'mueshear': run_mueshear, 'mleshear': run_mleshear,
    'sbshear': run_sbshear,
}
COMMANDS.update({_k: _param_runner(_k) for _k in wm.PARAM_KINDS})


def _find_ffmpeg():
    exe = shutil.which('ffmpeg')
    if exe:
        return exe
    try:
        import imageio_ffmpeg
        return imageio_ffmpeg.get_ffmpeg_exe()
    except Exception:
        return None


def _live_frame_move(frames_dir, idx, hour, out_dir, names, run=None):
    """One rendered hour into the animation folder NOW, with its web proxy
    and its georeference sidecar, announced on a line the fan rota reads:

        ANIM_FRAME <index> <hour> <path>

    The fan rota's lane sets FB_FRAMES_LIVE, and the GUI's model page lights
    that hour's square as soon as the line arrives instead of when the whole
    piece lands minutes later — the difference between a grid
    you can start reading and a dark one (College of DuPage's fills as its
    server finishes each hour). Numbered by the hour's INDEX in the range,
    which is what the end-of-run move numbers by too when every hour yields
    one file; an hour that yielded more than one is left to that move.
    Returns the frame's path, or None when nothing was moved."""
    if len(names) != 1:
        return None
    src = os.path.join(out_dir, names[0])
    dst = os.path.join(frames_dir, f"frame_{idx:03d}.png")
    try:
        shutil.move(src, dst)
    except OSError as e:
        logging.warning(f"F{hour:03d}: could not place frame {idx} ({e})")
        return None
    fb_softfail.follow(src, dst)          # a lost layer stays marked on the frame
    # The frame's OWN sidecar, stamped with the run, before the page hears of
    # it: the one under the still's name stays in the stage until the piece
    # ends and then joins every other lap's in the day folder, where nothing
    # ties it to this fan (see fb_model_web.geo).
    try:
        import fb_model_web
        fb_model_web.adopt_sidecar(src, dst, run)
    except Exception as e:                                    # noqa: BLE001
        logging.debug(f"F{hour:03d}: no frame sidecar ({e})")
    try:
        import fb_model_web
        fb_model_web.make_proxies([dst])
    except Exception as e:                                    # noqa: BLE001
        logging.debug(f"F{hour:03d}: no web proxy ({e})")
    print(f"ANIM_FRAME {idx} {hour} {dst}", flush=True)
    return dst


def _finish_animation(frames_dir, frames, fps):
    """Encode the MP4 (when ffmpeg is available) and print the same ANIM_*
    manifest sat.py / meso_wpac.py emit, so the GUI hands the frames to its
    in-window flip-player (Play/Pause, scrub, Loop, Speed, Open MP4)."""
    mp4_path = ""
    exe = _find_ffmpeg()
    if os.environ.get("FB_NO_MP4"):
        # The fan rota's lane: its frames are browsed on the model page and
        # nothing plays a per-piece MP4, so the minute of libx264 at
        # 3600x2304 (and the 20 MB beside every dozen frames) is spent on
        # nothing. A person's own Generate keeps the encode.
        print("ANIM_MP4_NOTE skipped (FB_NO_MP4)", flush=True)
    elif not exe:
        print("ANIM_MP4_NOTE ffmpeg not found. Install ffmpeg, or: "
              "pip install imageio-ffmpeg", flush=True)
    else:
        mp4_path = os.path.join(frames_dir, "anim.mp4")
        import fb_anim
        cmd = fb_anim.mp4_command(exe, frames_dir, frames, fps, mp4_path)
        try:
            subprocess.run(cmd, check=True, capture_output=True, text=True)
        except Exception as e:
            err = (getattr(e, 'stderr', '') or str(e)).strip()[-300:]
            print(f"ANIM_MP4_NOTE ffmpeg failed: {err}", flush=True)
            mp4_path = ""
    print(f"ANIM_FRAMES_DIR {os.path.abspath(frames_dir)}")
    print(f"ANIM_FRAME_COUNT {len(frames)}")
    print(f"ANIM_FPS {fps}")
    print(f"ANIM_MP4 {mp4_path or 'NONE'}", flush=True)


# ====================================================================
# 5. ENTRY POINT
# ====================================================================
def _prs_box(extent):
    """Fetch window for a 26-level profile request: the MAP's extent plus a
    cushion, not the suite-wide CONUS BOX. Every other fetcher can afford to
    pull CONUS and crop at render time; at 26 levels x 5 variables that same
    habit is a 430 MB download for a sector map."""
    pad = 1.5
    return dict(west=max(-180.0, extent[0] - pad),
                east=min(180.0, extent[1] + pad),
                south=max(-90.0, extent[2] - pad),
                north=min(90.0, extent[3] + pad))


def _prs_filter_fetch(box):
    """One variable's whole isobaric ladder from the NOMADS grib filter, for
    the models fb_prs_profile reaches that way (the NAM 3 km nest). Surface
    pressure rides along with the first variable so it never costs a request
    of its own."""
    def fetch(grib_var, with_psfc, levels_hpa):
        params = {f'lev_{int(lev)}_mb': 'on' for lev in levels_hpa}
        params[f'var_{grib_var}'] = 'on'
        if with_psfc:
            params['var_PRES'] = 'on'
            params['lev_surface'] = 'on'
        return _nomads_grib_blob(params, FHR, box=box)
    return fetch


def _prs_cache_tag(box):
    """The grib filter crops server-side, so its cached files belong to the
    map area they were cut for — a Southeast crop must never be reused for a
    CONUS render."""
    return (f"{box['west']:.0f}_{box['east']:.0f}_"
            f"{box['south']:.0f}_{box['north']:.0f}").replace('-', 'm')


def fetch_prs_profile_stack(extent, catalog=None, valid_dt=None, stride=2,
                            want_thermo=True, want_winds=False):
    """weather_maps.fetch_profile_stack, served from the model's own
    pressure-level files instead of a THREDDS feed.

    The engines ask for the profile stack through one function, so aiming that
    function somewhere else is all it takes to give the 3 km models the same
    top-to-bottom temperature/moisture/wind ladder the GFS and NAM get. The
    THREDDS arguments (catalog, valid_dt) are accepted and ignored -- the
    cycle and forecast hour are already pinned in RUN_DT/FHR, and pinning is
    what keeps every frame of an animation on one cycle."""
    filt = _md()['kind'] == 'nomads_filter'
    box = _prs_box(extent) if filt else None
    return fb_prs_profile.fetch_profile(MODEL, RUN_DT, FHR, extent,
                                        stride=stride,
                                        want_thermo=want_thermo,
                                        want_winds=want_winds,
                                        fetcher=_prs_filter_fetch(box) if filt else None,
                                        cache_tag=_prs_cache_tag(box) if filt else '')


def _blend_upper_tier(level, _extent, dom=None):
    """The blend's 3 km UPPER-AIR tier: this engine's own nomads_filter
    fetcher, run as the RRFS on the cycle whose hour lands on VALID_DT.

    Handed to wm.UA_EXTRA_TIERS, so the laying-over and the feathering are
    wm.blend_upper_air_models' -- the same code that puts the NAM nest inside
    a world chart and ICON-EU over Europe. Nothing here knows how to blend;
    it knows how to fetch the tier."""
    with _as_tier(BLEND_TIER_MODEL, dom) as on:
        if not on:
            return None
        try:
            return fetch_nomads_upper(level)
        except Exception as e:                                # noqa: BLE001
            logging.warning(f"Blend: no {_tier_name(BLEND_TIER_MODEL, dom)} "
                            f"{int(level / 100)} mb for this hour ({e}); the "
                            f"base carries this level.")
            return None


def _fan_dynamic_tropopause(grid_x, grid_y, valid_dt=None):
    """The jet classes' 2 PVU theta for a fan frame (wm.fetch_dynamic_
    tropopause): the GFS's own at the frame's valid time -- every hour of a
    GFS fan, and another model's frame only to wm.DT_BORROW_MAX_LEAD_H,
    past which that model's classes run on the thermal proxy."""
    if MODEL != 'gfs' and FHR > wm.DT_BORROW_MAX_LEAD_H:
        logging.info(f"2 PVU tropopause: {_md()['label']} F{FHR:03d} is past "
                     f"the {wm.DT_BORROW_MAX_LEAD_H} h the GFS's may stand "
                     f"in for another model -- jet classes on the thermal "
                     f"proxy")
        return None
    return wm.fetch_dynamic_tropopause_theta(grid_x, grid_y,
                                             valid_dt=VALID_DT or valid_dt)


def _apply_model_patches():
    """Aim the wm engine's data source at the active forecast model.
    Everything else (CONUS extent, cities, interstates, styling) stays at
    weather_maps.py defaults."""
    wm.fetch_dynamic_tropopause = _fan_dynamic_tropopause
    wm.fetch_upper_air_model = {
        'thredds': fetch_thredds_upper,
        'nomads_filter': fetch_nomads_upper,
        'ecmwf': fetch_ecmwf_upper,
        'icon': fetch_icon_upper_fcst,
        'msc': fetch_msc_upper,
        'ukmo': fetch_ukmo_upper,
    }[_md()['kind']]
    # Models with no usable isobaric feed -- the HRRR's THREDDS subset is
    # five levels deep, the NAM nest has no THREDDS collection at all -- read
    # their profile stack from the model's own pressure-level files instead.
    # The registry flag is what turns it on, so a future model gets the same
    # treatment by adding one key.
    if _md().get('prs_profile') and fb_prs_profile.supports(MODEL):
        wm.fetch_profile_stack = fetch_prs_profile_stack
    if _md().get('cat') is None:
        # No NCSS collection at all (the NAM 3 km nest): the layer-CAPE probe
        # generate_cape_map opens with can only fail, and its failure reads in
        # the log like a data outage rather than a by-design gap. Answer it
        # with a clean 'nothing here' so SB/MU/ML fall through to the parcel
        # engine on the pressure-level stack instead.
        wm.fetch_cape_layers = lambda *a, **k: None
    wm._UA_BASE_TAG = _md()['label']    # log/source lines name the real model
    # THE BLEND'S UPPER-AIR TIER. One entry, and wm does the rest: the tier is
    # interpolated to the display mesh, its coverage eroded inward to drop the
    # domain's edge ring, and the seam feathered into the base -- which is the
    # whole reason the blend exists rather than "pick the RRFS". The tag names
    # what is on screen, and wm swaps it into the title where the base model's
    # name was.
    # One entry per grid of the tier in this frame -- four on the overview.
    wm.UA_EXTRA_TIERS = tuple(
        (functools.partial(_blend_upper_tier, dom=d),
         f"{MODELS[BLEND_TIER_MODEL]['label']}/{_md()['label']}")
        for d in _tier_domains()) if blend_tier() else ()
    # Forecast charts are SINGLE-model by contract (the header says so).
    # Because fetch_upper_air_model is no longer the engine's native RAP
    # fetch, blend_upper_air_models would otherwise take its OCONUS-adapter
    # branch and blend an ICON tier — valid at wall-clock NOW, since
    # wm._ICON_VALID_DT is never set here — over every upper-air chart at
    # every forecast hour. Analysis-time data inside an F-hour chart is
    # contamination, not detail: blend off.
    wm._ICON_BLEND = False
    # Real GOES imagery is an observation; at forecast valid times the 500wv
    # product must use the engine's RH-simulated water-vapor fallback. The
    # pipeline tries the composite/single-bird fetchers FIRST, so those must
    # be disabled too — patching fetch_goes_ch9 alone still put live
    # satellite behind forecast-hour vorticity.
    wm.fetch_goes_ch9 = lambda: (None, None)
    wm.fetch_composite_wv = lambda *a, **k: None
    wm.fetch_goes_wv_single = lambda *a, **k: None


def _resolve_run(command=None, need_fhr=0, first_fhr=None):
    kind = _md()['kind']
    if RUN_PIN is not None:
        _apply_run_pin(command, need_fhr)
    elif kind == 'thredds':
        _thredds_resolve_run(command, need_fhr)
    elif kind == 'icon':
        _icon_resolve_run()
    elif kind == 'msc':
        _msc_resolve_run(need_fhr)
    elif kind == 'ukmo':
        _ukmo_resolve_run(need_fhr)
    elif kind == 'nomads_filter':
        _nomads_resolve_run(need_fhr, first_fhr=first_fhr)
    else:
        _ecmwf_resolve_run()
    if RUN_DT is not None:
        logging.info(f"Using the {_md()['label']} run from "
                     f"{RUN_DT:%Y-%m-%d %HZ}. This model posts a forecast "
                     f"{_md()['step_note']}.")


# Commands the HRRR path serves from NOMADS wrfsfc files (which reach F48 on
# 00/06/12/18z cycles) rather than the THREDDS NOAAPort feed (F18 on EVERY
# cycle). Everything else on hrrr is THREDDS-fed and stops at F18.
_HRRR_NOMADS_CMDS = {'simsat', 'simwv', 'smoke', 'smokecol', 'refc',
                     'slpprecip', 'ptotal', 'p6', 'p12', 'p24', 'vis',
                     'ceil', 'gust'}

# ...and the subset of those that touch NO THREDDS data at any hour, so they
# can be drawn from a cycle UCAR hasn't relayed yet (_hrrr_nomads_latest).
# The fill, the isobars and the wind arrows all come out of the same wrfsfc
# file, and no engine call is handed a catalog.
#
# slpprecip is deliberately NOT here: its 1000-500 thickness dashes come off
# the THREDDS isobaric feed, and running a cycle ahead of that feed would
# either drop the lines or draw the previous run's. The profile family is out
# for the same reason — it reaches the wrfprs files through the wm engines,
# which are handed _active_catalog() for their own overlays.
_HRRR_WRFSFC_ONLY_CMDS = _HRRR_NOMADS_CMDS - {'slpprecip'}


def _hrrr_nomads_only(command):
    """True when THIS request can run a cycle ahead of the UCAR relay."""
    return MODEL == 'hrrr' and command in _HRRR_WRFSFC_ONLY_CMDS


def _hrrr_off_thredds(command):
    """True for HRRR products that never touch the F18-capped THREDDS feed,
    so they inherit the CYCLE's real horizon (F48 on 00/06/12/18Z) instead.
    Two families: the NOMADS wrfsfc products above, and everything reading
    the profile stack out of the wrfprs files — which is every parcel/
    composite product plus the shallow shear layers, since generate_shear_map
    builds all five depths off that one stack."""
    return (command in _HRRR_NOMADS_CMDS
            or command in _PROFILE_CMDS
            or command in ('shear1', 'shear3'))


def _feed_step(h):
    """The model's POSTING cadence (hours between records) at hour h."""
    if MODEL == 'gfs':
        # 3-hourly to F384. UCAR's 0.25 deg collection once went 12-hourly
        # past F240, and snapping to that ladder now throws away three
        # hours in four that the feed carries: time1 on the 2026-09-16 18Z
        # run is 129 points, 0-384 h at 3 h. Under the Blend's tier the
        # hours between are NOMADS's (GFS_HOURLY).
        return 1 if _gfs_hourly_hour(h) else 3
    if MODEL == 'nam':
        return 1 if h <= 36 else 3
    if MODEL == 'nbm':
        return 1 if h <= 36 else 3 if h <= 192 else 6
    if MODEL == 'icon':
        return 1 if h <= 78 else 3
    if MODEL == 'ukmo':
        return _ukmo_bucket(h + 1)          # 1 to F054, 3 to F144, then 6
    if MODEL == 'gefs':
        return 3 if h <= 240 else 6
    if MODEL == 'href':
        # hourly, but a 3/6/12/24-h window is posted only on its own cadence
        return _HREF_CADENCE.get(COMMAND, 1)
    return int(_md().get('step_h') or 1)  # aigfs 6; hrrr / nam3k / rrfs hourly


def _preflight_hours(hours, command):
    """Snap the requested hours onto what the ACTIVE model's feed actually
    posts, and clamp them to the ACTIVE cycle's real horizon — ONCE, up
    front. Off-cadence hours would otherwise be silently snapped by the
    server while titles/filenames keep the requested hour, and beyond-horizon
    hours would burn one doomed request (x3 retries) per frame. Returns the
    cleaned sorted list (possibly empty; caller explains and exits)."""
    if command == 'runs':
        return hours
    if _md()['kind'] == 'ecmwf':
        snapped = sorted({_snap_ecmwf(h) for h in hours})
    else:
        # ...and never below the model's first posted hour: the NBM and the
        # HREF post no F000 file at all, so hour 0 is hour 1 there.
        first = int(_md().get('first_fhr', 0) or 0)
        snapped = sorted({max(first, min(int(round(h / float(_feed_step(h))))
                                         * _feed_step(h), _md()['max_fhr']))
                          for h in hours})
    if snapped != list(hours):
        logging.info(f"{_md()['label']} doesn't post every hour, so the "
                     f"forecast hours were moved to the nearest ones it does "
                     f"have: "
                     + ", ".join(f"hour {h}" for h in snapped) + ".")
    hours = snapped

    if MODEL == 'hrrr':
        horizon = (_cycle_max_fhr() if _hrrr_off_thredds(command)
                   else int(_md().get('thredds_max_fhr', _md()['max_fhr'])))
        dropped = [h for h in hours if h > horizon]
        if dropped:
            if horizon == 18 and not _hrrr_off_thredds(command):
                why = ("this HRRR product only goes out to hour 18, on every "
                       "run. (Rain/snow totals, simulated reflectivity and "
                       "satellite, smoke and the severe-weather parameters "
                       "reach hour 48, but only on the 00Z, 06Z, 12Z and 18Z "
                       "runs.)")
            else:
                why = (f"the {RUN_DT:%HZ} run only goes out to hour "
                       f"{horizon} — the 00Z, 06Z, 12Z and 18Z runs are the "
                       f"ones that reach hour 48."
                       if RUN_DT is not None else
                       f"this run only goes out to hour {horizon}.")
            logging.warning("Skipping "
                            + ", ".join(f"hour {h}" for h in dropped)
                            + f": {why}")
            hours = [h for h in hours if h <= horizon]
    return hours


def _reachable_max(command):
    """The furthest forecast hour this model/cycle/product can actually
    serve — the same ceiling _preflight_hours() trims to. Used to tell the
    user what to ask for instead, rather than just that they asked wrong."""
    if MODEL == 'hrrr':
        return (_cycle_max_fhr() if _hrrr_off_thredds(command)
                else int(_md().get('thredds_max_fhr', _md()['max_fhr'])))
    return _cycle_max_fhr()


def _explain_no_hours(command):
    """Plain-language version of the empty-preflight exit: say what the run
    actually reaches and what to ask for, not just that nothing was left."""
    ceiling = _reachable_max(command)
    logging.error(f"Nothing to make: the forecast hours you asked for are "
                  f"past the end of this {_md()['label']} run, which goes "
                  f"out to hour {ceiling}. Pick a forecast hour of {ceiling} "
                  f"or less and run it again.")


# Every overlay flag that has to survive the 'all' fan-out, in one place.
#
# WHY THIS IS A FUNCTION AND NOT FOUR LINES INSIDE child_cmd. 'all' has two
# code paths: --jobs 1 renders in-process, where the module globals these
# flags set are simply still there, and the default fans out one SUBPROCESS
# per product, where a child starts from a fresh import with every DRAW_*
# back at its default. So an overlay flag that child_cmd forgets to forward
# works with --jobs 1 and silently does nothing with the default -- accepted,
# nothing drawn, nothing warned, exit 0. That is exactly what happened to
# --boxology and --temp-stamps: both were honored by the products they name
# (--boxology by `thickness`, which calls wm.run_thickness_pipeline; and
# --temp-stamps by `mslp` and by every temperature level through
# wm.run_upper_air_pipeline) and both vanished out of `all`.
#
# The list is deliberately ALL overlay flags rather than the ones each child
# happens to use. A product that ignores a flag ignores it for free, and the
# alternative -- a per-product table of which flags matter -- is the thing
# that rots the next time a flag grows a second product, which is how this
# bug got here.
#
# NOT here on purpose: --animate/--fps (main() refuses --animate with 'all'
# out loud, which is the right pattern), --jobs (the parent owns the pool),
# and --no-fronts/--no-roads (explicit spellings of the default; see
# weather_maps' note on keeping them as no-ops).
def _child_overlay_flags(args):
    """The --sector/overlay flags to hand each 'all' child subprocess."""
    out = []
    if getattr(args, 'sector', None):
        out += ['--sector', args.sector]
    if DRAW_FRONTS:
        out += ['--fronts']
    if wm.SHOW_ROADS:
        out += ['--roads']
    if getattr(wm, 'DRAW_BOXOLOGY', False):
        out += ['--boxology']
    # The one NEGATIVE flag that is forwarded, because it is the one that is
    # not a spelling of the default: a child starts with the origin layers ON
    # (main() below), so dropping this would hand `all --no-origin` the
    # layers it was told to leave off.
    if not getattr(wm, 'DRAW_ORIGIN', False):
        out += ['--no-origin']
    if getattr(wm, 'DRAW_TEMP_STAMPS', False):
        out += ['--temp-stamps']
    # THE BLEND IS A FLAG LIKE ANY OTHER HERE. Dropped, an `all --blend` run
    # would draw its whole catalog off the bare base and call it the blend --
    # right with --jobs 1 and silently wrong without it, which is the exact
    # bug test_boxfcst was written for.
    if BLEND:
        out += ['--blend']
    return out


def main(argv=None):
    global MODEL, FHR, VALID_DT
    # Undo any regional adapter that re-pointed the shared engine earlier in
    # this process -- the map window runs CONUS forecasts in the same process
    # as the OCONUS tabs, and this suite sets only the hooks it needs, so an
    # Atlantic run's cyan coastlines and GFS-for-RAP swap used to survive into
    # a CONUS forecast chart. See weather_maps.reset_engine.
    wm.reset_engine()
    # Hour 0 here is the run's own F000 -- a forecast frame like the rest of
    # its fan -- where a regional adapter's hour 0 is an analysis. The minimal
    # header's FHxxx reads this (see weather_maps.FORECAST_F000).
    wm.FORECAST_F000 = True
    # ...and every product of this run says WHICH CYCLE it came out of, beside
    # the hour and the valid time, instead of the one product that remembered
    # to stamp it (see weather_maps.RUN_STAMP_HOOK). Installed here in main()
    # for the same reason DRAW_US_ROADS is: a module that merely imports us for
    # the model tables must not end up stamping a CONUS forecast run on its own
    # analysis charts.
    wm.RUN_STAMP_HOOK = _run_stamp_text
    # ...and the credit a model's license asks for on every image drawn from
    # it (the UKMET's CC BY-SA 4.0), on the upper-air charts wm draws too.
    wm.CREDIT_HOOK = lambda: _md().get('credit')
    # This suite is CONUS-only, so give every chart the same US Interstate net
    # the CONUS analysis maps carry. Set here in main() (the entry point when
    # forecast_maps is run as a subprocess) rather than at module scope, so it
    # does NOT leak into modules that merely import us for the engine
    # (antarctica_forecast_maps, gefs_severe -> severe_outlook, which draws its
    # own roads). Drawn through wm._draw_geo_features for every product.
    wm.DRAW_US_ROADS = True
    parser = argparse.ArgumentParser(
        description="FROSTBYTE CONUS Forecast Charts (multi-model)")

    common = argparse.ArgumentParser(add_help=False)
    common.add_argument('--model', default='gfs', metavar='NAME',
                        help="forecast model: " + ", ".join(
                            f"{k} ({v['label']}, to F{v['max_fhr']:03d})"
                            for k, v in MODELS.items()))
    common.add_argument('--blend', action='store_true',
                        help="draw the FrostByte Blend: the base model with "
                             "the RRFS 3 km laid over it wherever it reaches "
                             "and feathered at its domain edge, instead of "
                             "one model alone. Use with --model gfs. The "
                             "blend goes only as far as the RRFS does (hour "
                             "60); past that, and for the products the RRFS "
                             "cannot build, the frame is the base and the "
                             "title says so.")
    common.add_argument('--fhr', default='24', metavar='SPEC',
                        help="forecast hour(s): '24', '0,24,48', or "
                             "'0-120/24' (range step defaults to 6). "
                             "Clamped to the model's max hour.")
    common.add_argument('--fhr-unit', dest='fhr_unit', default='h',
                        choices=('h', 'min'),
                        help="what the numbers after --fhr count. 'min' is "
                             "for the HRRR's 15-minute charts (refc15, "
                             "gust15): --fhr 15-180/15 is twelve frames.")
    common.add_argument('--run', default='latest', metavar='YYYYMMDDHH',
                        help="pin a specific model cycle instead of the "
                             "newest one (e.g. 2026071518; hourly cycles "
                             "for hrrr). 'latest' (default) keeps the "
                             "current auto-resolve. `runs` lists what each "
                             "model has posted.")
    common.add_argument('--sector',
                        choices=sorted(set(wm.SPC_SECTORS)
                                       | set(US_OCONUS_SECTORS)
                                       | set(WORLD_SECTORS)),
                        default=None, metavar='KEY',
                        help='sector zoom. The SPC mesoscale sectors (same '
                             'keys as the analysis engine): ' +
                             ', '.join(f"{k}={v[0]}" for k, v in
                                       sorted(wm.SPC_SECTORS.items()))
                             + '. And the United States outside the CONUS '
                               'box, for the models that reach it: ' +
                             ', '.join(f"{k}={v['label']}" for k, v in
                                       sorted(US_OCONUS_SECTORS.items()))
                             + '. And the rest of the world, for the global '
                               'models: ' +
                             ', '.join(f"{k}={v['label']}" for k, v in
                                       sorted(WORLD_SECTORS.items())))
    common.add_argument('--jobs', default='0', metavar='N',
                        help="'all' only: products rendered in parallel "
                             "(each in its own subprocess, cycle pinned so "
                             "they all plot the same run). 0 = auto "
                             "(min(4, cores)); 1 = the old serial loop.")

    common.add_argument('--animate', action='store_true',
                        help="render the --fhr range as animation frames and "
                             "emit the ANIM_* manifest for the GUI flip-player "
                             "(also encodes an MP4 when ffmpeg is available)")
    common.add_argument('--fps', default='8', metavar='N',
                        help="animation playback rate (with --animate)")
    common.add_argument('--fronts', action='store_true',
                        help="overlay SYNTHESIZED surface fronts on the mslp "
                             "product (located from 850 hPa theta-e, classified "
                             "by thermal advection). Experimental: strong "
                             "warm-season moisture boundaries (e.g. the SW "
                             "monsoon edge) can read as fronts in theta-e.")
    common.add_argument('--no-fronts', action='store_true',
                        help=argparse.SUPPRESS)   # legacy no-op (off is default)
    common.add_argument('--roads', action='store_true',
                        help='draw the road overlay (OFF by default on every '
                             'map and region)')
    common.add_argument('--no-roads', action='store_true',
                        help='skip the road overlay (US Interstates and the '
                             'international major-highway net)')
    common.add_argument('--boxology', action='store_true',
                        help='thickness and slpprecip charts: shade the boxes '
                             'the isobars and thickness lines cut the map into '
                             '-- red warm, blue cold, deeper as a box '
                             'tightens. thickness shades them anyway unless '
                             '--no-origin, so this is slpprecip\'s switch; '
                             'ignored elsewhere. On '
                             'a forecast hour this diagnoses the MODEL\'s own '
                             'advection, not an independent forecast.')
    common.add_argument('--no-origin', action='store_true',
                        help='thickness chart only: leave off the Air-Mass '
                             'Origin layers (12 h boxology back-trajectories '
                             'and Bergeron air-mass codes, with the boxes '
                             'they integrate), which it carries by default '
                             'at every forecast hour. They read the MODEL\'s '
                             'own isobars and thickness lines, so they '
                             'diagnose its forecast and add none of their '
                             'own. Ignored by every other product.')
    common.add_argument('--temp-stamps', action='store_true',
                        help='temperature products only (surface analysis, '
                             '850/700/500 hPa temperature): print the value on '
                             'a lat/lon lattice over the fill (OFF by default; '
                             'ignored by every other product)')

    sub = parser.add_subparsers(dest='command', required=True, help='Map type target')
    for name, help_text in [
        ('mslp', 'Surface MSLP / temperature / winds forecast'),
        ('surfrh', 'Surface 2 m relative humidity'),
        ('surfdew', 'Surface 2 m dewpoint'),
        ('apptemp', 'Wind chill / heat index'),
        ('wind300', '300 hPa wind + jet axes'),
        ('wind200', '200 hPa wind + jet axes'),
        ('wind500', '500 hPa wind speed'),
        ('temp500', '500 hPa temperature'),
        ('temp700', '700 hPa temperature'),
        ('temp850', '850 hPa temperature'),
        ('thetae850', '850 hPa theta-e'),
        ('thetae700', '700 hPa theta-e'),
        ('500wv', '500mb vorticity over simulated WV'),
        ('500wvup', '500mb vorticity over simulated upper-level WV (300 mb RH)'),
        ('500wvlo', '500mb vorticity over simulated low-level WV (700 mb RH)'),
        ('thickness', 'MSLP & 1000-500 hPa thickness'),
        ('dlshear', '200-850 hPa deep-layer shear (tropical cyclone favorability)'),
        ('vort500', '500 hPa relative vorticity'),
        ('rh925', '925 hPa relative humidity'),
        ('rh850', '850 hPa relative humidity'),
        ('rh700', '700 hPa relative humidity'),
        ('rh500', '500 hPa relative humidity'),
        ('rh300', '300 hPa relative humidity'),
        ('fronto700', '700 hPa frontogenesis'),
        ('wind850', '850 hPa wind speed'),
        ('dew850', '850 hPa dewpoint'),
        ('mAdv850', '850 hPa moisture advection'),
        ('tAdv850', '850 hPa temperature advection'),
        ('fronto850', '850 hPa frontogenesis'),
        ('wind700', '700 hPa wind speed'),
        ('temp925', '925 hPa temperature'),
        ('tAdv700', '700 hPa temperature advection'),
        ('vort700', '700 hPa relative vorticity'),
        ('vort850', '850 hPa relative vorticity'),
        ('hgtanom500', '500 hPa height anomaly vs 1991-2020'),
        ('tanom850', '850 hPa temperature anomaly vs 1991-2020'),
        ('omega500', '500 hPa vertical velocity (gfs/nam/hrrr)'),
        ('omega700', '700 hPa vertical velocity (gfs/nam/hrrr)'),
        ('omega850', '850 hPa vertical velocity (gfs/nam/hrrr)'),
        ('wind925', '925 hPa wind speed'),
        ('dew925', '925 hPa dewpoint'),
        ('tAdv925', '925 hPa temperature advection'),
        ('mAdv925', '925 hPa moisture advection'),
        ('divcon300', '300 hPa divergence/convergence'),
        ('pwat', 'Total precipitable water (entire column)'),
        ('slpprecip', 'MSLP, 1000-500 thickness & latest-step precip'),
        ('cprecip', 'Convective precip & MSLP (models that parameterize convection)'),
        ('ptotal', 'Total precip accumulation, F000 to F'),
        ('sn6', '6-h snowfall, 10:1 (gfs/nam/hrrr)'),
        ('sn12', '12-h snowfall, 10:1 (gfs/nam/hrrr)'),
        ('sn24', '24-h snowfall, 10:1 (gfs/nam/hrrr)'),
        ('sntot', 'Total snowfall, 10:1, F000 to F (gfs/nam/hrrr)'),
        ('snk6', '6-h snowfall, Kuchera ratio (gfs/nam/hrrr)'),
        ('snk12', '12-h snowfall, Kuchera ratio (gfs/nam/hrrr)'),
        ('snk24', '24-h snowfall, Kuchera ratio (gfs/nam/hrrr)'),
        ('snktot', 'Total snowfall, Kuchera ratio, F000 to F'),
        ('fzra', 'Total freezing rain QPF, F000 to F (gfs/nam/hrrr)'),
        ('snod', 'Snow depth (gfs/nam/hrrr)'),
        ('gust', '10 m wind gusts (gfs/hrrr/nam3k)'),
        ('tmax24', '2 m 24-h max temperature ending at F (gfs/nam/hrrr)'),
        ('tmin24', '2 m 24-h min temperature ending at F (gfs/nam/hrrr)'),
        ('hgtchg500', '500 hPa 12-h height change ending at F'),
        ('ensrefc', 'Reflectivity >= 40 dBZ member paintball (rrfsens)'),
        ('ensuh', '2-5 km updraft helicity >= 75 member paintball (rrfsens)'),
        ('ensqpf', 'Ensemble-mean QPF with the wettest member (rrfsens)'),
        ('ensgust', 'Max 10 m gust of any member (rrfsens)'),
        *((_c, f'HREF {_row[4]} (href)') for _c, _row in _HREF_FIELDS.items()),
        *((_c, f'HREF probability: {_row[5]} (href)')
          for _c, _row in _HREF_PROB.items()),
        *((_c, f'SREF {_row[4]} (sref)') for _c, _row in _SREF_FIELDS.items()),
        *((_c, f'SREF probability: {_row[4]} (sref)')
          for _c, _row in _SREF_PROB.items()),
        ('spread500', '500 hPa height ensemble mean + spread (gefs/geps/'
                      'aigefs/ecens/aifsens)'),
        ('spreadmslp', 'MSLP ensemble mean + spread (same ensembles)'),
        ('spreadt850', '850 hPa temperature ensemble mean + spread (same '
                       'ensembles)'),
        ('spreadqpf', '24-h QPF ensemble mean + spread ending at F '
                      '(ecens/aifsens)'),
        ('probqpf05', 'Probability of 24-h QPF >= 0.5 in (ecens/aifsens)'),
        ('probqpf1', 'Probability of 24-h QPF >= 1 in (ecens/aifsens)'),
        ('probqpf2', 'Probability of 24-h QPF >= 2 in (ecens/aifsens)'),
        ('probt32', 'Probability of 2 m temperature <= 32 F (ecens/aifsens)'),
        ('probt90', 'Probability of 2 m temperature >= 90 F (ecens/aifsens)'),
        ('probwind25', 'Probability of 10 m wind >= 25 kt (ecens/aifsens)'),
        ('probwind34', 'Probability of 10 m wind >= 34 kt (ecens/aifsens)'),
        ('snowchg', 'Total snowfall as snow-depth gain since F000'),
        ('p6', '6-h precip accumulation ending at F'),
        ('p12', '12-h precip accumulation ending at F'),
        ('p24', '24-h precip accumulation ending at F'),
        ('clouds', 'Average total cloud cover'),
        ('refc', 'Simulated composite reflectivity + 10 m wind (hrrr/nam3k only)'),
        ('simsat', 'Simulated IR satellite (hrrr/nam3k only)'),
        ('simwv', 'Simulated mid-level water vapor (hrrr only)'),
        ('vis', 'Surface visibility & flight category / fog (not the Canadian '
                'or ICON models, ECMWF, the AI models or the GEFS mean)'),
        ('ceil', 'Cloud ceiling & flight category ('
                 + '/'.join(_CEIL_MODELS) + ' only)'),
        ('dust', 'Dust / blowing-dust potential (gust + dryness gates)'),
        ('haboob', 'Haboob potential (dust gate near simulated storm cells; not ecmwf)'),
        ('smoke', 'HRRR-Smoke near-surface smoke (MASSDEN 8 m; hrrr only)'),
        ('smokecol', 'HRRR-Smoke vertically integrated smoke (COLMD; hrrr only)'),
        ('refc15', 'HRRR 15-minute simulated reflectivity, four panels to the hour (hrrr only, F01-F18)'),
        ('gust15', 'HRRR 15-minute surface gusts, four panels to the hour (hrrr only, F01-F18)'),
        ('pm25', "NOAA air-quality model hourly PM2.5, by the frame's valid time (any model; 72 h)"),
        ('ozone', "NOAA air-quality model hourly ozone, by the frame's valid time (any model; 72 h)"),
        ('geosdust', "NASA GEOS dust tracer: surface concentration, by the frame's valid time (any model; 240 h)"),
        ('geosaod', "NASA GEOS dust tracer: optical depth, by the frame's valid time (any model; 240 h)"),
        ('runs', "List the model's available cycles (for the GUI run picker)"),
        ('sbcape', 'Surface-based CAPE & CIN'),
        ('mlcape', 'Mixed-layer CAPE & CIN'),
        ('mucape', 'Most-unstable CAPE & CIN'),
        ('ncape', 'Normalized CAPE (gfs/nam/hrrr/nam3k)'),
        ('dcape', 'Downdraft CAPE (gfs/nam/hrrr/nam3k)'),
        ('cape3', '0-3 km ML CAPE / 3CAPE (gfs/nam/hrrr/nam3k)'),
        ('tropo', 'Tropospheric ducting — VHF/UHF radio propagation (gfs/nam/hrrr/nam3k)'),
        ('eshear', 'Effective bulk shear (gfs/nam/hrrr/nam3k)'),
        ('shear1', 'Sfc-1 km bulk shear'),
        ('shear3', 'Sfc-3 km bulk shear'),
        ('shear6', 'Sfc-6 km bulk shear (gfs/nam/hrrr/nam3k)'),
        ('shear8', 'Sfc-8 km bulk shear (gfs/nam/hrrr/nam3k)'),
        ('muli', 'MU Lifted Index + 850/500 mb winds (gfs/nam/hrrr/nam3k)'),
        ('scp', 'Supercell Composite, right-mover (gfs/nam/hrrr/nam3k)'),
        ('scplm', 'Supercell Composite, left-mover (gfs/nam/hrrr/nam3k)'),
        ('sigtor', 'Significant Tornado, effective layer (gfs/nam/hrrr/nam3k)'),
        ('sigtorf', 'Significant Tornado, fixed layer (gfs/nam/hrrr/nam3k)'),
        ('mueshear', 'MUCAPE + effective bulk shear barbs (gfs/nam/hrrr/nam3k)'),
        ('mleshear', 'ML CAPE + effective bulk shear barbs (gfs/nam/hrrr/nam3k)'),
        ('sbshear', 'SBCAPE + sfc-6 km bulk shear barbs (gfs/nam/hrrr/nam3k)'),
        ('all', 'Generate every product above'),
    ] + [(_k, wm._PARAM_TITLES[_k] + ' (gfs/nam/hrrr/nam3k)')
         for _k in wm.PARAM_KINDS]:
        sub.add_parser(name, help=help_text, parents=[common])
    # A user product (fb_user_products) is named, not listed: its recipe is
    # read from recipes.json when it is drawn. --user-rev is the definition's
    # fingerprint, carried so a frame key changes when the recipe does.
    user_p = sub.add_parser('user', parents=[common],
                            help='A saved My Products formula chart')
    user_p.add_argument('--user-product', dest='user_product', required=True,
                        metavar='NAME', help='the saved product to draw')
    user_p.add_argument('--user-rev', dest='user_rev', default='',
                        metavar='REV', help=argparse.SUPPRESS)

    # argv is None on the command line and a list from the GUI's
    # interactive hook, so both paths dispatch through this one parser.
    args = parser.parse_args(list(argv) if argv is not None else None)

    global DRAW_FRONTS
    DRAW_FRONTS = (bool(getattr(args, 'fronts', False))
                   and not getattr(args, 'no_fronts', False))

    wm.SHOW_ROADS = (bool(getattr(args, 'roads', False))
                     and not getattr(args, 'no_roads', False))
    wm.DRAW_BOXOLOGY = bool(getattr(args, 'boxology', False))
    # The thickness chart carries AIR-MASS ORIGIN's layers at every forecast
    # hour by default, as the analysis does (see weather_maps.DRAW_ORIGIN).
    wm.DRAW_ORIGIN = not getattr(args, 'no_origin', False)
    wm.DRAW_TEMP_STAMPS = bool(getattr(args, 'temp_stamps', False))

    global BLEND, COMMAND, USER_PRODUCT
    COMMAND = args.command
    USER_PRODUCT = ((args.user_product, getattr(args, 'user_rev', '') or '')
                    if args.command == 'user' else None)
    BLEND = bool(getattr(args, 'blend', False))
    MODEL = str(args.model).lower().strip()
    if BLEND and COMMAND in _BLEND_TIER_ALONE and MODEL != BLEND_TIER_MODEL:
        logging.info(f"Blend: the {MODELS[MODEL]['label']} has no honest "
                     f"'{COMMAND}' to lay the tier over, so this product is "
                     f"the {MODELS[BLEND_TIER_MODEL]['label']} alone.")
        MODEL, BLEND = BLEND_TIER_MODEL, False
    if BLEND and MODEL == BLEND_TIER_MODEL:
        # --model rrfs --blend is a contradiction: the tier cannot be laid
        # over itself. Read as "the blend", which is what was meant.
        logging.info("--blend with --model rrfs: the RRFS is the blend's "
                     "TIER, so the base is the GFS.")
        MODEL = 'gfs'
    if MODEL not in MODELS:
        logging.error(f"Unknown model '{MODEL}'. Valid: {', '.join(MODELS)}")
        sys.exit(2)
    if _md().get('ens_only') and args.command not in (_ENS_ONLY_CMDS
                                                     | {'runs'}):
        logging.error(f"The {_md()['label']} is five storm-scale runs, and "
                      f"this suite draws them TOGETHER (the Ensemble group: "
                      f"paintballs, QPF mean and max, max gust). For "
                      f"'{args.command}' from one run, switch the model to "
                      f"RRFS.")
        sys.exit(1)
    if _md().get('href_only') and args.command not in (_HREF_CMDS | {'runs'}):
        logging.error(f"The {_md()['label']} is drawn from NCEP's own "
                      f"ensemble products \u2014 its mean, probability-matched "
                      f"means and probabilities (the HREF group). For "
                      f"'{args.command}' from one run, switch the model to "
                      f"HRRR, RRFS or NAM 3 km.")
        sys.exit(1)
    if _md().get('sref_only') and args.command not in (_SREF_CMDS
                                                      | set(_SPREAD)
                                                      | {'runs'}):
        logging.error(f"The {_md()['label']} is drawn from NCEP's own "
                      f"ensemble products \u2014 its mean, member maximum, "
                      f"spread and probabilities (the SREF group, and the "
                      f"Ensemble group's mean-and-spread charts). For "
                      f"'{args.command}' from one run, switch the model to "
                      f"NAM, RDPS or GFS.")
        sys.exit(1)
    if _md().get('ens_system') and args.command not in (_ECENS_CMDS
                                                       | {'runs'}):
        det = 'ECMWF AIFS' if MODEL == 'aifsens' else 'ECMWF'
        logging.error(f"The {_md()['label']} is its members, read one at a "
                      f"time, and this suite draws them as ENSEMBLE charts: "
                      f"mean & spread (500 mb, MSLP, 850 mb, 24-h QPF) and "
                      f"the probability charts. For '{args.command}' from "
                      f"one run, switch the model to {det}.")
        sys.exit(1)
    if _md()['kind'] == 'ecmwf':
        # IFS or AIFS: the reader is told once, and keys its cache by it
        import fb_ecmwf_open
        fb_ecmwf_open.set_product(_md().get('product', 'ifs'))

    # The sector: mutate the wm engine's EXTENT/title/filename state exactly
    # like the analysis CLI does — every product here reads wm.EXTENT at call
    # time, so the zoom applies across the whole suite. BEFORE `runs`,
    # because an OCONUS sector picks the RRFS domain and `runs` probes the
    # domain's own files to say which cycles are posted.
    if getattr(args, 'sector', None):
        if not _apply_sector(args.sector):
            sys.exit(1)

    if args.command == 'runs':
        # Cycle listing for the GUI's run picker (and humans): no product
        # dispatch, no run resolve — just probe and print RUN lines.
        try:
            list_runs()
        except Exception as e:
            logging.error(f"Couldn't get the list of {_md()['label']} runs from the server: {e}")
            sys.exit(1)
        return

    global RUN_PIN
    run_spec = str(getattr(args, 'run', 'latest') or 'latest').strip().lower()
    if run_spec not in ('', 'latest'):
        try:
            RUN_PIN = datetime.strptime(run_spec, '%Y%m%d%H').replace(
                tzinfo=timezone.utc)
        except ValueError:
            logging.error(f"--run needs a date and hour like 2026072812 (got '{run_spec}').")
            sys.exit(2)

    global FHR_UNIT
    FHR_UNIT = str(getattr(args, 'fhr_unit', 'h') or 'h')
    by_minute = FHR_UNIT == 'min'
    if by_minute and (args.command not in _SUBH or MODEL != 'hrrr'):
        logging.error("--fhr-unit min is for the HRRR's 15-minute charts "
                      f"({', '.join(sorted(_SUBH))}, --model hrrr): they are "
                      "the only fields here posted between the hours.")
        sys.exit(2)
    # THE BLEND GOES ONLY AS FAR AS ITS SHORTEST MODEL (Evan, 2026-09-19).
    # The base would happily run to hour 384; past the tier's horizon the
    # frames would be the base alone, under the blend's name, and a loop
    # would step off 3 km detail onto 25 km in the middle of itself.
    _max_fhr = (min(MODELS[MODEL]['max_fhr'], BLEND_TIER_MAX_FHR)
                if BLEND and blend_tier() else MODELS[MODEL]['max_fhr'])
    hours = _parse_fhr_spec(args.fhr, SUBH_LAST_MIN if by_minute
                            else _max_fhr)
    _apply_model_patches()
    try:
        # The command decides which feed 'latest' is resolved against, and the
        # furthest hour asked for decides how much of that cycle has to be on
        # the wire before it counts as posted.
        _resolve_run(args.command,
                     (subh_file_hour(max(hours)) if by_minute else max(hours))
                     if hours else 0,
                     first_fhr=(None if (by_minute or not hours)
                                else min(hours)))
    except Exception as e:
        logging.error(f"Couldn't work out which {_md()['label']} run to use: {e}")
        sys.exit(1)

    hours = (subh_minutes(hours) if by_minute
             else _preflight_hours(hours, args.command))
    # The hours the cycle has not posted yet (a rota lane that took the
    # newest cycle part-posted, see _nomads_resolve_run): not asked for, so
    # no frame is lost on them, and said apart from the hours the model
    # declines (ANIM_PENDING vs ANIM_HOURS) so the rota asks for them again.
    pending = []
    if POSTED_TO is not None and not by_minute:
        pending = [h for h in hours if h > POSTED_TO]
        hours = [h for h in hours if h <= POSTED_TO]
        if pending:
            logging.info(f"{_md()['label']} {RUN_DT:%HZ} has not posted "
                         + ", ".join(f"hour {h}" for h in pending)
                         + " yet; they will be asked for again.")
    if not hours:
        _explain_no_hours(args.command)
        sys.exit(1)

    # A RUN TOTAL'S F000 IS NO FRAME. Asked for among other hours, it comes
    # off the ladder here instead of being "tried" and coming back empty: the
    # rota read that as a LOST hour, asked for it again alone (padded with
    # F006, since --animate needs a range), got one frame, and the piece
    # failed -- so the second loss that files an hour as declined was never
    # counted, and a Total Precip fan stopped at F066 for good (Evan,
    # 2026-09-27). Asked for alone, the run function says why.
    if (args.command in _NO_F000 and not by_minute and len(hours) > 1
            and hours[0] <= 0):
        hours = [h for h in hours if h > 0]
        logging.info("F000 left off: a run total has nothing accumulated "
                     "at hour 0.")

    # Profile-stack products: say it ONCE up front, not once per frame.
    if args.command in _PROFILE_CMDS:
        if args.command in ('shear6', 'shear8'):
            if not (_md().get('prs_profile')
                    or (_md()['kind'] == 'thredds'
                        and _md().get('profile', True))):
                logging.error(f"A surface-to-{args.command[-1]} km shear "
                              f"chart needs winds well above 500 mb, which "
                              f"the {_md()['label']} data here doesn't reach. "
                              f"Switch the model to GFS, NAM, HRRR or "
                              f"NAM 3 km.")
                sys.exit(1)
        elif not _profile_ok(args.command):
            sys.exit(1)

    # Rolling-window precip products have a hard floor (the run needs that
    # many hours of its own simulated history). When the whole request sits
    # under the floor — or the cycle can't even reach it — explain ONCE and
    # stop, instead of erroring per animation frame.
    if args.command in _WINDOW_FLOOR:
        need, menu = _WINDOW_FLOOR[args.command]
        if max(hours) < need or need > _cycle_max_fhr():
            _explain_window_floor(need, menu)
            sys.exit(1)

    # Multi-hour THREDDS runs: declare the full valid-time window so the
    # fetchers pull each level's whole range in ONE NCSS request and slice
    # frames locally, instead of hammering the server once per frame (which
    # is what trips UCAR's rate limiter mid-animation).
    global HOURS_SPAN
    if (len(hours) > 1 and RUN_DT is not None
            and _md()['kind'] == 'thredds' and _md().get('range_cache', True)):
        HOURS_SPAN = (RUN_DT + timedelta(hours=hours[0]),
                      RUN_DT + timedelta(hours=hours[-1]))
        logging.info(f"Multi-hour run: each level's F{hours[0]:03d}-F{hours[-1]:03d} "
                     f"window will be fetched in one request and sliced locally.")

    def _dispatch_all():
        """Render every product for the current hour. --jobs 1 keeps the old
        serial loop; otherwise fan out one SUBPROCESS per product. Safe to
        parallelize: the fetch caches (_TR_CACHE & co.) are per-process dicts
        and every download lands in a uniquely named temp file, so workers
        share nothing on disk — they just re-fetch what they need, which the
        serial single-hour loop did anyway. The cycle is pinned via --run so
        a model run posting mid-sweep can't split the set across two cycles;
        the worker cap keeps NOMADS/THREDDS rate limiters happy."""
        try:
            jobs = int(getattr(args, 'jobs', 0) or 0)
        except (TypeError, ValueError):
            jobs = 0
        if jobs <= 0:
            jobs = min(4, os.cpu_count() or 1)
        skip = _unsupported_products()
        if skip:
            logging.info(f"'all': skipping {len(skip)} products "
                         f"{_md()['label']} can't serve at F{FHR:03d}: "
                         + ", ".join(sorted(skip)) + ".")
        if jobs == 1:
            for name, fn in COMMANDS.items():
                if name in skip:
                    continue
                try:
                    fn()
                except Exception as e:
                    logging.error(f"'{name}' failed: {e}")
            return

        from concurrent.futures import ThreadPoolExecutor, as_completed
        run_pin = RUN_DT.strftime('%Y%m%d%H') if RUN_DT else 'latest'

        def child_cmd(name):
            return ([sys.executable, os.path.abspath(__file__), name,
                     '--model', MODEL, '--fhr', str(FHR), '--run', run_pin]
                    + _child_overlay_flags(args))

        names = [n for n in COMMANDS if n not in skip]
        logging.info(f"'all': {len(names)} products, {jobs} parallel workers "
                     f"(cycle pinned to {run_pin}; --jobs 1 for serial).")
        # Pin each child's OpenBLAS to 1 thread. Without this, every one of the
        # `jobs` product subprocesses starts a 12-thread OpenBLAS pool (one per
        # core), so jobs*12 threads thrash 12 cores. Rendering is griddata/cartopy
        # bound, not BLAS, so per-product speed is unchanged -- `jobs` alone then
        # controls true core usage. Passed via env= (child-only); an explicit
        # user override is respected.
        child_env = dict(os.environ)
        for _v in ("OPENBLAS_NUM_THREADS", "OMP_NUM_THREADS",
                   "MKL_NUM_THREADS", "NUMEXPR_NUM_THREADS"):
            child_env.setdefault(_v, "1")
        failed, done = [], 0
        with ThreadPoolExecutor(max_workers=jobs) as ex:
            futs = {ex.submit(subprocess.run, child_cmd(n),
                              stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                              text=True, timeout=1800, env=child_env): n
                    for n in names}
            for fut in as_completed(futs):
                name = futs[fut]
                done += 1
                try:
                    proc = fut.result()
                except Exception as e:              # timeout, spawn failure
                    failed.append(name)
                    logging.error(f"'{name}' failed: {e}")
                else:
                    if proc.returncode != 0:
                        failed.append(name)
                        tail = (proc.stdout or '').strip().splitlines()
                        logging.error(f"'{name}' failed: "
                                      + (" | ".join(tail[-3:]) if tail
                                         else f"exit {proc.returncode}"))
                print(f"PROGRESS {done / len(names):.3f} "
                      f"all: {done}/{len(names)} ({name})", flush=True)
        if failed:
            logging.error(f"'all': {len(failed)}/{len(names)} failed: "
                          + ", ".join(sorted(failed)))
        else:
            logging.info(f"'all': all {len(names)} products rendered.")

    def _dispatch():
        if args.command == 'all':
            _dispatch_all()
        elif args.command in COMMANDS:
            COMMANDS[args.command]()
        elif args.command == 'user':
            run_user()
        else:
            logging.error(f"Command '{args.command}' is invalid.")

    animate = bool(getattr(args, 'animate', False))
    try:
        fps = max(1, int(getattr(args, 'fps', 8) or 8))
    except (TypeError, ValueError):
        fps = 8
    frames_dir, frames = None, []
    if animate:
        if args.command == 'all':
            logging.error("--animate needs a single product, not 'all'.")
            sys.exit(2)
        # ...a person's, that is. The rota's lane files hour by hour, and a
        # run total's lone retry is one hour once its F000 is off the ladder.
        if len(hours) < 2 and not os.environ.get("FB_FRAMES_LIVE"):
            logging.error("--animate needs a RANGE of hours, e.g. --fhr 0-72/6.")
            sys.exit(2)
        frames_dir = wm.new_frames_dir(
            wm.OUTPUT_DIR, f"anim_fcst_{MODEL}_{args.command}")
        # Concurrent-loop guard: render every frame into a PRIVATE staging
        # dir. The old scheme diffed the SHARED output dir by name+mtime, so
        # two animations running at once stole each other's freshly written
        # PNGs -- whichever loop collected first swallowed the other's frame.
        real_out = wm.OUTPUT_DIR
        stage_dir = os.path.join(frames_dir, ".stage")
        os.makedirs(stage_dir, exist_ok=True)
        wm.OUTPUT_DIR = stage_dir

    t_start = time.time()
    # Frame 0 always renders HERE, in this process, whatever the worker count:
    # it proves the product actually works before six copies of it go out and
    # fail in parallel, and it warms every cache the workers then inherit for
    # free across the fork — the range fetch, the on-disk replies, cartopy's
    # Natural Earth geometry, the terrain DEM.
    def _set_hour(h):
        """Per-frame state, installed by the renderer in whichever process
        draws the frame (this one, or a forked worker)."""
        global FHR, VALID_DT, SUB_MIN, GFS_HOURLY_ON
        # The road this frame's GFS comes down: UCAR's, or NOMADS's hourly
        # files between UCAR's steps under the Blend (GFS_HOURLY). Set before
        # anything reads _md(), and set every frame, so a worker that drew
        # F007 does not carry the switch into F009.
        GFS_HOURLY_ON = FHR_UNIT != 'min' and _gfs_hourly_hour(h)
        if FHR_UNIT == 'min':
            # h counts MINUTES: the file is the hour it ends in, the valid
            # time is to the minute, and the header says both
            SUB_MIN, FHR = int(h), subh_file_hour(h)
            VALID_DT = (RUN_DT + timedelta(minutes=int(h))) if RUN_DT else None
            wm.FORECAST_HOUR, wm.FORECAST_MINUTE = FHR, int(h)
            return
        FHR = h
        VALID_DT = (RUN_DT + timedelta(hours=h)) if RUN_DT else None
        wm.FORECAST_HOUR = h    # analysis-only ICON tier stays out (see wm)
        _reset_blend_share()    # this frame's tier share is this frame's

    def _out_for(i):
        # Frames render CONCURRENTLY, so each needs its own staging dir --
        # one shared dir and the collector cannot tell whose PNG is whose.
        return (os.path.join(frames_dir, f".stage-{i:03d}") if animate
                else wm.OUTPUT_DIR)

    def _valid_label(h):
        if FHR_UNIT == 'min':
            v = (RUN_DT + timedelta(minutes=int(h))) if RUN_DT else None
            return (f"{_md()['label']} +{int(h) // 60}:{int(h) % 60:02d}, "
                    f"valid {v:%a %d %b %H:%MZ}") if v else None
        v = (RUN_DT + timedelta(hours=h)) if RUN_DT else None
        return f"{_md()['label']}, valid {v:%a %d %b %HZ}" if v else None

    # LIVE FRAMES for the fan rota (FB_FRAMES_LIVE): each hour moves into the
    # animation folder as it finishes and is announced, see _live_frame_move.
    live = animate and bool(os.environ.get("FB_FRAMES_LIVE"))
    live_moved = {}

    run_tag = f"{RUN_DT:%Y%m%d%H}" if (animate and RUN_DT is not None) else None

    def _live_frame(idx, h, names):
        # The move-and-announce is the rota's (live frames); the prefetch
        # below is every animated run's, a hand run from a terminal or the
        # page's Generate included (until 2026-10-02 the hook itself was
        # only installed under FB_FRAMES_LIVE, so only a rota lane ever
        # started the next piece's data).
        if live:
            dst = _live_frame_move(frames_dir, idx, h, _out_for(idx), names,
                                   run=run_tag)
            if dst:
                live_moved[idx] = dst
        if idx == 0 and names:
            # Frame 0 has just shown what this product reads, and the pool
            # is about to take over the rendering: the moment to start on
            # the NEXT piece's data (see _start_next_piece_prefetch).
            _start_next_piece_prefetch(os.environ.get("FB_FAN_NEXT", ""),
                                       args.command, h)

    # THE CYCLE, said before the first frame (and so before the first
    # ANIM_FRAME line). The fan rota builds a 'Latest' fan a piece at a time,
    # and each piece resolves 'Latest' for itself; this is how it files every
    # hour under the run it came out of, and never shows two runs as one fan.
    if animate and RUN_DT is not None:
        print(f"ANIM_RUN {RUN_DT:%Y%m%d%H}", flush=True)
    # ...and THE HOURS IT WILL TRY, which is the model's own ladder over the
    # asked-for range (_preflight_hours). The rota used to infer "the model
    # does not post this hour" from any hour that was asked for and did not
    # come back -- which is also what a frame that merely FAILED looks like.
    # On 2026-09-19 a throttled ECMWF fan had ten posted hours (F003, F009,
    # F012, ...) filed that way, and their squares would have stayed dark,
    # under that caption, for six hours. With this line the rota can tell an
    # hour the model declined from one the render lost.
    if animate:
        print("ANIM_HOURS " + ",".join(str(int(h)) for h in hours), flush=True)
        if pending:
            print("ANIM_PENDING " + ",".join(str(int(h)) for h in pending),
                  flush=True)

    made = wm.render_hours(hours, _set_hour, _dispatch, _out_for, _valid_label,
                           on_frame=_live_frame)

    if animate:
        # Assemble in HOUR order, never completion order. MOVE, not copy:
        # animation frames live only in the anim folder — the per-hour stills
        # would otherwise pile up in output/ as duplicates of every frame.
        for i, h in enumerate(hours):
            sdir = _out_for(i)
            if i in live_moved:
                frames.append(live_moved[i])     # already in place, announced
            for k, fn in enumerate([] if i in live_moved else made.get(i, [])):
                if live:
                    # by hour index, the way the live move numbers, so the
                    # two paths can never hand one number to two hours
                    name = f"frame_{i:03d}.png" if k == 0 else f"frame_{i:03d}_{k}.png"
                else:
                    name = f"frame_{len(frames):03d}.png"
                dst = os.path.join(frames_dir, name)
                shutil.move(os.path.join(sdir, fn), dst)
                # its lost-layer ledger goes with it, renamed to match
                fb_softfail.follow(os.path.join(sdir, fn), dst)
                frames.append(dst)
                try:
                    import fb_model_web
                    fb_model_web.adopt_sidecar(os.path.join(sdir, fn), dst, run_tag)
                except Exception as e:                        # noqa: BLE001
                    logging.debug(f"{name}: no frame sidecar ({e})")
            # Sidecars (e.g. .geo.json click-inspect georefs) go where they
            # always landed: the real output dir. Each frame has a copy of its
            # own beside it (fb_model_web.adopt_sidecar).
            try:
                for fn in os.listdir(sdir):
                    s = os.path.join(sdir, fn)
                    if os.path.isfile(s):
                        os.replace(s, os.path.join(real_out, fn))
                os.rmdir(sdir)
            except OSError:
                pass

    if animate:
        wm.OUTPUT_DIR = real_out
        try:
            os.rmdir(stage_dir)
        except OSError:
            pass
        # every frame is already placed and announced; see the function
        _finish_next_piece_prefetch()
        if len(frames) >= 2:
            print("PROGRESS 0.95 Encoding animation...", flush=True)
            _finish_animation(frames_dir, frames, fps)
        elif frames and live:
            # A FAN PIECE OF ONE FRAME IS STILL A PIECE. The rota files hour
            # by hour and plays nothing; a lone hour it asks for again comes
            # padded with a built neighbour, and when the lone hour is lost
            # a second time this is all that is left. Exit 1 here booked the
            # whole fan a cooldown instead of filing that second loss.
            _finish_animation(frames_dir, frames, fps)
        else:
            logging.error("Animation produced fewer than 2 frames; nothing to play.")
            sys.exit(1)
    else:
        # Honest exit status: if not one chart landed on disk, this run
        # FAILED — the GUI's 'Success.' banner keys off the exit code.
        try:
            produced = any(
                fn.lower().endswith('.png')
                and os.path.getmtime(os.path.join(wm.OUTPUT_DIR, fn))
                >= t_start - 1.0
                for fn in os.listdir(wm.OUTPUT_DIR))
        except OSError:
            produced = False
        if not produced:
            logging.error("No charts were produced — every requested "
                          "product/frame failed (see the errors above).")
            sys.exit(1)


def render_interactive(argv):
    """FrostByte interactive hook: run the SAME pipeline this script's command
    line runs and hand the GUI the live figures instead of writing PNGs. See
    fb_figcapture — the capture rides on the plt.close() every chart already
    ends with, so there is no second rendering path to keep in step."""
    import fb_figcapture
    return fb_figcapture.run(main, argv)


if __name__ == "__main__":
    main()
