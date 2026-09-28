#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""
FrostByte mesoanalysis window — browse the charts, don't launch them.

WHAT THIS IS
------------
The SPC Mesoscale Analysis page, for FrostByte's engines. A sector strip across
the top, parameter CATEGORY tabs under it (Surface / Upper Air / Thermodynamics
/ Wind Shear / Composite Indices), the parameters in each tab as a wall of
buttons, and the map filling everything below. Click a parameter, the map
changes. That is the whole interaction.

WHY IT IS NOT THE LAUNCHER
--------------------------
The Products view (the Mesoanalysis tab's other sub-tab, formerly the Regional
Maps tab) is for MAKING a chart: set pickers, press Generate, get a PNG. That
is the right shape when the output is a file you are going to hand to someone.
It is the wrong shape for the thing a forecaster actually does most of the
time, which is look -- 500 vorticity, then 300 jet, then surface, then back
to 500, walking the levels to build a picture. Through a launcher that is four
round trips and the chart you were comparing against is gone.

AND WHAT THIS VIEW SHOWS IS THE GLOBE
-------------------------------------
As of 2026-09-15, all of it. A parameter click lands on the earth, and
nothing swaps a flat PlateCarree chart in over the top. The flat chart is
not gone -- it is MADE, on the Products page, and \U0001f5fa Chart in Products
is the door: it arms that page's row on exactly what is on screen here and
raises it, one press of Generate away. Evan: "keep the globe in the GUI view
here... the image will be produced in the products tab instead of the browse
tab." The chart machinery below (the cache, the serial queue, build_command)
is untouched and still serves any host with no Products page behind it;
what changed is that no BROWSING gesture reaches it.

AND WHAT IT SHOWS IS THE ANALYSIS
---------------------------------
As of 2026-09-16, only the analysis. There was a Forecast tab here, a model
picker (Blend / GFS / ECMWF) and a time rail that ran on past now into the
forecast, and every forecast hour was a globe built on demand -- minutes a
step. Evan: "get rid of the forecast stuff in the mesoanalysis tab, it takes
too long to work", and "the forecast stuff under the products tab works
fine" -- that page's hours are made by the fan rota before anyone asks. The
time rail kept its past: it steps back through the archived analyses and
forward again to now, never beyond.

So there is no Generate button in this window. There is no dropdown. Every
parameter is one click away at all times, which is exactly what makes the SPC
page usable at 3 AM.

THE HARD PART: SPC IS INSTANT AND WE ARE NOT
--------------------------------------------
SPC pre-renders every parameter for every sector on their own machines, so a
click is an image fetch. FrostByte draws on demand, and a chart is roughly a
minute of GFS/RAP fetching, blending and contouring. Clicking a parameter and
staring at a spinner for a minute is not browsing.

Two things close most of that gap:

  * CACHE. Every chart drawn stays in memory, keyed by everything that defines
    it. Going back to 500 vorticity after looking at the jet is instant, which
    is the comparison you actually make. Evicted figures are CLOSED, not just
    dropped -- a matplotlib figure holds a canvas, and leaking twenty of them
    is a few hundred megabytes.

  * PREFETCH. Once you click anything, the window starts quietly drawing the
    REST of that category behind you. By the time you have read the first
    chart, its neighbors are usually already in the cache. This is why the
    prefetch is per-category rather than everything: the category you are
    looking at is the one you are about to click in.

THE CONSTRAINT THAT SHAPES ALL OF IT: RENDERS ARE STRICTLY SERIAL
-----------------------------------------------------------------
The regional adapters work by mutating weather_maps' module globals -- EXTENT,
the fetchers, the overlay hooks (see weather_maps.reset_engine). Two renders in
flight at once would stomp each other's engine state and produce two wrong
charts, and they would do it silently. So there is ONE worker at a time, always,
and everything queues behind it. A user click jumps the queue; prefetch jobs
wait at the back and are dropped wholesale the moment you change sector or
category, because they are no longer what you are looking at.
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
import os
import re
from collections import OrderedDict, deque
from datetime import datetime, timedelta, timezone

os.environ.setdefault("QT_API", "pyqt6")

from PyQt6.QtCore import Qt, QTimer, QUrl, QByteArray
from PyQt6.QtGui import QPixmap
from PyQt6.QtWidgets import (QWidget, QVBoxLayout, QHBoxLayout, QGridLayout,
                             QLabel, QPushButton, QComboBox, QTabWidget,
                             QStackedWidget, QSizePolicy, QCheckBox, QFrame,
                             QProgressBar, QPlainTextEdit, QScrollArea)

import fb_railform
from interactive_viewer import PageView, fit_map, is_fitted, _iter_geoaxes

# The world picker, for the strip's 🗺 button. Guarded like every other
# fb_pickmap import in this app (see frostbyte_gui.py): the button just does
# not appear if it is missing, rather than the tab failing to build.
try:
    import fb_pickmap
    import fb_pickmap_data
except Exception:
    fb_pickmap = fb_pickmap_data = None


# ---------------------------------------------------------------------------
# Parameter categories -- the tabs
# ---------------------------------------------------------------------------
# SPC's own grouping, because it is the grouping a forecaster already has in
# their head: what the surface is doing, what the flow aloft is doing, how
# unstable it is, how sheared it is, and what the composites make of the
# combination. Labels match the launcher's labels verbatim, and the subcommands
# are the ones frostbyte_gui._ANALYSIS_CMD translates them to -- two surfaces
# naming the same chart two different things is how a product menu rots.
#
# Within Upper Air the order is a height ladder, surface-up, NOT alphabetical:
# 925 -> 850 -> 700 -> 500 -> 300 -> 200 is how you read a sounding and how you
# click through this tab.
# The parameters whose FILL is a temperature, and so the only ones the Temps
# switch changes. Everything else on the panel fills with wind, moisture or an
# index, and weather_maps.DRAW_TEMP_STAMPS is a no-op on them.
TEMP_STAMP_PARAMS = ("mslp", "temp850", "temp700", "temp500")

CATEGORIES = [
    ("Surface", [
        ("Surface Analysis (MSLP)",        "mslp",      "any"),
        ("Surface 2 m Relative Humidity",  "surfrh",    "any"),
        ("Surface 2 m Dewpoint",           "surfdew",   "any"),
        ("Wind Chill / Heat Index",         "apptemp",   "any"),
        ("Precipitable Water (PWAT)",      "pwat",      "any"),
        ("1000-500 mb Thickness",          "thickness", "any"),
        # NASA GEOS's dust tracer (global) and NOAA's air-quality model
        # (North America): keyed on the hour, not on the rail's model.
        ("Dust Concentration (NASA GEOS)", "geosdust",  "any"),
        ("Dust Optical Depth (NASA GEOS)", "geosaod",   "any"),
        ("PM2.5 Now (NOAA AQM)",           "aqpm",      "rap"),
        ("Ozone Now (NOAA AQM)",           "aqo3",      "rap"),
        # NO AIR-MASS ORIGIN ROW. It is not a globe product any more -- it is
        # two switchable layers on the thickness page (fb_meso_global
        # ._origin_layers), so a row here would grey out the moment
        # fb_meso_global.supports() was asked, and a dead button is what this
        # table exists not to have. The flat chart keeps its own subcommand
        # for the Products page, where a separate PNG is exactly right.
    ]),
    ("Upper Air", [
        ("925 mb Temperature",             "temp925",   "any"),
        ("925 mb Relative Humidity",       "rh925",     "any"),
        ("925 mb Wind Speed",              "wind925",   "rap"),
        ("925 mb Dewpoint",                "dew925",    "rap"),
        ("925 mb Temp Advection",          "tAdv925",   "rap"),
        ("925 mb Moisture Advection",      "mAdv925",   "rap"),
        ("850 mb Temperature",             "temp850",   "any"),
        ("850 mb Theta-E",                 "thetae850", "rap"),
        ("850 mb Dewpoint",                "dew850",    "any"),
        ("850 mb Wind Speed",              "wind850",   "any"),
        ("850 mb Relative Humidity",       "rh850",     "any"),
        ("850 mb Moisture Advection",      "mAdv850",   "any"),
        ("850 mb Temp Advection",          "tAdv850",   "any"),
        ("850 mb Relative Vorticity",      "vort850",   "any"),
        ("850 mb Frontogenesis",           "fronto850", "any"),
        ("850 mb Vertical Velocity",       "omega850",  "any"),
        ("850 mb Temperature Anomaly",     "tanom850",  "any"),
        ("700 mb Temperature",             "temp700",   "any"),
        ("700 mb Wind Speed",              "wind700",   "any"),
        ("700 mb Temp Advection",          "tAdv700",   "any"),
        ("700 mb Relative Vorticity",      "vort700",   "any"),
        ("700 mb Vertical Velocity",       "omega700",  "any"),
        ("700 mb Theta-E",                 "thetae700", "rap"),
        ("700 mb Relative Humidity",       "rh700",     "any"),
        ("700 mb Frontogenesis",           "fronto700", "any"),
        ("500 mb Temperature",             "temp500",   "any"),
        ("500 mb Wind Speed",              "wind500",   "any"),
        ("500 mb Relative Vorticity",      "vort500",   "any"),
        ("500 mb Vertical Velocity",       "omega500",  "any"),
        ("500 mb Height Anomaly",          "hgtanom500", "any"),
        ("500 mb Water Vapor & Vorticity", "500wv",     "any"),
        ("500 mb Relative Humidity",       "rh500",     "any"),
        ("300 mb Wind Speed",              "wind300",   "any"),
        ("300 mb Divergence/Convergence",  "divcon300", "any"),
        ("300 mb Relative Humidity",       "rh300",     "any"),
        ("200 mb Wind Speed",              "wind200",   "any"),
        ("2 PVU Pressure & Wind",          "pv2pres",   "rap"),
        ("2 PVU Theta & Wind",             "pv2theta",  "rap"),
    ]),
    # Both severe tabs carry SPC's own parameter set now (2026-09-17).
    # The buoyancy ladder first, then the ingredients a forecaster reads to
    # decide whether to believe it -- inhibition, the moisture the parcel
    # was mixed from, the cloud base it condenses at, and the lapse rates
    # that decide how much of it there is.
    ("Thermodynamics", [
        ("SB CAPE (Surface-Based)",        "sbcape",    "any"),
        ("ML CAPE (Mixed-Layer)",          "mlcape",    "any"),
        ("MU CAPE (Most-Unstable)",        "mucape",    "any"),
        ("0-3 km CAPE (3CAPE)",            "cape3",     "any"),
        ("Normalized CAPE",                "ncape",     "any"),
        ("Downdraft CAPE (DCAPE)",         "dcape",     "any"),
        ("ML CIN",                         "mlcin",     "rap"),
        ("SB CIN",                         "sbcin",     "rap"),
        ("SB Lifted Index",                "sbli",      "rap"),
        ("SB LCL Height",                  "sblcl",     "rap"),
        ("Column Max Temp (Sfc-500 mb)",   "colmaxt",   "rap"),
        ("Kuchera Ratio",                  "kratio",    "rap"),
        ("MU Lifted Index + Winds",        "muli",      "any"),
        ("Surface Theta-E",                "thetaesfc", "rap"),
        ("100 mb Mean Mixing Ratio",       "mixr",      "rap"),
        ("ML LCL Height",                  "mllcl",     "rap"),
        ("700-500 mb Lapse Rate",          "lr75",      "rap"),
        ("850-500 mb Lapse Rate",          "lr85",      "rap"),
        ("0-3 km Lapse Rate",              "lr3",       "rap"),
        ("Tropo Ducting (VHF/UHF)",        "tropo",     "any"),
    ]),
    # The shear ladder, then the rotation half of the page: helicity, the
    # storm motion every storm-relative number is measured against, the
    # critical angle and the storm-relative winds.
    ("Wind Shear", [
        ("Effective Bulk Shear",           "eshear",    "rap"),
        ("Sfc-1 km Bulk Shear",            "shear1",    "rap"),
        ("Sfc-3 km Bulk Shear",            "shear3",    "rap"),
        ("Sfc-6 km Bulk Shear",            "shear6",    "rap"),
        ("Sfc-8 km Bulk Shear",            "shear8",    "rap"),
        ("Sfc-500 mb Bulk Shear",          "shear500",  "rap"),
        ("Effective SRH",                  "esrh",      "rap"),
        ("0-1 km Storm-Relative Helicity", "srh1",      "rap"),
        ("0-3 km Storm-Relative Helicity", "srh3",      "rap"),
        ("Bunkers Storm Motion",           "bunkers",   "rap"),
        ("Critical Angle",                 "critang",   "rap"),
        ("0-2 km Storm-Relative Wind",     "srw02",     "rap"),
        ("4-6 km Storm-Relative Wind",     "srw46",     "rap"),
        ("9-11 km Storm-Relative Wind",    "srw911",    "rap"),
        ("850-300 mb Mean Wind",           "mnwind",    "rap"),
        ("0-1 km Energy Helicity Index",   "ehi1",      "rap"),
        ("0-3 km Energy Helicity Index",   "ehi3",      "rap"),
    ]),
    ("Composite Indices", [
        ("Supercell Composite (RM)",       "scp",       "any"),
        ("Supercell Composite (LM)",       "scplm",     "any"),
        ("Sig Tornado (Eff Layer)",        "sigtor",    "any"),
        ("Sig Tornado (Fixed Layer)",      "sigtorf",   "any"),
        ("MU CAPE / Eff Shear",            "mueshear",  "any"),
        ("ML CAPE / Eff Shear",            "mleshear",  "any"),
        ("SB CAPE / 0-6km Shear",          "sbshear",   "any"),
    ]),
]

# The third field above is which engine can draw it AS A CHART: "any" runs
# everywhere, "rap" is the CONUS engine only -- either because the product
# rides a level GFS carries too coarsely to plot at this scale (the 925 mb
# suite) or because only weather_maps.py has the product wired and the
# OCONUS GFS adapters do not (the shear ladder and the rest of SPC's two
# pages).
#
# THAT IS A CHART GATE, NOT A DATA GATE, and the difference is the whole
# reason the Wind Shear tab used to be dead. Browse's click lands on the
# GLOBE, the globe builds every one of these off the GFS isobaric stack
# (fb_meso_global.supports), and _sync_buttons greys a button only when
# NEITHER half can serve it -- so these stay clickable everywhere and the
# tooltip says which half is gated. A button that vanishes reads as a bug,
# one that greys out reads as a fact about the data, and one that greys
# out over data we have reads as neither.

# Where the window opens. 300 mb is where a synoptic look starts: the jet tells
# you where the weather is going to be before any surface field does.
DEFAULT_CATEGORY = "Upper Air"
# Matched to frostbyte_gui._ANALYSIS_CMD's label for wind300, which is
# what the CATEGORIES comment means by not naming one chart two things.
DEFAULT_PARAM = "300 mb Wind Speed"

# The SPC/WPC/CPC outlooks and the WWA hazard charts are deliberately absent.
# They are not drawn by these engines; they are fetched as finished PNGs and
# re-framed, so there is no live figure to hand back. In a window whose whole
# premise is a live figure they would be a button that silently does nothing.
# They stay on the launcher tab, which is the right surface for "make a file".

# Mideast carries one extra parameter nothing else has.
MIDEAST_EXTRA = ("Dust / Shamal", "dust", "any")


# ---------------------------------------------------------------------------
# Regions and sectors -- the strip
# ---------------------------------------------------------------------------
# (label, engine, sector-key). `engine` is 'rap' for the CONUS interior via
# weather_maps.py, 'gfs' for the offshore boxes via us_weather_maps.py -- RAP
# has no grid over any of those, so it cannot analyze them at all. The sector
# key is what that engine's --sector flag wants; None means its own default.
#
# The overview is framed on sat.py's composite_na: the GOES-18 + GOES-19 mosaic
# from the satellite tab -- Hawaii at the southwest corner, Alaska across the
# top, east past Maine -- with GFS fields instead of ABI brightness temps.
US_SECTORS = [
    # The eleven mesoscale zooms are SPC's boxes (radar_mrms.REGIONS), named
    # here by PLACE, not by whose they are: the Products page's sector pickers
    # and the Satellite page's region menus both name these same places the
    # same way since 2026-09-20, and a picker that says "SPC: Midwest" beside
    # two that say "Midwest" reads like a different box. The keys are
    # untouched -- they are what the engine is handed, and what
    # WeatherLauncherApp._conus_sector_label reads a handoff back through.
    ("CONUS",                    "rap", None),
    ("Pacific Northwest",        "rap", "nw"),
    ("Southwest",                "rap", "sw"),
    ("Great Basin",              "rap", "gb"),
    ("Northern Plains",          "rap", "nplains"),
    ("Central Plains",           "rap", "cplains"),
    ("Southern Plains",          "rap", "splains"),
    ("Midwest",                  "rap", "mw"),
    ("Great Lakes",              "rap", "gl"),
    ("Northeast",                "rap", "ne"),
    ("East Central",             "rap", "ec"),
    ("Southeast",                "rap", "se"),
    ("Hawaii",                   "gfs", "hawaii"),
    ("Alaska",                   "gfs", "alaska"),
    ("Puerto Rico & Caribbean",  "gfs", "prcarib"),
    ("United States Overview",   "gfs", "us"),
]

# label -> (script key, domain flag, domains). The analysis engine for each
# region: RAP (weather_maps.py) for the US interior, the region's own GFS
# adapter everywhere else. There used to be a second column naming the
# FORECAST engine (forecast_maps.py for the US) for the Forecast tab; the tab
# is gone (2026-09-16), and a forecast chart is made on the Products page.
REGIONS = OrderedDict([
    ("United States",   ("conus_maps",      None, None)),
    ("Atlantic",        ("atl_maps",        None, None)),
    ("East Pacific",    ("epac_maps",       None, None)),
    ("Central Pacific", ("cpac_maps",       None, None)),
    ("Europe",          ("eu_maps",         None, None)),
    ("Middle East",     ("mideast_maps",    None, None)),
    ("West Pacific",    ("wpac_maps",       None, None)),
    ("Australia",       ("au_maps",         "--domain",
                         ["AU", "SY", "ME", "BN", "AD", "PH", "DN", "R"])),
    ("Arctic",          ("arctic_maps",     "--domain",
                         ["GR", "GS", "BK", "LP", "CH", "BF", "CA"])),
    ("Antarctica",      ("antarctica_maps", "--domain",
                         ["AP", "WD", "DML", "EA", "WL", "RS", "MB"])),
    # The whole planet, and LAST so the panel still opens on CONUS -- the
    # first entry is what the default region resolves to, and a world frame
    # is a heavy fetch to make anyone wait for just to reach the tab.
    #
    # The domain field is a STRING, not a list: Global has exactly one sector
    # and it is not a choice, so the Sector combo goes quiet the way it does
    # for Atlantic rather than offering a one-item menu that reads like a
    # decision. See _sync_region and build_command.
    #
    # us_maps because us_weather_maps.py IS the GFS adapter -- it already
    # draws the whole parameter suite off the global 0.25 deg feed, and its
    # 'global' sector unclamps the fetch box (see US_SECTORS there).
    ("Global",          ("us_maps",         "--sector", "global")),
])

# The one region whose renders are minutes rather than seconds, named once so
# the places that have to treat it differently (prefetch, above all) say WHY
# rather than testing a string literal in three files.
GLOBAL_REGION = "Global"

# NO SAVED_LOOKS TABLE HERE. This module used to carry a twin of
# frostbyte_gui.SAVED_LOOKS for a dropdown on the globe bar; the dropdown was
# removed on 2026-09-19 (this view saves minimal, always — see
# MesoPanel._save_current) and the table went with it. The looks a saved
# product can wear are a Products-page choice now, and frostbyte_gui owns the
# only copy.

# What the stitched view is built FROM: this suite's own regional products,
# each drawn by the engine that owns it.
#
# (label, module, patch-attr) -- patch-attr None means the NATIVE engine, which
# is weather_maps itself with no adapter over it (RAP with the NAM 3 km nest).
# Every adapter exposes _apply_region_patches, so the table is uniform and a
# new region is a line here rather than a branch somewhere.
#
# ORDER IS THE FILL ORDER, coarsest-covering first, so the tiles that take
# longest are not the ones you wait on to see anything. Whichever of these
# actually produce a field is the map; a region whose upstream is down is
# skipped, not fatal -- "I know they aren't all made yet" is the normal case,
# not an error condition.
STITCH_REGIONS = [
    # (label, engine module, --domain codes or None)
    #
    # The engine's own main() is what gets run (through fb_figcapture), so
    # each one applies its OWN region patches exactly as the command line
    # would. Nothing here re-does that: a second way to point an adapter at
    # its region is a second thing to drift.
    ("CONUS",           "weather_maps",            None),
    ("Atlantic",        "atl_weather_maps",        None),
    ("East Pacific",    "epac_weather_maps",       None),
    ("Central Pacific", "cpac_weather_maps",       None),
    ("Europe",          "eu_weather_maps",         None),
    ("Middle East",     "mideast_weather_maps",    None),
    ("West Pacific",    "weather_maps_wpac",       None),
    # The DOMAIN engines. Each domain is its own product over its own box, so
    # each becomes its own tile -- stitching only Greenland would leave the
    # rest of the Arctic bare on a map that HAS products for it. They come
    # last so the map fills with the big recognizable pieces first.
    ("Australia",  "au_weather_maps",
     ["AU", "SY", "ME", "BN", "AD", "PH", "DN", "R"]),
    ("Arctic",     "arctic_weather_maps",
     ["GR", "GS", "BK", "LP", "CH", "BF", "CA"]),
    ("Antarctica", "antarctica_weather_maps",
     ["AP", "WD", "DML", "EA", "WL", "RS", "MB"]),
]


def stitch_jobs():
    """STITCH_REGIONS flattened to one (label, module, domain) job per TILE.

    A domain engine expands to one job per domain; everything else is a single
    job. One flat list means the worker has no special case and the progress
    readout counts real tiles rather than table rows."""
    jobs = []
    for label, mod, domains in STITCH_REGIONS:
        if domains:
            for d in domains:
                jobs.append((f"{label} \u00b7 {d}", mod, d))
        else:
            jobs.append((label, mod, None))
    return jobs

# fb_pickmap_data.REGIONS keys its world-picker boxes "conus", "atl", ... —
# picker geography, not this panel's own region names. This is the one place
# that translates between them, for the pop-out landing map (_build_landing).
#
# No entry routes to a circumpolar disc: the Browse view draws no round
# whole-hemisphere overview (that is the Products view's N-POLAR/S-POLAR
# product, nested under fb_pickmap_data.REGIONS' arctic/antarctica rows), so
# the world picker here shows boxes only. Arctic and Antarctica's polar sectors (GR,
# GS, BK... / AP, WD, DML...) are still reached the same way every other
# sector is — pick the region, then _sync_region fills the Sector combo —
# which already puts them "under" the region without a second widget to
# build.
_WORLD_KEY_TO_REGION = {
    "conus": "United States", "atl": "Atlantic", "epac": "East Pacific",
    "cpac": "Central Pacific", "eu": "Europe", "mideast": "Middle East",
    "wpac": "West Pacific", "au": "Australia", "arctic": "Arctic",
    "antarctica": "Antarctica",
    # Not a box in fb_pickmap_data.REGIONS -- the landing map draws it as a
    # Badge (see _build_landing), since the whole planet has no outline to
    # point at.
    "global": "Global",
}

# Where the GLOBE turns when Region or Sector changes under it (see
# MesoPanel._show_where). The boxes are the engines' own framing, read out of
# their scripts' literal tables rather than copied here: the SPC sectors off
# radar_mrms.REGIONS (the same boxes as weather_maps.SPC_SECTORS by design,
# in a file a fifth the size), the GFS US sectors off us_weather_maps, the
# domain regions off each adapter's DOMAINS. The plain regions use the world
# picker's boxes, which are drawn to be recognizable, and a camera wants
# exactly that.
_HERE = _fb_sources.ROOT
_DOMAIN_SCRIPTS = {"Australia": "au_weather_maps.py",
                   "Arctic": "arctic_weather_maps.py",
                   "Antarctica": "antarctica_weather_maps.py"}
