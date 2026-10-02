#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""
The global wind field as DATA — the blend without the chart.

Why this exists
---------------
The stitched globe runs 29 regional engines serially and captures each one's
rendered chart: half an hour, most of it matplotlib. The timings in
fb_meso_web's docstring were measured on exactly the frame this module now
serves:

    computing the blended global field .......  2.5 min
    matplotlib rasterizing it ................ 17+ min, never finished

This module is the top line without the bottom one. It points the engine at
us_weather_maps' `global` sector — the SAME tier ladder the drawn world chart
uses (GFS 0.25 base, ICON 13 km across the frame, ICON-EU at 6.5 km over its
own box, the NAM 3 km nest over CONUS; see test_global_blend.py for the rules
that ladder pins) — runs the blend, and hands the grid straight to the
browser-side viewer. The browser paints the isotach ramp and answers hover
queries from the array; nothing is rasterized in Python at all.

The whole jet block rides along, through the same seams the chart draws
from: weather_maps.jet_core_analysis for the classification, gates and cores,
and weather_maps.trace_jet_axes for the traced axes — the identical
streamplot, dedupe, clip and per-vertex class coloring, run on a throwaway
axes and harvested as geometry instead of artists. The per-class streak
ladders come off the same masked field the chart contours, in the chart's own
grayscale. One body everywhere, so this view can never disagree with the
sector charts about where the jet is, what class it is, or how fast.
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

import logging
import math

import numpy as np

import fb_meso_web

GLOBAL_TILE_NAME = "Global"

# ---------------------------------------------------------------------------
# Every other upper-air chart, as HTML.
#
# The blend hands back hgt/u/v/temp/rh at ANY isobaric level, and each chart
# product is one engine derivation over those — so the whole upper-air family
# rides the same wire as the wind view: field + heights + barbs + readout on
# the globe, the discs, and the flat map.
#
# subcommand: (level_pa, engine variable, chart cmap, colorbar label, lo, hi).
# The cmap/variable/level triples are DELIBERATE COPIES of the chart wrapper
# call sites in weather_maps (run_wind500 etc.) rather than a refactor of
# them: after 2026-08-29, web plumbing does not reach into the engine's
# drawing path. test_meso_global pins every triple against the engine source,
# so a retuned chart breaks the TEST, not the map.
UA_PRODUCTS = {
    # The full 925 suite rides: the panel's RAP-only gate on these is about
    # plotting 925 at SECTOR scale on a chart — GFS carries the level fine,
    # and a world view is read at synoptic scale anyway. "If 925 is capable
    # keep it" — Evan, 2026-08-29.
    # one ramp per level, the charts' own (weather_maps.WIND_LEVEL_CMAPS)
    "wind500":   (50000, "wind_speed", "YlOrBr", "Wind Speed (kt)", 20, 180),
    "wind850":   (85000, "wind_speed", "GnBu", "Wind Speed (kt)", 20, 140),
    "wind925":   (92500, "wind_speed", "BuPu", "Wind Speed (kt)", 20, 120),
    "dew925":    (92500, "dewpoint", "BuGn", "Dewpoint (°C)", -30, 32),
    "tAdv925":   (92500, "temp_advection", "RdBu_r",
                  "Temperature Advection (K/hr)", -3, 3),
    "mAdv925":   (92500, "moisture_advection", "BrBG",
                  "Moisture Advection (g/kg/hr)", -4, 4),
    "vort500":   (50000, "vorticity", "seismic",
                  "Vorticity (10⁻⁵/s)", -20, 20),
    "temp500":   (50000, "temperature", "RdYlBu_r",
                  "Temperature (°C)", -54, 6),
    "temp700":   (70000, "temperature", "RdYlBu_r",
                  "Temperature (°C)", -33, 21),
    "temp850":   (85000, "temperature", "RdYlBu_r",
                  "Temperature (°C)", -27, 30),
    "thetae850": (85000, "theta_e", "turbo", "Theta-E (K)", 240, 380),
    "thetae700": (70000, "theta_e", "turbo", "Theta-E (K)", 250, 360),
    "rh925":     (92500, "relative_humidity", "BuGn",
                  "Relative Humidity (%)", 10, 100),
    "rh850":     (85000, "relative_humidity", "BuGn",
                  "Relative Humidity (%)", 10, 100),
    "rh700":     (70000, "relative_humidity", "BuGn",
                  "Relative Humidity (%)", 10, 100),
    "rh500":     (50000, "relative_humidity", "BuGn",
                  "Relative Humidity (%)", 10, 100),
    "rh300":     (30000, "relative_humidity", "BuGn",
                  "Relative Humidity (%)", 10, 100),
    "fronto700": (70000, "frontogenesis", "RdBu_r",
                  "Frontogenesis (K/100km/3hr)", -6, 6),
    "dew850":    (85000, "dewpoint", "BuGn", "Dewpoint (°C)", -40, 30),
    "mAdv850":   (85000, "moisture_advection", "BrBG",
                  "Moisture Advection (g/kg/hr)", -3, 3),
    "tAdv850":   (85000, "temp_advection", "RdBu_r",
                  "Temperature Advection (K/hr)", -3, 3),
    "divcon300": (30000, "divergence", "RdBu_r",
                  "Divergence (10⁻⁵/s)", -15, 15),
    # The COD-menu rows (2026-09-19): same fills as their neighbors a level
    # away, so the stack reads as one family.
    "wind700":   (70000, "wind_speed", "YlGn", "Wind Speed (kt)", 20, 120),
    "temp925":   (92500, "temperature", "RdYlBu_r",
                  "Temperature (°C)", -24, 36),
    "tAdv700":   (70000, "temp_advection", "RdBu_r",
                  "Temperature Advection (K/hr)", -3, 3),
    "vort700":   (70000, "vorticity", "seismic",
                  "Vorticity (10⁻⁵/s)", -20, 20),
    "vort850":   (85000, "vorticity", "seismic",
                  "Vorticity (10⁻⁵/s)", -20, 20),
    "fronto850": (85000, "frontogenesis", "RdBu_r",
                  "Frontogenesis (K/100km/3hr)", -8, 8),
    # The model's own omega, off the engine's side channel (wm.UA_WANT_OMEGA);
    # RdBu so ascent is the red end. World tile only: the regional tiers
    # carry no omega, so these ship no insets.
    # The field minus the 1991-2020 normal for the date (fb_climo).
    "hgtanom500": (50000, "height_anomaly", "RdBu_r",
                   "Height Anomaly (dam vs 1991-2020)", -30, 30),
    "tanom850":  (85000, "temp_anomaly", "RdBu_r",
                  "Temperature Anomaly (°C vs 1991-2020)", -20, 20),
    "omega500":  (50000, "vertical_velocity", "RdBu",
                  "Vertical Velocity (μb/s, − = ascent)", -30, 30),
    "omega700":  (70000, "vertical_velocity", "RdBu",
                  "Vertical Velocity (μb/s, − = ascent)", -30, 30),
    "omega850":  (85000, "vertical_velocity", "RdBu",
                  "Vertical Velocity (μb/s, − = ascent)", -30, 30),
}

# The chart ladders' steps, for the colorbar ticks (arange(lo, hi, step)
# at each wrapper call site; same tripwire family as the triples).
UA_TICK_STEPS = {
    "wind500": 10, "wind850": 10, "wind925": 10, "vort500": 1,
    "temp500": 3, "temp700": 3, "temp850": 3,
    "thetae850": 10, "thetae700": 10,
    "rh925": 5, "rh850": 5, "rh700": 5, "rh500": 5, "rh300": 5,
    "fronto700": 0.3, "dew850": 2, "dew925": 2,
    "mAdv850": 0.2, "mAdv925": 0.25, "tAdv850": 0.25, "tAdv925": 0.25,
    "divcon300": 1,
    "wind700": 10, "temp925": 3, "tAdv700": 0.25, "vort700": 1, "vort850": 1,
    "fronto850": 0.4,
    "omega500": 5, "omega700": 5, "omega850": 5,
    "hgtanom500": 6, "tanom850": 4,
}

# The jet charts keep their bespoke path (dual blend, cores, axes, streaks),
# and 500wv keeps its own: the RH-SIMULATED water vapor as the fill — the
# same fallback the chart takes when no bird covers the frame, which on a
# global frame is always — with the vorticity maxima marked over it.
JET_PRODUCTS = {"wind300": 30000, "wind200": 20000}
WV_PRODUCT = "500wv"

# The chart's own RH -> simulated-brightness-temperature nodes and its custom
# WV colormap node colors, copied under the same tripwire rule as UA_PRODUCTS.
WV_RH_POINTS = [0, 15, 30, 50, 70, 85, 100]
WV_TEMP_POINTS = [0, -15.5, -30, -47, -75, -100, -109]


def supports(subcommand):
    """Can this product ride the globe? All of the panel does now: the
    upper-air family, the simulated 500wv, the surface fields, the
    thermodynamic and composite families, the bulk-shear ladder and the
    rest of SPC's two pages (PARAM_PRODUCTS). The panel's engine gate
    asks this before greying a button, so a product landing here is a
    product that stops being grey."""
    return (subcommand in JET_PRODUCTS or subcommand in UA_PRODUCTS
            or subcommand in (WV_PRODUCT, SFC_PRODUCT)
            or subcommand in THERMO_PRODUCTS
            or subcommand in COMPOSITE_PRODUCTS
            or subcommand in SFC_EXTRA_PRODUCTS
            or subcommand in MISC_PRODUCTS
            or subcommand in SHEAR_PRODUCTS
            or subcommand in PARAM_PRODUCTS
            or subcommand in DUST_PRODUCTS
            or subcommand in AQ_PRODUCTS)


# ---------------------------------------------------------------------------
# THE TIME AXIS — the same page at another hour.
#
# The engine already owns both directions; this module only aims it:
#
#   * PAST is weather_maps' --past machinery (ANALYSIS_DT, the COD-style
#     time scroll): every THREDDS fetcher swaps the newest-run dataset for
#     the collection's Best time series and filters to the hour, the obs
#     fetchers serve the ARCHIVED observations (NDBC history, the IEM ASOS
#     archive), and the ICON / NAM tier resolvers pick the cycle that lands
#     on that hour — so an archive frame is the full blended analysis as it
#     would have been built live, not a degraded single-model repaint.
#   * FUTURE rides the SAME Best series: its time axis runs on through the
#     newest run's forecast hours, each served at its shortest posted lead —
#     so a half-posted new cycle answers for the hours it has and the prior
#     cycle backfills the rest, and no request ever snaps silently to the
#     wrong hour the way a per-run ask against a still-posting dataset can.
#     wm.FORECAST_HOUR is raised so the analysis-only tiers stay out (the
#     reason is stated at that global: two models diverge with lead time,
#     and a frame that is 97% ICON must not say GFS), the observation and
#     GOES layers skip themselves (nothing has been measured at a future
#     hour), and the CONUS surface trio sits out (RTMA has no forecast at
#     all — the Best series would hand back its LAST analysis wearing the
#     asked-for hour, the exact lie this module exists to refuse).
#
# One target, one door: set_valid_time() decides which side of the CLOCK
# the ask lands on (an hour already lived is the archive, whatever run
# serves its base — UCAR's relay trails NCEP by hours, and an observed
# hour must never be dressed as a forecast for it), _apply_time() aims a
# freshly reset engine inside every builder's borrow, and
# _release_engine() clears what reset_engine deliberately leaves alone.
# The GUI's time rail and the CLI's third argument both come through here.
# Since 2026-09-16 the GUI asks only for hours that have HAPPENED: Evan took
# the forecast out of the Browse view ("it takes too long to work" — every
# forecast hour was a minutes-long build), so the FUTURE side above and the
# model picks below are reachable from the CLI alone.
#
# THE HOURLY ROAD. The rail steps by the hour, and the Best series cannot:
# UCAR's GFS 0.25° axis is strictly 3-hourly (probed live 2026-09-06, past
# and future alike, out to the 384-hour end), and an NCSS ask for 07Z there
# SNAPS to 06Z and answers — the silently-wrong-sky failure this module
# exists to refuse. So an OFF-GRID hour (not a multiple of GFS_STEP_H)
# swaps the GFS base for NOMADS' own hourly files — pgrb2.0p25 posts every
# hour to F120 — through the same grib-filter door the NAM nest rides,
# resolved the same way (newest cycle whose posted file lands on the hour).
# Everything else in the frame is ALREADY hourly and rides unchanged: the
# ICON/NAM tier resolvers, RAP/HRRR/RTMA, and both obs archives all key on
# ANALYSIS_DT at hour resolution. Only two things cannot follow: the
# thickness chart's precip-rate layer (a Best-series NCSS read — dropped on
# hourly frames, with a log line saying so) and the parcel/composite
# families (their science is the full isobaric stack, ~200 MB per hourly
# frame through the filter — they keep the 3-hour ladder, refused off-grid
# in words; see hour_served).
VALID_STEP_H = 1          # the browse grid: any top of the hour
GFS_STEP_H = 3            # the THREDDS collection's own axis (probed)
PAST_LIMIT_H = 72         # wm._PAST_MAX's own window (UCAR archive depth)
FUTURE_LIMIT_H = 384      # GFS's horizon, and the Best series' reach
HOURLY_MAX_FHR = 120      # NOMADS posts hourly steps this far out

# THE MODEL PICKER. A browsed frame can name its model (Evan, 2026-09-06:
# "add the model picker with ecmwf"). Three choices, three claims:
#
#   * "blend"  — the FrostByte Blend, the default and the mesoanalysis
#     itself: everything above, unchanged — PLUS, on the FORECAST side,
#     ECMWF folded in ("blend it if you can"): a forecast frame that used
#     to be GFS alone becomes a GFS + ECMWF IFS two-model consensus
#     wherever the open-data cycle posts the hour (an equal-weight mean —
#     the poor man's multi-model ensemble, and better guidance than either
#     model alone at lead). The ARCHIVE side deliberately takes no ECMWF:
#     at observed hours every source is pinned to the same observations
#     and ECMWF 0.25° adds no resolution over GFS 0.25° — the tier ladder
#     buys resolution, and there is none to buy.
#   * "gfs" / "ecmwf" — that model's OWN solution, pure: no tiers, no
#     insets, no observations folded in — the pages a forecaster lays side
#     by side to see where the models disagree. ECMWF rides its open data
#     (0.25°, 00/12Z cycles, 3-hourly to +144 then 6-hourly to +360,
#     ~7-9 h posting latency, r/gh native, tcwv for PWAT, 925 mb on the
#     ladder — all probed live 2026-09-06); the parcel/composite families
#     have no ECMWF stack and say so.
_TIME_TARGET = None       # aware target hour, or None = live (path untouched)
_TIME_LEAD_H = 0          # hours ahead of NOW; 0 = the observed/archive side
_TIME_HOURLY = None       # off-grid target's (cycle_dt, fhr) on NOMADS
_TIME_MODEL = "blend"     # "blend" | "gfs" | "ecmwf" — see the block above
_TIME_ECMWF = None        # ecmwf pick's (run_dt, fhr) in ECMWF's open data
_EC_CONSENSUS = None      # blend-forecast consensus (run_dt, fhr) | False
_EC_USED = False          # did the LAST blend actually mix ECMWF in?

MODEL_CHOICES = ("blend", "gfs", "ecmwf")
MODEL_STEM_TAG = {"blend": "", "gfs": "_gfs", "ecmwf": "_ec"}

_GFS_HOURLY_CGI = ("https://nomads.ncep.noaa.gov/cgi-bin/"
                   "filter_gfs_0p25_1hr.pl")
_GFS_HOURLY_PUB = ("https://nomads.ncep.noaa.gov/pub/data/nccf/com/gfs/"
                   "prod/gfs.{ymd}/{hh:02d}/atmos/")
_GFS_HOURLY_FILE = "gfs.t{hh:02d}z.pgrb2.0p25.f{fhr:03d}"
_GFS_HOURLY_CYCLES = (0, 6, 12, 18)

# ECMWF IFS open data (CC-BY-4.0). The endpoints and the fetching are
# fb_ecmwf_open's (the cloud mirrors before the throttled portal, one
# kept-alive session, every message kept on disk); what stays here is the
# posting grid the resolver walks. Byte-range fetch off the .index sidecar —
# the whole global message costs ~1-2 MB, no filter CGI.
_EC_CYCLES = (0, 12)
_EC_STEP_H = 3            # posting grid to +144...
_EC_COARSE_H = 6          # ...then this to +360
_EC_FINE_MAX_FHR = 144
_EC_MAX_FHR = 360
_EC_LATENCY_H = 7         # a cycle posts ~7-9 h after its own hour


def product_stem(subcommand):
    """The on-disk basename (no .html) of a product's LIVE page. The jet
    charts keep their historical names; everything else files by its own
    subcommand — the same split emit_for makes, stated once so the GUI's
    path lookups cannot drift from what the builder writes."""
    if subcommand in JET_PRODUCTS:
        return f"global_{JET_PRODUCTS[subcommand] // 100}mb"
    return f"global_{subcommand}"


def frame_stem(subcommand, when, model="blend"):
    """A time-browsed frame's basename: the live stem plus its VALID hour,
    absolute — '−6 h' names a different sky every six hours, and a file
    must not — plus the model's tag when one was picked (the blend, being
    the mesoanalysis itself, wears none, which is also what keeps every
    frame built before the picker existed on its same name). `when` is an
    aware datetime or a YYYYMMDDHH string."""
    stamp = when.strftime("%Y%m%d%H") if hasattr(when, "strftime") else str(when)
    return (f"{product_stem(subcommand)}_v{stamp}"
            + MODEL_STEM_TAG.get(model, ""))


def _off_grid(when):
    """True when `when` sits between the Best series' 3-hourly rungs — the
    hours only the NOMADS hourly road can serve honestly."""
    return when is not None and when.hour % GFS_STEP_H != 0


def hour_served(subcommand, when, model="blend"):
    """Can `subcommand` be built at `when` on `model`? "" when yes, else
    the reason in words — the GUI's rail asks BEFORE spawning a build, and
    the rota's want list filters on it so no background build is spent
    failing.

    Deliberately OFFLINE (grid membership, family and model only): whether
    the hour's file is actually posted is the build's own business,
    checked with the network where the network belongs."""
    if model == "ecmwf":
        if _stack_product(subcommand):
            return ("ECMWF open data carries no isobaric stack — the "
                    "parcel, composite, shear and kinematic products "
                    "ride the GFS")
        if _off_grid(when):
            return ("ECMWF open data posts every 3 hours — step to a "
                    "00/03/06…Z hour")
        return ""
    if not _off_grid(when):
        return ""
    if _stack_product(subcommand):
        return ("the parcel, composite, shear and kinematic products "
                "ride the 3-hourly isobaric stack — step to a "
                f"00/03/06…Z hour for {subcommand}")
    return ""


def _stack_product(subcommand):
    """Does this product come off the full isobaric PROFILE stack (every
    level's T/RH/Z/u/v) rather than off one level's blend? Those are the
    ones the 3-hourly rung and the ECMWF gate above apply to — the whole
    severe/kinematic half of the panel, which is one stack fetch and then
    arithmetic."""
    return (subcommand in THERMO_PRODUCTS or subcommand in COMPOSITE_PRODUCTS
            or subcommand in SHEAR_PRODUCTS or subcommand in PARAM_PRODUCTS)


def _resolve_gfs_hourly(target):
    """(cycle_dt, fhr) for the NOMADS hourly GFS file landing on `target`:
    the newest cycle <= target with fhr = whole hours to target in
    [0, HOURLY_MAX_FHR] whose file is actually posted (HEAD the tiny .idx —
    _nam3k_resolve's own probe, for the same reason). None when nothing
    lands there, and the caller says so instead of building a lie."""
    import requests
    from datetime import timedelta, timezone
    key = target.replace(minute=0, second=0, microsecond=0)
    if key.tzinfo is None:
        key = key.replace(tzinfo=timezone.utc)
    for back in range(0, 4):
        day = key - timedelta(days=back)
        for hh in sorted(_GFS_HOURLY_CYCLES, reverse=True):
            cycle = day.replace(hour=hh)
            if cycle > key:
                continue
            fhr = int(round((key - cycle).total_seconds() / 3600.0))
            if not (0 <= fhr <= HOURLY_MAX_FHR):
                continue
            url = (_GFS_HOURLY_PUB.format(ymd=cycle.strftime("%Y%m%d"),
                                          hh=cycle.hour)
                   + _GFS_HOURLY_FILE.format(hh=cycle.hour, fhr=fhr)
                   + ".idx")
            try:
                if requests.head(url, timeout=15,
                                 allow_redirects=True).status_code == 200:
                    return cycle, fhr
            except Exception:                                  # noqa: BLE001
                continue
    return None


def _gfs_hourly_msgs(params, hourly=None):
    """One grib-filter request against the resolved hourly file, decoded to
    weather_maps' {shortName: (vals, lats, lons)} — the NAM nest's own
    download-and-decode, pointed at the GFS. None on any failure."""
    import os
    import tempfile
    import requests
    import weather_maps as wm
    cycle, fhr = hourly or _TIME_HOURLY
    p = {"file": _GFS_HOURLY_FILE.format(hh=cycle.hour, fhr=fhr),
         "dir": f"/gfs.{cycle:%Y%m%d}/{cycle.hour:02d}/atmos"}
    p.update(params)
    path = None
    try:
        r = requests.get(_GFS_HOURLY_CGI, params=p, timeout=300)
        r.raise_for_status()
        if not r.content.startswith(b"GRIB"):
            logging.warning("hourly GFS: the grib filter answered without "
                            "a GRIB; nothing served")
            return None
        tf = tempfile.NamedTemporaryFile(suffix=".grib2", delete=False)
        tf.write(r.content)
        tf.close()
        path = tf.name
        return wm._read_grib_msgs_small(path)
    except Exception as e:                                     # noqa: BLE001
        logging.warning("hourly GFS fetch failed (%s)", e)
        return None
    finally:
        if path:
            try:
                os.unlink(path)
            except OSError:
                pass


def _fold_hourly(msgs):
    """The grib comes 0..360; the blend mesh runs −180..180. Fold with
    us_weather_maps' own modulo (180° → −180, so the circle has ONE seam)
    and ROLL every field onto one ascending run — a mesh that jumps
    179.75 → −180 mid-array is the dateline bug _fetch_precip_rate_ncss
    documents. The blend's triangulation would forgive the cut; the roll
    costs nothing and leaves nothing to forgive."""
    out = {}
    roll = None
    for name, (vals, lats, lons) in msgs.items():
        lo = ((np.asarray(lons, dtype="float64") + 180.0) % 360.0) - 180.0
        if roll is None:
            row = lo[0] if lo.ndim == 2 else lo
            cut = np.flatnonzero(np.diff(row) < 0)
            roll = -(int(cut[0]) + 1) if cut.size == 1 else 0
        out[name] = (np.roll(vals, roll, axis=-1),
                     np.asarray(lats, dtype="float64"),
                     np.roll(lo, roll, axis=-1))
    return out


