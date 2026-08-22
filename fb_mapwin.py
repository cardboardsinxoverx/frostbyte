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
The Regional Maps tab is for MAKING a chart: set pickers, press Generate, get a
PNG. That is the right shape when the output is a file you are going to hand to
someone. It is the wrong shape for the thing a forecaster actually does most of
the time, which is look -- 500 vorticity, then 300 jet, then surface, then back
to 500, walking the levels to build a picture. Through a launcher that is four
round trips and the chart you were comparing against is gone.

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
from collections import OrderedDict, deque
from datetime import datetime, timedelta, timezone

os.environ.setdefault("QT_API", "pyqt6")

from PyQt6.QtCore import Qt, QTimer
from PyQt6.QtWidgets import (QWidget, QVBoxLayout, QHBoxLayout, QGridLayout,
                             QLabel, QPushButton, QComboBox, QSlider,
                             QTabWidget, QStackedWidget, QSizePolicy,
                             QCheckBox, QFrame, QProgressBar)

from interactive_viewer import PageView, fit_map, is_fitted, _iter_geoaxes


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
        ("850 mb Dewpoint",                "dew850",    "any"),
        ("850 mb Wind",                    "wind850",   "any"),
        ("850 mb RH",                      "rh850",     "any"),
        ("850 mb Moisture Adv",            "mAdv850",   "any"),
        ("850 mb Temp Adv",                "tAdv850",   "any"),
        ("700 mb Temperature",             "temp700",   "any"),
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
])

# The time bar reaches this far either side of now, in hours. Both halves are
# real engine features, not interpolation: BACKWARD is weather_maps' --past
# (archived analysis hours off UCAR's Best time series, good for ~72 h -- see
# _PAST_MAX there), FORWARD is --fhr. 24 each way is the span that answers "what
# just happened / what happens next" without turning the bar into a calendar.
SCRUB_HOURS = 24

# Only the RAP engine has an archive to scroll. Every regional adapter takes
# --fhr but none takes --past, so OFF those sectors the bar's negative half is
# not a feature that is switched off -- it is a chart that cannot be drawn, and
# the range clamps to 0..+24 rather than offering an hour that would fail.
# FORWARD HOURS: which model the blend is based on.
#
# This is a BASE, not a replacement for the blend. forecast_maps patches
# wm.fetch_upper_air_model to the model named here and then calls the SAME
# wm.blend_upper_air_models the analysis uses, so the high-res tier still rides
# on top -- the picker never chose "which model", it chose which model the
# mixture is built on.
#
# High-res near, global far, with the boundary set by what HRRR actually posts:
# every HRRR cycle runs to F18, and ONLY the synoptic 00/06/12/18Z cycles
# extend to F48 (forecast_maps._cycle_max_fhr is the authority on this -- the
# rule is restated here, not re-derived, because the panel has to choose before
# the engine is loaded). Off-synoptic, a lead past 18 falls to the global
# rather than asking HRRR for an hour it never posted.
FCST_BASE_NEAR = "hrrr"
FCST_BASE_FAR = "gfs"
HRRR_HOURLY_MAX = 18      # every cycle posts at least this far
HRRR_SYNOPTIC_MAX = 48    # 00/06/12/18Z go this far
HRRR_LATENCY_H = 2        # assume the newest posted cycle is this old; erring
                          # late only ever falls back to the global, which
                          # draws, where erring early asks for a missing hour


