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
As of 2026-09-15, all of it. A parameter click lands on the earth on BOTH
tabs, the Forecast tab's F-hr aims the same time rail the globe already had,
and nothing swaps a flat PlateCarree chart in over the top. The flat chart is
not gone -- it is MADE, on the Products page, and \U0001f5fa Chart in Products
is the door: it arms that page's row on exactly what is on screen here and
raises it, one press of Generate away. Evan: "keep the globe in the GUI view
here... the image will be produced in the products tab instead of the browse
tab." The chart machinery below (the cache, the serial queue, build_command)
is untouched and still serves \U0001f39e Save loop and any host with no
Products page behind it; what changed is that no BROWSING gesture reaches it.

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

import logging
import os
import re
import sys
from collections import OrderedDict, deque
from datetime import datetime, timedelta, timezone

os.environ.setdefault("QT_API", "pyqt6")

from PyQt6.QtCore import Qt, QTimer, QUrl, QByteArray
from PyQt6.QtGui import QPixmap
from PyQt6.QtWidgets import (QWidget, QVBoxLayout, QHBoxLayout, QGridLayout,
                             QLabel, QPushButton, QComboBox, QLineEdit,
                             QTabWidget, QTabBar, QStackedWidget, QSizePolicy,
                             QCheckBox, QFrame, QProgressBar, QSlider,
                             QPlainTextEdit, QScrollArea)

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
        ("2 m Relative Humidity",          "surfrh",    "any"),
        ("2 m Dewpoint",                   "surfdew",   "any"),
        ("Precipitable Water",             "pwat",      "any"),
        ("1000-500 mb Thickness",          "thickness", "any"),
    ]),
    ("Upper Air", [
        ("925 mb RH",                      "rh925",     "any"),
        ("925 mb Wind",                    "wind925",   "rap"),
        ("925 mb Dewpoint",                "dew925",    "rap"),
        ("925 mb Temp Adv",                "tAdv925",   "rap"),
        ("925 mb Moisture Adv",            "mAdv925",   "rap"),
        ("850 mb Temperature",             "temp850",   "any"),
        ("850 mb Theta-E",                 "thetae850", "rap"),
        ("850 mb Dewpoint",                "dew850",    "any"),
        ("850 mb Wind",                    "wind850",   "any"),
        ("850 mb RH",                      "rh850",     "any"),
        ("850 mb Moisture Adv",            "mAdv850",   "any"),
        ("850 mb Temp Adv",                "tAdv850",   "any"),
        ("700 mb Temperature",             "temp700",   "any"),
        ("700 mb Theta-E",                 "thetae700", "rap"),
        ("700 mb RH",                      "rh700",     "any"),
        ("700 mb Frontogenesis",           "fronto700", "any"),
        ("500 mb Temperature",             "temp500",   "any"),
        ("500 mb Wind",                    "wind500",   "any"),
        ("500 mb Vorticity",               "vort500",   "any"),
        ("500 mb Vort / WV",               "500wv",     "any"),
        ("500 mb RH",                      "rh500",     "any"),
        ("300 mb Jet",                     "wind300",   "any"),
        ("300 mb Divergence",              "divcon300", "any"),
        ("300 mb RH",                      "rh300",     "any"),
        ("200 mb Jet",                     "wind200",   "any"),
    ]),
    ("Thermodynamics", [
        ("SB CAPE",                        "sbcape",    "any"),
        ("ML CAPE",                        "mlcape",    "any"),
        ("MU CAPE",                        "mucape",    "any"),
        ("0-3 km CAPE",                    "cape3",     "any"),
        ("Normalized CAPE",                "ncape",     "any"),
        ("Downdraft CAPE",                 "dcape",     "any"),
        ("MU Lifted Index",                "muli",      "any"),
        ("Tropo Ducting",                  "tropo",     "any"),
    ]),
    ("Wind Shear", [
        ("Effective Bulk Shear",           "eshear",    "rap"),
        ("Sfc-1 km Shear",                 "shear1",    "rap"),
        ("Sfc-3 km Shear",                 "shear3",    "rap"),
        ("Sfc-6 km Shear",                 "shear6",    "rap"),
        ("Sfc-8 km Shear",                 "shear8",    "rap"),
    ]),
    ("Composite Indices", [
        ("Supercell Composite (RM)",       "scp",       "any"),
        ("Supercell Composite (LM)",       "scplm",     "any"),
        ("Sig Tornado (Eff)",              "sigtor",    "any"),
        ("Sig Tornado (Fixed)",            "sigtorf",   "any"),
        ("MU CAPE / Eff Shear",            "mueshear",  "any"),
        ("ML CAPE / Eff Shear",            "mleshear",  "any"),
        ("SB CAPE / 0-6 km Shear",         "sbshear",   "any"),
    ]),
]

# The third field above is which engine can draw it: "any" runs everywhere,
# "rap" is CONUS-only. weather_maps computes the shear ladder off RAP's native
# levels and the 925 mb suite off a level GFS carries too coarsely to plot at
# this scale, so on a GFS sector those buttons are disabled rather than hidden
# -- a button that vanishes reads as a bug, one that greys out reads as a fact
# about the data, and the tooltip says which.

# Where the window opens. 300 mb is where a synoptic look starts: the jet tells
# you where the weather is going to be before any surface field does.
DEFAULT_CATEGORY = "Upper Air"
DEFAULT_PARAM = "300 mb Jet"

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
    ("CONUS",                    "rap", None),
    ("SPC: Pacific Northwest",   "rap", "nw"),
    ("SPC: Southwest",           "rap", "sw"),
    ("SPC: Great Basin",         "rap", "gb"),
    ("SPC: Northern Plains",     "rap", "nplains"),
    ("SPC: Central Plains",      "rap", "cplains"),
    ("SPC: Southern Plains",     "rap", "splains"),
    ("SPC: Midwest",             "rap", "mw"),
    ("SPC: Great Lakes",         "rap", "gl"),
    ("SPC: Northeast",           "rap", "ne"),
    ("SPC: East Central",        "rap", "ec"),
    ("SPC: Southeast",           "rap", "se"),
    ("Hawaii",                   "gfs", "hawaii"),
    ("Alaska",                   "gfs", "alaska"),
    ("Puerto Rico & Caribbean",  "gfs", "prcarib"),
    ("United States Overview",   "gfs", "us"),
]