def _fetch_gfs_upper_hourly(level_pa):
    """The upper-air base for an OFF-GRID hour: HGT/TMP/RH/UGRD/VGRD at
    `level_pa` from the resolved NOMADS hourly file, in exactly the dict
    fetch_upper_air_model hands blend_upper_air_models — so the whole
    blend, tiers and insets included, rides it without knowing."""
    cycle, fhr = _TIME_HOURLY
    mb = int(level_pa / 100)
    logging.info("Fetching hourly GFS 0.25° %d hPa "
                 "(%s F%03d, NOMADS)...", mb, f"{cycle:%Y-%m-%d %HZ}", fhr)
    msgs = _gfs_hourly_msgs({f"lev_{mb}_mb": "on", "var_HGT": "on",
                             "var_TMP": "on", "var_RH": "on",
                             "var_UGRD": "on", "var_VGRD": "on"})
    if not msgs or "gh" not in msgs:
        logging.error("hourly GFS: no usable %d hPa fields", mb)
        return None
    msgs = _fold_hourly(msgs)

    def clamp(name, lo, hi):
        if name not in msgs:
            return None
        v = np.asarray(msgs[name][0], dtype="float64")
        v[(v < lo) | (v > hi)] = np.nan
        return v

    _v, la, lo = msgs["gh"]
    logging.info("hourly GFS %d hPa fetched (%s).", mb,
                 np.asarray(_v).shape)
    return {"lat": la, "lon": lo,
            "hgt": clamp("gh", -800, 35000),
            "temp": clamp("t", 150, 340),
            "rh": clamp("r", 0, 105),
            "u": clamp("u", -200, 200),
            "v": clamp("v", -200, 200)}


def _fetch_gfs_sfc_hourly(_extent, buffer=0.0, hourly=None):
    """fetch_gfs_sfc's dict (°F / kt / hPa — blend_surface_models' wire),
    off the hourly file: 2 m T/Td, 10 m wind, PRMSL. `hourly` names the
    (cycle, fhr) to read; the time rail's own target otherwise."""
    cycle, fhr = hourly or _TIME_HOURLY
    logging.info("Fetching hourly GFS 0.25° surface fields "
                 "(%s F%03d, NOMADS)...", f"{cycle:%Y-%m-%d %HZ}", fhr)
    msgs = _gfs_hourly_msgs({"lev_2_m_above_ground": "on",
                             "lev_10_m_above_ground": "on",
                             "lev_mean_sea_level": "on",
                             "var_TMP": "on", "var_DPT": "on",
                             "var_UGRD": "on", "var_VGRD": "on",
                             "var_PRMSL": "on"}, **({"hourly": hourly} if hourly else {}))
    if not msgs or "2t" not in msgs or "prmsl" not in msgs:
        logging.warning("hourly GFS: no usable surface fields")
        return None
    msgs = _fold_hourly(msgs)

    def field(name):
        return (np.asarray(msgs[name][0], dtype="float64")
                if name in msgs else None)

    _t, la, lo = msgs["2t"]
    t_k = field("2t")
    dp_k = field("2d")
    u_ms, v_ms = field("10u"), field("10v")
    from datetime import timedelta as _td
    return {"lat": la, "lon": lo, "valid": cycle + _td(hours=int(fhr)),
            "temp": (t_k - 273.15) * 9.0 / 5.0 + 32.0,
            "dewpoint": ((dp_k - 273.15) * 9.0 / 5.0 + 32.0
                         if dp_k is not None else np.full_like(t_k, np.nan)),
            "u": u_ms * 1.94384 if u_ms is not None else None,
            "v": v_ms * 1.94384 if v_ms is not None else None,
            "pressure": field("prmsl") / 100.0}


def _fetch_gfs_pwat_hourly(_extent):
    """blend_pwat_tiered's GFS dict ('pwat' in mm) off the hourly file."""
    cycle, fhr = _TIME_HOURLY
    logging.info("Fetching hourly GFS 0.25° PWAT "
                 "(%s F%03d, NOMADS)...", f"{cycle:%Y-%m-%d %HZ}", fhr)
    msgs = _gfs_hourly_msgs({
        "lev_entire_atmosphere_(considered_as_a_single_layer)": "on",
        "var_PWAT": "on"})
    if not msgs or "pwat" not in msgs:
        logging.warning("hourly GFS: no usable PWAT field")
        return None
    msgs = _fold_hourly(msgs)
    vals, la, lo = msgs["pwat"]
    return {"lat": la, "lon": lo,
            "pwat": np.asarray(vals, dtype="float64")}


# ---------------------------------------------------------------------------
# ECMWF IFS open data — the picker's second model, and the blend's forecast
# consensus partner. The fetching is fb_ecmwf_open's, the module forecast_maps
# reads the same files through: this used to be that module's OLD idiom
# restated — the index, then one fresh connection per message, all of it
# against data.ecmwf.int, nothing kept — which was measured there at 96 s of
# wall clock for 14 s of work (2026-09-19; the portal throttles by address).
# Here it is the engine's own small-GRIB decode and the hourly road's fold.
def _ec_step_posted(run, fhr):
    """Is step `fhr` of cycle `run` up on ANY open-data mirror? Asked of the
    step's OWN index, not the cycle's step 0 (fb_ecmwf_open.posted): a cycle
    posts its hours in order, and one that has started is not one that has
    reached this lead — the resolver below has to walk on to the cycle
    before it, as it always did. The index read here is kept (memory, then
    disk), so the fetch that follows does not ask for it again. False on any
    failure: an unreachable step is not a posted one."""
    try:
        import fb_ecmwf_open
        return bool(fb_ecmwf_open.index(run, fhr))
    except Exception as e:                                     # noqa: BLE001
        logging.debug("ECMWF posting probe: %s F%03d is not up (%s)",
                      f"{run:%Y%m%d%H}", int(fhr), e)
        return False


def _resolve_ecmwf(target):
    """(run_dt, fhr) for the ECMWF open-data cycle landing EXACTLY on
    `target`: newest 00/12Z cycle old enough to have posted, whose lead is
    on the 3-hourly grid (6-hourly past +144), probed by the .index
    sidecar. None when no posted cycle lands there — the callers refuse in
    words rather than snap, exactly the hourly road's rule."""
    from datetime import datetime, timedelta, timezone
    key = target.replace(minute=0, second=0, microsecond=0)
    if key.tzinfo is None:
        key = key.replace(tzinfo=timezone.utc)
    now = datetime.now(timezone.utc)
    start = min(key, now)
    for back in range(0, 4):
        day = start - timedelta(days=back)
        for hh in sorted(_EC_CYCLES, reverse=True):
            run = day.replace(hour=hh, minute=0, second=0, microsecond=0)
            if run > key or run > now - timedelta(hours=_EC_LATENCY_H):
                continue
            fhr = int(round((key - run).total_seconds() / 3600.0))
            if fhr > _EC_MAX_FHR or fhr % _EC_STEP_H:
                continue
            if fhr > _EC_FINE_MAX_FHR and fhr % _EC_COARSE_H:
                continue
            if _ec_step_posted(run, fhr):
                return run, fhr
    return None


def _ec_msgs(run_fhr, selectors):
    """Selected messages of one open-data file, decoded and folded:
    `selectors` (param/levtype/levelist dicts) are matched against the
    step's .index and only those messages come down (~1-2 MB each, global
    0.25°) — fb_ecmwf_open's work, in index order, each one checked whole
    and kept on disk — then read with the engine's own small-GRIB reader
    and folded 0..360 onto the blend's −180..180 run. None on any failure,
    a selector list the index does not answer included — callers degrade
    or refuse, never guess."""
    import os
    import tempfile
    import weather_maps as wm
    run, fhr = run_fhr
    path = None
    try:
        import fb_ecmwf_open
        blob = fb_ecmwf_open.fetch(run, fhr, selectors)
        tf = tempfile.NamedTemporaryFile(suffix=".grib2", delete=False)
        tf.write(blob)
        tf.close()
        path = tf.name
        msgs = wm._read_grib_msgs_small(path)
        return _fold_hourly(msgs) if msgs else None
    except Exception as e:                                     # noqa: BLE001
        logging.warning("ECMWF open-data fetch failed (%s)", e)
        return None
    finally:
        if path:
            try:
                os.unlink(path)
            except OSError:
                pass


def _rh_from_q(q, t_k, p_hpa):
    """RH (%) from specific humidity — a DELIBERATE COPY of
    forecast_maps._rh_from_q (same Bolton constants), for the odd open-data
    file that posts q without r; test_meso_global pins the two against
    each other."""
    es = 6.112 * np.exp(17.67 * (t_k - 273.15) / (t_k - 29.65))
    qs = 0.622 * es / np.maximum(p_hpa - 0.378 * es, 1e-3)
    return np.clip(100.0 * q / np.maximum(qs, 1e-10), 0.0, 100.0)


def _fetch_ecmwf_upper(level_pa, run_fhr):
    """ECMWF isobaric fields at `level_pa` from the cycle in `run_fhr`, in
    fetch_upper_air_model's dict — the ecmwf pick's base AND the blend's
    consensus partner both come through here."""
    if not run_fhr:
        return None
    lev = str(int(level_pa / 100))
    logging.info("Fetching ECMWF IFS 0.25° %s hPa (%s F%03d, open data)...",
                 lev, f"{run_fhr[0]:%Y-%m-%d %HZ}", run_fhr[1])
    msgs = _ec_msgs(run_fhr, [dict(param=p, levtype="pl", levelist=lev)
                              for p in ("gh", "t", "u", "v", "r", "q")])
    if not msgs or "gh" not in msgs:
        logging.error("ECMWF open data: no usable %s hPa fields", lev)
        return None

    def clamp(name, lo, hi):
        if name not in msgs:
            return None
        v = np.asarray(msgs[name][0], dtype="float64")
        v[(v < lo) | (v > hi)] = np.nan
        return v

    temp = clamp("t", 150, 340)
    rh = clamp("r", 0, 105)
    if rh is None and "q" in msgs and temp is not None:
        rh = _rh_from_q(np.asarray(msgs["q"][0], dtype="float64"),
                        temp, float(lev))
        logging.info("    RH derived from specific humidity (no 'r').")
    _v, la, lo = msgs["gh"]
    logging.info("ECMWF %s hPa fetched (%s).", lev, np.asarray(_v).shape)
    return {"lat": la, "lon": lo,
            "hgt": clamp("gh", -800, 35000),
            "temp": temp, "rh": rh,
            "u": clamp("u", -200, 200),
            "v": clamp("v", -200, 200)}


def _fetch_ecmwf_upper_browse(level_pa):
    """The upper-air base hook for the ecmwf PICK (see _apply_time)."""
    return _fetch_ecmwf_upper(level_pa, _TIME_ECMWF)


def _fetch_ecmwf_sfc_browse(_extent, buffer=0.0):
    """fetch_gfs_sfc's dict (°F / kt / hPa — blend_surface_models' wire),
    off the open data: 2 m T/Td, 10 m wind, MSL."""
    logging.info("Fetching ECMWF IFS 0.25° surface fields "
                 "(%s F%03d, open data)...",
                 f"{_TIME_ECMWF[0]:%Y-%m-%d %HZ}", _TIME_ECMWF[1])
    msgs = _ec_msgs(_TIME_ECMWF, [dict(param=p, levtype="sfc")
                                  for p in ("msl", "2t", "2d",
                                            "10u", "10v")])
    if not msgs or "2t" not in msgs or "msl" not in msgs:
        logging.warning("ECMWF open data: no usable surface fields")
        return None

    def field(name):
        return (np.asarray(msgs[name][0], dtype="float64")
                if name in msgs else None)

    _t, la, lo = msgs["2t"]
    t_k = field("2t")
    dp_k = field("2d")
    u_ms, v_ms = field("10u"), field("10v")
    return {"lat": la, "lon": lo,
            "temp": (t_k - 273.15) * 9.0 / 5.0 + 32.0,
            "dewpoint": ((dp_k - 273.15) * 9.0 / 5.0 + 32.0
                         if dp_k is not None else np.full_like(t_k, np.nan)),
            "u": u_ms * 1.94384 if u_ms is not None else None,
            "v": v_ms * 1.94384 if v_ms is not None else None,
            "pressure": field("msl") / 100.0}


def _fetch_ecmwf_pwat_browse(_extent):
    """blend_pwat_tiered's dict off the open data: tcwv (total column
    water vapour, kg/m² — millimetres by definition) stands in for PWAT,
    the same quantity by another name."""
    logging.info("Fetching ECMWF IFS 0.25° TCWV "
                 "(%s F%03d, open data)...",
                 f"{_TIME_ECMWF[0]:%Y-%m-%d %HZ}", _TIME_ECMWF[1])
    msgs = _ec_msgs(_TIME_ECMWF, [dict(param="tcwv", levtype="sfc")])
    if not msgs or "tcwv" not in msgs:
        logging.warning("ECMWF open data: no usable TCWV field")
        return None
    vals, la, lo = msgs["tcwv"]
    return {"lat": la, "lon": lo,
            "pwat": np.asarray(vals, dtype="float64")}


def _ec_consensus_run():
    """The consensus partner's landing cycle, resolved once per build and
    remembered — including the answer 'no' (False), so a five-level
    thickness build does not probe the open-data mirrors five times to
    hear it."""
    global _EC_CONSENSUS
    if _EC_CONSENSUS is None:
        r = None
        if not _off_grid(_TIME_TARGET):
            r = _resolve_ecmwf(_TIME_TARGET)
        if r is None:
            logging.info(
                "consensus: no posted ECMWF cycle lands on this hour%s — "
                "the forecast frame rides the GFS alone",
                (" (hourly rung; ECMWF posts 3-hourly)"
                 if _off_grid(_TIME_TARGET) else ""))
        _EC_CONSENSUS = r if r is not None else False
    return _EC_CONSENSUS


