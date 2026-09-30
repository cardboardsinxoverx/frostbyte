#!/usr/bin/env python3
"""
wwa_overlay.py -- shared NWS Watch/Warning/Advisory polygon overlay.

Fetches active alerts from api.weather.gov and draws the polygon-carrying ones
(the storm-based warnings you expect on radar -- Tornado / Severe Thunderstorm /
Flash Flood / Special Marine, plus any flood advisory that ships a polygon) onto
any cartopy PlateCarree axis, self-filtered to that axis's extent. Colors match
the FrostByte GA WWA map (decide_alert_color is a straight port), so a warning
box reads the same on radar as it does on the state map.

Distribution-safe: no API key, no bundled shapefiles, one HTTPS GET, and a clean
no-op on any failure (offline, timeout, throttle) so the host map still renders.

Many products (the winter/cold suite, the flood/heat/fire/wind/air-quality
families and the marine advisories/warnings) carry NO geometry in the alerts feed
-- they reference UGC zones -- so they're resolved to geometry separately via
fetch_zone_alerts (per-zone endpoint, disk-cached) and merged in by fetch_alerts
when winter=True. The whole active feed is fetched once and split into the
polygon and zone passes.

Special / Marine Weather Statements ride along with the triad (see
STATEMENT_COLORS): they're not Watches/Warnings/Advisories, but the SPS carries
the same storm-based polygon a warning does and is how a sub-severe "strong
thunderstorm, 40 mph gusts" gets on the map. They're drawn in their own
chartreuse band with a dashed outline so they can never be read as a severe
thunderstorm warning, and they group with the WATCH/WARNING tier (a strong-storm
SPS is the rung right below a Severe Thunderstorm Warning). Toggle with
statements=False.

Every alert also carries its IDENTITY and hazard wording -- the issuing office,
the VTEC event number ('KTAE MA.W #0233'), its valid window, the areas named and
the NWS 'HAZARD.../WHAT...' line -- so a chart can print WHICH products it drew
and WHAT they warn about, not just where (alert_summaries /
print_alert_summaries; the SPC watch counterpart is draw_spc_watches'
'watches_info' + print_watch_summaries).

Entry points:
    alerts, valid = fetch_active_alerts(extent)      # network
    n = draw_alerts(ax, alerts, extent)              # pure draw (no network)
    n, valid = draw_wwa_overlay(ax, extent)          # fetch + draw convenience
    rows = alert_summaries(alerts)                   # ids + hazard text (pure)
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

import os
import json
import time
import colorsys
import logging
import contextlib
from datetime import datetime, timedelta, timezone
from concurrent.futures import ThreadPoolExecutor

import numpy as np
import requests
import matplotlib.patches as mpatches
import matplotlib.patheffects as pe
import matplotlib.colors as mcolors
from matplotlib.path import Path as MplPath
import cartopy.crs as ccrs
from shapely.geometry import Polygon as ShpPolygon, Point as ShpPoint
from shapely.ops import unary_union

log = logging.getLogger("wwa_overlay")

HERE = _fb_sources.ROOT
ALERTS_URL = "https://api.weather.gov/alerts/active"
ZONE_URL = "https://api.weather.gov/zones"
# Persistent cache of resolved zone geometry. Forecast/county zones are static
# (NWS revises them a few times a year), so once a zone is fetched it never needs
# refetching -- the file just accumulates coverage across renders.
#
# It lives under fb_paths.CACHE_DIR, not next to this file: an installed app's
# code dir is read-only (/opt/frostbyte/app in the .deb), so a cache rooted
# there could never be written, and every render -- every NEXRAD panel lane
# among them -- re-fetched each zone-based alert's geometry, some 260 GETs to
# api.weather.gov. A dev checkout resolves CACHE_DIR back to <repo>/cache, the
# same file as before.
try:
    import fb_paths
    _ZONE_CACHE_FILE = os.path.join(fb_paths.CACHE_DIR, "nws_zone_geom.json")
except ImportError:
    _ZONE_CACHE_FILE = os.path.join(HERE, "cache", "nws_zone_geom.json")
# NWS asks every client to send a descriptive User-Agent with contact info.
_UA = "FrostByte-WX/1.0 (weather map overlay; usmclane92@gmail.com)"
NWS_USER_AGENT = _UA        # the same identity for other api.weather.gov callers

# Many WWAs are ZONE-based -- they carry NO polygon in the alerts feed and
# instead list forecast/county (UGC) zones: the whole winter/cold suite, the
# flood watches, the heat suite, air quality, wind, fire, fog, surf, and the
# marine advisories/warnings. All of them go silently missing unless we resolve
# their zones to geometry, so the overlay pulls EVERY zone-based W/W/A rather
# than an allowlist -- an event is a zone WWA if it ends in Warning/Watch/
# Advisory (the WWA triad) or is one of a few non-triad hazard products below,
# minus the non-weather civil/AMBER products the alerts feed also carries.
#
# WINTER_ZONE_EVENTS is kept as documentation of the winter/cold suite and for
# callers that want to fetch a specific subset via fetch_zone_alerts(events=...).
WINTER_ZONE_EVENTS = [
    "Winter Storm Warning", "Winter Storm Watch", "Winter Weather Advisory",
    "Ice Storm Warning", "Blizzard Warning", "Blizzard Watch",
    "Lake Effect Snow Warning", "Lake Effect Snow Watch", "Lake Effect Snow Advisory",
    "Freezing Rain Advisory", "Sleet Advisory",
    "Wind Chill Warning", "Wind Chill Watch", "Wind Chill Advisory",
    "Extreme Cold Warning", "Extreme Cold Watch", "Cold Weather Advisory",
    "Freeze Warning", "Freeze Watch", "Hard Freeze Warning", "Hard Freeze Watch",
    "Frost Advisory",
]

# Zone-based hazard products that do NOT end in Warning/Watch/Advisory but still
# belong on the chart.
_ZONE_WWA_EXTRA = {"Air Quality Alert"}

# The coastal tropical cyclone products. Zone-based like the winter suite, but
# the feed ALSO attaches a courtesy CAP polygon -- Niihau as 22 vertices -- and
# an alert that carries geometry normally rides the storm path. For these, the
# crude polygon is a sketch OF the zones, not the product: the geometry that
# means anything is the coastal zones themselves, whose seaward edge is the
# actual coastline. So the zone pass claims them, rebuilds them from the
# per-zone endpoint, and keeps the CAP sketch only as a fallback for a zone
# endpoint that will not answer. (Hurricane Force Wind Warning is NOT here --
# that is the marine gale ladder wearing a tropical-sounding name -- and
# Extreme Wind Warning is genuinely storm-based.) fb_globe_overlays keys its
# finer wire tolerance off this same set, so what hugs the coast here still
# hugs it after the trip to the browser.
COASTAL_TC_EVENTS = frozenset({
    "Hurricane Watch", "Hurricane Warning",
    "Tropical Storm Watch", "Tropical Storm Warning",
    "Typhoon Watch", "Typhoon Warning",
    "Storm Surge Watch", "Storm Surge Warning",
})

# Products the alerts feed carries that are NOT weather hazards -- civil / AMBER /
# administrative. Several end in "Warning" (Civil Danger Warning, ...), so the
# WWA-triad suffix test would wrongly include them; this denylist keeps them off
# a weather map.
_NON_WX_EVENTS = {
    "Law Enforcement Warning", "Civil Danger Warning", "Civil Emergency Message",
    "Nuclear Power Plant Warning", "Radiological Hazard Warning",
    "Shelter In Place Warning", "Hazardous Materials Warning",
    "Local Area Emergency", "911 Telephone Outage Emergency",
    "Child Abduction Emergency", "Administrative Message", "Test Message",
    "Evacuation Immediate", "Fire Warning",
}


def _is_zone_wwa(event):
    """True if `event` is a zone-based Watch/Warning/Advisory we should draw --
    any WWA-triad product (plus a few named non-triad hazards), excluding the
    non-weather civil/AMBER products the feed also carries."""
    e = event or ""
    if e in _NON_WX_EVENTS:
        return False
    if e.endswith(("Warning", "Watch", "Advisory")):
        return True
    return e in _ZONE_WWA_EXTRA


# ---------------------------------------------------------------------------
# Product TIERS. Watches + warnings are the actionable hazards; the advisory
# tier (advisories + the non-triad alerts like Air Quality) is broad, low-urgency
# and numerous -- ~165 advisories against ~71 watches/warnings on a typical
# CONUS afternoon -- so the two ride separate charts instead of burying each
# other. Filters accept a tier tuple; None means "every tier".
#
# The STATEMENTS (SPS / MWS) group with the watches and warnings: a strong-storm
# SPS is a live, short-fused, storm-based product -- the sub-severe rung right
# below a Severe Thunderstorm Warning -- so it belongs beside the warning boxes,
# not buried in the advisory pile. (The same event name also covers the
# zone-issued non-convective SPS -- dense fog, gusty winds -- which rides along;
# NWS ships both under one product name.)
# ---------------------------------------------------------------------------
TIER_WARNING, TIER_WATCH, TIER_ADVISORY, TIER_STATEMENT = (
    "warning", "watch", "advisory", "statement")
WATCH_WARN_TIERS = (TIER_WARNING, TIER_WATCH, TIER_STATEMENT)
ADVISORY_TIERS = (TIER_ADVISORY,)


def alert_tier(event):
    """Which tier an event belongs to: 'warning', 'watch', 'statement' or
    'advisory'. Statements (SPS / MWS) are their own tier but ship with the
    watch/warning chart (WATCH_WARN_TIERS); advisories and the non-triad
    products (Air Quality Alert) are the advisory tier."""
    e = event or ""
    if _is_statement(e):
        return TIER_STATEMENT
    if e.endswith("Warning"):
        return TIER_WARNING
    if e.endswith("Watch"):
        return TIER_WATCH
    return TIER_ADVISORY


def _tier_ok(event, tiers):
    """True if `event` passes the tier filter (`tiers=None` -> everything)."""
    return not tiers or alert_tier(event) in tiers


# ---------------------------------------------------------------------------
# CONVECTIVE vs NON-CONVECTIVE. The second axis the hazard charts split on:
# thunderstorm-driven, short-fused, storm-based products (what you watch radar
# for) vs. the broad synoptic hazards (winter, heat/cold, wind, fog, fire,
# marine, tropical, coastal). Flash flooding rides with convection -- it's the
# same storm, on the same timescale -- while areal/river/coastal flooding is
# hydrology and stays non-convective.
#
# There is no meaningful CONVECTIVE ADVISORY: NWS has no "Severe Thunderstorm
# Advisory". The sub-severe convective rung is the SPS ("...a strong
# thunderstorm will impact...", which some offices title "Significant Weather
# Advisory" in the text), and that's a Statement, not an Advisory. So the
# advisory tier is non-convective by construction and needs no convective half.
# ---------------------------------------------------------------------------
CONVECTIVE_EVENTS = {
    "Tornado Warning", "Tornado Watch",
    "Severe Thunderstorm Warning", "Severe Thunderstorm Watch",
    "Special Marine Warning",          # thunderstorm over water
    "Snow Squall Warning",             # convective snow band, short-fused polygon
    "Flash Flood Warning", "Flash Flood Watch",
    "Dust Storm Warning",              # haboob = convective outflow
}


def is_convective(event, zone=False):
    """True if `event` is a thunderstorm-driven hazard.

    The statements need the `zone` flag, not just the name: NWS files BOTH the
    strong-thunderstorm SPS and the non-convective one (dense fog, gusty winds)
    under the same "Special Weather Statement" event. The convective one is
    issued as its own storm-based POLYGON; the non-convective one is issued by
    UGC zone. So a statement counts as convective exactly when it carries its
    own polygon (zone=False)."""
    e = event or ""
    if _is_statement(e):
        return not zone
    return e in CONVECTIVE_EVENTS


def _convective_ok(event, convective, zone=False):
    """True if `event` passes the convective filter (None -> everything,
    True -> convective only, False -> non-convective only)."""
    if convective is None:
        return True
    return is_convective(event, zone) is bool(convective)


def _zone_keep(statements=True):
    """Default `keep` predicate for the zone pass: every zone-based WWA, plus the
    statement products per `statements` (True -> SPS/MWS, 'all' -> every
    Statement product, False -> none). Statements aren't triad products, so
    _is_zone_wwa alone would never let a zone-based SPS through."""
    def keep(event):
        e = event or ""
        if _is_statement(e):
            return bool(statements)
        if e.endswith("Statement"):
            return statements == "all"
        return _is_zone_wwa(e)
    return keep

# ---------------------------------------------------------------------------
# Color scheme -- ported verbatim from state_maps/ga_wx_old.py so the radar
# warnings match the GA WWA map exactly.
# ---------------------------------------------------------------------------
ALERT_COLORS = {
    "Extreme": "#9900FF", "Severe": "#A50000", "Moderate": "#C08300",
    "Minor": "#4776F5", "Unknown": "#808080",
}
WINTER_ALERT_COLORS = {"Warning": "#DE03E6", "Watch": "#617DFA", "Advisory": "#7EFFFF"}
TEMP_ALERT_COLORS = {
    "Freeze Warning": "#00008B", "Freeze Watch": "#1E90FF",
    "Frost Advisory": "#B0E0E0", "Cold Weather Advisory": "#4C94C0",
    "Wind Chill Advisory": "#87CEFA",
}

# --- Statement products (SPS / MWS) ----------------------------------------
# The Special Weather Statement is the sub-severe heads-up -- "a strong
# thunderstorm will impact ...", 40-50 mph gusts, pea hail, plus snow squalls,
# dense fog and gusty winds. It is NOT part of the Warning/Watch/Advisory triad,
# but it ships the same storm-based polygon a warning does, so it belongs on
# every hazard map. The Marine Weather Statement is its over-water counterpart.
#
# NOT here on purpose: the Severe Weather Statement (SVS). That one is the
# follow-up update/cancellation to an ALREADY-drawn Severe Thunderstorm /
# Tornado Warning, so drawing it would just double-paint that warning's polygon.
#
# Both get their own CHARTREUSE band -- clear of the severe-thunderstorm dark red
# (#A50000), the tornado red (#FF0000) and the SPC watch orange (#FF9900) -- and
# draw with a DASHED outline at a lighter fill, so a statement can never be read
# as a severe warning at a glance.
STATEMENT_COLORS = {
    "Special Weather Statement": "#7FFF00",   # chartreuse
    "Marine Weather Statement":  "#00FF7F",   # spring green (marine sibling)
}
STATEMENT_HATCH = None          # no hatch: the dashed outline is the cue
STATEMENT_DASH = (0, (6, 3))    # dashed outline = informational, sub-warning


def _is_statement(event):
    """True for the statement products this module draws (SPS / MWS)."""
    return (event or "") in STATEMENT_COLORS

# Draw order: higher rank paints last (on top), so a Tornado Warning is never
# buried under a Flood Advisory sharing the same ground. Winter/cold WWAs rank
# below the convective warnings (they're broad zone areas, drawn as a backdrop).
_SEVERITY_RANK = {
    "Tornado Warning": 100, "Extreme Wind Warning": 95, "Tsunami Warning": 95,
    "Severe Thunderstorm Warning": 80, "Snow Squall Warning": 78,
    "Flash Flood Warning": 70, "Special Marine Warning": 60,
    "Dust Storm Warning": 55, "Flood Warning": 40, "Flood Advisory": 20,
    "Flash Flood Watch": 38, "Flood Watch": 35,
    # winter / cold (below convective)
    "Blizzard Warning": 52, "Ice Storm Warning": 50, "Winter Storm Warning": 45,
    "Lake Effect Snow Warning": 44, "Freezing Rain Advisory": 36,
    "Winter Weather Advisory": 34, "Blizzard Watch": 32, "Winter Storm Watch": 30,
    "Lake Effect Snow Watch": 29, "Lake Effect Snow Advisory": 28,
    "Extreme Cold Warning": 27, "Wind Chill Warning": 26, "Hard Freeze Warning": 24,
    "Freeze Warning": 22, "Wind Chill Advisory": 18, "Cold Weather Advisory": 16,
    "Freeze Watch": 15, "Hard Freeze Watch": 15, "Frost Advisory": 14,
    # heat / fire / wind / marine / air-quality / fog / surf (broad zone areas;
    # ranked below the convective + flood warnings so they read as backdrop).
    "Extreme Heat Warning": 41, "Excessive Heat Warning": 41,
    "Extreme Heat Watch": 31, "Excessive Heat Watch": 31, "Heat Advisory": 19,
    "Red Flag Warning": 47, "Fire Weather Watch": 33,
    "Hurricane Force Wind Warning": 62, "Storm Warning": 58, "Gale Warning": 46,
    "High Wind Warning": 43, "High Wind Watch": 33, "Wind Advisory": 19,
    "Lake Wind Advisory": 17, "Small Craft Advisory": 12, "Brisk Wind Advisory": 12,
    "Coastal Flood Warning": 40, "Coastal Flood Watch": 33, "Coastal Flood Advisory": 18,
    "High Surf Warning": 39, "High Surf Advisory": 18,
    "Dense Fog Advisory": 15, "Dense Smoke Advisory": 13, "Air Quality Alert": 11,
    # statements: above the broad zone advisories (they're usually a live storm),
    # below every actual warning/watch.
    "Special Weather Statement": 21, "Marine Weather Statement": 20,
}


def decide_alert_color(event, severity, headline="", description=""):
    """Map an NWS alert to its display color (FrostByte GA-map convention)."""
    event = event or ""; headline = headline or ""; description = description or ""
    is_fire = ("Fire" in event or "Red Flag" in event
               or "Fire Danger" in headline or "Fire Danger" in description)
    # Statements first: "Severe" never gets a chance to claim the SPS/MWS, and a
    # statement stays out of the warning reds entirely.
    if _is_statement(event):
        return STATEMENT_COLORS[event]
    if event in ("Tornado Warning", "Hurricane Warning", "Tsunami Warning"):
        return ALERT_COLORS["Extreme"]
    if "Severe" in event or "Hurricane" in event:
        return ALERT_COLORS["Severe"]
    # Winter suite -- Blizzard and Ice Storm get distinct high-impact hues; the
    # rest ride the shared winter palette by Warning/Watch/Advisory tier.
    if "Blizzard" in event:
        return "#FF4500" if "Warning" in event else WINTER_ALERT_COLORS["Watch"]
    if "Ice Storm" in event:
        return "#8B008B"
    if ("Winter" in event or "Lake Effect Snow" in event or "Freezing Rain" in event
            or "Sleet" in event or "Snow Squall" in event):
        if "Warning" in event: return WINTER_ALERT_COLORS["Warning"]
        if "Watch" in event:   return WINTER_ALERT_COLORS["Watch"]
        return WINTER_ALERT_COLORS["Advisory"]
    if event in TEMP_ALERT_COLORS:
        return TEMP_ALERT_COLORS[event]
    # Cold-family not in the TEMP table (Wind Chill/Hard Freeze/Extreme Cold Warning)
    if ("Wind Chill" in event or "Extreme Cold" in event or "Cold Weather" in event
            or "Freeze" in event or "Frost" in event):
        if "Warning" in event: return "#00008B"
        if "Watch" in event:   return "#1E90FF"
        return "#B0E0E6"
    if "Flood" in event:
        if "Warning" in event: return ALERT_COLORS["Moderate"]
        if "Watch" in event:   return ALERT_COLORS["Moderate"]
        return ALERT_COLORS["Minor"]
    if is_fire:
        return ALERT_COLORS["Moderate"]
    if "Heat" in event:
        if "Warning" in event: return "#C71585"
        if "Watch" in event:   return "#800000"
        return "#FF7F50"
    if "Freezing Fog" in event: return "#008080"
    if "Fog" in event:          return "#808080"
    # Marine wind hazards (Small Craft / Gale / (marine) Storm / Hurricane Force
    # Wind / Brisk Wind) -> a slate-purple band, distinct from the land palette.
    if ("Small Craft" in event or "Gale" in event or event == "Storm Warning"
            or "Hurricane Force Wind" in event or "Brisk Wind" in event
            or "Marine" in event):
        return "#7A4FBF" if "Warning" in event else "#8E7CC3"
    # Non-marine wind (High Wind / Wind Advisory / Lake Wind) -> tan/goldenrod.
    if "Wind" in event:
        return "#8B6914" if "Warning" in event else "#C19A6B"
    if "Air Quality" in event: return "#8F9779"
    if "Smoke" in event or "Dust" in event or "Ashfall" in event:
        return "#B5651D" if "Warning" in event else "#C89060"
    if "Surf" in event:
        return "#2E8B8B" if "Warning" in event else "#6FC0C0"
    return ALERT_COLORS.get(severity, ALERT_COLORS["Unknown"])


# ---------------------------------------------------------------------------
# Per-product styling -- mirrors the state WWA maps (state_maps/*_wwa.py::
# _wwa_style) so a hazard reads identically on radar as on the state map:
#   * Flood family    -> dedicated GREEN shades; hatch GEOMETRY marks flash ('x')
#     vs. areal/river ('/'), density marks Warning vs. Watch.
#   * Tornado Warning -> vivid red, split out of the purple 'extreme' tier.
#   * Tropical (hurricane / tropical storm / storm surge) -> one magenta band.
#   * Everything else -> its decide_alert_color hue + a Warning/Watch/Advisory
#     tier hatch (diagonal / cross / dots) so the tier reads at a glance.
# ---------------------------------------------------------------------------
# Only WARNINGS carry a hatch (2026-07-28) -- a warning is the thing in effect
# right now, and texturing the other tiers made a county-wide watch or a
# state-sized advisory read as loud as the storm-based warning sitting inside
# it. Watches, advisories and statements keep their colour and translucent fill
# (and the statements their dashed outline); the hatch is what says "warning".
FLOOD_STYLES = {
    "Flash Flood Warning": ("#00441B", "xxx"),
    "Flood Warning":       ("#006D2C", "///"),
    "Flash Flood Watch":   ("#238B45", None),
    "Flood Watch":         ("#41AB5D", None),
    "Flood Advisory":      ("#74C476", None),
}
TROPICAL_COLOR = "#FF00FF"


def _flood_style(event):
    """(color, hatch) for a flood-family event, else None. Unlisted flood products
    (Coastal Flood, River Flood, ...) still land green via a warn/watch bucket."""
    if not event or "Flood" not in event:
        return None
    if event in FLOOD_STYLES:
        return FLOOD_STYLES[event]
    if "Warning" in event:
        return ("#006D2C", "///")
    if "Watch" in event:
        return ("#41AB5D", None)
    return ("#74C476", None)


def _tier_hatch(event):
    """Product-tier hatch: diagonal for a WARNING, nothing for anything else
    (see FLOOD_STYLES). Colour and fill place the other tiers, and a statement
    additionally draws dashed."""
    return "///" if "Warning" in (event or "") else None


def wwa_style(event, base_color):
    """Final (color, hatch) for an alert, layered on decide_alert_color."""
    event = event or ""
    fstyle = _flood_style(event)
    if fstyle:
        return fstyle
    if _is_statement(event):
        return STATEMENT_COLORS[event], STATEMENT_HATCH
    hatch = _tier_hatch(event)
    if event == "Tornado Warning":
        return "#FF0000", hatch
    if "Hurricane" in event or "Tropical Storm" in event or "Storm Surge" in event:
        return TROPICAL_COLOR, hatch
    return base_color, hatch


# ---------------------------------------------------------------------------
# SPC products (keyless, from IEM -- the same host the METAR/radar feeds use):
# Mesoscale Discussions carry polygon geometry; watches are parallelogram boxes.
# Ported from the state WWA maps (state_maps/*_wwa.py) so the CONUS/sector WWA
# product can carry them too -- here EXTENT-FILTERED but UNCLIPPED (the state
# maps clip each polygon to their state; a CONUS/sector chart keeps the whole
# polygon of anything that touches the view).
# ---------------------------------------------------------------------------
SPC_MCD_URL = "https://mesonet.agron.iastate.edu/api/1/nws/spc_mcd.geojson"
SPC_WATCH_URL = "https://mesonet.agron.iastate.edu/json/spcwatch.py"
MD_COLOR = "#B026FF"   # violet -- distinct from the WWA red/gold/blue palette

# STAMPS -- the 'MD ###' / 'MPD ###' / 'WW ###' numbers and the storm-tag chips
# -- draw ABOVE the reference layers. The number IS the product's name, and the
# host charts put roads at zorder 10-11 and city labels at 12, which crossed
# straight through a stamp and made it unreadable. Still below the legends (50).
# Callers with a different stack pass their own tag_zorder.
TAG_ZORDER = 13.0

# Round joins/caps on every hazard outline. NWS zone geometry arrives at full
# source resolution -- one air-quality zone in the Great Basin came back with
# 25,445 vertices across 2.3 deg -- and wherever such a boundary doubles back on
# itself the default MITER join projects the thick black casing out into a
# spike. On the CONUS advisory chart that read as black starbursts along the
# Arizona / Utah / Colorado zone edges, which look like a corrupt render rather
# than a hazard. Round joins bound the join to the line width and cost nothing.
_ROUND_JOIN = {"joinstyle": "round", "capstyle": "round"}

# WPC Mesoscale Precipitation Discussions -- the heavy-rain / flash-flood
# counterpart to the SPC MCDs, from the same IEM host. Drawn as dashed teal
# polygons with 'MPD ###' tags; teal reads as "water" and stays clear of the
# violet MCDs, the flood-green WWAs, and the cyan geography.
WPC_MPD_URL = "https://mesonet.agron.iastate.edu/api/1/nws/wpc_mpd.geojson"
MPD_COLOR = "#00E5B4"   # aqua-teal

# SPC categorical convective outlooks, off the SPC's own site rather than IEM
# because the .lyr.geojson carries the OFFICIAL fill hex per category -- the
# palette rides the data, exactly the property weather_maps' drawn outlook
# charts lean on (see fetch_spc_convective_outlook there). LAYERED: each
# category's polygon still contains the higher categories nested inside it,
# so a consumer that paints low risk to high reproduces SPC's own chart
# without any geometry surgery. The fallback fills mirror
# weather_maps.SPC_CONV_CATS for the day the feed ships a feature bare.
SPC_OUTLOOK_URL = ("https://www.spc.noaa.gov/products/outlook/"
                   "day%dotlk_cat.lyr.geojson")
OUTLOOK_CATS = {   # LABEL -> (long label, fallback fill, rank)
    "TSTM": ("General Thunderstorms", "#C1E9C1", 1),
    "MRGL": ("Marginal (1/5)",        "#66A366", 2),
    "SLGT": ("Slight (2/5)",          "#FFE066", 3),
    "ENH":  ("Enhanced (3/5)",        "#FFA366", 4),
    "MDT":  ("Moderate (4/5)",        "#E06666", 5),
    "HIGH": ("High (5/5)",            "#EE99EE", 6),
}

# One NWS text product, verbatim, by the IEM product id the MCD/MPD features
# carry ('202609021251-KWNS-ACUS11-SWOMCD'). This is how "read the discussion"
# works from a drawn polygon: the feeds above ship geometry and identity, and
# the words are one keyless fetch away when somebody actually asks for them.
IEM_TEXT_URL = "https://mesonet.agron.iastate.edu/api/1/nwstext/%s"


def fetch_spc_mcds(timeout=15):
    """Active SPC Mesoscale Discussions (GeoJSON polygon features) from IEM.
    Returns [] on any error (offline / timeout / throttle)."""
    try:
        r = requests.get(SPC_MCD_URL, timeout=timeout, headers={"User-Agent": _UA})
        if r.status_code == 200:
            return r.json().get("features", [])
    except Exception as e:
        log.warning("SPC MCD fetch failed: %s", e)
    return []


def fetch_wpc_mpds(timeout=15):
    """Active WPC Mesoscale Precipitation Discussions (GeoJSON polygon features)
    from IEM -- the heavy-rain / flash-flood counterpart to the SPC MCDs. Returns
    [] on any error (offline / timeout / throttle)."""
    try:
        r = requests.get(WPC_MPD_URL, timeout=timeout, headers={"User-Agent": _UA})
        if r.status_code == 200:
            return r.json().get("features", [])
    except Exception as e:
        log.warning("WPC MPD fetch failed: %s", e)
    return []


def fetch_spc_watches(timeout=15):
    """Active SPC watches (parallelogram GeoJSON features) from IEM. [] on error.
    WFO county-based watches already arrive via the NWS alerts feed; this adds the
    SPC-issued watch OUTLINE (the classic tornado/severe box)."""
    try:
        r = requests.get(SPC_WATCH_URL, timeout=timeout, headers={"User-Agent": _UA})
        if r.status_code == 200:
            return r.json().get("features", [])
    except Exception as e:
        log.warning("SPC watch fetch failed: %s", e)
    return []


def fetch_spc_outlook(day, timeout=15):
    """The SPC Day-`day` categorical convective outlook (GeoJSON polygon
    features, layered low risk to high -- see SPC_OUTLOOK_URL's note).
    Returns [] on any error (offline / timeout / throttle)."""
    try:
        r = requests.get(SPC_OUTLOOK_URL % int(day), timeout=timeout,
                         headers={"User-Agent": _UA})
        if r.status_code == 200:
            return r.json().get("features", [])
    except Exception as e:
        log.warning("SPC day-%s outlook fetch failed: %s", day, e)
    return []


def fetch_nws_text(product_id, timeout=15):
    """One NWS text product, verbatim, by IEM product id. Returns '' on any
    error rather than raising: 'the fetch died' and 'the office wrote
    nothing' are different answers, and the caller words them differently."""
    pid = str(product_id or "").strip()
    if not pid:
        return ""
    try:
        r = requests.get(IEM_TEXT_URL % pid, timeout=timeout,
                         headers={"User-Agent": _UA})
        if r.status_code == 200:
            return r.text or ""
    except Exception as e:
        log.warning("NWS text fetch failed (%s): %s", pid, e)
    return ""


def _watch_style(props):
    """(color, legend label) for an SPC watch, robust to the exact schema:
    prefer a 'type' field (TOR/SVR), else scan the properties for keywords."""
    t = str(props.get("type", "")).upper()
    if t == "TOR" or "TORNADO" in t:
        return "#FF0000", "Tornado Watch (SPC)"
    if t == "SVR" or "SEVERE" in t:
        return "#FF9900", "Svr T-storm Watch (SPC)"
    blob = " ".join(str(v) for v in props.values()).upper()
    if "TORNADO" in blob:
        return "#FF0000", "Tornado Watch (SPC)"
    if "SEVERE" in blob or "SVR" in blob:
        return "#FF9900", "Svr T-storm Watch (SPC)"
    return "#FF8C00", "SPC Watch"


def _watch_hazard(props):
    """The watch's own maximum-parameter line ('2.00" hail, 70 kt gusts') from
    the SPC watch probabilities, or '' when the feed carries none."""
    bits = []
    try:
        hail = float(props.get("max_hail_size") or 0)
        if hail > 0:
            bits.append(f'{hail:.2f}" hail')
    except Exception:
        pass
    try:
        gust = float(props.get("max_wind_gust_knots") or 0)
        if gust > 0:
            bits.append(f"{gust:.0f} kt gusts")
    except Exception:
        pass
    return ", ".join(bits)


def _watch_record(props):
    """Identity + text fields for one SPC watch, for the chart panel / terminal
    listing (the drawn parallelogram itself carries no number)."""
    color, label = _watch_style(props)
    return {
        "number": props.get("number", ""),
        "type": str(props.get("type", "")).upper(),
        "label": label, "color": color,
        "is_pds": bool(props.get("is_pds")),
        "issued": _fmt_z(props.get("issue")),
        "expires": _fmt_z(props.get("expire")),
        "hazard": _watch_hazard(props),
        "url": props.get("spcurl", "") or "",
    }


def _watch_tag_point(rings, extent):
    """(lon, lat) for a watch's 'WW ###' tag: high in its largest piece, out of
    the way of the warning boxes that fill the middle of a watch, but still
    INSIDE the parallelogram (a watch box is slanted, so the point straight up
    from the centroid can fall clear of it -- back off toward the centroid until
    it lands in). Clamped just inside `extent` so a box hanging off the map still
    gets tagged."""
    big = max(rings, key=lambda r: ShpPolygon(r).area)
    poly = ShpPolygon(big)
    cen = poly.centroid
    lat_top = max(p[1] for p in big)
    lon, lat = cen.x, cen.y
    for f in (0.78, 0.6, 0.45, 0.3, 0.0):
        cand = cen.y + f * (lat_top - cen.y)
        if f == 0.0 or poly.contains(ShpPoint(cen.x, cand)):
            lat = cand
            break
    if extent:
        lon_min, lon_max, lat_min, lat_max = extent
        pad_x, pad_y = 0.04 * (lon_max - lon_min), 0.04 * (lat_max - lat_min)
        lon = min(max(lon, lon_min + pad_x), lon_max - pad_x)
        lat = min(max(lat, lat_min + pad_y), lat_max - pad_y)
    return lon, lat


# ---------------------------------------------------------------------------
# Fetch
# ---------------------------------------------------------------------------
def _geojson_rings(geom):
    """Exterior-ring [(lon, lat), ...] lists for a GeoJSON Polygon/MultiPolygon.
    The exterior-only view, for feeds whose polygons never carry holes (storm
    boxes, watch parallelograms, courtesy sketches); zone geometry goes
    through _geojson_polys, where the interiors are real."""
    if not geom:
        return []
    t, c = geom.get("type"), geom.get("coordinates")
    if t == "Polygon" and c:
        return [c[0]]
    if t == "MultiPolygon" and c:
        return [poly[0] for poly in c if poly]
    if t == "GeometryCollection":
        return [r for g in geom.get("geometries") or () for r in _geojson_rings(g)]
    return []


def _geojson_polys(geom):
    """[[exterior, hole, ...], ...] ring lists for a GeoJSON Polygon/
    MultiPolygon -- every ring, with its association kept. The zone
    endpoint is where this matters: PHZ112 (Kauai Leeward Waters) records
    Niihau and Lehua as interior rings of its one polygon, and flattening
    them to the exterior painted Niihau as covered by any alert on those
    waters.

    A GeometryCollection is read through: the zone endpoint serves some
    zones as one (MDZ014 is two MultiPolygons), and returning nothing for
    it left ~35 zones out of the cache for good -- fetched again on every
    render, and their alerts drawn from the CAP sketch or not at all."""
    if not geom:
        return []
    t, c = geom.get("type"), geom.get("coordinates")
    if t == "Polygon" and c:
        return [list(c)]
    if t == "MultiPolygon" and c:
        return [list(poly) for poly in c if poly]
    if t == "GeometryCollection":
        return [p for g in geom.get("geometries") or () for p in _geojson_polys(g)]
    return []


def _ring_hits_extent(ring, extent):
    """True if the ring's lon/lat bbox overlaps the map extent (cheap prefilter)."""
    lon_min, lon_max, lat_min, lat_max = extent
    xs = [p[0] for p in ring]; ys = [p[1] for p in ring]
    return not (max(xs) < lon_min or min(xs) > lon_max
                or max(ys) < lat_min or min(ys) > lat_max)


def _fetch_active_features(events=None, timeout=15):
    """Raw GeoJSON features from the active-alerts feed (one HTTPS GET). `events`
    optionally restricts to a comma-joined NWS event list (lighter payload); with
    no filter it returns the whole national feed, which fetch_alerts partitions
    into polygon- and zone-based alerts so both share this single download.
    Raises on network error -- callers wrap this."""
    # status=actual drops test/exercise/system/draft alerts. We deliberately do
    # NOT filter message_type: /alerts/active returns the CURRENT in-effect alert,
    # and one that was later updated/expanded carries messageType=Update (or
    # Correction), not Alert. Filtering message_type=alert silently dropped every
    # such updated WWA -- e.g. a Flood Watch that Peachtree City expanded went
    # missing on the regional/radar overlays while the state map (unfiltered)
    # still showed it, so the two never matched. A cancelled alert is not active,
    # so it can't slip through here.
    params = {"status": "actual"}
    if events:
        params["event"] = ",".join(events)
    r = requests.get(ALERTS_URL, params=params, timeout=timeout,
                     headers={"User-Agent": _UA, "Accept": "application/geo+json"})
    r.raise_for_status()
    return r.json().get("features", [])


def _first_param(v):
    """First value of an NWS `parameters` entry (they're lists), as a string."""
    if isinstance(v, (list, tuple)):
        return str(v[0]) if v else ""
    return str(v or "")


def _alert_tag(props):
    """Compact storm tag ('40 mph  1.00\" hail') from an alert's NWS parameters
    -- the same max-gust / max-hail tags the IEM warning plots print. '' when the
    product carries none, and zero-valued tags (the 0.00-inch hail an SPS ships
    for a wind-only storm) are dropped rather than printed."""
    params = (props or {}).get("parameters") or {}
    bits = []
    gust = _first_param(params.get("maxWindGust")).strip()
    if gust:
        try:
            if float(gust.split()[0]) > 0:
                bits.append(gust.lower())
        except Exception:
            bits.append(gust.lower())
    hail = _first_param(params.get("maxHailSize")).strip()
    if hail:
        try:
            h = float(hail.split()[0])
            if h > 0:
                bits.append(f'{h:.2f}" hail')
        except Exception:
            pass
    return "  ".join(bits)


def _keep_statement(event, statements):
    """Whether a "... Statement" event survives the `statements` setting:
    True -> the drawn SPS/MWS only, 'all' -> every Statement, False -> none."""
    if _is_statement(event):
        return bool(statements)
    return statements == "all"


# ---------------------------------------------------------------------------
# Product IDENTITY + hazard text. A drawn polygon says WHERE; these say WHICH
# product and WHAT it warns about, so a chart can print the same identifiers a
# forecaster would quote.
#
# The identifier is the VTEC event: /O.NEW.KTAE.MA.W.0233.260728T0437Z-.../
# -> office KTAE, phenomenon MA (marine), significance W (warning), event
# tracking number 0233. That ETN is the number that ties a warning to its
# follow-up statements (and an SV.A watch's ETN IS the SPC watch number), so it's
# the one worth printing. Products issued without VTEC -- the Special Weather
# Statement, Air Quality Alert -- fall back to their AWIPS id (SPSTAE), which is
# still a real, quotable product identifier.
# ---------------------------------------------------------------------------
_VTEC_SIG = {"W": "Warning", "A": "Watch", "Y": "Advisory", "S": "Statement",
             "F": "Forecast", "O": "Outlook", "N": "Synopsis"}


def _fmt_z(iso):
    """'HH:MMZ' from an ISO8601 timestamp (any offset), or '' if unparseable."""
    if not iso:
        return ""
    try:
        s = str(iso).replace("Z", "+00:00")
        return datetime.fromisoformat(s).astimezone(timezone.utc).strftime("%H:%MZ")
    except Exception:
        return ""


def _parse_vtec(props):
    """{office, phenom, sig, etn, action} from an alert's P-VTEC string, or {}.

    P-VTEC: /k.aaa.cccc.pp.s.####.yymmddThhmmZ-yymmddThhmmZ/ where k is the
    product class, aaa the action (NEW / CON / EXT / EXA / EXB / CAN / EXP),
    cccc the issuing office, pp.s the phenomenon + significance and #### the
    event tracking number."""
    raw = _first_param((props or {}).get("parameters", {}).get("VTEC"))
    if not raw:
        return {}
    bits = raw.strip("/ ").split(".")
    if len(bits) < 6:
        return {}
    return {"action": bits[1], "office": bits[2], "phenom": bits[3],
            "sig": bits[4], "etn": bits[5]}


def _alert_id(props):
    """Short quotable product id: 'KTAE MA.W #0233' from VTEC, else the AWIPS id
    ('SPSTAE') for the VTEC-less products, else ''."""
    v = _parse_vtec(props)
    if v:
        return f"{v['office']} {v['phenom']}.{v['sig']} #{v['etn']}"
    return _first_param((props or {}).get("parameters", {}).get(
        "AWIPSidentifier")).strip()


def _office(props):
    """Issuing WFO id (KTAE). From VTEC, else the WMO heading, else ''."""
    v = _parse_vtec(props)
    if v:
        return v["office"]
    # WMOidentifier: 'WWUS83 KTOP 280439' -> KTOP
    wmo = _first_param((props or {}).get("parameters", {}).get("WMOidentifier")).split()
    return wmo[1] if len(wmo) > 1 else ""


def _sub_paragraph(text, pattern):
    """Whitespace-collapsed body of an NWS description sub-paragraph, or ''.
    Stops at a blank line or the next ALL-CAPS '...'/'* ' heading."""
    if not text:
        return ""
    import re
    m = re.search(pattern, text, re.S | re.I)
    return " ".join(m.group(1).split()) if m else ""


def _hazard_text(props):
    """One-line "what it warns about" for an alert, in NWS's own words.

    The narrative carries it in one of two shapes: the short-fused convective
    products (warnings, SPS, special marine) use a 'HAZARD...' line -- '60 mph
    wind gusts and half dollar size hail.' -- while the zone products (winter,
    heat, wind, marine, flood) use the bulleted '* WHAT...' -- 'Dangerously hot
    conditions with heat index values up to 111.' Falls back to the office's
    NWSheadline (the only text an Air Quality Alert ships), then to the storm
    tag, then to the alert headline. '' when the product carries none."""
    p = props or {}
    desc = p.get("description") or ""
    txt = (_sub_paragraph(desc, r"HAZARD\.\.\.(.*?)(?:\n\s*\n|[A-Z][A-Z ]{2,}\.\.\.)")
           or _sub_paragraph(desc, r"\*\s*WHAT\.\.\.(.*?)(?:\n\s*\n|\*\s*[A-Z])"))
    if txt:
        return txt
    head = _first_param(p.get("parameters", {}).get("NWSheadline")).strip()
    if head:
        # NWSheadline is ALL CAPS; sentence-case it so it doesn't shout on a map.
        return head.capitalize()
    tag = _alert_tag(p)
    if tag:
        return tag
    # Last resort: the alert headline -- but NOT when it's the boilerplate
    # "<Event> issued July 28 at 1:08AM EDT by NWS Tampa Bay", which says
    # nothing the id row hasn't already said.
    line = " ".join((p.get("headline") or "").split())
    event = p.get("event") or ""
    if line and event and line.startswith(event) and " issued " in line:
        return ""
    return line


def _threat_flags(props):
    """Extra NWS threat parameters worth calling out ('TORNADO: OBSERVED',
    'DAMAGE THREAT: CONSIDERABLE'), as a compact list. These are the tags that
    escalate an otherwise ordinary warning."""
    params = (props or {}).get("parameters") or {}
    out = []
    # flashFloodDetection is deliberately absent: 'RADAR AND GAUGE INDICATED' is
    # a detection SOURCE, not a threat level, and it's too long to earn the space
    # next to the damage threat that actually escalates the warning.
    # Labels stay SHORT -- the event name sits right beside the tag, so
    # 'flash flood damage considerable' on a Flash Flood Warning is just
    # '[damage considerable]'.
    for key, label in (("tornadoDetection", "tornado"),
                       ("waterspoutDetection", "waterspout"),
                       ("thunderstormDamageThreat", "damage"),
                       ("tornadoDamageThreat", "tornado damage"),
                       ("flashFloodDamageThreat", "damage")):
        v = _first_param(params.get(key)).strip()
        if v:
            out.append(f"{label} {v.lower()}")
    return out


def identity_fields(p):
    """The identity + narrative fields for one raw NWS alert `properties` block:
    id / office / etn / action / sender / onset / expires / areas / hazard /
    threats / tag (see _alert_id, _hazard_text). Pure -- no network.

    Public because the standalone STATE maps build their own alert dicts from the
    same feed and need the same fields; sharing this keeps a warning's identifier
    and wording identical whichever chart it lands on."""
    p = p or {}
    v = _parse_vtec(p)
    return {
        "id": _alert_id(p),
        "office": _office(p),
        "etn": v.get("etn", ""),
        "action": v.get("action", ""),
        "sender": p.get("senderName", "") or "",
        "onset": _fmt_z(p.get("onset") or p.get("effective")),
        "expires": _fmt_z(p.get("ends") or p.get("expires")),
        "areas": " ".join((p.get("areaDesc") or "").split()),
        "hazard": _hazard_text(p),
        "threats": _threat_flags(p),
        "tag": _alert_tag(p),
    }


def _alert_record(p, rings, zone=False, holes=None):
    """The per-alert dict every draw/summary path consumes: geometry + styling
    (event / severity / color / rank / rings) alongside the identity and text
    fields a chart panel or terminal summary prints (see identity_fields).
    `holes` is aligned with `rings` -- holes[i] lists the interior rings
    punched out of rings[i] -- and is present on every record (empty for the
    storm polygons, which never have any) so no consumer has to ask.
    Pure -- no network."""
    event = p.get("event", "") or ""
    return {
        "event": event,
        "severity": p.get("severity", "") or "",
        "headline": p.get("headline", "") or "",
        "color": decide_alert_color(event, p.get("severity", ""),
                                    p.get("headline", ""), p.get("description", "")),
        "rank": _SEVERITY_RANK.get(event, 10),
        "rings": rings,
        "holes": holes if holes is not None else [[] for _ in rings],
        "zone": zone,
        **identity_fields(p),
    }


def _build_polygon_alerts(feats, extent, statements=True, tiers=None,
                          convective=None, defer_coastal_tc=False):
    """Polygon-carrying alerts from raw `feats` intersecting `extent`, as
    {event, severity, headline, color, rank, tag, rings:[[(lon,lat),...]]},
    sorted so severe paints last. `statements` picks which informational
    "... Statement" products ride along: True (default) keeps the Special /
    Marine Weather Statement, 'all' keeps every Statement product (including the
    Severe Weather Statement, which just restates a warning already drawn), False
    keeps none. `tiers` restricts to a tier tuple (see alert_tier) and
    `convective` to the thunderstorm-driven half (True) or the synoptic half
    (False); None keeps everything on either axis. `defer_coastal_tc` hands the
    COASTAL_TC_EVENTS that list zones to the zone pass (fetch_alerts sets it
    exactly when that pass will run, so nothing is deferred into a void and
    nothing is drawn twice). Pure -- no network."""
    alerts = []
    for f in feats:
        p = f.get("properties", {}) or {}
        event = p.get("event", "") or ""
        if event.endswith("Statement") and not _keep_statement(event, statements):
            continue
        if not _tier_ok(event, tiers):
            continue
        # Polygon pass -> zone=False, so a statement here is the storm-based
        # (convective) kind by construction.
        if not _convective_ok(event, convective, zone=False):
            continue
        if (defer_coastal_tc and event in COASTAL_TC_EVENTS
                and p.get("affectedZones")):
            continue          # the zone pass rebuilds it from zone geometry
        rings = _geojson_rings(f.get("geometry"))
        rings = [ring for ring in rings if _ring_hits_extent(ring, extent)]
        if not rings:
            continue
        alerts.append(_alert_record(p, rings))
    alerts.sort(key=lambda a: a["rank"])           # low rank first -> severe on top
    return alerts


def fetch_active_alerts(extent, timeout=15, events=None, statements=True,
                        tiers=None, convective=None):
    """Return (alerts, valid_str) for active NWS alerts with polygon geometry
    intersecting `extent` (lon_min, lon_max, lat_min, lat_max). `events`
    optionally restricts to a comma-joined NWS event list (lighter payload);
    `statements` toggles the SPS/MWS pass and `tiers` the warning/watch/advisory
    split (see _build_polygon_alerts). Raises on network error -- callers wrap
    this."""
    feats = _fetch_active_features(events, timeout)
    alerts = _build_polygon_alerts(feats, extent, statements, tiers, convective)
    valid = datetime.now(timezone.utc).strftime("%H:%M UTC")
    return alerts, valid


# ---------------------------------------------------------------------------
# Zone-based alerts (winter/cold, heat, wind, marine, air quality, ...): resolve
# UGC forecast/county zones to geometry via the per-zone endpoint (the /zones
# list endpoint drops geometry), cached to disk since zone shapes are static.
# ---------------------------------------------------------------------------
_zone_cache = None
_zone_cache_save_warned = False
# Zones this process resolved: what a save adds to the file on disk. The
# file is shared by every lane, and each used to write back the whole cache
# as IT had loaded it -- so two lanes resolving different zones kept only
# the last one's, and ~60 zones that fetch fine were never kept at all.
_zone_cache_added = set()
# Zones the endpoint has definitively nothing for (404, or no area in the
# answer): {zid: when}, on disk beside the cache. Left out, the same ~6
# retired zone ids were asked for again on every render.
_ZONE_MISS_TTL_S = 6 * 3600
_zone_misses = None
# zid -> (lon0, lon1, lat0, lat1): every cached zone's box, kept beside the
# cache (nws_zone_bbox.json, ~150 KB) so a view can be tested against the
# national feed without parsing the 68 MB geometry file -- 1.3 s a process,
# for a radar window that usually holds no zone alert at all.
_zone_bboxes = None
_zone_sides_for = None     # the cache file the two memos above were read beside


def _zone_sides_current():
    """Forget the miss memo and the box index when the cache file moved (a
    test pointing it at a temp dir): they describe the file they sit by."""
    global _zone_misses, _zone_bboxes, _zone_sides_for
    if _zone_sides_for != _ZONE_CACHE_FILE:
        _zone_misses = _zone_bboxes = None
        _zone_sides_for = _ZONE_CACHE_FILE


def _load_zone_cache():
    global _zone_cache
    if _zone_cache is None:
        try:
            with open(_ZONE_CACHE_FILE) as f:
                _zone_cache = json.load(f)
        except Exception:
            _zone_cache = {}
        _index_zone_bboxes(_zone_cache)
    return _zone_cache


def _zone_bbox_file():
    return os.path.join(os.path.dirname(_ZONE_CACHE_FILE), "nws_zone_bbox.json")


def _load_zone_bboxes():
    global _zone_bboxes
    _zone_sides_current()
    if _zone_bboxes is None:
        _zone_bboxes = {}
        try:
            with open(_zone_bbox_file()) as f:
                got = json.load(f)
            _zone_bboxes = {str(k): tuple(map(float, v)) for k, v in got.items()
                            if isinstance(v, list) and len(v) == 4}
        except Exception:
            pass
    return _zone_bboxes


def _entry_bbox(entry):
    """(lon0, lon1, lat0, lat1) of a cache entry's exteriors, or None."""
    xs, ys = [], []
    for poly in _zone_polys(entry):
        if poly and poly[0] and len(poly[0]) >= 3:
            a = np.asarray(poly[0], dtype=float)[:, :2]
            xs += [a[:, 0].min(), a[:, 0].max()]
            ys += [a[:, 1].min(), a[:, 1].max()]
    if not xs:
        return None
    return (float(min(xs)), float(max(xs)), float(min(ys)), float(max(ys)))


def _index_zone_bboxes(cache, zids=None):
    """Box every cached zone the index lacks (or just `zids`), and keep the
    index on disk when it grew. Best-effort: an index that cannot be written
    only means the next process parses the geometry file to decide."""
    index = _load_zone_bboxes()
    grew = False
    for zid in (cache if zids is None else zids):
        if zid in index and zids is None:
            continue
        bb = _entry_bbox(cache.get(zid))
        if bb is not None:
            index[zid] = bb
            grew = True
    if not grew:
        return
    tmp = f"{_zone_bbox_file()}.{os.getpid()}.tmp"
    try:
        try:
            with open(_zone_bbox_file()) as f:
                disk = json.load(f)
        except Exception:
            disk = {}
        disk.update({k: list(v) for k, v in index.items()})
        with open(tmp, "w") as f:
            json.dump(disk, f)
        os.replace(tmp, _zone_bbox_file())
    except Exception:
        with contextlib.suppress(OSError):
            os.remove(tmp)


@contextlib.contextmanager
def _zone_cache_lock():
    """An exclusive flock beside the cache while a save merges into it, so
    two lanes saving at once take turns instead of one losing its zones.
    No lock where there is no fcntl; the write itself is atomic anyway."""
    try:
        import fcntl
    except ImportError:                                  # pragma: no cover
        yield
        return
    os.makedirs(os.path.dirname(_ZONE_CACHE_FILE), exist_ok=True)
    with open(_ZONE_CACHE_FILE + ".lock", "a") as lk:
        fcntl.flock(lk, fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(lk, fcntl.LOCK_UN)


def _save_zone_cache():
    # Atomic write (temp file in the same dir + os.replace) so two GUI map jobs
    # rendering at once can't interleave into a half-written file -- a torn
    # nws_zone_geom.json would fail to parse next load and silently drop the whole
    # accumulated cache. os.replace is atomic on the same filesystem.
    #
    # And MERGED: under the lock, what is on disk now (other lanes' zones
    # included) plus the zones this process added, never this process's
    # stale copy of the whole thing.
    global _zone_cache_save_warned
    tmp = f"{_ZONE_CACHE_FILE}.{os.getpid()}.tmp"
    try:
        with _zone_cache_lock():
            try:
                with open(_ZONE_CACHE_FILE) as f:
                    disk = json.load(f)
            except Exception:
                disk = None
            if isinstance(disk, dict):
                for zid in _zone_cache_added:
                    if zid in _zone_cache:
                        disk[zid] = _zone_cache[zid]
                for zid, entry in disk.items():
                    _zone_cache.setdefault(zid, entry)
                out = disk
            else:
                out = _zone_cache
            with open(tmp, "w") as f:
                json.dump(out, f)
            os.replace(tmp, _ZONE_CACHE_FILE)
        _zone_cache_added.clear()
    except Exception as e:
        # A WARNING, and once: an unwritable cache is not a cosmetic miss --
        # every later run fetches the same zones all over again, and at
        # DEBUG that is how the .deb crawled api.weather.gov unnoticed.
        # Once, because a long-lived process saves after every resolve.
        if not _zone_cache_save_warned:
            _zone_cache_save_warned = True
            log.warning("NWS zone geometry cache not saved to %s (%s); "
                        "zone-based alerts will be re-fetched next run.",
                        _ZONE_CACHE_FILE, e)
        try:
            os.remove(tmp)
        except Exception:
            pass


def _zone_miss_file():
    return os.path.join(os.path.dirname(_ZONE_CACHE_FILE), "nws_zone_miss.json")


def _load_zone_misses():
    global _zone_misses
    _zone_sides_current()
    if _zone_misses is None:
        try:
            with open(_zone_miss_file()) as f:
                got = json.load(f)
            _zone_misses = {str(k): float(v) for k, v in got.items()}
        except Exception:
            _zone_misses = {}
    return _zone_misses


def _save_zone_misses():
    """The miss memo, pruned to the live ones; best-effort (a lost write only
    means those zones are asked for once more)."""
    now = time.time()
    live = {z: t for z, t in (_zone_misses or {}).items()
            if now - t <= _ZONE_MISS_TTL_S}
    tmp = f"{_zone_miss_file()}.{os.getpid()}.tmp"
    try:
        with open(tmp, "w") as f:
            json.dump(live, f)
        os.replace(tmp, _zone_miss_file())
    except Exception:
        with contextlib.suppress(OSError):
            os.remove(tmp)


def _zones_may_reach(zids, extent, pad=0.5, sketch=False):
    """False only when every zone is boxed (_zone_bboxes) and every box lies
    outside `extent` (padded): an alert that cannot touch the view. A zone
    with no box yet counts as maybe, so it is resolved as before -- except
    one the endpoint has nothing for (_zone_misses), which adds no geometry
    wherever it is. Unless the alert has a CAP `sketch` to fall back on
    when its zones give nothing: then it is resolved as before too."""
    lon0, lon1, lat0, lat1 = extent
    index = _load_zone_bboxes()
    misses = _load_zone_misses()
    now = time.time()
    for zid in zids:
        bb = index.get(zid)
        if bb is None:
            if not sketch and now - misses.get(zid, 0) <= _ZONE_MISS_TTL_S:
                continue
            return True
        if not (bb[1] < lon0 - pad or bb[0] > lon1 + pad
                or bb[3] < lat0 - pad or bb[2] > lat1 + pad):
            return True
    return False


def _zone_type(zid):
    # UGC 3rd char: Z -> forecast zone, C -> county zone.
    return "county" if len(zid) >= 3 and zid[2] == "C" else "forecast"


def _flat_entry(entry):
    """True for a cache entry from the era that stored bare exterior rings
    ([[pt, ...], ...]): its first element's first element is a coordinate
    pair, where the current format ([[exterior, hole, ...], ...]) has a
    ring there."""
    return (bool(entry) and bool(entry[0]) and bool(entry[0][0])
            and isinstance(entry[0][0][0], (int, float)))


def _zone_polys(entry):
    """A zone-cache entry as [[exterior, hole, ...], ...], whichever era
    wrote it: a flat-era entry's bare rings each become a hole-less
    polygon -- which is exactly what the old consumers built from them."""
    if not entry:
        return []
    if _flat_entry(entry):
        return [[ring] for ring in entry]
    return entry


def _zone_shape(poly_rings):
    """One cache polygon ([exterior, hole, ...]) as a healed shapely
    Polygon, holes kept -- buffer(0) mends self-intersections without
    filling interiors. None when the exterior is degenerate."""
    if not poly_rings or len(poly_rings[0]) < 3:
        return None
    try:
        return ShpPolygon(poly_rings[0],
                          holes=[h for h in poly_rings[1:] if len(h) >= 3]
                          ).buffer(0)
    except Exception:
        return None


def _resolve_zone_geoms(zone_ids, timeout=15):
    """{zone_id: [[exterior, hole, ...], ...]} for the given UGC ids,
    filling any cache misses from the per-zone NWS endpoint in parallel.

    Flat-era entries (see _flat_entry) count as misses too: their interior
    rings were dropped at fetch time and only the endpoint still knows them
    (Niihau out of PHZ112), so the cache heals itself the next time an
    alert actually needs the zone -- but a refetch that fails leaves the
    flat entry standing, because crude geometry beats a zone missing from
    a live warning. Only successful fetches are cached, so a transient
    failure simply retries next render. Read entries through _zone_polys,
    which levels both eras."""
    cache = _load_zone_cache()
    misses = _load_zone_misses()
    now = time.time()
    missing = sorted({z for z in zone_ids
                      if (z not in cache or _flat_entry(cache.get(z)))
                      and now - misses.get(z, 0) > _ZONE_MISS_TTL_S})
    if missing:
        def _one(zid):
            # (zid, polys) -- polys None when the answer was transient (a
            # timeout, a 5xx: ask again next render), [] when the endpoint
            # has nothing for this zone (remembered, see _ZONE_MISS_TTL_S).
            try:
                r = requests.get(f"{ZONE_URL}/{_zone_type(zid)}/{zid}", timeout=timeout,
                                 headers={"User-Agent": _UA, "Accept": "application/geo+json"})
                if r.status_code == 200:
                    return zid, _geojson_polys(r.json().get("geometry"))
                if r.status_code in (400, 404, 410):
                    return zid, []
            except Exception:
                pass
            return zid, None
        got = []
        gone = False
        with ThreadPoolExecutor(max_workers=12) as ex:
            for zid, polys in ex.map(_one, missing):
                if polys:
                    cache[zid] = polys
                    _zone_cache_added.add(zid)
                    got.append(zid)
                elif polys is not None and zid not in cache:
                    misses[zid] = now
                    gone = True
        if gone:
            _save_zone_misses()
        if got:
            _save_zone_cache()
            _index_zone_bboxes(cache, zids=got)
            log.info("Resolved %d/%d new or flat-era NWS zone geometries.",
                     len(got), len(missing))
    return cache


def zone_shapes(zone_ids, timeout=15):
    """{zone_id: shapely geometry} for UGC zone ids, through the same on-disk
    cache as everything above: misses are fetched in parallel and kept, so a
    zone is fetched once per install rather than once per render.

    For callers that union zones themselves -- the 24 state hazard maps, which
    used to fetch each zone one GET at a time on every run and throw the shapes
    away at exit. A zone the endpoint would not answer is simply absent."""
    ids = sorted(set(zone_ids))
    geoms = _resolve_zone_geoms(ids, timeout=timeout)
    out = {}
    for zid in ids:
        shapes = [s for s in map(_zone_shape, _zone_polys(geoms.get(zid)))
                  if s is not None and not s.is_empty]
        if shapes:
            out[zid] = shapes[0] if len(shapes) == 1 else unary_union(shapes)
    return out


def _shape_rings(geom):
    """(rings, holes) of a shapely Polygon/MultiPolygon as parallel lists:
    rings[i] is an exterior [(lon,lat),...] and holes[i] the list of interior
    rings punched out of it. The interiors are not a nicety -- the marine
    zones around an island UNION to an annulus (PHZ110-113 make a ring of
    water around Kauai), and dropping the interior ring painted the one piece
    of ground the alert explicitly does not cover."""
    if geom is None or geom.is_empty:
        return [], []
    if geom.geom_type == "Polygon":
        polys = [geom]
    elif geom.geom_type in ("MultiPolygon", "GeometryCollection"):
        polys = [g for g in geom.geoms
                 if getattr(g, "geom_type", "") == "Polygon"]
    else:
        return [], []
    return ([list(g.exterior.coords) for g in polys],
            [[list(i.coords) for i in g.interiors] for g in polys])


def _build_zone_alerts(feats, extent, timeout=15, keep=None, statements=True,
                       tiers=None, convective=None):
    """Zone-based (non-polygon) alerts from raw `feats` intersecting `extent`.
    Each alert's affected forecast/county zones are resolved to geometry and
    UNIONED (so the area shows as one clean boundary, not a mesh of county lines).
    `keep(event)` filters which products to include (default: every zone WWA plus
    the statement products per `statements` -- a fog/wind SPS is issued by zone,
    not polygon, so it only reaches the map through this pass).
    Does the per-zone geometry fetch; raises only if that fetch is wrapped by the
    caller. Otherwise pure over `feats`."""
    keep = keep or _zone_keep(statements)
    per_alert, ids = [], set()
    for f in feats:
        p = f.get("properties", {}) or {}
        event = p.get("event", "") or ""
        # Polygon-carrying -> storm path, EXCEPT the coastal TC family: their
        # attached polygon is a ~20-vertex sketch of the zones they list, and
        # the zones are the product (see COASTAL_TC_EVENTS).
        if f.get("geometry") is not None and event not in COASTAL_TC_EVENTS:
            continue
        # Tier-filter BEFORE the zone-geometry resolve so a warnings-only chart
        # never pays for the advisories' zone fetches.
        if not keep(event) or not _tier_ok(event, tiers):
            continue
        # Zone pass -> zone=True: a zone-issued statement (fog, gusty wind) is
        # NOT convective, unlike its storm-based namesake.
        if not _convective_ok(event, convective, zone=True):
            continue
        zids = [u.rstrip("/").split("/")[-1] for u in (p.get("affectedZones") or [])]
        zids = [z for z in zids if z]
        if not zids:
            continue
        # The feed is national and the view is not: an alert whose zones
        # are all known to lie elsewhere is dropped here, before its zones
        # are healed, unioned and filtered at the end. Every render paid
        # for the whole country -- ~2,600 zone polygons, 4-10 s -- to keep
        # none of them on a NEXRAD site's window (KHTX, 2026-09-24).
        if not _zones_may_reach(zids, extent,
                                sketch=f.get("geometry") is not None):
            continue
        ids.update(zids)
        per_alert.append((p, zids, f.get("geometry")))
    if not per_alert:
        return []
    geoms = _resolve_zone_geoms(sorted(ids), timeout=min(timeout, 15))
    alerts = []
    for p, zids, cap_geom in per_alert:
        polys = []
        for zid in zids:
            for poly in _zone_polys(geoms.get(zid)):
                sp = _zone_shape(poly)
                if sp is not None:
                    polys.append(sp)
        if not polys:
            # The courtesy CAP sketch rather than nothing: crude edges beat a
            # Hurricane Warning that vanishes because the zone endpoint would
            # not answer. zone=False -- it IS the attached polygon.
            rings = [r for r in _geojson_rings(cap_geom)
                     if len(r) >= 3 and _ring_hits_extent(r, extent)]
            if rings:
                alerts.append(_alert_record(p, rings))
            continue
        try:
            rings, holes = _shape_rings(unary_union(polys))
        except Exception:
            rings, holes = [list(pp.exterior.coords) for pp in polys], None
        holes = holes or [[] for _ in rings]
        # Extent-filter by POLYGON, not by ring: a hole belongs to its
        # exterior and goes (or stays) with it.
        keep_ix = [i for i, rr in enumerate(rings) if _ring_hits_extent(rr, extent)]
        if not keep_ix:
            continue
        alerts.append(_alert_record(p, [rings[i] for i in keep_ix], zone=True,
                                    holes=[holes[i] for i in keep_ix]))
    return alerts


# UGC prefixes that mark a MARINE zone (coastal waters, offshore, Great
# Lakes). The 3rd-char Z/C split says forecast-vs-county; it does not say
# wet-vs-dry -- that is the first two letters.
_MARINE_UGC_PREFIXES = frozenset({
    "AM", "AN", "GM", "LC", "LE", "LH", "LM", "LO", "LS",
    "PH", "PK", "PM", "PS", "PZ", "SL",
})


def fetch_tc_zone_geoms(events=None, timeout=20, land_only=True):
    """The active coastal-TC watches/warnings as [(event, shapely_geom,
    is_marine)], ZONE-resolved.

    For the NHC cone charts: the alerts feed attaches a ~20-vertex courtesy
    sketch to these zone products, and a chart that draws it paints Niihau
    as a lump. The zones are the product (see COASTAL_TC_EVENTS); their
    union hugs the coastline the base map draws, and staying in shapely the
    whole way keeps any holes the union has. The attached sketch is only
    the per-alert fallback for a zone endpoint that will not answer.

    Each alert contributes up to TWO entries -- its land zones and its
    marine zones, unioned separately -- because the consumers differ: the
    cone PNG paints the land side opaque and leaves the water to NHC's own
    coastal-breakpoint layer (an ocean-sized opaque fill would bury the map
    it is warning about), while the interactive viewer carries both as
    translucent, toggleable fills. `land_only` drops the marine side
    entirely and never resolves its zones. Best-effort: returns [] rather
    than raising."""
    evs = tuple(events) if events else tuple(sorted(COASTAL_TC_EVENTS))
    try:
        feats = _fetch_active_features(evs, timeout)
    except Exception as e:                                     # noqa: BLE001
        log.warning("TC zone geoms: alerts fetch failed (%s)", e)
        return []
    per, ids = [], set()
    for f in feats:
        p = f.get("properties", {}) or {}
        event = p.get("event", "") or ""
        if event not in evs:
            continue
        zids = [u.rstrip("/").split("/")[-1]
                for u in (p.get("affectedZones") or [])]
        zids = [z for z in zids if z]
        land = [z for z in zids if z[:2] not in _MARINE_UGC_PREFIXES]
        marine = ([] if land_only
                  else [z for z in zids if z[:2] in _MARINE_UGC_PREFIXES])
        if land_only and not land:
            continue              # marine-only: the breakpoint layer's job
        if not land and not marine and f.get("geometry") is None:
            continue
        ids.update(land)
        ids.update(marine)
        per.append((event, land, marine, f.get("geometry")))
    geoms = _resolve_zone_geoms(sorted(ids), timeout=min(timeout, 15)) if ids else {}

    def _union(zone_ids):
        polys = []
        for zid in zone_ids:
            for poly in _zone_polys(geoms.get(zid)):
                sp = _zone_shape(poly)
                if sp is not None:
                    polys.append(sp)
        if not polys:
            return None
        try:
            return unary_union(polys)
        except Exception:
            return None

    out = []
    for event, land, marine, cap in per:
        lg = _union(land)
        if lg is None and cap is not None and (land or not marine):
            # The courtesy sketch, rather than nothing -- but only on the
            # land side, and never for a marine-only alert (the sketch
            # outlines water the breakpoint layer already owns).
            try:
                from shapely.geometry import shape as _shape
                lg = _shape(cap)
            except Exception:
                lg = None
        if lg is not None and not lg.is_empty:
            out.append((event, lg, False))
        mg = _union(marine)
        if mg is not None and not mg.is_empty:
            out.append((event, mg, True))
    return out


def fetch_zone_alerts(extent, timeout=20, events=None, statements=True,
                      tiers=None, convective=None):
    """Return the zone-based alerts intersecting `extent`. With no `events` the
    whole active feed is pulled and every zone WWA kept (see _zone_keep); pass
    `events` to restrict to a specific comma-joined NWS event list. Raises on the
    alerts fetch -- callers wrap this."""
    feats = _fetch_active_features(events, timeout)
    keep = None if not events else (lambda e: True)   # explicit list -> keep all
    return _build_zone_alerts(feats, extent, timeout=min(timeout, 15), keep=keep,
                              statements=statements, tiers=tiers,
                              convective=convective)


# Where an NWS alert can be at all: the states, the territories and the marine
# zones around them, as lon/lat boxes (lon W, lon E, lat S, lat N). Generous on
# purpose -- a box too big costs one pointless fetch, a box too small silently
# drops a live warning -- so the first box runs south to the equator and east
# to 50W to take in the NHC offshore zones of the Caribbean and the tropical
# Atlantic, and the Guam box spans the Micronesian zones WFO Guam covers.
NWS_ALERT_AREAS = (
    (-180.0, -50.0, 0.0, 75.0),      # CONUS, Alaska, Hawaii, PR/USVI + waters
    (160.0, 180.0, 45.0, 60.0),      # Aleutians and Bering Sea past the dateline
    (130.0, 175.0, 0.0, 25.0),       # Guam, the CNMI and Micronesia
    (-175.0, -165.0, -17.0, -10.0),  # American Samoa
)


def nws_alerts_can_reach(extent):
    """True when `extent` (lon_min, lon_max, lat_min, lat_max) overlaps an
    area the NWS issues alerts for (NWS_ALERT_AREAS).

    fetch_alerts downloads the national feed and resolves every zone-based
    product in it to geometry before it can filter by extent, so a view
    abroad (the WSR-88Ds in Korea) pays all of that to draw nothing. Callers
    ask this first. A view across the dateline is also tried shifted by 360
    degrees, and an extent that cannot be read answers True, so a doubt
    costs a fetch rather than a warning."""
    try:
        x0, x1, y0, y1 = (float(v) for v in extent)
    except (TypeError, ValueError):
        return True
    for shift in (0.0, 360.0, -360.0):
        for bx0, bx1, by0, by1 in NWS_ALERT_AREAS:
            if (x0 + shift < bx1 and x1 + shift > bx0
                    and y0 < by1 and y1 > by0):
                return True
    return False


def fetch_alerts(extent, timeout=15, winter=True, statements=True, tiers=None,
                 convective=None):
    """Merged (storm-based polygon + optional zone-based) alerts for `extent`,
    sorted so severe paints last. Returns (alerts, valid_str). When `winter` is
    set, the zone-resolved pass adds EVERY zone-based W/W/A that carries no
    polygon -- the winter/cold suite, the flood/heat/fire/wind/marine/air-quality
    families, etc. -- which would otherwise be dropped. The whole active feed is
    downloaded ONCE and partitioned into the polygon and zone passes. The
    polygon fetch's failure propagates; the zone pass is best-effort (logged,
    then skipped) so a zone-endpoint hiccup never blanks the convective warnings.

    (`winter` is a legacy name -- it now toggles ALL zone-based alerts, not just
    the winter suite; kept for the existing callers.)

    `statements` rides both passes: the Special / Marine Weather Statements come
    in with the triad by default (storm-based SPS via the polygon pass, zone-based
    fog/wind SPS via the zone pass); pass False for a triad-only chart.

    `tiers` splits the product: WATCH_WARN_TIERS for the actionable
    watch/warning/statement chart, ADVISORY_TIERS for the advisory chart,
    None (default) for one combined map. `convective` splits the other way --
    True for the thunderstorm hazards, False for the synoptic ones (see
    is_convective) -- so the three charts are convective / non-convective
    watch-warn / advisory."""
    feats = _fetch_active_features(timeout=timeout)
    # The coastal TC family defers to the zone pass exactly when that pass
    # will run; with winter off, the polygon pass keeps their CAP sketch --
    # a crude Hurricane Watch on the triad-only chart beats a missing one.
    alerts = _build_polygon_alerts(feats, extent, statements, tiers, convective,
                                   defer_coastal_tc=winter)
    valid = datetime.now(timezone.utc).strftime("%H:%M UTC")
    if winter:
        try:
            alerts = alerts + _build_zone_alerts(feats, extent,
                                                 timeout=max(timeout, 20),
                                                 statements=statements,
                                                 tiers=tiers,
                                                 convective=convective)
        except Exception as e:
            log.warning("Zone-based alerts skipped (%s)", e)
            # The coastal TC alerts were deferred INTO that pass; salvage
            # their CAP sketches rather than losing them with it.
            have = {a.get("id") for a in alerts}
            alerts = alerts + [
                a for a in _build_polygon_alerts(feats, extent, statements,
                                                 tiers, convective)
                if a["event"] in COASTAL_TC_EVENTS and a.get("id") not in have]
    alerts.sort(key=lambda a: a["rank"])
    return alerts, valid


# ---------------------------------------------------------------------------
# Alerts IN TIME: what was in effect at each frame of a loop. /alerts/active
# answers for this minute only, so a radar loop wore this minute's warnings on
# every frame -- a tornado warning issued at the end of the loop sat on the
# storm an hour before anyone warned it, and one that expired mid-loop was on
# no frame at all (Evan, 2026-09-29: "the warnings should trail with the
# loop"). The history endpoint lists every message SENT in a window,
# superseded, cancelled and expired ones included, and AlertTimeline replays
# them frame by frame.
# ---------------------------------------------------------------------------
ALERTS_HISTORY_URL = "https://api.weather.gov/alerts"
# How far before a loop's oldest frame the history reaches: an event in effect
# at that frame was last spoken of before it. Six hours holds a storm-based
# product's whole life (a flash flood warning runs to six); a longer-lived one
# updated since is fetched by the reference its update carries, and one never
# updated since is still in the active feed.
TIMELINE_LOOKBACK_H = 6.0
_HISTORY_MAX_PAGES = 25          # ~250 messages a page; a busy day is ~3/hour-of-loop
_PREDECESSOR_MAX = 40
# A message that ends its event where it names it: never drawn itself. (EXP is
# not here: "will be allowed to expire at 8:30" is issued BEFORE the end, and
# the warning is still in effect until then -- its VTEC end says when.)
_TERMINAL_ACTIONS = frozenset({"CAN", "UPG"})
_FOREVER = datetime.max.replace(tzinfo=timezone.utc)


def _parse_when(s):
    """An aware datetime from an NWS ISO timestamp, or None."""
    if not s:
        return None
    try:
        d = datetime.fromisoformat(str(s).replace("Z", "+00:00"))
    except ValueError:
        return None
    return d if d.tzinfo else d.replace(tzinfo=timezone.utc)


def _vtec_end(props):
    """The event's end off its P-VTEC (/...-260930T0130Z/), or None -- also
    for 000000T0000Z, "until further notice"."""
    raw = _first_param((props or {}).get("parameters", {}).get("VTEC")).strip()
    tail = raw.strip("/").rsplit("-", 1)[-1] if "-" in raw else ""
    if not tail.endswith("Z") or tail.startswith("000000"):
        return None
    try:
        return datetime.strptime(tail, "%y%m%dT%H%MZ").replace(tzinfo=timezone.utc)
    except ValueError:
        return None


def _iso_z(d):
    return d.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _fetch_history_features(start, end, timeout=15):
    """Every actual alert message SENT between `start` and `end`, national,
    all pages. Raises on the first page's failure; a later page that fails
    ends the walk with what came in (the newest messages come first)."""
    url = ALERTS_HISTORY_URL
    params = {"status": "actual", "start": _iso_z(start), "end": _iso_z(end),
              "limit": 500}
    out = []
    for page in range(_HISTORY_MAX_PAGES):
        try:
            r = requests.get(url, params=params, timeout=timeout,
                             headers={"User-Agent": _UA,
                                      "Accept": "application/geo+json"})
            r.raise_for_status()
            j = r.json()
        except Exception:
            if not page:
                raise
            log.warning("Alert history stopped at page %d; the oldest "
                        "messages are missing.", page + 1)
            break
        feats = j.get("features") or []
        out += feats
        nxt = (j.get("pagination") or {}).get("next")
        if not feats or not nxt:
            break
        url, params = nxt, None
    return out


def _zone_ids(props):
    return [u.rstrip("/").split("/")[-1]
            for u in (props or {}).get("affectedZones") or () if u]


def _feature_may_reach(f, extent):
    """Whether an alert message can touch `extent`: its polygon does, or one
    of its zones might (_zones_may_reach -- an unboxed zone counts)."""
    geom = f.get("geometry")
    if geom is not None and any(_ring_hits_extent(r, extent)
                                for r in _geojson_rings(geom) if r):
        return True
    p = f.get("properties") or {}
    if geom is not None and p.get("event") not in COASTAL_TC_EVENTS:
        return False          # a storm polygon is its own whole footprint
    zids = _zone_ids(p)
    return bool(zids) and _zones_may_reach(zids, extent,
                                           sketch=geom is not None)


def _fetch_predecessors(feats, start, since, extent, timeout=15):
    """The messages that in-view updates sent after `since` replaced, where
    those were sent before the history reaches (`start`): each governed its
    event from the loop's first frame until the update, and without it the
    event is missing from those frames. One GET each, a few abreast, capped."""
    have = {(f.get("properties") or {}).get("id") for f in feats}
    want = {}
    for f in feats:
        p = f.get("properties") or {}
        sent = _parse_when(p.get("sent"))
        if sent is None or sent <= since:
            continue
        refs = [r for r in p.get("references") or ()
                if r.get("identifier") not in have
                and (_parse_when(r.get("sent")) or start) < start]
        if refs and _feature_may_reach(f, extent):
            for r in refs:
                want.setdefault(r["identifier"], r.get("@id") or
                                f"{ALERTS_HISTORY_URL}/{r['identifier']}")
    urls = list(want.values())[:_PREDECESSOR_MAX]
    if not urls:
        return []

    def one(url):
        try:
            r = requests.get(url, timeout=timeout,
                             headers={"User-Agent": _UA,
                                      "Accept": "application/geo+json"})
            r.raise_for_status()
            j = r.json()
            return j if j.get("properties") else None
        except Exception:
            return None
    with ThreadPoolExecutor(max_workers=min(6, len(urls))) as ex:
        return [f for f in ex.map(one, urls) if f]


class _TimelineMsg:
    """One alert message on the timeline: in effect from `sent` until `end`
    unless a later message of its event replaces it first."""
    __slots__ = ("f", "p", "id", "event", "sent", "end", "terminal", "key",
                 "zones", "geom")

    def __init__(self, f, p, sent):
        self.f, self.p, self.sent = f, p, sent
        self.id = p.get("id") or f.get("id")
        self.event = p.get("event", "") or ""
        # The EVENT's end, not the message's: /alerts/active keeps a product
        # past its `expires` until it `ends` (a Flood Watch update the
        # office was late with, KMAF 2026-09-29). The VTEC end caps it, so
        # an EXP sent after the hour ("has expired") draws nothing.
        end = _parse_when(p.get("ends")) or _parse_when(p.get("expires"))
        vend = _vtec_end(p)
        self.end = min(end or _FOREVER, vend or _FOREVER)
        v = _parse_vtec(p)
        self.terminal = (p.get("messageType") == "Cancel"
                         or v.get("action") in _TERMINAL_ACTIONS)
        self.key = None
        if v:
            # An SPC watch is one event whoever speaks of it: the watch
            # number is national, and the county updates come from the WFOs.
            office = "" if (v["sig"] == "A" and v["phenom"] in ("TO", "SV")) \
                else v["office"]
            self.key = (office, v["phenom"], v["sig"], v["etn"])
        self.zones = _zone_ids(p)
        self.geom = f.get("geometry") is not None


class AlertTimeline:
    """Which NWS alerts were in effect when. `at(when)` answers what
    fetch_alerts would have returned at that instant, with the same options
    and in the same record shape, so a loop's frames each wear their own
    moment's warnings: a polygon appears when it was issued, takes each
    update's shape from the minute it was sent, and is gone when it was
    cancelled or expired.

    A VTEC product is one EVENT (office, phenomenon, significance, ETN) told
    in messages. At any moment each part of it is governed by the latest
    message sent about that part: the whole polygon for a storm-based
    warning, each zone for a zone product -- a follow-up's segments split an
    event's zones between continuing, extending and cancelling, and a watch
    is trimmed county by county. A cancelling segment sent in the same
    product as a continuing one yields to it (both carry the polygon). A
    message without VTEC (the Special Weather Statement) stands alone and is
    replaced by any later message that references it.

    Records are built once per (message, zones) and each distinct moment's
    list once, so a 200-frame loop costs what its handful of changes cost."""

    def __init__(self, feats, extent, *, winter=True, statements=True,
                 tiers=None, convective=None):
        self.extent = extent
        self.winter = winter
        self._opts = dict(statements=statements, tiers=tiers,
                          convective=convective)
        msgs = {}
        for f in feats:
            p = f.get("properties") or {}
            sent = _parse_when(p.get("sent") or p.get("effective"))
            if sent is None:
                continue
            m = _TimelineMsg(f, p, sent)
            if m.id and m.id not in msgs:
                msgs[m.id] = m
        replaced = {}
        for m in msgs.values():
            for r in m.p.get("references") or ():
                rid = r.get("identifier")
                if rid and m.sent < replaced.get(rid, _FOREVER):
                    replaced[rid] = m.sent
        events, loose = {}, []
        for m in msgs.values():
            if m.key:
                events.setdefault(m.key, []).append(m)
            else:
                m.end = min(m.end, replaced.get(m.id, _FOREVER))
                loose.append(m)
        self._events = []           # (polygon?, {part: (sents, msgs)})
        for ms in events.values():
            if not any(_feature_may_reach(m.f, extent) for m in ms):
                continue
            polygon = self._is_polygon(ms[0].event, any(m.geom for m in ms))
            parts = {}
            for m in ms:
                for part in (("*",) if polygon else m.zones):
                    parts.setdefault(part, []).append(m)
            for part, seq in parts.items():
                # Oldest first; at one instant a live message after a
                # terminal one, so the pick below prefers it.
                seq.sort(key=lambda m: (m.sent, not m.terminal))
                parts[part] = ([m.sent for m in seq], seq)
            self._events.append((polygon, parts))
        self._loose = [m for m in loose
                       if not m.terminal and _feature_may_reach(m.f, extent)]
        self._records = {}
        self._moments = {}

    def _is_polygon(self, event, has_geom):
        # fetch_alerts' split: a polygon is the product unless it is the
        # coastal TC family's sketch of the zones the zone pass draws.
        return has_geom and not (self.winter and event in COASTAL_TC_EVENTS)

    def in_effect(self, when):
        """[(message, zones or None)] in effect at `when` (aware datetime)."""
        from bisect import bisect_right
        out = []
        for polygon, parts in self._events:
            gov = {}
            for part, (sents, seq) in parts.items():
                i = bisect_right(sents, when) - 1
                if i < 0:
                    continue
                m = seq[i]
                if m.terminal or when >= m.end:
                    continue
                gov.setdefault(m.id, (m, []))[1].append(part)
            for m, zs in gov.values():
                out.append((m, None if polygon else frozenset(zs)))
        for m in self._loose:
            if m.sent <= when < m.end:
                out.append((m, None if self._is_polygon(m.event, m.geom)
                            else frozenset(m.zones)))
        return out

    def at(self, when):
        """The alert records in effect at `when`, severe last (a new list;
        the records are shared between the moments that hold them)."""
        held = self.in_effect(when)
        sig = frozenset((m.id, zs) for m, zs in held)
        if sig not in self._moments:
            alerts = []
            for m, zs in held:
                alerts += self._records_for(m, zs)
            alerts.sort(key=lambda a: a["rank"])
            self._moments[sig] = alerts
        return list(self._moments[sig])

    def _records_for(self, m, zones):
        k = (m.id, zones)
        if k in self._records:
            return self._records[k]
        if zones is None:
            recs = _build_polygon_alerts([m.f], self.extent, **self._opts)
        elif not self.winter:
            recs = []
        else:
            p = dict(m.p)
            p["affectedZones"] = [u for u in m.p.get("affectedZones") or ()
                                  if u.rstrip("/").split("/")[-1] in zones]
            f = dict(m.f, properties=p)
            try:
                recs = _build_zone_alerts([f], self.extent, timeout=20,
                                          **self._opts)
            except Exception as e:
                log.warning("Zone-based alert %s skipped (%s)", m.event, e)
                # fetch_alerts' salvage: a coastal TC product's CAP sketch
                # beats losing it with the zone pass.
                recs = [a for a in _build_polygon_alerts([f], self.extent,
                                                         **self._opts)
                        if a["event"] in COASTAL_TC_EVENTS]
        self._records[k] = recs
        return recs


def fetch_alert_timeline(extent, since, timeout=15, winter=True,
                         statements=True, tiers=None, convective=None):
    """An AlertTimeline for `extent` able to answer for any moment from
    `since` (the oldest frame's time) to now; options as fetch_alerts.

    The active feed is the one download that must succeed (it raises, as
    fetch_alerts does). The history is best-effort: without it every alert
    still appears when it was issued, but none that ended before now is on
    any frame. The replaced messages are the last, capped step
    (_fetch_predecessors)."""
    now = datetime.now(timezone.utc)
    since = min(since or now, now)
    start = since - timedelta(hours=TIMELINE_LOOKBACK_H)
    # Side by side: the two feeds are a second or three each.
    with ThreadPoolExecutor(max_workers=1) as ex:
        hist = ex.submit(_fetch_history_features, start, now, timeout)
        feats = _fetch_active_features(timeout=timeout)
        try:
            feats = feats + hist.result()
        except Exception as e:
            log.warning("Alert history unavailable (%s); each frame shows "
                        "the alerts in effect now that had been issued by "
                        "then.", e)
    try:
        feats = feats + _fetch_predecessors(feats, start, since, extent,
                                            timeout=timeout)
    except Exception as e:
        log.warning("Replaced alert messages not fetched (%s)", e)
    return AlertTimeline(feats, extent, winter=winter, statements=statements,
                         tiers=tiers, convective=convective)


# ---------------------------------------------------------------------------
# Draw
# ---------------------------------------------------------------------------
def alert_legend_handles(alerts, limit=8, fill=True):
    """Ordered (most-severe-first) legend Patches for pre-fetched `alerts`, plus
    the count of events beyond `limit`. Shared by draw_alerts' own legend and by
    callers that build ONE combined legend (e.g. the CONUS WWA product, which
    merges these with the SPC watch/MD handles). fill=False keys draw_alerts'
    rims-only look."""
    seen = {}
    for a in alerts:
        seen.setdefault(a["event"], wwa_style(a["event"], a["color"]))
    ordered = sorted(seen.items(), key=lambda kv: -_SEVERITY_RANK.get(kv[0], 10))
    handles = [mpatches.Patch(facecolor=mcolors.to_rgba(c, 0.35 if fill else 0.0),
                              edgecolor=c, linewidth=2,
                              hatch=h if fill else None, label=ev,
                              linestyle="--" if _is_statement(ev) else "-")
               for ev, (c, h) in ordered[:limit]]
    return handles, max(0, len(ordered) - limit)


def _tag_polygon(ax, alert, color, extent, zorder, placed=None):
    """Drop the alert's storm tag ('40 mph  1.00" hail') as a small chip at the
    centroid of its largest ring -- how the SPS's sub-severe gust/hail numbers get
    onto the map, since the product itself is just a polygon. Skipped when the
    centroid falls outside `extent`. Shares `placed` with the warning stamps so a
    statement's tag can't land on top of one.

    Returns True when the chip was drawn. A statement is the LOWEST-priority
    thing carrying a label on these charts, so when the ladder below finds no
    free slot it yields and returns False rather than overprinting a warning
    stamp or a city name -- nothing is lost, because the hazard list panel under
    the map prints every statement in full ("SPSFFC ... 40 mph wind, frequent
    cloud to ground lightning"). Best-effort: never raises."""
    try:
        big = max(alert["rings"], key=lambda r: ShpPolygon(r).area)
        cen = ShpPolygon(big).centroid
        x, y = cen.x, cen.y
        lon_min, lon_max, lat_min, lat_max = (
            extent if extent else ax.get_extent(ccrs.PlateCarree()))
        if not (lon_min <= x <= lon_max and lat_min <= y <= lat_max):
            return False
        if placed is not None:
            cw, ch = _chip_size(ax, (lon_min, lon_max, lat_min, lat_max),
                                chars=max(4, len(str(alert["tag"]))))
            # A short LADDER of anchors, not a single step down: a summer
            # afternoon in the Southeast posts four Special Weather Statements
            # inside a couple of degrees, and one nudge just stacked the second
            # chip onto the third. Rows first (a chip is far wider than it is
            # tall, so a slot above or below clears in less ground than one to
            # the side), then sideways, then the diagonals -- and never further
            # than one chip out, because a tag that marched off looking for
            # space would end up labelling ground the statement doesn't cover.
            for sx, sy in ((0, 0), (0, -1), (0, 1), (-1, 0), (1, 0),
                           (-1, -1), (1, -1), (-1, 1), (1, 1)):
                nx, ny = x + sx * cw * 1.05, y + sy * ch * 1.05
                if (lon_min <= nx <= lon_max and lat_min <= ny <= lat_max
                        and _is_clear(nx, ny, cw, ch, placed)):
                    x, y = nx, ny
                    break
            else:
                return False     # boxed in -- yield, the panel still has it
            placed.append((x, y, cw, ch))
        t = ax.text(x, y, alert["tag"], ha="center", va="center",
                    fontsize=7, fontweight="bold", color="black",
                    zorder=zorder, transform=ccrs.PlateCarree(),
                    bbox=dict(boxstyle="round,pad=0.18", facecolor=color,
                              edgecolor="black", linewidth=0.8, alpha=0.9))
        # The ground the chip names, whichever rung of the ladder it took:
        # a viewer that keeps labels their size as it zooms holds the chip
        # this far from the centroid on SCREEN (radar_nexrad's overlay).
        t._fb_tie = (float(cen.x), float(cen.y))
        return True
    except Exception:
        return False


# --- Warning STAMPS ---------------------------------------------------------
# The state WWA maps spell a hazard out on the polygon ("FLASH FLOOD WARNING").
# A CONUS/sector chart can't afford that -- a squall line is twenty boxes -- so
# here the storm-based warnings carry their VTEC phenomenon code instead: FF.W,
# TO.W, SV.W. Three characters, the same vocabulary the hazard plate under the
# map already prints ("KCAE FF.W #0015"), and enough to say WHICH warning that
# box is without reading the legend.
#
# Stamped: storm-based (polygon) WARNINGS only. A zone-based warning is a
# state-sized area you can already find, the watches and advisories are the
# backdrop, and the statements carry their own storm-tag chip (_tag_polygon).
_VTEC_STAMP = {
    "Tornado Warning": "TO.W", "Severe Thunderstorm Warning": "SV.W",
    "Flash Flood Warning": "FF.W", "Flood Warning": "FA.W",
    "Special Marine Warning": "MA.W", "Snow Squall Warning": "SQ.W",
    "Dust Storm Warning": "DS.W", "Extreme Wind Warning": "EW.W",
    "Tsunami Warning": "TS.W", "Storm Surge Warning": "SS.W",
    "Hurricane Warning": "HU.W", "Tropical Storm Warning": "TR.W",
    "Coastal Flood Warning": "CF.W", "Blizzard Warning": "BZ.W",
    "Ice Storm Warning": "IS.W", "Winter Storm Warning": "WS.W",
    "Red Flag Warning": "FW.W", "High Wind Warning": "HW.W",
    "Storm Warning": "SR.W", "Gale Warning": "GL.W",
    "Hurricane Force Wind Warning": "HF.W", "High Surf Warning": "SU.W",
    "Extreme Cold Warning": "EC.W", "Hard Freeze Warning": "HZ.W",
    "Freeze Warning": "FZ.W", "Extreme Heat Warning": "EH.W",
    "Excessive Heat Warning": "EH.W",
}


def _stamp_text(event):
    """VTEC-style code for a warning: the table above, else the initials of the
    event's words ("Lake Effect Snow Warning" -> "LE.W"), or the first two
    letters when it's a one-word product."""
    e = event or ""
    if e in _VTEC_STAMP:
        return _VTEC_STAMP[e]
    words = [w for w in e.replace("Warning", "").split() if w]
    if len(words) >= 2:
        code = (words[0][0] + words[1][0])
    elif words:
        code = words[0][:2]
    else:
        code = "WX"
    return code.upper() + ".W"


def _chip_size(ax, extent, chars=4, fontsize=7):
    """(width, height) of a text chip in DATA degrees, measured off the axis
    rather than assumed as a fraction of the view.

    This is what keeps the anti-collision nudge honest: a CONUS view is ~24 deg
    tall and a state sector ~5, so a nudge expressed as 'a few percent of the
    view' walks a CONUS stamp clear across a state while barely moving a sector
    one. Falls back to a rough fraction if the axis can't be measured yet."""
    lon_min, lon_max, lat_min, lat_max = extent
    dlon, dlat = lon_max - lon_min, lat_max - lat_min
    try:
        bb = ax.get_window_extent()
        scale = ax.figure.dpi / 72.0
        h_pt, w_pt = fontsize * 1.7 + 5, fontsize * 0.62 * chars + 8
        if bb.width > 0 and bb.height > 0:
            return (w_pt * scale / bb.width) * dlon, (h_pt * scale / bb.height) * dlat
    except Exception:
        pass
    return 0.05 * dlon, 0.02 * dlat


def _is_clear(x, y, w, h, placed):
    """True if a w-by-h chip centred on (x, y) misses every chip already in
    `placed`, each of which is an (x, y, w, h) rectangle centred the same way.

    Measuring against the STORED chip's width as well as the incoming one is the
    whole point: 'FF.W' is four characters and '55 mph  0.25" hail' is eighteen,
    so a test that knew only the incoming width treated the wide chip as a point
    and stamped the narrow one straight through the middle of it -- which is
    exactly what buried the Atlanta-area statement tags."""
    for px, py, pw, ph in placed:
        if abs(x - px) < (w + pw) * 0.5 and abs(y - py) < (h + ph) * 0.5:
            return False
    return True


def _stamp_face(color):
    """Chip fill for a stamp: the hazard's own hue at a readable brightness. The
    Flash Flood Warning green (#00441B) is near-black by design -- right for a
    fill under a rim, wrong for a 4-character chip, which just reads as a black
    box. Lifting VALUE while holding hue/saturation keeps the chip unmistakably
    flood-green."""
    r, g, b = mcolors.to_rgb(color)
    h, s, v = colorsys.rgb_to_hsv(r, g, b)
    return colorsys.hsv_to_rgb(h, s, 0.85) if v < 0.55 else (r, g, b)


def _ink(rgb):
    """Black or white text, whichever holds up on `rgb` (sRGB luminance)."""
    r, g, b = rgb
    return "black" if (0.299 * r + 0.587 * g + 0.114 * b) > 0.55 else "white"


def _stamp_warning(ax, alert, color, extent, zorder, placed):
    """Stamp `alert`'s VTEC code just above its biggest ring, the way the SPC
    watch boxes carry their 'WW ###' -- above rather than centered, because a
    storm-based warning is often no bigger than the stamp itself. Falls below
    the box when it's against the top of the view. Best-effort: never raises."""
    try:
        big = max(alert["rings"], key=lambda r: ShpPolygon(r).area)
        p = ShpPolygon(big)
        if not p.is_valid:
            p = p.buffer(0)
        minx, miny, maxx, maxy = p.bounds
        if extent:
            lon_min, lon_max, lat_min, lat_max = extent
        else:
            lon_min, lon_max, lat_min, lat_max = ax.get_extent(ccrs.PlateCarree())
        if not (lon_min <= (minx + maxx) / 2 <= lon_max
                and lat_min <= (miny + maxy) / 2 <= lat_max):
            return                                  # box's center is off the view
        cw, ch = _chip_size(ax, (lon_min, lon_max, lat_min, lat_max))
        x = min(max((minx + maxx) / 2, lon_min + 0.6 * cw), lon_max - 0.6 * cw)
        # Two anchors, both touching the box: above it, else below. A stamp that
        # marched off looking for free space would end up labeling empty ground a
        # couple of degrees from its own polygon, so when neither is clear it
        # takes the first anyway -- overlapping a neighbor beats lying about
        # where the warning is.
        above = (maxy + 0.3 * ch, "bottom")
        below = (miny - 0.3 * ch, "top")
        spots = [above, below] if maxy < lat_max - 1.2 * ch else [below, above]
        y, va = next((s for s in spots
                      if lat_min < s[0] < lat_max and _is_clear(x, s[0], cw, ch, placed)),
                     spots[0])
        placed.append((x, y, cw, ch))
        face = _stamp_face(color)
        ink = _ink(face)
        txt = ax.text(x, y, _stamp_text(alert["event"]), ha="center", va=va,
                      fontsize=7, fontweight="bold", color=ink, zorder=zorder,
                      transform=ccrs.PlateCarree(),
                      bbox=dict(boxstyle="round,pad=0.2", facecolor=face,
                                edgecolor="black", linewidth=0.9, alpha=0.95))
        txt.set_path_effects([pe.withStroke(
            linewidth=1.8, foreground="white" if ink == "black" else "black")])
        # The box edge the stamp stands on (see _tag_polygon's _fb_tie).
        txt._fb_tie = (float(x), float(maxy if va == "bottom" else miny))
    except Exception:
        pass


def _stamp_budget(alerts, limit):
    """Which alerts get a stamp: storm-based warnings, most severe first, capped
    at `limit`. A second box of the SAME event still gets its own stamp -- two
    Flash Flood Warnings are two warnings -- the cap is what keeps a CONUS-wide
    squall line from stamping itself into a wall of text."""
    if not limit:
        return set()
    warn = [a for a in alerts
            if not a.get("zone") and alert_tier(a["event"]) == TIER_WARNING]
    warn.sort(key=lambda a: -a.get("rank", 0))
    return {id(a) for a in warn[:limit]}


def seed_spots(ax, extent, points, *, chars=9):
    """Turn bare (lon, lat) anchors -- city dots, jet stamps, anything a host
    chart has already committed the ground to -- into chip rectangles for the
    `spots` occupancy list, so the hazard tags dodge them.

    `chars` is how wide to assume those anchors are; the default stands in for a
    city name, which is what this exists for. Never raises."""
    try:
        cw, ch = _chip_size(ax, extent, chars=chars)
    except Exception:
        return []
    return [(float(lo), float(la), cw, ch) for lo, la in points]


def _ring_signed_area(ring):
    """Shoelace sum (doubled): > 0 means counterclockwise. Works whether or
    not the ring repeats its first point at the end."""
    s = 0.0
    n = len(ring)
    for i in range(n):
        x0, y0 = ring[i][0], ring[i][1]
        x1, y1 = ring[(i + 1) % n][0], ring[(i + 1) % n][1]
        s += x0 * y1 - x1 * y0
    return s


def _poly_path(ring, holes=()):
    """One fillable matplotlib Path: `ring` minus its `holes`, as subpaths of
    a single compound path. Winding is ENFORCED (exterior counterclockwise,
    holes clockwise) rather than trusted, because every matplotlib backend
    fills by the nonzero rule, under which a hole wound the same way as its
    exterior fills right back in -- and neither the GeoJSON feeds nor a
    shapely union promise an orientation. Returns None when the exterior
    itself is degenerate (nothing honest to fill).

    For DRAWING only: the returned path's contains_point ignores winding
    (it answers "in any subpath?"), so hit-testing must ask the rings
    individually -- inside the exterior and inside no hole -- the way the
    globe's hazardAt does."""
    def _pts(r, ccw):
        pts = [(float(q[0]), float(q[1])) for q in r]
        if len(pts) >= 2 and pts[0] == pts[-1]:
            pts = pts[:-1]                       # CLOSEPOLY closes it below
        if len(pts) < 3:
            return None
        if (_ring_signed_area(pts) > 0) != ccw:
            pts.reverse()
        return pts
    ext = _pts(ring, True)
    if ext is None:
        return None
    verts, codes = [], []
    for pts in [ext] + [p for p in (_pts(h, False) for h in holes or ())
                        if p is not None]:
        verts += pts + [pts[0]]
        codes += ([MplPath.MOVETO] + [MplPath.LINETO] * (len(pts) - 1)
                  + [MplPath.CLOSEPOLY])
    return MplPath(verts, codes)


def draw_alerts(ax, alerts, extent=None, *, legend=True, zorder=6.0,
                accent="#00BFFF", label_statements=True,
                tag_zorder=TAG_ZORDER, label_warnings=True, label_limit=10,
                spots=None, legend_box=None, fill=True):
    """Draw pre-fetched `alerts` onto PlateCarree axis `ax`: a translucent fill
    plus a bold outline (black-stroked so it reads over both dark bed and bright
    echoes), highest-severity last. Statements (SPS/MWS) draw DASHED at a lighter
    fill and, with label_statements, carry a chip with their storm tag ("40 mph"),
    so they stay visibly a notch below the solid warning boxes.

    A storm-based WARNING gets two things the lesser tiers don't: a WHITE ring
    between its rim and the black casing, and its VTEC code stamped above the box
    (FF.W / TO.W / SV.W -- see _stamp_warning). Both exist for one reason: the
    flood family is green and it draws over green reflectivity, so a dark-green
    Flash Flood Warning could sit invisible on top of the very echo that caused
    it. `label_limit` caps the stamps (most severe first) so a CONUS-wide squall
    line doesn't stamp itself into a wall of text; label_warnings=False turns
    them off for a chart that's too small or too busy to carry them.

    Adds a compact hazard legend unless legend=False. Returns the number of
    alerts drawn. Pure draw -- no network.

    fill=False draws the rims alone: no translucent fill and no hatch, one
    patch per ring. The NEXRAD pane's look (Evan, 2026-09-29) -- a fill
    over reflectivity shifts the colors the echoes are read by.

    `spots` is a caller-owned occupancy list of (lon, lat, w, h) chip rectangles
    -- pre-seed it via seed_spots() with the city dots the host chart is about
    to stamp, and hand the SAME list to draw_spc_watches, so all three families
    of tag dodge each other instead of only their own kind."""
    if not alerts:
        return 0
    seen = {}                                       # event -> (color, hatch), for legend
    stamped = _stamp_budget(alerts, label_limit) if label_warnings else set()
    stamp_spots = spots if spots is not None else []   # stamp anti-collision
    stamp_later, tag_later = [], []                 # deferred labels, see below
    for a in alerts:
        color, hatch = wwa_style(a["event"], a["color"])
        seen.setdefault(a["event"], (color, hatch))
        # Zone-based winter/cold areas are broad, so draw them lighter and
        # thinner -- a backdrop under the tight, bold storm-based warning boxes.
        # Statements sit between the two: real storm polygons, but informational.
        is_zone = a.get("zone")
        is_stmt = _is_statement(a["event"])
        is_warn = not is_zone and not is_stmt and alert_tier(a["event"]) == TIER_WARNING
        fill_a = 0.09 if is_zone else (0.11 if is_stmt else (0.20 if is_warn else 0.14))
        lw = 1.7 if is_zone else (2.0 if is_stmt else (3.0 if is_warn else 2.4))
        ls = STATEMENT_DASH if is_stmt else "-"
        # Black casing on everything; the storm-based warnings additionally get a
        # white ring, which is what separates a dark-green rim from a green echo.
        stroke = [pe.withStroke(linewidth=lw + (3.4 if is_warn else 1.8),
                                foreground="black", **_ROUND_JOIN)]
        if is_warn:
            stroke.append(pe.withStroke(linewidth=lw + 1.7, foreground="white",
                                        **_ROUND_JOIN))
        holes = a.get("holes") or ()
        for k, ring in enumerate(a["rings"]):
            # One compound path per polygon, the interior rings riding as
            # subpaths: the fill leaves them empty and the outline strokes
            # their rims too -- an annular marine alert draws the island's
            # coast exactly because that coast is its own inner boundary.
            # (Hatch follows the fill logic, so a hatched hole stays bare.)
            path = _poly_path(ring, holes[k] if k < len(holes) else ())
            if path is None:
                continue
            if fill:
                ax.add_patch(mpatches.PathPatch(
                    path, facecolor=color, edgecolor="none",
                    alpha=fill_a, zorder=zorder, transform=ccrs.PlateCarree()))
            outline = mpatches.PathPatch(
                path, facecolor="none", edgecolor=color,
                linewidth=lw, alpha=1.0, zorder=zorder + 0.02,
                hatch=hatch if fill else None,
                linestyle=ls, transform=ccrs.PlateCarree(), **_ROUND_JOIN)
            outline.set_path_effects(stroke)
            ax.add_patch(outline)
        if label_statements and is_stmt and a.get("tag"):
            tag_later.append((a, color))
        elif id(a) in stamped:
            stamp_later.append((a, color))

    # Labels in TWO passes, constrained before flexible. A warning stamp is
    # pinned to the edge of its own box and takes its slot even when crowded
    # (see _stamp_warning) -- so it has to claim ground FIRST. A statement chip
    # can walk a ladder of nearby slots, so it goes second and dodges what is
    # already down. Interleaving the two in draw order was what left 'FF.W'
    # sitting across the leading digit of a '50 mph  0.50" hail' chip.
    for a, color in stamp_later:
        _stamp_warning(ax, a, color, extent, tag_zorder, stamp_spots)
    yielded = sum(not _tag_polygon(ax, a, color, extent, tag_zorder, stamp_spots)
                  for a, color in tag_later)
    if yielded:
        log.info("Storm-tag chips: %d of %d yielded (no clear slot); their "
                 "wording is in the hazard list panel.", yielded, len(tag_later))

    if legend and seen:
        handles, extra = alert_legend_handles(alerts, fill=fill)
        title = f"Active Hazards{f'  (+{extra} more)' if extra > 0 else ''}"
        if legend_box is None:
            leg = ax.legend(handles=handles, loc="lower left", fontsize=8,
                            title=title, framealpha=0.82, facecolor="#0b1016",
                            edgecolor=accent, labelcolor="white", borderpad=0.6)
            title_pt = 9
        else:
            # A STRIP UNDER THE MAP, the map's own width (figure coords). In the
            # corner the key is a panel parked on Nevada: it covers the ground
            # it is describing, it moves whenever the hazards do, and on a busy
            # day it grows down over the frame. Out here it is plate furniture,
            # a fixed band between the image and the colorbar, and the map keeps
            # all of itself.
            #
            # One row, expanded to fill the box: `mode="expand"` is what makes
            # the key exactly as wide as the map rather than as wide as its
            # longest label.
            leg = ax.figure.legend(
                handles=handles, loc="upper left", bbox_to_anchor=legend_box,
                bbox_transform=ax.figure.transFigure, mode="expand",
                ncol=max(1, len(handles)), fontsize=7, title=title,
                framealpha=0.82, facecolor="#0b1016", edgecolor=accent,
                labelcolor="white", borderpad=0.45, columnspacing=1.0,
                handletextpad=0.5, handlelength=1.6, borderaxespad=0.0)
            title_pt = 8
        if leg:
            leg.set_zorder(50)                      # above roads/cities/shields
            leg.get_title().set_color("white")
            leg.get_title().set_fontsize(title_pt)
            leg.get_title().set_fontweight("bold")
    return len(alerts)


def draw_wwa_overlay(ax, extent, *, timeout=15, legend=True, winter=True,
                     accent="#00BFFF", statements=True, tiers=None,
                     convective=None, label_warnings=True, label_limit=10):
    """Fetch + draw in one call (storm-based + optional winter/cold zone-based,
    plus the SPS/MWS statements unless statements=False). `tiers` restricts to
    the watch/warning or advisory tier (see alert_tier) and `convective` to the
    thunderstorm or synoptic half (see is_convective).
    Returns (n_drawn, valid_str). Never raises: on any failure it logs and
    returns (0, None) so the host map still renders."""
    try:
        alerts, valid = fetch_alerts(extent, timeout=timeout, winter=winter,
                                     statements=statements, tiers=tiers,
                                     convective=convective)
    except Exception as e:
        log.warning("WWA overlay skipped (fetch failed: %s)", e)
        return 0, None
    try:
        n = draw_alerts(ax, alerts, extent, legend=legend, accent=accent,
                        label_warnings=label_warnings, label_limit=label_limit)
    except Exception as e:
        log.warning("WWA overlay draw failed: %s", e)
        return 0, valid
    log.info("WWA overlay: %d active hazard polygon(s) drawn.", n)
    return n, valid


# ---------------------------------------------------------------------------
# SPC watches + Mesoscale Discussions -- draw. Watches belong on the CONUS/sector
# WWA product (they're official hazard products). The Mesoscale Discussions (SPC
# MCDs + WPC MPDs) are drawn on the dedicated Mesoscale Discussions chart instead
# (draw_spc_mcds + draw_wpc_mpds) so the hazard maps stay uncluttered.
# ---------------------------------------------------------------------------
def watch_records_in_view(extent, feats=None):
    """Records (see _watch_record) for the active SPC watches whose box touches
    `extent`, WITHOUT drawing -- so a caller that must size a chart panel before
    it has an axis can list the watches first. Pass `feats` (from
    fetch_spc_watches) to reuse one download for both this and the draw."""
    out = []
    for feat in (fetch_spc_watches() if feats is None else feats):
        rings = _geojson_rings(feat.get("geometry"))
        if any(len(r) >= 3 and _ring_hits_extent(r, extent) for r in rings):
            out.append(_watch_record(feat.get("properties", {}) or {}))
    return out


def draw_spc_watches(ax, extent, *, watch_zorder=6.2, label_watches=True,
                     feats=None, tag_zorder=TAG_ZORDER, spots=None):
    """Fetch + draw active SPC watches (parallelogram outlines) onto PlateCarree
    axis `ax`, filtered to `extent` (lon_min, lon_max, lat_min, lat_max) but NOT
    clipped -- a box that touches the view is drawn whole. With `label_watches`
    each box carries its 'WW ###' number near its top edge -- the number the
    watch is referred to by, and the same ETN the county-based SV.A/TO.A alerts
    inside it carry. Returns {'watches': n, 'handles': [Patch, ...],
    'watches_info': [record, ...]} so the caller can fold the legend entries into
    a combined 'Active Hazards' legend and list the numbers (see _watch_record).
    `feats` reuses an already-fetched feature list (watch_records_in_view) rather
    than pulling the IEM feed twice.
    Never raises: on any failure it logs and returns what it managed to draw."""
    stroke = [pe.withStroke(linewidth=3.6, foreground="black", **_ROUND_JOIN)]
    handles = {}                                    # label -> Patch (dedup)
    info = []
    n_watch = 0
    for feat in (fetch_spc_watches() if feats is None else feats):
        props = feat.get("properties", {}) or {}
        color, label = _watch_style(props)
        drawn_rings = []
        for ring in _geojson_rings(feat.get("geometry")):
            if len(ring) < 3 or not _ring_hits_extent(ring, extent):
                continue
            ax.add_patch(mpatches.Polygon(
                ring, closed=True, facecolor=color, edgecolor="none",
                alpha=0.08, zorder=watch_zorder, transform=ccrs.PlateCarree()))
            box = mpatches.Polygon(
                ring, closed=True, facecolor="none", edgecolor=color,
                linewidth=2.8, alpha=0.95, zorder=watch_zorder + 0.02,
                transform=ccrs.PlateCarree())
            box.set_path_effects(stroke)
            ax.add_patch(box)
            drawn_rings.append(ring)
        if not drawn_rings:
            continue
        n_watch += 1
        rec = _watch_record(props)
        info.append(rec)
        handles.setdefault(label, mpatches.Patch(
            facecolor=mcolors.to_rgba(color, 0.15), edgecolor=color,
            linewidth=2.2, label=label))
        # One 'WW ###' tag per watch, near the top edge of its largest piece.
        if label_watches and rec["number"] != "":
            try:
                lon, lat = _watch_tag_point(drawn_rings, extent)
                txt = f"WW {rec['number']}" + (" PDS" if rec["is_pds"] else "")
                # Share the hazard chips' occupancy list when the caller passes
                # one: on the convective chart a watch box and the warnings
                # inside it are the same weather, so their tags land close.
                if spots is not None:
                    cw, ch = _chip_size(ax, extent, chars=max(4, len(txt)))
                    for sy in (0, -1, 1):
                        ny = lat + sy * ch * 1.05
                        if _is_clear(lon, ny, cw, ch, spots):
                            lat = ny
                            break
                    spots.append((lon, lat, cw, ch))
                ax.text(lon, lat, txt, ha="center", va="center", fontsize=8,
                        fontweight="bold", color="white",
                        zorder=tag_zorder, transform=ccrs.PlateCarree(),
                        bbox=dict(boxstyle="round,pad=0.2", facecolor=color,
                                  edgecolor="white", linewidth=0.8, alpha=0.9),
                        path_effects=[pe.withStroke(linewidth=1.5,
                                                    foreground="black")])
            except Exception:
                pass
    log.info("SPC watches: %d in view.", n_watch)
    return {"watches": n_watch, "handles": list(handles.values()),
            "watches_info": info}


def draw_spc_mcds(ax, extent, *, md_zorder=6.4, label_mds=True,
                  tag_zorder=TAG_ZORDER):
    """Fetch + draw active SPC Mesoscale Discussions (dashed violet polygons with
    'MD ###' tags) onto PlateCarree axis `ax`, filtered to `extent` but NOT
    clipped. The severe-convective counterpart to the teal WPC MPDs; both are the
    content of the dedicated Mesoscale Discussions chart. Returns
    {'mds': n, 'handles': [Patch, ...]}. Never raises."""
    stroke = [pe.withStroke(linewidth=3.6, foreground="black", **_ROUND_JOIN)]
    handles = {}
    n_md = 0
    for feat in fetch_spc_mcds():
        props = feat.get("properties", {}) or {}
        num = props.get("num", "")
        rings = [r for r in _geojson_rings(feat.get("geometry"))
                 if len(r) >= 3 and _ring_hits_extent(r, extent)]
        if not rings:
            continue
        for ring in rings:
            ax.add_patch(mpatches.Polygon(
                ring, closed=True, facecolor=MD_COLOR, edgecolor="none",
                alpha=0.05, zorder=md_zorder, transform=ccrs.PlateCarree()))
            out = mpatches.Polygon(
                ring, closed=True, facecolor="none", edgecolor=MD_COLOR,
                linewidth=2.2, linestyle="--", alpha=0.95,
                zorder=md_zorder + 0.02, transform=ccrs.PlateCarree())
            out.set_path_effects(stroke)
            ax.add_patch(out)
        # One 'MD ###' tag per discussion, at the centroid of its largest piece.
        if label_mds and num != "":
            try:
                cen = ShpPolygon(max(rings, key=lambda r: ShpPolygon(r).area)).centroid
                ax.text(cen.x, cen.y, f"MD {num}", ha="center", va="center",
                        fontsize=8, fontweight="bold", color="white",
                        zorder=tag_zorder, transform=ccrs.PlateCarree(),
                        bbox=dict(boxstyle="round,pad=0.2", facecolor=MD_COLOR,
                                  edgecolor="white", linewidth=0.8, alpha=0.9),
                        path_effects=[pe.withStroke(linewidth=1.5, foreground="black")])
            except Exception:
                pass
        n_md += 1
        handles.setdefault("SPC Mesoscale Discussion", mpatches.Patch(
            facecolor=mcolors.to_rgba(MD_COLOR, 0.10), edgecolor=MD_COLOR,
            linewidth=2.0, linestyle="--", label="SPC Mesoscale Discussion"))
    log.info("SPC MCD overlay: %d mesoscale discussion(s) in view.", n_md)
    return {"mds": n_md, "handles": list(handles.values())}


def draw_wpc_mpds(ax, extent, *, mpd_zorder=6.3, label_mpds=True,
                  tag_zorder=TAG_ZORDER):
    """Fetch + draw active WPC Mesoscale Precipitation Discussions (dashed teal
    polygons with 'MPD ###' tags) onto PlateCarree axis `ax`, filtered to `extent`
    (lon_min, lon_max, lat_min, lat_max) but NOT clipped -- a polygon that touches
    the view is drawn whole. These are WPC's heavy-rain / flash-flood counterpart
    to the violet SPC MCDs. Returns {'mpds': n, 'handles': [Patch, ...]} so the
    caller can fold the legend entry into one combined 'Active Hazards' legend.
    Never raises: on any failure it logs and returns what it managed to draw."""
    stroke = [pe.withStroke(linewidth=3.6, foreground="black", **_ROUND_JOIN)]
    handles = {}
    n_mpd = 0
    for feat in fetch_wpc_mpds():
        props = feat.get("properties", {}) or {}
        num = props.get("num", "")
        rings = [r for r in _geojson_rings(feat.get("geometry"))
                 if len(r) >= 3 and _ring_hits_extent(r, extent)]
        if not rings:
            continue
        for ring in rings:
            ax.add_patch(mpatches.Polygon(
                ring, closed=True, facecolor=MPD_COLOR, edgecolor="none",
                alpha=0.05, zorder=mpd_zorder, transform=ccrs.PlateCarree()))
            out = mpatches.Polygon(
                ring, closed=True, facecolor="none", edgecolor=MPD_COLOR,
                linewidth=2.2, linestyle="--", alpha=0.95,
                zorder=mpd_zorder + 0.02, transform=ccrs.PlateCarree())
            out.set_path_effects(stroke)
            ax.add_patch(out)
        # One 'MPD ###' tag per discussion, at the centroid of its largest piece.
        if label_mpds and num != "":
            try:
                cen = ShpPolygon(max(rings, key=lambda r: ShpPolygon(r).area)).centroid
                ax.text(cen.x, cen.y, f"MPD {num}", ha="center", va="center",
                        fontsize=8, fontweight="bold", color="white",
                        zorder=tag_zorder, transform=ccrs.PlateCarree(),
                        bbox=dict(boxstyle="round,pad=0.2", facecolor=MPD_COLOR,
                                  edgecolor="white", linewidth=0.8, alpha=0.9),
                        path_effects=[pe.withStroke(linewidth=1.5, foreground="black")])
            except Exception:
                pass
        n_mpd += 1
        handles.setdefault("WPC Mesoscale Precip Disc.", mpatches.Patch(
            facecolor=mcolors.to_rgba(MPD_COLOR, 0.10), edgecolor=MPD_COLOR,
            linewidth=2.0, linestyle="--", label="WPC Mesoscale Precip Disc."))

    log.info("WPC MPD overlay: %d mesoscale precip discussion(s) in view.", n_mpd)
    return {"mpds": n_mpd, "handles": list(handles.values())}


# ---------------------------------------------------------------------------
# Alert TEXT -- the identity + hazard wording that rides alongside the polygons,
# so a chart (or the terminal) can name the products it just drew: which office
# issued it, its VTEC event number, when it lapses, and what it warns about.
# Everything here is PURE over already-fetched alerts -- no network.
# ---------------------------------------------------------------------------
def alert_summaries(alerts, limit=None):
    """Drawn `alerts` ordered most-severe-first (the reverse of draw order), for
    a chart panel or terminal listing. Optionally capped at `limit`. The dicts
    are the same records draw_alerts consumes (see _alert_record)."""
    ordered = sorted(alerts or [], key=lambda a: (-a.get("rank", 10), a.get("event", "")))
    return ordered[:limit] if limit else ordered


def _clip(text, n):
    """`text` trimmed to n chars with an ellipsis, or '' if empty."""
    t = " ".join((text or "").split())
    return (t[: n - 1] + "…") if len(t) > n else t


def alert_id_line(a, *, with_office=False):
    """Headline row for one alert: event, product id and expiry --
    'Severe Thunderstorm Warning  KTWC SV.W #0070  til 05:15Z'."""
    bits = [a.get("event", "")]
    if a.get("id"):
        bits.append(a["id"])
    if with_office and a.get("sender"):
        bits.append(a["sender"])
    if a.get("expires"):
        bits.append(f"til {a['expires']}")
    return "  ·  ".join(b for b in bits if b)


def _extra_threats(a):
    """The alert's threat tags MINUS the ones its hazard wording already says --
    a Special Marine Warning for 'Waterspouts and wind gusts...' doesn't need a
    '[waterspout possible]' tag bolted on. An escalation (OBSERVED, CONSIDERABLE,
    CATASTROPHIC) is always kept: that's the part the prose usually buries."""
    haz = (a.get("hazard") or "").lower()
    keep = []
    for t in a.get("threats") or []:
        word, _, level = t.partition(" ")
        if level.strip() == "possible" and word.rstrip("s") in haz:
            continue
        keep.append(t)
    return keep


def alert_hazard_line(a, *, max_chars=None):
    """Detail row for one alert: the areas it covers and the hazard wording (plus
    any threat tag the wording doesn't already carry). '' when the product
    carries neither.

    `max_chars=None` (the default) returns the FULL text -- the chart panel wraps
    it to its column rather than truncating, so no warning reads as a stub. Pass
    a width for a single-line context, where the prose is protected: a long tag
    string must never squeeze the hazard down to 'Li… [damage considerable]'."""
    haz = a.get("hazard") or ""
    extra = _extra_threats(a)
    if extra:
        tags = f"[{', '.join(extra)}]"
        if max_chars:
            tags = _clip(tags, 34)
            room = max(int(max_chars * 0.6), max_chars - len(tags) - 1)
            haz = f"{_clip(haz, room)} {tags}" if haz else tags
        else:
            haz = f"{haz} {tags}" if haz else tags
    # HAZARD first, areas after: a zone product can name thirty counties, and
    # the wording is what the reader is after -- leading with the enumeration
    # buries it (and pushes it off the end of a single-line context).
    bits = []
    if haz:
        bits.append(_clip(haz, max_chars) if max_chars else haz)
    if a.get("areas"):
        bits.append(_clip(a["areas"], 30) if max_chars else a["areas"])
    return "  ·  ".join(bits)


def alert_short_id(a):
    """'KLZK #0013' -- issuing office + VTEC event number only, for a roll-up
    where the event name is already the group label. Falls back to the AWIPS id
    ('SPSTAE') for the VTEC-less products."""
    if a.get("office") and a.get("etn"):
        return f"{a['office']} #{a['etn']}"
    return a.get("id") or a.get("office") or "(no id)"


def group_alert_ids(alerts):
    """[(event, [short id, ...]), ...], most-severe-first -- the roll-up that
    lets a chart NAME every product it had no room to detail. A busy CONUS
    afternoon posts 150 alerts against the handful a panel can spell out; their
    counties are hopeless (thousands of names, and the polygons already say
    where), but their identifiers are not -- at ~11 characters each the whole
    field fits in a few lines.

    Ids are DEDUPED inside their group: one VTEC event is often filed as several
    alerts (an office splits its zones across segments), and 'KTAE #0010' three
    times running reads as an error rather than as coverage."""
    groups = {}
    for a in alert_summaries(alerts):        # severity order -> group order
        ids = groups.setdefault(a["event"], [])
        sid = alert_short_id(a)
        if sid not in ids:
            ids.append(sid)
    return list(groups.items())


def rollup_text(alerts, watches=(), *, prefix="also active"):
    """One flowed string naming every alert in `alerts` (and SPC watch in
    `watches`) by event group: 'also active -- Heat Advisory (15): KLZK #0013,
    KBMX #0006, ...  ·  Flood Advisory (9): ...'. '' when there's nothing."""
    bits = [f"{ev} ({len(ids)}): {', '.join(ids)}"
            for ev, ids in group_alert_ids(alerts)]
    ws = watch_summaries(watches)
    if ws:
        bits.append(f"SPC watches ({len(ws)}): "
                    + ", ".join(f"WW #{w['number']}" for w in ws))
    return f"{prefix} — " + "   ·   ".join(bits) if bits else ""


def print_alert_summaries(alerts, *, printer=print, limit=None):
    """Print a terminal block for the drawn alerts -- product id, issuing office,
    valid window and the full hazard wording, most severe first. Returns the
    number printed. Never raises."""
    try:
        items = alert_summaries(alerts, limit)
    except Exception as e:
        log.warning("Alert summary skipped (%s)", e)
        return 0
    if not items:
        printer("  (no active watches/warnings in view)")
        return 0
    for a in items:
        pid = a.get("id") or "(no VTEC id)"
        win = f"{a.get('onset', '')} - {a.get('expires', '')}".strip(" -")
        printer(f"  ▶ {a['event']}   {pid}"
                + (f"   [{a['action']}]" if a.get("action") else ""))
        printer(f"      {a.get('sender', '')}"
                + (f"   valid {win}" if win else ""))
        if a.get("areas"):
            printer(f"      Area: {_clip(a['areas'], 150)}")
        if a.get("hazard"):
            printer(f"      Hazard: {_clip(a['hazard'], 220)}")
        if a.get("threats"):
            printer(f"      Tags: {', '.join(a['threats'])}")
    extra = len(alerts) - len(items)
    if extra > 0:
        printer(f"  … +{extra} more not listed")
    return len(items)


def watch_summaries(watches):
    """SPC watch dicts (from draw_spc_watches' 'watches_info') ordered
    tornado-first, then by number."""
    return sorted(watches or [], key=lambda w: (w.get("type") != "TOR",
                                                w.get("number") or 0))


def print_watch_summaries(watches, *, printer=print):
    """Print a terminal block for the in-view SPC watches -- number, type, valid
    window and the watch's own max hail/gust parameters. Returns the count."""
    items = watch_summaries(watches)
    if not items:
        return 0
    for w in items:
        printer(f"  ▶ {w['label']}   WW #{w['number']}"
                + ("   PDS" if w.get("is_pds") else ""))
        win = f"{w.get('issued', '')} - {w.get('expires', '')}".strip(" -")
        printer(f"      valid {win}" if win else "      (no valid window)")
        if w.get("hazard"):
            printer(f"      Hazard: {w['hazard']}")
        if w.get("url"):
            printer(f"      {w['url']}")
    return len(items)


# ---------------------------------------------------------------------------
# Mesoscale-discussion TEXT -- fetch the raw product narrative (IEM nwstext) and
# distill a compact terminal summary (number, issuing center, valid window,
# 'Concerning', and the SUMMARY paragraph). The GeoJSON feeds carry only
# metadata, so the narrative needs one extra GET per discussion. Best-effort:
# these never raise, so a text hiccup can't blank the map that called them.
# ---------------------------------------------------------------------------
IEM_TEXT_URL = "https://mesonet.agron.iastate.edu/api/1/nwstext/{pid}"


def _feature_product_id(props):
    """The IEM text-product id for a discussion feature, across schema variants."""
    for k in ("product_id", "prod_id", "productid", "product"):
        v = props.get(k)
        if v:
            return str(v)
    return ""


def fetch_product_text(product_id, timeout=15):
    """Raw NWS text-product body for `product_id` (IEM nwstext API), or '' on any
    error / empty id. Pure network read -- never raises."""
    if not product_id:
        return ""
    try:
        r = requests.get(IEM_TEXT_URL.format(pid=product_id), timeout=timeout,
                         headers={"User-Agent": _UA})
        if r.status_code == 200:
            return r.text or ""
    except Exception as e:
        log.debug("product-text fetch failed for %s: %s", product_id, e)
    return ""


def _extract_summary(text):
    """The 'SUMMARY...' paragraph of a mesoscale discussion, whitespace-collapsed,
    or '' if none. Stops at the next blank line or the following '...' heading
    (e.g. 'DISCUSSION...')."""
    if not text:
        return ""
    import re
    m = re.search(r"SUMMARY\.\.\.(.*?)(?:\n\s*\n|\n[A-Z][A-Z ]+\.\.\.)", text,
                  re.S | re.I)
    if not m:
        return ""
    return " ".join(m.group(1).split())


def discussion_summaries(extent, *, fetch_text=True):
    """Active SPC MCDs + WPC MPDs intersecting `extent`, as compact summary dicts
    (ordered SPC then WPC) for the terminal / a chart panel:
        {kind, center, num, issued, expires, concerning, summary}
    `kind` is 'SPC MCD' or 'WPC MPD'. With fetch_text=False the SUMMARY paragraph
    is skipped (no per-discussion text GET). Never raises."""
    out = []
    for kind, center, feats in (
            ("SPC MCD", "SPC", fetch_spc_mcds()),
            ("WPC MPD", "WPC", fetch_wpc_mpds())):
        for feat in feats:
            rings = [r for r in _geojson_rings(feat.get("geometry"))
                     if len(r) >= 3 and _ring_hits_extent(r, extent)]
            if not rings:
                continue
            p = feat.get("properties", {}) or {}
            summary = ""
            if fetch_text:
                summary = _extract_summary(fetch_product_text(_feature_product_id(p)))
            out.append({
                "kind": kind, "center": center,
                "num": p.get("num", ""),
                "issued": _fmt_z(p.get("issue")),
                "expires": _fmt_z(p.get("expire")),
                "concerning": " ".join(str(p.get("concerning") or "").split()),
                "summary": summary,
            })
    return out


def print_discussion_summaries(extent, *, printer=print, fetch_text=True,
                               items=None):
    """Print a compact terminal summary block for every active SPC MCD / WPC MPD
    intersecting `extent`. Pass `items` (from discussion_summaries) to reuse an
    already-fetched list -- the narrative costs one GET per discussion, so a
    caller that already has them shouldn't pay twice. Returns the number
    printed. Never raises."""
    try:
        if items is None:
            items = discussion_summaries(extent, fetch_text=fetch_text)
    except Exception as e:
        log.warning("Discussion summary skipped (%s)", e)
        return 0
    if not items:
        printer("  (no active SPC/WPC mesoscale discussions in view)")
        return 0
    for d in items:
        valid = f"{d['issued']} - {d['expires']}".strip(" -")
        printer(f"  ▶ {d['kind']} #{d['num']}   valid {valid}".rstrip())
        if d["concerning"]:
            printer(f"      Concerning: {d['concerning']}")
        if d["summary"]:
            printer(f"      Summary: {d['summary']}")
    return len(items)