# label -> (analysis script key, forecast script key, domain flag, domains).
# Analysis and forecast are the same subcommand at a different --fhr for every
# region EXCEPT the US: there the analysis engine is RAP (weather_maps.py) and
# the forecast engine is a model run (forecast_maps.py), so they are different
# scripts. Every OCONUS adapter IS its own forecast engine.
REGIONS = OrderedDict([
    ("United States",   ("conus_maps",      "fcst_maps",       None, None)),
    ("Atlantic",        ("atl_maps",        "atl_maps",        None, None)),
    ("East Pacific",    ("epac_maps",       "epac_maps",       None, None)),
    ("Central Pacific", ("cpac_maps",       "cpac_maps",       None, None)),
    ("Europe",          ("eu_maps",         "eu_maps",         None, None)),
    ("Middle East",     ("mideast_maps",    "mideast_maps",    None, None)),
    ("West Pacific",    ("wpac_maps",       "wpac_maps",       None, None)),
    ("Australia",       ("au_maps",         "au_maps",         "--domain",
                         ["AU", "SY", "ME", "BN", "AD", "PH", "DN", "R"])),
    ("Arctic",          ("arctic_maps",     "arctic_maps",     "--domain",
                         ["GR", "GS", "BK", "LP", "CH", "BF", "CA"])),
    ("Antarctica",      ("antarctica_maps", "antarctica_maps", "--domain",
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
    # 'global' sector unclamps the fetch box (see US_SECTORS there). Analysis
    # and forecast are the same script at a different --fhr, like every
    # OCONUS adapter.
    ("Global",          ("us_maps",         "us_maps",         "--sector",
                         "global")),
])

# The one region whose renders are minutes rather than seconds, named once so
# the places that have to treat it differently (prefetch, above all) say WHY
# rather than testing a string literal in three files.
GLOBAL_REGION = "Global"

# The two looks a SAVED chart can have: the broadcast banner/watermark plate
# every saved product historically carried, or the slim minimal header the
# in-app charts draw (fb_banner.LITE). (label, value) pairs — the value is the
# config token and the FB_LITE decision, the label is what the combo shows.
# frostbyte_gui carries a matching pair for the Products page's combo (it must
# build even when this module fails to import); the two sync BY VALUE, so a
# label edit there is cosmetic, not breaking.
SAVED_LOOKS = (("Broadcast (TV)", "tv"), ("Minimal", "minimal"))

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

# The panel's two modes, and the one difference between them: ANALYSIS asks no
# question about time, FORECAST asks the two it has to (which hour, which
# model). They are tabs rather than a mode switch because they are two ways of
# working, not two settings -- you are either reading what is happening now or
# reading what a run says happens later, and the analysis tab is the one that
# has to stay uncluttered because it is the one you leave open.
#
# ONE panel drives both. Two panels would mean two render queues, and the
# adapters re-point weather_maps by mutating its module globals -- two renders
# in flight stomp each other's EXTENT and fetchers and draw two wrong charts,
# silently. Same reason the queue inside one panel is strictly serial.
MODE_ANALYSIS, MODE_FORECAST = 0, 1

# CONUS forecast models and the horizon each actually runs to. Asking HRRR for
# F+120 fails a minute later, so the F-hr box refuses before launching.
#
# HRRR's 48 is the SYNOPTIC cycles only: the off-hour runs stop at F18, which
# forecast_maps enforces per-cycle in _cycle_max_fhr. This table is the
# coarse "is that hour conceivable" gate in front of it, not a second copy of
# that rule.
FCST_BLEND = "FrostByte Blend"

FCST_MODELS = OrderedDict([(FCST_BLEND, 384), ("GFS", 384), ("NAM", 84),
                           ("NAM 3km", 60), ("HRRR", 48), ("ECMWF", 360)])
FCST_MODEL_ARG = {"GFS": "gfs", "NAM": "nam", "NAM 3km": "nam3k",
                  "HRRR": "hrrr", "ECMWF": "ecmwf"}

# The blend's own rule, and the reason it is an ENTRY IN THE LIST rather than
# something build_command decides quietly: picking a model for you is a
# forecasting decision, and a forecasting decision belongs on the picker where
# you can see it and overrule it.
#
# What it does is the analysis blend's shape carried forward. The analysis is a
# base plus a higher-res tier (RAP + the NAM 3 km nest natively, GFS + ICON
# through the adapters), and forecast_maps builds the same mixture -- it
# patches wm.fetch_upper_air_model and then calls the same
# wm.blend_upper_air_models -- so --model names the BASE the mixture rides on.
# This entry chooses that base by LEAD instead of making you choose one base
# for every hour:
#
#   * high-res near, global far;
#   * the boundary is what HRRR actually posts. EVERY cycle runs to F18; only
#     the synoptic 00/06/12/18Z cycles extend to F48 (forecast_maps states this
#     per-cycle in _cycle_max_fhr). Off-synoptic, a lead past 18 takes the
#     global rather than asking HRRR for an hour it never wrote.
# How far out the forecast tab's time bar scrolls, in hours. The F-hr box
# still takes any lead the model posts -- the bar is for SCROLLING through the
# next day, which is the thing you do by feel, not for typing F+120.
SCRUB_HOURS = 24

# The forecast bar's player -- the Satellite & Radar tab's COD-style control
# set (sector_map.MapPlayerControls), re-expressed over the hour fan. Same
# glyphs, same speeds, same stride ladder, so a hand that knows the satellite
# bar already knows this one. Not the class itself: that bar owns a second
# scrubber and a frame-depth combo, and here the time bar IS the scrubber and
# the bar's 25 hours ARE the depth -- importing it would mean hiding half of
# it, and fb_mapwin taking a sector_map import for two tuples.
#
# Speeds are (timer interval ms, label); the label is what cycles on the
# button. The saved loop's MP4 encodes at the same rate (see _loop_fps): the
# loop you watched is the loop you filed.
LOOP_SPEEDS = ((1000, "1x"), (500, "2x"), (250, "4x"), (125, "8x"))
# Stride is HOURS PER STEP over the bar: "all" plays every hour, "6n" plays
# the synoptic ladder (F000, F006, F012, F018, F024). Same labels as the
# satellite bar's frame-interval combo, because it is the same idea.
LOOP_STRIDES = (("all", 1), ("2n", 2), ("4n", 4), ("6n", 6), ("12n", 12))

# The GLOBE's time rail: browse the model past and future without leaving
# the data view. HOURLY steps (Evan, 2026-09-06: "finer stepping with
# hourly frames") — the on-3-hour rungs ride the Best series as ever, and
# the hours between ride fb_meso_global's NOMADS hourly road; the parcel/
# composite products alone keep the 3-hour ladder (hour_served says so
# before a build is ever spawned). Still buttons, not a slider: each
# position is a full globe build (minutes in a subprocess, warmed by the
# rota) rather than a chart already in the fan — a free-sliding scrubber
# over that cost would be a trap dressed as a control. The limits are
# fb_meso_global's own (the UCAR archive depth and the GFS horizon), read
# live where possible; these are the fallbacks.
GLOBE_TIME_STEP_H = 1
GLOBE_TIME_JUMP_H = 24
GLOBE_TIME_PAST_H = 72
GLOBE_TIME_FUTURE_H = 384

# The rail's ▶: loop playback across the BUILT frames — the forecast bar's
# hour-fan player re-expressed over globe pages, so a hand that knows that
# bar (or the satellite one) already knows this. Same consumer contract,
# stated there and kept here: playing flips through what is on disk and
# holds at gaps while the background rota fills them; it never launches a
# build itself. While ▶ runs, globe_frames_wanted widens from the parked
# hour's two neighbors to every missing rung of the LOOP WINDOW — a day
# either side of now, the SPC-style sweep (yesterday's analyses into
# tomorrow's forecast) — nearest hours first, so the loop grows from the
# middle out. The speed ladder stops at 4x where the chart fan runs to 8x:
# a fan flip blits a cached pixmap, a globe flip ships a whole payload
# into the live page through FB_LOAD, and asking for that eight times a
# second is asking the pane to fall behind its own timer.
GLOBE_LOOP_SPEEDS = ((1200, "1x"), (600, "2x"), (300, "4x"))

# THE MODEL MENU, College of DuPage style: the models the GLOBE can actually
# post, one full-width row each with what it posts beside it, rather than a
# 90px combo. (row label, the value _globe_model carries, the note).
#
# Three and not six on purpose. These are the solutions fb_meso_global files
# frames for; NAM, NAM 3 km and HRRR are CHART models, and they are offered
# — all six of them, COD's own way — on the Products page, which is where a
# chart is made. Evan, 2026-09-15: "blend them in the globe view, then offer
# all six separately in the products tab like college of dupage does."
GLOBE_MODELS = (
    ("FrostByte Blend", "blend", "tiers + obs"),
    ("GFS",             "gfs",   "hourly · F384"),
    ("ECMWF",           "ecmwf", "3-hourly · 00/12Z"),
)
GLOBE_LOOP_BACK_H = 24
GLOBE_LOOP_FWD_H = 24

FCST_BLEND_NEAR = "hrrr"
FCST_BLEND_FAR = "gfs"
HRRR_HOURLY_MAX = 18      # every HRRR cycle posts at least this far
HRRR_SYNOPTIC_MAX = 48    # 00/06/12/18Z go this far
HRRR_LATENCY_H = 2        # assume the newest posted cycle is this old. Erring
                          # LATE only ever falls back to the global, which
                          # draws; erring early asks for an hour that is not
                          # there.


def blend_base_for(lead, now=None):
    """Which model the blend is based on at `lead` hours out. See FCST_BLEND.

    The active cycle is estimated off the clock rather than asked for: this
    runs once per chart request and a network round trip per argv would be
    absurd. HRRR posts hourly, so the newest cycle is synoptic one hour in six;
    outside that window a lead past F18 uses the global.
    """
    if lead <= HRRR_HOURLY_MAX:
        return FCST_BLEND_NEAR
    now = now or datetime.now(timezone.utc)
    cycle = (now - timedelta(hours=HRRR_LATENCY_H)).hour
    if cycle % 6 == 0 and lead <= HRRR_SYNOPTIC_MAX:
        return FCST_BLEND_NEAR
    return FCST_BLEND_FAR

# How many drawn figures to hold. Each is a live matplotlib canvas of roughly
# 8 MB, so this is a memory budget, not a guess: ~380 MB at the cap. Sized to
# hold ONE product across the whole forecast bar (25 hours) with room for the
# category around it -- at the old cap of 16 the hour fan evicted its own early
# leads before the handle reached them, and scrolling back re-rendered every
# one.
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
        # Drag latch: dragging across a day would queue two dozen renders, so
        # the readout follows the handle live and only the RELEASE draws.
        self._scrubbing = False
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
        # The forecast model the user actually chose, parked while a
        # GFS-only domain forces the combo to GFS (see _sync_buttons).
        self._model_parked = None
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
        # ▶ loop playback over the built frames: the timer (made on first
        # play), whether it is running, and where on the speed ladder.
        self._globe_play_timer = None
        self._globe_playing = False
        self._globe_play_speed_idx = 0
        # WHICH MODEL the browsed frames ride: "blend" (the mesoanalysis
        # itself, the default) or one model's own pure solution ("gfs" /
        # "ecmwf"). Frames file per model, so switching is a lookup, not
        # a rebuild of what the other pick already built.
        self._globe_model = "blend"
        # Has the user aimed this panel at anything yet? _user_clicked is the
        # CHART gate and stays false through a globe-only session, so the
        # where/when controls needed their own: without it, changing region or
        # hour after a click did nothing at all, because the only thing
        # listening was the chart path nobody takes any more.
        self._browsed = False
        # Newest engine narration line, for the log subrow's collapsed tail.
        # Set before _build_log runs, which reads it to paint the empty tail.
        self._log_last = ""
        # Forecast loop player state (see _build_timebar). The timer is the
        # only clock: playing is true exactly while it runs, and every pause
        # path goes through _loop_pause so the ▶ glyph can never disagree
        # with it.
        self._loop_playing = False
        self._loop_rocker = False        # 🔁 wrap vs 🔀 bounce at the ends
        self._loop_dir = 1               # which way a rocker is headed
        self._loop_speed_idx = 2         # 4x, the satellite bar's default
        self._loop_timer = QTimer(self)
        self._loop_timer.timeout.connect(self._loop_tick)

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
        # test_the_rail_fits_the_column_on_both_tabs, and _build_timebar for
        # what it costs when a block does not.
        rail.addWidget(self._build_modes())
        self._strip = self._build_strip()
        rail.addWidget(self._strip)
        rail.addWidget(self._build_timebar())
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
        self.modes.currentChanged.connect(self._on_mode)
        self.scrub.sliderPressed.connect(self._scrub_start)
        self.scrub.sliderReleased.connect(self._scrub_end)
        self.scrub.valueChanged.connect(self._on_scrub)
        self.region.currentIndexChanged.connect(self._on_region)
        self.sector.currentIndexChanged.connect(self._on_sector)
        self.fhr.editingFinished.connect(self._on_when)
        self.model.currentIndexChanged.connect(self._on_when)
        self.prefetch.toggled.connect(self._on_prefetch_toggled)
        self.tabs.currentChanged.connect(self._on_category)
        self.saved_look.currentIndexChanged.connect(self._on_saved_look)

        self.fcst_box.setVisible(False)
        self.time_row.setVisible(False)
        self._sync_region()
        self._sync_model_rail()       # the rows are a view; paint the default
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
        # "larger" just means clipped. The forecast time bar asked for 706px
        # (see _build_timebar) and got it: every parameter button stretched to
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

    def _build_modes(self):
        """Analysis | Forecast, as a tab bar over the sector strip."""
        self.modes = QTabBar()
        self.modes.addTab("Analysis")
        self.modes.addTab("Forecast")
        self.modes.setTabToolTip(
            MODE_ANALYSIS,
            "What is happening now. The blended analysis -- RAP with the NAM "
            "3 km nest on top natively, GFS+ICON through the regional "
            "adapters -- with no hour and no model to choose.")
        self.modes.setTabToolTip(
            MODE_FORECAST,
            "What a run says happens later. Same parameters, same sectors; "
            "pick the hour and the model that BASES the blend.")
        self.modes.setExpanding(False)
        self.modes.setDrawBase(False)
        return self.modes

    def _build_timebar(self):
        """The forecast tab's time bar: F000 to F+24, an hour a step.

        Its own row under the strip, and it lives and dies with the Forecast
        tab -- the analysis has no hour to scroll. The bar and the F-hr box are
        two views of ONE number: drag the bar and the box follows, type in the
        box and the handle moves. The box is still the one that takes a lead
        past the bar's reach; the handle parks at the end and the readout keeps
        telling the truth.

        The readout names the BASE MODEL each position resolves to, which is
        the whole point of putting the blend on the picker: scroll past F018
        off a synoptic cycle and you can watch it hand over from HRRR to GFS
        instead of wondering what drew the chart.

        THE PLAYER lives on this row too -- the Satellite & Radar tab's
        control set (first/step/play/step/last, stride, speed, loop/rocker)
        over the hour fan the tab already prefetches. It is a CONSUMER of the
        cache, never a producer: ▶ queues the fan once and then flips through
        whatever is drawn, holding at gaps while the queue fills them, so
        playing can never stampede the strictly-serial engine. 🎞 Save loop
        is the fan's 💾 Save -- frames to the Preview deck in Minimal, one
        --animate launcher job in Broadcast (TV).

        A BLOCK, NOT A ROW, and that is the repair of 2026-09-15. This was one
        QHBoxLayout of thirteen controls -- five transport buttons, the slider
        between its two end labels, the stride, speed and mode knobs, 🎞 Save
        loop and a 150px readout -- written back when the panel was a
        full-width window. Its minimum width is 706px. The rail is 300 and does
        not scroll sideways, so the moment the Forecast tab showed this row the
        rail's inner widget went to 710px and everything in the column CLIPPED:
        the parameter buttons stretched with it and their CENTERED labels
        landed off the right edge of the viewport, which is why the whole
        parameter wall came up blank the instant you left the Analysis tab.
        Nothing was ever missing; it was all just past the edge. So the same
        thirteen widgets, the same signals and the same attribute names,
        re-set as a RailBlock in the strip's own form language: the bar on its
        own line, the player as a wrapping run under it, the readout last."""
        bar = QWidget()
        bar.setObjectName("RailBlock")
        bar.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        col = QVBoxLayout(bar)
        col.setContentsMargins(8, 6, 8, 7)
        col.setSpacing(5)

        head = QLabel("Forecast hour")
        head.setStyleSheet("font-weight:bold;")
        col.addWidget(head)

        row = QHBoxLayout()
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(6)
        col.addLayout(row)

        # The player is COLLECTED, not placed: it goes out as a wrapping run
        # (fb_railform.flow_run) under the bar, so five transport buttons, a
        # stride, a speed and a mode never have to share one 276px line.
        transport = []

        def _pbtn(glyph, tip, slot, width=30):
            b = QPushButton(glyph)
            b.setToolTip(tip)
            b.setFixedWidth(width)
            b.setCursor(Qt.CursorShape.PointingHandCursor)
            b.clicked.connect(slot)
            transport.append(b)
            return b

        self.loop_first = _pbtn(
            "⏮", "First drawn hour.",
            lambda: self._loop_ends(last=False))
        self.loop_prev = _pbtn(
            "◀", "Step back one stride along the drawn hours.",
            lambda: self._loop_step(-1))
        self.loop_play = _pbtn(
            "▶",
            "Play / pause the hour fan as a loop. Pressing play queues every "
            "hour of the bar for the current parameter (whatever the Prefetch "
            "switch says — this is you asking for them), then flips through "
            "the drawn ones, growing as the fan fills.",
            self._loop_toggle, width=34)
        self.loop_next = _pbtn(
            "▶", "Step forward one stride along the drawn hours.",
            lambda: self._loop_step(+1))
        self.loop_last = _pbtn(
            "⏭", "Last drawn hour.",
            lambda: self._loop_ends(last=True))

        lab = QLabel("F000")
        lab.setObjectName("Muted")
        row.addWidget(lab)

        self.scrub = QSlider(Qt.Orientation.Horizontal)
        self.scrub.setRange(0, SCRUB_HOURS)
        self.scrub.setValue(0)
        self.scrub.setSingleStep(1)
        self.scrub.setPageStep(6)
        self.scrub.setTickInterval(6)
        self.scrub.setTickPosition(QSlider.TickPosition.TicksBelow)
        self.scrub.setToolTip(
            "Scroll the forecast through the next 24 hours, an hour a step. "
            "F000 is the analysis. The F-hr box takes leads past the end of "
            "the bar.")
        row.addWidget(self.scrub, 1)

        end = QLabel(f"F{SCRUB_HOURS:03d}")
        end.setObjectName("Muted")
        row.addWidget(end)

        self.loop_stride = QComboBox()
        for _label, _val in LOOP_STRIDES:
            self.loop_stride.addItem(_label, _val)
        self.loop_stride.setToolTip(
            "Hours per step when playing, stepping or saving the loop: all "
            "plays every hour, 6n plays the synoptic ladder (F000, F006, "
            "F012 …). Same control as the satellite bar's frame interval.")
        transport.append(self.loop_stride)

        self.loop_speed = QPushButton(LOOP_SPEEDS[self._loop_speed_idx][1])
        self.loop_speed.setFixedWidth(34)
        self.loop_speed.setCursor(Qt.CursorShape.PointingHandCursor)
        self.loop_speed.setToolTip(
            "Playback speed (cycles 1x, 2x, 4x, 8x). A saved loop's MP4 "
            "encodes at this same rate.")
        self.loop_speed.clicked.connect(self._loop_cycle_speed)
        transport.append(self.loop_speed)

        self.loop_mode = QPushButton("🔁")
        self.loop_mode.setFixedWidth(30)
        self.loop_mode.setCursor(Qt.CursorShape.PointingHandCursor)
        self.loop_mode.setToolTip(
            "Loop mode (click to switch to Rocker / Bounce mode)")
        self.loop_mode.clicked.connect(self._loop_toggle_mode)
        transport.append(self.loop_mode)

        # 🎞 Save loop sits with the player it saves, not beside 💾 Save in
        # the strip: the strip is mode-agnostic and this button has no
        # meaning on the Analysis tab, where hiding rides free with the row.
        self.loop_save = QPushButton("🎞 Save loop")
        self.loop_save.setCursor(Qt.CursorShape.PointingHandCursor)
        self.loop_save.setToolTip(
            "Keep the hour fan as an animation, styled per the Saved-look "
            "dropdown.\n"
            "Minimal sends the drawn hours (at the stride) to the Preview "
            "tab as frames plus an MP4, the same way an animation run does — "
            "press 💾 Save there to keep it in your output folder.\n"
            "Broadcast (TV) re-renders the whole range as one launcher job "
            "in the engine's own --animate mode, which files the full "
            "broadcast product and takes a fresh render per hour.")
        self.loop_save.clicked.connect(self._save_loop)

        transport.append(self.loop_save)
        col.addWidget(fb_railform.flow_run(transport))

        # WRAPPED, not 150px wide. "F018  ·  gfs" fits a rail; the readout
        # names the base model the blend resolved to, and a base name is the
        # one thing on this block whose length is not ours to promise.
        self.when = QLabel("")
        self.when.setWordWrap(True)
        self.when.setObjectName("Muted")
        self.when.setAlignment(Qt.AlignmentFlag.AlignCenter)
        col.addWidget(self.when)

        self.time_row = bar
        return bar

    def _build_strip(self):
        """The rail's control card: WHERE the chart points, the LIVE LAYERS
        on the globe, and the ACTIONS that make or keep a product.

        This was one wrapping FlowLayout of eighteen controls — written for
        the full width of a tab, folded wherever the 300px column happened to
        cut it, so "Temps Last Global" shared a line and Region's combo could
        land a line away from its caption. Evan, 2026-09-06: "reorganize and
        redone completely... it's very sloppy." It is three bordered cards
        now, the same form language the specialty rails wear (fb_railform):

          · location — Region, Sector, and the Forecast tab's F-hr + Model
          · Live layers — the four live globe overlays, a 2x2 switch grid
          · actions — build (Global / Chart / Last), file (Saved look +
            Save), and the pane itself (Fit / Hide controls / Pop out)

        The render/background switches (Temps, Boxology, Roads, Prefetch,
        Auto) moved BELOW the parameter wall (_build_extras): they are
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

        # --- location: region, sector, and the forecast-only when --------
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

        if fb_pickmap is not None:
            self.region_map_btn = QPushButton("\U0001f5fa")
            self.region_map_btn.setFixedWidth(32)
            self.region_map_btn.setCursor(Qt.CursorShape.PointingHandCursor)
            self.region_map_btn.setToolTip(
                "Pick the region on a map instead of the list — the same "
                "world picker the Products view uses.")
            self.region_map_btn.clicked.connect(self._show_landing)
            r.addWidget(self.region_map_btn)

        r = _line(where, "Sector")
        self.sector = QComboBox()
        fb_railform.let_expand(self.sector)
        r.addWidget(self.sector, 1)

        # F-hr and Model belong to the FORECAST tab only, so they live in one
        # widget the mode shows or hides rather than being greyed out: a
        # disabled control still asks its question, and the analysis tab's
        # whole point is that there is no question to ask.
        self.fcst_box = QWidget()
        fv = QVBoxLayout(self.fcst_box)
        fv.setContentsMargins(0, 0, 0, 0)
        fv.setSpacing(5)

        frow = _line(fv, "F-hr")
        self.fhr = QLineEdit()
        self.fhr.setPlaceholderText("0 = analysis")
        self.fhr.setFixedWidth(92)
        self.fhr.setToolTip("Blank or 0 draws the analysis. Any other whole "
                            "number draws that forecast hour.")
        frow.addWidget(self.fhr)
        frow.addStretch(1)

        # THE CHART-SIDE MODEL, and it is not in the rail any more. It is
        # still the value build_command and key_for read, still what the F-hr
        # readout resolves a blend base against, and still what 🗺 Chart in
        # Products arms that page with — but Browse does not draw charts, so
        # offering its six models here would be offering a choice this view
        # cannot show you the result of. The Products page offers all six
        # (see frostbyte_gui's forecast card); the rail offers the three the
        # GLOBE posts, above.
        self.model = QComboBox()
        self.model.addItems(list(FCST_MODELS))
        self.model.setToolTip(
            f"Which model BASES the forecast blend — forecast_maps builds the "
            f"same mixture the analysis does (base + high-res tier), so this "
            f"picks the base, not a replacement for it.\n\n"
            f"{FCST_BLEND} chooses that base by lead: {FCST_BLEND_NEAR.upper()} "
            f"out to F{HRRR_HOURLY_MAX:03d} (F{HRRR_SYNOPTIC_MAX:03d} off the "
            f"00/06/12/18Z cycles, the only ones that run that far), "
            f"{FCST_BLEND_FAR.upper()} beyond. Pick a single model to override "
            f"it.\n\n"
            f"Ignored at F-hr 0, where the chart is an analysis. Offshore US "
            f"sectors and every OCONUS region are GFS only.")
        where.addWidget(self.fcst_box)

        # --- model: which solution the globe's frames ride ----------------
        # COD's model menu, in a rail: full-width rows, the model named on the
        # left and what it posts on the right, the picked one filled. It
        # replaced a 90px combo on the globe's own toolbar — where it was a
        # control you had to already know was there — and the six-model chart
        # combo that used to sit under F-hr here, which named models this view
        # cannot show now that the charts are made on the Products page.
        models = _card("Model")
        self.model_rows = {}

        def _model_row(label, value, note, tip):
            b = QPushButton()
            # The parameter wall's own style: quiet at rest, accent-filled
            # when picked. A model menu IS a wall of choices with one of them
            # live, which is the thing that style exists to say.
            b.setObjectName("Param")
            b.setCheckable(True)
            b.setCursor(Qt.CursorShape.PointingHandCursor)
            b.setToolTip(tip)
            b.setSizePolicy(QSizePolicy.Policy.Expanding,
                            QSizePolicy.Policy.Fixed)
            # A layout INSIDE the button, so the note can be muted while the
            # name is not — a QPushButton has one text color and COD's menu
            # has two. Both labels are transparent to the mouse, so the whole
            # row is still one button.
            h = QHBoxLayout(b)
            h.setContentsMargins(9, 3, 9, 3)
            h.setSpacing(8)
            name = QLabel(label)
            name.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
            sub_lab = QLabel(note)
            sub_lab.setObjectName("Muted")
            sub_lab.setAttribute(
                Qt.WidgetAttribute.WA_TransparentForMouseEvents)
            h.addWidget(name)
            h.addStretch(1)
            h.addWidget(sub_lab)
            b.clicked.connect(lambda _c=False, v=value: self._globe_model_pick(v))
            models.addWidget(b)
            self.model_rows[value] = b
            return b

        _model_row(
            *GLOBE_MODELS[0],
            tip="The mesoanalysis itself — the full tier ladder at archive "
                "hours (GFS base, ICON 13 km across the frame, ICON-EU over "
                "Europe, the NAM 3 km nest over CONUS, with the hour's own "
                "observations folded in), and a GFS + ECMWF consensus at "
                "forecast hours where the open data posts. This is what ⦿ "
                "live always is, whatever is picked here.")
        _model_row(
            *GLOBE_MODELS[1],
            tip="GFS's OWN solution, pure — no tiers, no observations folded "
                "in. The page a forecaster lays beside ECMWF's. Hourly rungs "
                "out to about F120, the 3-hour ladder the rest of the way to "
                "F384.")
        _model_row(
            *GLOBE_MODELS[2],
            tip="ECMWF's OWN solution, pure, off the open data — 3-hourly, "
                "00Z and 12Z cycles only. The parcel and composite products "
                "ride the GFS stack whatever is picked here, because ECMWF's "
                "open set carries no profile stack to compute them from.")
        _note = QLabel("⦿ live is always the Blend — this picks what the "
                       "time rail's frames ride.")
        _note.setObjectName("Muted")
        _note.setWordWrap(True)
        models.addWidget(_note)

        # --- live layers: what rides on the globe, repainted in place -----
        # One named grid for the four live overlays, so they read as the
        # family they are: flipping one never re-renders a chart, it just
        # redraws the page it is already on.
        layers = _card("Live layers")
        lg = QGridLayout()
        lg.setContentsMargins(0, 0, 0, 0)
        lg.setHorizontalSpacing(6)
        lg.setVerticalSpacing(4)
        layers.addLayout(lg)

        # --- actions: build it, file it, and the pane itself ---------------
        actions = _card()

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
        self.popout_btn = QPushButton("\u29c9 Pop out")
        self.popout_btn.setObjectName("Outline")
        self.popout_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.popout_btn.setToolTip(
            "Detach this panel into its own window \u2014 minimize, maximize and "
            "park it on a second screen. Press again to put it back in the "
            "tab.")
        self.popout_btn.clicked.connect(self.toggle_popout)

        # How 💾 Save styles what leaves the panel. The panel itself ALWAYS
        # draws the minimal look on screen (fb_banner.LITE, via fb_figcapture);
        # this only decides the file. Shared state with the Products page's
        # dropdown -- the owner keeps the two combos in step by value (see
        # SAVED_LOOKS), and persists the choice in settings.json. It shares a
        # captioned line with the 💾 Save button it governs.
        self.saved_look = QComboBox()
        for _label, _val in SAVED_LOOKS:
            self.saved_look.addItem(_label, _val)
        _pref = getattr(self._owner, "saved_look", None)
        _cur = _pref() if callable(_pref) else "minimal"
        _i = self.saved_look.findData(_cur)
        if _i >= 0:
            self.saved_look.setCurrentIndex(_i)
        self.saved_look.setToolTip(
            "How 💾 Save styles the chart. The view on screen is always the "
            "minimal look.\n"
            "Minimal — save exactly what's on screen: slim header, no "
            "broadcast plate or watermark. Instant (no re-render); lands on "
            "the product window.\n"
            "Broadcast (TV) — re-render this chart as a normal launcher job "
            "and file the full broadcast-banner product. Takes as long as a "
            "fresh render.\n"
            "The Products view's Generate buttons follow this same setting.")
        fb_railform.let_expand(self.saved_look)

        # This panel writes nothing to the output tree itself in Minimal (see
        # the module docstring) -- Save hands the chart on screen to the
        # Preview deck's scratch, exactly like a launcher run would, and the
        # deck's own 💾 Save is what actually keeps it. One extra click, but it
        # means Mesoanalysis never grows a second "where do files go" decision.
        # In Broadcast (TV) the save IS a launcher run, and files like one.
        self.save_btn = QPushButton("\U0001f4be Save")
        self.save_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.save_btn.setToolTip(
            "Keep the chart on screen, styled per the Saved-look dropdown "
            "beside this button.\n"
            "Minimal sends the on-screen figure to the product window, the same "
            "way a launcher run does — press \U0001f4be Save there to keep it "
            "in your output folder.\n"
            "Broadcast (TV) re-renders it as a launcher job that files the "
            "full broadcast product.")
        self.save_btn.clicked.connect(self._save_current)

        # The 🧵 Stitch button lived here until 2026-08-29: 29 serial engine
        # runs captured as picture tiles, half an hour a build. 🌐 Global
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

        # 🌐 Global is the fast sibling of 🧵 Stitch: ONE blend of the whole
        # planet on the engine's own global tier ladder (GFS + ICON 13 km +
        # ICON-EU + the NAM 3 km nest), handed to the browser as data. No
        # regional engine runs and no rasterizing, so it lands in minutes —
        # the price is that the jet classification stays on the stitch for
        # now, because that analysis lives inside the chart pipeline.
        self.globe_world_btn = QPushButton("\U0001f310 Global")
        self.globe_world_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.globe_world_btn.setToolTip(
            "Blend the whole planet for the CHECKED parameter and open it "
            "as data — orbit it, snap the polar discs with N/S, zoom into a "
            "flat sector, read the value under the cursor anywhere.\n\n"
            "One global FrostByte blend (GFS 0.25° base, ICON 13 km across "
            "the frame, ICON-EU over Europe, the NAM 3 km nest over CONUS), "
            "a few minutes end to end. Every Upper Air product rides — "
            "vorticity, temperature, RH, dewpoint, advections, divergence, "
            "frontogenesis at their levels — each through its own chart "
            "colormap. The 300/200 mb jets carry the full analysis: streak "
            "rings, traced axes, jet-max stars.\n\n"
            "Surface and thermodynamic products have no globe form yet — "
            "they stay charts.")
        self.globe_world_btn.clicked.connect(self._build_global)

        # The PlateCarree charts became a CREATED thing when the globe became
        # the click destination — this is where they are created from.
        self.chart_btn = QPushButton("\U0001f5fa Chart in Products")
        self.chart_btn.setObjectName("Outline")
        self.chart_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.chart_btn.setToolTip(
            "Make the flat PlateCarree chart of this parameter on the "
            "PRODUCTS page. Browse keeps the globe — this arms the Products "
            "row on exactly what is on screen here (region, sector, hour, "
            "model, product), raises it and flashes the picker. One press of "
            "Generate and the chart lands on the Preview tab.\n\n"
            "It does not press Generate for you: spending a render is that "
            "page's decision, not this button's.")
        self.chart_btn.clicked.connect(self._chart_in_products)

        # A wrapping run, not a rigid row: three buttons at their natural
        # widths sit a hair over the column on some font metrics, and a
        # 4px overrun here is what puts the scrollbar on top of everything.
        actions.addWidget(fb_railform.flow_run(
            [self.globe_world_btn, self.chart_btn, self.globe_last_btn]))
        r = _line(actions, "Saved look")
        r.addWidget(self.saved_look, 1)
        r.addWidget(self.save_btn)
        actions.addWidget(fb_railform.flow_run(
            [self.fit_btn, self.collapse_btn, self.popout_btn]))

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
            "drawn faded rather than squared off.\n\n"
            "Past 140W, across the Indian Ocean and south of the equator "
            "no desk publishes the belt at all \u2014 so there it is "
            "DETECTED instead, by the same weather_maps code the sector "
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

        lg.addWidget(self.globe_iso, 0, 0)
        lg.addWidget(self.globe_sat, 0, 1)
        lg.addWidget(self.globe_radar, 1, 0)
        lg.addWidget(self.globe_nws, 1, 1)
        lg.addWidget(self.globe_sfc, 2, 0, 1, 2)
        return strip

    def _build_extras(self):
        """The set-once switches, BELOW the parameter wall — see
        _build_strip's docstring for the redo this belongs to.

        These five change what a render or the background produce; none of
        them is part of picking the next chart to look at. Above the wall
        they cost the daily workflow two lines of column; down here they are
        still one glance away, and the wall — the actual navigation — starts
        a screen earlier.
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
        self.roads.toggled.connect(self._on_when)
        # ...and the GLOBE, live: the road net is baked into every viewer
        # page, so this half is a repaint rather than the chart re-render
        # the line above pays for. Same two-audience wiring Boxology has.
        self.roads.toggled.connect(lambda _on: self._push_globe_roads())

        # Boxology opens OFF every session (nothing in this panel is
        # persisted — Mesoanalysis is out of _UI_STATE_TABS), like the rest
        # of the panel opens on the CONUS jet.
        self.boxology = QCheckBox("Boxology")
        self.boxology.setChecked(False)
        self.boxology.setToolTip(
            "1000-500 mb Thickness only: fill the boxes the isobars and the "
            "thickness lines cut the map into — red where the crossing means "
            "warm advection, blue where it means cold, deeper the tighter the "
            "box. The hand-analysis technique, computed rather than eyeballed. "
            "Other parameters ignore it — their cached charts are not "
            "redrawn when you toggle this.")
        self.boxology.toggled.connect(self._on_when)
        # The globe's thickness page carries the boxology bands in its
        # payload; the toggle drives them live (no rebuild, no reload).
        self.boxology.toggled.connect(lambda _on: self._push_globe_box())

        # Temps is ON by default for a reason particular to it: toggling it
        # cannot restamp the chart on screen. The panel's only way to change
        # a chart is to re-run the pipeline, so the switch is in the cache
        # key and flipping it refetches RAP/HRRR/RTMA — a wait of about a
        # minute to add numbers that are already drawn in the figure it is
        # about to throw away. Opening CHECKED means the numbers are simply
        # there and nobody pays that wait to get them. (The ENGINE default
        # stays off: a saved PNG asks for them with --temp-stamps. This is a
        # panel decision, not a suite one.)
        self.temp_stamps = QCheckBox("Temps")
        self.temp_stamps.setChecked(True)
        self.temp_stamps.setToolTip(
            "Temperature products only (Surface Analysis, 850/700/500 mb "
            "Temperature): print the value over the fill, so a color can be "
            "read as a number without hunting for the nearest isotherm. On "
            "the surface chart those are METAR observations at their stations "
            "(each on a dot) with a lat/lon lattice filling the gaps between "
            "them; upstairs it is the lattice alone, in \u00b0C. Numbers that "
            "would land on a city, an H/L or a jet star are dropped rather "
            "than moved. ON by default \u2014 turning it OFF re-renders the "
            "chart from the model, which is a wait. Other parameters ignore "
            "it, and their cached charts are untouched either way.")
        self.temp_stamps.toggled.connect(self._on_when)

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
        og.addWidget(self.temp_stamps, 0, 0)
        og.addWidget(self.boxology, 0, 1)
        og.addWidget(self.roads, 1, 0)
        og.addWidget(self.prefetch, 1, 1)
        og.addWidget(self.globe_auto, 2, 0)
        return strip

    def _build_categories(self):
        """The tabs. Each is a wall of parameter buttons -- no dropdown, no
        Generate, every parameter one click away."""
        self.tabs = QTabWidget()
        self.tabs.setSizePolicy(QSizePolicy.Policy.Expanding,
                                QSizePolicy.Policy.Maximum)
        self.buttons = OrderedDict()      # category -> [_ParamButton]

        for name, params in CATEGORIES:
            page = QWidget()
            grid = QGridLayout(page)
            grid.setContentsMargins(6, 6, 6, 6)
            grid.setSpacing(4)
            items = list(params)
            self.buttons[name] = []
            for i, (label, sub, eng) in enumerate(items):
                b = _ParamButton(label, sub, eng)
                b.clicked.connect(lambda _c=False, w=b: self._on_param(w))
                grid.addWidget(b, i // PARAM_COLUMNS, i % PARAM_COLUMNS)
                self.buttons[name].append(b)
            for c in range(PARAM_COLUMNS):
                grid.setColumnStretch(c, 1)
            self.tabs.addTab(page, name)
        # Mideast's extra parameter lives on Surface and is shown only there.
        self._mideast_btn = _ParamButton(*MIDEAST_EXTRA)
        self._mideast_btn.clicked.connect(
            lambda _c=False: self._on_param(self._mideast_btn))
        sfc = self.tabs.widget(0).layout()
        n = len(self.buttons["Surface"])
        sfc.addWidget(self._mideast_btn, n // PARAM_COLUMNS, n % PARAM_COLUMNS)
        self.buttons["Surface"].append(self._mideast_btn)
        return self.tabs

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
        _a, _f, flag, domains = REGIONS[self._region()]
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

        # Model only means something for a CONUS forecast: everything else is
        # GFS, so offering NAM there would be offering a run that never happens.
        # Two different reasons the picker goes quiet, and they are not the
        # same reason. A domain that is GFS-ONLY (offshore US, every OCONUS
        # region) is forced to GFS, because there is no other run to ask for.
        # The ANALYSIS tab merely has no use for the control -- the domain's
        # choice is still whatever you left it on, so it must not be trampled,
        # or every trip through the analysis tab would quietly reset you to
        # GFS and the blend would never be the default it is supposed to be.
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

        can_choose = self._is_us() and self._sector_engine() == "rap"
        self.model.setEnabled(can_choose and self._is_forecast())
        if not can_choose:
            # FORCED, not chosen: park what the user had and restore it the
            # moment a domain that can honor it returns. Without the park,
            # opening on Global (the default now) trampled the Blend down
            # to GFS for the whole session — the exact quiet reset the
            # comment above promises never happens.
            if self._model_parked is None:
                self._model_parked = self.model.currentText()
            self.model.blockSignals(True)
            self.model.setCurrentText("GFS")
            self.model.blockSignals(False)
        elif self._model_parked is not None:
            self.model.blockSignals(True)
            self.model.setCurrentText(self._model_parked)
            self.model.blockSignals(False)
            self._model_parked = None

    def _is_forecast(self):
        return self.modes.currentIndex() == MODE_FORECAST

    def _on_mode(self):
        """Analysis <-> Forecast. Same parameter, same sector, different
        question about time -- so it is the same chart request with a different
        hour, and it goes through _show_checked like every other change."""
        self._loop_pause()
        fcst = self._is_forecast()
        self.fcst_box.setVisible(fcst)
        self.time_row.setVisible(fcst)
        if fcst and not (self.fhr.text() or "").strip():
            # A Forecast tab showing the analysis is a tab that does not do
            # what it says. F+12 is a lead every model in the list posts.
            self.fhr.setText("12")
        self._sync_scrub()
        self._sync_buttons()
        self._drop_prefetch()
        self._show_checked()

    def _scrub_start(self):
        self._loop_pause()          # grabbing the handle is taking the wheel
        self._scrubbing = True

    def _scrub_end(self):
        """Handle let go: NOW draw the hour it landed on."""
        self._scrubbing = False
        self._drop_prefetch()
        self._show_checked()
        self._queue_prefetch()

    def _on_scrub(self, hours):
        """Bar moved. It writes the F-hr box, because the box is the value --
        the bar is a way of setting it, not a second copy of it. A keyboard
        step or a click on the groove is not a drag, so those draw at once.

        Only a PERSON lands here: the player moves the handle with signals
        blocked (see _loop_show_hour), so an unblocked change is someone
        taking over, and playback yields to them."""
        self._loop_pause()
        self.fhr.blockSignals(True)
        self.fhr.setText(str(int(hours)))
        self.fhr.blockSignals(False)
        self._sync_when()
        if self._scrubbing:
            return
        self._drop_prefetch()
        self._show_checked()
        self._queue_prefetch()

    def _sync_when(self):
        """The readout: the lead, and the model that lead resolves to.

        No valid TIME here on purpose. The panel does not know which cycle the
        engine will pick, and run + lead is the only honest way to name a
        forecast's valid hour -- so the chart's own title says it, and this
        says what it can stand behind."""
        if not self._is_forecast():
            return
        fhr = self._read_fhr()
        if fhr is None:
            self.when.setText("F???")
            return
        model = self.model.currentText()
        base = (blend_base_for(fhr) if (model == FCST_BLEND
                                        and self.model.isEnabled())
                else None)
        self.when.setText(f"F{fhr:03d}" + (f"  ·  {base}" if base else ""))

    def _sync_scrub(self):
        """Move the handle to whatever the box says, without starting a render.

        A lead past the bar's reach parks the handle at the end -- the box is
        the value and it is still telling the truth, so the alternative (clamp
        the number to 24) would be the control quietly editing your input."""
        fhr = self._read_fhr()
        self.scrub.blockSignals(True)
        self.scrub.setValue(max(0, min(SCRUB_HOURS, fhr or 0)))
        self.scrub.blockSignals(False)
        self._sync_when()

    # -- the loop player ---------------------------------------------------
    # The satellite bar's controls over the hour fan. One rule holds all of
    # it together: the player CONSUMES the cache and never renders. Pressing
    # ▶ queues the fan once (through the same strictly-serial queue as
    # everything else); after that every tick, step and jump only ever shows
    # a chart that is already drawn. That is what lets a play button coexist
    # with a one-worker engine -- the worst a runaway loop can do is repaint.
    def _globe_on_screen(self):
        """Is the pane showing a globe of the CHECKED product right now?

        The forecast block's transport has two jobs behind one set of buttons
        since the pane became the earth: it is the hour ladder of whatever is
        up. When that is a globe, ▶ and the steps drive the globe — anything
        else and this block would be five buttons that paint a flat chart over
        the very view the panel exists to keep (see the module docstring)."""
        if not self._globe_hold or self._globe_pane is None:
            return False
        if self.stack.currentWidget() is not self._globe_pane:
            return False
        btn = self._checked()
        sub_ = getattr(btn, "subcommand", None) if btn is not None else None
        try:
            import fb_meso_global
            return bool(sub_) and fb_meso_global.supports(sub_)
        except Exception:                                     # noqa: BLE001
            return False

    def _hour_set(self, fhr):
        """Put the F-hr box on an hour and let the panel follow it.

        editingFinished is the signal a person typing an hour sends, and every
        other path (the slider, ⏮ ◄ ► ⏭) has always spoken through the box
        rather than around it — so the bar, the readout and the globe all move
        off ONE value and cannot disagree about which hour is up."""
        self.fhr.setText(str(int(max(0, min(SCRUB_HOURS, fhr)))))
        self.fhr.editingFinished.emit()

    def _loop_stride_h(self):
        return self.loop_stride.currentData() or 1

    def _loop_fps(self):
        """The MP4 rate the current speed amounts to. 1x is one frame a
        second, so the mapping is exact: fps = 1000 / interval."""
        return max(1, round(1000 / LOOP_SPEEDS[self._loop_speed_idx][0]))

    def _loop_cached_hours(self):
        """The bar's hours at the stride, filtered to charts that exist right
        now, ascending. Recomputed every time it is wanted rather than kept:
        the fan fills behind the player, and a kept list would be stale the
        moment a prefetch landed."""
        btn = self._checked()
        if btn is None:
            return []
        return [h for h in range(0, SCRUB_HOURS + 1, self._loop_stride_h())
                if self.key_for(btn.subcommand, fhr=h) in self._cache]

    def _loop_show_hour(self, h):
        """Flip the pane to a CACHED hour: box, handle, readout and chart move
        together. Signals stay blocked -- the bar and the box are being told,
        not asked, and letting _on_scrub fire here would make every frame
        drop the prefetch queue that is still filling the fan."""
        btn = self._checked()
        if btn is None:
            return
        self.fhr.setText(str(int(h)))
        self.scrub.blockSignals(True)
        self.scrub.setValue(max(0, min(SCRUB_HOURS, int(h))))
        self.scrub.blockSignals(False)
        self._sync_when()
        key = self.key_for(btn.subcommand, fhr=int(h))
        page = self._cache.get(key)
        if page is None:
            return
        self._cache.move_to_end(key)         # playing keeps the fan resident
        self._paint(page)
        self.status.setText(page.title or f"{btn.text()} — {self._where()}")

    def _loop_toggle(self):
        if self._loop_playing:
            self._loop_pause()
            return
        if not self._is_forecast():
            return
        if self._checked() is None:
            self.status.setText("⚠ Pick a parameter first — the loop plays "
                                "its hour fan.")
            return
        if self._globe_on_screen():
            # The globe has its own loop over its own built frames, and it is
            # the thing on screen. Two players flipping one pane would fight.
            self._globe_play_toggle()
            return
        # ▶ is a person asking for these charts, which is exactly the gate
        # _user_clicked exists to hold shut until now.
        self._user_clicked = True
        self._globe_hold = False       # a deliberate chart ask outranks it
        self._queue_hour_fan()
        self._loop_playing = True
        self._loop_dir = 1
        self.loop_play.setText("❚❚")
        self._loop_timer.start(LOOP_SPEEDS[self._loop_speed_idx][0])

    def _loop_pause(self):
        if not self._loop_playing:
            return
        self._loop_playing = False
        self._loop_timer.stop()
        self.loop_play.setText("▶")

    def _loop_tick(self):
        """One frame forward. A gap in the fan HOLDS the current frame rather
        than rendering or stopping: the queue ▶ armed is still filling it, a
        hold that says so is honest, and the loop simply grows as frames
        land -- 'I know they aren't all made yet' is the normal case."""
        if not self._loop_playing:
            return
        hours = self._loop_cached_hours()
        if len(hours) < 2:
            if self._queue or self._active:
                total = len(range(0, SCRUB_HOURS + 1, self._loop_stride_h()))
                self.status.setText(f"▶ Waiting for the hour fan — "
                                    f"{len(hours)} of {total} drawn …")
            else:
                # Nothing is coming (every render failed, or the engine
                # refused). Holding forever would be the hang the hold
                # exists to not be.
                self._loop_pause()
                self.status.setText("⚠ The loop needs at least two drawn "
                                    "hours — see the queue label for what "
                                    "failed.")
            return
        h = self._read_fhr() or 0
        if self._loop_rocker:
            ahead = [x for x in hours if (x - h) * self._loop_dir > 0]
            if not ahead:
                self._loop_dir = -self._loop_dir
                ahead = [x for x in hours if (x - h) * self._loop_dir > 0]
            if not ahead:
                return
            nxt = min(ahead) if self._loop_dir > 0 else max(ahead)
        else:
            later = [x for x in hours if x > h]
            nxt = later[0] if later else hours[0]
        self._loop_show_hour(nxt)

    def _loop_step(self, d):
        """◄ / ► -- one stride along the drawn ladder, clamped at the ends
        exactly like the satellite bar's step buttons. Stepping is reading,
        so it pauses playback first."""
        self._loop_pause()
        if self._globe_on_screen():
            # On the globe the ladder is the BAR's, not the chart cache's:
            # every rung is a frame the rota either has or will build, and
            # _globe_go says which while it waits.
            self._globe_play_stop()
            self._hour_set((self._read_fhr() or 0) + d * self._loop_stride_h())
            return
        hours = self._loop_cached_hours()
        if not hours:
            return
        h = self._read_fhr() or 0
        ahead = [x for x in hours if (x - h) * d > 0]
        if ahead:
            self._loop_show_hour(min(ahead) if d > 0 else max(ahead))

    def _loop_ends(self, last):
        """│◄ / ►│ -- the oldest / newest DRAWN hour, not the bar's ends: a
        jump to F024 while F024 is still rendering would be a jump to
        nothing."""
        self._loop_pause()
        if self._globe_on_screen():
            self._globe_play_stop()
            self._hour_set(SCRUB_HOURS if last else 0)
            return
        hours = self._loop_cached_hours()
        if hours:
            self._loop_show_hour(hours[-1] if last else hours[0])

    def _loop_cycle_speed(self):
        self._loop_speed_idx = (self._loop_speed_idx + 1) % len(LOOP_SPEEDS)
        interval, label = LOOP_SPEEDS[self._loop_speed_idx]
        self.loop_speed.setText(label)
        if self._loop_playing:
            self._loop_timer.start(interval)

    def _loop_toggle_mode(self):
        self._loop_rocker = not self._loop_rocker
        self.loop_mode.setText("🔀" if self._loop_rocker else "🔁")
        self.loop_mode.setToolTip("Rocker mode (bounce)" if self._loop_rocker
                                  else "Loop mode (click to switch to Rocker "
                                       "/ Bounce mode)")

    def _queue_hour_fan(self):
        """Queue EVERY hour of the bar for the checked parameter. Unlike
        _queue_prefetch this runs with the Prefetch switch OFF too: that
        switch exists to stop SPECULATIVE fetching on a metered line, and a
        pressed ▶ is not speculation, it is an order for these exact charts.

        Ladder hours (the ones the current stride will actually play) go
        first, nearest the current hour outward; the off-ladder rest queue
        behind them, so widening the stride later finds its frames without a
        second ▶."""
        btn = self._checked()
        if btn is None:
            return
        here = self._read_fhr() or 0
        step = self._loop_stride_h()
        for h in sorted(range(0, SCRUB_HOURS + 1),
                        key=lambda x: (x % step != 0, abs(x - here))):
            key = self.key_for(btn.subcommand, fhr=h)
            if key[3] is None or key in self._cache or key in self._queue \
                    or key == self._active:
                continue
            self._queue.append(key)
        self._pump()

    def build_loop_command(self, subcommand, start=0, end=SCRUB_HOURS,
                           step=None, fps=None):
        """(argv, why-not) for the hour fan as ONE launcher job: the engine's
        own --animate mode over --fhr start-end/step, which every regional
        adapter carries.

        Built on build_command at the FAR end of the range, and that choice
        is load-bearing twice: for CONUS it selects the forecast engine
        (hour 0 alone would route to the RAP analysis, which has no range to
        animate), and for the blend it resolves --model at the range's far
        end -- the run takes one model, so it has to be one that posts EVERY
        hour of the loop, and the far lead is the binding one."""
        step = self._loop_stride_h() if step is None else int(step)
        fps = self._loop_fps() if fps is None else int(fps)
        cmd, why = self.build_command(subcommand, fhr=max(int(end), 1))
        if cmd is None:
            return None, why
        spec = f"{int(start)}-{int(end)}/{max(1, step)}"
        if "--fhr" in cmd:
            cmd[cmd.index("--fhr") + 1] = spec
        else:
            cmd += ["--fhr", spec]
        cmd += ["--animate", "--fps", str(fps)]
        return cmd, None

    def _save_loop(self):
        """🎞 Save loop: the hour fan as an animation, styled per the
        Saved-look dropdown -- 💾 Save's loop-shaped twin, with the same
        split (see _save_current).

        MINIMAL hands the DRAWN frames to the Preview deck's scratch through
        the owner: frames plus MP4 land beside the launcher's animation runs,
        the deck's flip-player shows the loop, and the deck's own 💾 Save is
        what files it in the output tree. Only cached hours go -- the loop
        you watched is the loop you save, and a save button that started
        twenty renders would be a render queue wearing a disguise. Gaps are
        skipped and the status line says so.

        BROADCAST (TV) queues one launcher job in the engine's own --animate
        mode instead: every hour re-rendered with the plate and watermark,
        filed exactly as a Products-page animation run would be."""
        btn = self._checked()
        if btn is None or not self._is_forecast():
            self.status.setText("⚠ The loop lives on the Forecast tab — pick "
                                "a parameter there first.")
            return
        if self.saved_look.currentData() == "tv":
            spawn = getattr(self._owner, "_spawn_job", None)
            if callable(spawn):
                cmd, why = self.build_loop_command(btn.subcommand)
                if cmd is None:
                    self.status.setText(f"⚠ {why}")
                    return
                spawn([sys.executable] + cmd,
                      output_image_name="DYNAMIC_CONUS", want_anim=True,
                      interactive=False)
                self.status.setText(f"📺 Rendering a broadcast loop of "
                                    f"{btn.text()} — watch the Jobs dock.")
                return
            # No launcher to hand it to (standalone panel): fall through and
            # save the minimal frames rather than silently doing nothing.
        keep = getattr(self._owner, "_keep_mesoanalysis_loop", None)
        if not callable(keep):
            return
        hours = self._loop_cached_hours()
        if len(hours) < 2:
            # ▶ plays the GLOBE now when a globe is up, so it no longer fills
            # this cache and saying "press ▶" would be sending someone in a
            # circle. Both real roads make the file off the engine instead of
            # off frames drawn here, and neither puts a chart over the earth.
            self.status.setText(
                "⚠ Minimal saves the CHART frames, and none are drawn — the "
                "pane is on the globe. Switch Saved look to Broadcast (TV) "
                "to have the engine render the loop as a launcher job, or "
                "use 🗺 Chart in Products for an animation you set up "
                "yourself."
                if self._globe_on_screen() else
                "⚠ Fewer than two hours are drawn — press ▶ and let the fan "
                "fill first.")
            return
        figs = [self._cache[self.key_for(btn.subcommand, fhr=h)].fig
                for h in hours]
        bits = [self._region()]
        if self.sector.isEnabled():
            bits.append(self.sector.currentText())
        bits.append(f"F{hours[0]:03d}–F{hours[-1]:03d}")
        started = keep(figs, f"{btn.text()} loop", " · ".join(bits),
                       self._loop_fps(), progress=self._loop_save_progress)
        if not started:
            return
        self.loop_save.setEnabled(False)
        total = len(range(0, SCRUB_HOURS + 1, self._loop_stride_h()))
        gap = ("" if len(hours) == total else
               f" ({len(hours)} of {total} hours drawn — gaps are skipped)")
        self.status.setText(f"🎞 Sending {len(hours)} frames to the product window — "
                            f"{btn.text()}{gap}")

    def _loop_save_progress(self, done, total):
        """The owner's frame-writing narration, on this panel's own bar --
        the save started here and this is where the eyes are. The bar is
        borrowed, not owned: a render in flight keeps it, because the render
        is the longer wait and the one the status line is narrating."""
        if done >= total:
            self.loop_save.setEnabled(True)
            if self._active is None:
                self._bar_stop()
            return
        if self._active is None:
            self._bar_progress(done / max(1, total))
            self.detail.setText(f"writing loop frame {done + 1} of {total}")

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
        self._loop_pause()
        self._sync_region()
        self._drop_prefetch()
        self._show_checked()

    def _on_sector(self):
        self._loop_pause()
        self._sync_buttons()
        self._drop_prefetch()
        self._show_checked()

    def _on_when(self):
        """F-hr or model changed -- same parameter, different chart."""
        self._loop_pause()
        self._sync_scrub()
        self._drop_prefetch()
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

    def _on_param(self, btn):
        if not btn.isEnabled():
            btn.setChecked(False)
            return
        # A new parameter is a new fan. Keeping the loop running would flip
        # through frames the new fan mostly does not have yet -- a hold that
        # reads as a hang -- so playback stops and ▶ restarts it on the new
        # parameter's own frames.
        self._loop_pause()
        self._check_only(btn)
        self._browsed = True
        # EVERY click lands on the GLOBE -- analysis and forecast alike. The
        # Browse pane IS the earth; the flat PlateCarree chart of the same
        # product is a thing you MAKE, on the Products page, and 🗺 Chart is
        # the door. A product with no globe form says so and stays put rather
        # than quietly swapping the globe out for a picture.
        if self._globe_click(btn):
            return
        self._no_globe_form(btn)

    def _no_globe_form(self, btn):
        """Say, on the status line, that this product has no globe -- and
        where it is made instead. It does NOT draw a chart over the earth:
        that is the behavior this panel gave up (see _globe_click), and a
        product the globe cannot wear is precisely the one the Products page
        exists for. The shear ladder is the whole of it today."""
        self.status.setText(
            f"⚠ {btn.text()} has no globe form yet — it is a chart. "
            f"🗺 Chart in Products arms it on the Products page, one press "
            f"of Generate away.")

    def _show_checked(self):
        """Put the highlighted parameter back on screen under the new
        where/when -- a region, sector, hour or model change.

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
        # already on screen, the hour and the region are controls for the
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
    def key_for(self, subcommand, fhr=None):
        """Everything that defines a chart, as a hashable. The cache is only
        honest if this carries every input: the same parameter at a different
        sector, hour or model is a DIFFERENT chart, and a key that forgot one
        of those would serve a stale image under the right label."""
        fhr = self._read_fhr() if fhr is None else int(fhr)
        return (self._region(), self.sector.currentText(), subcommand,
                fhr, self.model.currentText() if self.model.isEnabled() else "",
                bool(self.roads.isChecked()),
                # Scoped to the ONE parameter the flag changes. Keying it
                # globally would be honest but wasteful: toggling Boxology
                # would miss the cache for all thirty parameters and refetch
                # every one of them from the model. New members go on the END
                # -- _add and _label_for_key read this tuple positionally.
                bool(self.boxology.isChecked()) and subcommand == "thickness",
                # Scoped the same way, to the four products that draw a
                # temperature fill -- see TEMP_STAMP_PARAMS.
                bool(self.temp_stamps.isChecked())
                and subcommand in TEMP_STAMP_PARAMS)

    def _read_fhr(self):
        """Hours out. ANALYSIS is always 0 -- the box keeps whatever it held so
        switching back to Forecast returns you to the hour you were reading,
        but it cannot speak for the analysis tab."""
        if not self._is_forecast():
            return 0
        raw = (self.fhr.text() or "").strip()
        if not raw:
            return 0
        return int(raw) if raw.isdigit() else None

    def build_command(self, subcommand, fhr=None):
        """(argv, why-not). Mirrors the launcher's dispatch exactly.

        `fhr` names an hour other than the one on screen, which is how the
        forecast tab's hour fan builds a chart for a lead the bar is not
        sitting on."""
        fhr = self._read_fhr() if fhr is None else int(fhr)
        if fhr is None:
            return None, "F-hr must be a whole number of hours (0 or blank = analysis)."
        analysis_key, fcst_key, flag, domains = REGIONS[self._region()]
        args = []
        if self._is_us():
            _label, eng, key = US_SECTORS[self.sector.currentIndex()]
            if eng == "gfs":
                # us_weather_maps.py is GFS at --fhr N for analysis and
                # forecast alike, exactly like every OCONUS adapter.
                script_key = "us_maps"
                args += ["--sector", key]
            elif fhr > 0:
                script_key = fcst_key          # a model run, not an analysis
                model = self.model.currentText()
                cap = FCST_MODELS.get(model, 384)
                if fhr > cap:
                    return None, (f"{model} only runs to F{cap:03d}; "
                                  f"F{fhr:03d} is past its horizon.")
                args += ["--model", (blend_base_for(fhr) if model == FCST_BLEND
                                     else FCST_MODEL_ARG.get(model, "gfs"))]
                if key:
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
        if fhr > 0:
            args += ["--fhr", str(fhr)]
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
        # the other twenty-six argvs never carry a flag they ignore.
        if subcommand in TEMP_STAMP_PARAMS and self.temp_stamps.isChecked():
            args.append("--temp-stamps")
        script = self.script_for(script_key)
        if not script:
            return None, f"Script not found for '{script_key}'."
        return [script, subcommand] + args, None

    def _show(self, btn):
        """Show a parameter: instantly from cache, or queue it at the front."""
        key = self.key_for(btn.subcommand)
        if key[3] is None:
            self.status.setText("⚠ F-hr must be a whole number of hours "
                                "(0 or blank = analysis).")
            return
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
        fhr = self._read_fhr()
        bits.append(f"F{fhr:03d}" if fhr else "analysis")
        return " · ".join(bits)

    def _queue_prefetch(self):
        """Queue the work that makes the next thing you do instant.

        On the ANALYSIS tab that is the rest of the category, exactly as it has
        always been: the category on screen is the one you are about to click
        in.

        On the FORECAST tab the hour fan comes FIRST -- the same product at
        every other hour the bar reaches, nearest hour first. A scrubber whose
        hours are not already drawn is a spinner with a handle on it, and the
        hour you are most likely to want next is the one beside the one you are
        on. The category still follows, behind the fan.

        Only after the user has clicked something -- opening the window should
        not start pulling twenty model fields on its own."""
        if not (self.prefetch.isChecked() and self._user_clicked):
            return
        cur = self._checked()
        if cur is None:
            return

        def _add(key):
            if key[3] is None or key in self._cache or key in self._queue \
                    or key == self._active:
                return
            self._queue.append(key)

        if self._is_forecast():
            here = self._read_fhr()
            if here is not None:
                for off in sorted((h for h in range(0, SCRUB_HOURS + 1)
                                   if h != here), key=lambda h: abs(h - here)):
                    _add(self.key_for(cur.subcommand, fhr=off))

        cat = self._category()
        for b in self.buttons.get(cat, []):
            # isHidden(), not isVisible(): a widget on a tab page reports
            # isVisible() False whenever ANOTHER tab is on top, and the whole
            # window reports False while it is minimized. Either would quietly
            # switch prefetch off exactly when it is doing its job.
            if not b.isEnabled() or b.isHidden():
                continue
            _add(self.key_for(b.subcommand))
        self._pump()

    def _drop_prefetch(self):
        """Forget everything queued. Called whenever the sector, hour, model or
        category changes -- those jobs are for a chart nobody is looking at any
        more. The one already RUNNING is left alone: it cannot be cancelled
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

    def _browse_target(self):
        """The absolute hour the Browse pane is pointed at, or None for the
        live analysis.

        ONE CLOCK, TWO DIALS. On the Analysis tab the globe's own time rail
        owns it and the F-hr box means nothing. On the Forecast tab the F-hr
        box owns it: F+12 is the top of this hour plus twelve, on the same
        absolute grid every built frame files under -- so the rail and the box
        can never be parked on two different skies. F000 on the Forecast tab
        IS the analysis, and goes home to the live page rather than asking the
        archive for an hour that has not finished happening."""
        if not self._is_forecast():
            return self._globe_when
        fhr = self._read_fhr()
        if not fhr:
            return None
        return self._globe_base_hour() + timedelta(hours=fhr)

    def _globe_click(self, btn):
        """Route one parameter click onto the globe. Returns False when the
        product has no globe form (the caller says so). The newest built page
        for the product shows instantly; with nothing on disk the build
        starts, under all the usual engine guards.

        EVERY click, on both tabs. This used to be the analysis road only and
        a forecast click drew a flat PlateCarree chart over the earth -- Evan,
        2026-09-15: "keep the globe in the GUI view here... the image will be
        produced in the products tab instead of the browse tab". So the
        forecast hour aims the globe now (see _browse_target) and the chart is
        made on the Products page (see _chart_in_products)."""
        sub = getattr(btn, "subcommand", None)
        try:
            import fb_meso_global
            if not (sub and fb_meso_global.supports(sub)):
                return False
        except Exception:                                     # noqa: BLE001
            return False
        if self._is_forecast() and self._read_fhr() is None:
            # Handled, not declined: falling through here would send a
            # half-typed hour down the chart road, which is the one road this
            # panel no longer has.
            self.status.setText("⚠ F-hr must be a whole number of hours "
                                "(0 or blank = analysis).")
            return True
        target = self._browse_target()
        if target is not None:
            # Parked -- on the rail, or on the forecast tab's own hour. A
            # parameter click browses THAT hour: switching products must not
            # silently snap the clock back to now. ⦿ Now is the way home.
            self._globe_go(target, btn=btn)
            return True
        if self._globe_when is not None:
            # Forecast tab, F000: the box says analysis, so the rail has to
            # let go of whatever hour it was holding or the pane would keep
            # showing a frame the controls no longer name.
            self._globe_when = None
            self._globe_time_label()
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

    def _globe_time_limits(self):
        """(past_h, future_h) — fb_meso_global's own windows when it
        imports, the module constants when it cannot."""
        try:
            import fb_meso_global as g
            return int(g.PAST_LIMIT_H), int(g.FUTURE_LIMIT_H)
        except Exception:                                     # noqa: BLE001
            return GLOBE_TIME_PAST_H, GLOBE_TIME_FUTURE_H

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
        words — see _globe_go)."""
        base = self._globe_when or self._globe_base_hour()
        target = base + timedelta(hours=int(hours))
        btn = self._checked()
        sub = getattr(btn, "subcommand", None) if btn is not None else None
        try:
            import fb_meso_global
            hop = timedelta(hours=1 if hours > 0 else -1)
            for _ in range(int(getattr(fb_meso_global, "GFS_STEP_H", 3))):
                if not (sub and fb_meso_global.hour_served(
                        sub, target, self._globe_model)):
                    break
                target += hop
        except Exception:                                     # noqa: BLE001
            pass
        now = datetime.now(timezone.utc)
        past_h, fut_h = self._globe_time_limits()
        if target < now - timedelta(hours=past_h):
            self.status.setText(
                f"⚠ {target:%d %b %HZ} is behind the archive window — "
                f"UCAR's Best series keeps about {past_h} hours.")
            return
        if target > now + timedelta(hours=fut_h):
            self.status.setText(
                f"⚠ {target:%d %b %HZ} is beyond the GFS's {fut_h}-hour "
                f"horizon.")
            return
        self._globe_go(target)

    def _globe_now(self):
        """⦿ Now: back to the live analysis, the path the rail stepped
        away from — untouched, constantly refreshed, overlays allowed."""
        self._globe_play_stop()
        self._globe_when = None
        self._globe_time_label()
        btn = self._checked()
        if btn is not None and self._globe_click(btn):
            return
        self._reopen_globe()

    def _globe_when_words(self, target):
        """One phrase saying what a frame claims: the valid hour, the lead
        from now, and which side of the model's own now it sits on."""
        now = datetime.now(timezone.utc)
        dh = int(round((target - now).total_seconds() / 3600.0))
        side = "GFS forecast" if dh > 0 else "archive"
        return f"valid {target:%a %d %b %HZ} ({dh:+d} h, {side})"

    def _globe_time_label(self):
        """The rail's readout, beside the buttons."""
        lab = getattr(self, "_globe_time_lab", None)
        if lab is None:
            return
        tag = {"gfs": " · GFS", "ecmwf": " · ECMWF"}.get(
            self._globe_model, "")
        if self._globe_when is None:
            lab.setText("⦿ live analysis")
        else:
            now = datetime.now(timezone.utc)
            dh = int(round((self._globe_when - now).total_seconds()
                           / 3600.0))
            lab.setText(f"🕐 {self._globe_when:%a %d %b %HZ} "
                        f"({dh:+d} h{tag})")

    def _sync_model_rail(self):
        """Fill the picked model's row and empty the others. The rows are a
        VIEW of _globe_model, not a second copy of it — every path that
        changes the model comes through _globe_model_pick, and this is what
        that path repaints."""
        for value, row in getattr(self, "model_rows", {}).items():
            row.setChecked(value == self._globe_model)

    def _globe_model_pick(self, text):
        """The model changed. A parked rail lands the SAME hour on the new
        model straight away (its frame off disk, or a build) — snapped back
        to the model's own grid when the parked hour is one it does not post
        (ECMWF has no hourly rungs). Live stays live: the picker governs the
        browsed frames, and the live page IS the blend.

        Takes either the stored value ("ecmwf", from a rail row) or the
        display label ("ECMWF"), so the rows and any other surface that names
        a model can both call it."""
        raw = str(text).strip().lower()
        m = next((v for _l, v, _n in GLOBE_MODELS if raw in (v, _l.lower())),
                 "blend")
        if m == self._globe_model:
            self._sync_model_rail()       # a re-click must not empty the row
            return
        self._globe_play_stop()
        self._globe_model = m
        self._sync_model_rail()
        self._globe_time_label()
        if self._globe_when is None:
            if m != "blend":
                self.status.setText(
                    f"🕐 {text} rides the time rail — step ◄ ► (or ▶) to "
                    f"see its frames; ⦿ live stays the FrostByte Blend.")
            return
        target = self._globe_when
        btn = self._checked()
        sub = getattr(btn, "subcommand", None) if btn is not None else None
        try:
            import fb_meso_global
            for _ in range(int(getattr(fb_meso_global, "GFS_STEP_H", 3))):
                if not (sub and fb_meso_global.hour_served(sub, target, m)):
                    break
                target -= timedelta(hours=1)
        except Exception:                                     # noqa: BLE001
            pass
        self._globe_go(target)

    def _globe_go(self, target, btn=None):
        """Land the pane on the checked product at `target`: the built
        frame off disk when one exists, else a launcher subprocess build
        that lands here when done (the status line narrates the wait).
        Sets the parked hour either way, so stepping again walks on from
        where you aimed, found or not. Deliberate navigation, so a running
        ▶ loop stops here — manual control always wins the timer."""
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
            return
        # Hours a product cannot honestly wear are refused HERE, in words,
        # before a subprocess is ever spawned to fail — the parcel and
        # composite families keep the 3-hour ladder (see fb_meso_global.
        # hour_served, which is offline on purpose).
        try:
            import fb_meso_global
            why = fb_meso_global.hour_served(sub, target, self._globe_model)
        except Exception:                                     # noqa: BLE001
            why = ""
        if why:
            self.status.setText(f"🕐 {why}.")
            return
        self._globe_when = target
        self._globe_time_label()
        owner = self._owner
        model = self._globe_model
        stamp = target.strftime("%Y%m%d%H")
        find = getattr(owner, "_mapwin_globe_frame_path", None)
        path = find(sub, stamp, model) if callable(find) else None
        if path and self.show_globe(path):
            self.status.setText(
                f"🕐 {btn.text()} — {self._globe_when_words(target)}.")
            return
        build = getattr(owner, "_mapwin_globe_frame_build", None)
        if not callable(build):
            self.status.setText(
                "⚠ The time rail needs the launcher's frame builder, "
                "which is not available here.")
            return
        self.status.setText(
            f"🕐 Building {btn.text()} {self._globe_when_words(target)} — "
            f"a few minutes in the background; it lands here when done.")

        def _landed(fpath, err):
            if self._globe_when != target or self._globe_model != model:
                return                     # the rail moved on; say nothing
            if err:
                self.status.setText(f"⚠ Time rail: {err}")
                return
            cur = self._checked()
            if getattr(cur, "subcommand", None) == sub and fpath \
                    and self.show_globe(fpath):
                self.status.setText(
                    f"🕐 {btn.text()} — "
                    f"{self._globe_when_words(target)}.")

        build(sub, stamp, _landed, model)

    def globe_frames_wanted(self):
        """(subcommand, stamp) pairs the background rota may pre-build.

        Parked: the product's two neighboring hours, so the next step in
        either direction is already on disk. PLAYING: every rung of the
        loop window (a day either side of now, the SPC-style sweep),
        nearest hours first so the loop grows from the middle out — the
        rota skips the built ones, so this is the want list, not a build
        order. Empty when the rail is live and quiet — the fan is only
        warmed for someone actually browsing."""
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
        past_h, fut_h = self._globe_time_limits()
        lo = now - timedelta(hours=past_h)
        hi = now + timedelta(hours=fut_h)
        model = self._globe_model
        if self._globe_playing:
            base = self._globe_base_hour()
            rungs = [base + timedelta(hours=h)
                     for h in range(-GLOBE_LOOP_BACK_H,
                                    GLOBE_LOOP_FWD_H + 1,
                                    GLOBE_TIME_STEP_H)]
            rungs.sort(key=lambda t: abs((t - now).total_seconds()))
            # hour_served keeps the want honest: a parcel product's loop
            # wants only its 3-hourly rungs (ECMWF's likewise), so no
            # background build is ever spent on an hour that refuses
            return tuple((sub, t.strftime("%Y%m%d%H"), model)
                         for t in rungs
                         if lo <= t <= hi and not served(sub, t, model))
        # Parked: the next served hour out in each direction — the hourly
        # neighbor for most products, the next 3-hourly rung for a parcel
        # product or an ECMWF pick (whose in-between hours decline).
        step3 = int(getattr(fb_meso_global, "GFS_STEP_H", 3))
        out = []
        for sign in (1, -1):
            for mag in range(GLOBE_TIME_STEP_H,
                             GLOBE_TIME_STEP_H + step3):
                t = self._globe_when + timedelta(hours=sign * mag)
                if lo <= t <= hi and not served(sub, t, model):
                    out.append((sub, t.strftime("%Y%m%d%H"), model))
                    break
        return tuple(out)

    # -- ▶ loop playback over the built frames -----------------------------
    # The forecast bar's player contract, kept exactly: a consumer of what
    # is on disk, never a producer — ▶ arms the WANT (globe_frames_wanted
    # above) and the background rota does the building, one subprocess at a
    # time, while the loop flips through whatever exists and grows as
    # frames land. The camera survives every flip because show_globe's
    # payload-swap road replaces the data and nothing else.
    def _globe_frames(self):
        """The built frames for the checked product ON the picked model,
        [(stamp, path), ...] stamp-ordered — the launcher owns the disk,
        so it answers; the loop plays one model's set list, never a mix
        of solutions wearing one product's name."""
        btn = self._checked()
        sub = getattr(btn, "subcommand", None) if btn is not None else None
        if not sub:
            return []
        lst = getattr(self._owner, "_mapwin_globe_frame_list", None)
        lst = lst(sub, self._globe_model) if callable(lst) else None
        return list(lst or [])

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
        n = len(self._globe_frames())
        self.status.setText(
            f"▶ Looping {n} built hour{'s' if n != 1 else ''}"
            + ("" if n >= 2 else " — nothing to flip between yet")
            + "; the missing −24 h…+24 h rungs build in the background "
              "(🔁 Auto) and join the loop as they land.")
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
        self._globe_when = when
        self._globe_time_label()
        self.show_globe(nxt[1])

    def _chart_in_products(self):
        """Hand the checked parameter to the PRODUCTS page and go there.

        The flat PlateCarree chart is not browsed into any more -- it is made,
        and the launcher is where things are made (Evan, 2026-09-15: "the
        image will be produced in the products tab instead of the browse
        tab"). This arms that page's row on exactly what is on screen here --
        region, sector, hour, model, product -- raises it and flashes the
        picker, leaving one press of Generate. It does NOT press it: spending
        a render is the launcher's own decision to take, and a button on
        another view must not make it for you.

        With no launcher behind the panel (a bare MesoPanel in a test, a host
        with no Products page) it falls back to drawing in the chart pane,
        which is what this button did before -- degrade, never dead-end."""
        btn = self._checked()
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
        sector = None
        if self._is_us():
            sector = US_SECTORS[self.sector.currentIndex()][2]
        ok, why = arm(btn.subcommand, self._region(), sector,
                      self._read_fhr() if self._is_forecast() else 0,
                      self.model.currentText())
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
        # Which products ride the globe is fb_meso_global's call (the whole
        # upper-air family; surface/thermo have no data path yet) — asked
        # HERE so an unsupported click answers on the status line instead of
        # spawning a worker to fail two minutes later.
        try:
            import fb_meso_global
            ok = bool(sub) and fb_meso_global.supports(sub)
        except Exception:                                     # noqa: BLE001
            ok = False
        if not ok:
            self.status.setText(
                f"⚠ {btn.text() if btn is not None else 'That product'} has "
                f"no globe form yet — the Upper Air products do.")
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
                self.status.setText(f"⚠ Global: {err}")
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
            self._globe_keep_btn = QPushButton(
                "\U0001f4be Save to output folder")
            self._globe_keep_btn.setCursor(Qt.CursorShape.PointingHandCursor)
            self._globe_keep_btn.clicked.connect(self._keep_globe)
            # THE TIME RAIL: the same product at another hour. Buttons, not
            # a slider — every position is a globe build (the rota warms the
            # neighbors, so a step is usually instant; a cold one says it is
            # building and lands when done). The cluster wears the forecast
            # bar's player shape — ⏮ ◄ ▶ ► ⏭ — with the jumps standing in
            # for first/last (a loop that wraps has no ends to jump to, but
            # a day is still a day). ⦿ Now returns to the live analysis
            # path untouched.
            def _tbtn(glyph, tip, hours):
                b = QPushButton(glyph)
                b.setCursor(Qt.CursorShape.PointingHandCursor)
                b.setToolTip(tip)
                b.clicked.connect(lambda _c=False, h=hours:
                                  self._globe_step(h))
                bar.addWidget(b)
                return b
            # THE MODEL PICKER used to be a 90px combo here. It is the
            # rail's own COD-style menu now (see _build_strip): a toolbar
            # combo above a chart is a control you have to already know is
            # there, and "which model am I looking at" is a question the
            # column beside the earth should answer at a glance.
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
                "product's BUILT hours oldest to newest, wrapping — "
                "yesterday's analyses into tomorrow's forecast, the camera "
                "holding across flips. A consumer, never a builder: the "
                "missing hours a day either side of now fill in the "
                "background (🔁 Auto) and join the loop as they land.")
            self.globe_time_play.clicked.connect(self._globe_play_toggle)
            bar.addWidget(self.globe_time_play)
            self.globe_time_fwd = _tbtn(
                "►", "Step an hour forward. Past the newest run this is "
                "the model's forecast — single-model, GFS, and the source "
                "line says so; hourly steps reach about 120 h out, the "
                "3-hour ladder the rest of the way.", GLOBE_TIME_STEP_H)
            self.globe_time_fwd_day = _tbtn(
                "⏭", f"Jump {GLOBE_TIME_JUMP_H} hours into the forecast "
                f"(GFS runs out {GLOBE_TIME_FUTURE_H} hours).",
                GLOBE_TIME_JUMP_H)
            self.globe_time_now = QPushButton("⦿ Now")
            self.globe_time_now.setCursor(Qt.CursorShape.PointingHandCursor)
            self.globe_time_now.setToolTip(
                "Back to the live analysis — the constantly refreshed page "
                "the time rail stepped away from. Stops the loop.")
            self.globe_time_now.clicked.connect(self._globe_now)
            bar.addWidget(self.globe_time_now)
            self.globe_time_speed = QPushButton(
                GLOBE_LOOP_SPEEDS[self._globe_play_speed_idx][1])
            self.globe_time_speed.setFixedWidth(34)
            self.globe_time_speed.setCursor(
                Qt.CursorShape.PointingHandCursor)
            self.globe_time_speed.setToolTip(
                "Playback speed (cycles 1x, 2x, 4x). Capped below the "
                "chart fan's 8x: every flip here ships a whole globe "
                "payload into the live page, not a cached pixmap.")
            self.globe_time_speed.clicked.connect(self._globe_play_speed)
            bar.addWidget(self.globe_time_speed)
            self._globe_time_lab = QLabel("")
            self._globe_time_lab.setObjectName("Muted")
            bar.addWidget(self._globe_time_lab)
            self._globe_time_label()
            bar.addStretch(1)
            bar.addWidget(self._globe_keep_btn)
            v.addLayout(bar)
            v.addWidget(web, 1)
            self._globe_pane, self._globe_web = pane, web
            sig = getattr(web, "loadFinished", None)
            if hasattr(sig, "connect"):
                sig.connect(self._globe_load_done)
                self._globe_watches_load = True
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
        is_prev = getattr(owner, "_is_preview_path", None)
        self._set_globe_saved(not is_prev(path) if is_prev else False)
        # A SHIPPED page must never pass for current weather. It is a real
        # map of the right product -- which is what makes a first launch open
        # on something rather than nothing -- but it is the sky on the day
        # the installer was cut, and the only person who can tell is the one
        # reading the header. Say it outright for as long as it is up; the
        # refresh replaces it within the minute and the line goes with it.
        if getattr(owner, "is_seed_globe", lambda p: False)(path):
            self.status.setText(
                "\U0001f310 Shipped sample — this is the sky from the day "
                "this build was made, not live weather. A current one is "
                "building now and will replace it.")
        self.stack.setCurrentWidget(self._globe_pane)
        self._globe_hold = True
        return True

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
        self._push_globe_iso()
        self._push_globe_roads()
        self._push_globe_overlay()
        self._push_globe_overlay_layers()

    _DATA_TAG = '<script type="application/json" id="fb-data">'

    @classmethod
    def _split_baked(cls, html):
        """A baked page as (viewer, payload): everything that DRAWS, and the
        JSON blob it draws. Raises ValueError when the page carries no
        payload tag, which is the caller's cue that it cannot be swapped."""
        i = html.index(cls._DATA_TAG) + len(cls._DATA_TAG)
        j = html.index("</script>", i)
        return html[:i] + html[j:], html[i:j].strip()

    @classmethod
    def _viewer_sig(cls, path):
        """Fingerprint of the VIEWER a built page carries — the file with its
        payload cut out, so two pages of the same vintage match however
        different their weather is. None when the page cannot be read or has
        no payload tag."""
        import hashlib
        try:
            with open(path, "r", encoding="utf-8") as fh:
                viewer, _blob = cls._split_baked(fh.read())
        except (OSError, ValueError):
            return None
        return hashlib.blake2b(viewer.encode("utf-8", "replace"),
                               digest_size=16).hexdigest()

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
        load, once, the first time a newer viewer shows up."""
        if not self._globe_web_ready or self._globe_web is None:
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
            import hashlib
            sig = hashlib.blake2b(viewer.encode("utf-8", "replace"),
                                  digest_size=16).hexdigest()
            if sig != self._globe_sig:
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
                    f"\U0001f4f8 Sent to the product window \u2014 {label}, in the "
                    f"Minimal plate")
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
            self.status.setText(f"\U0001f4be Sent to the product window — {label}")
        else:
            self.status.setText(f"⚠ Could not send {label} to the product window.")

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

    def _set_globe_saved(self, saved):
        if self._globe_keep_btn is None:
            return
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
                "Global builds one.")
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
        # The hour comes off the KEY: a prefetched lead is not the lead the bar
        # is on, and trusting the widget here would draw the same chart two
        # dozen times under two dozen labels.
        cmd, why = self.build_command(subcommand, fhr=key[3])
        if cmd is None:
            self.status.setText(f"⚠ {why}")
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
        when = "analysis" if not key[3] else f"F{key[3]:03d}"
        return f"{key[2]} {when} ({key[1]})"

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

    def _on_saved_look(self, _i):
        """Report the pick to the owner, which syncs the Products page's twin
        combo and persists the choice. A standalone panel (no owner hooks)
        just keeps its local state -- the combo itself is the truth
        _save_current reads either way."""
        setter = getattr(self._owner, "set_saved_look", None)
        if callable(setter):
            setter(self.saved_look.currentData())

    def _save_current(self):
        """Keep the chart on screen, styled per the Saved-look dropdown.

        MINIMAL hands the on-screen figure to the Preview deck's scratch.
        Reuses the launcher's own keep-a-preview machinery via the owner,
        the same way _on_map_click reuses its point-inspect menu -- so a
        chart saved from here is indistinguishable downstream from one a
        launcher run produced: same scratch, same deck, same Save button.

        BROADCAST (TV) queues the same chart as a launcher job instead. The
        figure on screen is the LITE render and cannot be restyled after the
        fact -- the plate, watermark and layout decisions all happen at draw
        time -- so the honest broadcast copy is a fresh subprocess render,
        which also files it exactly the way a Products-page Generate would.
        `interactive=False` pins the run static: an explicit save must
        produce a file even while Live-figures mode is on.

        THE GLOBE is this panel's main view, and an analysis click routes
        there instead of drawing a chart (_globe_click returns before
        _show), so there is normally NO figure behind it -- this used to
        read `page is None` and return, silently, which made the button
        dead in the mode the panel opens in. Save saves WHAT IS ON SCREEN:
        the globe when the globe is up, through the same _keep_globe its
        own chrome button uses, so either button leaves the same file and
        the same "✓ Saved" state. Broadcast still re-renders the selected
        product as a launcher job -- that path never needed the figure,
        only the checked button, and the old early return killed it too.
        Every remaining way out says why."""
        page = getattr(self._page_widget, "_fb_page", None)
        btn = self._checked()
        label = (btn.text() if btn is not None
                 else (page.title if page is not None else "this view"))
        if self.saved_look.currentData() == "tv":
            spawn = getattr(self._owner, "_spawn_job", None)
            if callable(spawn):
                if btn is None:
                    self.status.setText("⚠ Pick a parameter first — the "
                                        "broadcast save re-renders it.")
                    return
                if page is None and not self._showing_globe():
                    # An EMPTY panel must not kick off a launcher job for a
                    # product nobody has looked at. A globe counts as
                    # looked at: the branch re-renders the checked button,
                    # not the figure, so it never needed one.
                    self.status.setText("⚠ Nothing on screen yet — click a "
                                        "parameter first.")
                    return
                cmd, why = self.build_command(btn.subcommand)
                if cmd is None:
                    self.status.setText(f"⚠ {why}")
                    return
                spawn([sys.executable] + cmd,
                      output_image_name="DYNAMIC_CONUS", interactive=False)
                self.status.setText(f"\U0001f4fa Rendering a broadcast copy "
                                    f"of {label} — watch the Jobs dock.")
                return
            # No launcher to hand it to (standalone panel): fall through and
            # save the minimal figure rather than silently doing nothing.
        if self._showing_globe():
            self._keep_globe_preview(label)
            return
        if page is None:
            self.status.setText(
                "⚠ Nothing to save yet — click a parameter, or \U0001f5fa "
                "Chart to draw one.")
            return
        keep = getattr(self._owner, "_keep_mesoanalysis_preview", None)
        if not callable(keep):
            self.status.setText("⚠ No product window to save into.")
            return
        path = keep(page.fig, label, self._where())
        if path:
            self.status.setText(f"\U0001f4be Sent to the product window — {label}")
        else:
            self.status.setText(f"⚠ Could not send {label} to the product window.")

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
        self.popout_btn.setText("\u29c9 Pop out")
        self.show()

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