def _blend_upper(level_pa):
    """Every builder's door to the upper-air blend. Live and archive pass
    straight through to the engine. A blend-model FORECAST frame goes one
    step further ("blend it if you can" — Evan, 2026-09-06): the ECMWF
    open-data solution for the same hour is interpolated onto the blend's
    own grid and averaged in, equal weight, wherever it has finite data —
    a two-model consensus, better guidance at lead than either model
    alone. ECMWF unposted, unreachable, or hourly-rung-refused degrades to
    GFS alone with a log line, and the source line says which was built
    (_EC_USED). The ARCHIVE side deliberately takes no consensus: at
    observed hours every source is pinned to the same observations, and
    ECMWF 0.25° buys no resolution over GFS 0.25°."""
    import weather_maps as wm
    res = wm.blend_upper_air_models(level_pa, list(wm.EXTENT))
    if not (_forecast_frame() and _TIME_MODEL == "blend"):
        return res
    grid_x, grid_y = res[0], res[1]
    if grid_x is None:
        return res
    run = _ec_consensus_run()
    if not run:
        return res
    ec = _fetch_ecmwf_upper(level_pa, run)
    ec_i = (wm._interp_upper_to_grid(ec, grid_x, grid_y)
            if ec is not None else None)
    if ec_i is None:
        logging.warning("consensus: ECMWF %d hPa unavailable — GFS alone "
                        "at this level", level_pa // 100)
        return res
    global _EC_USED
    mixed = list(res)
    for k, ecf in zip(range(2, 7), ec_i[:5]):
        g = mixed[k]
        if g is None or ecf is None:
            continue
        g = np.asarray(g, dtype="float64")
        e = np.asarray(ecf, dtype="float64")
        mixed[k] = np.where(np.isfinite(e), 0.5 * (g + e), g)
    _EC_USED = True
    logging.info("consensus: GFS + ECMWF %s F%03d mixed at %d hPa",
                 f"{run[0]:%HZ}", run[1], level_pa // 100)
    return tuple(mixed)


def set_model(model):
    """Pick which model serves the browsed frames. "blend" (the default)
    is the mesoanalysis itself; "gfs"/"ecmwf" are that model's own pure
    solution — see the MODEL PICKER block above. Set BEFORE
    set_valid_time, which resolves the picked model's landing cycle."""
    global _TIME_MODEL
    m = str(model or "blend").strip().lower()
    if m not in MODEL_CHOICES:
        raise ValueError(f"unknown model {model!r} — the picker offers "
                         + "/".join(MODEL_CHOICES))
    _TIME_MODEL = m
    return m


def set_valid_time(spec):
    """Aim every subsequent build at one absolute valid hour (or None to
    return to the live path). `spec` is YYYYMMDDHH (UTC) or a datetime.

    Raises on an hour the feeds cannot honestly serve — behind the archive
    window, beyond the model's horizon, an hourly rung no posted NOMADS
    file lands on, or an ECMWF hour its open data does not post — so the
    caller's status line says why, instead of a frame quietly wearing the
    wrong sky. Returns the resolved target."""
    global _TIME_TARGET, _TIME_LEAD_H, _TIME_HOURLY, _TIME_ECMWF
    global _EC_CONSENSUS, _EC_USED
    _TIME_ECMWF, _EC_CONSENSUS, _EC_USED = None, None, False
    if spec is None:
        _TIME_TARGET, _TIME_LEAD_H, _TIME_HOURLY = None, 0, None
        return None
    from datetime import datetime, timedelta, timezone
    t = spec
    if not hasattr(t, "strftime"):
        t = datetime.strptime(str(spec).strip(), "%Y%m%d%H")
    if t.tzinfo is None:
        t = t.replace(tzinfo=timezone.utc)
    t = t.replace(minute=0, second=0, microsecond=0)
    now = datetime.now(timezone.utc)
    if t < now - timedelta(hours=PAST_LIMIT_H):
        raise ValueError(
            f"{t:%d %b %HZ} is behind the archive window — UCAR's Best "
            f"series keeps about {PAST_LIMIT_H} hours")
    if t > now + timedelta(hours=FUTURE_LIMIT_H):
        raise ValueError(
            f"{t:%d %b %HZ} is beyond the GFS's {FUTURE_LIMIT_H}-hour "
            f"horizon")
    hourly = None
    if _TIME_MODEL == "ecmwf":
        # The pure-ECMWF pick: its open data has no hourly rungs and no
        # Best series — one posted cycle has to land on the hour exactly.
        if _off_grid(t):
            raise ValueError("ECMWF open data posts every 3 hours — "
                             "step to a 00/03/06…Z hour")
        _TIME_ECMWF = _resolve_ecmwf(t)
        if _TIME_ECMWF is None:
            raise ValueError(
                f"no posted ECMWF open-data cycle lands on {t:%d %b %HZ} "
                f"— cycles run 00/12Z (~{_EC_LATENCY_H} h to post), "
                f"3-hourly to +{_EC_FINE_MAX_FHR} then 6-hourly to "
                f"+{_EC_MAX_FHR}")
    elif _off_grid(t):
        # An hour between the Best series' rungs: only the NOMADS hourly
        # files serve it, so resolve the landing cycle NOW — the CLI fails
        # in one sentence instead of five families deep into a build.
        hourly = _resolve_gfs_hourly(t)
        if hourly is None:
            raise ValueError(
                f"no posted hourly GFS file lands on {t:%d %b %HZ} — the "
                f"hourly steps reach about {HOURLY_MAX_FHR} h past the "
                f"newest cycle; the 3-hour ladder (00/03/06…Z) goes the "
                f"rest of the way")
    # The archive/forecast boundary is NOW, not the newest relayed run.
    # UCAR's relay trails NCEP by hours, and an OBSERVED hour must never
    # be dressed as a forecast for it: its obs exist in the archives, and
    # the tier resolvers land on it (or drop out, probed) — the same
    # short-lead-plus-observations claim the LIVE page makes about now.
    # Only an hour still ahead of the clock is a forecast, and gets the
    # single-model, nothing-measured treatment.
    lead = (t - now).total_seconds() / 3600.0
    _TIME_TARGET = t
    _TIME_LEAD_H = max(1, int(round(lead))) if lead > 0 else 0
    _TIME_HOURLY = hourly
    logging.info(
        "time browse: valid %s — %s%s%s", f"{t:%Y-%m-%d %HZ}",
        (f"forecast, +{_TIME_LEAD_H} h from now"
         if _TIME_LEAD_H else "archive"
         + ("" if _TIME_MODEL != "blend" else " (full blend + archived obs)")),
        (f"; hourly rung, GFS base off NOMADS {hourly[0]:%HZ} F{hourly[1]:03d}"
         if hourly else ""),
        (f"; model pick {_TIME_MODEL}"
         + (f" ({_TIME_ECMWF[0]:%HZ} run F{_TIME_ECMWF[1]:03d})"
            if _TIME_ECMWF else "")
         if _TIME_MODEL != "blend" else ""))
    return t


def _forecast_frame():
    """True when the target is still ahead of the clock — the single-model,
    nothing-measured-yet side of the axis. An hour already lived is the
    archive whatever run happens to serve its base (see set_valid_time)."""
    return _TIME_TARGET is not None and _TIME_LEAD_H > 0


def _apply_time(wm, us=None):
    """Aim a freshly reset engine at the target hour. Runs INSIDE a
    builder's borrow, after the sector patches: reset_engine restores
    FORECAST_HOUR but deliberately not ANALYSIS_DT (that is CLI state, not
    an adapter hook), so this sets both and _release_engine clears both.

    Returns the source-line suffix a time-browsed page wears, "" live —
    every builder adds it, so no frame can pass for the live analysis."""
    if _TIME_TARGET is None:
        return ""
    global _EC_USED, _EC_CONSENSUS
    _EC_USED, _EC_CONSENSUS = False, None      # per-borrow consensus state
    wm.ANALYSIS_DT = _TIME_TARGET
    if _TIME_LEAD_H > 0:
        # A FORECAST frame: the analysis-only tiers gate themselves on this
        # (blend_upper_air_models says so out loud in the log).
        wm.FORECAST_HOUR = _TIME_LEAD_H
    if _TIME_MODEL == "ecmwf":
        # The ecmwf pick: the base is ECMWF's own solution, whole.
        # fetch_upper_air_model is a sanctioned engine hook (reset_engine
        # restores it); the blend, and everything downstream, rides blind.
        # _UA_BASE_TAG keeps the blend's own log line honest about whose
        # data it is processing (an adapter-created name, deleted on reset).
        wm.fetch_upper_air_model = _fetch_ecmwf_upper_browse
        wm._UA_BASE_TAG = "ECMWF IFS"
    elif _TIME_HOURLY is not None:
        # An hourly rung: the Best series has no such hour, so the GFS base
        # swaps for the NOMADS hourly file — the same hook, same reason.
        wm.fetch_upper_air_model = _fetch_gfs_upper_hourly
    if _TIME_MODEL != "blend":
        # A model PICK is that model's own solution: the analysis tiers
        # stay out at every hour, not only forecast ones — the page exists
        # to be laid beside the other model's, and a frame that is 91%
        # ICON-EU over Europe answers a different question.
        wm._ICON_BLEND = False
        wm.UA_EXTRA_TIERS = ()
    if us is not None:
        if _TIME_HOURLY is not None or _TIME_MODEL != "blend":
            # The precip-rate layer is a Best-series NCSS read: the Best
            # axis has no hourly rungs to give it (an ask there snaps
            # three hours sideways), and on a model pick it would paint
            # GFS rain over another model's page. Optional exactly like
            # the chart's, so it sits these frames out, said in the log.
            def _no_pcp(_extent):
                logging.info("precip layer: no honest source on this "
                             "frame (hourly rung or model pick); skipped")
                return None
            wm.fetch_precip_rate = _no_pcp
        else:
            # The thickness chart's precip layer: the global patch injects
            # us._apply_fhr, a hook keyed to an FHR this road never sets —
            # with the hook gone, _fetch_precip_rate_ncss falls back to
            # _apply_analysis_time and the layer lands on the target hour.
            wm.fetch_precip_rate = (lambda extent:
                                    wm._fetch_precip_rate_ncss(
                                        us.GFS_CATALOG, extent, None))
    # The frame names its landing run wherever the base is one cycle's
    # file rather than a Best-series read — the plate says which.
    if _TIME_MODEL == "ecmwf" and _TIME_ECMWF is not None:
        tag = f" ({_TIME_ECMWF[0]:%HZ} run F{_TIME_ECMWF[1]:03d})"
    elif _TIME_HOURLY is not None:
        tag = f" (GFS {_TIME_HOURLY[0]:%HZ} run F{_TIME_HOURLY[1]:03d})"
    else:
        tag = ""
    if _TIME_LEAD_H > 0:
        return f" · forecast +{_TIME_LEAD_H} h" + tag
    return " · archive" + tag


def _ua_source(when):
    """The upper-air family's source line: which meteorology actually
    filled the frame — decided AFTER the blend ran, because the forecast
    consensus is a TRY, and the plate must name what happened, not what
    was hoped. Live pages come through with when='' and read exactly as
    they always have."""
    if _TIME_MODEL == "ecmwf":
        return "ECMWF IFS 0.25° (open data)" + when
    if _TIME_MODEL == "gfs":
        return "GFS 0.25° (single model)" + when
    if _forecast_frame():
        return ("GFS 0.25° + ECMWF IFS consensus (open data)" if _EC_USED
                else "GFS 0.25°") + when
    # The analysis-side plate used to end "+ECMWF at forecast hours" (Evan,
    # looking at the live page: "it doesn't mention the ecmwf") — the Euro
    # joins only at forecast hours, and cannot honestly join sooner: open
    # data posts ~7-9 h behind its cycle, so at an observed hour its
    # shortest lead is a stale forecast, and folding that into a fresh
    # obs-pinned analysis would degrade it. The pointer went on 2026-09-16
    # with the forecast half of the Browse view's time rail: the pages this
    # plate rides (live and archive) can no longer reach a forecast hour,
    # and ECMWF is its own model on the Products view's model page.
    return "GFS 0.25° · ICON-EU + NAM 3 km where they reach" + when


def _model_sfc_base():
    """The single-model surface family's source base — which model's own
    2 m/10 m fields a solo frame carries."""
    return ("ECMWF IFS 0.25° surface (open data)"
            if _TIME_MODEL == "ecmwf" else "GFS 0.25° surface")


def _release_engine(wm):
    """reset_engine plus the clock. ANALYSIS_DT is CLI-scoped state that
    reset_engine deliberately leaves alone, and a globe build that borrowed
    the engine for another hour must not leave the whole process living in
    last Tuesday."""
    wm.reset_engine()
    wm.ANALYSIS_DT = None


def _frame_suffix():
    """What a time-browsed build appends to its basename ('' live), so a
    frame files beside the live page without ever overwriting it — the
    valid hour, and the model's tag when one was picked (frame_stem's own
    naming, restated for the emit path)."""
    if _TIME_TARGET is None:
        return ""
    return (f"_v{_TIME_TARGET:%Y%m%d%H}"
            + MODEL_STEM_TAG.get(_TIME_MODEL, ""))


def _single_model():
    """True when the frame is one model's own solution — a gfs/ecmwf pick
    at any hour, or a blend frame on the forecast side (where the
    analysis-only tiers sit out regardless). Single-model frames ship no
    tiers, no insets and no observations: the page is the model, whole."""
    return _TIME_TARGET is not None and (_TIME_MODEL != "blend"
                                         or _TIME_LEAD_H > 0)


def _meta_valid():
    """The 'valid' line every page wears: the TARGET hour when browsing —
    that is the claim the page makes — else now, the analysis hour."""
    from datetime import datetime, timezone
    t = _TIME_TARGET or datetime.now(timezone.utc)
    return t.strftime("%d %b %Y %HZ")


NO_CLIMO = ("no climatology to subtract at this level (it is not one of the "
            "normals that ship, and the one-time fetch from NOAA PSL has not "
            "gone through — the Engine log says why)")


def _derive(variable, level_pa, grid_x, grid_y, u, v, temp, rh, hgt=None):
    """The chart's own variable dispatch, function for function — every
    branch mirrors generate_upper_air_map's `variable ==` ladder and calls
    the same engine function (pinned by test_meso_global's tripwire)."""
    import weather_maps as wm
    if variable == "wind_speed":
        return wm.compute_wind_speed(u, v)
    if variable == "vorticity":
        return wm.compute_vorticity(u, v, grid_y, grid_x)
    if variable == "relative_humidity":
        return rh
    if variable == "temp_advection":
        return wm.temperature_advection_khr(temp, u, v, grid_x, grid_y)
    if variable == "moisture_advection":
        return wm.moisture_advection_gkghr(temp, rh, u, v,
                                           grid_x, grid_y, level_pa)
    if variable == "dewpoint":
        return wm.compute_dewpoint(temp, rh)
    if variable == "temperature":
        return temp - 273.15
    if variable == "theta_e":
        return wm.compute_theta_e(temp, rh, level_pa)
    if variable in ("height_anomaly", "temp_anomaly"):
        import fb_climo
        from datetime import datetime, timezone
        when = _TIME_TARGET or datetime.now(timezone.utc)
        norm = fb_climo.normal_on_grid(
            "hgt" if variable == "height_anomaly" else "air",
            level_pa / 100.0, when, grid_x, grid_y)
        # TWO WAYS THIS CHART HAS NOTHING TO SUBTRACT, AND THEY ARE NOT THE
        # SAME TROUBLE. One is ours to wait out (the climatology is fetched
        # once, ever, and that fetch has not gone through); the other is the
        # model, which posted no heights at this level. Said as one message
        # they sent a reader to NOAA PSL over a model's missing field.
        if variable == "height_anomaly" and hgt is None:
            raise RuntimeError("this frame's model posts no height field at "
                               "this level, so there is no anomaly")
        if norm is None:
            raise RuntimeError(NO_CLIMO)
        return wm.anomaly_display(
            hgt, temp, norm, variable,
            grid_res=abs(float(np.asarray(grid_x)[0, 1]
                               - np.asarray(grid_x)[0, 0])))
    if variable == "vertical_velocity":
        if wm._UA_OMEGA is None:
            raise RuntimeError("this frame's model posts no vertical "
                               "velocity at this level")
        return wm.omega_display(wm._UA_OMEGA)
    if variable == "divergence":
        return wm.compute_divergence(u, v, grid_y, grid_x)
    if variable == "frontogenesis":
        return wm.frontogenesis_700hPa(temp, u, v, grid_y, grid_x,
                                       level_pa=level_pa)
    raise ValueError(f"no globe derivation for {variable}")


def _sample_cmap(name):
    from matplotlib import colormaps
    cm = colormaps[name]
    return [[int(round(c * 255)) for c in cm(t)[:3]]
            for t in np.linspace(0.0, 1.0, 24)]


def _wv_ramp():
    """The chart's custom WV colormap, built with the SAME node arithmetic
    the RH-simulation branch uses and sampled densely (48 stops) so its
    sharp white/blue node structure survives the viewer's interpolation."""
    from matplotlib.colors import LinearSegmentedColormap
    wv_levels = np.array([0, -15.5, -30, -47, -75, -100, -109])
    C_RED = (1.0, 0.0, 0.0); C_YELLOW = (1.0, 1.0, 0.0)          # noqa: E702
    C_BLUE = (0.0, 0.0, 1.0); C_WHITE = (1.0, 1.0, 1.0)          # noqa: E702
    C_GREEN = (0.0, 0.5, 0.0); C_TEAL = (0.0, 1.0, 1.0)          # noqa: E702
    C_LB = (0.5, 0.5, 1.0)
    span = wv_levels.max() - wv_levels.min()
    nodes = np.flip((wv_levels - wv_levels.min()) / span)
    node_colors = [C_RED, C_YELLOW, C_BLUE, C_WHITE,
                   C_GREEN, C_TEAL, C_LB][::-1]
    nodes[0] = 0.0; nodes[-1] = 1.0                              # noqa: E702
    cm = LinearSegmentedColormap.from_list(
        "custom_wv_cmap", list(zip(nodes, node_colors)))
    return [[int(round(c * 255)) for c in cm(t)[:3]]
            for t in np.linspace(0.0, 1.0, 48)]


def _vort_marks(grid_x, grid_y, vort):
    """The chart's vort-max picker: local maxima of the field under a
    15-cell maximum filter, kept above 10 units — the same yellow-X rule
    plot_vort_max draws, returned as geometry (tripwired literals)."""
    from scipy.ndimage import maximum_filter
    vm = maximum_filter(vort, size=15)
    local = (vort == vm) & (vort > 10)
    ys, xs = np.where(local)
    return [{"lon": float(grid_x[y, x]), "lat": float(grid_y[y, x]),
             "v": float(vort[y, x])} for y, x in zip(ys, xs)]


# Where the planet genuinely gets sharper: the regions whose local models
# ride the global tier ladder. An inset re-runs the SAME blend on the
# region's own extent, where blend_grid_res drops to 0.1° and the NAM 3 km
# nest / ICON-EU land on a grid fine enough to show what they know. The
# inset ships as its own tile at a 0.1° wire; the viewer feathers its edges
# into the world tile and answers the hover from it (smallest tile first),
# so zooming into CONUS or Europe reads the regional model, seam blended.
INSETS = [
    ("CONUS", [-125.0, -66.5, 20.0, 50.0]),
    ("Europe", [-25.0, 45.0, 35.0, 71.0]),
]


def _inset_tiles(level_pa, variable=None, fmeta=None, wv=False):
    """High-res inset tiles for the current build. Runs INSIDE the caller's
    engine borrow (after _point_global, before the final reset): each inset
    re-points EXTENT at its region, blends at the region's own resolution,
    derives the same field, and restores nothing — the caller's finally
    resets the engine for everyone. Field-sharpening only: contour ladders,
    jets, streaks and obs all stay on the world tile, or every line would
    draw twice a half-pixel apart."""
    import weather_maps as wm
    out = []
    for label, ext in INSETS:
        try:
            wm.EXTENT[:] = list(ext)
            grid_x, grid_y, hgt, u, v, temp, rh = wm.blend_upper_air_models(
                level_pa, list(ext))
            if grid_x is None or u is None:
                continue
            fld = None
            fm = None
            if wv:
                fld = np.interp(np.clip(rh, 0, 100),
                                WV_RH_POINTS, WV_TEMP_POINTS)
                fm = dict(fmeta or {})
            elif variable is not None:
                fld = _derive(variable, level_pa, grid_x, grid_y,
                              u, v, temp, rh, hgt=hgt)
                fm = dict(fmeta or {})
            src = getattr(wm, "_UA_SOURCE_TAG", "") or "GFS"
            out.append(_tile(
                grid_x, grid_y, u, v, name=label, source=src,
                field=fld, fmeta=fm, step_deg=0.1))
            logging.info("global inset %s: %s ready", label, src)
        except Exception as e:                                 # noqa: BLE001
            logging.warning("global inset %s skipped (%s)", label, e)
    return out


def _point_global(wm, us):
    """Re-target the engine at the global sector, poles included."""
    us.apply_sector(us.GLOBAL_SECTOR)
    us._apply_region_patches()
    # The world CHART frames at ±85 — a PlateCarree aspect choice, not a
    # data one. The globe and its polar discs show the pole, so the DATA
    # PATH widens the display grid; the sector table is untouched.
    wm.EXTENT[:] = [-180.0, 180.0, -89.5, 89.5]


def _height_lines(grid_x, grid_y, hgt, level_pa):
    """The chart's own dam ladder, traced as polylines for the viewer.

    The levels come from weather_maps.upper_air_height_levels — the SAME
    ladder draw_isobars contours on the drawn chart — and the tracing runs on
    the wire-thinned grid, so the lines carry exactly the detail the shipped
    field can answer for. contourpy is matplotlib's own contour engine
    called directly: geometry out, nothing rasterized."""
    import contourpy
    import weather_maps as wm
    levels = wm.upper_air_height_levels(level_pa)
    if levels is None or hgt is None:
        return []
    sx, sy = fb_meso_web._thin(grid_x, grid_y, fb_meso_web.WIRE_STEP_DEG)
    gx = np.asarray(grid_x)[::sy, ::sx]
    gy = np.asarray(grid_y)[::sy, ::sx]
    dam = np.asarray(hgt, dtype="float64")[::sy, ::sx] / 10.0
    cg = contourpy.contour_generator(gx, gy, np.ma.masked_invalid(dam))
    out = []
    for lvl in levels:
        for seg in cg.lines(float(lvl)):
            seg = np.asarray(seg)
            if seg.shape[0] < 4:
                continue                    # grid-cell specks, not contours
            # Every 2nd vertex, keeping the true endpoint: the line follows
            # a half-degree grid, so this halves the payload for a bend the
            # eye cannot see at any zoom the viewer offers.
            pts = seg[::2]
            if not np.array_equal(pts[-1], seg[-1]):
                pts = np.vstack([pts, seg[-1]])
            out.append({"dam": float(lvl), "pts": pts.tolist()})
    return out


def _trace_axes(grid_x, grid_y, jca):
    """The chart's OWN axis tracer, run for geometry: weather_maps.
    trace_jet_axes gets a throwaway PlateCarree axes that is never rendered
    (a bare Figure, no canvas — safe off the UI thread) and hands back the
    traced trajectories as constant-class runs. Same streamplot params,
    same dedupe, same clip, same per-vertex class coloring the drawn
    charts carry — because it is the same function."""
    import cartopy.crs as ccrs
    from matplotlib.figure import Figure
    import weather_maps as wm
    if jca["cls_grid"] is None or not jca["cores"]:
        return []
    fig = Figure(figsize=(18, 11))
    ax = fig.add_subplot(1, 1, 1, projection=ccrs.PlateCarree())
    ax.set_extent(list(wm.EXTENT), crs=ccrs.PlateCarree())
    traced = wm.trace_jet_axes(ax, grid_x, grid_y, jca, list(wm.EXTENT))
    out = []
    for t in traced:
        for run in t["runs"]:
            out.append({"pts": run["pts"], "cls": run["cls"],
                        "arrow": bool(run.get("arrow"))})
    return out


def _trace_shortwaves(grid_x, grid_y, u, v, hgt, level_pa):
    """The chart's OWN trough/ridge tracer, run for geometry: weather_maps.
    draw_shortwave_axes on a throwaway PlateCarree axes (the _trace_axes
    pattern), harvested through the engine's _AXES_DEBUG_SINK — each kept
    axis back as lon/lat points BEFORE the ridge's zigzag dress, which
    the viewer applies in pixels.

    Height-curvature only: the engine places axes off hgt alone (u/v ride
    for its TC gate), so nothing extra is fetched — the classification
    that wants a second temperature blend is the jets', not this.

    The chart's own native-engine protections travel: the 28° seed floor
    (seed-only, so a real trough may still dig equatorward) and TC
    suppression — on a world frame there is almost always a warm core
    somewhere that must not grow a trough axis. max_axes is raised from
    the chart's 6: that budget portions a CONUS frame, and a planet
    holds both hemispheres' wave trains at once.
    """
    import cartopy.crs as ccrs
    from matplotlib.figure import Figure
    import weather_maps as wm
    if hgt is None or level_pa not in (50000, 70000):
        return []
    # The global blend pads its OWN seam: the wire grid runs
    # −180.5..180.25 — 360.75° of longitude, the seam columns duplicated
    # at both ends. The engine pads the seam itself for a wrapping
    # domain, and scipy refuses the doubly-padded, overlapping axis
    # ("strictly ascending", found on the first real build; every
    # synthetic grid was clean). Hand it ONE clean wrap: the columns on
    # [−180, 180). Bounded extents pass through whole.
    cols = (grid_x[0, :] >= -180.0) & (grid_x[0, :] < 180.0)
    if not cols.all() and cols.sum() >= 8:
        grid_x, grid_y = grid_x[:, cols], grid_y[:, cols]
        u, v, hgt = u[:, cols], v[:, cols], hgt[:, cols]
    # The engine's stereographic working plane centres on ONE pole for a
    # wrapping domain — sound for the polar discs and every bounded
    # sector it was built on, degenerate for a frame holding both poles
    # at once (the far hemisphere blows up off the plane and nothing
    # seeds; measured: a full-globe call returns zero axes over a wave
    # train it happily traces per hemisphere). So a both-poles extent
    # runs the engine per hemisphere, each band wrapping its OWN pole,
    # cut at ±15°: the 28° seed floor owns the tropics anyway, and the
    # margin keeps a trough digging to 20° from clipping at a band edge.
    ext = list(wm.EXTENT)
    bands = ([(15.0, ext[3]), (ext[2], -15.0)]
             if ext[2] < -60.0 and ext[3] > 60.0 else
             [(ext[2], ext[3])])
    out = []
    prior = wm._AXES_DEBUG_SINK
    try:
        for lat0, lat1 in bands:
            rows = (grid_y[:, 0] >= lat0) & (grid_y[:, 0] <= lat1)
            if rows.sum() < 8:
                continue
            wm.EXTENT[:] = [ext[0], ext[1], float(lat0), float(lat1)]
            fig = Figure(figsize=(18, 11))
            ax = fig.add_subplot(1, 1, 1, projection=ccrs.PlateCarree())
            ax.set_extent(list(wm.EXTENT), crs=ccrs.PlateCarree())
            sink = []
            wm._AXES_DEBUG_SINK = sink
            try:
                wm.draw_shortwave_axes(
                    ax, grid_x[rows], grid_y[rows], u[rows], v[rows],
                    hgt[rows], level_pa, "wind_speed", min_seed_lat=28.0,
                    seed_lat_only=True, tc_suppress=True,
                    max_axes=16, key_into=[])
            except Exception as e:                             # noqa: BLE001
                logging.warning("global shortwave axes skipped for lat "
                                "%s..%s (%s)", lat0, lat1, e)
                continue
            out.extend({"kind": a["kind"],
                        "pts": [[float(p[0]), float(p[1])]
                                for p in a["pts"]]}
                       for a in sink if len(a.get("pts", [])) >= 2)
    finally:
        wm._AXES_DEBUG_SINK = prior
        wm.EXTENT[:] = ext
    return out


def _streak_lines(grid_x, grid_y, jca, level_pa):
    """The chart's per-class isotach streak ladders, as geometry: the
    class-masked streak_base off the seam, the fill ladder trimmed to each
    class's span, and the chart's own grayscale ramp riding each line —
    gray by design, because isotachs are speed and the axis is the jet
    (the chart's words). Traced on the wire-thinned grid like the height
    contours."""
    import contourpy
    import weather_maps as wm
    if jca["cls_grid"] is None or jca["streak_base"] is None:
        return []
    sx, sy = fb_meso_web._thin(grid_x, grid_y, fb_meso_web.WIRE_STEP_DEG)
    gx = np.asarray(grid_x)[::sy, ::sx]
    gy = np.asarray(grid_y)[::sy, ::sx]
    out = []
    for cid in (wm.JET_AJ, wm.JET_PFJ, wm.JET_STJ):
        name = wm.JET_CLASS_NAMES.get(cid, "")
        fld = np.where(jca["cls_grid"] == cid, jca["streak_base"], np.nan)
        if not np.isfinite(fld).any():
            continue
        lo, hi = float(np.nanmin(fld)), float(np.nanmax(fld))
        # jet_streak_levels, NOT the fill ladder: a few rungs off the CORE
        # floor per class. The chart contours every colorbar rung and that
        # is right for a sector with one or two jets in it; a world frame
        # holds every jet on Earth, and every-rung there is thousands of
        # rings over the field they annotate (measured: 2,479). The sparse
        # ladder is the original streak logic, kept per Evan (2026-08-29).
        lv = [float(v) for v in wm.jet_streak_levels(level_pa, cid, hi)
              if lo < float(v) <= hi]
        if not lv:
            continue
        grays = wm.streak_line_grays(lv)
        f2 = fld[::sy, ::sx]
        cg = contourpy.contour_generator(gx, gy, np.ma.masked_invalid(f2))
        for v, g in zip(lv, grays):
            gval = round(float(g[0]), 3)
            for seg in cg.lines(float(v)):
                seg = np.asarray(seg)
                if seg.shape[0] < 3:
                    continue
                pts = seg[::2]
                if not np.array_equal(pts[-1], seg[-1]):
                    pts = np.vstack([pts, seg[-1]])
                out.append({"kt": int(round(v)), "cls": name, "g": gval,
                            "pts": pts.tolist()})
    return out


def _jet_max_ovals(grid_x, grid_y, jca, level_pa):
    """The chart's green jet-max ovals, as geometry: one closed isotach per
    STAR, bounded by weather_maps.jet_max_oval — the same compute half
    hatch_jet_max draws from, so the star set and the oval set stay the
    same set on the globe as on the chart. Same inputs the chart hands
    it: the class-BLIND streak_base (class edges slice real jets into
    arcs) and the fill ladder on the level's design ceiling, walked in
    the chart's core order with one rung ledger between calls.

    Traced at full grid resolution, not the wire grid: an oval is a few
    degrees across, and it is the one ring on the page whose shape IS
    the statement. `seed` rides along so a demoted star's oval waits for
    the same zoom its star does."""
    import contourpy
    import weather_maps as wm
    base = jca.get("streak_base")
    if jca["cls_grid"] is None or base is None or not jca["cores"]:
        return []
    levels = wm.jet_fill_levels(jca["wind_kts"],
                                230 if level_pa == 20000 else 200)
    rung = np.full(np.shape(base), np.nan)
    gx, gy = np.asarray(grid_x), np.asarray(grid_y)
    out = []
    for c in jca["cores"]:
        try:
            oval = wm.jet_max_oval(gx, gy, base, c["lon"], c["lat"],
                                   levels, rung_out=rung)
        except Exception as e:                                 # noqa: BLE001
            logging.warning("global jet max oval skipped at (%.1f, %.1f): "
                            "%s", c["lat"], c["lon"], e)
            continue
        if oval is None:
            continue
        b, mine, sub = oval
        # The ring belongs to every star inside it, not to whichever core
        # reached the ledger first: a demoted secondary max that claims
        # the region ahead of its seeded neighbor must not zoom-gate the
        # oval off the primary max on a world frame.
        seeded = bool(c.get("seed", True))
        if not seeded:
            for o in jca["cores"]:
                if not o.get("seed", True):
                    continue
                oj = int(np.argmin(np.abs(gx[0, :] - float(o["lon"]))))
                oi = int(np.argmin(np.abs(gy[:, 0] - float(o["lat"]))))
                if mine[max(oi - 3, 0):oi + 4, max(oj - 3, 0):oj + 4].any():
                    seeded = True
                    break
        # Contour the region's own window, not the planet, per oval.
        ii, jj = np.where(np.isfinite(sub))
        i0, i1 = max(ii.min() - 1, 0), ii.max() + 2
        j0, j1 = max(jj.min() - 1, 0), jj.max() + 2
        cg = contourpy.contour_generator(
            gx[i0:i1, j0:j1], gy[i0:i1, j0:j1],
            np.ma.masked_invalid(sub[i0:i1, j0:j1]))
        for seg in cg.lines(float(b)):
            seg = np.asarray(seg)
            if seg.shape[0] < 4:
                continue
            out.append({"kt": float(b), "peak": float(c["kt"]),
                        "seed": seeded,
                        "closed": bool(np.allclose(seg[0], seg[-1])),
                        "pts": seg.tolist()})
    return out


def build_tile(level_pa):
    """The blended global field at `level_pa`, as one fb_meso_web data tile.

    Holds the ENGINE: weather_maps' module globals are re-pointed for the
    global sector and restored via reset_engine on every exit path — callers
    serialize this against chart renders exactly as they do the stitch.

    Raises rather than returning a placeholder when the blend comes back
    empty: a bare "no field" error surfaces on the panel's status line, and a
    calm-looking fabricated field would not.
    """
    import weather_maps as wm
    import us_weather_maps as us

    _release_engine(wm)
    try:
        _point_global(wm, us)
        when = _apply_time(wm, us)
        grid_x, grid_y, hgt, u, v, _temp, _rh = _blend_upper(level_pa)
        if grid_x is None or u is None or v is None:
            raise RuntimeError(
                "the global blend produced no field (upstream models "
                "unavailable)")

        # The chart's own jet analysis, through the shared compute seam.
        # The classification wants the 500-hPa temperature, which is a
        # second blend — the same second fetch the drawn chart makes. Its
        # failure degrades to a field without stars rather than no field:
        # partial truth drawn plainly beats an error for the half that
        # worked (the stitch's skipped-region rule, applied to a fetch).
        cores, axes, streaks, jmax = [], [], [], []
        if level_pa in (30000, 20000):
            temp_500 = None
            try:
                t5 = _blend_upper(50000)
                temp_500 = t5[5] if t5 is not None else None
            except Exception:                                  # noqa: BLE001
                logging.warning("global field: 500-hPa temperature blend "
                                "failed; cores unclassified, so unmarked")
            if temp_500 is not None:
                # The classes read the dynamic tropopause -- the engine's
                # own 2 PVU fetch, at the hour _apply_time aimed it at (see
                # wm.STJ_THETA_DT_MIN_K) -- or fall back to the thermal
                # proxy when it cannot be had. An ECMWF pick borrows the
                # GFS's only while two models still agree on the breaks.
                theta_dt = None
                if not (_TIME_MODEL == "ecmwf"
                        and _TIME_LEAD_H > wm.DT_BORROW_MAX_LEAD_H):
                    theta_dt = wm.fetch_dynamic_tropopause(grid_x, grid_y)
                jca = wm.jet_core_analysis(grid_x, grid_y, hgt, u, v,
                                           temp_500, level_pa,
                                           theta_dt=theta_dt)
                cores = [{"lon": c["lon"], "lat": c["lat"], "kt": c["kt"],
                          "cls": wm.JET_CLASS_NAMES.get(c["cls"], ""),
                          "superposed": bool(c.get("superposed", False)),
                          # seeded maxima are the map; the demoted
                          # secondary stars wait for zoom in the viewer
                          "seed": bool(c.get("seed", True))}
                         for c in jca["cores"]]
                axes = _trace_axes(grid_x, grid_y, jca)
                streaks = _streak_lines(grid_x, grid_y, jca, level_pa)
                jmax = _jet_max_ovals(grid_x, grid_y, jca, level_pa)

        # NOT _UA_SOURCE_TAG: the engine's tag names the LAST tier blended
        # over the base ("NAM 3 km/GFS"), which is the truth over the nest
        # and the wrong claim over Africa. A global tile answers for the
        # whole planet, so it names what actually filled it — the full
        # ladder, one picked model, or the forecast consensus (_ua_source).
        src = _ua_source(when)
        logging.info("global field: %s at %d mb ready, %d jet core(s), "
                     "%d jet max oval(s) (last tier tag: %s)", src,
                     level_pa // 100, len(cores), len(jmax),
                     getattr(wm, "_UA_SOURCE_TAG", ""))
        # The wind view's isotachs — except at the jet levels, whose
        # per-class streak ladders ARE the isotach family; a second full
        # set there would double-ink every jet on Earth. The ink samples
        # the viewer's own wind fill: the theme ramp (fb_meso_web's
        # WIND_CMAP) on the same floor_kt..max(60, max) span the page
        # paints the speed with, so each isotach matches its rung.
        iso, iso_unit, iso_step = ([], "", None)
        if level_pa not in (30000, 20000):
            spd_kt = np.hypot(u, v) * 1.943844
            iso, iso_unit, iso_step = _field_isolines(
                "wind_speed", grid_x, grid_y, spd_kt,
                cmap=fb_meso_web.WIND_CMAP,
                lo=fb_meso_web.WIND_FILL_FLOOR_KT,
                hi=max(60.0, float(np.nanmax(spd_kt))))
        t = _tile(grid_x, grid_y, u, v,
                             name=GLOBAL_TILE_NAME, source=src,
                             axes=axes, cores=cores, streaks=streaks,
                             jmax=jmax,
                             hgt_lines=_height_lines(grid_x, grid_y,
                                                     hgt, level_pa),
                             step_deg=0.25,
                             iso=iso, iso_unit=iso_unit, iso_step=iso_step,
                             swax=_trace_shortwaves(grid_x, grid_y, u, v,
                                                    hgt, level_pa))
        # Insets exist to carry the NAM/ICON-EU detail; a single-model
        # frame (a model pick, or any forecast) has no tiers, so a 0.1°
        # regrid of the same field would invent sharpness the model never
        # produced. Blend-archive frames keep them — the tiers blend at
        # the archive hour like everything else.
        t["_insets"] = [] if _single_model() else _inset_tiles(level_pa)
        return t
    finally:
        _release_engine(wm)



def _relief_meta(meta):
    """Add the state maps' relief base to a page's meta, once. Every globe
    emit goes through here so no product can ship without its terrain."""
    pic, ext = _relief_image()
    if pic:
        import base64
        meta = dict(meta or {})
        meta["relief"] = ("data:%s;base64," % RELIEF_MIME
                          + base64.b64encode(pic).decode("ascii"))
        meta["relief_extent"] = ext
    return meta


def emit(out_dir, level_pa, tile=None):
    """Write the global viewer for `level_pa` into `out_dir`; returns the path.

    Named global_<mb>mb so it sits beside stitched_<mb>mb in the same dated
    globe/ folder without ever colliding with it — they are different claims
    about the same air, and both deserve to exist at once.
    """
    if tile is None:
        tile = build_tile(level_pa)
    mb = level_pa // 100
    tiles = [tile] + (tile.pop("_insets", None) or [])
    return fb_meso_web.emit(
        out_dir, f"global_{mb}mb" + _frame_suffix(), tiles,
        meta=_relief_meta({"title": f"Global {mb} mb Wind",
              "source": f"{tile.get('source', '')} · jet streaks & axes",
              "valid": _meta_valid()}))


# The upper-air temperature charts' isotherm family: 5 °C rungs traced
# over the fill, inked by sign the way an analyst draws them — red above
# freezing, blue below, and the 0 °C line itself bold purple, flagged
# `key` so the viewer never thins it out of a zoom and names it at every
# level. Thin lines in the height ladder's weight class; the viewer cases
# each in white, which is what keeps a blue rung legible over the blue
# end of its own fill.
UA_ISOTHERM_STEP = 5.0
UA_ISO_WARM = "#cc2222"     # above 0 °C
UA_ISO_ZERO = "#7d2ae8"     # the freezing line, bold
UA_ISO_COLD = "#2244cc"     # below 0 °C


def _ua_isotherms(grid_x, grid_y, temp_c):
    """5 °C isotherms for the upper-air temperature charts, as geometry.

    The ladder covers the FIELD's own span (multiples of 5) rather than
    the colorbar's: 500 mb lives around -20 with nothing warm of +6 on
    the bar, 850 mb crosses freezing almost everywhere — the rungs the
    planet actually holds are the rungs that trace. Sign picks the ink;
    0 °C rides the `key` flag, which the viewer draws bold and labels at
    every zoom.
    """
    f = np.asarray(temp_c, dtype="float64")
    if not np.isfinite(f).any():
        return []
    step = UA_ISOTHERM_STEP
    lo, hi = float(np.nanmin(f)), float(np.nanmax(f))
    levels = [v for v in np.arange(math.floor(lo / step) * step,
                                   hi + step / 2.0, step)
              if lo < v < hi]

    def _ink(v):
        if v > 0:
            return UA_ISO_WARM
        return UA_ISO_ZERO if v == 0 else UA_ISO_COLD

    lines = _contour_lines(grid_x, grid_y, f, levels, key="v", color=_ink)
    for ln in lines:
        if ln["v"] == 0.0:
            ln["key"] = True
    return lines


def _field_rungs(grid_x, grid_y, fld, step, floor=None, levels=None,
                 key=None, color=None):
    """Rungs of a fill's own field: multiples of `step` across the
    field's span (from `floor` up, where a family only reads above a
    threshold), or an explicit `levels` ladder for the family whose rungs
    sit off the step grid (RH's 30/50/70/90 ride a 20 spacing). Either
    way only rungs strictly inside the field trace. Without a `color`
    the viewer draws these dashed dark in white casing (the SST
    treatment); with one each line ships its ink and draws solid, cased
    white. A `key` rung draws bold and named at every zoom."""
    f = np.asarray(fld, dtype="float64")
    if not np.isfinite(f).any():
        return []
    lo, hi = float(np.nanmin(f)), float(np.nanmax(f))
    ladder = (levels if levels is not None else
              np.arange(math.floor(lo / step) * step, hi + step / 2.0, step))
    levels = [v for v in ladder
              if lo < v < hi and (floor is None or v >= floor)]
    lines = _contour_lines(grid_x, grid_y, f, levels, key="v", color=color)
    if key is not None:
        for ln in lines:
            if ln["v"] == key:
                ln["key"] = True
    return lines


def _ramp_hue(cmap, lo, hi):
    """The fill's own colorbar as a line ink: the product colormap sampled
    at the rung's OWN value on the fill's lo..hi span — the same rule
    draw_labeled_isotherms uses on the surface chart, so a line matches
    its rung on the colorbar."""
    from matplotlib import colormaps
    cm = colormaps[cmap]
    span = max(float(hi) - float(lo), 1e-9)

    def _hue(v):
        t = min(max((float(v) - float(lo)) / span, 0.0), 1.0)
        return "#%02x%02x%02x" % tuple(int(round(c * 255))
                                       for c in cm(t)[:3])
    return _hue


def _field_isolines(variable, grid_x, grid_y, fld, cmap=None, lo=None,
                    hi=None):
    """The product fill's own contour family, as (iso, unit, step) for the
    tile — ([], "", None) for the fills that stay fill-only.

    Who gets lines and who does not is an analyst's call, not a loop over
    the table: temperature and dewpoint get their 5 °C ladders, wind gets
    20-kt isotachs from 40 kt up (below that is fill, not feature), RH
    gets the 30/50/70/90 saturation rungs with 70 as the key, and theta-e
    gets 5 K rungs for reading ridge axes. The signed cellular fields —
    vorticity, the advections, frontogenesis, divergence — stay fill-only
    on purpose: their structure lives at grid scale, and a traced ladder
    over them is spaghetti, not analysis.

    Ink: temperature wears its sign inks (see _ua_isotherms); wind and
    theta-e ride their fill's own colorbar via _ramp_hue when the caller
    hands the ramp (cmap + lo/hi), solid and white-cased in the viewer;
    RH and dewpoint stay the dashed dark family — BuGn's rung colors are
    too close to their own fill for a line to earn its ink there.

    RH and theta-e trace a Gaussian-smoothed copy (the engine's own
    nan-aware filter; the FILL keeps the raw field) because both carry
    real structure at grid scale that a LINE family cannot wear — a
    contour that wiggles with every cell buries the synoptic axis it
    exists to show.
    """
    import weather_maps as wm
    hue = _ramp_hue(cmap, lo, hi) if cmap is not None else None
    if variable == "temperature":
        return (_ua_isotherms(grid_x, grid_y, fld), "°C", UA_ISOTHERM_STEP)
    if variable == "dewpoint":
        return (_field_rungs(grid_x, grid_y, fld, 5.0), "°C", 5.0)
    if variable == "wind_speed":
        return (_field_rungs(grid_x, grid_y, fld, 20.0, floor=40.0,
                             color=hue),
                " kt", 20.0)
    if variable == "relative_humidity":
        return (_field_rungs(grid_x, grid_y, wm._nan_gaussian(fld, 2.0),
                             20.0, levels=(30.0, 50.0, 70.0, 90.0),
                             key=70.0),
                "%", 20.0)
    if variable == "theta_e":
        return (_field_rungs(grid_x, grid_y, wm._nan_gaussian(fld, 2.0),
                             5.0, color=hue),
                "K", 5.0)
    return [], "", None


def build_product_tile(subcommand):
    """One UPPER-AIR chart product as a global data tile: the blend at its
    level, the chart's own derivation over it, the chart's own colormap
    sampled as the ramp, the level's height ladder, and u/v riding for the
    barbs and the readout. Same engine-borrow rules as build_tile."""
    import weather_maps as wm
    import us_weather_maps as us
    level_pa, variable, cmap, label, lo, hi = UA_PRODUCTS[subcommand]
    # THE CLIMATOLOGY IS ASKED FIRST. It is the one input that can be missing
    # for good (fetched once from NOAA PSL, and that server has its bad days),
    # and _derive asks for it LAST — after the blend has pulled GFS, the RRFS
    # nest and ICON-EU down the wire. An anomaly that cannot be drawn should
    # cost a cache read to find out about, not a model fetch; the answer is
    # memoized, so _derive's own ask a minute later is free.
    if variable in ("height_anomaly", "temp_anomaly"):
        import fb_climo
        if not fb_climo.available(
                "hgt" if variable == "height_anomaly" else "air",
                level_pa / 100.0):
            raise RuntimeError(NO_CLIMO)
    _release_engine(wm)
    try:
        _point_global(wm, us)
        when = _apply_time(wm, us)
        wm.UA_WANT_OMEGA = (variable == "vertical_velocity")
        try:
            grid_x, grid_y, hgt, u, v, temp, rh = _blend_upper(level_pa)
        finally:
            wm.UA_WANT_OMEGA = False
        if grid_x is None or u is None or v is None:
            raise RuntimeError(
                "the global blend produced no field (upstream models "
                "unavailable)")
        fld = _derive(variable, level_pa, grid_x, grid_y, u, v, temp, rh,
                      hgt=hgt)
        src = _ua_source(when)
        logging.info("global %s: %s at %d mb ready",
                     subcommand, variable, level_pa // 100)
        step = UA_TICK_STEPS.get(subcommand, 0)
        fm = {"label": label, "lo": float(lo), "hi": float(hi),
              "ramp": _sample_cmap(cmap),
              # which ends of the viewer's colorbar are pointed: the chart
              # extends both, but RH is bounded 0-100 and has nowhere to go
              "extend": ("neither" if variable == "relative_humidity"
                         else "both"),
              "ticks": ([float(t) for t in
                         np.arange(lo, hi + step / 2.0, step)]
                        if step else [])}
        # The fill's own contour family, where the fill has one (see
        # _field_isolines). World tile only, like every other line family
        # (see _inset_tiles): an inset re-trace would draw each rung
        # twice a half-pixel apart.
        iso, iso_unit, iso_step = _field_isolines(variable, grid_x, grid_y,
                                                  fld, cmap=cmap, lo=lo,
                                                  hi=hi)
        t = _tile(
            grid_x, grid_y, u, v, name=GLOBAL_TILE_NAME, source=src,
            hgt_lines=_height_lines(grid_x, grid_y, hgt, level_pa),
            field=fld, fmeta=fm, step_deg=0.25,
            iso=iso, iso_unit=iso_unit, iso_step=iso_step,
            swax=_trace_shortwaves(grid_x, grid_y, u, v, hgt, level_pa))
        # single-model frames ship no insets (see build_tile)
        t["_insets"] = ([] if (_single_model()
                               or variable == "vertical_velocity") else
                        _inset_tiles(level_pa, variable=variable, fmeta=fm))
        return t
    finally:
        _release_engine(wm)


def build_wv_tile():
    """500wv on the globe: the RH-simulated water vapor as the fill (the
    chart's own fallback formula — RH interpolated onto brightness
    temperatures, painted through its custom WV colormap), the 500 mb
    height ladder over it, barbs, and the chart's yellow-X vorticity
    maxima with their values. Nothing fetched that the blend does not
    already carry: on a global frame the simulation is not a fallback,
    it is the only WV there is."""
    import weather_maps as wm
    import us_weather_maps as us
    _release_engine(wm)
    try:
        _point_global(wm, us)
        when = _apply_time(wm, us)
        grid_x, grid_y, hgt, u, v, _temp, rh = _blend_upper(50000)
        if grid_x is None or rh is None:
            raise RuntimeError(
                "the global blend produced no field (upstream models "
                "unavailable)")
        sim = np.interp(np.clip(rh, 0, 100), WV_RH_POINTS, WV_TEMP_POINTS)
        vort = wm.compute_vorticity(u, v, grid_y, grid_x)
        marks = _vort_marks(grid_x, grid_y, vort)
        src = _ua_source(when)
        logging.info("global 500wv: simulated WV ready, %d vort maxima",
                     len(marks))
        fm = {"label": "WV Temp (°C)", "lo": -109.0, "hi": 0.0,
              "ramp": _wv_ramp(),
              "ticks": sorted(float(t) for t in WV_TEMP_POINTS)}
        t = _tile(
            grid_x, grid_y, u, v, name=GLOBAL_TILE_NAME, source=src,
            hgt_lines=_height_lines(grid_x, grid_y, hgt, 50000),
            field=sim, fmeta=fm, marks=marks, step_deg=0.25,
            swax=_trace_shortwaves(grid_x, grid_y, u, v, hgt, 50000))
        # single-model frames ship no insets (see build_tile)
        t["_insets"] = ([] if _single_model() else
                        _inset_tiles(50000, fmeta=fm, wv=True))
        return t
    finally:
        _release_engine(wm)


# The surface analysis: the chart's own ladder and fill span.
SFC_PRODUCT = "mslp"
SFC_ISOBAR_LADDER = (950, 1050, 2)         # arange args, the chart's 2 mb
SFC_TEMP_LO, SFC_TEMP_HI = -40.0, 120.0    # °F, the chart's contourf span
# draw_labeled_isotherms' own interval, and the ladder it walks: 5 °F from
# the fill's floor to its ceiling. The chart draws these over the same
# temperature fill; the globe was the only place they were missing.
SFC_ISOTHERM_STEP = 5.0

# Wire GEOMETRY for the surface line families.
#
# A FILL ships on the half-degree wire grid because the viewer samples it
# per pixel and interpolates between nodes invisibly. A LINE does not: it
# is drawn vertex to vertex, and every vertex the wire drops is a visible
# facet in it. Tracing on the coarse grid AND then keeping every other
# point of the result — which is what this did — spent the payload in the
# worst possible place, taking the same toll on a straight run down the
# Pacific as on the kink around a frontal wave.
#
# So: contour on the tile's OWN grid (0.25° global, 0.1° on the CONUS
# inset), and take the savings back out of the vertices by shape instead
# of by count. Douglas-Peucker drops a vertex only where dropping it moves
# the line less than LINE_TOL_DEG, which keeps the bends and charges
# nothing for the straights.
#
# 0.02° ≈ 2 km. The viewer's tightest sector zoom is a few degrees across
# a ~1500 px canvas, so this is well under a pixel anywhere the page can
# be taken — and it is twice as fine as the two-decimal rounding the wire
# already applies to these points downstream.
LINE_TOL_DEG = 0.02


def _simplify(pts, tol=LINE_TOL_DEG):
    """Douglas-Peucker on a lon/lat polyline, in degrees.

    Iterative rather than recursive: a global 2-mb isobar can run tens of
    thousands of vertices around the Southern Ocean, and Python's stack is
    not the place to find that out.
    """
    n = len(pts)
    if n < 3:
        return pts
    x = np.asarray(pts[:, 0], dtype="float64")
    y = np.asarray(pts[:, 1], dtype="float64")
    keep = np.zeros(n, dtype=bool)
    keep[0] = keep[n - 1] = True
    stack = [(0, n - 1)]
    while stack:
        i, j = stack.pop()
        if j - i < 2:
            continue
        dx, dy = x[j] - x[i], y[j] - y[i]
        seg = math.hypot(dx, dy)
        px, py = x[i + 1:j] - x[i], y[i + 1:j] - y[i]
        # Perpendicular offset from the chord — or, on a closed contour
        # whose ends coincide, plain distance from the shared endpoint.
        d = (np.hypot(px, py) if seg < 1e-12
             else np.abs(px * dy - py * dx) / seg)
        k = int(np.argmax(d))
        if d[k] > tol:
            k += i + 1
            keep[k] = True
            stack.append((i, k))
            stack.append((k, j))
    return pts[keep]


def _contour_lines(grid_x, grid_y, field, levels, key="dam", tol=LINE_TOL_DEG,
                   color=None):
    """A field's contours as polylines, one entry per traced level.

    contourpy is matplotlib's own contour engine, so these are the same
    lines the drawn chart's ax.contour puts down — geometry on the wire,
    the browser draws it.
    """
    import contourpy
    gx = np.asarray(grid_x, dtype="float64")
    gy = np.asarray(grid_y, dtype="float64")
    fv = np.asarray(field, dtype="float64")
    cg = contourpy.contour_generator(gx, gy, np.ma.masked_invalid(fv))
    out = []
    for lvl in levels:
        lvl = float(lvl)
        for seg in cg.lines(lvl):
            seg = np.asarray(seg, dtype="float64")
            if seg.shape[0] < 4:
                continue                    # grid-cell specks, not contours
            pts = _simplify(seg, tol)
            if pts.shape[0] < 2:
                continue
            ln = {key: lvl, "pts": pts.tolist()}
            if color is not None:
                ln["c"] = color(lvl)
            out.append(ln)
    return out


def _isobar_band(base, field):
    """draw_isobars' beyond-the-band rungs, on the globe's own field.

    The 950-1050 ladder is the climatological middle and nothing more. The
    drawn chart extends it to cover whatever it is actually contouring —
    otherwise a 928 mb typhoon core or a 1063 mb Siberian high draws as a
    blank disc inside its last traced ring — and on a WORLD frame there is
    almost always something out past one end or the other. Same rule as
    the chart, including the doubling: the caller's step, doubled while
    the extension would run past 8 lines, because an analyst drops
    intermediate isobars in a gradient that tight rather than inking a
    solid disc.
    """
    levels = np.asarray(base, dtype="float64")
    f = np.asarray(field, dtype="float64")
    if levels.size < 2 or not np.isfinite(f).any():
        return levels
    step = levels[1] - levels[0]
    lo, hi = np.nanmin(f), np.nanmax(f)

    def _rungs(gap):
        s = step
        while gap / s > 8:
            s *= 2
        return s, int(np.ceil(gap / s))

    if lo < levels[0]:
        s, n = _rungs(levels[0] - lo)
        levels = np.concatenate([levels[0] - s * np.arange(n, 0, -1), levels])
    if hi > levels[-1]:
        s, n = _rungs(hi - levels[-1])
        levels = np.concatenate([levels, levels[-1] + s * np.arange(1, n + 1)])
    return levels


def _ga_temp_ramp():
    import weather_maps as wm
    cm = wm.get_ga_temp_cmap()
    return [[int(round(c * 255)) for c in cm(t)[:3]]
            for t in np.linspace(0.0, 1.0, 48)]


def _mslp_lines(grid_x, grid_y, g_p):
    """The chart's 2-mb isobars as polylines, labeled in mb by the viewer
    (hgt_unit).

    Traced on the BLEND's grid rather than the half-degree wire — see
    LINE_TOL_DEG for why a line and a fill do not want the same array —
    and on the chart's extended band rather than the bare 950-1050.

    No Gaussian on the way in, deliberately, and this is the one place
    the globe does not simply repeat the chart's call: draw_isobars
    smooths at sigma=3 because it contours the raw CONUS blend, whereas
    blend_surface_models already hands this field back carrying its own
    sigma=4 — which on the 0.25° global grid is a full degree, twice the
    chart's total. Smoothing it a second time would spend exactly the
    resolution this function exists to keep.
    """
    return _contour_lines(grid_x, grid_y, g_p,
                          _isobar_band(np.arange(*SFC_ISOBAR_LADDER), g_p),
                          key="dam")


def _sfc_isotherms(grid_x, grid_y, g_temp):
    """The surface chart's 5 °F ladder, worn with the temperature charts'
    sign inks rather than draw_labeled_isotherms' colormap hues: red
    above freezing, blue below, and the 32 °F line itself bold purple,
    flagged key — off the 5 °F ladder, drawn anyway, because at the
    surface it is THE line (rain/snow, frost, icing).

    The drawn chart keeps its colormap-hued family; this one used to
    mirror it, and on the globe a line sampling the SAME ramp as the fill
    beneath it read as bare white casing (Evan, 2026-09-07) — a fixed ink
    per side of freezing is what that casing was compensating for.

    Smoothed no further than the blend already smoothed it, for the same
    reason the isobars are not (see _mslp_lines).
    """
    levels = sorted({float(v) for v in
                     np.arange(SFC_TEMP_LO, SFC_TEMP_HI + 1.0,
                               SFC_ISOTHERM_STEP)} | {32.0})

    def _ink(v):
        if v == 32.0:
            return UA_ISO_ZERO
        return UA_ISO_WARM if v > 32.0 else UA_ISO_COLD

    lines = _contour_lines(grid_x, grid_y, g_temp, levels, key="v",
                           color=_ink)
    for ln in lines:
        if ln["v"] == 32.0:
            ln["key"] = True
    return lines


def _pressure_centers(grid_x, grid_y, g_p):
    """Field-derived H/L, harvested from the chart's OWN marker: the same
    mark_pressure_centers the chart falls back to wherever WPC has no hand
    analysis — which on a world frame is most of the planet — run against a
    throwaway axes and read back as geometry (letter + nearest value)."""
    import cartopy.crs as ccrs
    from matplotlib.figure import Figure
    import weather_maps as wm
    fig = Figure(figsize=(18, 11))
    ax = fig.add_subplot(1, 1, 1, projection=ccrs.PlateCarree())
    ax.set_extent(list(wm.EXTENT), crs=ccrs.PlateCarree())
    try:
        wm.mark_pressure_centers(ax, grid_x, grid_y, g_p,
                                 extent=list(wm.EXTENT))
    except Exception:                                          # noqa: BLE001
        return []
    # One text per centre, "H\n1032" style — kind on the first line, the
    # central value on the second when the marker stamped one.
    out = []
    for t in ax.texts:
        s = (t.get_text() or "").strip()
        if not s or s[0] not in "HL":
            continue
        parts = s.split("\n")
        if parts[0].strip() not in ("H", "L"):
            continue
        x, y = t.get_position()
        rec = {"lon": round(float(x), 2), "lat": round(float(y), 2),
               "k": parts[0].strip()}
        if len(parts) > 1:
            try:
                rec["mb"] = int(round(float(parts[1])))
            except ValueError:
                pass
        out.append(rec)
    return out


def _sfc_obs(buoy_obs, metar_obs, meso_obs=None):
    """The measured world, as points: NDBC buoys / C-MAN, the global AWC
    METAR cache and the IEM mesonets (fb_mesonet), in the plot-ready fields
    the engine fetched them with.

    Order is priority: the viewer's declutter hands each screen cell to the
    first station that lands in it, so the METARs claim their cells before
    the mesonets fill the rest. A mesonet record carries its network in `n`
    and a readable name in `id`: a WMO synoptic station's own id is a WIGOS
    string like 0-40-0-325 that tells a reader nothing."""
    out = []
    for kind, obs in (("buoy", buoy_obs or []), ("metar", metar_obs or []),
                      ("meso", meso_obs or [])):
        for o in obs:
            try:
                rec = {"lon": round(float(o["lon"]), 2),
                       "lat": round(float(o["lat"]), 2), "k": kind}
            except (KeyError, TypeError, ValueError):
                continue
            for wk, key, nd in (("t", "atmp_f", 0), ("d", "dewp_f", 0),
                                ("p", "pres", 1), ("wd", "wdir", 0),
                                ("ws", "wspd_kt", 0), ("c", "ceil_hft", 0),
                                ("v", "vis_mi", 2), ("sky", "sky", 0),
                                ("a", "altim_inhg", 2)):
                v = o.get(key)
                try:
                    if v is not None and np.isfinite(float(v)):
                        rec[wk] = round(float(v), nd)
                except (TypeError, ValueError):
                    pass
            sid = o.get("id") or o.get("station_id")
            if kind == "meso":
                rec["n"] = str(o.get("net") or "")
                if o.get("name"):
                    rec["nm"] = str(o["name"]).title()[:32]
                if rec["n"] == "SYNOP" and o.get("name"):
                    sid = str(o["name"]).title()
            if sid:
                rec["id"] = str(sid)[:8]
            fltcat = o.get("fltcat")
            if fltcat:
                rec["fltcat"] = str(fltcat)
            wx = o.get("wx")
            if wx:
                rec["wx"] = str(wx)[:12]
            out.append(rec)
    return out


def _sfc_gauges(wm):
    """(rows, meta) for the Precip switch: every CoCoRaHS gauge and every
    ASOS 7-group from the newest full morning (fb_asos24.combined), lightest
    first so the page draws the heaviest on top and can walk the list
    backwards to hand its labels out biggest first. ([], None) on any
    failure: the switch then has nothing to show, and the surface build is
    not held up for it."""
    try:
        import fb_asos24
        day, reps = fb_asos24.combined()
    except Exception as e:                                 # noqa: BLE001
        logging.warning("global surface: no gauge amounts (%s)", e)
        return [], None
    rows = []
    for r in reps:
        v = r.get("pcpn")
        if v is None:
            continue
        f = ((1 if r.get("trace") else 0) | (2 if r.get("suspect") else 0)
             | (4 if r.get("net") == "asos" else 0))
        rows.append([round(float(r["lon"]), 2), round(float(r["lat"]), 2),
                     round(float(v), 2), f, str(r.get("id") or "")[:12]])
    rows.sort(key=lambda x: x[2])
    meta = {"day": day.strftime("%d %b %Y"),
            "bounds": list(wm._WPC_QPF_BOUNDS),
            "colors": list(wm._WPC_QPF_COLORS), "over": "#a6a6a6",
            "src": "CoCoRaHS volunteer gauges + ASOS 12Z 24-h groups"}
    return rows, meta


def _warm_mesonet():
    """Start IEM's current-conditions table coming NOW, on a thread, so the
    obs pass finds it in the memo instead of waiting on it. The table is 50
    MB and IEM served it at a megabyte a second on 2026-10-01: 33-50 s on
    the build's critical path, after the blend, with nothing else to do.
    Started here it rides under the model fetches and the blend. fb_mesonet's
    own lock and wall clock still bound it; a pull that is not done when the
    obs pass asks is waited for exactly as before, never twice."""
    try:
        import threading
        import fb_mesonet
        threading.Thread(target=fb_mesonet.currents, daemon=True,
                         name="fb-mesonet-warm").start()
    except Exception as e:                                     # noqa: BLE001
        logging.debug("mesonet warm-up not started (%s)", e)


def _fetch_gfs_sfc_live(wm, ext):
    """The LIVE frame's GFS fringe off NOMADS' hourly file -- the road the
    time rail's off-grid hours already ride -- with UCAR's Best series as
    the fallback it always was.

    UCAR cuts the six global 0.25 deg surface fields out of its GRIB
    collection in 36-40 s (measured 2026-10-01, twice); the same six
    messages come off the grib filter in a few seconds. Same model, same
    cycle, same hour: the newest cycle whose file for this hour is posted
    is the one UCAR's 'latest' answers with."""
    hourly = None
    try:
        stamp = wm.analysis_stamp()         # 'now' on a live frame
        hourly = _resolve_gfs_hourly(stamp.replace(minute=0, second=0,
                                                   microsecond=0))
    except Exception as e:                                     # noqa: BLE001
        logging.info("GFS fringe: hourly file not resolved (%s)", e)
    if hourly:
        data = _fetch_gfs_sfc_hourly(ext, hourly=hourly)
        if data and data.get("temp") is not None:
            return data
        logging.info("GFS fringe: the hourly file did not answer; asking "
                     "UCAR instead.")
    return wm.fetch_gfs_sfc(ext, buffer=0.0)


def _crop_sfc_dict(d, ext, pad=8.0):
    """A regular lat/lon surface dict cut to `ext` plus `pad` degrees, or
    None when it is not a regular mesh (the caller fetches instead)."""
    try:
        lat = np.asarray(d["lat"])
        lon = np.asarray(d["lon"])
    except (KeyError, TypeError):
        return None
    if lat.ndim != 2 or lon.shape != lat.shape or lat.shape[0] < 4:
        return None
    lat1 = lat[:, 0]
    lon1 = lon[0, :]
    if (not np.allclose(lat, lat1[:, None], atol=1e-6)
            or not np.allclose(lon, lon1[None, :], atol=1e-6)):
        return None
    lonw = np.where(lon1 > 180.0, lon1 - 360.0, lon1)
    rows = (lat1 >= ext[2] - pad) & (lat1 <= ext[3] + pad)
    cols = (lonw >= ext[0] - pad) & (lonw <= ext[1] + pad)
    if rows.sum() < 4 or cols.sum() < 4:
        return None
    out = {}
    for k, v in d.items():
        a = np.asarray(v) if hasattr(v, "shape") else None
        out[k] = (a[rows][:, cols] if a is not None and a.shape == lat.shape
                  else v)
    return out


def _sfc_fringe(wm, ext, solo):
    """The surface blend's outer tier for a global frame — the model that
    covers every ring the CONUS trio never reaches — as (data, name).

    The road follows the pick, as it always has: ECMWF's own surface set
    for that model, the NOMADS hourly file for an hourly rung (the Best
    series has no such hour to give fetch_gfs_sfc), else the ask
    fetch_gfs_sfc has always made. `name` travels with it so the source
    line names the model that actually filled the fringe — an ECMWF frame
    used to credit GFS for it.

    A BLENDED frame with no fringe does not build. On a global extent that
    tier is not a garnish, it is every ring outside North America: on
    07 Sep 2026 18Z the fetch came back empty, the blend fell to RAP /
    HRRR / RTMA alone, and the page shipped as a world map whose isobars
    and barbs stopped at the CONUS border while the temperature fill —
    the one field that bypasses interp_group's extrapolation mask — fanned
    Kansas's edge values out over the Pacific in Voronoi wedges. The fill
    is bounded now (weather_maps.SFC_BACKGROUND_MAX_DEG), so the same
    frame would come out honestly blank rather than invented; refusing it
    outright is what keeps that blank page from being cached as "the
    newest build" ahead of a complete one. A SOLO frame is the fringe
    model whole, and its own empty-blend guard says so better."""
    name = ("ECMWF IFS" if _TIME_MODEL == "ecmwf" else "GFS")
    data = (_fetch_ecmwf_sfc_browse(ext) if _TIME_MODEL == "ecmwf"
            else _fetch_gfs_sfc_hourly(ext) if _TIME_HOURLY is not None
            else _fetch_gfs_sfc_live(wm, ext) if _TIME_TARGET is None
            else wm.fetch_gfs_sfc(ext, buffer=0.0))
    if solo or (data and data.get("temp") is not None):
        # WHICH HOUR FILLED THE RING. The trio are analyses at the frame's
        # own hour and this tier is a short forecast off a relayed run
        # snapped to the steps that run carries, so the two are not the same
        # claim -- and the difference is exactly what a reader comparing
        # this page with the tropical globe's fill needs to see. Only when
        # the fetch reports one: a tier that does not say goes on the plate
        # named the way it always was.
        got = (data or {}).get("valid")
        if got is not None:
            name += got.strftime(" %d/%HZ")
        return data, name
    raise RuntimeError(
        f"the {name} fringe is unavailable, so this frame would carry the "
        "CONUS models alone — a global surface analysis blank everywhere "
        "outside North America")


def build_sfc_tile():
    """The surface analysis on the globe, the way the CONUS chart builds it:
    RAP + RRFS + RTMA blended with GFS filling every ring beyond them
    (blend_surface_models — the chart's own call, on the global extent), the
    measured obs folded INTO the grids by ingest_surface_obs exactly as the
    chart folds them, then shipped as: the GA temperature fill, 2-mb
    isobars, field-derived H/L centers, barbs, and the obs themselves as
    station points.

    Deliberately NOT through the offshore adapter's patches: those swap the
    CONUS models out for GFS, and the CONUS models blended IN is the entire
    point here.

    On a FORECAST frame the trio and the obs both sit out: RTMA has no
    forecast at all (the Best series would answer with its LAST analysis
    wearing the asked-for hour), and nothing has been measured at a future
    time — so the frame is GFS alone and its source line says so. Archive
    frames keep everything, including the archived observations."""
    import weather_maps as wm
    _release_engine(wm)
    try:
        wm.EXTENT[:] = [-180.0, 180.0, -89.5, 89.5]
        ext = list(wm.EXTENT)
        when = _apply_time(wm)
        solo = _single_model()
        # NO HRRR PRE-FETCH. The blend's 3 km rung is the RRFS, which
        # blend_surface_models fetches itself and falls back to the HRRR
        # only on an hour the RRFS has no file for. The chart callers
        # stopped bringing the HRRR when that changed; this builder kept
        # fetching it -- the whole 2.5 km domain at native mesh off UCAR,
        # ~40 MB and most of a minute (measured 2026-10-01), for a blend
        # that then set it aside. Twice, counting the inset below.
        if not solo:
            _warm_mesonet()
        rap = None if solo else wm.fetch_rap_full(ext)
        hrrr = None
        rtma = None if solo else wm.fetch_rtma_sfc(ext)
        gfs, fringe = _sfc_fringe(wm, ext, solo)
        grid_y, grid_x, g_temp, g_dp, g_u, g_v, g_p = \
            wm.blend_surface_models(rap, hrrr, rtma, ext, gfs_data=gfs,
                                    hires=not solo)
        # gfs stays too: the inset is cut out of it (_crop_sfc_dict)
        if grid_x is None or g_p is None:
            raise RuntimeError(
                "the surface blend produced no field (upstream models "
                "unavailable)")
        meso_obs = []
        if solo:
            buoy_obs, metar_obs = [], []
        else:
            buoy_obs, metar_obs = wm.ingest_surface_obs(
                grid_y, grid_x, g_temp, g_dp, g_p, mesonet_out=meso_obs)
        centers = _pressure_centers(grid_x, grid_y, g_p)
        obs = _sfc_obs(buoy_obs, metar_obs, meso_obs)
        # The morning's gauges ride the same frames the obs do: measured,
        # so never on a model-only or forecast frame.
        gauges, gmeta = ([], None) if solo or not wm.observed_now() \
            else _sfc_gauges(wm)
        # The surface blend's winds are KNOTS (the fetch dicts convert);
        # the wire carries m/s like every other tile, so back they go.
        KT = 1.943844
        u_ms = np.asarray(g_u, dtype="float64") / KT
        v_ms = np.asarray(g_v, dtype="float64") / KT
        src = (f"{_model_sfc_base()} · no observations folded in"
               if solo else
               f"{wm._SFC_BLEND_TAG} blended, {fringe} beyond · NDBC + "
               "METAR" + (" + mesonets" if meso_obs else "")
               + " assimilated") + when
        logging.info("global surface: blend ready, %d obs, %d centers",
                     len(obs), len(centers))
        fm = {"label": "2 m Temperature (°F)", "extend": "both",
              "lo": SFC_TEMP_LO, "hi": SFC_TEMP_HI,
              "ramp": _ga_temp_ramp(),
              "ticks": [float(t) for t in range(-40, 121, 10)]}
        t = _tile(
            grid_x, grid_y, u_ms, v_ms, name=GLOBAL_TILE_NAME, source=src,
            hgt_lines=_mslp_lines(grid_x, grid_y, g_p), hgt_unit="mb",
            iso=_sfc_isotherms(grid_x, grid_y, g_temp), iso_unit="°F",
            iso_step=SFC_ISOTHERM_STEP,
            field=g_temp, fmeta=fm,
            centers=centers, obs=obs, step_deg=0.25,
            gauges=gauges, gauges_meta=gmeta)
        # One surface inset: CONUS at the CONUS blend's own 0.1°, where
        # RTMA 2.5 km and HRRR have real detail to show. No Europe inset —
        # the surface source there IS GFS 0.25, and a finer grid over it
        # invents nothing. A single-model frame skips it for the same
        # reason it skips the trio: there is no finer model to show.
        if solo:
            return t
        try:
            cext = list(INSETS[0][1])
            wm.EXTENT[:] = cext
            # THE SAME REPLIES, NOT A SECOND ROUND. RAP and RTMA are CONUS
            # models: the world ask above already came back as their whole
            # domains, and asking UCAR for them again under the inset's
            # box bought the identical arrays a second time. Only the GFS
            # fringe is cut to the inset's own box.
            gfs2 = _crop_sfc_dict(gfs, cext) if gfs else None
            if gfs2 is None:
                gfs2 = wm.fetch_gfs_sfc(cext)
            gy2, gx2, t2, d2, u2, v2, p2 = wm.blend_surface_models(
                rap, None, rtma, cext, gfs_data=gfs2)
            del gfs2
            if gx2 is not None:
                t["_insets"] = [_tile(
                    gx2, gy2, np.asarray(u2, dtype="float64") / KT,
                    np.asarray(v2, dtype="float64") / KT,
                    name="CONUS", source=wm._SFC_BLEND_TAG,
                    field=t2, fmeta=fm, step_deg=0.1)]
        except Exception as e:                                 # noqa: BLE001
            logging.warning("surface CONUS inset skipped (%s)", e)
        del rap, rtma, gfs
        return t
    finally:
        _release_engine(wm)


def emit_for(out_dir, subcommand):
    """Build ANY supported product's globe page. The jet charts keep their
    established path and filenames (global_300mb / global_200mb); everything
    else files as global_<subcommand>.html beside them — 🧵 Last's glob
    covers both. Returns the path."""
    why = hour_served(subcommand, _TIME_TARGET, _TIME_MODEL)
    if why:
        raise ValueError(why)
    if subcommand in JET_PRODUCTS:
        return emit(out_dir, JET_PRODUCTS[subcommand])
    if subcommand == SFC_PRODUCT:
        _t = build_sfc_tile()
        return fb_meso_web.emit(
            out_dir, "global_mslp" + _frame_suffix(),
            [_t] + (_t.pop("_insets", None) or []),
            meta=_relief_meta({"title": "Global Surface Analysis & MSLP",
                  # the tile's OWN source line: a forecast frame's says GFS
                  # alone and no obs, and the page must not claim otherwise
                  "source": _t.get("source", ""),
                  "valid": _meta_valid()}))
    if subcommand == WV_PRODUCT:
        _t = build_wv_tile()
        return fb_meso_web.emit(
            out_dir, "global_500wv" + _frame_suffix(),
            [_t] + (_t.pop("_insets", None) or []),
            meta=_relief_meta({"title": "Global 500 mb Vort / WV (simulated)",
                  "source": f"{_t.get('source', '')} · RH-simulated "
                            "water vapor",
                  "valid": _meta_valid()}))
    if subcommand in (THERMO_PRODUCTS + COMPOSITE_PRODUCTS
                      + SFC_EXTRA_PRODUCTS + MISC_PRODUCTS
                      + SHEAR_PRODUCTS + PARAM_PRODUCTS + DUST_PRODUCTS
                      + AQ_PRODUCTS):
        build = (build_thermo_tile if subcommand in THERMO_PRODUCTS else
                 build_dust_tile if subcommand in DUST_PRODUCTS else
                 build_aq_tile if subcommand in AQ_PRODUCTS else
                 build_composite_tile if subcommand in COMPOSITE_PRODUCTS
                 else build_shear_tile if subcommand in SHEAR_PRODUCTS
                 else build_param_tile if subcommand in PARAM_PRODUCTS
                 else build_sfc_extra_tile if subcommand in
                 SFC_EXTRA_PRODUCTS else
                 (lambda _s: build_pwat_tile()) if subcommand == "pwat"
                 else (lambda _s: build_thickness_tile()))
        _t = build(subcommand)
        title = _t.get("fmeta", {}) or {}
        meta = {"title": "Global " +
                         str(title.get("label", subcommand)).split(" (")[0],
                "source": _t.get("source", ""),
                "valid": _meta_valid()}
        if subcommand == "thickness":
            # The chart's own barbs note: build_thickness_tile ships the
            # 850 mb flow exactly as the chart draws it, and the branded
            # print (FB_PRINT -> _keep_globe_print) says so the way the
            # chart says it. Fill-only siblings ship no u/v and no note.
            meta["barbs"] = "850 mb wind (kt)"
        if _t.get("u") is not None and subcommand in SHEAR_BARBS:
            # a shear vector, named for the print and the hover, and never
            # animated as though the air moved that way
            meta["barbs"] = SHEAR_BARBS[subcommand] + " (kt)"
            meta["flow"] = False
            if subcommand in ("mueshear", "mleshear", "sbshear"):
                # the pair is the product: the chart's own "MUCAPE &
                # Effective Bulk Shear", not a CAPE page with stray barbs
                meta["title"] += " & " + SHEAR_BARBS[subcommand].title() \
                    .replace("Sfc-6 Km", "Sfc-6 km")
        if _t.get("u") is not None and subcommand in PARAM_PRODUCTS:
            # ...and the two SPC products whose barbs are not wind at all:
            # the print has to say WHICH vector, or a Bunkers-motion globe
            # prints as a wind chart that disagrees with every other one.
            import weather_maps as wm
            meta["barbs"] = wm.PARAM_KINDS[subcommand].get(
                "barb_note", subcommand) + " (kt)"
        return fb_meso_web.emit(
            out_dir, f"global_{subcommand}" + _frame_suffix(),
            [_t] + (_t.pop("_insets", None) or []),
            meta=_relief_meta(meta))
    if subcommand not in UA_PRODUCTS:
        raise ValueError(f"{subcommand} has no globe form yet — the "
                         f"upper-air products do")
    level_pa, _variable, _cmap, label, _lo, _hi = UA_PRODUCTS[subcommand]
    tile = build_product_tile(subcommand)
    tiles = [tile] + (tile.pop("_insets", None) or [])
    return fb_meso_web.emit(
        out_dir, f"global_{subcommand}" + _frame_suffix(), tiles,
        meta=_relief_meta({"title": f"Global {level_pa // 100} mb "
                       f"{label.split(' (')[0]}",
              "source": tile.get("source", ""),
              # An upper-air page's barbs are the product's own level —
              # said for the branded print the way the chart would say it.
              "barbs": f"{level_pa // 100} mb wind (kt)",
              "valid": _meta_valid()}))


# ---------------------------------------------------------------------------
# The rest of the panel: PWAT, the thermodynamics family, the composites,
# and the remaining surface fields. Same architecture as everything above —
# the ENGINE'S own fetch/compute functions produce the field (specs read at
# runtime from wm.CAPE_KINDS / wm.TROPO_SPEC, so those never fork), the
# chart's cmap sampled as the ramp, tripwires on the few literals that had
# to travel. Thermo tiles are FILL-ONLY (their charts carry no level
# wind), so u/v stay home and the readout answers from the field; the
# composites carry their shear vector as barbs (SHEAR_BARBS).
THERMO_PRODUCTS = ("sbcape", "mlcape", "mucape", "ncape", "dcape", "cape3",
                   "muli", "tropo")
COMPOSITE_PRODUCTS = ("scp", "scplm", "sigtor", "sigtorf",
                      "mueshear", "mleshear", "sbshear")
SFC_EXTRA_PRODUCTS = ("surfdew", "surfrh", "apptemp")
MISC_PRODUCTS = ("pwat", "thickness")
# NASA GEOS's dust TRACER (fb_geos): the one product here that is no model in
# the rail's picker. It is keyed on the hour alone -- whichever of GFS or
# ECMWF the page is on, the dust is GEOS's, and the tile's source line says
# so. sub -> (fb_geos var, label, first rung (masked below), top of the ramp,
# ticks).
DUST_PRODUCTS = ("geosdust", "geosaod")
_DUST_SPEC = {
    "geosdust": ("dusmass", "Surface Dust (\u00b5g/m\u00b3)", 5.0, 500.0,
                 [20, 50, 100, 200, 300, 400, 500]),
    "geosaod": ("duexttau", "Dust Optical Depth", 0.05, 1.5,
                [0.1, 0.25, 0.5, 0.75, 1.0, 1.25, 1.5]),
}
# NOAA's air-quality model (fb_aqm), the hour's PM2.5 and ozone. It is a
# 5 km Lambert grid over North America and nothing else, so the WORLD tile is
# shipped clear and the model rides as a 0.1 degree inset -- the same two-tile
# shape the severe products use for their RAP half. sub -> (fb_aqm kind, top
# of the viewer's linear ramp; anything past it wears the last color).
AQ_PRODUCTS = ("aqpm", "aqo3")
_AQ_SPEC = {"aqpm": ("pm25", 150.0), "aqo3": ("ozone", 120.0)}
AQ_INSET_STEP = 0.1
_DUST_RAMP = ("#f3ead2", "#e2c78a", "#d29d50", "#bb6c2e", "#96411d",
              "#672315", "#3a110f")
# AIR-MASS ORIGIN IS NOT ITS OWN GLOBE PRODUCT any more -- it is two layers on
# the thickness page, switched in the viewer's own rack (_origin_layers). It
# was a separate product for one afternoon, which bought two nearly identical
# 26 MB pages each paying its own multi-minute blend to show one field with
# and without an overlay. The flat chart keeps its own subcommand
# (weather_maps.py boxorigin), where a separate PNG is exactly right.
# The bulk-shear ladder. It was RAP-only on the panel for a reason that
# was never about the physics: the OCONUS adapters simply never wired it,
# so a GFS sector had no chart to offer and the button greyed out —
# INCLUDING on the global frame, where every other severe product builds.
# compute_bulk_shear / compute_effective_shear want an isobaric wind stack
# and nothing else, and the GFS carries one, so the globe builds all five.
SHEAR_PRODUCTS = ("eshear", "shear1", "shear3", "shear6", "shear8")
# ...and every one of them, and every composite, ships its shear VECTOR as
# the tile's u/v: the barbs are the product on a shear chart, and on a
# composite they are the shear it weighs, riding over its ONE fill (CAPE
# and shear on two color ramps read as neither). The vector is not a wind,
# so the page says which one it is -- the hover names it off meta["barbs"]
# and meta["flow"] = False keeps the Animated-wind switch off it. The
# pairings are the charts' own (generate_cape_shear_map, wm.COMP_BARBS).
SHEAR_BARBS = {
    "eshear": "Effective bulk shear", "shear1": "Sfc-1 km bulk shear",
    "shear3": "Sfc-3 km bulk shear", "shear6": "Sfc-6 km bulk shear",
    "shear8": "Sfc-8 km bulk shear",
    "mueshear": "Effective bulk shear", "mleshear": "Effective bulk shear",
    "sbshear": "Sfc-6 km bulk shear",
    "scp": "Effective bulk shear", "scplm": "Effective bulk shear",
    "sigtor": "Effective bulk shear", "sigtorf": "Sfc-6 km bulk shear",
}
# ...and the rest of SPC's two pages, the products weather_maps keeps in
# PARAM_KINDS: helicity, storm motion, the critical angle, the
# storm-relative and mean winds, the lapse rates, LCL height, mixing
# ratio, inhibition and surface theta-e. Named here rather than read off
# the engine because this module must stay importable without cartopy and
# the whole map stack (every weather_maps import below is inside a
# function, deliberately); test_meso_global pins the two lists together,
# so a product added to the engine and forgotten here fails the suite
# instead of silently having no globe.
PARAM_PRODUCTS = ("esrh", "srh1", "srh3", "bunkers", "critang",
                  "srw02", "srw46", "srw911", "mnwind",
                  "lr75", "lr85", "lr3", "mixr", "mllcl", "mlcin",
                  "thetaesfc",
                  # the COD instability / shear rows, 2026-09-19
                  "sbcin", "sblcl", "sbli", "shear500", "ehi1", "ehi3",
                  # ...and the winter rows that are one stack's arithmetic
                  "colmaxt", "kratio",
                  # ...and the dynamic tropopause
                  "pv2pres", "pv2theta",
                  # COD's two glyph charts. The globe can carry their FILLS
                  # (SBCAPE, 0-6 km shear) and no glyphs, so they are listed
                  # here for the engine's sake and are not on Browse's menu.
                  "crossover", "hodomap")


def _ladder_fmeta(spec, cm):
    """One spec row + its colormap -> the tile's fmeta. Every masked-fill
    family on the globe (CAPE, tropo, the shear ladder, SPC's parameter
    set) wears its ladder the same way: the chart's own levels as the
    ticks, its first and last rung as the span, and 48 stops off the
    chart's own colormap — dense enough that the viewer's interpolation
    between stops cannot drift visibly from the drawn fill."""
    lv = [float(v) for v in spec["levels"]]
    return {"label": str(spec["label"]), "lo": lv[0], "hi": lv[-1],
            "ramp": [[int(round(c * 255)) for c in cm(t)[:3]]
                     for t in np.linspace(0.0, 1.0, 48)],
            "ticks": lv,
            # masked below the first rung, open above the last
            "extend": "max"}


def _spec_fmeta(kind, cmap_fn_name="get_cape_cmap"):
    """fmeta straight off the engine's own spec tables — levels, label and
    mask are wm.CAPE_KINDS / wm.TROPO_SPEC at RUNTIME, one body."""
    import weather_maps as wm
    spec = wm.TROPO_SPEC if kind == "tropo" else wm.CAPE_KINDS[kind]
    return spec, _ladder_fmeta(spec, getattr(wm, cmap_fn_name)())


# ---------------------------------------------------------------------------
# THE SEVERE FAMILIES — and the RAP that fuels them over CONUS
# ---------------------------------------------------------------------------
# Four families share one body here: the CAPE ladder and its neighbours
# (THERMO_PRODUCTS), the composites (COMPOSITE_PRODUCTS), the bulk-shear
# ladder (SHEAR_PRODUCTS) and the rest of SPC's two pages
# (PARAM_PRODUCTS). Every one of them is the same shape — one isobaric
# profile stack (or the model's own CAPE layer fields where the feed
# carries them), one derivation over it, the chart's ladder as the ramp —
# so they are ONE function taking the extent and the catalog, and the
# builders below are the two ways to call it.
#
# THE TWO WAYS, AND WHY. The world tile is the GFS 0.25° stack, which is
# the only model that covers the planet. Over CONUS there is a better one,
# and the surface family has always used it: build_sfc_tile blends RAP,
# HRRR and RTMA there and feathers the result into the GFS world. Evan,
# 2026-09-17: "the thermodynamic and kinematic data should be fueled the
# same way the surface charts are if possible". So every severe product
# now ships a CONUS INSET built from the RAP 13 km stack — the same model
# the CONUS charts draw from, hourly and radar-assimilating, at twice the
# resolution of the GFS underneath it. The viewer feathers its edges into
# the world tile and answers the hover from it (smallest tile first), so
# zooming into the Plains reads RAP and the rest of the planet reads GFS,
# seam blended, exactly as the surface globe already behaved.
#
# The inset is REGRIDDED before it goes on the wire. RAP is a Lambert
# grid: its lon/lat arrays are curvilinear, and the tile wire format is a
# regular lat/lon mesh (fb_meso_web.tile reads the extent off the corners
# and the viewer samples by proportion). Computing on the native grid and
# interpolating the FINISHED field onto a 0.1° mesh keeps the parcel math
# exactly where the chart does it and puts only the picture on a mesh.
SEVERE_INSET_EXT = [-125.0, -66.5, 20.0, 50.0]
SEVERE_INSET_STEP = 0.1


def _severe_spec(wm, sub):
    """(spec, fmeta) for any severe product — the ladder, mask and ramp
    from whichever of the engine's spec tables owns it. CAPE_KINDS for the
    buoyancy family and the composites, TROPO_SPEC for ducting, the LI
    chart's own levels for MU LI, SHEAR_KINDS for the bulk-shear ladder,
    PARAM_KINDS for the rest of SPC's two pages. Read at RUNTIME, so a
    retuned chart ladder reaches the globe without a code change."""
    if sub in PARAM_PRODUCTS:
        spec = wm.param_spec(sub)
        return spec, _ladder_fmeta(spec, spec["cmap_fn"]())
    if sub in SHEAR_PRODUCTS:
        spec = wm.SHEAR_KINDS[sub]
        return spec, _ladder_fmeta(spec, wm.get_shear_cmap())
    if sub == "muli":
        # The MU LI chart's own ladder and colormap (LI_LEVELS +
        # get_li_cmap, drawn with extend='min' over LI <= 0). This used to
        # be a hand-written ladder on the CAPE colormap reversed, which is
        # a different chart wearing the same name.
        spec = {"levels": [float(v) for v in wm.LI_LEVELS],
                "label": "MU Lifted Index (°C)", "mask": 0.0,
                "sense": "below"}
        return spec, _ladder_fmeta(spec, wm.get_li_cmap())
    return _spec_fmeta(sub)


def _severe_field(wm, sub, ext, catalog, layers_only=False):
    """(grid_x, grid_y, field, spec, fmeta, u, v, note) for one severe
    product off ONE stack: the world frame's GFS, or a CONUS tier's.

    `layers_only` refuses the computed fallback: HRRR posts its own CAPE
    and inhibition and nothing else this section wants, and its isobaric
    stack tops at 500 mb — so where HRRR has no layer to give, the answer
    is "this tier has nothing", never a parcel integral run on four
    levels (see _conus_tiers).

    The field is RAW here — masking happens after the regrid, because
    interpolating an already-masked field pulls values across the holes
    the mask exists to leave open."""
    stride = 2 if (ext[1] - ext[0]) > 40 else 1
    spec, fm = _severe_spec(wm, sub)
    note = ""
    gx = gy = fld = u = v = None

    if sub in THERMO_PRODUCTS:
        if sub in ("sbcape", "mucape", "mlcape"):
            # The model's OWN layer fields where the feed carries them —
            # the chart's preference order, and the reason a RAP inset is
            # worth having: RAP posts its own SBCAPE and 255-0 mb MUCAPE.
            data = wm.fetch_cape_layers(ext, catalog=catalog)
            layers = (data or {}).get("layers") or {}
            if sub == "sbcape" and data:
                fld, gx, gy = data["sbcape"], data["lon"], data["lat"]
            elif sub == "mucape" and data:
                _d, pair = wm._closest_layer(layers, 25500.0)
                if pair is not None:
                    fld, gx, gy = pair[0], data["lon"], data["lat"]
            elif sub == "mlcape" and data:
                d, pair = wm._closest_layer(layers, 9000.0)
                if pair is not None and d <= 12000:
                    fld, gx, gy = pair[0], data["lon"], data["lat"]
        if fld is None and layers_only:
            raise RuntimeError(f"this feed posts no {sub} layer")
        if fld is None:
            prof = _severe_stack(wm, ext, catalog, stride, thermo=True,
                                 winds=(sub == "muli"))
            gx, gy = prof["lon"], prof["lat"]
            shape = np.asarray(gx).shape
            if sub == "muli":
                fld = wm.compute_mu_li(prof["p"], prof["T"], prof["RH"],
                                       prof["psfc"]).reshape(shape)
            elif sub == "tropo":
                fld = wm.compute_ducting_index(
                    prof["p"], prof["T"], prof["RH"], prof["Z"],
                    prof["psfc"]).reshape(shape)
            else:
                out = wm.compute_parcel_fields(prof["p"], prof["T"],
                                               prof["RH"], prof["Z"],
                                               prof["psfc"])
                key = {"sbcape": "sbcape", "mucape": "mucape_calc",
                       "mlcape": "mlcape", "ncape": "ncape",
                       "dcape": "dcape", "cape3": "cape3"}[sub]
                if key not in out and sub == "mucape":
                    key = "mucape"
                fld = np.asarray(out[key]).reshape(shape)

    elif layers_only:
        raise RuntimeError(f"{sub} is not a field this feed posts")

    elif sub in COMPOSITE_PRODUCTS:
        prof = _severe_stack(wm, ext, catalog, stride, thermo=True,
                             winds=True)
        gx, gy = prof["lon"], prof["lat"]
        shape = np.asarray(gx).shape
        # ONE fill per composite, and the shear it weighs as barbs over
        # it -- CAPE and shear on two color ramps read as neither.
        if sub in ("scp", "scplm", "sigtor", "sigtorf"):
            out = wm.compute_composites(prof["p"], prof["T"], prof["RH"],
                                        prof["Z"], prof["psfc"],
                                        prof["U"], prof["V"],
                                        lat=prof["lat"])
            fld = np.asarray(out[sub]).reshape(shape)
            vec = wm.COMP_BARBS[sub][0]
            if out.get(vec + "_u") is not None:
                u = np.asarray(out[vec + "_u"], dtype="float64").reshape(shape)
                v = np.asarray(out[vec + "_v"], dtype="float64").reshape(shape)
        else:
            out = wm.compute_parcel_fields(prof["p"], prof["T"], prof["RH"],
                                           prof["Z"], prof["psfc"])
            key = {"mueshear": "mucape_calc", "mleshear": "mlcape",
                   "sbshear": "sbcape"}[sub]
            if key not in out and sub == "mueshear":
                key = "mucape"
            fld = np.asarray(out[key]).reshape(shape)
            # the chart's pairing: effective shear with the MU/ML parcels,
            # sfc-6 km with the surface-based one (generate_cape_shear_map)
            if sub == "sbshear":
                u, v = wm.compute_bulk_shear(prof["p"], prof["U"], prof["V"],
                                             prof["Z"], prof["psfc"],
                                             [6000.0])[6000.0]
            else:
                u, v, _eff = wm.compute_effective_shear(
                    prof["p"], prof["T"], prof["RH"], prof["Z"],
                    prof["psfc"], prof["U"], prof["V"])
            u = np.asarray(u, dtype="float64").reshape(shape)
            v = np.asarray(v, dtype="float64").reshape(shape)
        if u is not None:
            note = " · barbs: " + SHEAR_BARBS[sub].lower()

    elif sub in SHEAR_PRODUCTS:
        prof = _severe_stack(wm, ext, catalog, stride,
                             thermo=(sub == "eshear"), winds=True)
        gx, gy = prof["lon"], prof["lat"]
        if sub == "eshear":
            du, dv, _eff = wm.compute_effective_shear(
                prof["p"], prof["T"], prof["RH"], prof["Z"], prof["psfc"],
                prof["U"], prof["V"])
        else:
            d = spec["depth"]
            du, dv = wm.compute_bulk_shear(prof["p"], prof["U"], prof["V"],
                                           prof["Z"], prof["psfc"], [d])[d]
        fld = np.hypot(du, dv) * wm.MS_TO_KT
        # the shear VECTOR is the barb, as on the chart (m/s on the wire)
        u = np.asarray(du, dtype="float64").reshape(np.shape(fld))
        v = np.asarray(dv, dtype="float64").reshape(np.shape(fld))
        note = " · barbs: " + SHEAR_BARBS[sub].lower()

    else:                                    # PARAM_PRODUCTS
        fam = spec["family"]
        _thermo, _winds = wm.param_needs(fam)
        prof = _severe_stack(wm, ext, catalog, stride,
                             thermo=_thermo, winds=_winds)
        gx, gy = prof["lon"], prof["lat"]
        fld, du, dv, _src = wm._param_fields(sub, spec, prof, "GFS")
        if fld is None:
            raise RuntimeError(f"the engine returned no {sub} field")
        if du is not None and dv is not None:
            # the tile wants m/s; _param_fields hands back the chart's knots
            u, v = du / wm.MS_TO_KT, dv / wm.MS_TO_KT
            if spec.get("barb_note"):
                note = " · barbs: " + spec["barb_note"]

    gx = np.asarray(gx, dtype="float64")
    gy = np.asarray(gy, dtype="float64")
    if gx.ndim == 1:
        gx, gy = np.meshgrid(gx, gy)
    return gx, gy, np.asarray(fld, dtype="float64"), spec, fm, u, v, note


def _severe_stack(wm, ext, catalog, stride, thermo, winds):
    """fetch_profile_stack with the refusal these builders all share: no
    stack is an ERROR, never a fabricated calm field."""
    prof = wm.fetch_profile_stack(ext, catalog=catalog, stride=stride,
                                  want_thermo=thermo, want_winds=winds)
    if not prof:
        raise RuntimeError("the profile stack came back empty "
                           "(upstream models unavailable)")
    return prof


def _severe_mask(wm, fld, spec):
    """The chart's own sub-threshold mask, either way up — one body with
    the charts (weather_maps.param_mask reads the spec's own 'sense', so
    an inhibition or LCL ladder fills BELOW its first rung)."""
    return wm.param_mask(fld, spec)


def _regular_mesh(ext, step):
    """The lat/lon mesh a tile ships on: [w, e] x [s, n] at `step`."""
    return np.meshgrid(np.arange(ext[0], ext[1] + step, step),
                       np.arange(ext[2], ext[3] + step, step))


def _sample_regular(gx, gy, fld, tx, ty):
    """`fld`, which lives on the regular mesh (gx, gy), read at (tx, ty).

    Bilinear, and axis-order-blind: the global grids run north-first
    (gy[0] = +90) while an interpolator wants ascending axes, so the
    field is flipped rather than the caller having to know which way up
    this particular product's grid came off the engine."""
    from scipy.interpolate import RegularGridInterpolator
    lon = np.asarray(gx)[0, :]
    lat = np.asarray(gy)[:, 0]
    f = np.asarray(fld, dtype="float64")
    if lat[0] > lat[-1]:
        lat, f = lat[::-1], f[::-1, :]
    if lon[0] > lon[-1]:
        lon, f = lon[::-1], f[:, ::-1]
    it = RegularGridInterpolator((lat, lon), f, bounds_error=False,
                                 fill_value=np.nan)
    return it(np.column_stack((np.asarray(ty).ravel(),
                               np.asarray(tx).ravel()))).reshape(
                                   np.asarray(tx).shape)


SEVERE_MERGE_FEATHER = 4.0


def _source_on(gx, gy, sx, sy, src, targets=None):
    """`src` sampled onto one or more target meshes, with the coverage mask
    the engine's own tiered blends use.

    TWO THINGS THAT ARE NOT OPTIONAL, both learned in weather_maps'
    blend_pwat_tiered and repeated here rather than re-learned:

      * a limited-area model's lat/lon footprint is NOT CONVEX. griddata
        fills the convex hull, so a Lambert domain's curved edges get
        spanned by long thin triangles and the interpolation draws a
        straight line of invented data across open water the model never
        saw (HRRR's hull reaches three degrees into the eastern Pacific).
        A cell more than two native grid steps from every native point is
        on such a bridge, whatever the hull says, and is not coverage.
      * the triangulation is the expensive part — HRRR is three million
        points — so every target mesh a caller needs is sampled in ONE
        call and split afterwards.

    Returns [(values, real), ...], one pair per target."""
    from scipy.interpolate import griddata
    from scipy.spatial import cKDTree
    sx = np.asarray(sx, dtype="float64")
    sy = np.asarray(sy, dtype="float64")
    vals = np.asarray(src, dtype="float64").ravel()
    pts = np.column_stack((sx.ravel(), sy.ravel()))
    m = np.isfinite(pts[:, 0]) & np.isfinite(pts[:, 1]) & np.isfinite(vals)
    if m.sum() < 50:
        return None
    pts, vals = pts[m], vals[m]
    res = abs(float(np.asarray(gx)[0, 1] - np.asarray(gx)[0, 0])) or 0.25
    tree = cKDTree(pts)
    import weather_maps as wm
    spacing = wm._native_spacing(tree, pts, res)
    flat = [np.column_stack((np.asarray(tx).ravel(), np.asarray(ty).ravel()))
            for tx, ty in (targets or [])]
    if not flat:
        return None
    stacked = np.vstack(flat)
    got = griddata(pts, vals, stacked, method="linear")
    dist, _i = tree.query(stacked, workers=-1)
    ok = np.isfinite(got) & (dist <= 2.0 * spacing)
    out, at = [], 0
    for (tx, _ty), f in zip(targets, flat):
        n = f.shape[0]
        shape = np.asarray(tx).shape
        out.append((np.where(ok[at:at + n], got[at:at + n],
                             np.nan).reshape(shape),
                    ok[at:at + n].reshape(shape)))
        at += n
    return out


def _merge_in(base, on, real, res, feather_deg=None):
    """`on` merged into `base` where `real`, feathered inward from the edge
    of that coverage — the rule weather_maps' own tiered blends use
    (coverage_weight: a smoothstep measured INWARD from the edge of real
    data, so the handoff has no slope discontinuity and no fabricated ring
    outside the model's domain), over SEVERE_MERGE_FEATHER."""
    from scipy import ndimage
    if real is None or not real.any():
        return base
    feather_deg = feather_deg or SEVERE_MERGE_FEATHER
    # The mesh's OWN boundary counts as an edge. Without the pad the
    # distance transform only sees uncovered cells INSIDE the array, so a
    # source that reaches the last column scored full weight there — and
    # the inset, whose mesh is cut at the box while the fetch runs a
    # degree wider, came out full-strength over a world tile that was
    # nearly all GFS. That difference is the seam, and it is one pixel
    # wide because the ramp never ran.
    inside = ndimage.distance_transform_edt(
        np.pad(real, 1, constant_values=False))[1:-1, 1:-1]
    t = np.clip(inside * res / feather_deg, 0.0, 1.0)
    wt = t * t * (3.0 - 2.0 * t)
    out = np.where(real & ~np.isfinite(base), on, base)
    both = real & np.isfinite(base)
    return np.where(both, wt * on + (1.0 - wt) * base, out)


# The CONUS tiers, coarsest first: each one is merged over the ones
# before it, so the finest model wins wherever it actually reaches.
#
# HRRR IS HERE BECAUSE IT RESOLVES STORMS. Evan: "the HRRR actually
# simulates thunderstorms" — at 3 km it is convection-allowing, so its
# CAPE is a field with outflow boundaries and storm-scale gradients in
# it rather than a smooth envelope. But it contributes ONLY the fields it
# posts itself: this feed's isobaric stack carries four levels and tops
# at 500 mb (fetch_profile_stack says so, and _profile_reaches refuses
# it), so a parcel integral cannot be run on HRRR at all. Where HRRR
# posts the answer — surface-based, 100-mb mixed-layer and most-unstable
# CAPE, each with its inhibition — it is the top tier; everything
# computed from a profile (normalized and downdraft CAPE, 3CAPE, LI,
# ducting, the lapse rates, the mixed-layer ingredients and every
# kinematic product) rides RAP, which carries the whole troposphere.
HRRR_CATALOG = ('https://thredds.ucar.edu/thredds/catalog/grib/NCEP/HRRR/'
                'CONUS_2p5km/latest.xml')
# The products HRRR posts natively, and so the only ones it may tier on.
HRRR_LAYER_PRODUCTS = ("sbcape", "mucape", "mlcape")


def _conus_tiers(wm, sub):
    """(label, catalog, layers_only, wire_step) per CONUS tier for `sub`,
    coarsest first. The wire step is the inset's: RAP's 13 km is read
    fine enough at 0.1°, and HRRR's 3 km earns 0.05 — half the grid it
    was computed on, which keeps the outflow boundaries it draws and
    keeps the page under a megabyte more than it already is."""
    tiers = [("RAP 13 km", wm.RAP_CATALOG, False, 0.1)]
    if sub in HRRR_LAYER_PRODUCTS:
        tiers.append(("HRRR 3 km", HRRR_CATALOG, True, 0.05))
    return tiers


def _severe_conus(wm, sub, when, gx, gy, fld):
    """The CONUS half of a severe product: the world field with the CONUS
    models merged into it, and the fine inset tile that carries them at
    their own resolution for a reader who zooms in.

    Both halves, because that is what the surface globe does — the world
    tile IS the blend (build_sfc_tile), and the inset re-runs it where the
    finer models have detail to show. Returns (world_field, [inset], src)
    where `src` names the tiers that actually landed.

    Runs INSIDE the caller's borrow (after _point_global and _apply_time,
    before the final reset), like _inset_tiles: it re-points EXTENT at
    CONUS and restores nothing, because the caller's finally resets the
    engine for everyone.

    NEVER FATAL, PER TIER. A feed that is late, an hour its archive does
    not carry, a regrid with nothing in it: that tier is skipped with a
    log line and the ones that did land still blend. A globe that failed
    because a tier failed would be a worse trade than the tier."""
    ext = list(SEVERE_INSET_EXT)
    merged = fld
    got = []          # (label, sx, sy, field, spec, fm, u, v, note, step)
    for label, catalog, layers_only, step in _conus_tiers(wm, sub):
        try:
            wm.EXTENT[:] = ext
            sx, sy, sf, spec, fm, u, v, note = _severe_field(
                wm, sub, ext, catalog, layers_only=layers_only)
        except Exception as e:                                 # noqa: BLE001
            logging.warning("global %s: %s tier skipped (%s)", sub, label, e)
            continue
        got.append((label, sx, sy, sf, spec, fm, u, v, note, step))
    if not got:
        return fld, [], ""

    # The inset rides the FINEST tier's wire step, and is built from the
    # same tiers on that mesh rather than from the bare model: the world
    # tile under it fades to GFS at the box edge, so a tile carrying one
    # model at full strength to its last row would put the seam back (the
    # viewer's own 1.5-degree alpha ramp cannot hide a model difference
    # this size). build_sfc_tile's CONUS inset has always been the blend
    # re-run finer, for this reason.
    step = min(t[9] for t in got)
    tx, ty = _regular_mesh(ext, step)
    fine = _sample_regular(gx, gy, fld, tx, ty)
    res_w = abs(float(np.asarray(gx)[0, 1] - np.asarray(gx)[0, 0])) or 0.25
    last = got[-1]
    for (label, sx, sy, sf, spec, fm, u, v, note, _st) in got:
        sampled = _source_on(gx, gy, sx, sy, sf, targets=[(gx, gy),
                                                          (tx, ty)])
        if sampled is None:
            logging.warning("global %s: %s tier had nothing to sample",
                            sub, label)
            continue
        (w_on, w_real), (f_on, f_real) = sampled
        merged = _merge_in(merged, w_on, w_real, res_w)
        fine = _merge_in(fine, f_on, f_real, step)
        logging.info("global %s: %s merged over CONUS", sub, label)

    label, _sx, _sy, _sf, spec, fm, u, v, note, _st = last
    tu = tv = None
    if u is not None and v is not None:
        uv = _source_on(gx, gy, _sx, _sy, u, targets=[(tx, ty)])
        vv = _source_on(gx, gy, _sx, _sy, v, targets=[(tx, ty)])
        tu = uv[0][0] if uv else None
        tv = vv[0][0] if vv else None
    names = " · ".join(t[0] for t in got)
    t = _tile(tx, ty, tu, tv, name="CONUS",
              source=names + when + note,
              field=_severe_mask(wm, fine, spec), fmeta=fm, step_deg=step)
    return merged, [t], names


def _build_severe(sub):
    """Any product of the four severe families as a global data tile: the
    GFS world frame, plus the RAP CONUS inset under it.

    Same engine-borrow rules as every other builder — the engine is
    BORROWED, reset on the way in and on every way out."""
    import weather_maps as wm
    import us_weather_maps as us
    _release_engine(wm)
    try:
        _point_global(wm, us)
        when = _apply_time(wm, us)
        gx, gy, fld, spec, fm, u, v, note = _severe_field(
            wm, sub, list(wm.EXTENT), us.GFS_CATALOG)
        logging.info("global %s: field ready", sub)
        # single-model frames take no CONUS half (see build_tile): a
        # forecast hour or a named-model pick is that model's own
        # solution, whole, and RAP has no forecast on this road at all.
        src = "GFS 0.25° isobaric stack"
        insets = []
        if not _single_model():
            fld, insets, tiers = _severe_conus(wm, sub, when, gx, gy, fld)
            if tiers:
                src += " · " + tiers + " over CONUS"
        t = _tile(gx, gy, u, v, name=GLOBAL_TILE_NAME,
                  source=src + when + note,
                  field=_severe_mask(wm, fld, spec), fmeta=fm,
                  step_deg=0.25)
        t["_insets"] = insets
        return t
    finally:
        _release_engine(wm)


def build_thermo_tile(sub):
    """CAPE family / MU LI / tropo ducting, mirroring generate_cape_map,
    generate_muli_map and generate_tropo_map's compute halves — the GFS
    stack worldwide, RAP over CONUS. Layer fields preferred where the feed
    carries them, computed parcels otherwise: the chart's own order."""
    return _build_severe(sub)


def build_shear_tile(sub):
    """One bulk-shear product: the chart's own compute half
    (compute_effective_shear for the effective layer, compute_bulk_shear
    for the fixed ones).

    The shear VECTOR ships as the tile's u/v, so the globe draws the
    chart's barbs over the fill. It is not a wind, and the page is told so
    (SHEAR_BARBS): the hover names the vector and the Animated-wind switch
    stays off it."""
    return _build_severe(sub)


def build_param_tile(sub):
    """The rest of SPC's two pages — helicity, storm motion, the critical
    angle, the storm-relative and mean winds, the lapse rates, the
    mixed-layer ingredients and surface theta-e.

    ONE compute, shared with the chart: weather_maps._param_fields is the
    same call generate_param_map makes, so the globe cannot compute a
    parameter a different way than the PNG of it does. The products whose
    chart carries a vector (Bunkers motion, the mean wind) ship it as the
    tile's u/v, because there the vector IS the product and the readout's
    'kt' is the right word for it; everything else is fill-only."""
    return _build_severe(sub)


def build_composite_tile(sub):
    """SCP / STP straight from compute_composites, and the CAPE+shear
    pairs as their CAPE fill. Every one wears the shear it weighs as barbs
    over that one fill (SHEAR_BARBS) — never a second color ramp."""
    return _build_severe(sub)


def build_sfc_extra_tile(sub):
    """2 m dewpoint / RH: the SAME surface blend build_sfc_tile runs (CONUS
    trio + GFS fringe + obs folded in), a different field on top — g_dp
    through the chart's dewpoint cmap, or rh_from_temp_dewpoint through
    BuGn, both on the charts' own ladders. Forecast frames go GFS-only with
    no obs, for build_sfc_tile's reasons."""
    import weather_maps as wm
    _release_engine(wm)
    try:
        wm.EXTENT[:] = [-180.0, 180.0, -89.5, 89.5]
        ext = list(wm.EXTENT)
        when = _apply_time(wm)
        solo = _single_model()
        if not solo:
            _warm_mesonet()
        rap = None if solo else wm.fetch_rap_full(ext)
        hrrr = None          # the blend fetches its own 3 km rung (see build_sfc_tile)
        rtma = None if solo else wm.fetch_rtma_sfc(ext)
        gfs, fringe = _sfc_fringe(wm, ext, solo)
        grid_y, grid_x, g_temp, g_dp, g_u, g_v, g_p = \
            wm.blend_surface_models(rap, hrrr, rtma, ext, gfs_data=gfs,
                                    hires=not solo)
        del rap, hrrr, rtma, gfs
        if grid_x is None or g_dp is None:
            raise RuntimeError(
                "the surface blend produced no field (upstream models "
                "unavailable)")
        if not solo:
            wm.ingest_surface_obs(grid_y, grid_x, g_temp, g_dp, g_p)
        if sub == "surfdew":
            fld = g_dp
            cm = wm.get_dewpoint_cmap()
            fm = {"label": "2 m Dewpoint (°F)", "lo": -20.0, "hi": 84.0,
                  "extend": "both",
                  "ramp": [[int(round(c * 255)) for c in cm(t)[:3]]
                           for t in np.linspace(0.0, 1.0, 48)],
                  "ticks": [float(t) for t in range(-20, 86, 10)]}
        elif sub == "apptemp":
            # Wind chill / heat index: the chart's own function over the
            # same blend, on the surface analysis's temperature ramp.
            fld = wm.apparent_temperature_f(g_temp, g_dp, g_u, g_v)
            cm = wm.get_ga_temp_cmap()
            fm = {"label": "Wind Chill / Heat Index (°F)", "lo": -40.0,
                  "extend": "both",
                  "hi": 120.0,
                  "ramp": [[int(round(c * 255)) for c in cm(t)[:3]]
                           for t in np.linspace(0.0, 1.0, 48)],
                  "ticks": [float(t) for t in range(-40, 121, 20)]}
        else:
            fld = wm.rh_from_temp_dewpoint(g_temp, g_dp)
            fm = {"label": "2 m Relative Humidity (%)", "lo": 0.0,
                  "hi": 100.0, "ramp": _sample_cmap("BuGn"),
                  "ticks": [float(t) for t in range(0, 101, 10)]}
        KT = 1.943844
        logging.info("global %s: field ready", sub)
        return _tile(
            grid_x, grid_y,
            np.asarray(g_u, dtype="float64") / KT,
            np.asarray(g_v, dtype="float64") / KT,
            name=GLOBAL_TILE_NAME,
            source=(f"{_model_sfc_base()} · no observations folded in"
                    if solo else
                    f"{wm._SFC_BLEND_TAG} blended, {fringe} beyond · obs "
                    "assimilated") + when,
            hgt_lines=_mslp_lines(grid_x, grid_y, g_p), hgt_unit="mb",
            field=fld, fmeta=fm, step_deg=0.25)
    finally:
        _release_engine(wm)


def dust_ramp(n=48):
    """The chart's tan-to-umber scale as `n` stops for the viewer, which
    paints LINEARLY from lo to hi. Dust is not linear -- most of a plume is
    its faint end -- so the stops are taken at the SQUARE ROOT of the way
    along: half the colors are spent on the first quarter of the range."""
    from matplotlib.colors import LinearSegmentedColormap
    cm = LinearSegmentedColormap.from_list("fb_dust", list(_DUST_RAMP), N=256)
    return [[int(round(c * 255)) for c in cm(float(np.sqrt(t)))[:3]]
            for t in np.linspace(0.0, 1.0, n)]


def build_dust_tile(sub):
    """GEOS dust over the whole planet at the page's hour: one OPeNDAP read
    at every other node (0.5 x 0.625 degrees -- a dust plume is a synoptic
    thing), resampled onto the 0.5 degree wire, clear below the first rung."""
    from datetime import datetime, timezone
    import fb_geos
    var, label, floor, top, ticks = _DUST_SPEC[sub]
    when = _TIME_TARGET or datetime.now(timezone.utc)
    f = fb_geos.fetch(var, when, [-180.0, 180.0, -90.0, 90.0], stride=2,
                      want_slp=False)
    if f is None:
        raise RuntimeError(
            "NASA GEOS has no run on its server that reaches "
            f"{when:%d %b %HZ} (it keeps about two weeks, and forecasts "
            "240 hours from 00Z)")
    gx, gy = _regular_mesh([-180.0, 180.0, -89.5, 89.5], 0.5)
    # close the seam: GEOS's last column is 179.6875 E, the wire's is 180
    lon = np.concatenate([f["lon2d"][0, :], [f["lon2d"][0, 0] + 360.0]])
    vals = np.concatenate([f["vals"], f["vals"][:, :1]], axis=1)
    sx, sy = np.meshgrid(lon, f["lat2d"][:, 0])
    fld = _sample_regular(sx, sy, vals, gx, gy)
    fld = np.where(np.isfinite(fld) & (fld >= floor), fld, np.nan)
    fm = {"label": label, "lo": 0.0, "hi": float(top), "ramp": dust_ramp(),
          "ticks": [float(t) for t in ticks]}
    src = (f"{fb_geos.CREDIT} \u00b7 run {f['run']:%d %b %HZ} "
           f"F{f['fhr']:03d} \u00b7 valid {f['valid']:%d %b %HZ}")
    logging.info("global %s: field ready", sub)
    return _tile(gx, gy, None, None, name=GLOBAL_TILE_NAME, source=src,
                 field=fld, fmeta=fm, step_deg=0.5)


def aq_ramp(pol, top, n=48):
    """The EPA index's colors as the viewer's linear ramp: each stop wears
    the color of the category its VALUE falls in, so the breakpoints land
    where the index puts them rather than where an even ramp would."""
    import fb_aqm
    from matplotlib.colors import to_rgb
    br = fb_aqm.AQI_BREAKS[pol]
    out = []
    for t in np.linspace(0.0, 1.0, n):
        k = int(np.searchsorted(br, t * top, side="left"))
        out.append([int(round(c * 255)) for c in to_rgb(fb_aqm.AQI_COLORS[k])])
    return out


def lambert_to_mesh(lon2d, lat2d, vals, step, reach=None):
    """A curvilinear field onto the regular mesh a tile ships on: nearest
    node, and NaN where no node is within `reach` degrees -- the mesh's
    corners lie outside a Lambert domain and must stay clear."""
    from scipy.spatial import cKDTree
    lon2d, lat2d = np.asarray(lon2d), np.asarray(lat2d)
    ext = [float(np.floor(lon2d.min())), float(np.ceil(lon2d.max())),
           float(np.floor(lat2d.min())), float(np.ceil(lat2d.max()))]
    gx, gy = _regular_mesh(ext, step)
    coslat = np.cos(np.radians(lat2d))
    tree = cKDTree(np.column_stack((lon2d.ravel() * coslat.ravel(),
                                    lat2d.ravel())))
    d, i = tree.query(np.column_stack((gx.ravel() * np.cos(np.radians(
        gy.ravel())), gy.ravel())))
    out = np.asarray(vals, dtype="float64").ravel()[i]
    out[d > (reach if reach is not None else 1.5 * step)] = np.nan
    return gx, gy, out.reshape(gx.shape)


def build_aq_tile(sub):
    from datetime import datetime, timedelta, timezone
    import fb_aqm
    kind, top = _AQ_SPEC[sub]
    pol = fb_aqm.pollutant(kind)
    when = _TIME_TARGET
    if when is not None:
        # the AQM's hour ENDS at its stamp; the page's hour is that stamp
        when = when.replace(minute=0, second=0, microsecond=0)
        if when <= datetime.now(timezone.utc) - timedelta(days=3):
            raise RuntimeError("NOAA keeps about two days of its air-quality "
                               "model online; this hour has left the server")
    f = fb_aqm.hourly(kind, valid=when)
    if f is None:
        raise RuntimeError("NOAA's air-quality model has no posted run that "
                           "reaches this hour (06Z and 12Z runs, 72 hours)")
    # PM2.5 clears the lower half of Good, as the chart does. OZONE clears all
    # of it: background ozone is 30-50 ppb everywhere, every hour, and on a
    # globe (one opaque fill, no wash) that is a continent painted green.
    good = fb_aqm.AQI_BREAKS[pol][0]
    floor = good / 2.0 if pol == "pm25" else good
    gx, gy, fld = lambert_to_mesh(f["lon2d"], f["lat2d"], f["vals"],
                                  AQ_INSET_STEP)
    fld = np.where(np.isfinite(fld) & (fld >= floor), fld, np.nan)
    units = fb_aqm.KINDS[kind][2]
    fm = {"label": f"{'PM2.5' if pol == 'pm25' else 'Ozone'} ({units})",
          "lo": 0.0, "hi": float(top), "ramp": aq_ramp(pol, top),
          "ticks": [0.0] + [float(b) for b in fb_aqm.AQI_BREAKS[pol]
                            if b <= top],
          "alpha": 0.8}
    src = (f"{fb_aqm.CREDIT} \u00b7 run {f['run']:%d %b %HZ} "
           f"F{f['fhr']:02d} \u00b7 the hour ending {f['valid']:%d %b %HZ} "
           f"\u00b7 EPA index colors (an hour, not an AQI) \u00b7 North "
           f"America only"
           + ("" if pol == "pm25" else " \u00b7 Good air left clear"))
    # The world tile carries the SAME field at the world's 0.5 degrees (clear
    # everywhere the model is not): a tile with no finite node ships no
    # fmeta, and the page would lose its title and its color bar with it.
    wx, wy = _regular_mesh([-180.0, 180.0, -89.5, 89.5], 0.5)
    world = _tile(wx, wy, None, None, name=GLOBAL_TILE_NAME, source=src,
                  field=_sample_regular(gx, gy, fld, wx, wy), fmeta=fm,
                  step_deg=0.5)
    world["_insets"] = [_tile(gx, gy, None, None, name="AQM", source=src,
                              field=fld, fmeta=fm, step_deg=AQ_INSET_STEP)]
    logging.info("global %s: field ready", sub)
    return world


def build_pwat_tile():
    """Tiered PWAT the chart's way: HRRR authoritative, RAP beyond, GFS at
    the fringe (blend_pwat_tiered on the global extent), GOES TPW
    correction where the birds reach, inches on the house ramp.

    A forecast frame is GFS alone: HRRR would come off the Best series at
    a snapped-back hour (its wire tops out near now), and the GOES layer is
    observed-only — its fetcher already refuses browsed hours itself."""
    import weather_maps as wm
    _release_engine(wm)
    try:
        wm.EXTENT[:] = [-180.0, 180.0, -89.5, 89.5]
        ext = list(wm.EXTENT)
        when = _apply_time(wm)
        solo = _single_model()
        hrrr = None if solo else wm.fetch_hrrr_sfc(ext)
        rap = None if solo else wm.fetch_rap_full(ext)
        gfs = (_fetch_ecmwf_pwat_browse(ext) if _TIME_MODEL == "ecmwf"
               else _fetch_gfs_pwat_hourly(ext) if _TIME_HOURLY is not None
               else wm.fetch_gfs_pwat(ext))
        grid_y, grid_x, pwat_mm = wm.blend_pwat_tiered(hrrr, rap, gfs, ext)
        del hrrr, rap, gfs
        if pwat_mm is None:
            raise RuntimeError("the PWAT blend produced no field "
                               "(upstream models unavailable)")
        try:
            goes = wm.fetch_goes_tpw(ext)
            pwat_mm, _scan = wm.apply_goes_tpw_correction(
                grid_x, grid_y, pwat_mm, goes)
        except Exception as e:                                 # noqa: BLE001
            logging.warning("GOES TPW correction skipped (%s)", e)
        pwat_in = np.asarray(pwat_mm, dtype="float64") / 25.4
        cm = wm.get_pwat_cmap()
        fm = {"label": "Precipitable Water (in)", "lo": 0.0, "hi": 3.0,
              "extend": "max",
              "ramp": [[int(round(c * 255)) for c in cm(t)[:3]]
                       for t in np.linspace(0.0, 1.0, 48)],
              "ticks": [round(0.25 * k, 2) for k in range(0, 13)]}
        logging.info("global pwat: field ready")
        # The GOES claim only when the layer could actually run: its
        # fetcher skips every browsed hour (the truth layer is current-only).
        src = (("ECMWF IFS 0.25° TCWV (open data)"
                if _TIME_MODEL == "ecmwf" else "GFS 0.25° PWAT")
               if solo else "HRRR > RAP > GFS tiered"
               + ("" if _TIME_TARGET is not None
                  else " · GOES TPW corrected where seen")) + when
        return _tile(grid_x, grid_y, None, None,
                                name=GLOBAL_TILE_NAME, source=src,
                                field=pwat_in, fmeta=fm, step_deg=0.25)
    finally:
        _release_engine(wm)


def _axis_index(src, want, wrap=None):
    """Nearest index into a 1-D coordinate axis for each wanted coordinate,
    plus the mask of which wanted coordinates that axis actually reaches.

    Two things a model axis does that np.interp forgives neither of:

    * it runs backwards — half the grids arrive north-first;
    * it is CUT. ``_fetch_precip_rate_ncss`` folds the model's 0..360
      longitudes into ±180 IN PLACE, so a global ask comes back
      0..180 followed by -179.75..-0.25. That is not monotonic, and
      np.interp's binary search does not fail on a non-monotonic xp —
      it answers, wrongly. On the 0.25° world grid it collapsed all
      1440 target columns onto three source ones, which is how a single
      wet cell came to paint its band straight around the planet.

    ``wrap`` (360 for longitude) lifts the cut into one ascending run,
    folds the wanted coordinates onto that same turn of the circle — so
    the two grids no longer have to share a longitude convention — and
    closes the seam of a whole-circle axis. Anything the axis does not
    reach comes back masked rather than clamped onto the edge cell: a
    regional feed under a world grid has to read DRY off its own domain,
    not smear its border column across the rest of the Earth."""
    s = np.asarray(src, dtype="float64")
    w = np.asarray(want, dtype="float64")
    if s.size < 2:
        return (np.zeros(w.shape, dtype="int64"),
                np.zeros(w.shape, dtype=bool))
    idx = np.arange(s.size)
    # Direction off the MEDIAN step, not the endpoints: a cut longitude
    # axis ends lower than it starts (0..180, -179.75..-0.25) without
    # being descending at all, and reversing it would bury the cut in the
    # middle of a run of backwards steps.
    if float(np.median(np.diff(s))) < 0.0:
        s, idx = s[::-1], idx[::-1]
    cuts = np.flatnonzero(np.diff(s) < 0.0)
    if cuts.size:
        # A folded longitude axis has exactly ONE descent — the meridian
        # where the circle was cut. Lift everything after it by a whole
        # turn and the axis is a single ascending run again. Anything else
        # (a second descent, or a latitude axis, which has no circle to be
        # cut on) is the one input np.interp will not report: its binary
        # search has no idea it is lost. Say so rather than answer wrongly.
        if not (wrap and cuts.size == 1):
            raise ValueError("coordinate axis is neither ascending nor "
                             "descending")
        k = int(cuts[0]) + 1
        s = np.concatenate([s[:k], s[k:] + float(wrap)])
    step = float(np.median(np.diff(s)))
    if wrap:
        # Fold onto the axis's own turn of the circle, from HALF A CELL
        # below its first node — fold from the node itself and a target
        # sitting just west of the western edge is thrown a whole turn
        # east instead of onto the edge cell it actually belongs to, so a
        # regional feed loses a half-cell strip down its western side
        # that its eastern side keeps.
        base = s[0] - 0.5 * step
        w = base + np.mod(w - base, float(wrap))
    if wrap and s[-1] - s[0] >= float(wrap) - 1.5 * step:
        s = np.append(s, s[0] + float(wrap))     # whole circle: no seam
        idx = np.append(idx, idx[0])
    i = np.rint(np.interp(w, s, np.arange(s.size))).astype("int64")
    ok = (w >= s[0] - 0.5 * step) & (w <= s[-1] + 0.5 * step)
    return idx[np.clip(i, 0, s.size - 1)], ok


# The state maps' terrain, and the globe wears the same one.
#
# NOT fb_topo. That is an ETOPO hillshade laid as a signed-alpha OVERLAY on
# top of the data fill -- it darkens and lightens whatever colour is already
# there and has no picture of its own. Evan, looking at it: "this is NOT the
# topography i was speaking of. please go get the topo thats used on the
# state maps."
#
# The state maps (fetch_and_plot_topography, in every `state_maps/*.py`) draw
# a BASE MAP instead: Natural Earth's NE1_HR_LC_SR_W_DR raster -- land cover,
# shaded relief, water and drainages, 21600x10800 at 1/60 deg -- read as RGB,
# flattened to luminance on the usual 0.299/0.587/0.114 weights, clipped to
# 50..200 ("to crush blacks/whites for drama before calculating shadows"),
# normalised, and run through LightSource(315, 45).shade with vert_exag 1.5
# and blend_mode 'soft'. It goes down at zorder 0.5, UNDER everything, and
# the data is drawn over it.
#
# So the globe gets a picture, not an overlay: the same pipeline, verbatim,
# rendered once for the world and shipped as a PNG the viewer lays under the
# fill. A picture is also the only honest way to carry it -- the relief is
# 1.85 km ground sample and the product grid is 0.25 deg, and pinning it to
# the grid is exactly what made the first attempt read as blocky noise the
# moment Evan zoomed in.
RELIEF_TIF = "NE1_HR_LC_SR_W_DR.tif"

# How much of that raster the page carries, and in what.
#
# The relief is a picture and the page is self-contained (fb_web_assets: no
# sidecars, no CDN), so resolution is paid in bytes on every globe emit. The
# first cut shipped 2048x1024 -- 0.176 deg/px, ~19 km -- as a PNG, and the
# viewer sampled it NEAREST: past about 6x zoom in the flat sector view the
# ground went to plaid, one flat tile per relief pixel. That is the "blocky
# stuff" Evan was looking at, and it was never the data grid.
#
# Two changes fix it and both are needed: the viewer samples BILINEAR now
# (meso_globe.html, reliefAt), and the picture carries real detail:
#
#     2048x1024   0.176 deg/px   ~19 km    png 1.01 MB   jpg85 0.37 MB
#     6144x3072   0.059 deg/px   ~6.5 km   png  8.9 MB   jpg85 3.2 MB
#     8192x4096   0.044 deg/px   ~4.9 km   png 14.5 MB   jpg85 5.2 MB
#
# JPEG rather than PNG because this is a photograph of the ground composited
# at ~0.3 weight UNDER the data fill: q85 ringing is invisible there, and the
# same bytes buy three times the linear resolution. Dial it with
# FB_RELIEF_PX=8192x4096. The raster itself is 21600x10800 (1/60 deg) and the
# real ceiling is the browser: the viewer keeps one byte per pixel, so
# 8192x4096 is a 33 MB array before the fill is drawn at all.
RELIEF_PX = (6144, 3072)
RELIEF_Q = 85
RELIEF_MIME = "image/jpeg"


def _relief_px():
    """RELIEF_PX, or FB_RELIEF_PX=WxH from the environment."""
    import os
    spec = (os.environ.get("FB_RELIEF_PX") or "").lower().replace(" ", "")
    try:
        w, h = (int(v) for v in spec.split("x", 1))
        if w > 0 and h > 0:
            return w, h
    except Exception:                                          # noqa: BLE001
        pass
    return RELIEF_PX


def _relief_image():
    """The world shaded-relief base map as (jpeg_bytes, [w, e, s, n]), or
    (None, None). Built once and cached beside the raster it came from: the
    read alone is a 700 MB GeoTIFF."""
    import logging
    import os
    try:
        import fb_paths
        cache = os.path.join(fb_paths.CACHE_DIR, "state_maps")
        src = os.path.join(cache, RELIEF_TIF)
        w_px, h_px = _relief_px()
        out = os.path.join(cache, "relief_world_%dx%d_q%d.jpg"
                           % (w_px, h_px, RELIEF_Q))
        if os.path.exists(out):
            with open(out, "rb") as fh:
                return fh.read(), [-180.0, 180.0, -90.0, 90.0]
        if not os.path.exists(src):
            logging.info("globe relief: %s not cached yet (the state maps "
                         "download it); skipping terrain", RELIEF_TIF)
            return None, None
        import io
        import numpy as np
        import rasterio
        from rasterio.enums import Resampling
        import matplotlib.pyplot as plt
        from matplotlib.colors import LightSource
        from PIL import Image
        with rasterio.open(src) as ds:
            data = ds.read((1, 2, 3), out_shape=(3, h_px, w_px),
                           resampling=Resampling.average)
        # the state maps' pipeline, verbatim
        r, g, b = data[0], data[1], data[2]
        grey = 0.299 * r + 0.587 * g + 0.114 * b
        grey = np.clip(grey, 50, 200)
        grey = (grey - 50) / (200 - 50)
        ls = LightSource(azdeg=315, altdeg=45)
        shaded = ls.shade(grey, cmap=plt.cm.gray, vert_exag=1.5,
                          blend_mode="soft")
        lum = np.rint(shaded[..., 0] * 255).astype("uint8")   # gray: R=G=B
        buf = io.BytesIO()
        Image.fromarray(lum, mode="L").save(buf, format="JPEG",
                                            quality=RELIEF_Q, optimize=True,
                                            progressive=False)
        pic = buf.getvalue()
        try:
            with open(out, "wb") as fh:
                fh.write(pic)
        except OSError:
            pass                       # cache is a nicety, not a requirement
        logging.info("globe relief: %dx%d, %.1f MB of %s",
                     w_px, h_px, len(pic) / 1e6, RELIEF_MIME)
        return pic, [-180.0, 180.0, -90.0, 90.0]
    except Exception as e:                                     # noqa: BLE001
        logging.warning("globe relief unavailable (%s)", e)
        return None, None


def _tile(grid_x, grid_y, *a, **kw):
    """Every globe tile through ONE door, so terrain lands on all of them
    the way _draw_geo_features lands it on every drawn chart -- rather than
    eleven call sites each having to remember."""
    return fb_meso_web.tile(grid_x, grid_y, *a, **kw)


def _band_on_grid(grid_x, grid_y, plon, plat, prate, levels):
    """A rate field banded onto the product grid as the chart's own
    BoundaryNorm bins: 0 below the first level (dry — the chart masks it
    and lets the fill show through), 1..n the ladder's bands, n+1 the
    over color. Integers, not values, because contourf's banding IS the
    chart's reading; interpolating rates and re-binning in the viewer
    would blur a band edge the forecaster reads as a threshold.

    Nearest-neighbor onto the target grid: the layer is a categorical
    wash over a 0.25° base, and both grids are regular."""
    px = np.asarray(plon, dtype="float64")
    py = np.asarray(plat, dtype="float64")
    pv = np.asarray(prate, dtype="float64")
    pv = np.ma.filled(np.ma.masked_invalid(pv), 0.0)
    if px.ndim == 2:
        px = px[0, :]
    if py.ndim == 2:
        py = py[:, 0]
    tx = np.asarray(grid_x, dtype="float64")[0, :]
    ty = np.asarray(grid_y, dtype="float64")[:, 0]
    # A non-finite coordinate axis has to be an ERROR, never a quiet blank
    # layer. Every comparison against NaN is False, so a NaN axis would
    # mark the whole grid uncovered and ship a dry planet that looks
    # exactly like a genuinely dry one — the fabricated calm world this
    # module refuses to draw. The caller drops the layer and says why.
    if not (np.isfinite(px).all() and np.isfinite(py).all()):
        raise ValueError("the precip feed's coordinate axes are not finite")
    if pv.shape != (py.size, px.size):
        raise ValueError(f"precip field {pv.shape} does not match its axes "
                         f"({py.size}, {px.size})")
    # Longitude wraps and the two grids need not agree on where the circle
    # is cut (the precip feed may run 0..360, or come back folded to ±180
    # with the seam mid-array); latitude does neither.
    iy, oky = _axis_index(py, ty)
    ix, okx = _axis_index(px, tx, wrap=360.0)
    vals = pv[np.ix_(iy, ix)]
    band = np.zeros(vals.shape, dtype="uint8")
    for k, lv in enumerate(levels):
        band[vals >= float(lv)] = k + 1
    band[~(oky[:, None] & okx[None, :])] = 0     # off the feed: dry, not smeared
    return band


# The globe's own lattice and floor for the trails. Coarser than the flat
# chart's: the drawn frame here is the whole planet, and a 0.25-degree world
# seeded at the chart's stride would ship tens of thousands of polylines onto
# a page that already runs 18-20 MB. 24 cells is 6 degrees, which puts a trail
# about every 600 km -- dense enough to read the flow, sparse enough to see
# through.
# The isobar interval the thickness globe contours, mb. See the note at its
# own contour call for why 2 and not 4, and why it must reach the boxology.
DP_HPA_GLOBE = 2.0

ORIGIN_STRIDE = 24
ORIGIN_MIN_BOLUSES = 0.5
ORIGIN_MAX_TRAILS = 900


def fb_boxology_sample_dem(grid_x, grid_y):
    """The terrain taper's DEM, or None. Named plainly because the thickness
    builder imports fb_boxology late and inside its own try."""
    import fb_boxology as bx
    return bx.sample_dem(grid_x, grid_y)


def _origin_layers(grid_x, grid_y, mslp, thk, elev):
    """AIR-MASS ORIGIN's two overlays for the thickness tile: (trails, codes).

    MERGED ONTO THE THICKNESS PAGE rather than shipped as a product of its own
    (Evan, 2026-09-18: "the air mass flow and thickness charts can be merged
    in the globe"). The thickness globe already carries the box shading and the
    hours-per-box, so all a separate AIR-MASS ORIGIN page ever added was these
    two channels -- at the price of two nearly identical 26 MB pages, each
    paying its own multi-minute blend, to show one field with and without an
    overlay. The viewer switches them in its own rack instead.

    What this costs every thickness build is the two trajectory passes, about
    15 s against a blend that is minutes. Optional exactly like the precip
    layer: a failure here drops the overlay, never the page.
    """
    import fb_airmass as am
    import fb_boxfcst as bf
    import fb_boxology as bx
    import boxology_origin as bo
    logging.info("global origin: tracing 12 h trails on %s...", thk.shape)
    trails = []
    try:
        tr = bf.trajectories(grid_x, grid_y, mslp, thk, 12.0,
                             stride=ORIGIN_STRIDE,
                             min_boxes=ORIGIN_MIN_BOLUSES,
                             mslp_sigma=3.0, thk_sigma=0.0, elev_m=elev)
        tr.sort(key=lambda t: -abs(t['boluses']))
        span = 2.5          # boxology_origin.BOX_SPAN, so the two
        for t in tr[:ORIGIN_MAX_TRAILS]:
            f = max(-1.0, min(1.0, float(t['boluses']) / span))
            # fb_boxology's own red and blue through white, so the globe
            # speaks the chart's colour language.
            c = (bx.WARM_COLOR if f > 0.15 else
                 bx.COLD_COLOR if f < -0.15 else "#FFFFFF")
            trails.append({"color": c, "boluses": t['boluses'],
                           "pts": np.column_stack([t['lon'],
                                                   t['lat']]).tolist()})
        logging.info("global origin: %d trails (stride %d)",
                     len(trails), ORIGIN_STRIDE)
    except Exception as e:                                 # noqa: BLE001
        logging.warning("global origin: trails skipped (%s)", e)

    # THE AIR-MASS LABELS, off their own long look-back.
    amlabels = []
    try:
        if elev is None:
            raise RuntimeError("no DEM, so no land/sea mask")
        water = np.asarray(elev) <= 0.0
        # THE SAME classifier the flat chart uses, coarsened grid and all
        # -- a second copy of the m/c derivation is the last thing this
        # product needs, given how many attempts it took to get right.
        codes, csig = bo.classify_grid(grid_x, grid_y, mslp, thk, water,
                                       log_to=logging.info)
        fc12 = bf.advance(grid_x, grid_y, mslp, thk, 12.0, mslp_sigma=3.0,
                          thk_sigma=0.0, elev_m=elev)
        ok = fc12['status'] == bf.STATUS_OK
        logging.info("global origin: segmenting air masses...")
        pats = am.basin_airmasses(codes, mslp, water=water, within=ok,
                                  sigma=csig)
        by_basin = {}
        for r in pats:
            by_basin.setdefault(r['basin'], []).append(r)
        for r in pats:
            j, i = r['lat_i'], r['lon_i']
            # Ties to the near partners in the same anticyclone whose code
            # differs: one air mass, modifying. Capped in length for the
            # reason boxology_origin caps it -- a steepest-ascent basin can
            # span a hemisphere and a tie asserts identity.
            tie = []
            for o in by_basin.get(r['basin'], []):
                if o is r or o['code'] == r['code']:
                    continue
                oj, oi = o['lat_i'], o['lon_i']
                dx = ((float(grid_x[oj, oi]) - float(grid_x[j, i]) + 180.0)
                      % 360.0) - 180.0
                if abs(dx) > 25.0 or abs(float(grid_y[oj, oi])
                                         - float(grid_y[j, i])) > 25.0:
                    continue
                tie.append([float(grid_x[oj, oi]), float(grid_y[oj, oi])])
            amlabels.append({"lon": float(grid_x[j, i]),
                             "lat": float(grid_y[j, i]),
                             "txt": r['code'],
                             "mod": bool(r['modifying']), "tie": tie})
        logging.info("global origin: %d air-mass codes, %d modifying",
                     len(amlabels),
                     sum(1 for a in amlabels if a["mod"]))
    except Exception as e:                                 # noqa: BLE001
        logging.warning("global origin: air-mass labels skipped (%s)", e)
    return trails, amlabels


def build_thickness_tile():
    """1000-500 mb thickness, the chart's dual blend: heights at 500 and
    1000 through blend_upper_air_models, (Z500−Z1000)/10 smoothed 1.5σ, on
    RdYlBu_r about the 540 line. The thickness contours ride the height
    channel in dam."""
    import weather_maps as wm
    import us_weather_maps as us
    from scipy.ndimage import gaussian_filter
    _release_engine(wm)
    try:
        _point_global(wm, us)
        when = _apply_time(wm, us)
        ext = list(wm.EXTENT)
        grid_x, grid_y, hgt500, _u, _v, _t, _r = _blend_upper(50000)
        _gx, _gy, hgt1000, _u1, _v1, _t1, _r1 = _blend_upper(100000)
        if grid_x is None or hgt500 is None or hgt1000 is None:
            raise RuntimeError("the thickness blends produced no field "
                               "(upstream models unavailable)")
        thk = gaussian_filter(
            (np.asarray(hgt500) - np.asarray(hgt1000)) / 10.0, sigma=1.5)
        # the CHART's own MSLP, derived from the same 1000 hPa blend
        # (weather_maps: mslp = 1000.0 + hgt1000 / 8.0) — pinned by test
        mslp = 1000.0 + np.asarray(hgt1000) / 8.0
        # 850 mb flow, the chart's barbs: wind crossing the thickness
        # isopleths reads directly as advection. Optional exactly like the
        # chart — a failed fetch drops the barbs, never the page.
        u850 = v850 = None
        try:
            _g8x, _g8y, _h8, u850, v850, _t8, _r8 = _blend_upper(85000)
        except Exception as e:                                 # noqa: BLE001
            logging.warning("global thickness: no 850 mb barbs (%s)", e)
        from matplotlib import colormaps
        import matplotlib.colors as mcolors
        cm = colormaps["RdYlBu_r"]
        norm = mcolors.TwoSlopeNorm(vmin=474, vcenter=540, vmax=600)
        # the TwoSlopeNorm is baked INTO the ramp samples, so the viewer's
        # linear interpolation reproduces the chart's asymmetric mapping
        ramp = [[int(round(c * 255)) for c in cm(norm(v))[:3]]
                for v in np.linspace(474.0, 600.0, 48)]
        fm = {"label": "1000-500 mb Thickness (dam)", "lo": 474.0,
              "hi": 600.0, "ramp": ramp,
              "ticks": [float(t) for t in range(474, 601, 6)]}
        import contourpy
        sx, sy = fb_meso_web._thin(grid_x, grid_y, fb_meso_web.WIRE_STEP_DEG)

        def _clines(cgen, lvl):
            out = []
            for seg in cgen.lines(float(lvl)):
                seg = np.asarray(seg)
                if seg.shape[0] < 4:
                    continue
                pts = seg[::2]
                if not np.array_equal(pts[-1], seg[-1]):
                    pts = np.vstack([pts, seg[-1]])
                out.append(pts.tolist())
            return out

        # The ISOBARS ride the hgt channel (draw_isobars' 4 mb ladder, the
        # one-treatment black-on-white with '%d mb' labels)...
        cg_p = contourpy.contour_generator(
            np.asarray(grid_x)[::sy, ::sx], np.asarray(grid_y)[::sy, ::sx],
            np.ma.masked_invalid(np.asarray(mslp)[::sy, ::sx]))
        # ISOBARS AT 2 mb, and the viewer thins them by zoom rather than this
        # picking one number for every view (Evan, 2026-09-18: "make the
        # isobar interval every 2 mb. if that happens to be seriously crowded
        # then do every 4 mb").
        #
        # WHY IT LOOKED LIKE 8. The viewer already has the ladder --
        # `rstride = vspan > 200 ? 3 : vspan > 90 ? 2 : 1` -- so 4 mb shipped
        # drew as 12 mb on the whole planet and 8 at the zoom a continent is
        # read at, which is what he was seeing and correctly. Shipping 2 turns
        # that ladder into 6 / 4 / 2: coarse where a planet would be mush,
        # 2 mb the moment you are close enough to read one.
        #
        # THE BOX SHADING IS CUT AGAINST THIS, so DP_HPA_GLOBE goes to
        # box_fields below too. fb_boxology's premise is to shade what is
        # drawn; a page contouring 2 mb while shading a 4 mb box grid shades
        # boxes that are not on it. The rate is unchanged by the swap -- the
        # quantum halves and the box area halves with it -- so the same
        # airmass is simply cut into more, smaller boxes at the same K/day.
        lines = [{"dam": float(lvl), "pts": pts}
                 for lvl in range(940, 1081, int(DP_HPA_GLOBE))
                 for pts in _clines(cg_p, lvl)]
        # ...and the thickness FAMILIES get their own channel wearing the
        # chart's colors and weights: blue cold of 540, red warm, and the
        # canonical trio bold — 528 purple, 540 blue, 570 orange. Literals
        # copied from the chart's line_specs, tripwired by test_meso_global.
        cg_t = contourpy.contour_generator(
            np.asarray(grid_x)[::sy, ::sx], np.asarray(grid_y)[::sy, ::sx],
            np.ma.masked_invalid(np.asarray(thk)[::sy, ::sx]))
        _accent = {528, 540, 570, 600}
        line_specs = [
            ([v for v in range(438, 540, 6) if v not in _accent],
             "#2E7DFF", 0.9),
            ([v for v in range(546, 649, 6) if v not in _accent],
             "#FF4536", 0.9),
            ([528], "#B84DFF", 1.8),
            ([540], "#2E7DFF", 2.0),
            ([570], "#FF8C1A", 1.8),
            ([600], "#D62728", 2.0),
        ]
        tl = [{"dam": float(lvl), "color": color, "lw": lw, "pts": pts}
              for lvls, color, lw in line_specs
              for lvl in lvls
              for pts in _clines(cg_t, lvl)]
        # The chart's precip-rate layer ("where the weather actually is —
        # essential in summer, when the thickness field itself is nearly
        # flat"), through the SAME adapter-patched hook the chart resolves
        # (the global patches point it at GFS), banded on the chart's own
        # BoundaryNorm ladder. Optional exactly like the chart's.
        pcp = pcp_meta = None
        try:
            _pr = wm.fetch_precip_rate(list(wm.EXTENT))
            if _pr is not None:
                plon, plat, prate = _pr
                # the chart's literals, tripwired by test_meso_global
                p_levels = [0.2, 0.5, 1, 2, 4, 8, 16, 32]
                p_colors = ['#9BE29B', '#4FCB4F', '#1FA81F', '#F7F754',
                            '#F7B32B', '#EE5A2A', '#C21F1F']
                pcp = _band_on_grid(grid_x, grid_y, plon, plat, prate,
                                    p_levels)
                pcp_meta = {"levels": p_levels, "colors": p_colors,
                            "over": '#7A0F0F', "alpha": 0.9}
        except Exception as e:                                 # noqa: BLE001
            logging.warning("global thickness: precip layer unavailable "
                            "(%s)", e)
        # Boxology: the chart's band-index field (fb_boxology.box_fields'
        # band is box_shading's — the SAME derivation the --boxology chart
        # shades), shipped whole with the module's own colors, and beside it
        # the hover readout's HOURS PER BOX off the same pass. The viewer
        # keeps both dark until the GUI's Boxology switch asks — the chart's
        # opt-in semantics.
        #
        # elev_m is the chart's own terrain taper, from the chart's own
        # sample_dem. This call predates the tapers (08-29 vs 09-07) and
        # never got it, so the globe shaded every plateau the chart
        # withdraws: 1,171 top-rung knots on 09-16, most a pixel or two,
        # 593 of them on Antarctica. A None (offline, NCEI down) skips the
        # taper, never the page — the same contract the chart keeps.
        # AIR-MASS ORIGIN's overlays, on this page rather than a second one.
        # Optional exactly like the precip layer above: a failure drops the
        # overlay, never the page, and the viewer's rack shows no switch for
        # a payload that came back without them.
        # ONE DEM read for the whole tile. The overlays and the box shading
        # both want the terrain taper, and asking fb_boxology twice does the
        # mesh index work twice -- test_meso_global counts the calls for
        # exactly this reason.
        elev = fb_boxology_sample_dem(grid_x, grid_y)
        trails = amlabels = None
        try:
            trails, amlabels = _origin_layers(grid_x, grid_y, mslp, thk, elev)
        except Exception as e:                                 # noqa: BLE001
            logging.warning("global thickness: air-mass overlays skipped "
                            "(%s)", e)

        box = box_meta = box_time = None
        try:
            import fb_boxology
            bf = fb_boxology.box_fields(
                grid_x, grid_y, mslp, thk,
                dp_hpa=DP_HPA_GLOBE, elev_m=elev)
            box = bf["band"]
            box_time = fb_boxology.box_time_bytes(bf["hours"], bf["why"])
            box_meta = {"warm": fb_boxology.WARM_COLOR,
                        "cold": fb_boxology.COLD_COLOR,
                        "alpha": [float(a) for a in fb_boxology.FILL_ALPHA],
                        "time": fb_boxology.box_time_meta()}
        except Exception as e:                                 # noqa: BLE001
            logging.warning("global thickness: boxology skipped (%s)", e)
        logging.info("global thickness: field ready")
        return _tile(grid_x, grid_y, u850, v850,
                                name=GLOBAL_TILE_NAME,
                                source=_ua_source(when),
                                hgt_lines=lines, hgt_unit="mb",
                                field=thk, fmeta=dict(fm, alpha=0.60),
                                tlines=tl, box=box, box_meta=box_meta,
                                box_time=box_time,
                                trails=trails, amlabels=amlabels,
                                pcp=pcp, pcp_meta=pcp_meta,
                                step_deg=0.25)
    finally:
        _release_engine(wm)


if __name__ == "__main__":
    # The auto-refresher's and the time rail's entry point: a SUBPROCESS
    # build, so the GUI's engine never contends with a background rebuild.
    #   python fb_meso_global.py <subcommand> <out_dir> [YYYYMMDDHH] [model]
    # The optional third argument is an absolute valid hour (UTC) — the
    # time-browse frame road; without it the build is the live analysis,
    # byte-for-byte the path it has always been. The optional fourth is
    # the model pick (blend/gfs/ecmwf), set BEFORE the hour resolves so
    # the pick's own cycle is what gets probed.
    import sys as _sys
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    _sub, _out = _sys.argv[1], _sys.argv[2]
    if len(_sys.argv) > 4 and _sys.argv[4].strip():
        set_model(_sys.argv[4])
    if len(_sys.argv) > 3 and _sys.argv[3].strip():
        set_valid_time(_sys.argv[3])
    print(emit_for(_out, _sub))