class ChartClock:
    """Which hour the panel is drawing, as an offset from the CURRENT hour.

    Lifted from fb_live_sky.SkyClock, minus everything that only makes sense
    for a continuous sky: no rate, no pause. Charts exist on whole hours, so
    this holds an integer offset and derives the valid time from the wall clock
    every time it is asked -- which is what makes the bar self-updating. Nothing
    caches "now": at 13:59 offset -3 means 11Z, and one minute later the SAME
    offset means 12Z, because the anchor is read fresh (see MesoPanel._on_hour).

    `span` is the reach either side; `floor` clamps the past end to 0 on the
    regions whose engine has no archive.
    """

    def __init__(self, span=SCRUB_HOURS):
        self.span = int(span)
        self.floor = -int(span)
        self.offset = 0

    @staticmethod
    def anchor():
        """The wall-clock hour the bar is centred on, as aware UTC."""
        return datetime.now(timezone.utc).replace(minute=0, second=0,
                                                  microsecond=0)

    def valid(self):
        """The instant the chart on screen is valid for."""
        return self.anchor() + timedelta(hours=self.offset)

    def stamp(self, offset=None):
        """The valid hour as a cache-safe string. In the key, so a chart drawn
        an hour ago cannot be served for the same slider position now -- the
        offset is the same, the valid time is not. `offset` names an hour other
        than the one on screen, which is how the hour prefetch builds keys for
        charts the slider is not sitting on."""
        off = self.offset if offset is None else int(offset)
        return (self.anchor() + timedelta(hours=off)).strftime("%Y%m%d%H")

    @classmethod
    def offset_of(cls, stamp):
        """Inverse of stamp(): how far the hour a stamp names is from the
        CURRENT hour. Queued work is re-read through this rather than
        remembering the offset it was queued at, so a job that sat in the queue
        across an hour boundary renders the hour it is now -- the whole point
        of keying on valid time."""
        v = datetime.strptime(stamp, "%Y%m%d%H").replace(tzinfo=timezone.utc)
        return int(round((v - cls.anchor()).total_seconds() / 3600.0))

    def in_range(self, offset):
        return self.floor <= int(offset) <= self.span

    def set_offset(self, hours):
        self.offset = max(self.floor, min(self.span, int(hours)))
        return self.offset

    def set_floor(self, floor):
        """Set how far back the bar may reach (0 where there is no archive),
        pulling the current offset along if it is now out of range."""
        self.floor = max(-self.span, min(0, int(floor)))
        self.offset = max(self.floor, self.offset)

    def reset(self):
        self.offset = 0

    def label(self):
        """What the bar says: the valid hour, and how far that is from now."""
        v = self.valid().strftime("%d/%HZ")
        if self.offset == 0:
            return f"{v}  \u00b7  analysis"
        sign = "+" if self.offset > 0 else "\u2212"
        word = "forecast" if self.offset > 0 else "archived"
        return f"{v}  \u00b7  {sign}{abs(self.offset)} h {word}"

# How many drawn figures to hold. Each is a live matplotlib canvas of roughly
# 8 MB, so this is a memory budget, not a guess: ~500 MB at the cap. Sized to
# hold ONE product across the whole time bar (49 hours) with room to spare,
# because that is what the hour prefetch fills it with -- at the old cap of 16
# the fan-out evicted its own early hours before the slider ever reached them,
# and dragging back through them re-rendered every one.
CACHE_MAX = 64