_ENGINE_TABLES = {}


def _engine_table(script, name):
    """The top-level literal dict `name = {...}` in an engine script, or {}.

    Read with ast, never imported: importing an engine pulls matplotlib and
    cartopy and re-points weather_maps' module globals, which this panel
    must not do from a combo change. Parsed once per session."""
    key = (script, name)
    if key not in _ENGINE_TABLES:
        import ast
        table = {}
        try:
            with open(_fb_sources.source(script[:-3]), "r",
                      encoding="utf-8") as fh:
                tree = ast.parse(fh.read(), filename=script)
            for node in tree.body:
                if isinstance(node, ast.Assign) and any(
                        getattr(t, "id", None) == name for t in node.targets):
                    val = ast.literal_eval(node.value)
                    table = val if isinstance(val, dict) else {}
                    break
        except (OSError, SyntaxError, ValueError):
            table = {}
        _ENGINE_TABLES[key] = table
    return _ENGINE_TABLES[key]


def where_box(region, sector):
    """[W, E, S, N] for a Browse Region and Sector label, or None.

    None for Global (the whole planet has no box to turn to) and for any
    table that cannot be read -- the camera then simply stays put."""
    try:
        if region == GLOBAL_REGION:
            return None
        if region == "United States":
            row = next((r for r in US_SECTORS if r[0] == sector), None)
            if row is None:
                return None
            _label, eng, key = row
            if eng == "gfs":
                box = _engine_table("us_weather_maps.py",
                                    "US_SECTORS").get(key)[1]
            else:
                box = _engine_table("radar_mrms.py",
                                    "REGIONS").get(key or "conus")
        elif region in _DOMAIN_SCRIPTS:
            box = _engine_table(_DOMAIN_SCRIPTS[region],
                                "DOMAINS").get(sector)["extent"]
        else:
            key = next((k for k, lab in _WORLD_KEY_TO_REGION.items()
                        if lab == region), None)
            box = next((row[2] for row in fb_pickmap_data.REGIONS
                        if row[0] == key), None)
        box = [float(v) for v in box[:4]]
    except (TypeError, ValueError, IndexError, KeyError, AttributeError):
        return None
    return box if len(box) == 4 else None


# The GLOBE's time rail: browse the analysis back through its own past
# without leaving the data view. HOURLY steps (Evan, 2026-09-06: "finer
# stepping with hourly frames") — the on-3-hour rungs ride the Best series
# as ever, and the hours between ride fb_meso_global's NOMADS hourly road;
# the parcel/composite products alone keep the 3-hour ladder (hour_served
# says so before a build is ever spawned). Still buttons, not a slider: each
# position is a full globe build (minutes in a subprocess, warmed by the
# rota) rather than a picture already made — a free-sliding scrubber over
# that cost would be a trap dressed as a control. The archive depth is
# fb_meso_global's own (UCAR's Best series), read live where possible; this
# is the fallback.
#
# BACKWARD ONLY, AND NOW IS THE WALL. The rail used to run on past now into
# the GFS forecast, with a model picker and a Forecast tab beside it, and
# every forecast hour was a globe built on demand — minutes a step. Evan,
# 2026-09-16: "get rid of the forecast stuff in the mesoanalysis tab, it
# takes too long to work". The forecast lives on the Products view's model
# page, whose hours the fan rota has already made. A step forward here
# walks back toward now and lands on the live analysis, never past it.
GLOBE_TIME_STEP_H = 1
GLOBE_TIME_JUMP_H = 24
GLOBE_TIME_PAST_H = 72

# The rail's ▶: loop playback across the BUILT frames, the satellite bar's
# player shape re-expressed over globe pages. A consumer, never a producer:
# playing flips through what is on disk and holds at gaps while the
# launcher fills them; it never launches a build itself. While ▶ runs,
# globe_frames_wanted widens from the parked hour's neighbors to every
# missing rung of the LOOP WINDOW — the last day, the SPC-style sweep —
# every third hour first (newest first), then the hours between, so the
# loop spans the day early and gains frame rate after. The launcher builds
# that list back to back as a reader's ask (_globe_loop_frames): it used to
# wait for the refresh rota to go idle, which it never does, so the loop
# never had a frame to play (2026-09-24). The speed ladder
# stops at 4x: a flip ships a whole payload into the live page through
# FB_LOAD, and asking for that eight times a second is asking the pane to
# fall behind its own timer.
GLOBE_LOOP_SPEEDS = ((1200, "1x"), (600, "2x"), (300, "4x"))
GLOBE_LOOP_BACK_H = 24
GLOBE_LOOP_FIRST_PASS_H = 3     # the build order's first pass: every 3rd hour

# HOW FAR BEHIND NOW A PAGE MAY BE before the pane says so out loud.
#
# The shipped sample has always announced itself (_seed_note): a real map of
# the right product, but the sky on the day the build was cut, and the only
# person who could tell was the one reading the header. A page off the CACHE
# is in exactly that position and said nothing. A launch opens on the newest
# globe on disk -- which is the whole reason the first screen is a drawn map
# and not a blank pane -- and if the machine was off overnight that map is
# yesterday's, under a readout saying "live analysis". Evan, 2026-09-20,
# pointing at a globe valid 19 Sep 09Z at 06Z on the 20th: "here's what the
# installed app is showing for time and date".
#
# Three hours, not one: the grid is hourly and a full rota sweep of the
# parameter wall takes the better part of an hour, so the last product in a
# sweep is legitimately an hour or two behind. Flagging that would be crying
# wolf at the rota doing its job.
GLOBE_STALE_H = 3

# The 'valid' line every built page carries in its own payload
# (fb_meso_global._meta_valid), in the two shapes it is written in: the hour
# for an analysis globe, the minute for a storm globe. It sits about 21 kB
# in, so the head read below never touches the other 24 MB.
_PAGE_VALID_RE = re.compile(rb'"valid":\s*"([^"]{6,32})"')
# HOUR FIRST, and the order is load-bearing: strptime reads "%H%M" off the
# two digits of "09Z" as hour 0 minute 9, so the minute form tried first
# turns every analysis globe into one a few minutes past midnight. The hour
# form simply fails on "0617Z" (the literal Z lands on "17Z") and falls
# through, which is the way round that cannot be wrong.
_PAGE_VALID_FMTS = ("%d %b %Y %HZ", "%d %b %Y %H%MZ")
_PAGE_VALID_HEAD = 65536
_page_valid_cache = {}


def page_valid_utc(path):
    """The UTC time a built globe page CLAIMS, or None.

    Read off the page's own payload rather than its mtime: the two agree to
    within the minutes a build takes, but the payload is the claim the page
    puts on screen, and it is the one the reader is being asked to believe.
    A page browsed from the archive says the hour it was aimed at, which the
    mtime would get wrong by however long ago you asked for it.

    Cached on (path, mtime, size) because the rail's readout asks on every
    refresh and the answer only changes when the file does."""
    try:
        st = os.stat(path)
    except OSError:
        return None
    key = (os.path.abspath(path), st.st_mtime_ns, st.st_size)
    if key in _page_valid_cache:
        return _page_valid_cache[key]
    when = None
    try:
        with open(path, "rb") as fh:
            m = _PAGE_VALID_RE.search(fh.read(_PAGE_VALID_HEAD))
        if m:
            said = m.group(1).decode("utf-8", "replace").strip()
            for fmt in _PAGE_VALID_FMTS:
                try:
                    when = datetime.strptime(said, fmt).replace(
                        tzinfo=timezone.utc)
                    break
                except ValueError:
                    continue
    except OSError:
        when = None
    if len(_page_valid_cache) > 64:
        _page_valid_cache.clear()
    _page_valid_cache[key] = when
    return when