PARAM_COLUMNS = 6          # buttons per row in a category tab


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

    A PANEL and not a window, because it lives in the launcher's own tab bar --
    that is the one place it cannot be missed, and it keeps the Regional Maps
    tab exactly as it was so the save-a-PNG workflow is untouched. \u29c9 Pop out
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

        # Time. `_scrubbing` is the drag latch: dragging the handle across
        # forty-eight hours would otherwise queue forty-eight renders, so the
        # label follows the handle live and only the RELEASE draws.
        self.clock = ChartClock()
        self._scrubbing = False

        root = QVBoxLayout(self)
        root.setContentsMargins(6, 6, 6, 6)
        root.setSpacing(5)

        root.addLayout(self._build_strip())
        root.addWidget(self._build_timebar())
        root.addWidget(self._build_categories())
        root.addWidget(self._build_status())
        root.addWidget(self._build_map(), 1)

        # Signals last, and deliberately so. Building the tabs fires
        # currentChanged as the first tab is added, and building the strip
        # fires currentIndexChanged as each combo is filled -- both land in
        # slots that read the status bar, which is built after them. Wiring
        # here means no slot can run against a half-built window.
        self.region.currentIndexChanged.connect(self._on_region)
        self.sector.currentIndexChanged.connect(self._on_sector)
        self.prefetch.toggled.connect(self._on_prefetch_toggled)
        self.tabs.currentChanged.connect(self._on_category)
        self.scrub.sliderPressed.connect(self._scrub_start)
        self.scrub.sliderReleased.connect(self._scrub_end)
        self.scrub.valueChanged.connect(self._on_scrub)
        self.now_btn.clicked.connect(self._on_now)

        self._sync_region()
        self._select_default()

        # The hour hand. Checked once a minute rather than scheduled for the
        # top of the hour: a laptop that suspends through 03Z wakes with a
        # timer that never fired, and a poll notices the jump the first time it
        # runs. One comparison a minute costs nothing.
        self._hour = self.clock.anchor()
        self._hour_timer = QTimer(self)
        self._hour_timer.setInterval(60_000)
        self._hour_timer.timeout.connect(self._on_hour)
        self._hour_timer.start()

    # -- construction ----------------------------------------------------
    def _build_strip(self):
        """Sector strip: region and sector. Everything that says WHERE, in one
        row, so the tabs below are purely WHAT. There is no WHEN any more --
        the panel draws the analysis, full stop."""
        row = QHBoxLayout()
        row.setSpacing(6)

        row.addWidget(QLabel("Region"))
        self.region = QComboBox()
        self.region.addItems(list(REGIONS))
        self.region.setMinimumWidth(150)
        row.addWidget(self.region)

        row.addWidget(QLabel("Sector"))
        self.sector = QComboBox()
        self.sector.setMinimumWidth(190)
        row.addWidget(self.sector)

        row.addStretch(1)

        self.fit_btn = QPushButton("\u2922 Fit")
        self.fit_btn.setEnabled(False)
        self.fit_btn.setToolTip(
            "Put the chart back to the framing the product drew it at.\n"
            "Grayed out until you have zoomed or panned. Not the toolbar's "
            "Home \u2014 that replays a stack the wheel never pushes onto.")
        self.fit_btn.clicked.connect(self.fit_view)
        row.addWidget(self.fit_btn)

        self.collapse_btn = QPushButton("\u25b4 Hide controls")
        self.collapse_btn.setToolTip(
            "Fold the parameter tabs away and give the whole pane to the "
            "chart. The sector strip stays, so you can still change where and "
            "when without unfolding.")
        self.collapse_btn.clicked.connect(self.toggle_controls)
        row.addWidget(self.collapse_btn)

        # \u29c9 Pop out: the same widget, reparented into a window of its own.
        # The tab is where you find it; the window is where you read a chart at
        # full screen. Mirrors sector_map's pop-out on the satellite panel.
        self.popout_btn = QPushButton("\u29c9 Pop out")
        self.popout_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.popout_btn.setToolTip(
            "Detach this panel into its own window \u2014 minimize, maximize and "
            "park it on a second screen. Press again to put it back in the tab.")
        self.popout_btn.clicked.connect(self.toggle_popout)
        row.addWidget(self.popout_btn)

        self.prefetch = QCheckBox("Prefetch")
        self.prefetch.setChecked(True)
        self.prefetch.setToolTip(
            "Quietly draw the rest of this tab's parameters in the background "
            "so clicking through them is instant. Turn it off on a slow or "
            "metered connection — each chart is a fresh model fetch.")
        row.addWidget(self.prefetch)

        # Roads goes LAST, after Prefetch, and that ordering is load-bearing.
        # _ui_state_slots identifies a saved widget by its INDEX in the layout
        # tree, so inserting a checkbox ahead of an existing one hands the
        # newcomer the old one's saved value: Roads was coming up checked
        # because it inherited Prefetch's stored True, and Prefetch -- shifted
        # to a slot with nothing saved for it -- fell back to its default and
        # hid the swap. Appending leaves every existing path untouched.
        self.roads = QCheckBox("Roads")
        self.roads.setChecked(False)
        self.roads.setToolTip(
            "Draw the road network under the chart. OFF by default now: at "
            "synoptic scale it is a bright mesh over the field you opened the "
            "chart to read.")
        self.roads.toggled.connect(self._on_overlay)
        row.addWidget(self.roads)
        return row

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

    def _build_timebar(self):
        """The time bar: 24 h back, 24 h forward, an hour a step.

        Its own row under the sector strip rather than a box in the strip,
        because it is the one control you touch while READING a chart -- and,
        like the strip, it survives ⧉ Hide controls. Modelled on the live-sky
        panel's scrubber (fb_live_sky: SCRUB_HOURS, the drag latch, the ⏺ Now
        button); the difference is that a chart exists on whole hours, so this
        steps in hours and each stop is a real render rather than a redraw of
        something already in memory."""
        bar = QFrame()
        row = QHBoxLayout(bar)
        row.setContentsMargins(4, 0, 4, 0)
        row.setSpacing(8)

        self.past_lab = QLabel(f"\u2212{SCRUB_HOURS}h")
        self.past_lab.setObjectName("Muted")
        row.addWidget(self.past_lab)

        self.scrub = QSlider(Qt.Orientation.Horizontal)
        self.scrub.setRange(-SCRUB_HOURS, SCRUB_HOURS)
        self.scrub.setValue(0)
        self.scrub.setSingleStep(1)
        self.scrub.setPageStep(6)
        self.scrub.setTickInterval(6)
        self.scrub.setTickPosition(QSlider.TickPosition.TicksBelow)
        self.scrub.setToolTip(
            "Scroll the chart through time, an hour a step. Left of centre is "
            "ARCHIVED analysis (the RAP time series, CONUS sectors only); "
            "right of centre is FORECAST. Centre is the current analysis, and "
            "it follows the clock -- when the hour rolls over, so does this.")
        row.addWidget(self.scrub, 1)

        self.fcst_lab = QLabel(f"+{SCRUB_HOURS}h")
        self.fcst_lab.setObjectName("Muted")
        row.addWidget(self.fcst_lab)

        self.when = QLabel("")
        self.when.setMinimumWidth(190)
        self.when.setAlignment(Qt.AlignmentFlag.AlignCenter)
        row.addWidget(self.when)

        self.now_btn = QPushButton("\u23fa Now")
        self.now_btn.setFixedWidth(84)
        self.now_btn.setToolTip("Back to the current analysis.")
        row.addWidget(self.now_btn)

        self._sync_when()
        return bar

    def _build_status(self):
        bar = QFrame()
        lay = QHBoxLayout(bar)
        lay.setContentsMargins(4, 0, 4, 0)
        self.status = QLabel("")
        self.status.setObjectName("Muted")
        lay.addWidget(self.status)
        # The bar the engines already know how to drive. Every product prints
        # "PROGRESS <frac> <what it is doing>" as it works -- the job cards on
        # the launcher have always read those. Here they were being thrown at
        # a text label, so a click looked like a frozen pane for ninety
        # seconds with an occasional line change. Same stream, shown as motion.
        self.bar = QProgressBar()
        self.bar.setRange(0, 1000)
        self.bar.setTextVisible(False)
        self.bar.setFixedHeight(6)
        self.bar.setFixedWidth(220)
        self.bar.setVisible(False)
        lay.addWidget(self.bar)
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
        hint = QLabel("Drawing the CONUS 300 mb jet…")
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
        elif domains:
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
        for btns in self.buttons.values():
            for b in btns:
                if b is self._mideast_btn:
                    continue
                ok = not (gfs and b.engine == "rap")
                b.setEnabled(ok)
                b.setToolTip("" if ok else
                             "RAP only — this is computed from RAP's native "
                             "levels, and this sector is drawn from GFS.")
        me = (self._region() == "Middle East")
        self._mideast_btn.setVisible(me)
        # A disabled button can still be the CHECKED one after a sector change.
        # Leaving it checked would show a highlighted parameter that no longer
        # matches the chart on screen, so fall back to the default.
        cur = self._checked()
        if cur is not None and not cur.isEnabled():
            self._select_default()

        self._sync_scrub_range()

    def _on_region(self):
        self._sync_region()
        self._drop_prefetch()
        self._show_checked()

    def _on_sector(self):
        self._sync_buttons()
        self._drop_prefetch()
        self._show_checked()

    def _scrub_start(self):
        self._scrubbing = True

    def _scrub_end(self):
        """Handle let go: NOW draw the hour it landed on."""
        self._scrubbing = False
        self.clock.set_offset(self.scrub.value())
        self._sync_when()
        self._drop_prefetch()
        self._show_checked()

    def _on_scrub(self, hours):
        """Slider moved. While the handle is held this only moves the readout;
        a keyboard step or a click on the groove is not a drag, so it draws."""
        self.clock.set_offset(hours)
        self._sync_when()
        if self._scrubbing:
            return
        self._drop_prefetch()
        self._show_checked()

    def _on_now(self):
        """Back to centre -- the current analysis."""
        if self.clock.offset == 0:
            return
        self.clock.reset()
        self.scrub.blockSignals(True)
        self.scrub.setValue(0)
        self.scrub.blockSignals(False)
        self._sync_when()
        self._drop_prefetch()
        self._show_checked()

    def _on_hour(self):
        """The wall clock rolled into a new hour.

        Every cached chart is keyed by its VALID hour (see key_for), so nothing
        stale can be served -- the entries simply stop matching and age out of
        the LRU. What has to happen here is the part the user sees: the readout
        re-reads the clock, and the chart on screen is redrawn, because at
        offset 0 'the analysis' now means a run that did not exist a minute
        ago. Only redraws if the panel has been used: an untouched window must
        stay silent (rule 2)."""
        now_h = self.clock.anchor()
        if now_h == self._hour:
            return
        self._hour = now_h
        self._sync_when()
        if self._user_clicked and not self._scrubbing:
            self._drop_prefetch()
            self._show_checked()

    def _sync_when(self):
        """Readout + the ⏺ Now button's reason to exist."""
        self.when.setText(self.clock.label())
        self.now_btn.setEnabled(self.clock.offset != 0)

    def _sync_scrub_range(self):
        """Clamp the past half away where the engine has no archive.

        --past is weather_maps' alone: the offshore US sectors run through
        us_weather_maps and every OCONUS region through its own adapter, and
        none of them can fetch an archived hour. Offering the hour anyway would
        buy a failed render and a red status line, so the bar just stops at
        centre and says so."""
        ok = self._past_ok()
        self.clock.set_floor(-SCRUB_HOURS if ok else 0)
        self.scrub.blockSignals(True)
        self.scrub.setMinimum(self.clock.floor)
        self.scrub.setValue(self.clock.offset)
        self.scrub.blockSignals(False)
        self.past_lab.setText(f"\u2212{SCRUB_HOURS}h" if ok else "now")
        self.past_lab.setToolTip(
            "" if ok else "Archived hours are the RAP time series -- CONUS "
                          "sectors only. This region draws the analysis and "
                          "forward from it.")
        self._sync_when()

    @staticmethod
    def _fcst_base(lead):
        """Base model for a forward lead -- see FCST_BASE_NEAR / _FAR.

        The active cycle is estimated off the wall clock rather than asked for,
        because this runs once per queued chart and a network round trip per
        argv would be absurd. HRRR posts hourly, so the newest cycle is
        synoptic one hour in six; outside that window a lead past F18 uses the
        global. To keep HRRR out to F24 at every hour of the day instead, pin
        the request to the last synoptic cycle with forecast_maps' --run.
        """
        if lead <= HRRR_HOURLY_MAX:
            return FCST_BASE_NEAR
        cycle = (datetime.now(timezone.utc)
                 - timedelta(hours=HRRR_LATENCY_H)).hour
        if cycle % 6 == 0 and lead <= HRRR_SYNOPTIC_MAX:
            return FCST_BASE_NEAR
        return FCST_BASE_FAR

    def _past_ok(self):
        """Only the RAP engine keeps an archive to scroll back through."""
        return self._is_us() and self._sector_engine() == "rap"

    def _on_overlay(self):
        """Roads toggled -- same parameter, different chart. (It changes the
        argv, so it changes the cache key: see key_for.)"""
        self._drop_prefetch()
        self._show_checked()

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
        self._user_clicked = True
        self._check_only(btn)
        self._show(btn)
        self._queue_prefetch()

    def _show_checked(self):
        """Redraw the highlighted parameter under the new where/when.

        Gated on _user_clicked for the same reason prefetch is: a parameter is
        highlighted from construction, so without the gate merely restoring a
        saved sector at startup -- or changing one before asking for any chart
        at all -- would start a render nobody requested."""
        if not self._user_clicked:
            return
        b = self._checked()
        if b is not None:
            self._show(b)

    # -- the render queue -------------------------------------------------
    # One worker at a time, always. The adapters mutate weather_maps' module
    # globals to re-point the shared engine, so two renders in flight would
    # stomp each other's EXTENT and fetchers and produce two wrong charts --
    # silently. See weather_maps.reset_engine.
    def key_for(self, subcommand, offset=None):
        """Everything that defines a chart, as a hashable. The cache is only
        honest if this carries every input: the same parameter at a different
        sector -- or with the roads layer flipped -- is a DIFFERENT chart, and
        a key that forgot one of those would serve a stale image under the
        right label.

        Time is carried as the VALID HOUR, not as the slider position. Those
        are the same thing for exactly one hour: hold the slider at -3 across
        an hour boundary and the position still reads -3 while the chart it
        names has moved on, so a key built on the position would serve the old
        image forever. The stamp also retires the whole cache once an hour
        without anyone having to remember to clear it."""
        return (self._region(), self.sector.currentText(), subcommand,
                self.clock.stamp(offset), bool(self.roads.isChecked()))

    def build_command(self, subcommand, offset=None):
        """(argv, why-not). Mirrors the launcher's dispatch exactly.

        The time bar decides which engine gets asked:

          * offset 0    -- the analysis, no time flag at all.
          * offset < 0  -- --past N, archived analysis. weather_maps only, and
                           _sync_scrub_range makes sure the slider cannot reach
                           here on a region that has no archive.
          * offset > 0  -- --fhr N. On CONUS that is a different engine (the
                           forecast adapter) and it needs a BASE model for the
                           blend: _fcst_base picks it by lead. Every other
                           region forecasts through its own analysis adapter at
                           --fhr, which keeps its GFS+ICON blend as it is.
        """
        analysis_key, fcst_key, flag, domains = REGIONS[self._region()]
        off = self.clock.offset if offset is None else int(offset)
        args = []
        if self._is_us():
            _label, eng, key = US_SECTORS[self.sector.currentIndex()]
            if eng == "gfs":
                # us_weather_maps.py is the GFS adapter; at no --fhr it draws
                # the analysis, exactly like every OCONUS adapter.
                script_key = "us_maps"
                args += ["--sector", key]
            elif off > 0:
                script_key = fcst_key          # a model run, not an analysis
                args += ["--model", self._fcst_base(off)]
                if key:
                    args += ["--sector", key]
            else:
                script_key = analysis_key
                if key:
                    args += ["--sector", key]
        else:
            script_key = analysis_key
            if domains:
                args += [flag, self.sector.currentText()]
        if off > 0:
            args += ["--fhr", str(off)]
        elif off < 0:
            args += ["--past", str(-off)]
        if not self.roads.isChecked():
            args.append("--no-roads")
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

    def _where(self):
        bits = [self._region()]
        if self.sector.isEnabled():
            bits.append(self.sector.currentText())
        bits.append(self.clock.label().split("\u00b7")[-1].strip())
        return " · ".join(bits)

    def _queue_prefetch(self):
        """Queue the work that makes the next click instant, in the order it is
        most likely to be wanted.

        TWO fans, and the order between them is the whole design:

          1. THE CLICKED PRODUCT AT EVERY OTHER HOUR, nearest hour first. The
             time bar is only worth dragging if the hours are already drawn --
             a scrubber that renders on release is a spinner with a handle. So
             the chart you just asked for is fanned out across the bar the
             moment it lands, ±1 h before ±2 h, out to the ends.
          2. Then the rest of the category at the hour on screen, which is the
             older behaviour: the category on screen is the one you are about
             to click in.

        Both are dropped wholesale by _drop_prefetch the moment you change
        anything, and both wait behind the chart you actually clicked. Only
        after the user has clicked something -- opening the window should not
        start pulling twenty model fields on its own."""
        if not (self.prefetch.isChecked() and self._user_clicked):
            return
        cur = self._checked()
        if cur is None:
            return

        def _add(key):
            if key in self._cache or key in self._queue or key == self._active:
                return
            self._queue.append(key)

        # 1. the same product, every other hour the bar can reach
        for off in sorted((h for h in range(self.clock.floor, self.clock.span + 1)
                           if h != self.clock.offset), key=lambda h: abs(h)):
            _add(self.key_for(cur.subcommand, offset=off))

        # 2. the rest of the category, at the hour on screen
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
        """Forget everything queued. Called whenever the sector, the hour or
        the category changes -- those jobs are for a chart nobody is looking at
        any more. The one already RUNNING is left alone: it cannot be cancelled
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
        if self._failures:
            self.queue_lab.setToolTip(
                "Charts the background fan could not draw:\n" +
                "\n".join(f"{self._label_for_key(k)} — {why}"
                          for k, why in list(self._failures)[-12:]))
        else:
            self.queue_lab.setToolTip("")

    def _pump(self):
        """Start the next job if nothing is running."""
        self._update_queue_label()
        if self._active is not None or not self._queue:
            return
        key = self._queue.popleft()
        if key in self._cache:
            self._pump()
            return
        subcommand = key[2]
        # The hour comes off the key. A prefetched hour is not the hour the
        # slider is on, and a job that waited in the queue across an hour
        # boundary has slid one step closer to now -- both are handled by
        # re-deriving the offset here instead of trusting the clock.
        off = ChartClock.offset_of(key[3])
        if not self.clock.in_range(off):
            self._pump()               # rolled off the end of the bar
            return
        cmd, why = self.build_command(subcommand, offset=off)
        if cmd is None:
            self.status.setText(f"⚠ {why}")
            return
        self._active = key
        self._update_queue_label()
        if key == self._want:
            self._bar_start(self._note_for(subcommand), cmd)
        self._render(cmd,
                     lambda pages, k=key: self._done(k, pages),
                     self._on_log,
                     lambda msg, k=key: self._failed(k, msg))

    def _on_log(self, text):
        # Only the progress lines are worth surfacing; the rest is the engine
        # narrating itself to a log nobody has open.
        for line in (text or "").splitlines():
            if not line.startswith("PROGRESS "):
                continue
            bits = line.split(None, 2)
            if len(bits) < 2 or self._active != self._want:
                continue
            try:
                frac = max(0.0, min(1.0, float(bits[1])))
            except ValueError:
                continue
            self.bar.setVisible(True)
            self.bar.setValue(int(frac * 1000))
            if len(bits) == 3:
                self.detail.setText(f"{int(frac * 100)}%  \u00b7  {bits[2]}")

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
        self.bar.setVisible(True)
        self.bar.setValue(0)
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
        for flag in ("--model", "--sector", "--domain", "--fhr", "--past"):
            if flag in args:
                bits.append(f"{flag.lstrip('-')} {args[args.index(flag) + 1]}")
        if "--no-roads" not in args:
            bits.append("roads")
        return "  \u00b7  ".join(bits)

    def _bar_stop(self):
        self.bar.setVisible(False)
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
                "finished chart. Run it from the Regional Maps tab instead.")
        self._pump()

    def _failed(self, key, msg):
        """A render gave up.

        A failure on the chart you are LOOKING at says so in the status line,
        as it always did. A failure on a PREFETCHED one used to say nothing at
        all -- no status, no log, nothing -- which is invisible when it happens
        once and indistinguishable from "prefetch is broken" when it happens
        forty-eight times in a row. The hour fan made that a real prospect, so
        they are counted, logged, and shown next to the queue depth.
        """
        self._active = None
        self._mark_warm(key)
        tail = str(msg).strip().splitlines()
        said = tail[-1][:300] if tail else 'render failed'
        if key == self._want:
            self._bar_stop()
            self.status.setText(f"⚠ {said}")
        else:
            self._failures.append((key, said))
            logging.warning("mesoanalysis prefetch failed for %s: %s",
                            self._label_for_key(key), said)
        self._update_queue_label()
        self._pump()

    @staticmethod
    def _label_for_key(key):
        """A queued chart, named the way a person would name it."""
        off = ChartClock.offset_of(key[3])
        when = "analysis" if off == 0 else f"{off:+d} h"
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
        """A click that did not travel: offer the point products there.

        Reuses the launcher's own menu -- GEFS plume, forecast meteogram, river
        gauge, briefing, watch, copy -- so a point picked here behaves exactly
        like a point picked on the Preview tab, rather than being a second,
        subtly different way to ask the same question."""
        menu = getattr(self._owner, "_show_point_inspect_menu", None)
        if callable(menu):
            menu(lat, lon)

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
        self._warm_key = self.key_for(btn.subcommand)
        self._warm_done = False
        self._show(btn)
        if self._active is None and self._warm_key in self._cache:
            self._warm_done = True         # already drawn; nothing to wait on

    def warm_landed(self):
        """True once the opening chart has been drawn, or has failed trying.

        The boot window waits on this, so it has to go true on FAILURE as well
        as success -- a dead THREDDS must release the launcher as soon as the
        render gives up, not hold it for the whole timeout.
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