def page_age_h(path, now=None):
    """Whole hours between a page's claimed valid time and now, or None when
    the page does not say. Negative for a page aimed ahead of the clock,
    which is not a thing the archive-only rail can produce but is cheaper to
    carry than to rule out."""
    when = page_valid_utc(path)
    if when is None:
        return None
    now = now or datetime.now(timezone.utc)
    return int((now - when).total_seconds() // 3600)

# How many drawn figures to hold. Each is a live matplotlib canvas of roughly
# 8 MB, so this is a memory budget, not a guess: ~380 MB at the cap. It was
# sized for the Forecast tab's hour fan (one product across 25 hours, with
# room for the category around it), which is gone; the cap is a ceiling, not
# an allocation, and costs only what actually gets drawn.
CACHE_MAX = 48

# ONE per row: the parameter wall lives in the left rail now (see the layout
# in MesoPanel.__init__), and a rail is a column. At six across they were
# 45px wide with "925 mb Moisture Adv" elided to nothing.
PARAM_COLUMNS = 1

# Engine-log subrow. Bounded like _failures is bounded: this is a window onto a
# stream, not an archive of it -- a long session fetching twenty products would
# otherwise hold every line any engine ever printed. QPlainTextEdit enforces the
# cap itself by dropping from the TOP, which is the end nobody is reading.
LOG_MAX_LINES = 400
LOG_ROWS = 7               # visible lines when the subrow is open


# The category picker's labels: the full names stay the keys (and the
# tooltips); these are what fits two rows of a 300 px rail.
CATEGORY_SHORT = {"Thermodynamics": "Thermo", "Composite Indices": "Composites"}


def _param_level(label):
    """'850 mb Theta-E' -> '850 mb', '2 PVU Theta & Wind' -> '2 PVU';
    None for a label not led by a level."""
    m = re.match(r"(\d{3} mb|\d+ PVU)\b", label)
    return m.group(1) if m else None


class _ParamButton(QPushButton):
    """One parameter. Checkable so the active chart is visibly the active one --
    SPC highlights the current parameter and that is most of how you keep your
    place while clicking around."""

    def __init__(self, label, subcommand, engine, parent=None):
        super().__init__(label, parent)
        self.subcommand = subcommand
        self.engine = engine
        self.setCheckable(True)
        # Styled by the app QSS (QPushButton#Param): quiet at rest, accent-
        # filled when checked. Without the object name these inherit the
        # default accent fill and a tab of thirty parameters reads as thirty
        # active buttons with no way to see which chart is on screen.
        self.setObjectName("Param")
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setSizePolicy(QSizePolicy.Policy.Expanding,
                           QSizePolicy.Policy.Fixed)


class MesoPanel(QWidget):
    """The browser itself, as a plain panel.

    A PANEL and not a window, because it lives as the Mesoanalysis tab's
    Browse view -- that is the one place it cannot be missed, and it keeps
    the Products view (the launcher, formerly the Regional Maps tab) exactly
    as it was so the save-a-PNG workflow is untouched. \u29c9 Pop out
    detaches this same widget into a top-level window when you want the chart
    to own a screen; Put back returns it to the tab.

    There is exactly ONE of these in the app, and the pop-out reparents it
    rather than building a second. That is not tidiness: renders are strictly
    serial because the adapters mutate weather_maps' module globals, so a
    second panel would mean a second cache and a second queue racing the first
    through one shared engine."""

    def __init__(self, owner, script_for, render):
        super().__init__(owner)
        self.script_for = script_for
        self._render = render

        # --- render state -------------------------------------------------
        self._cache = OrderedDict()    # key -> Page, oldest first (LRU)
        self._queue = deque()          # keys waiting; user clicks go on front
        self._active = None            # key currently rendering, or None
        self._want = None              # key the user is actually looking at
        self._page_widget = None
        # Pop-out state: where in the tab we came from, the placeholder left
        # behind, and the window geometry to restore next time.
        self._owner = owner
        self._home = None
        self._stub = None
        self._geo = None
        # Prefetch waits for a real click. The default parameter is CHECKED at
        # construction so the window opens with something highlighted, so
        # "something is checked" cannot be the gate -- using it meant merely
        # opening the window started pulling twenty model fields off THREDDS
        # before the user had asked for anything at all.
        self._user_clicked = False
        # Prefetch failures since the last context change, for the queue label
        # (see _failed). Bounded: this is a symptom display, not a log.
        self._failures = deque(maxlen=48)
        # The opening chart the boot window waits on. See warm_start.
        self._warm_key = None
        self._warm_done = False
        # The embedded globe — this panel's MAIN VIEW since 2026-08-29 (see
        # show_globe). Built lazily on first need: tests construct panels by
        # the dozen and must not pay for a web engine each.
        self._globe_pane = None
        self._globe_web = None
        self._globe_keep_btn = None
        self._globe_saved = False        # is the globe on screen kept?
        self._globe_is_sample = False    # ...or the shipped sample?
        self._globe_path = ""
        self._globe_landed = False
        # Fingerprint of the VIEWER the live page was built from (the baked
        # file minus its payload). A swap may only carry data into a page
        # drawing it the same way; see _viewer_sig / _swap_payload.
        self._globe_sig = None
        # Which overlay bundle the LIVE page already holds. The bundle is
        # megabytes and a product click is a payload swap, so it is handed
        # over only when the page has not got this one — see
        # _push_globe_overlay.
        self._globe_overlay_stamp = None
        # True once the pane's viewer page is loaded AND answers to
        # window.FB_LOAD — from then on, product switches are payload swaps
        # into the live page (camera survives, no flash), never navigations.
        self._globe_web_ready = False
        # True once a page has finished LOADING in the pane, whatever vintage
        # it is. Separate from _globe_web_ready on purpose: that one also
        # demands FB_LOAD, which a globe baked before the one-viewer refactor
        # does not answer, and the boot window must not sit on the splash
        # waiting for an answer that is never coming. See globe_ready.
        self._globe_up = False
        # Whether the pane's web view can TELL us it finished loading. A view
        # without the signal (a Qt build without it, a stub) is never going
        # to report, so nothing may wait on it. See globe_ready.
        self._globe_watches_load = False
        # True while the globe holds the stack AGAINST background paints.
        # Set every time the globe comes up, cleared by a fresh deliberate
        # chart ask (a parameter click, ▶). The first cut keyed this on
        # _user_clicked, which arms once per SESSION — so after your first
        # click of the day, every prefetch landing thereafter could shove
        # the globe aside (Evan hit it changing products, 2026-08-29).
        self._globe_hold = False
        # WHERE IN TIME the globe is parked. None = the live analysis
        # (every existing path, byte-for-byte); an aware datetime = the
        # time rail's target hour, served by frame pages the launcher
        # builds in a subprocess. See _globe_step / _globe_go.
        self._globe_when = None
        # The hour whose frame is BUILDING for the rail, while one is: the
        # rail is aimed there (_globe_when) but the pane still shows the hour
        # it left, and the readout says "building" until the frame lands. A
        # refused or failed build puts the rail back (see _globe_go).
        self._globe_building = None
        # ▶ loop playback over the built frames: the timer (made on first
        # play), whether it is running, and where on the speed ladder.
        self._globe_play_timer = None
        self._globe_playing = False
        self._globe_play_speed_idx = 0
        # Has the user aimed this panel at anything yet? _user_clicked is the
        # CHART gate and stays false through a globe-only session, so the
        # where/when controls needed their own: without it, changing region or
        # hour after a click did nothing at all, because the only thing
        # listening was the chart path nobody takes any more.
        self._browsed = False
        # Newest engine narration line, for the log subrow's collapsed tail.
        # Set before _build_log runs, which reads it to paint the empty tail.
        self._log_last = ""

        root = QVBoxLayout(self)
        root.setContentsMargins(6, 6, 6, 6)
        root.setSpacing(5)

        # Everything the tabbed view shows lives in ONE child (self._content)
        # rather than directly in root, so pop_out() can swap it out for the
        # landing map (see _build_landing) without touching the widgets
        # inside -- their layout, their state, their signal wiring are all
        # exactly what _sync_region etc. already expect.
        # TWO COLUMNS, not a stack. Everything that is not the map lives in a
        # fixed rail on the left and the map takes the whole rest of the page,
        # which is College of DuPage's satrad shape and the same one the
        # Satellite & Radar tab wears (see setup_sat_radar_tab). Stacked, the
        # chrome came to ~300px -- a mode bar, a strip, a five-row wall of
        # parameter buttons, a log toggle -- so on a 1080p window the earth
        # this panel exists to show got less than half the height and none of
        # the width it was already wasting.
        self._content = QWidget()
        content = QHBoxLayout(self._content)
        content.setContentsMargins(0, 0, 0, 0)
        content.setSpacing(6)

        self._rail, rail = self._build_rail()
        # Kept by name, every one of them: the rail is a fixed 300px column
        # with no horizontal scrollbar, so "does this block fit" is an
        # invariant something has to be able to ask. See
        # test_the_rail_fits_the_column, and _build_rail for what it cost
        # when a block did not.
        self._strip = self._build_strip()
        rail.addWidget(self._strip)
        rail.addWidget(self._build_categories())
        # The set-once switches sit UNDER the wall: the wall is the
        # navigation, and every line above it is a line the first parameter
        # click has to scroll past. See _build_extras.
        self._extras = self._build_extras()
        rail.addWidget(self._extras)
        self._log_box = self._build_log()
        rail.addWidget(self._log_box)
        rail.addStretch(1)
        content.addWidget(self._rail)

        # The status line and the progress bar stay with the MAP, not with the
        # controls: _build_progress is deliberately "the last thing before the
        # chart -- it sits against the top of the chart, which is where your
        # eyes already are while you wait", and that adjacency is the whole
        # point of it. In the rail it would be a bar in a menu.
        right = QVBoxLayout()
        right.setContentsMargins(0, 0, 0, 0)
        right.setSpacing(4)
        self._topbar = self._build_topbar()
        right.addWidget(self._topbar)
        right.addWidget(self._build_status())
        right.addWidget(self._build_progress())
        right.addWidget(self._build_map(), 1)
        content.addLayout(right, 1)
        root.addWidget(self._content, 1)

        # The pop-out window's entry screen -- world map, armed on wherever
        # the strip is already pointed. Hidden until pop_out() shows it; None
        # (and skipped) if fb_pickmap is not importable, same degrade as
        # every other fb_pickmap caller in this app.
        self._landing = self._build_landing() if fb_pickmap is not None else None
        if self._landing is not None:
            root.addWidget(self._landing, 1)
            self._landing.setVisible(False)

        # Signals last, and deliberately so. Building the tabs fires
        # currentChanged as the first tab is added, and building the strip
        # fires currentIndexChanged as each combo is filled -- both land in
        # slots that read the status bar, which is built after them. Wiring
        # here means no slot can run against a half-built window.
        self.region.currentIndexChanged.connect(self._on_region)
        self.sector.currentIndexChanged.connect(self._on_sector)
        self.prefetch.toggled.connect(self._on_prefetch_toggled)
        self.tabs.currentChanged.connect(self._on_category)

        self._sync_region()
        self._select_default()

    # -- construction ----------------------------------------------------
    # COD's satrad page is a fixed 250px #navigation with #display taking the
    # remaining ~80%. Ours is a touch wider: the parameter wall is in here, and
    # "925 mb Moisture Adv" on a button needs the room.
    RAIL_W = 300

    def _build_rail(self):
        """The left column, and the (scroller, layout) to fill it with.

        It SCROLLS because the wall of parameters is thirty buttons a category
        once it is one-per-row, which is taller than a 1080p tab on its own —
        and the map must not be the thing that gives way for it."""
        rail = QScrollArea()
        rail.setWidgetResizable(True)
        rail.setFixedWidth(self.RAIL_W)
        rail.setFrameShape(QFrame.Shape.NoFrame)
        rail.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        rail.setStyleSheet("QScrollArea { background: transparent; }"
                           "QScrollArea > QWidget > QWidget "
                           "{ background: transparent; }")
        inner = QWidget()
        # A CEILING, so one over-wide control can never blank the wall again.
        # setWidgetResizable(True) sizes this child to the viewport OR to its
        # own minimum, whichever is larger, and with no horizontal scrollbar
        # "larger" just means clipped. The old Forecast tab's time bar asked
        # for 706px and got it: every parameter button stretched to
        # match, and a QPushButton centers its label, so thirty labels moved
        # off the viewport at once and the tab read as thirty empty rows.
        # QWidget::resize honors a maximum, so the next control that outgrows
        # the column loses its own tail instead of taking the navigation
        # with it.
        inner.setMaximumWidth(self.RAIL_W)
        box = QVBoxLayout(inner)
        box.setContentsMargins(0, 0, 4, 0)
        box.setSpacing(5)
        rail.setWidget(inner)
        return rail, box

    def _build_landing(self):
        """The pop-out window's entry screen: the same world map the Products
        view uses, no discs (see _WORLD_KEY_TO_REGION), armed on whichever
        region the strip already carries. That arming is what makes CONUS
        the default without this widget knowing it -- CONUS is just REGIONS'
        own first entry, and armed-by-current-value is true whether "current"
        is the untouched default or wherever you left it last, since the
        combo it reads is the same persistent one the tab strip drives."""
        card = QWidget()
        lay = QVBoxLayout(card)
        lay.setContentsMargins(24, 20, 24, 16)
        lay.setSpacing(8)

        head = QLabel("Pop out to — pick a region")
        head.setStyleSheet("font-weight:bold; font-size:14px;")
        lay.addWidget(head)

        self._landing_panel = fb_pickmap.PickMapPanel(
            fb_pickmap_data.WORLD_EXTENT, idle_text=fb_pickmap_data.REGION_IDLE)
        self._landing_panel.setMinimumHeight(320)
        # A BADGE for Global, not a box: it has no geography to point at --
        # every box on the map is inside it -- and fb_pickmap.Badge is the
        # primitive for exactly that, drawn in pixel space at the top-left
        # where it cannot be mistaken for a region you could zoom into.
        #
        # It lives here and not in fb_pickmap_data.REGIONS because that table
        # feeds the Products view too, and Products has no global row to jump
        # to. The Browse view has the Global region; the launcher does not.
        self._landing_panel.map.set_features(
            [fb_pickmap.Box(key, label, b[0], b[1], b[2], b[3], tip)
             for key, label, b, tip, _disc in fb_pickmap_data.REGIONS]
            + [fb_pickmap.Badge(
                "global", "GLOBAL",
                "the whole planet · GFS 0.25° base with ICON 13 km over the "
                "frame and the NAM 3 km nest over CONUS blended in")])
        self._landing_panel.map.picked.connect(self._on_landing_picked)
        lay.addWidget(self._landing_panel, 1)

        # The armed box is already a valid pick -- clicking it (or this link)
        # is the same one click either way, so keeping the view you had costs
        # no more than changing it.
        skip = QPushButton("Keep the current view →")
        skip.setCursor(Qt.CursorShape.PointingHandCursor)
        skip.setFlat(True)
        skip.clicked.connect(self._skip_landing)
        lay.addWidget(skip, 0, Qt.AlignmentFlag.AlignRight)
        return card

    def _show_landing(self):
        """Arm the landing map on the region the strip is already pointed at
        and show it in place of the rest of the panel."""
        key = next((k for k, lab in _WORLD_KEY_TO_REGION.items()
                    if lab == self._region()), None)
        self._landing_panel.map.set_armed(key)
        self._content.setVisible(False)
        self._landing.setVisible(True)

    def _hide_landing(self):
        if self._landing is not None:
            self._landing.setVisible(False)
        self._content.setVisible(True)

    def _on_landing_picked(self, f):
        self._apply_region_pick(f.key)
        self._hide_landing()

    def _skip_landing(self):
        self._hide_landing()

    def _build_strip(self):
        """The rail's control card: WHERE the chart points, the LIVE LAYERS
        on the globe, and the ACTIONS that make or keep a product.

        This was one wrapping FlowLayout of eighteen controls — written for
        the full width of a tab, folded wherever the 300px column happened to
        cut it, so "Temps Last Global" shared a line and Region's combo could
        land a line away from its caption. Evan, 2026-09-06: "reorganize and
        redone completely... it's very sloppy." It became three bordered
        cards, the same form language the specialty rails wear (fb_railform)
        — and on 2026-09-18 the second and third LEFT the rail for the bar
        over the globe (_build_topbar), so only the location card is placed
        here. Their widgets are still built here, in the old order:

          · location — Region and Sector
          · Live layers — Isotherms, the four live globe overlays, and
            Boxology
          · actions — build (Global / Chart / Last), file (Save), and the
            pane itself (Fit / Hide controls / Pop out)

        The render/background switches (Temps, Roads, Prefetch, Auto) moved
        BELOW the parameter wall (_build_extras): they are
        set-once options, and every line they took up here pushed the wall —
        the actual navigation — further off the top screen. Every widget,
        signal, tooltip and default in here is the one the old strip had;
        only the arrangement is new.
        """
        strip = QWidget()
        col = QVBoxLayout(strip)
        col.setContentsMargins(0, 0, 0, 0)
        col.setSpacing(6)

        def _card(title=None):
            w = QWidget()
            w.setObjectName("RailBlock")
            w.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
            v = QVBoxLayout(w)
            v.setContentsMargins(8, 6, 8, 7)
            v.setSpacing(5)
            col.addWidget(w)
            if title:
                lab = QLabel(title)
                lab.setStyleSheet("font-weight:bold;")
                v.addWidget(lab)
            return v

        def _line(v, caption=None):
            h = QHBoxLayout()
            h.setContentsMargins(0, 0, 0, 0)
            h.setSpacing(6)
            v.addLayout(h)
            if caption:
                lab = QLabel(caption)
                lab.setObjectName("Muted")
                h.addWidget(lab)
            return h

        # --- location: region and sector ----------------------------------
        where = _card()
        r = _line(where, "Region")
        self.region = QComboBox()
        self.region.addItems(list(REGIONS))
        fb_railform.let_expand(self.region)
        # The panel opens GLOBAL: the globe is the main view and every
        # product builds on it, so the region a click means by default is
        # the planet. The regional PlateCarree charts are still one region
        # pick away — they just stop being what a bare click lands on.
        # (Evan, 2026-08-29: "all products should be a globe, and the
        # dropdown should default to global.")
        if "Global" in REGIONS:
            self.region.setCurrentText("Global")
        r.addWidget(self.region, 1)

        # The 🗺 world-picker button that sat beside this combo is gone
        # (Evan, 2026-09-21): the globe is the map. It was the only way onto
        # the landing picker (_show_landing), which now has no button.

        r = _line(where, "Sector")
        self.sector = QComboBox()
        fb_railform.let_expand(self.sector)
        r.addWidget(self.sector, 1)

        # --- the live layers and the actions -------------------------------
        # BUILT here, PLACED by _build_topbar: they were two more cards in
        # this rail until 2026-09-18, and ride the bar over the globe now —
        # the same place the Satellite & Radar globe keeps its switches and
        # its Now / Save / Enlarge, so the controls are in one spot on every
        # tab. The rail keeps what is navigation: where, and which parameter.

        self.fit_btn = QPushButton("\u2922 Fit")
        self.fit_btn.setObjectName("Outline")
        self.fit_btn.setEnabled(False)
        self.fit_btn.setToolTip(
            "Put the chart back to the framing the product drew it at.\n"
            "Grayed out until you have zoomed or panned. Not the toolbar's "
            "Home \u2014 that replays a stack the wheel never pushes onto.")
        self.fit_btn.clicked.connect(self.fit_view)

        self.collapse_btn = QPushButton("\u25b4 Hide controls")
        self.collapse_btn.setObjectName("Outline")
        self.collapse_btn.setToolTip(
            "Fold the parameter tabs away and give the whole pane to the "
            "chart. The sector strip stays, so you can still change where and "
            "when without unfolding.")
        self.collapse_btn.clicked.connect(self.toggle_controls)

        # \u29c9 Pop out: the same widget, reparented into a window of its own.
        # The tab is where you find it; the window is where you read a chart at
        # full screen. Mirrors sector_map's pop-out on the satellite panel.
        self.popout_btn = QPushButton("\u29c9 Enlarge")
        # Outline, like ProductBar's: it closes the same Refresh / Save /
        # Enlarge trio the other globes end their bars with. The trio went
        # neutral on 2026-09-21 -- a bar of accent fills marked nothing.
        self.popout_btn.setObjectName("Outline")
        self.popout_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.popout_btn.setToolTip(
            "Detach this panel into its own window \u2014 minimize, maximize and "
            "park it on a second screen. Press again to put it back in the "
            "tab.")
        self.popout_btn.clicked.connect(self.toggle_popout)

        # THIS PANEL HAS NO SAVED-LOOK PICKER. It used to carry a twin of the
        # Products page's dropdown, sitting on the bar beside 💾 Save --
        # Evan, 2026-09-19: "this drop down menu needs to be removed because
        # it should always be set to minimal. The broadcast option belongs in
        # the products tab with the regular charts." The view on screen is
        # the minimal look (fb_banner.LITE, via fb_figcapture) and now so is
        # everything that leaves here, whatever settings.json says: a
        # broadcast copy is a Products-page Generate, which is where the
        # dropdown lives (frostbyte_gui.SAVED_LOOKS, _make_saved_look_combo).
        #
        # This panel writes nothing to the output tree itself (see the module
        # docstring) -- Save hands the chart on screen to the Preview deck's
        # scratch, exactly like a launcher run would, and the deck's own 💾
        # Save is what actually keeps it. One extra click, but it means
        # Mesoanalysis never grows a second "where do files go" decision.
        self.save_btn = QPushButton("\U0001f4be Save")
        self.save_btn.setObjectName("Outline")
        self.save_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.save_btn.setToolTip(
            "Keep exactly what is on screen — the minimal look, no broadcast "
            "plate or watermark.\n"
            "It goes to the Preview tab, the same way a launcher run does — "
            "press \U0001f4be Save there to keep it in your output folder.\n"
            "For the full broadcast product, Generate this chart on the "
            "Products view.")
        self.save_btn.clicked.connect(self._save_current)

        # The 🧵 Stitch button lived here until 2026-08-29: 29 serial engine
        # runs captured as picture tiles, half an hour a build. 🌐 Refresh
        # replaced the OPTION — one blend of the whole planet as data,
        # minutes, wearing the same jet analysis — and the globe became this
        # panel's main view (see show_globe). The stitch MACHINERY survives
        # un-buttoned: stitch_jobs/STITCH_REGIONS here and _mapwin_globe in
        # the launcher still build the full regional-products map, 🧵 Last
        # still opens old builds, and a future deep-analysis entry point can
        # re-expose it without rewriting anything.

        # --- the build/open trio, then file, then the pane itself ---------
        # 🧵 Last exists because a stitch is half an hour of serial fetching
        # and the window it opens is ordinary enough to close by habit; this
        # reopens the newest one already on disk instead of paying for a
        # rebuild. Outline, not accent: reopening what already exists is the
        # cheap path, and the quiet style says so at a glance.
        self.globe_last_btn = QPushButton("\U0001f9f5 Last")
        self.globe_last_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.globe_last_btn.setToolTip(
            "Bring the newest globe back up — the one you just built, one "
            "kept in your output folder, or an old stitched map. No refetch, "
            "no wait. \U0001f310 Global is the button that builds a fresh "
            "one.")
        self.globe_last_btn.clicked.connect(self._reopen_globe)
        self.globe_last_btn.setObjectName("Outline")

        # 🌐 Refresh is the fast sibling of 🧵 Stitch: ONE blend of the whole
        # planet on the engine's own global tier ladder (GFS + ICON 13 km +
        # ICON-EU + the NAM 3 km nest, and RAP/HRRR over CONUS on the severe
        # families), handed to the browser as data. No regional engine runs
        # and no rasterizing, so it lands in minutes — the price is that the
        # jet classification stays on the stitch for now, because that
        # analysis lives inside the chart pipeline.
        #
        # It was called 🌐 Global until 2026-09-17, from when this panel had
        # regional CHARTS to distinguish a global build from. Browse has
        # been the globe alone since 2026-09-15, so every view is global and
        # the word said nothing; what the button actually does is rebuild
        # the checked parameter from the live models NOW, ahead of the
        # background rota. Evan: "which really should say refresh instead".
        self.globe_world_btn = QPushButton("\U0001f310 Refresh")
        self.globe_world_btn.setObjectName("Outline")
        self.globe_world_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.globe_world_btn.setToolTip(
            "Rebuild the CHECKED parameter from the live models now, rather "
            "than waiting for the background refresh. What lands is the "
            "same globe a click already opens — orbit it, snap the polar "
            "discs with N/S, read the value under the cursor anywhere.\n\n"
            "One global FrostByte blend (GFS 0.25° base, ICON 13 km across "
            "the frame, ICON-EU over Europe, the NAM 3 km nest over CONUS), "
            "a few minutes end to end. The thermodynamic, shear and "
            "kinematic products add the CONUS models on top of it — RAP at "
            "13 km, and HRRR at 3 km where HRRR posts the field itself.\n\n"
            "Every product on these tabs rides the globe but the Middle "
            "East's dust chart, which is made on the Products page.")
        self.globe_world_btn.clicked.connect(self._build_global)

        # The PlateCarree charts became a CREATED thing when the globe became
        # the click destination — this is where they are created from.
        self.chart_btn = QPushButton("\U0001f5fa Chart in Products")
        self.chart_btn.setObjectName("Outline")
        self.chart_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.chart_btn.setToolTip(
            "Make the flat PlateCarree chart of this parameter on the "
            "PRODUCTS page. Global Analysis keeps the globe — this arms the Products "
            "row on exactly what is on screen here (region, sector, "
            "product) and raises the page, with the Charts page on that "
            "region's Analysis side. One press of its Generate and the "
            "chart lands on the Preview tab.\n\n"
            "It does not press Generate for you: spending a render is that "
            "page's decision, not this button's.")
        self.chart_btn.clicked.connect(self._chart_in_products)

        # --- the live layers themselves ------------------------------------
        # Isotherms rides the same window.FB_LAYER road as the four
        # overlays; ON by default because turning it off costs NOTHING (the
        # lines are already in the page), where the overlays are OFF by
        # default because each is a live network fetch on a short rota, and
        # a switch that starts on is a switch that fetches for someone who
        # never asked. The feeds are the ones the rendered products draw
        # from — CIRA SLIDER for the imagery, MRMS + RainViewer for the
        # echoes, the NWS alert + SPC/WPC discussion feeds for the polygons
        # (see fb_globe_overlays). Turning one on is instant if the bundle
        # is warm and about half a minute if it is not — the panel says
        # which.
        self.globe_iso = QCheckBox("Isotherms")
        self.globe_iso.setChecked(True)
        self.globe_iso.setToolTip(
            "Surface Analysis globe: draw the chart's own 5 \u00b0F "
            "isotherms over the temperature fill, each line in the color "
            "its value has on the colorbar. Turn them off for a clean read "
            "of the isobars alone \u2014 instant either way, the lines are "
            "already in the page. Other parameters have none and ignore "
            "this.")
        # Live, like Boxology: the flag drives the viewer's own layer switch
        # (window.FB_LAYER), so no rebuild and no reload.
        self.globe_iso.toggled.connect(lambda _on: self._push_globe_iso())

        self.globe_sat = QCheckBox("🛰 Satellite")
        self.globe_sat.setChecked(False)
        self.globe_sat.setToolTip(
            "Drape live CLOUD over the analysis — the IR window channel in "
            "the suite's own enhancement, transparent where the scene is "
            "warm, so the field and the terrain underneath keep reading. "
            "Cold tops come through solid and colored; the ground does not "
            "come through at all.\n\n"
            "All five geostationary birds, so the ring is complete. "
            "GOES-19, GOES-18 and Himawari come off CIRA SLIDER as "
            "calibrated counts and are read straight as temperature; the "
            "two Meteosats come off EUMETView as a rendering with no counts "
            "in it, and are fitted onto their neighbors' temperatures over "
            "the ground they share — so the whole mosaic is one scale in "
            "one enhancement.\n\n"
            "A single window channel has no clear-sky reference, so low "
            "stratus comes through faint and a polar-night surface can read "
            "as cloud; and every disk fades out toward its limb, where the "
            "view angle makes the temperature unreliable. A new frame every "
            "ten minutes; the header says how old the one on screen is.")
        self.globe_sat.toggled.connect(
            lambda on: self._on_overlay_toggled("sat", on))

        self.globe_radar = QCheckBox("📡 Radar")
        self.globe_radar.setChecked(False)
        self.globe_radar.setToolTip(
            "Drape live base reflectivity over the analysis: the NOAA MRMS "
            "mosaics over the US and its territories, RainViewer's "
            "worldwide composite everywhere else — both painted through the "
            "SAME colortable the rendered radar products use, so a 50 dBZ "
            "core is the same red here as on the PNG.\n\n"
            "Each mosaic rides at its own resolution over its own ground, "
            "so inside CONUS (and Alaska, Hawaii, the Caribbean, Guam) what "
            "you are reading is MRMS — echoes and clear air both. The "
            "worldwide composite covers only what MRMS never claimed.\n\n"
            "Refreshed in the background while it is on.")
        self.globe_radar.toggled.connect(
            lambda on: self._on_overlay_toggled("radar", on))

        self.globe_nws = QCheckBox("⚠ NWS")
        self.globe_nws.setChecked(False)
        self.globe_nws.setToolTip(
            "Overlay what the National Weather Service has out right now: "
            "every active watch, warning and advisory in its own color, "
            "the SPC's watch boxes, the SPC / WPC mesoscale discussions, "
            "and the SPC categorical convective outlook (Day 1–3 on the "
            "rack) — the same polygons and the same palette the WWA, "
            "Mesoscale Discussion and severe-outlook charts draw, shipped "
            "as geometry so they stay crisp at any zoom.\n\n"
            "Hover a polygon and the readout names it — a discussion says "
            "what it is concerning and the SPC's watch odds. Right-click "
            "inside one to read the discussion itself, verbatim. The rack "
            "on the map splits the four families if you want only one of "
            "them.")
        self.globe_nws.toggled.connect(
            lambda on: self._on_overlay_toggled("nws", on))

        self.globe_sfc = QCheckBox("\u3030 Surface analysis")
        self.globe_sfc.setChecked(False)
        self.globe_sfc.setToolTip(
            "Overlay the HAND ANALYSIS — what a forecaster drew, over "
            "what the model computed.\n\n"
            "The fronts are the real thing and not the Day 1 forecast "
            "chart: the WPC / OPC / NHC unified surface analysis out of its "
            "own coded bulletin, every three hours, hemispheric — cold, "
            "warm, stationary and occluded fronts with their pips, troughs "
            "dashed, and the analyzed H / L centers with their pressures, "
            "all in the surface chart's own colors.\n\n"
            "The tropics come from TAFB's Tropical Weather Discussions, "
            "because the wave axes and the convergence belt are coded "
            "nowhere else: every tropical wave axis the Atlantic and East "
            "Pacific desks analyzed, and the ITCZ / monsoon trough in the "
            "WMO dash the charts draw it in. An end TAFB did not state is "
            "drawn faded rather than squared off. The west Pacific monsoon "
            "trough comes from WFO Guam's discussion, drawn through every "
            "position Guam states and along the model's trough between "
            "them; Guam writes once a day, and its hour is on the key "
            "line.\n\n"
            "From 180 to 140W, west of 130E, across the Indian Ocean and "
            "south of the equator no desk publishes the belt at all (nor "
            "across Guam's area on a day it gives no positions) \u2014 so "
            "there it is DETECTED instead, by the same weather_maps code "
            "the sector "
            "charts' --itcz flag uses, reading a global GFS 850 hPa "
            "analysis. Those runs wear a finer dash and say \u201cITCZ "
            "(GFS)\u201d, because where a forecaster drew the line and "
            "where the model's wind field puts it are not the same claim. "
            "Untick the rung under the belt on the rack for the hand "
            "analysis alone.\n\n"
            "Live systems ride too, wearing the same hurricane / storm / "
            "depression symbols the drawn tropical products stamp.\n\n"
            "Hover a line and the readout names it. The rack on the map "
            "splits the five families if you want only one of them.")
        self.globe_sfc.toggled.connect(
            lambda on: self._on_overlay_toggled("sfc", on))

        # Boxology is a LIVE LAYER here, not a set-once option. It sat under
        # the parameter wall with Temps and Roads from 2026-09-06, a thirty-
        # button scroll below the globe it draws on, and Evan read it as
        # gone (2026-09-16: "please put the boxology option back, that is
        # unique to this app"). On the globe it is Isotherms' kind of switch
        # — the bands ship in the thickness payload and FB_BOX paints them
        # without a rebuild — so it sits with Isotherms. It still keys the
        # panel's thickness chart (--boxology) exactly as before.
        # Opens OFF every session (nothing in this panel is persisted —
        # Mesoanalysis is out of _UI_STATE_TABS).
        self.boxology = QCheckBox("Boxology")
        self.boxology.setChecked(False)
        self.boxology.setToolTip(
            "1000-500 mb Thickness only: fill the boxes the isobars and the "
            "thickness lines cut the map into — red where the crossing means "
            "warm advection, blue where it means cold, deeper the tighter the "
            "box. The hand-analysis technique, computed rather than "
            "eyeballed.\n\n"
            "On the globe it is instant either way — the bands are already "
            "in the page, drawn under every line. Other parameters have none "
            "and ignore it.")
        self.boxology.toggled.connect(self._on_render_switch)
        # The globe's thickness page carries the boxology bands in its
        # payload; the toggle drives them live (no rebuild, no reload).
        self.boxology.toggled.connect(lambda _on: self._push_globe_box())
        # Precip: the morning's 24-hour gauge amounts (CoCoRaHS volunteers
        # and the airports' 12Z 7-groups, fb_asos24.combined) on the
        # surface analysis. They ride in the surface payload like the obs,
        # so this is a repaint, never a rebuild. Opens OFF, like Boxology.
        self.globe_pcp = QCheckBox("Precip")
        self.globe_pcp.setChecked(False)
        self.globe_pcp.setToolTip(
            "Surface Analysis only: this morning's 24-hour rain-gauge "
            "amounts, to about 7 AM local — every CoCoRaHS volunteer (dots) "
            "and every airport's 12Z report (squares). Gray is a gauge that "
            "caught nothing; a hollow ring is a report its neighbors doubt. "
            "While it is on it takes the station plots' place.")
        self.globe_pcp.toggled.connect(lambda _on: self._push_globe_pcp())

        return strip

    def _build_topbar(self):
        """The control bar over the globe: live layers, then the actions.

        THE SAME PLACE ON EVERY TAB. These were two cards in the left rail,
        while the Satellite & Radar globe kept its switches and its
        Now / Save / Enlarge on a bar across the top of the map — so the
        same kind of control was in a different corner depending on the tab.
        Evan, 2026-09-18: "that way all the buttons are in the same spot for
        each tab."

        The same shape as that bar, then: switches from the left, the
        buttons after them, and at the far right the standard trio in the
        standard order — refresh it, keep it, enlarge it (ProductBar's
        Now · Save · Enlarge; here ⟳ is "🌐 Refresh").

        The left run WRAPS (fb_railform.flow_run): on a wide window it is
        one line, on a narrow one the buttons drop to a second, and either
        way the bar never sets the window's minimum width — this tab is not
        scroll-wrapped, so a rigid 1500px row here would be the narrowest
        the whole app could get."""
        bar = QWidget()
        bar.setObjectName("Row")        # transparent — see frostbyte_gui QSS
        h = QHBoxLayout(bar)
        h.setContentsMargins(4, 0, 4, 2)
        h.setSpacing(8)
        for sw in (self.globe_iso, self.globe_sat, self.globe_radar,
                   self.globe_nws, self.globe_sfc, self.boxology,
                   self.globe_pcp):
            sw.setCursor(Qt.CursorShape.PointingHandCursor)
            # A button's height, so a switch and the button beside it share
            # a center line. Through the sheet, not setFixedHeight: the app
            # QSS gives every QCheckBox a min-height of its own, and the
            # style re-applies that over a minimum set from code.
            sw.setStyleSheet("QCheckBox { min-height: 30px; }")
        # A captioned "Saved look" combo closed this line until 2026-09-19,
        # when it was removed for good (see the constructor): this view saves
        # minimal, full stop. The trio at the far right is RIGID — it has to
        # hold that corner — so its width is this panel's minimum width, and
        # as three buttons it is the Satellite globe's Now / Save / Enlarge,
        # like for like.
        #
        # TWO LINES, always the same two: the switches, then the buttons.
        # Left to wrap where it liked, the run put "Hide controls" alone on
        # a second line at 1920 and somewhere else at every other width —
        # and a control that moves with the window is the thing this bar
        # exists to stop. (Each line still wraps within itself on a narrow
        # window, so the bar's minimum stays one button wide.)
        run = fb_railform.flow_run(
            [self.globe_iso, self.globe_sat, self.globe_radar,
             self.globe_nws, self.globe_sfc, self.boxology, self.globe_pcp,
             self.chart_btn, self.globe_last_btn,
             self.fit_btn, self.collapse_btn])
        run.layout().set_break_before(self.chart_btn)
        h.addWidget(run, 1)
        trio = QWidget()
        trio.setObjectName("Row")
        t = QHBoxLayout(trio)
        t.setContentsMargins(0, 0, 0, 0)
        t.setSpacing(8)
        t.addWidget(self.globe_world_btn)
        t.addWidget(self.save_btn)
        t.addWidget(self.popout_btn)
        h.addWidget(trio, 0, Qt.AlignmentFlag.AlignTop)
        return bar

    def _build_extras(self):
        """The set-once switches, BELOW the parameter wall — see
        _build_strip's docstring for the redo this belongs to.

        These change what a render or the background produce; none of them
        is part of picking the next chart to look at. Above the wall they
        cost the daily workflow two lines of column; down here they are
        still one glance away, and the wall — the actual navigation — starts
        a screen earlier.

        PREFETCH IS SHOWN ONLY WHERE IT CAN DO ANYTHING. It sweeps the chart
        queue, and with a Products page behind the panel (the app) no
        browsing gesture reaches that queue: a click lands on the globe and
        a chart is made on Products, so _user_clicked never arms and the
        switch sat in the card looking live while doing nothing. A host
        with no Products page still draws charts here, and keeps it.
        """
        strip = QWidget()
        col = QVBoxLayout(strip)
        col.setContentsMargins(0, 0, 0, 0)
        col.setSpacing(6)
        card = QWidget()
        card.setObjectName("RailBlock")
        card.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        v = QVBoxLayout(card)
        v.setContentsMargins(8, 6, 8, 7)
        v.setSpacing(5)
        col.addWidget(card)
        lab = QLabel("Options")
        lab.setStyleSheet("font-weight:bold;")
        v.addWidget(lab)

        self.prefetch = QCheckBox("Prefetch")
        self.prefetch.setChecked(True)
        self.prefetch.setToolTip(
            "Quietly draw the rest of this tab's parameters in the background "
            "so clicking through them is instant. Turn it off on a slow or "
            "metered connection — each chart is a fresh model fetch.")

        self.roads = QCheckBox("Roads")
        self.roads.setChecked(False)
        self.roads.setToolTip(
            "Draw the road network under the chart. OFF by default now: at "
            "synoptic scale it is a bright mesh over the field you opened the "
            "chart to read.")
        self.roads.toggled.connect(self._on_render_switch)
        # ...and the GLOBE, live: the road net is baked into every viewer
        # page, so this half is a repaint rather than the chart re-render
        # the line above pays for. Same two-audience wiring Boxology has.
        self.roads.toggled.connect(lambda _on: self._push_globe_roads())

        # NO "Temps" SWITCH. It gated --temp-stamps on the chart this panel
        # renders, and it was ON by default because toggling it cannot
        # restamp the chart on screen -- the only way to change one is to
        # re-run the pipeline, a minute of RAP/HRRR/RTMA to add numbers the
        # figure it throws away had already drawn.
        #
        # The GLOBE draws no temperature stamps, so once the Saved-look
        # dropdown and its broadcast re-render left this bar (2026-09-19)
        # the switch reached nothing a person in the app could see: every
        # click lands on the globe, and a Products Generate takes the
        # engine's own default. Evan, the same day: "drop the Temps switch
        # from the rail." The BEHAVIOR it chose is kept, pinned at what it
        # opened on -- build_command still asks for the stamps on the four
        # products that draw them -- so a chart this panel does render (a
        # standalone or popped-out one) looks exactly as it did.

        # Auto is ON by default per the design: the globes are CONSTANTLY
        # built and drawn, not drawn on demand — a background subprocess
        # rebuilds the stalest product about once a build, forever, and the
        # pane redraws in place when the one you are looking at lands fresh.
        # Its own interpreter and engine, so chart renders never wait on it.
        self.globe_auto = QCheckBox("🔁 Auto")
        self.globe_auto.setChecked(True)
        self.globe_auto.setToolTip(
            "Keep every globe product fresh: rebuild anything older than "
            "~45 minutes in the background, one at a time, in a separate "
            "process — the chart engine is never touched. The view you are "
            "on redraws itself when its fresh build lands. Turn it off on "
            "a slow or metered connection.")

        og = QGridLayout()
        og.setContentsMargins(0, 0, 0, 0)
        og.setHorizontalSpacing(6)
        og.setVerticalSpacing(4)
        v.addLayout(og)
        og.addWidget(self.roads, 0, 0)
        og.addWidget(self.globe_auto, 0, 1)
        og.addWidget(self.prefetch, 1, 0)
        self.prefetch.setHidden(
            callable(getattr(self._owner, "_mapwin_in_products", None)))
        return strip

    def _build_categories(self):
        """The tabs. Each is a wall of parameter buttons -- no dropdown, no
        Generate, every parameter one click away."""
        self.tabs = QTabWidget()
        self.tabs.setObjectName("ParamTabs")    # the rail's list look (QSS)
        self.tabs.setSizePolicy(QSizePolicy.Policy.Expanding,
                                QSizePolicy.Policy.Maximum)
        self.buttons = OrderedDict()      # category -> [_ParamButton]

        for name, params in CATEGORIES:
            page = QWidget()
            grid = QGridLayout(page)
            grid.setContentsMargins(4, 4, 4, 4)
            grid.setSpacing(1)
            items = list(params)
            self.buttons[name] = []
            # A small heading wherever the level changes (925 / 850 / 700
            # mb ...), so a flat list of thirty-odd rows can be scanned by
            # level instead of read top to bottom. Only on a tab that is
            # actually laid out by level: Upper Air, today.
            levels = {_param_level(lab) for lab, _s, _e in items}
            by_level = None not in levels and len(levels) > 1
            row, last = 0, None
            for label, sub, eng in items:
                lvl = _param_level(label) if by_level else None
                if lvl is not None and lvl != last:
                    head = QLabel(lvl)
                    head.setObjectName("ParamLevel")
                    grid.addWidget(head, row, 0, 1, PARAM_COLUMNS)
                    row += 1
                    last = lvl
                b = _ParamButton(label, sub, eng)
                b.clicked.connect(lambda _c=False, w=b: self._on_param(w))
                grid.addWidget(b, row, 0)
                row += 1
                self.buttons[name].append(b)
            for c in range(PARAM_COLUMNS):
                grid.setColumnStretch(c, 1)
            self.tabs.addTab(page, name)
        # Mideast's extra parameter lives on Surface and is shown only there.
        self._mideast_btn = _ParamButton(*MIDEAST_EXTRA)
        self._mideast_btn.clicked.connect(
            lambda _c=False: self._on_param(self._mideast_btn))
        sfc = self.tabs.widget(0).layout()
        sfc.addWidget(self._mideast_btn, sfc.rowCount(), 0)
        self.buttons["Surface"].append(self._mideast_btn)
        # THE CATEGORY PICKER. Five tab labels do not fit a 300 px rail: the
        # tab bar scrolled, "Thermodynamics" came up clipped behind a pair of
        # arrows, and two of the five tabs were off screen. Two rows of
        # buttons show every category at once; the tab bar hides, and the
        # QTabWidget stays the one source of truth for which page is up.
        self.tabs.tabBar().hide()
        self._cat_picker = picker = QWidget()
        picker.setObjectName("CatPicker")
        pg = QGridLayout(picker)
        pg.setContentsMargins(0, 0, 0, 2)
        pg.setSpacing(4)
        self._cat_btns = []
        for i, name in enumerate(self.buttons):
            b = QPushButton(CATEGORY_SHORT.get(name, name))
            b.setObjectName("CatBtn")
            b.setCheckable(True)
            b.setToolTip(name)
            b.setCursor(Qt.CursorShape.PointingHandCursor)
            b.setSizePolicy(QSizePolicy.Policy.Ignored,
                            QSizePolicy.Policy.Fixed)
            b.clicked.connect(lambda _c=False, k=i:
                              self.tabs.setCurrentIndex(k))
            # 3 on the first row, 2 on the second, each row filling the width
            r, c = (0, i * 2) if i < 3 else (1, (i - 3) * 3)
            pg.addWidget(b, r, c, 1, 2 if i < 3 else 3)
            self._cat_btns.append(b)
        for c in range(6):
            pg.setColumnStretch(c, 1)

        def _sync_cat(k):
            for j, b in enumerate(self._cat_btns):
                b.setChecked(j == k)
        self.tabs.currentChanged.connect(_sync_cat)
        _sync_cat(self.tabs.currentIndex())

        box = QWidget()
        bl = QVBoxLayout(box)
        bl.setContentsMargins(0, 0, 0, 0)
        bl.setSpacing(4)
        bl.addWidget(picker)
        bl.addWidget(self.tabs)
        return box

    def _build_progress(self):
        """The render progress bar: full width, directly over the chart.

        The engines already print "PROGRESS <frac> <what it is doing>" as they
        work and the launcher's job cards have always read them; this shows the
        same stream as motion, because a click used to look like a frozen pane
        for ninety seconds with an occasional line change.

        It was 220x6 px tucked in the status strip beside four other labels --
        the size of a decoration, in the corner where you are not looking. It
        spans the pane now and sits against the top of the chart, which is
        where your eyes already are while you wait for one.

        Starts INDETERMINATE. The first PROGRESS line can be twenty seconds in
        -- a model fetch happens before there is anything to report -- and a
        determinate bar parked at 0 for twenty seconds is exactly the hung look
        this exists to remove. It sweeps until the engine has something to say,
        then switches to real progress (see _bar_busy / _on_log)."""
        self.bar = QProgressBar()
        self.bar.setRange(0, 1000)
        self.bar.setTextVisible(False)
        self.bar.setFixedHeight(10)
        self.bar.setVisible(False)
        return self.bar

    def _build_log(self):
        """The engine's own narration, in the panel instead of in a terminal.

        The engines print two streams down one pipe: machine "PROGRESS <frac>
        <what>" lines, which _on_log has always turned into the bar and the
        detail label, and plain narration -- which model tier answered, what
        blended with what, which fetch failed over to which mirror. That second
        stream used to be dropped on the floor here, on the reasoning that it
        was "the engine narrating itself to a log nobody has open". That was
        true of the LAUNCHER's jobs, which get a terminal in the Jobs dock. It
        was never true of this panel, which has no job card -- so the only
        place that narration existed was the terminal FrostByte was started
        from, and reading it meant floating that window over the chart.

        COLLAPSED BY DEFAULT, with the newest line inline on the toggle row.
        That is the whole point of the split: the tab exists to show a chart,
        and a log pane that is open by default is seven rows of the thing you
        did not come here to read. The tail line costs nothing, answers "is it
        still alive" -- which is what the terminal was actually being consulted
        for -- and the full pane is one click away when a fetch goes wrong.
        """
        box = QFrame()
        lay = QVBoxLayout(box)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(2)

        head = QHBoxLayout()
        head.setContentsMargins(4, 0, 4, 0)
        head.setSpacing(8)
        self.log_btn = QPushButton("▸ Engine log")
        self.log_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.log_btn.setFlat(True)
        self.log_btn.setToolTip(
            "What the render engine is saying as it works — model tiers, "
            "blends, fetch failovers. The same stream that goes to the "
            "terminal FrostByte was launched from, so you do not need that "
            "window open on top of the chart.")
        self.log_btn.clicked.connect(self._toggle_log)
        head.addWidget(self.log_btn)
        # The newest line, shown while the pane is shut. Elided rather than
        # wrapped: this row must not change height, or every log line would
        # reflow the chart underneath it. EMPTIED rather than hidden when the
        # pane opens -- it is the only stretching item in this row, so hiding
        # it hands its space back and the button slides to the middle, which
        # reads as the header moving every time you click it.
        self.log_tail = QLabel("")
        self.log_tail.setObjectName("Muted")
        self.log_tail.setTextInteractionFlags(
            Qt.TextInteractionFlag.TextSelectableByMouse)
        head.addWidget(self.log_tail, 1)
        lay.addLayout(head)

        self.log = QPlainTextEdit()
        self.log.setReadOnly(True)
        self.log.setMaximumBlockCount(LOG_MAX_LINES)
        self.log.setLineWrapMode(QPlainTextEdit.LineWrapMode.NoWrap)
        self.log.setVisible(False)
        fm = self.log.fontMetrics()
        self.log.setFixedHeight(fm.lineSpacing() * LOG_ROWS + 8)
        lay.addWidget(self.log)
        return box

    def _toggle_log(self):
        """Open/shut the pane. The tail line is the pane's stand-in, so exactly
        one of the two is ever showing.

        isHidden(), not isVisible(), for the same reason _queue_prefetch says
        so: isVisible() is False for anything whose ANCESTOR is not showing --
        another tab on top, the window minimized, the panel mid-reparent
        through pop_out. Asking it here made `not isVisible()` always True, so
        the button could only ever open the pane and never shut it again."""
        show = self.log.isHidden()
        self.log.setVisible(show)
        self.log_btn.setText(("▾" if show else "▸") + " Engine log")
        self._sync_log_tail()
        if show:
            self._log_scroll_to_end()

    def _log_scroll_to_end(self):
        sb = self.log.verticalScrollBar()
        sb.setValue(sb.maximum())

    def _sync_log_tail(self):
        """The tail carries the newest line only while the pane is shut --
        open, the same line is already the last row of the pane itself."""
        if not self.log.isHidden():
            self.log_tail.setText("")
            return
        self.log_tail.setText(
            self.log_tail.fontMetrics().elidedText(
                self._log_last, Qt.TextElideMode.ElideRight,
                max(120, self.log_tail.width())))

    def _log_write(self, line):
        """One narration line into the pane and onto the tail.

        Follows the bottom unconditionally rather than only when already
        parked there. A pane you opened mid-fetch to see what is happening
        should show what is happening; the block cap means there is no long
        history to lose your place in anyway."""
        self._log_last = line
        self.log.appendPlainText(line)
        self._log_scroll_to_end()
        self._sync_log_tail()

    def _build_status(self):
        bar = QFrame()
        lay = QHBoxLayout(bar)
        lay.setContentsMargins(4, 0, 4, 0)
        self.status = QLabel("")
        self.status.setObjectName("Muted")
        lay.addWidget(self.status)
        lay.addStretch(1)
        self.detail = QLabel("")
        self.detail.setObjectName("Muted")
        lay.addWidget(self.detail)
        lay.addSpacing(10)
        self.readout = QLabel("")
        self.readout.setObjectName("Muted")
        self.readout.setToolTip(
            "Position under the cursor, and the field value where the chart "
            "can report one. Filled contours cannot \u2014 matplotlib has no way "
            "to invert a contour set back to a number \u2014 so most products "
            "show position alone.")
        lay.addWidget(self.readout)
        lay.addSpacing(12)
        self.queue_lab = QLabel("")
        self.queue_lab.setObjectName("Muted")
        lay.addWidget(self.queue_lab)
        return bar

    def _build_map(self):
        self.stack = QStackedWidget()
        self.stack.setSizePolicy(QSizePolicy.Policy.Expanding,
                                 QSizePolicy.Policy.Expanding)
        # Not "Drawing …": this label is what shows when nothing has been
        # drawn YET, and on a first launch it sat here unchanged for minutes
        # while the first blend ran -- a progress message for work that was
        # not visibly happening, naming CONUS on a tab set to Global. It
        # says what the pane is instead, and the status bar and Engine log
        # above it say what is running.
        hint = QLabel("Pick a parameter, or wait for the opening chart.")
        hint.setAlignment(Qt.AlignmentFlag.AlignCenter)
        hint.setObjectName("Muted")
        self.stack.addWidget(hint)
        return self.stack

    # -- the where/when strip --------------------------------------------
    def _region(self):
        return self.region.currentText()

    def _is_us(self):
        return self._region() == "United States"

    def _sector_engine(self):
        """'rap' or 'gfs' on the US tab; 'gfs' everywhere else, since every
        OCONUS adapter is GFS. This is what decides whether the RAP-only
        parameters are clickable."""
        if not self._is_us():
            return "gfs"
        i = self.sector.currentIndex()
        return US_SECTORS[i][1] if 0 <= i < len(US_SECTORS) else "rap"

    def _sync_region(self):
        """Repopulate the sector list and re-gate the buttons for the region."""
        _key, _flag, domains = REGIONS[self._region()]
        self.sector.blockSignals(True)
        self.sector.clear()
        if self._is_us():
            self.sector.addItems([s[0] for s in US_SECTORS])
            self.sector.setEnabled(True)
        elif domains and not isinstance(domains, str):
            self.sector.addItems(domains)
            self.sector.setEnabled(True)
        else:
            self.sector.addItem("(whole region)")
            self.sector.setEnabled(False)
        self.sector.blockSignals(False)
        self._sync_buttons()

    def _sync_buttons(self):
        """Grey out what this engine cannot draw, and show Mideast's extra."""
        gfs = (self._sector_engine() == "gfs")
        try:
            import fb_meso_global
            _globe_ok = fb_meso_global.supports
        except Exception:                                     # noqa: BLE001
            _globe_ok = lambda s: False                       # noqa: E731
        for btns in self.buttons.values():
            for b in btns:
                if b is self._mideast_btn:
                    continue
                chart_ok = not (gfs and b.engine == "rap")
                # A RAP-only CHART no longer disables the button when the
                # GLOBE can build the product — the click lands on the
                # globe now, and the tooltip says which half is gated.
                ok = chart_ok or _globe_ok(getattr(b, "subcommand", None))
                b.setEnabled(ok)
                b.setToolTip(
                    "" if chart_ok else
                    ("RAP only as a chart on this sector — the GLOBE "
                     "still builds this product, and clicking shows it."
                     if ok else
                     "RAP only — this is computed from RAP's native "
                     "levels, and this sector is drawn from GFS."))
        me = (self._region() == "Middle East")
        self._mideast_btn.setVisible(me)
        # A disabled button can still be the CHECKED one after a sector change.
        # Leaving it checked would show a highlighted parameter that no longer
        # matches the chart on screen, so fall back to the default.
        cur = self._checked()
        if cur is not None and not cur.isEnabled():
            self._select_default()

        # Prefetch is a background sweep of the WHOLE category. On a regional
        # sector that is the feature -- twenty small fetches while you read
        # the chart in front of you. On the global frame each of those is a
        # world render measured in MINUTES, so the same sweep is hours of
        # fetching for charts nobody asked for, on a queue a user click then
        # has to jump. It is forced off there, and says why rather than just
        # going grey.
        world = (self._region() == GLOBAL_REGION)
        if world and self.prefetch.isChecked():
            self.prefetch.blockSignals(True)
            self.prefetch.setChecked(False)
            self.prefetch.blockSignals(False)
            self._drop_prefetch()
        self.prefetch.setEnabled(not world)
        self.prefetch.setToolTip(
            "Off on the global frame: one world chart is a minutes-long "
            "render, so sweeping a whole category in the background would "
            "cost hours for charts you have not asked for. Pick a region and "
            "it comes back."
            if world else
            "Quietly draw the rest of this tab's parameters in the background "
            "so clicking through them is instant. Turn it off on a slow or "
            "metered connection — each chart is a fresh model fetch.")

    def _apply_region_pick(self, key):
        """Route a fb_pickmap_data world-picker key to the Region combo.

        Split out from the landing map's picked handler so it can be driven
        without touching a widget — from a test, or from a future
        single-Earth picker that has no separate combo to aim and would call
        this directly."""
        label = _WORLD_KEY_TO_REGION.get(key)
        if label:
            self.region.setCurrentText(label)

    def _on_region(self):
        was = self._checked()
        QTimer.singleShot(0, self._status_changed)
        self._sync_region()
        self._drop_prefetch()
        self._show_where(was)

    def _on_sector(self):
        was = self._checked()
        QTimer.singleShot(0, self._status_changed)
        self._sync_buttons()
        self._drop_prefetch()
        self._show_where(was)

    def _show_where(self, was):
        """Region or Sector moved. With the globe on screen that is a CAMERA
        move: window.FB_AIM turns the page to the picked box, and the page
        -- the same planet whichever box was picked -- is not sent again.
        Asking for the product instead re-sent the whole payload through
        FB_LOAD (twice for a region change then a sector change), never
        moved the camera, and repeated "the newest build, off disk" on the
        status line. Only a product that changed under the move (a
        highlighted button the new sector greys out, see _sync_buttons)
        asks for its page. With no globe up it is the chart question it
        always was (_show_checked)."""
        if not self._showing_globe():
            self._show_checked()
            return
        btn = self._checked()
        if btn is not None and btn is not was:
            self._globe_click(btn)
        region = self._region()
        where = region + (f" · {self.sector.currentText()}"
                          if self.sector.isEnabled() else "")
        box = where_box(region, self.sector.currentText())
        if box is None:
            if region == GLOBAL_REGION:
                self.status.setText(
                    "\U0001f310 Global — the whole planet is on the globe; "
                    "spin it wherever you want to look.")
            return
        self._run_js("window.FB_AIM && window.FB_AIM(%.3f, %.3f, %.3f, %.3f);"
                     % tuple(box))
        self.status.setText(f"\U0001f310 Turned the globe to {where}.")

    def _on_render_switch(self):
        """Roads, Boxology or Temps changed -- same parameter, different
        chart (each is in the cache key; see key_for).

        A CHART question only. With the globe on screen, Boxology and Roads
        already repainted the page through their own FB_BOX / FB_LAYER
        connections, and Temps draws nothing on a globe. Asking for the
        checked product again on top of that re-sent the whole payload
        (~0.4 s of renderer time on a thickness page), overwrote the status
        line, could start a watch build, and -- parked on the rail --
        stopped a playing loop and started a frame build. The prefetch is
        still re-keyed either way: its queue is charts."""
        self._drop_prefetch()
        if not self._showing_globe():
            self._show_checked()
        self._queue_prefetch()

    def _on_category(self):
        self._drop_prefetch()
        self._queue_prefetch()

    def _on_prefetch_toggled(self, on):
        if on:
            self._queue_prefetch()
        else:
            self._drop_prefetch()

    # -- parameter selection ---------------------------------------------
    def _category(self):
        i = self.tabs.currentIndex()
        return list(self.buttons)[i] if 0 <= i < len(self.buttons) else None

    def _checked(self):
        for btns in self.buttons.values():
            for b in btns:
                if b.isChecked():
                    return b
        return None

    def _select_default(self):
        for name, btns in self.buttons.items():
            for b in btns:
                if b.text() == DEFAULT_PARAM and b.isEnabled():
                    self._check_only(b)
                    self.tabs.setCurrentIndex(list(self.buttons).index(name))
                    return

    def _check_only(self, btn):
        for btns in self.buttons.values():
            for b in btns:
                b.setChecked(b is btn)
        self._status_changed()

    def status_line(self):
        """Where and what, in one short line for the app's status bar:
        "Global · 300 mb Wind Speed · live analysis". The bar used to carry a
        paragraph of instructions here, clipped mid-sentence at the edge."""
        parts = [self._region()]
        sec = self.sector.currentText() if self.sector.isEnabled() else ""
        if sec and not sec.startswith("("):
            parts.append(sec)
        btn = self._checked()
        if btn is not None:
            parts.append(btn.text())
        lab = getattr(self, "_globe_time_lab", None)
        when = lab.text().lstrip("⦿ ").strip() if lab is not None else ""
        if when:
            parts.append(when)
        return "  ·  ".join(p for p in parts if p)

    def _status_changed(self):
        fn = getattr(self._owner, "_refresh_product_helper", None)
        if callable(fn):
            try:
                fn()
            except Exception:                                  # noqa: BLE001
                pass                    # the status bar is best-effort

    def _on_param(self, btn):
        if not btn.isEnabled():
            btn.setChecked(False)
            return
        # Qt has already flipped this button's check by the time `clicked`
        # lands, so the product on screen is the OTHER checked button -- or
        # this one, when the click was on the product already highlighted.
        prev = next((b for btns in self.buttons.values() for b in btns
                     if b is not btn and b.isChecked()), None)
        if prev is None and not btn.isChecked():
            prev = btn
        self._browsed = True
        # EVERY click lands on the GLOBE. The Browse pane IS the earth; the
        # flat PlateCarree chart of the same product is a thing you MAKE, on
        # the Products page, and 🗺 Chart in Products is the door.
        #
        # THE HIGHLIGHT FOLLOWS THE PICTURE. A product with no globe form
        # says so and the highlight stays on the globe that is still up.
        # Moving it anyway is how a capture of the 300 mb jet was filed as
        # "Sfc-6 km Shear" back when a Broadcast save rendered a shear chart
        # nobody had seen: Save, Capture, the rail and 🌐 Refresh all read
        # the checked button as "what is on screen".
        if not self._has_globe_form(btn):
            self._check_only(prev)
            self._no_globe_form(btn)
            return
        self._check_only(btn)
        if not self._globe_click(btn):
            # The time rail refused this product at the parked hour, and
            # said why; the old product is still the one on screen.
            self._check_only(prev)

    @staticmethod
    def _has_globe_form(btn):
        """Can fb_meso_global build this button's product as a globe?"""
        sub = getattr(btn, "subcommand", None)
        try:
            import fb_meso_global
            return bool(sub) and bool(fb_meso_global.supports(sub))
        except Exception:                                     # noqa: BLE001
            return False

    def _no_globe_form(self, btn):
        """Say, on the status line, that this product has no globe -- and
        where it is made instead. It does NOT draw a chart over the earth:
        that is the behavior this panel gave up (see _globe_click), and a
        product the globe cannot wear is precisely the one the Products page
        exists for. The shear ladder is the whole of it today.

        The highlight stays on the globe on screen (see _on_param), so the
        offer is kept separately: 🗺 Chart in Products arms THIS product for
        as long as the sentence making the offer is still on the status
        line. Anything that says something newer has moved on, and the
        button goes back to meaning the highlighted product."""
        text = (f"⚠ {btn.text()} has no globe form yet — it is a chart. "
                f"🗺 Chart in Products arms it on the Products page, one "
                f"press of Generate away.")
        self.status.setText(text)
        self._chart_offer = (btn, text)

    def _chart_offered(self):
        """The product 🗺 Chart in Products should arm: the one a no-globe
        click just offered, while that offer is still what the status line
        says, else the highlighted one."""
        offer = getattr(self, "_chart_offer", None)
        if offer is not None:
            btn, text = offer
            if btn.isEnabled() and self.status.text() == text:
                return btn
            self._chart_offer = None
        return self._checked()

    def _show_checked(self):
        """Put the highlighted parameter back on screen under the new
        where -- a region or sector change, or a render switch.

        ON THE GLOBE, like a click: this is the same question a click asks,
        with the answer moved rather than the product. Gated on having browsed
        at all, for the same reason prefetch is: a parameter is highlighted
        from construction, so without the gate merely restoring a saved sector
        at startup would start a build nobody asked for."""
        b = self._checked()
        if b is None:
            return
        # _globe_hold is in the gate because the panel LANDS on a globe at
        # boot without anyone clicking (see land_on_globe). With a globe
        # already on screen, the region and the sector are controls for the
        # thing you are looking at, and a control that does nothing until you
        # have clicked a parameter you can already see highlighted is just
        # broken. Nothing moves these combos on its own — the saved-picker
        # state file covers the Products page, not this panel — so the gate
        # still shuts out the startup restore it was written for.
        if self._browsed or self._user_clicked or self._globe_hold:
            if self._globe_click(b):
                return
        if self._user_clicked:
            self._show(b)

    # -- the render queue -------------------------------------------------
    # One worker at a time, always. The adapters mutate weather_maps' module
    # globals to re-point the shared engine, so two renders in flight would
    # stomp each other's EXTENT and fetchers and produce two wrong charts --
    # silently. See weather_maps.reset_engine.
    def key_for(self, subcommand):
        """Everything that defines a chart, as a hashable. The cache is only
        honest if this carries every input: the same parameter at a different
        sector, or with a different render switch, is a DIFFERENT chart, and a
        key that forgot one of those would serve a stale image under the right
        label. (It carried a forecast hour and a model too, until the Forecast
        tab went, 2026-09-16; every chart this panel draws is an analysis.)"""
        return (self._region(), self.sector.currentText(), subcommand,
                bool(self.roads.isChecked()),
                # Scoped to the ONE parameter the flag changes. Keying it
                # globally would be honest but wasteful: toggling Boxology
                # would miss the cache for all thirty parameters and refetch
                # every one of them from the model. New members go on the END
                # -- _pump and _label_for_key read this tuple positionally.
                bool(self.boxology.isChecked()) and subcommand == "thickness")

    def _engine_for(self, subcommand):
        """The CATEGORIES engine column for `subcommand`: 'rap' or 'any'."""
        for btns in self.buttons.values():
            for b in btns:
                if b.subcommand == subcommand:
                    return b.engine
        return "any"

    def build_command(self, subcommand):
        """(argv, why-not) for the analysis chart of `subcommand` on the
        region and sector on screen. Mirrors the launcher's dispatch
        exactly.

        A RAP-only product on a GFS frame is refused HERE, in words. Its
        button stays enabled because the GLOBE builds it (_sync_buttons),
        but no GFS adapter has the subcommand: us_weather_maps.py and every
        OCONUS script reject 'thetae850' at argparse. The render queue gets
        the refusal, in words, on the status line, instead of a job that
        dies on its first line."""
        if (self._engine_for(subcommand) == "rap"
                and self._sector_engine() == "gfs"):
            label = next((b.text() for btns in self.buttons.values()
                          for b in btns if b.subcommand == subcommand),
                         subcommand)
            where = self._region() + (f" · {self.sector.currentText()}"
                                      if self.sector.isEnabled() else "")
            return None, (f"{label} is computed from RAP's native levels, "
                          f"so its chart is drawn only over the CONUS "
                          f"sectors (United States, CONUS or an SPC "
                          f"sector) — {where} is drawn from GFS.")
        analysis_key, flag, domains = REGIONS[self._region()]
        args = []
        if self._is_us():
            _label, eng, key = US_SECTORS[self.sector.currentIndex()]
            if eng == "gfs":
                # us_weather_maps.py is the GFS adapter, exactly like every
                # OCONUS one -- RAP has no grid over these boxes.
                script_key = "us_maps"
                args += ["--sector", key]
            else:
                script_key = analysis_key
                if key:
                    args += ["--sector", key]
        else:
            script_key = analysis_key
            if isinstance(domains, str):
                # A region with ONE fixed sector (Global). The value comes
                # from the table, not from the combo -- the combo is showing
                # "(whole region)" precisely because there is nothing here
                # for the user to have chosen.
                args += [flag, domains]
            elif domains:
                args += [flag, self.sector.currentText()]
        # Roads are OFF everywhere by default now (weather_maps.SHOW_ROADS),
        # so the switch ASKS for them rather than suppressing them. Sending
        # --no-roads for the off state would still be correct, but it would
        # hide a regression: if the default ever flips back, this argv is what
        # would keep the panel honest.
        if self.roads.isChecked():
            args.append("--roads")
        # Thickness is the only product that draws it, and every script this
        # panel drives accepts the flag, so gating here rather than passing it
        # blind keeps a stray --boxology out of the other twenty-nine argvs.
        if subcommand == "thickness" and self.boxology.isChecked():
            args.append("--boxology")
        # Same contract as --boxology: gated to the products that read it, so
        # the other twenty-six argvs never carry a flag they ignore. Not a
        # choice any more -- the switch that used to gate it came off the
        # rail (see _build_extras); this is the ON it always opened on, and
        # it is no longer in the cache key because nothing can change it.
        if subcommand in TEMP_STAMP_PARAMS:
            args.append("--temp-stamps")
        script = self.script_for(script_key)
        if not script:
            return None, f"Script not found for '{script_key}'."
        return [script, subcommand] + args, None

    def _show(self, btn):
        """Show a parameter: instantly from cache, or queue it at the front."""
        key = self.key_for(btn.subcommand)
        self._want = key
        page = self._cache.get(key)
        if page is not None:
            self._cache.move_to_end(key)          # freshly used
            self._paint(page)
            self._bar_stop()
            self.status.setText(f"{btn.text()} — {self._where()} (cached)")
            return
        # A user click always jumps whatever prefetch is queued: it is the one
        # chart they are actually waiting on.
        if key in self._queue:
            self._queue.remove(key)
        self._queue.appendleft(key)
        self.status.setText(f"Drawing {btn.text()} — {self._where()} …")
        self._pump()
        # _pump starts it only if the worker was free. If it was not, this
        # click is now QUEUED behind a render it cannot cancel, and saying
        # "Drawing" over a hidden bar is the pane claiming to work on something
        # it has not started.
        if self._active != key:
            self._bar_waiting(btn.text())

    def _where(self):
        bits = [self._region()]
        if self.sector.isEnabled():
            bits.append(self.sector.currentText())
        bits.append("analysis")
        return " · ".join(bits)

    def _queue_prefetch(self):
        """Queue the work that makes the next thing you do instant: the rest
        of the category, because the category on screen is the one you are
        about to click in.

        Only after the user has clicked something -- opening the window should
        not start pulling twenty model fields on its own."""
        if not (self.prefetch.isChecked() and self._user_clicked):
            return
        cur = self._checked()
        if cur is None:
            return

        def _add(key):
            if key in self._cache or key in self._queue or key == self._active:
                return
            self._queue.append(key)

        cat = self._category()
        for b in self.buttons.get(cat, []):
            # isHidden(), not isVisible(): a widget on a tab page reports
            # isVisible() False whenever ANOTHER tab is on top, and the whole
            # window reports False while it is minimized. Either would quietly
            # switch prefetch off exactly when it is doing its job.
            if not b.isEnabled() or b.isHidden():
                continue
            if b.engine == "rap" and self._sector_engine() == "gfs":
                continue        # enabled for the globe; no chart here
            _add(self.key_for(b.subcommand))
        self._pump()

    def _drop_prefetch(self):
        """Forget everything queued. Called whenever the region, sector, a
        render switch or the category changes -- those jobs are for a chart
        nobody is looking at any more. The one already RUNNING is left alone: it cannot be cancelled
        mid-flight, and its result is still worth caching."""
        self._queue.clear()
        self._failures.clear()
        self._update_queue_label()

    def _update_queue_label(self):
        n = len(self._queue) + (1 if self._active else 0)
        bits = [f"⟳ {n} queued"] if n else []
        if self._failures:
            bits.append(f"⚠ {len(self._failures)} failed")
        self.queue_lab.setText("  ·  ".join(bits))
        self.queue_lab.setToolTip(
            ("Charts the background prefetch could not draw:\n" +
             "\n".join(f"{self._label_for_key(k)} — {why}"
                       for k, why in list(self._failures)[-12:]))
            if self._failures else "")

    # -- the globe: this analysis as data ---------------------------------
    def _globe_level_pa(self):
        """Pressure level of the checked parameter, in Pa, or None.

        Read off the SUBCOMMAND rather than kept in a second table: every
        upper-air parameter in CATEGORIES already ends in its level
        ("wind300", "temp850", "rh925"), so the name IS the mapping and a new
        parameter cannot be added without it."""
        btn = self._checked()
        if btn is None:
            return None
        m = re.search(r"(\d{3,4})$", btn.subcommand or "")
        if not m:
            return None
        mb = int(m.group(1))
        return mb * 100 if 100 <= mb <= 1000 else None

    def _globe_click(self, btn):
        """Route one parameter click onto the globe. Returns False when the
        product has no globe form, or when the parked time rail refused it
        (and said why). The newest built page
        for the product shows instantly; with nothing on disk the build
        starts, under all the usual engine guards.

        EVERY click. A click used to be able to draw a flat PlateCarree chart
        over the earth -- Evan, 2026-09-15: "keep the globe in the GUI view
        here... the image will be produced in the products tab instead of the
        browse tab". So the chart is made on the Products page (see
        _chart_in_products)."""
        sub = getattr(btn, "subcommand", None)
        try:
            import fb_meso_global
            if not (sub and fb_meso_global.supports(sub)):
                return False
        except Exception:                                     # noqa: BLE001
            return False
        if self._globe_when is not None:
            # Parked on the rail. A parameter click browses THAT hour:
            # switching products must not silently snap the clock back to
            # now. ⦿ Now is the way home. False when the rail refused it (in
            # words), so the caller keeps the highlight on the old product.
            return self._globe_go(self._globe_when, btn=btn)
        newest = getattr(self._owner, "_mapwin_globe_product_path",
                         lambda s: None)(sub)
        if newest and self.show_globe(newest):
            # A stale page never just sits there: the watch lane freshens
            # the product ON SCREEN in its own subprocess, out of the
            # rota's turn, and the pane redraws in place when it lands.
            # False back means fresh already, building already, cooling
            # down, or 🔁 Auto is off — the status says which world.
            kicked = getattr(self._owner, "_globe_watch_build",
                             lambda s: False)(sub)
            self.status.setText(
                f"\U0001f310 {btn.text()} — the newest build, off disk"
                + (", and a fresh one is building now — this pane redraws "
                   "itself when it lands." if kicked
                   else ". \U0001f310 Global refreshes it."))
            return True
        self._build_global()
        return True

    # -- the time rail: the same product at another hour -------------------
    # Absolute hours on the synoptic grid, never offsets: "−6 h" names a
    # different sky every six hours, and a browse position must not. The
    # frames themselves are built by fb_meso_global in a launcher
    # subprocess (the live engine is never borrowed for time travel) and
    # file as global_<product>_v<YYYYMMDDHH>.html beside the live pages.
    def _globe_base_hour(self):
        """The rail's origin: the top of the current hour (the grid is
        hourly; the floor arithmetic keeps working should the step ever
        coarsen again)."""
        now = datetime.now(timezone.utc).replace(minute=0, second=0,
                                                 microsecond=0)
        return now.replace(hour=(now.hour // GLOBE_TIME_STEP_H)
                           * GLOBE_TIME_STEP_H)

    def _globe_past_limit_h(self):
        """How far back the archive reaches — fb_meso_global's own window
        when it imports, the module constant when it cannot."""
        try:
            import fb_meso_global as g
            return int(g.PAST_LIMIT_H)
        except Exception:                                     # noqa: BLE001
            return GLOBE_TIME_PAST_H

    def _globe_step(self, hours):
        """Move the rail by `hours` from where it is parked (or from the
        top of this hour when it is live), refusing hours the feeds
        cannot honestly serve rather than building a frame that would
        wear the wrong sky.

        A product that cannot wear the landing hour steps THROUGH it, in
        the direction of travel, to the next hour it can — so a parcel
        product's ► lands on the next 3-hourly rung instead of refusing
        three clicks in a row (hour_served is the judge; a directionless
        ask, a product click on a parked off-grid hour, still refuses in
        words — see _globe_go).

        NOW IS THE WALL. A step that would land past the clock goes home
        to the live analysis instead — the rail browses what has already
        happened, and the forecast is the Products view's (see the module
        docstring). From live, a forward step has nowhere to go and says
        so."""
        if hours > 0 and self._globe_when is None:
            self.status.setText(
                "⦿ Already on the live analysis — the rail steps back through "
                "the archive. The forecast is on the Products view's Charts "
                "page.")
            return
        base = self._globe_when or self._globe_base_hour()
        target = base + timedelta(hours=int(hours))
        btn = self._checked()
        sub = getattr(btn, "subcommand", None) if btn is not None else None
        try:
            import fb_meso_global
            hop = timedelta(hours=1 if hours > 0 else -1)
            for _ in range(int(getattr(fb_meso_global, "GFS_STEP_H", 3))):
                if not (sub and fb_meso_global.hour_served(sub, target)):
                    break
                target += hop
        except Exception:                                     # noqa: BLE001
            pass
        now = datetime.now(timezone.utc)
        if target > now:
            self._globe_now()
            return
        past_h = self._globe_past_limit_h()
        if target < now - timedelta(hours=past_h):
            self.status.setText(
                f"⚠ {target:%d %b %HZ} is behind the archive window — "
                f"UCAR's Best series keeps about {past_h} hours.")
            return
        self._globe_go(target)

    def _globe_now(self):
        """⦿ Now: back to the live analysis, the path the rail stepped
        away from — untouched, constantly refreshed, overlays allowed."""
        self._globe_play_stop()
        self._globe_when = None
        self._globe_building = None
        self._globe_time_label()
        btn = self._checked()
        if btn is not None and self._globe_click(btn):
            return
        self._reopen_globe()

    def _globe_when_words(self, target):
        """One phrase saying what a frame claims: the valid hour and how
        long ago it was."""
        now = datetime.now(timezone.utc)
        dh = int(round((target - now).total_seconds() / 3600.0))
        return f"valid {target:%a %d %b %HZ} ({dh:+d} h, archive)"

    def _globe_time_label(self):
        """The rail's readout, beside the buttons — and the forward
        buttons' state, since the readout is what changes whenever the
        parked hour does: live has no forward to step to."""
        parked = self._globe_when is not None
        for name in ("globe_time_fwd", "globe_time_fwd_day"):
            b = getattr(self, name, None)
            if b is not None:
                b.setEnabled(parked)
        lab = getattr(self, "_globe_time_lab", None)
        if lab is None:
            return
        QTimer.singleShot(0, self._status_changed)
        if not parked:
            # "Live" is about WHERE THE RAIL IS PARKED, not about how fresh
            # the page under it happens to be -- it read the same over a
            # four-minute globe and a four-day one, and the header's valid
            # time was the reader's only clue. Say the age out loud once the
            # page is behind enough to matter (GLOBE_STALE_H).
            age = page_age_h(self._globe_path) if self._globe_path else None
            if age is not None and age >= GLOBE_STALE_H:
                when = page_valid_utc(self._globe_path)
                lab.setText(f"⦿ live analysis · {when:%d %b %HZ} "
                            f"({age} h old)")
            else:
                lab.setText("⦿ live analysis")
        elif self._globe_building == self._globe_when:
            # Aimed, not there yet: the pane still shows the hour it left,
            # and a readout naming the new hour over it would be a time
            # stamp that does not match the field.
            lab.setText(f"🕐 building {self._globe_when:%a %d %b %HZ}…")
        else:
            now = datetime.now(timezone.utc)
            dh = int(round((self._globe_when - now).total_seconds()
                           / 3600.0))
            lab.setText(f"🕐 {self._globe_when:%a %d %b %HZ} ({dh:+d} h)")

    def _globe_go(self, target, btn=None):
        """Land the pane on the checked product at `target`: the built
        frame off disk when one exists, else a launcher subprocess build
        that lands here when done (the status line narrates the wait).
        Deliberate navigation, so a running ▶ loop stops here — manual
        control always wins the timer.

        The rail is aimed at `target` while its build runs, so stepping
        again walks on from where you aimed, and the readout says the hour
        is BUILDING rather than naming it over the old picture. A build the
        launcher refuses (another hour holds the frame slot) or that fails
        puts the rail back where it was — the hour on screen — and says why:
        a valid-time label that does not match the field is wrong, not
        merely early. Returns False when nothing was shown and no build is
        on its way."""
        self._globe_play_stop()
        btn = btn if btn is not None else self._checked()
        sub = getattr(btn, "subcommand", None) if btn is not None else None
        try:
            import fb_meso_global
            ok = bool(sub) and fb_meso_global.supports(sub)
        except Exception:                                     # noqa: BLE001
            ok = False
        if not ok:
            self.status.setText(
                "⚠ Pick a globe product first — the time rail steps the "
                "product on screen.")
            return False
        # Hours a product cannot honestly wear are refused HERE, in words,
        # before a subprocess is ever spawned to fail — the parcel and
        # composite families keep the 3-hour ladder (see fb_meso_global.
        # hour_served, which is offline on purpose).
        if target > datetime.now(timezone.utc):
            # Nothing on this panel asks for one any more (_globe_step turns
            # home at the clock), and a future hour is a FORECAST frame: the
            # minutes-long build this rail stopped offering. Refused in
            # words rather than built.
            self.status.setText(
                f"🕐 {target:%d %b %HZ} has not happened yet — the rail "
                f"browses the archive; the forecast is on the Products "
                f"view's Charts page.")
            return False
        try:
            import fb_meso_global
            why = fb_meso_global.hour_served(sub, target)
        except Exception:                                     # noqa: BLE001
            why = ""
        if why:
            self.status.setText(f"🕐 {why}.")
            return False
        owner = self._owner
        stamp = target.strftime("%Y%m%d%H")
        find = getattr(owner, "_mapwin_globe_frame_path", None)
        path = find(sub, stamp) if callable(find) else None
        # Where the rail stands now, pending build and all: what a refusal
        # or a failure below puts back.
        back = (self._globe_when, self._globe_building)
        if path:
            # Parked BEFORE the frame goes in: the payload swap re-pushes the
            # overlay switches, and only a parked rail pushes them off -- the
            # bundle is the sky of now, not of this hour.
            self._globe_when, self._globe_building = target, None
            if self.show_globe(path):
                self._globe_time_label()
                self.status.setText(
                    f"🕐 {btn.text()} — {self._globe_when_words(target)}.")
                return True
            self._globe_when, self._globe_building = back
        build = getattr(owner, "_mapwin_globe_frame_build", None)
        if not callable(build):
            self.status.setText(
                "⚠ The time rail needs the launcher's frame builder, "
                "which is not available here.")
            return False
        self._globe_when, self._globe_building = target, target
        self._globe_time_label()
        self.status.setText(
            f"🕐 Building {btn.text()} {self._globe_when_words(target)} — "
            f"a few minutes in the background; it lands here when done.")
        refused = []

        def _landed(fpath, err):
            if self._globe_when != target or self._globe_building != target:
                # The rail moved on, or it is no longer waiting on THIS build:
                # a product whose frame for the same hour was already on disk
                # has since been clicked, so the rail is parked on that hour
                # with a picture to match. Rolling back here would put the
                # readout back on live analysis over an archived frame, and
                # the next overlay push would drape the live sky on it.
                return
            cur = self._checked()
            if not err and fpath and getattr(cur, "subcommand", None) == sub \
                    and self.show_globe(fpath):
                self._globe_building = None
                self._globe_time_label()
                self.status.setText(
                    f"🕐 {btn.text()} — "
                    f"{self._globe_when_words(target)}.")
                return
            # Nothing of this hour reached the screen: the rail goes back to
            # the hour that is on it, and the readout with it.
            refused.append(True)
            self._globe_when, self._globe_building = back
            self._globe_time_label()
            if err:
                self.status.setText(f"⚠ Time rail: {err}")

        build(sub, stamp, _landed)
        # The launcher refuses a busy frame slot synchronously, inside the
        # call above; a build that is really on its way has not answered.
        return not refused

    def globe_frames_wanted(self):
        """(subcommand, stamp) pairs the background rota may pre-build.

        Parked: the product's two neighboring hours, so the next step in
        either direction is already on disk. PLAYING: every rung of the
        loop window (the last day, the SPC-style sweep), newest hours first
        so the loop grows back from now — the rota skips the built ones, so
        this is the want list, not a build order. Empty when the rail is
        live and quiet — the frames are only warmed for someone actually
        browsing.

        NEVER an hour past the clock: a future hour is a forecast frame, a
        minutes-long build nobody on this panel can ask for any more (see
        the module docstring), and the rota must not spend one on it."""
        if self._globe_when is None and not self._globe_playing:
            return ()
        btn = self._checked()
        sub = getattr(btn, "subcommand", None) if btn is not None else None
        try:
            import fb_meso_global
            if not (sub and fb_meso_global.supports(sub)):
                return ()
            served = fb_meso_global.hour_served
        except Exception:                                     # noqa: BLE001
            return ()
        now = datetime.now(timezone.utc)
        lo = now - timedelta(hours=self._globe_past_limit_h())
        if self._globe_playing:
            return tuple((sub, t.strftime("%Y%m%d%H"))
                         for t in self._globe_loop_rungs(sub, served, lo, now))
        # Parked: the next served hour out in each direction — the hourly
        # neighbor for most products, the next 3-hourly rung for a parcel
        # product (whose in-between hours decline).
        step3 = int(getattr(fb_meso_global, "GFS_STEP_H", 3))
        out = []
        for sign in (1, -1):
            for mag in range(GLOBE_TIME_STEP_H,
                             GLOBE_TIME_STEP_H + step3):
                t = self._globe_when + timedelta(hours=sign * mag)
                if lo <= t <= now and not served(sub, t):
                    out.append((sub, t.strftime("%Y%m%d%H")))
                    break
        return tuple(out)

    def _globe_loop_rungs(self, sub, served, lo, now):
        """The loop window's hours in BUILD order: every third hour of the
        last day first, newest first, then the hours between them.

        A frame costs about two minutes, so the order decides what ▶ can show
        while you wait. Newest-first hourly spent the first eighteen minutes
        on nine hours in a row, which barely moves. The 3-hourly pass covers
        the whole day in the same time, and the fill pass then doubles and
        triples the frame rate. hour_served keeps the want honest: a parcel
        product's loop wants only its 3-hourly rungs, so no build is spent on
        an hour that refuses."""
        base = self._globe_base_hour()
        hours = range(0, GLOBE_LOOP_BACK_H + 1, GLOBE_TIME_STEP_H)
        coarse = [h for h in hours if h % GLOBE_LOOP_FIRST_PASS_H == 0]
        fill = [h for h in hours if h % GLOBE_LOOP_FIRST_PASS_H != 0]
        rungs = [base - timedelta(hours=h) for h in coarse + fill]
        return [t for t in rungs if lo <= t <= now and not served(sub, t)]

    def _globe_loop_size(self):
        """How many hours a full lap of the loop window holds for the checked
        product (the "of M" in the status line), or 0 when it has none."""
        btn = self._checked()
        sub = getattr(btn, "subcommand", None) if btn is not None else None
        try:
            import fb_meso_global
            if not (sub and fb_meso_global.supports(sub)):
                return 0
            served = fb_meso_global.hour_served
        except Exception:                                     # noqa: BLE001
            return 0
        now = datetime.now(timezone.utc)
        lo = now - timedelta(hours=self._globe_past_limit_h())
        return len(self._globe_loop_rungs(sub, served, lo, now))

    def _globe_loop_status(self, n):
        """The status line while ▶ runs: how much of the day has landed, and
        that the rest is on its way rather than stuck."""
        total = self._globe_loop_size()
        self._globe_loop_said = n
        if total and n >= total:
            self.status.setText(f"▶ Looping all {n} hours of the last day.")
            return
        have = (f"▶ Looping {n} of {total} hours" if total else
                f"▶ Looping {n} built hour{'s' if n != 1 else ''}")
        self.status.setText(
            have
            + (" — holding until a second hour lands" if n < 2 else "")
            + ". The rest build one at a time, about 2 min each: every "
              "third hour first, then the hours between.")

    # -- ▶ loop playback over the built frames -----------------------------
    # A consumer of what is on disk, never a producer — ▶ arms the WANT
    # (globe_frames_wanted above) and the background rota does the
    # building, one subprocess at a time, while the loop flips through
    # whatever exists and grows as frames land. The camera survives every
    # flip because show_globe's payload-swap road replaces the data and
    # nothing else.
    def _globe_frames(self):
        """The built frames for the checked product, [(stamp, path), ...]
        stamp-ordered — the launcher owns the disk, so it answers (and
        leaves out the frames it knows were cut as forecasts). No stamp
        past the clock plays, whoever built it: a forecast frame left on
        disk from before the rail stopped at now is not the archive."""
        btn = self._checked()
        sub = getattr(btn, "subcommand", None) if btn is not None else None
        if not sub:
            return []
        lst = getattr(self._owner, "_mapwin_globe_frame_list", None)
        lst = lst(sub) if callable(lst) else None
        cutoff = datetime.now(timezone.utc).strftime("%Y%m%d%H")
        return [f for f in (lst or []) if str(f[0]) <= cutoff]

    def _globe_play_toggle(self):
        """▶ / ⏸. Arms even with nothing built yet: the want list is what
        makes frames exist, and the loop starts moving the moment there
        are two to flip between."""
        if self._globe_playing:
            self._globe_play_stop()
            return
        self._globe_playing = True
        btn = getattr(self, "globe_time_play", None)
        if btn is not None:
            btn.setText("⏸")
        t = self._globe_play_timer
        if t is None:
            t = QTimer(self)
            t.timeout.connect(self._globe_play_tick)
            self._globe_play_timer = t
        t.start(GLOBE_LOOP_SPEEDS[self._globe_play_speed_idx][0])
        self._globe_loop_status(len(self._globe_frames()))
        # ▶ is the ask: the launcher starts the first missing hour now
        # instead of on its next minute tick. The player still builds
        # nothing itself; the launcher's want-list step does.
        kick = getattr(self._owner, "_globe_loop_frames", None)
        if callable(kick):
            QTimer.singleShot(0, lambda: kick(self))
        self._globe_play_tick()        # the first flip now, not a beat out

    def _globe_play_stop(self):
        """Quietly idempotent — every deliberate navigation calls it."""
        if not self._globe_playing:
            return
        self._globe_playing = False
        if self._globe_play_timer is not None:
            self._globe_play_timer.stop()
        btn = getattr(self, "globe_time_play", None)
        if btn is not None:
            btn.setText("▶")
        if self._globe_when is not None:
            self.status.setText(
                f"⏸ Holding — {self._globe_when_words(self._globe_when)}.")

    def _globe_play_speed(self):
        self._globe_play_speed_idx = ((self._globe_play_speed_idx + 1)
                                      % len(GLOBE_LOOP_SPEEDS))
        ms, label = GLOBE_LOOP_SPEEDS[self._globe_play_speed_idx]
        btn = getattr(self, "globe_time_speed", None)
        if btn is not None:
            btn.setText(label)
        if self._globe_playing and self._globe_play_timer is not None:
            self._globe_play_timer.start(ms)

    def _globe_play_tick(self):
        """One flip: the next built frame in valid order, wrapping.

        The frame list is re-read from disk every flip, which is what lets
        a frame the rota just finished join the loop mid-lap. Fewer than
        two frames is a hold, not a stop — the want is armed and they are
        coming. A pane swapped away (a chart landed on the stack) stops
        the loop rather than flipping pages nobody can see."""
        if not self._globe_playing:
            return
        pane = self._globe_pane
        if pane is not None and self.stack.currentWidget() is not pane:
            self._globe_play_stop()
            return
        frames = sorted(self._globe_frames(), key=lambda f: f[0])
        if len(frames) != getattr(self, "_globe_loop_said", None):
            self._globe_loop_status(len(frames))   # an hour landed
        if not frames:
            return
        cur = (self._globe_when.strftime("%Y%m%d%H")
               if self._globe_when is not None else None)
        nxt = next((f for f in frames if cur is not None and f[0] > cur),
                   frames[0])
        if nxt[0] == cur:
            return                    # one frame built so far: hold on it
        try:
            when = datetime.strptime(nxt[0], "%Y%m%d%H").replace(
                tzinfo=timezone.utc)
        except ValueError:
            return                    # a name that is not an hour; skip
        self._globe_when, self._globe_building = when, None
        self._globe_time_label()
        self.show_globe(nxt[1])

    def _chart_in_products(self):
        """Hand the checked parameter to the PRODUCTS page and go there.

        The flat PlateCarree chart is not browsed into any more -- it is made,
        and the launcher is where things are made (Evan, 2026-09-15: "the
        image will be produced in the products tab instead of the browse
        tab"). This arms that page's analysis row on exactly what is on screen
        here -- region, sector, product, and Boxology on a thickness product
        -- raises it and puts the model page on that region's Analysis side,
        leaving one press of the page's Generate.
        It does NOT press it: spending a render is the launcher's own
        decision to take, and a button on another view must not make it for
        you.

        With no launcher behind the panel (a bare MesoPanel in a test, a host
        with no Products page) it falls back to drawing in the chart pane,
        which is what this button did before -- degrade, never dead-end.

        A product with no globe form is never highlighted (the globe it
        cannot replace stays up, see _on_param), so the one such a click
        just offered is what this arms while the offer is on the status
        line (_chart_offered)."""
        chart_fn = getattr(self, "_chart_offered", getattr(self, "_checked", None))
        btn = chart_fn() if callable(chart_fn) else None
        if btn is None:
            self.status.setText("⚠ Pick a parameter first.")
            return
        self._globe_play_stop()   # a chart ask outranks a running loop
        arm = getattr(self._owner, "_mapwin_in_products", None)
        if not callable(arm):
            self._user_clicked = True
            self._globe_hold = False
            self._show(btn)
            self._queue_prefetch()
            return
        # The SECOND PICKER travels too: the sector key on the US tab, the
        # domain where the region has one (Australia, the Arctic,
        # Antarctica). Without it the launcher's row kept whatever box it
        # was last left on, and Generate drew that under this one's name.
        sector = None
        if self._is_us():
            sector = US_SECTORS[self.sector.currentIndex()][2]
        elif (REGIONS.get(self._region(), (None, None, None))[1]
              == "--domain"):
            sector = self.sector.currentText() or None
        # Boxology goes too: on a thickness globe it is part of what is on
        # screen. The launcher applies it to thickness alone.
        ok, why = arm(btn.subcommand, self._region(), sector,
                      boxology=self.boxology.isChecked())
        self.status.setText(
            (f"🗺 {why}" if ok else f"⚠ {why}"))

    def _build_global(self):
        """Build the one-blend global view for the CHECKED product.

        SERIALIZED against the chart queue on _globe_busy, and that is not
        caution: the build re-points weather_maps' module globals, and the
        engine is one — a blend beside a chart render would stomp EXTENT
        and the fetchers and both would come out wrong, silently. This
        refuses to start while anything renders, and _pump holds the queue
        while it runs.
        """
        if getattr(self, "_globe_busy", False):
            # Not a ⚠. Nothing is wrong -- one blend holds the engine and the
            # second ask simply has to wait -- but a warning triangle beside a
            # globe that is drawing fine reads as a failure, which is exactly
            # how this looked on a first launch. Say what is happening and
            # what to do.
            self.status.setText(
                "\U0001f310 Still building the last globe — the blend holds "
                "the engine, so this one waits. Watch it in ▸ Engine log.")
            return
        if self._active is not None:
            self.status.setText(
                "⚠ A chart is rendering — the global blend shares one "
                "engine with it, so it waits. Try again when the bar clears.")
            return
        btn = self._checked()
        sub = getattr(btn, "subcommand", None) if btn is not None else None
        # Which products ride the globe is fb_meso_global's call (everything
        # but the RAP-native shear ladder and dust) — asked HERE so an
        # unsupported click answers on the status line instead of spawning a
        # worker to fail two minutes later.
        try:
            import fb_meso_global
            ok = bool(sub) and fb_meso_global.supports(sub)
        except Exception:                                     # noqa: BLE001
            ok = False
        if not ok:
            self.status.setText(
                f"⚠ {btn.text() if btn is not None else 'That product'} has "
                f"no globe form yet — it is a chart, made on the Products "
                f"page.")
            return

        build = getattr(self._owner, "_mapwin_global", None)
        if build is None:
            self.status.setText("⚠ The global view needs the launcher's "
                                "renderer, which is not available here.")
            return

        self._globe_busy = True
        self.globe_world_btn.setEnabled(False)
        self._bar_start(f"Building the globe: {btn.text()}", None)

        def step(label):
            self.status.setText(f"\U0001f310 {label}…")
            self._log_write(f"— {label}")

        def engine_log(line):
            # The blend's own narration -- each field, inset and jet-core
            # count as it lands. Without this the Engine log sat empty
            # through the one operation long enough to want watching, and a
            # build that was working looked exactly like a build that had
            # hung. Filtered to the engine's own lines: a root-logger relay
            # also picks up whatever the dependencies feel like saying, and
            # a wall of matplotlib font chatter is not narration.
            line = (line or "").strip()
            if line and not line.startswith(("findfont", "STREAM", "Loaded ")):
                self._log_write(line)

        def done(path, err):
            self._globe_busy = False
            self.globe_world_btn.setEnabled(True)
            self._bar_stop()
            if err:
                self.status.setText(f"⚠ Refresh: {err}")
                self._log_write(f"global build failed: {err}")
            else:
                self.status.setText(
                    f"\U0001f310 Global {btn.text()} — pan and zoom it; "
                    f"the readout answers anywhere, and a right-click is "
                    f"the point's menu.")
            self._pump()          # the queue was held while this ran

        build(sub, done, progress=step, log=engine_log)

    def show_globe(self, path):
        """Show a built globe INSIDE the panel — the browser pane is this
        panel's MAIN VIEW now: it opens instantly off disk, wears the theme,
        and a parameter click still swaps the chart pane over it (🧵 Last
        brings it back). Returns False when the owner cannot supply a web
        view (no WebEngine), so callers fall back to the separate window.

        The pane is built ON FIRST NEED, not at construction: the test suite
        makes panels by the dozen, and each web engine is a real process."""
        owner = self._owner
        if not path or owner is None:
            return False
        if self._globe_pane is None:
            make = getattr(owner, "_mapwin_web_view", None)
            web = make() if make is not None else None
            if web is None:
                return False
            pane = QWidget()
            v = QVBoxLayout(pane)
            v.setContentsMargins(0, 0, 0, 0)
            v.setSpacing(0)
            # One button of chrome, the same keep the globe window carried:
            # a preview is three days from the sweep until it is saved.
            bar = QHBoxLayout()
            bar.setContentsMargins(8, 4, 8, 4)
            # Said out loud: a nested layout takes its PARENT's spacing, and
            # the parent's is 0 -- which left these buttons touching.
            bar.setSpacing(8)
            # THE TIME RAIL: the same product at another hour. Buttons, not
            # a slider — every position is a globe build (the rota warms the
            # neighbors, so a step is usually instant; a cold one says it is
            # building and lands when done). The cluster wears the satellite
            # bar's player shape — ⏮ ◄ ▶ ► ⏭ — with the jumps standing in
            # for first/last (a loop that wraps has no ends to jump to, but
            # a day is still a day). Back is the archive; forward walks back
            # toward now and stops there, so from live the forward pair is
            # greyed (_globe_time_label). ⦿ Now returns to the live analysis
            # path untouched.
            def _tbtn(glyph, tip, hours):
                b = QPushButton(glyph)
                # Neutral keys around a filled ▶: play is the one action
                # the row is for.
                b.setObjectName("Outline")
                b.setCursor(Qt.CursorShape.PointingHandCursor)
                b.setToolTip(tip)
                b.clicked.connect(lambda _c=False, h=hours:
                                  self._globe_step(h))
                bar.addWidget(b)
                return b
            self.globe_time_back_day = _tbtn(
                "⏮", f"Jump {GLOBE_TIME_JUMP_H} hours into the archive — "
                "the full blend, with the observations that hour actually "
                "had (UCAR keeps about three days).", -GLOBE_TIME_JUMP_H)
            self.globe_time_back = _tbtn(
                "◄", "Step an hour back. Between the 3-hourly rungs the "
                "GFS base rides NOMADS' own hourly files; the parcel and "
                "composite products alone keep the 3-hour ladder.",
                -GLOBE_TIME_STEP_H)
            self.globe_time_play = QPushButton("▶")
            self.globe_time_play.setCursor(Qt.CursorShape.PointingHandCursor)
            self.globe_time_play.setToolTip(
                "Play / pause the time rail as a loop: flips through this "
                "product's BUILT hours oldest to newest, wrapping — the "
                "last day's analyses, the camera holding across flips. A "
                "consumer, never a builder: the missing hours of that day "
                "fill in the background (🔁 Auto) and join the loop as they "
                "land.")
            self.globe_time_play.clicked.connect(self._globe_play_toggle)
            bar.addWidget(self.globe_time_play)
            self.globe_time_fwd = _tbtn(
                "►", "Step an hour forward, back toward now. A step past the "
                "newest archived hour lands on the live analysis — the rail "
                "never goes past the clock; the forecast is on the Products "
                "view's Charts page.", GLOBE_TIME_STEP_H)
            self.globe_time_fwd_day = _tbtn(
                "⏭", f"Jump {GLOBE_TIME_JUMP_H} hours forward, back toward "
                "now — or to the live analysis when that is nearer.",
                GLOBE_TIME_JUMP_H)
            self.globe_time_now = QPushButton("⦿ Now")
            self.globe_time_now.setObjectName("Outline")
            self.globe_time_now.setCursor(Qt.CursorShape.PointingHandCursor)
            self.globe_time_now.setToolTip(
                "Back to the live analysis — the constantly refreshed page "
                "the time rail stepped away from. Stops the loop.")
            self.globe_time_now.clicked.connect(self._globe_now)
            bar.addWidget(self.globe_time_now)
            self.globe_time_speed = QPushButton(
                GLOBE_LOOP_SPEEDS[self._globe_play_speed_idx][1])
            self.globe_time_speed.setFixedWidth(34)
            self.globe_time_speed.setObjectName("Outline")
            self.globe_time_speed.setCursor(
                Qt.CursorShape.PointingHandCursor)
            self.globe_time_speed.setToolTip(
                "Playback speed (cycles 1x, 2x, 4x). Capped below the "
                "satellite loop's 8x: every flip here ships a whole globe "
                "payload into the live page, not a cached pixmap.")
            self.globe_time_speed.clicked.connect(self._globe_play_speed)
            bar.addWidget(self.globe_time_speed)
            self._globe_time_lab = QLabel("")
            self._globe_time_lab.setObjectName("Muted")
            bar.addWidget(self._globe_time_lab)
            self._globe_time_label()
            bar.addStretch(1)
            v.addLayout(bar)
            v.addWidget(web, 1)
            self._globe_pane, self._globe_web = pane, web
            sig = getattr(web, "loadFinished", None)
            if hasattr(sig, "connect"):
                sig.connect(self._globe_load_done)
                self._globe_watches_load = True
            # A renderer the kernel kills is brought back by the page itself
            # (frostbyte_gui._FBWebPage, on a backoff). What it has to load
            # is the product on screen NOW: every product switch swaps the
            # payload in place, so the view's URL is still the first file.
            page = getattr(web, "page", None)
            page = page() if callable(page) else None
            if hasattr(page, "fb_reload"):
                page.fb_reload = self._globe_reload_after_crash
            self.stack.addWidget(pane)
        if self._swap_payload(path):
            # The viewer is live: hand it the new payload in place. Every
            # product switch and every auto-refresh repaint rides this —
            # the page load below is only ever paid once per pane.
            self._globe_path = path
            self._push_globe_switches()
        elif os.path.abspath(path) != os.path.abspath(self._globe_path or "-"):
            self._globe_path = path
            self._globe_web_ready = False
            self._globe_up = False
            self._globe_web.setUrl(QUrl.fromLocalFile(os.path.abspath(path)))
        else:
            # Same file rebuilt in place (same level, same day): the URL is
            # unchanged, so only a reload shows the fresh field.
            self._globe_web_ready = False
            self._globe_up = False
            self._globe_web.reload()
        seed = getattr(owner, "is_seed_globe", lambda p: False)(path)
        is_prev = getattr(owner, "_is_preview_path", None)
        # "Not a preview" means kept -- except the shipped sample, which is
        # neither: it lives in the install, and on a first launch the
        # button beside "Shipped sample" read "✓ Saved" for a globe nobody
        # had saved.
        self._set_globe_saved(not is_prev(path) if is_prev else False,
                              sample=seed)
        # A SHIPPED page must never pass for current weather. It is a real
        # map of the right product -- which is what makes a first launch open
        # on something rather than nothing -- but it is the sky on the day
        # the installer was cut, and the only person who can tell is the one
        # reading the header. Say it outright for as long as it is up; the
        # refresh replaces it within the minute and the line goes with it.
        if seed:
            self.status.setText(self._seed_note())
        else:
            # ...and a page off the cache is in the same position whenever it
            # has fallen behind: a real map of the right product, wearing a
            # valid time nobody reads, under a readout that says "live".
            stale = self._stale_note(path)
            if stale:
                self.status.setText(stale)
            elif self.status.text().startswith(self._STALE_HEAD):
                # The fresh build landed. Take the warning down -- but only
                # when the line still up is OUR warning; anything said since
                # is newer news, the same rule refresh_seed_note follows.
                self.status.setText("")
        self._globe_time_label()
        self.stack.setCurrentWidget(self._globe_pane)
        self._globe_hold = True
        return True

    def _globe_reload_after_crash(self):
        """The globe's renderer died: load the product the pane holds now."""
        path = self._globe_path
        if self._globe_web is None or not path or not os.path.exists(path):
            return
        self._globe_web_ready = False
        self._globe_up = False
        self._globe_web.setUrl(QUrl.fromLocalFile(os.path.abspath(path)))

    _SEED_HEAD = ("\U0001f310 Shipped sample — this is the sky from the day "
                  "this build was made, not live weather.")

    def _seed_note(self):
        """The status line under a shipped sample globe. It promises a
        current build only while the feeds can be reached: offline, that
        promise was the last thing a first launch said, after holding the
        splash, and nothing was ever going to keep it."""
        down = getattr(self._owner, "globe_feeds_down", None)
        try:
            down = bool(down()) if callable(down) else False
        except Exception:                                     # noqa: BLE001
            down = False
        if down:
            return (self._SEED_HEAD + " FrostByte could not reach its live "
                    "feeds — check the internet connection; a current globe "
                    "replaces this once they answer.")
        return (self._SEED_HEAD + " A current one is building now and will "
                "replace it.")

    _STALE_HEAD = "\U0001f310 Older analysis —"

    def _stale_note(self, path):
        """The status line under a CACHED globe that has fallen behind, or
        "" while the page is current enough to pass without comment.

        Only for the live end of the rail. A page the rail was deliberately
        parked on is old on purpose -- that is what browsing the archive IS
        -- and the readout already names the hour it went to.
        """
        if self._globe_when is not None:
            return ""
        age = page_age_h(path)
        if age is None or age < GLOBE_STALE_H:
            return ""
        when = page_valid_utc(path)
        return (f"{self._STALE_HEAD} this globe is valid "
                f"{when:%d %b %HZ}, about {age} hours old. A current one is "
                "building; it replaces this when it lands.")

    def refresh_seed_note(self):
        """Say the sample note again, now that the launcher knows whether
        the feeds answered. Only while the sample is on screen and its note
        is still the line up -- anything said since is newer news."""
        seed = getattr(self._owner, "is_seed_globe", None)
        if not (callable(seed) and seed(self._globe_path)
                and self._showing_globe()):
            return
        if self.status.text().startswith(self._SEED_HEAD):
            self.status.setText(self._seed_note())

    def _globe_load_done(self, ok):
        """A real page load finished in the pane. Arm the payload-swap road
        only if the loaded page actually answers to window.FB_LOAD — a globe
        baked before the one-viewer refactor doesn't, and 'swapping' into it
        would run a harmless no-op while the screen kept the old product."""
        self._globe_web_ready = False
        # A page that has just loaded holds no overlay bundle -- it is a
        # fresh document. Forgetting what the OLD one was given is what
        # makes _push_globe_switches below hand it over again; without this
        # the satellite came back only when the next fetch landed.
        self._globe_overlay_stamp = None
        # A load that FINISHED, however it went: the boot window is waiting
        # to stop waiting, and a page that failed is not going to get better
        # for being sat on. Only the FB_LOAD road below cares whether it
        # actually worked.
        self._globe_up = True
        if not ok or self._globe_web is None:
            return
        page = getattr(self._globe_web, "page", None)
        page = page() if callable(page) else None
        run = getattr(page, "runJavaScript", None)
        if run is None:
            return

        def _arm(has):
            self._globe_web_ready = bool(has)
            if has:
                # Remember WHICH viewer is now live, so a later swap can tell
                # that a newer-baked page draws differently and navigate
                # instead of pouring new data into old drawing code.
                self._globe_sig = self._viewer_sig(self._globe_path)
                self._push_globe_switches()
        try:
            run("typeof window.FB_LOAD === 'function'", _arm)
        except Exception:                                      # noqa: BLE001
            pass
        self._start_detail_poll()

    # -- a right-click asking a point to explain itself ---------------------
    # The viewer holds the ask in window.FB_TAKE_DETAIL until someone comes
    # for it, so nothing is lost between polls and nothing is applied twice
    # (it hands over exactly once). Same road the storm globe's own
    # right-click takes; this is the Mesoanalysis pane's end of it.
    def _start_detail_poll(self):
        t = getattr(self, "_detail_timer", None)
        if t is None:
            t = QTimer(self)
            t.setInterval(180)
            t.timeout.connect(self._poll_detail)
            self._detail_timer = t
        t.start()

    def _poll_detail(self):
        web = self._globe_web
        if web is None or not web.isVisible():
            return                        # nothing on screen to right-click
        page = getattr(web, "page", None)
        page = page() if callable(page) else None
        run = getattr(page, "runJavaScript", None)
        if run is None:
            return
        try:
            run("window.FB_TAKE_DETAIL ? window.FB_TAKE_DETAIL() : null",
                self._got_detail)
        except Exception:                                      # noqa: BLE001
            pass

    def _got_detail(self, det):
        if not isinstance(det, dict):
            return
        fn = getattr(self._owner, "_on_meso_detail", None)
        if fn is not None:
            fn(det)

    def _push_globe_box(self):
        """Tell the loaded viewer whether to draw the boxology bands the
        thickness payload ships (window.FB_BOX). The switch is the GUI's
        Boxology checkbox — the same opt-in the chart's --boxology is; a
        page without the channel takes the call as a no-op."""
        on = "true" if self.boxology.isChecked() else "false"
        self._run_js("window.FB_BOX && window.FB_BOX(" + on + ");")

    def _push_globe_pcp(self):
        """Tell the loaded viewer whether to draw the morning's gauge
        amounts (LY.gauges, through FB_LAYER like Isotherms). A page whose
        tiles carry no gauges -- every product but the surface analysis --
        takes the call and has nothing to show."""
        on = "true" if self.globe_pcp.isChecked() else "false"
        self._run_js("window.FB_LAYER && window.FB_LAYER('gauges', "
                     + on + ");")

    def _push_globe_iso(self):
        """Tell the loaded viewer whether to draw the isotherms its payload
        ships (window.FB_LAYER, the viewer's own layer switch — the same
        entry point the storm page's rack drives). The switch is the GUI's
        Isotherms checkbox; a page whose tiles carry no isolines takes the
        call and has nothing to turn off."""
        on = "true" if self.globe_iso.isChecked() else "false"
        self._run_js("window.FB_LAYER && window.FB_LAYER('iso', " + on + ");")

    # -- the live overlays --------------------------------------------------
    # Which panel switch drives which of the viewer's own layers. The NWS
    # switch drives FOUR (warnings, SPC watches, discussions, the SPC
    # convective outlook) because it is one question at the panel's altitude
    # -- "show me the hazards" -- and four at the map's, where a reader who
    # wants only the watch boxes can untick the others on the rack without
    # the panel arguing back. The surface-analysis switch drives FIVE on the
    # same principle: one fetch, one question ("show me what the desks
    # drew"), and fronts / centers / waves / ITCZ / storms separable on the
    # rack for a reader who wants the tropics without the mid-latitudes.
    OVERLAY_LAYERS = {"sat": ("sat",), "radar": ("radar",),
                      "nws": ("wwa", "spcww", "disc", "otlk"),
                      "sfc": ("fronts", "hl", "waves", "itcz", "tcsym")}
    # What the status line says while a switch's fetch is in flight. HERE,
    # beside the layers it belongs to, because it used to be an anonymous
    # dict literal inside _on_overlay_toggled indexed with [key] -- so
    # adding a fourth switch wired the layers, wired the checkbox, wired the
    # want list, and still put a KeyError traceback on screen the first time
    # anyone ticked it. test_mapwin pins the two dicts to the same keys.
    OVERLAY_STATUS = {
        "sat": "\U0001f6f0 Satellite: draping the live mosaic…",
        "radar": "\U0001f4e1 Radar: draping live reflectivity…",
        "nws": "⚠ NWS: fetching active hazards…",
        "sfc": "〰 Surface analysis: reading the coded fronts and TAFB…",
    }

    def _overlay_switch(self, key):
        return getattr(self, {"sat": "globe_sat", "radar": "globe_radar",
                              "nws": "globe_nws", "sfc": "globe_sfc"}[key],
                       None)

    def overlay_wanted(self):
        """Which overlay layers the panel is asking for, as a tuple in
        fb_globe_overlays' own order. The launcher reads this to decide
        whether anything wants fetching at all -- a globe nobody is
        overlaying must not touch the network."""
        out = []
        for key in ("sat", "radar", "nws", "sfc"):
            sw = self._overlay_switch(key)
            if sw is not None and sw.isChecked():
                out.append(key)
        return tuple(out)

    def _run_js(self, js, cb=None):
        """Run a line of JS in the loaded viewer, if there is one. Every
        live switch goes through here: the page may not exist yet (no
        WebEngine, a stub view under test, a pane not built), and none of
        the switches is worth an exception.

        `cb` takes the expression's value when one is wanted back. It fires
        LATER, on the UI thread — QWebEngine has no synchronous read — so a
        caller that needs an answer has to be written around that and not
        around a return value."""
        web = self._globe_web
        page = getattr(web, "page", None) if web is not None else None
        page = page() if callable(page) else None
        run = getattr(page, "runJavaScript", None)
        if run is None:
            return False
        try:
            run(js, cb) if cb is not None else run(js)
        except Exception:                                      # noqa: BLE001
            return False
        return True

    def globe_view_box(self, cb):
        """Ask the loaded viewer what ground it is showing, and hand the
        answer to `cb` as [W, E, S, N] (or None).

        Asked of the PAGE, not tracked here: the camera lives in the viewer,
        and a flat sector, a sphere and a polar disc each answer the question
        differently (see window.FB_VIEW). Asynchronous, because QWebEngine
        has no synchronous read -- the caller is the overlay fetcher, which
        was going to run in a subprocess anyway.
        """
        import json

        def _got(text):
            try:
                v = json.loads(text or "null")
                cb([float(v["lon0"]), float(v["lon1"]),
                    float(v["lat0"]), float(v["lat1"])] if v else None)
            except (TypeError, ValueError, KeyError):
                cb(None)

        if not self._run_js(
                "JSON.stringify(window.FB_VIEW ? window.FB_VIEW() : null)",
                _got):
            cb(None)

    def _on_overlay_toggled(self, key, on):
        """One of the overlay switches moved.

        Two things have to happen and they are on different clocks. The
        LAYER flips immediately -- the page already holds the bundle, so
        this is a repaint, not a fetch. The BUNDLE is the launcher's
        business: it may be warm (nothing to do), stale, or absent, and
        only it knows which, so this asks and lets it answer on its own
        thread.
        """
        # A parked time rail keeps every live layer dark whatever the
        # switch says (the bundle is the sky of NOW; the page is not) —
        # the choice is remembered, and ⦿ Now pushes it for real.
        show = on and self._globe_when is None
        for layer in self.OVERLAY_LAYERS.get(key, ()):
            self._run_js("window.FB_LAYER && window.FB_LAYER('%s', %s);"
                         % (layer, "true" if show else "false"))
        if on and self._globe_when is not None:
            self.status.setText(
                "🕐 Overlays are live observations — they drape the globe "
                "again at ⦿ Now.")
            return
        owner = self._owner
        ask = getattr(owner, "globe_overlay_wake", None)
        if on and callable(ask):
            ask()
        if on:
            # .get, not [key]: a switch with no line of its own is a missing
            # sentence, and a missing sentence is not worth a traceback over
            # a layer that has already been turned on correctly.
            said = self.OVERLAY_STATUS.get(key)
            if said:
                self.status.setText(said)

    def _push_globe_overlay(self, force=False):
        """Hand the launcher's overlay bundle to the loaded viewer.

        The bundle is megabytes and the payload swap that changes PRODUCT
        happens every time you click a parameter, so it is pushed only when
        the page does not already have THIS one: `_globe_overlay_stamp` is
        what the live page was last given, cleared on a real page load (a
        fresh page holds nothing) and on a fresh fetch.
        """
        if self._globe_when is not None:
            # The overlays are observations of NOW; the page on screen is
            # another hour. Live radar over a −24 h analysis is a lie told
            # in pixels, so a parked rail takes no bundle at all — ⦿ Now
            # re-arms it through the same push.
            return False
        owner = self._owner
        blob = getattr(owner, "globe_overlay_json", None) if owner else None
        blob = blob() if callable(blob) else blob
        if not blob:
            return False
        stamp = hash(blob)
        if not force and stamp == getattr(self, "_globe_overlay_stamp", None):
            return True
        if not self._run_js("window.FB_OVERLAY && window.FB_OVERLAY("
                            + blob + ");"):
            return False
        self._globe_overlay_stamp = stamp
        return True

    def _push_globe_overlay_layers(self):
        """The four switches as the viewer's layer flags. Pushed after the
        bundle, and again after every payload swap: the viewer keeps the
        bundle across a swap (the weather does not change because you
        changed level), but a page that has just LOADED starts with every
        overlay off and has to be told what the panel is asking for.

        Pushed SOFT (FB_LAYER's third argument): this re-arm fires on every
        bundle refresh and payload swap, and a rack choice made on the map
        since -- the outlook unticked, the watch boxes alone -- must not be
        argued with by a timer. A fresh page has no rack choices, so the
        soft push still arms it in full; the HARD pushes stay where a real
        gesture lives (_on_overlay_toggled). A parked time rail forces
        every layer OFF hard, whatever the switches or the rack say: the
        bundle the page may still hold is the sky of now, and the page
        under it is not."""
        parked = self._globe_when is not None
        wanted = () if parked else self.overlay_wanted()
        for key, layers in self.OVERLAY_LAYERS.items():
            on = "true" if key in wanted else "false"
            for layer in layers:
                self._run_js("window.FB_LAYER && window.FB_LAYER('%s', %s%s);"
                             % (layer, on, "" if parked else ", true"))

    def _push_globe_roads(self):
        """Tell the loaded viewer whether to draw the road net it ships.
        The switch is the panel's own Roads checkbox — the same one that
        decides whether a rendered chart gets roads; on the globe it costs
        a repaint instead of a model fetch, and the viewer holds it off
        until the zoom earns it either way."""
        on = "true" if self.roads.isChecked() else "false"
        self._run_js("window.FB_LAYER && window.FB_LAYER('roads', "
                     + on + ");")

    def _push_globe_switches(self):
        """Every live switch this panel holds over the loaded viewer, in one
        call — so a new one is wired at the two places state has to be
        pushed (a page arming, a payload swapped beneath it) by being added
        HERE, rather than by remembering both sites again."""
        self._push_globe_box()
        self._push_globe_pcp()
        self._push_globe_iso()
        self._push_globe_roads()
        self._push_globe_overlay()
        self._push_globe_overlay_layers()

    _DATA_TAG = '<script type="application/json" id="fb-data">'
    _TITLE_RE = re.compile(r"<title>.*?</title>", re.I | re.S)

    @classmethod
    def _split_baked(cls, html):
        """A baked page as (viewer, payload): everything that DRAWS, and the
        JSON blob it draws. Raises ValueError when the page carries no
        payload tag, which is the caller's cue that it cannot be swapped."""
        i = html.index(cls._DATA_TAG) + len(cls._DATA_TAG)
        j = html.index("</script>", i)
        return html[:i] + html[j:], html[i:j].strip()

    @classmethod
    def _viewer_hash(cls, viewer):
        """The signature of a viewer half, with its <title> blanked.

        fb_web_assets.bake stamps each product's own name into <title>
        ("FrostByte — Global 500 mb Relative Humidity"), so hashing the
        title made every product a different viewer: _swap_payload refused
        every product switch and the pane reloaded the whole 25-30 MB page
        each click, losing the camera. The title is data about the payload,
        not drawing code."""
        import hashlib
        viewer = cls._TITLE_RE.sub("<title></title>", viewer, count=1)
        return hashlib.blake2b(viewer.encode("utf-8", "replace"),
                               digest_size=16).hexdigest()

    @classmethod
    def _viewer_sig(cls, path):
        """Fingerprint of the VIEWER a built page carries — the file with its
        payload cut out, so two pages of the same vintage match however
        different their weather is (or whatever product their title names).
        None when the page cannot be read or has no payload tag."""
        try:
            with open(path, "r", encoding="utf-8") as fh:
                viewer, _blob = cls._split_baked(fh.read())
        except (OSError, ValueError):
            return None
        return cls._viewer_hash(viewer)

    def _swap_payload(self, path):
        """Hand a built page's payload to the ALREADY LOADED viewer via
        window.FB_LOAD instead of navigating to the file: the camera — pan,
        zoom, spin, which disc — survives the product switch, and an
        auto-refresh rebuild of the product on screen repaints without a
        flash. Returns False whenever the live-page road isn't open (first
        load, no WebEngine, a stub web view in tests, a malformed file),
        and the caller falls back to setUrl/reload.

        REFUSES a page built from a DIFFERENT VIEWER than the live one. A
        swap replaces the data and nothing else, so a page loaded before
        gui_web/meso_globe.html changed keeps drawing the old way forever
        while the numbers underneath it go on refreshing — and because the
        swap road is tried FIRST and wins whenever the page is live, no
        product switch ever navigates to collect the new viewer. That is how
        new station fields (ICAO / ceiling / visibility / flight category)
        stayed invisible for a whole session against freshly built pages
        that carried them: the pane had landed on a page baked before the
        viewer changed. Falling through to setUrl/reload here costs one page
        load, once, the first time a newer viewer shows up.

        REFUSES TO SWAP OUT OF THE SHIPPED SAMPLE, for the same kind of
        reason. The seed pages carry a deliberately shrunken relief
        (packaging/make_seed_globes.py), and a swap keeps the page's ground:
        the viewer decodes the relief once and never again, so the first
        live build poured into a seed page would wear the seed's coarse
        terrain for the rest of the session. One page load, once per first
        launch, brings the live page's full-resolution ground with it."""
        if not self._globe_web_ready or self._globe_web is None:
            return False
        seed = getattr(self._owner, "is_seed_globe", None)
        if callable(seed) and seed(self._globe_path) and not seed(path):
            return False
        page = getattr(self._globe_web, "page", None)
        page = page() if callable(page) else None
        run = getattr(page, "runJavaScript", None)
        if run is None:
            return False
        try:
            with open(path, "r", encoding="utf-8") as fh:
                viewer, blob = self._split_baked(fh.read())
        except (OSError, ValueError):
            return False
        # payload_json escapes </ so the first close tag above is the real
        # one, and the blob is a JS-legal object literal as it stands.
        if not blob.startswith("{"):
            return False
        if self._globe_sig is not None:
            if self._viewer_hash(viewer) != self._globe_sig:
                return False       # newer/older viewer — load it, don't swap
        try:
            run("window.FB_LOAD && window.FB_LOAD(" + blob + ");")
        except Exception:                                      # noqa: BLE001
            return False
        return True

    def _have_globe_page(self):
        """Is there a built globe page for the checked product -- or any at
        all -- already on disk? The same two lookups land_on_globe makes, so
        the two cannot disagree about whether there is anything to open."""
        owner = self._owner
        if owner is None:
            return False
        btn = self._checked()
        own = getattr(owner, "_mapwin_globe_product_path", lambda s: None)(
            getattr(btn, "subcommand", None))
        if own:
            return True
        return bool(getattr(owner, "_mapwin_globe_newest", lambda: None)())

    def land_on_globe(self):
        """The main view, at the door: the newest globe on disk, shown when
        the panel has nothing else up yet. Called during boot (behind the
        splash, so it is already loaded when the window opens) and again on
        first show; idempotent, and it never steals from a chart."""
        if self._globe_landed:
            return
        if self.stack.currentIndex() != 0:      # a chart is already up
            return
        # The checked parameter's OWN newest build first -- 300 mb Jet by
        # default, "where a synoptic look starts", which is what a person
        # opening the tab should be looking at. Only if that product has
        # never been built does the newest globe of any product stand in.
        btn = self._checked()
        own = getattr(self._owner, "_mapwin_globe_product_path",
                      lambda s: None)(getattr(btn, "subcommand", None))
        if own and self.show_globe(own):
            self._globe_landed = True
            return
        newest = getattr(self._owner, "_mapwin_globe_newest", lambda: None)()
        if newest and self.show_globe(newest):
            self._globe_landed = True

    def globe_ready(self):
        """True when the landing pane has a page up AT A SIZE — the boot
        window's wait condition, and why the tab is browsable the moment the
        splash goes.

        Both halves matter, and for the reasons StormGlobeWindow.globe_ready
        spells out. A QWebEngineView handed a URL and nothing else is a WHITE
        pane wearing the panel's chrome -- but a finished load is not enough
        either: a view that has never been laid out hands its page no size,
        the canvas comes out ONE PIXEL SQUARE, and loadFinished fires over
        that quite happily. Reasoning that "the payload is baked in, so a
        finished load IS a drawn map" is true of the document and false of
        the pixels, and it is how the splash used to close on a black globe.
        _layout_web_tabs gives this tab real geometry before the warm-up, so
        the width test is satisfied honestly rather than waited out -- but it
        is tested here too, because if that pass ever misses a tab (it matches
        on tab NAMES) this must not be able to claim it drew something.

        A panel that never landed — no WebEngine, nothing built yet — is
        ready by definition, and so is one whose view cannot report a load,
        or cannot say how wide it is: a boot must not wait on a page that
        will never come, or on an answer nothing will ever give."""
        if self._globe_pane is None or self._globe_web is None:
            return True
        if not self._globe_watches_load:
            return True
        try:
            if self._globe_web.width() <= 1:
                return False
        except (RuntimeError, AttributeError):
            return True              # cannot say; never stall a boot on that
        return bool(self._globe_up)

    def showEvent(self, ev):
        super().showEvent(ev)
        self.land_on_globe()

    def _keep_globe(self):
        """The embedded pane's save: same _keep_preview every kept file
        rides, same ✓ Saved state the globe window showed."""
        owner = self._owner
        if not self._globe_path or owner is None:
            return
        if self._globe_is_sample:
            self.status.setText(
                "This is the sample globe that ships with FrostByte — there "
                "is nothing of yours to save yet. The build that replaces it "
                "can be saved.")
            return
        if self._globe_saved:
            self.status.setText("🌐 This globe is already in your output "
                                "folder.")
            return
        try:
            kept = owner._keep_preview(self._globe_path)
        except OSError as e:
            self.status.setText(f"⚠ Could not save the globe: {e}")
            return
        if kept:
            self._set_globe_saved(True)
            self.status.setText(
                f"\U0001f310 Saved to {os.path.basename(os.path.dirname(kept))}/"
                f"{os.path.basename(kept)}.")
            self._bake_overlay_into(kept)

    def _bake_overlay_into(self, kept):
        """Fold the LIVE overlays into a globe that has just been saved.

        The kept file is a copy of the preview, and the preview holds no
        overlays by design -- they are pushed into the running page and
        never written to disk, so a 45-minute rebuild does not decide how
        old the satellite is. That is right for the file the app keeps
        reloading and wrong for the file you asked it to keep: a saved globe
        of a warned squall line that opens with no warnings on it is not the
        map that was saved.

        So the COPY, and only the copy, gets the bundle spliced into its
        payload, along with which layers were showing. Textual rather than
        parsed: the payload is a 25 MB JSON object and this needs to add one
        key to it, not read it. Best-effort throughout -- the save has
        already succeeded and been reported, and a page that could not be
        rewritten is still the map, minus its overlay.
        """
        owner = self._owner
        blob = getattr(owner, "globe_overlay_json", None) if owner else None
        blob = blob() if callable(blob) else blob
        if not blob or not self.overlay_wanted():
            return
        # WHICH LAYERS, from the page rather than from the panel. The rack
        # carries switches the panel does not have -- the field fill, the
        # road net -- and the saved file has to open the way the screen
        # looked, not the way the three panel checkboxes did.
        self._run_js("JSON.stringify(window.FB_LAYER ? window.FB_LAYER() : {})",
                     lambda ly: self._write_baked(kept, blob, ly))

    def _write_baked(self, kept, blob, layers_json):
        """Splice `blob` into the saved page's payload as its `overlays`
        key, with the layers that were showing beside it."""
        import json
        try:
            lyr = json.loads(layers_json or "{}") or {}
        except (TypeError, ValueError):
            lyr = {}
        on = sorted(k for k, v in lyr.items() if v is True)
        # The outlook DAY is a value, not a flag (`v is True` already leaves
        # it out of `on`), and a globe saved showing tomorrow's outlook must
        # not open showing today's -- so it rides the bundle by name.
        day = lyr.get("otlkday")
        day = int(day) if isinstance(day, (int, float)) and 1 <= day <= 3 \
            else None
        # The fill's weight, for the day's reason: a number among flags.
        # Only when it was thinned -- full weight is what a page opens at.
        fa = lyr.get("fillA")
        fa = float(fa) if isinstance(fa, (int, float)) and 0 < fa < 1 \
            else None
        body = blob.strip()
        if not (body.startswith("{") and body.endswith("}")):
            return
        inner = body[1:-1].strip()
        bundle = "{" + (inner + "," if inner else "") \
                 + '"on":' + json.dumps(on) \
                 + (',"otlkday":%d' % day if day else "") \
                 + (',"fillA":%g' % fa if fa is not None else "") + "}"
        try:
            with open(kept, "r", encoding="utf-8") as fh:
                html = fh.read()
            i = html.index(self._DATA_TAG) + len(self._DATA_TAG)
            j = html.index("</script>", i)
            data = html[i:j].strip()
            if not data.startswith("{"):
                return
            rest = data[1:].lstrip()
            # A payload with no other keys would take a trailing comma and
            # stop being JSON. It cannot happen on a real globe -- every
            # emit carries meta, theme and tiles -- and costs one branch to
            # be sure of.
            out = (html[:i] + '{"overlays":' + bundle
                   + ("," + rest if rest != "}" else "}") + html[j:])
            with open(kept, "w", encoding="utf-8") as fh:
                fh.write(out)
        except (OSError, ValueError):
            pass          # the save stands; only the overlay did not ride

    def _keep_globe_preview(self, label):
        """MINIMAL on the globe: the pane as a picture, into the preview
        scratch and onto the Preview deck — the same road the chart takes.

        Evan: a save from this tab has to show up on the Preview deck, and
        it has to go through the cache to get there. So this does NOT file
        the globe in the output tree; the deck's own 💾 Save is what does
        that, exactly as it does for a chart, and Mesoanalysis still grows
        no second "where do files go" decision. The pane's own 'Save to
        output folder' button is a different keep and still keeps the
        interactive HTML.

        The pixels come from the PAGE (fbExportPNG), not from grabbing the
        widget: a QWebEngineView renders through its own compositor, and a
        nested one grabs back blank white on at least one platform here.
        The page always knows its own canvas. An older globe on disk has
        no exporter, so the widget grab stays as the fallback -- checked
        for blankness, because a blank grab is not null, it is white."""
        web = self._globe_web
        keep = getattr(self._owner, "_keep_globe_capture", None)
        if web is None or not callable(keep):
            self.status.setText("⚠ No globe on screen to save.")
            return
        page = getattr(web, "page", None)
        page = page() if callable(page) else None
        run = getattr(page, "runJavaScript", None)
        if not callable(run):
            self._globe_captured(None, label)
            return
        self.status.setText("\U0001f4be Capturing the globe\u2026")
        # The BRANDED road first (Evan, 2026-09-06: the point-and-click
        # products wear the Minimal chart plate; the map keeps the globe
        # view). FB_PRINT hands over a chrome-free frame plus the ladder,
        # keys and theme; the launcher's composer dresses it. Either half
        # missing \u2014 an old page without the entry, a launcher without the
        # composer \u2014 and _globe_printed falls back to the raw road below.
        if callable(getattr(self._owner, "_keep_globe_print", None)):
            run("window.FB_PRINT ? window.FB_PRINT() : null",
                lambda text: self._globe_printed(text, label))
            return
        run("window.fbExportPNG ? window.fbExportPNG() : null",
            lambda url: self._globe_captured(url, label))

    def _globe_printed(self, text, label):
        """FB_PRINT answered (or did not). A parseable bundle goes to the
        launcher's composer \u2014 the Minimal chart plate around the frame the
        page handed over. Anything less falls back to the raw capture
        road, which composes nothing but always has pixels."""
        import json
        bundle = None
        if isinstance(text, str) and text:
            try:
                bundle = json.loads(text)
            except ValueError:
                bundle = None
        keep = getattr(self._owner, "_keep_globe_print", None)
        if isinstance(bundle, dict) and bundle.get("png") and callable(keep):
            path = keep(bundle, label, self._where())
            if path:
                self.status.setText(
                    f"\U0001f4f8 Sent to the Preview tab \u2014 {label}, in the "
                    f"Minimal plate")
                self._uncover_owner()
                return
        page = getattr(self._globe_web, "page", None) \
            if self._globe_web is not None else None
        page = page() if callable(page) else None
        run = getattr(page, "runJavaScript", None)
        if callable(run):
            try:
                run("window.fbExportPNG ? window.fbExportPNG() : null",
                    lambda url: self._globe_captured(url, label))
                return
            except Exception:                              # noqa: BLE001
                pass
        self._globe_captured(None, label)

    @staticmethod
    def _blank(pixmap):
        """Is this capture featureless? A compositor that declined to draw
        hands back a perfectly good pixmap full of one color, which would
        otherwise be saved and filed as a chart.

        Twinned as frostbyte_gui._blank_capture, which guards the Tropical
        tab's 📸 Screenshot: that module must build with this one missing,
        so neither can own the guard for both. Change one, change the
        other."""
        img = pixmap.toImage()
        if img.isNull():
            return True
        seen = set()
        for px in range(0, max(img.width(), 1), 29):
            for py in range(0, max(img.height(), 1), 29):
                seen.add(img.pixel(px, py))
                if len(seen) > 2:
                    return False
        return True

    def _globe_captured(self, data_url, label):
        """The page handed its pixels back (or did not, and the widget
        grab gets its turn). Runs from runJavaScript's callback, so every
        way out of it has to report -- there is no caller left to."""
        pm = None
        if isinstance(data_url, str) and "," in data_url:
            raw = QByteArray.fromBase64(
                data_url.split(",", 1)[1].encode("ascii"))
            got = QPixmap()
            if got.loadFromData(raw, "PNG") and not got.isNull():
                pm = got
        if pm is None and self._globe_web is not None:
            got = self._globe_web.grab()
            if got is not None and not got.isNull() and not self._blank(got):
                pm = got
        if pm is None:
            self.status.setText("⚠ Could not capture the globe — nothing "
                                "was saved.")
            return
        keep = getattr(self._owner, "_keep_globe_capture", None)
        path = keep(pm, label, self._where()) if callable(keep) else None
        if path:
            self.status.setText(f"\U0001f4be Sent to the Preview tab — {label}")
            self._uncover_owner()
        else:
            self.status.setText(f"⚠ Could not send {label} to the Preview tab.")

    def _showing_globe(self):
        """Is the globe pane the view on screen? A chart can sit painted
        underneath it (_paint keeps background renders below the hold), so
        "is there a figure" is not the same question and never was."""
        return (self._globe_pane is not None
                and self.stack.currentWidget() is self._globe_pane)

    def capture_view(self):
        """WYSIWYG print of the globe pane: exactly the pixels on screen —
        camera, layers, key and all — as a PNG onto the Preview deck.

        The right-click menu's 'Capture this view', and deliberately the
        SAME road 💾 Save-on-Minimal already takes (_keep_globe_preview):
        spun to a coast no regional product frames, this is how that view
        leaves the app, and it must not be a second save with its own
        rules. Returns False when the globe pane is not the view on screen
        — a chart pane has its own save and never needed this one."""
        if not self._showing_globe():
            self.status.setText(
                "⚠ The capture takes the globe pane, and a chart is up — "
                "\U0001f4be Save files a chart.")
            return False
        btn = self._checked()
        label = f"{btn.text()} — globe view" if btn is not None \
            else "Globe view"
        self._keep_globe_preview(label)
        return True

    def _set_globe_saved(self, saved, sample=False):
        """Whether the globe on screen is already in the output tree, and
        whether it is the shipped sample (not weather worth filing, and it
        lives outside the tree a save resolves against).

        The state is RECORDED even though this pane no longer builds its own
        keep button: the tab chrome's Save is the one road now, and it has to
        know what it is being asked to keep. When a button is here it reads
        Save, ✓ Saved, or the disabled sample line."""
        # A sample is never a saved product of yours: the caller works "saved"
        # out from "not in the preview scratch", which the shipped seed also
        # is not.
        self._globe_is_sample = bool(sample)
        self._globe_saved = bool(saved) and not self._globe_is_sample
        if self._globe_keep_btn is None:
            return
        if sample:
            self._globe_keep_btn.setText("Sample — nothing to save")
            self._globe_keep_btn.setToolTip(
                "This is the sample globe that ships with FrostByte. The "
                "current build that replaces it can be saved.")
            self._globe_keep_btn.setEnabled(False)
            return
        self._globe_keep_btn.setToolTip("")
        self._globe_keep_btn.setText(
            "✓ Saved" if saved else "\U0001f4be Save to output folder")
        self._globe_keep_btn.setEnabled(not saved)

    def _reopen_globe(self):
        """Bring the newest globe or stitch on disk back up, no rebuild.
        Holds no engine and touches no queue — it is a file open, so it
        needs none of the build's serialization guards. Embeds in the panel;
        the separate window is the no-WebEngine fallback."""
        newest = getattr(self._owner, "_mapwin_globe_newest", lambda: None)()
        if not newest:
            self.status.setText(
                "⚠ No global or stitched map on disk yet — \U0001f310 "
                "Refresh builds one.")
            return
        if not self.show_globe(newest):
            opener = getattr(self._owner, "_open_globe_window", None)
            if opener is not None:
                opener(newest)
        self.status.setText(
            f"\U0001f310 Reopened {os.path.basename(newest)}.")

    def _pump(self):
        """Start the next job if nothing is running."""
        self._update_queue_label()
        # The globe holds the same engine (see _build_global): one blend and
        # one chart render in flight would mutate weather_maps' globals under
        # each other. The queue is not dropped, only held -- the build's
        # done() pumps it again when it finishes.
        if getattr(self, "_globe_busy", False):
            return
        if self._active is not None or not self._queue:
            return
        key = self._queue.popleft()
        if key in self._cache:
            self._pump()
            return
        subcommand = key[2]
        cmd, why = self.build_command(subcommand)
        if cmd is None:
            # A refusal is a failed job, not a stop sign for the queue: the
            # wanted chart says why on the status line, a prefetch is
            # counted, and the next job still runs (see _failed).
            self._failed(key, why)
            return
        self._active = key
        self._update_queue_label()
        if key == self._want:
            self._bar_start(self._note_for(subcommand), cmd)
        elif self._want is not None and self._want not in self._cache:
            # A job that is not the one you are waiting for just took the
            # worker. Same story as a click landing mid-render: say what is in
            # front of you rather than showing a stalled bar.
            self._bar_waiting(self._note_for(self._want[2]))
        self._render(cmd,
                     lambda pages, k=key: self._done(k, pages),
                     self._on_log,
                     lambda msg, k=key: self._failed(k, msg))

    def _on_log(self, text):
        # Two streams down one pipe. PROGRESS lines drive the bar and the
        # detail label exactly as they always have; everything else is the
        # engine's narration and now goes to the log subrow (_build_log)
        # rather than only to the terminal FrostByte was launched from.
        for line in (text or "").splitlines():
            if not line.startswith("PROGRESS "):
                line = line.rstrip()
                if line:
                    self._log_write(line)
                continue
            bits = line.split(None, 2)
            if len(bits) < 2:
                continue
            if self._active != self._want:
                # Progress for a chart nobody asked to see. Its VALUE is not
                # ours to show -- 60% of a prefetch is not 60% of your wait --
                # but the sweep stays up so the pane reads as working.
                continue
            try:
                frac = max(0.0, min(1.0, float(bits[1])))
            except ValueError:
                continue
            self._bar_progress(frac)
            if len(bits) == 3:
                self.detail.setText(f"{int(frac * 100)}%  \u00b7  {bits[2]}")

    def _bar_busy(self):
        """Indeterminate sweep: something is happening, nobody can say how far.

        Qt reads range (0, 0) as busy. Used before the engine's first PROGRESS
        line, and for the whole time you are waiting behind a render that is
        not yours -- both are stretches where the honest answer is "working",
        and a determinate bar can only answer that with a 0 that looks broken.
        """
        self.bar.setRange(0, 0)
        self.bar.setVisible(True)

    def _bar_progress(self, frac):
        """Real progress, from the engine's own PROGRESS stream."""
        if self.bar.maximum() == 0:          # leaving the busy sweep
            self.bar.setRange(0, 1000)
        self.bar.setVisible(True)
        self.bar.setValue(int(max(0.0, min(1.0, frac)) * 1000))

    def _bar_waiting(self, wanted_note):
        """You asked for a chart while another render was already in flight.

        A render cannot be cancelled mid-flight, so the chart you clicked
        waits -- and the bar used to wait with it, parked at 0, taking no
        progress lines (those belong to the OTHER job and _on_log drops them).
        A dead trough for the length of a chart you are not even looking at,
        which is indistinguishable from a hang. Sweep, and say what for."""
        if self._active is None:
            return
        self._bar_busy()
        self.status.setText(
            f"Waiting for {self._note_for(self._active[2])} to finish \u2026")
        self.detail.setText(f"then {wanted_note}")

    def _bar_start(self, note, cmd=None):
        """Show the bar at zero for a render that has just been dispatched.

        Deliberately shown BEFORE the engine says anything. The first PROGRESS
        line can be twenty seconds in -- a model fetch happens before there is
        anything to report -- and an empty pane for those twenty seconds is
        exactly the frozen look the bar exists to remove.

        Two lines, the way the boot window does it. The STATUS line says what
        is being drawn and stays put for the whole render; the DETAIL line
        carries the engine's running commentary and changes constantly. Putting
        both on one label meant the first PROGRESS line erased the answer to
        "what am I even waiting for".
        """
        self._bar_busy()
        self.status.setText(f"Drawing {note} \u2026")
        self.detail.setText(self._sources_for(cmd))

    def _sources_for(self, cmd):
        """The engine and the arguments actually in flight, named -- the same
        idea as the boot window's detail line, so a long wait says which model
        and which box it is waiting on rather than just spinning."""
        if not cmd:
            return ""
        bits = [os.path.basename(cmd[0])]
        args = list(cmd[1:])
        if args:
            bits.append(args[0])                      # the subcommand
        for flag in ("--model", "--sector", "--domain", "--fhr"):
            if flag in args:
                bits.append(f"{flag.lstrip('-')} {args[args.index(flag) + 1]}")
        if "--roads" in args:
            bits.append("roads")
        return "  \u00b7  ".join(bits)

    def _bar_stop(self):
        self.bar.setVisible(False)
        self.bar.setRange(0, 1000)
        self.bar.setValue(0)
        self.detail.setText("")

    def _mark_warm(self, key):
        if self._warm_key is not None and key == self._warm_key:
            self._warm_done = True

    def _note_for(self, subcommand):
        for btns in self.buttons.values():
            for b in btns:
                if b.subcommand == subcommand:
                    return f"{b.text()} \u2014 {self._where()}"
        return self._where()

    def _done(self, key, pages):
        self._active = None
        self._mark_warm(key)
        if key == self._want:
            self._bar_stop()
        if pages:
            self._store(key, pages[0])
            if key == self._want:
                self._paint(pages[0])
                self.status.setText(f"{pages[0].title or 'Chart'}")
        elif key == self._want:
            self.status.setText(
                "⚠ That parameter doesn't draw its own figure — it fetches a "
                "finished chart. Run it from the Products view instead.")
        if key == self._want:
            # The wait is OVER, however it ended. Leaving _want set meant the
            # next queued job saw an outstanding request it could never
            # satisfy and put the bar back up as "waiting for ..." over a
            # status line that had just explained what went wrong.
            self._want = None
        self._pump()

    def _failed(self, key, msg):
        """A render gave up.

        A failure on the chart you are LOOKING at says so in the status line,
        as it always did. A failure on a PREFETCHED one used to say nothing
        anywhere -- no status, no log -- which is invisible once and
        indistinguishable from "prefetch is broken" when a whole category goes
        down together. They are counted, logged and shown by the queue depth.
        """
        self._active = None
        self._mark_warm(key)
        tail = str(msg).strip().splitlines()
        said = tail[-1][:300] if tail else 'render failed'
        if key == self._want:
            self._bar_stop()
            self.status.setText(f"⚠ {said}")
            self._want = None          # the wait ended, badly. See _done.
        else:
            self._failures.append((key, said))
            logging.warning("mesoanalysis prefetch failed for %s: %s",
                            self._label_for_key(key), said)
        self._update_queue_label()
        self._pump()

    @staticmethod
    def _label_for_key(key):
        """A queued chart, named the way a person would name it."""
        return f"{key[2]} analysis ({key[1]})"

    # -- cache ------------------------------------------------------------
    def _store(self, key, page):
        """Cache a drawn figure, evicting the least recently used.

        Evicted figures are CLOSED, not merely dropped. A matplotlib Figure
        holds a canvas (~8 MB at this size) and pyplot keeps its own reference,
        so dropping ours frees nothing at all -- the cap would be a comment
        rather than a budget."""
        self._cache[key] = page
        self._cache.move_to_end(key)
        while len(self._cache) > CACHE_MAX:
            _old, victim = self._cache.popitem(last=False)
            if victim is getattr(self._page_widget, "_fb_page", None):
                continue                       # never close what is on screen
            try:
                import matplotlib.pyplot as plt
                plt.close(victim.fig)
            except Exception:
                pass

    # -- what the mouse does on the chart ---------------------------------
    def _on_map_click(self, lon, lat):
        """A click that did not travel -- right button or left: offer the point
        products there.

        Reuses the launcher's own menu -- GEFS plume, forecast meteogram, river
        gauge, briefing, sounding, watch, copy -- so a point picked here behaves
        exactly like a point picked on the Preview tab, rather than being a
        second, subtly different way to ask the same question."""
        menu = getattr(self._owner, "_show_point_inspect_menu", None)
        if callable(menu):
            menu(lat, lon)

    def _save_current(self):
        """Keep what is on screen, in the minimal look. Always.

        It hands the on-screen figure to the Preview deck's scratch, reusing
        the launcher's own keep-a-preview machinery via the owner, the same
        way _on_map_click reuses its point-inspect menu -- so a chart saved
        from here is indistinguishable downstream from one a launcher run
        produced: same scratch, same deck, same Save button.

        THERE IS NO BROADCAST BRANCH here any more. This button used to read
        a Saved-look dropdown on the bar and, on "Broadcast (TV)", queue the
        chart as a fresh launcher job instead -- the plate, watermark and
        layout all happen at draw time, so an honest broadcast copy is a
        re-render, not a restyle. That re-render is exactly a Products-page
        Generate, which is where the choice belongs (Evan, 2026-09-19); the
        dropdown came off this bar and this path went with it.

        THE GLOBE is this panel's main view, and an analysis click routes
        there instead of drawing a chart (_globe_click returns before
        _show), so there is normally NO figure behind it -- this used to
        read `page is None` and return, silently, which made the button
        dead in the mode the panel opens in. Save saves WHAT IS ON SCREEN:
        the globe when the globe is up, through the same _keep_globe its
        own chrome button uses, so either button leaves the same file and
        the same "✓ Saved" state. Every remaining way out says why."""
        page = getattr(self._page_widget, "_fb_page", None)
        btn = self._checked()
        label = (btn.text() if btn is not None
                 else (page.title if page is not None else "this view"))
        if self._showing_globe():
            self._keep_globe_preview(label)
            return
        if page is None:
            self.status.setText(
                "⚠ Nothing to save yet — click a parameter to put its globe "
                "on screen. Charts are made on the Products page "
                "(\U0001f5fa Chart in Products).")
            return
        keep = getattr(self._owner, "_keep_mesoanalysis_preview", None)
        if not callable(keep):
            self.status.setText("⚠ No Preview tab to save into.")
            return
        path = keep(page.fig, label, self._where())
        if path:
            self.status.setText(f"\U0001f4be Sent to the Preview tab — {label}")
            self._uncover_owner()
        else:
            self.status.setText(f"⚠ Could not send {label} to the Preview tab.")

    def _on_map_readout(self, text):
        self._sync_fit_btn()
        """Live lat/lon (and the field value where an artist can report one)
        as the cursor moves. Parked on the right of the status bar so it never
        fights with the render/queue messages on the left."""
        self.readout.setText(text or "")

    def _paint(self, page):
        """Swap the figure on screen, deleting the widget it replaces.

        The old PageView owns a live canvas with a hover handler bound to it;
        leaving it parked on the stack leaks one canvas plus its event
        connections for every click."""
        old = self._page_widget
        self._page_widget = PageView(page, on_pick=self._on_map_click,
                                     on_readout=self._on_map_readout)
        self._page_widget._fb_page = page      # so _store knows what is visible
        self.stack.addWidget(self._page_widget)
        # A background paint — the warm chart, a prefetch, a queued fan
        # frame — must not yank the globe. Only a fresh deliberate chart ask
        # (parameter click, ▶) clears the hold; anything that lands while
        # the hold is up paints UNDERNEATH the main view.
        if (not self._globe_hold or self._globe_pane is None
                or self.stack.currentWidget() is not self._globe_pane):
            self.stack.setCurrentWidget(self._page_widget)
        self._sync_fit_btn()
        if old is not None:
            self.stack.removeWidget(old)
            old.setParent(None)
            old.deleteLater()


    def warm_start(self):
        """Draw the default chart once, without arming prefetch.

        The tab used to open on "Pick a parameter above." -- a correct
        instruction and a useless first screen, since the answer is always the
        same: the CONUS 300 mb jet, which is where a synoptic look starts. So
        it draws itself.

        Deliberately NOT the same thing as a click. It bypasses the
        _user_clicked gate to render this ONE chart, and leaves the gate shut,
        so opening the app does not also start pulling the other twenty-two
        Upper Air fields off THREDDS. The first real click arms prefetch.

        Safe to call twice: the second call finds the chart in the cache and
        paints it without touching the network.
        """
        btn = self._checked()
        if btn is None or self._active is not None:
            return
        # Globe-first boot: on Global the opening view is the GLOBE, not a
        # pre-rendered PlateCarree chart -- rendering one behind the landing
        # pane would hold the render queue for minutes against the user's
        # first real ask. land_on_globe is what actually opens it (at boot,
        # behind the splash, and again on first show); this only declines to
        # draw a chart nobody asked for. Landing from HERE as well was a
        # second navigation racing the first, and the pane came up white.
        #
        # ONLY IF THERE IS A GLOBE TO DEFER TO. On a first launch there is no
        # built page anywhere -- a fresh install's output tree has no globe/
        # folder at all -- so this returned, land_on_globe found nothing to
        # open, and NEITHER path drew anything: the splash closed onto a
        # static "Drawing the CONUS 300 mb jet…" label over an empty pane,
        # for the several minutes the first blend takes. Neither half fell
        # back to the other, which is the whole bug. When no page exists the
        # chart is what there is, so draw it.
        if self._region() == "Global" and self._have_globe_page():
            self._warm_done = True
            return
        self._warm_key = self.key_for(btn.subcommand)
        self._warm_done = False
        self._show(btn)
        if self._active is None and self._warm_key in self._cache:
            self._warm_done = True         # already drawn; nothing to wait on

    def warm_landed(self):
        """True once the opening chart has been drawn, or has failed trying.

        Goes true on FAILURE as well as success: "still working" and "gave up"
        are different states, and anything reading this to decide whether to
        keep showing a wait must not be told to wait forever by a dead
        upstream.

        The boot window USED to block on this. It no longer does -- the wait
        moved inside the app (see prewarm_imagery in frostbyte_gui) -- so
        nothing in the launcher depends on it today. It is kept because it is
        the honest answer to "is the opening chart finished", which is the
        question any in-app indicator on this panel has to ask.
        """
        return bool(getattr(self, '_warm_done', False))

    # -- fit, and folding the controls away --------------------------------
    def _map_axes(self):
        page = getattr(self._page_widget, "_fb_page", None)
        return list(_iter_geoaxes(page)) if page is not None else []

    def fit_view(self):
        """Put every map axes on the page back to its drawn framing."""
        moved = False
        for ax in self._map_axes():
            moved = fit_map(ax) or moved
        self._sync_fit_btn()
        return moved

    def _sync_fit_btn(self):
        """Gray the button while there is nothing to undo. Cheap enough to run
        on every mouse move -- it is two tuple comparisons per axes."""
        axes = self._map_axes()
        self.fit_btn.setEnabled(bool(axes) and
                                any(not is_fitted(a) for a in axes))

    def toggle_controls(self):
        """Fold the parameter tabs away, or bring them back.

        The tabs are five rows of buttons -- on a laptop that is a third of the
        pane spent on a menu you are not currently using. The SECTOR STRIP
        stays visible either way: where and when are things you change while
        reading, and hiding them would mean unfolding to do it.
        """
        # isHidden(), not isVisible(). A widget whose window is not on screen
        # yet reports isVisible() False even though nothing hid it, so toggling
        # on that reads "already hidden" and shows it again -- the button does
        # nothing on the first press.
        show = self.tabs.isHidden()
        self.tabs.setVisible(show)
        picker = getattr(self, "_cat_picker", None)
        if picker is not None:
            picker.setVisible(show)
        self.collapse_btn.setText("\u25b4 Hide controls" if show
                                  else "\u25be Show controls")

    # -- pop out / put back -----------------------------------------------
    # The panel is reparented, not rebuilt. Its cache, its queue and the chart
    # currently on screen all survive the trip in both directions, because they
    # are state on THIS object and this object never goes away.
    @property
    def popped_out(self):
        return self._home is not None

    def toggle_popout(self):
        self.put_back() if self.popped_out else self.pop_out()

    def pop_out(self):
        """Become a top-level window, leaving a placeholder in the tab."""
        if self.popped_out:
            return
        lay = self.parentWidget().layout() if self.parentWidget() else None
        idx = lay.indexOf(self) if lay is not None else -1
        if lay is None or idx < 0:
            return
        self._home = (lay, idx, lay.stretch(idx))
        stub = QLabel("This panel is open in its own window.\n"
                      "Close that window, or press \u29c9 Put back, to return it here.")
        stub.setAlignment(Qt.AlignmentFlag.AlignCenter)
        stub.setObjectName("Muted")
        self._stub = stub
        lay.removeWidget(self)
        lay.insertWidget(idx, stub, self._home[2])

        self.setParent(self._owner, Qt.WindowType.Window)
        self.setWindowTitle("FrostByte \u2014 Mesoanalysis")
        # Minimize and maximize in the system title bar. Not automatic: a plain
        # Qt.Window gets a close button and nothing else on most window
        # managers, which would leave a full-screen chart resizable only by
        # dragging a corner and impossible to park on the taskbar. Naming all
        # three hints explicitly is what makes the request stick.
        self.setWindowFlags(Qt.WindowType.Window
                            | Qt.WindowType.WindowMinimizeButtonHint
                            | Qt.WindowType.WindowMaximizeButtonHint
                            | Qt.WindowType.WindowCloseButtonHint)
        if self._geo is not None:
            self.setGeometry(self._geo)
        else:
            self.resize(1400, 950)
        self.popout_btn.setText("\u29c9 Put back")
        # Opens straight on the chart -- CONUS by construction the first
        # time (REGIONS' own first entry), whatever you were last viewing
        # every other time, since pop_out()/put_back() reparent this same
        # widget rather than rebuilding it. The \ud83d\uddfa button reaches the map on
        # demand; it does not gate getting here.
        self.show()
        self.raise_()
        self.activateWindow()

    def put_back(self):
        """Return to the tab we came from."""
        if not self.popped_out:
            return
        lay, idx, stretch = self._home
        self._geo = self.geometry()        # remembered for the next pop-out
        self._home = None
        stub, self._stub = self._stub, None
        if stub is not None:
            lay.removeWidget(stub)
            stub.setParent(None)
            stub.deleteLater()
        self.setWindowFlags(Qt.WindowType.Widget)
        # Land back on the tab showing the panel, never the map -- closing
        # the window before picking anything (see closeEvent) must not leave
        # the tab stuck on the landing screen.
        self._hide_landing()
        lay.insertWidget(idx, self, stretch)
        self.popout_btn.setText("\u29c9 Enlarge")
        self.show()

    def _uncover_owner(self):
        """After a save lands on the Preview tab: step aside so the launcher,
        where that tab lives, is in front of the reader.

        The enlarged window is a child of the launcher, so it stays above it
        whatever the launcher raises -- a save from here docked on Preview
        and raised the tab behind it, out of sight. When this window covers
        the launcher's middle it is minimized (geometry kept, one click on
        the taskbar restores it); one on another monitor is left alone.
        frostbyte_gui.PopsOut.uncover_owner is the same step for the other
        globes -- repeated here, not imported, because this module never
        imports the launcher."""
        if not self.popped_out:
            return
        owner = self._owner
        top = owner.window() if isinstance(owner, QWidget) else None
        if top is None or top is self:
            return
        if self.isVisible() and not self.isMinimized() \
                and self.frameGeometry().contains(
                    top.frameGeometry().center()):
            self.showMinimized()
        if top.isMinimized():
            top.showNormal()
        top.raise_()
        top.activateWindow()

    def closeEvent(self, ev):
        """Closing the popped-out window puts the panel back rather than
        destroying it -- the cache and the queue live on this widget, and a
        window close is 'I am done with the big view', not 'throw away the
        twelve charts I just drew'."""
        if self.popped_out:
            ev.ignore()
            self.put_back()
            return
        super().closeEvent(ev)
