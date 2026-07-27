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

Entry points:
    alerts, valid = fetch_active_alerts(extent)      # network
    n = draw_alerts(ax, alerts, extent)              # pure draw (no network)
    n, valid = draw_wwa_overlay(ax, extent)          # fetch + draw convenience
"""

import os
import json
import logging
from datetime import datetime, timezone
from concurrent.futures import ThreadPoolExecutor

import requests
import matplotlib.patches as mpatches
import matplotlib.patheffects as pe
import matplotlib.colors as mcolors
import cartopy.crs as ccrs
from shapely.geometry import Polygon as ShpPolygon
from shapely.ops import unary_union

log = logging.getLogger("wwa_overlay")

HERE = os.path.dirname(os.path.abspath(__file__))
ALERTS_URL = "https://api.weather.gov/alerts/active"
ZONE_URL = "https://api.weather.gov/zones"
# Persistent cache of resolved zone geometry. Forecast/county zones are static
# (NWS revises them a few times a year), so once a zone is fetched it never needs
# refetching -- the file just accumulates coverage across renders.
_ZONE_CACHE_FILE = os.path.join(HERE, "cache", "nws_zone_geom.json")
# NWS asks every client to send a descriptive User-Agent with contact info.
_UA = "FrostByte-WX/1.0 (weather map overlay; usmclane92@gmail.com)"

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
# Color scheme -- ported verbatim from state maps/ga_wx_old.py so the radar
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
STATEMENT_HATCH = "||"          # non-triad hatch: neither warning nor advisory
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
# Per-product styling -- mirrors the state WWA maps (state maps/*_wwa.py::
# _wwa_style) so a hazard reads identically on radar as on the state map:
#   * Flood family    -> dedicated GREEN shades; hatch GEOMETRY marks flash ('x')
#     vs. areal/river ('/'), density marks Warning vs. Watch.
#   * Tornado Warning -> vivid red, split out of the purple 'extreme' tier.
#   * Tropical (hurricane / tropical storm / storm surge) -> one magenta band.
#   * Everything else -> its decide_alert_color hue + a Warning/Watch/Advisory
#     tier hatch (diagonal / cross / dots) so the tier reads at a glance.
# ---------------------------------------------------------------------------
FLOOD_STYLES = {
    "Flash Flood Warning": ("#00441B", "xxx"),
    "Flood Warning":       ("#006D2C", "///"),
    "Flash Flood Watch":   ("#238B45", "xx"),
    "Flood Watch":         ("#41AB5D", "//"),
    "Flood Advisory":      ("#74C476", ".."),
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
        return ("#41AB5D", "//")
    return ("#74C476", "..")


def _tier_hatch(event):
    """Product-tier hatch: diagonal = Warning, cross = Watch, dots = Advisory."""
    e = event or ""
    if "Warning" in e:
        return "///"
    if "Watch" in e:
        return "xxx"
    if "Advisory" in e:
        return ".."
    return "||"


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
# Ported from the state WWA maps (state maps/*_wwa.py) so the CONUS/sector WWA
# product can carry them too -- here EXTENT-FILTERED but UNCLIPPED (the state
# maps clip each polygon to their state; a CONUS/sector chart keeps the whole
# polygon of anything that touches the view).
# ---------------------------------------------------------------------------
SPC_MCD_URL = "https://mesonet.agron.iastate.edu/api/1/nws/spc_mcd.geojson"
SPC_WATCH_URL = "https://mesonet.agron.iastate.edu/json/spcwatch.py"
MD_COLOR = "#B026FF"   # violet -- distinct from the WWA red/gold/blue palette

# WPC Mesoscale Precipitation Discussions -- the heavy-rain / flash-flood
# counterpart to the SPC MCDs, from the same IEM host. Drawn as dashed teal
# polygons with 'MPD ###' tags; teal reads as "water" and stays clear of the
# violet MCDs, the flood-green WWAs, and the cyan geography.
WPC_MPD_URL = "https://mesonet.agron.iastate.edu/api/1/nws/wpc_mpd.geojson"
MPD_COLOR = "#00E5B4"   # aqua-teal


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


# ---------------------------------------------------------------------------
# Fetch
# ---------------------------------------------------------------------------
def _geojson_rings(geom):
    """Exterior-ring [(lon, lat), ...] lists for a GeoJSON Polygon/MultiPolygon."""
    if not geom:
        return []
    t, c = geom.get("type"), geom.get("coordinates")
    if t == "Polygon" and c:
        return [c[0]]
    if t == "MultiPolygon" and c:
        return [poly[0] for poly in c if poly]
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


def _build_polygon_alerts(feats, extent, statements=True, tiers=None,
                          convective=None):
    """Polygon-carrying alerts from raw `feats` intersecting `extent`, as
    {event, severity, headline, color, rank, tag, rings:[[(lon,lat),...]]},
    sorted so severe paints last. `statements` picks which informational
    "... Statement" products ride along: True (default) keeps the Special /
    Marine Weather Statement, 'all' keeps every Statement product (including the
    Severe Weather Statement, which just restates a warning already drawn), False
    keeps none. `tiers` restricts to a tier tuple (see alert_tier) and
    `convective` to the thunderstorm-driven half (True) or the synoptic half
    (False); None keeps everything on either axis. Pure -- no network."""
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
        rings = _geojson_rings(f.get("geometry"))
        rings = [ring for ring in rings if _ring_hits_extent(ring, extent)]
        if not rings:
            continue
        alerts.append({
            "event": event,
            "severity": p.get("severity", "") or "",
            "headline": p.get("headline", "") or "",
            "color": decide_alert_color(event, p.get("severity", ""),
                                        p.get("headline", ""), p.get("description", "")),
            "rank": _SEVERITY_RANK.get(event, 10),
            "tag": _alert_tag(p),
            "rings": rings,
        })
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


def _load_zone_cache():
    global _zone_cache
    if _zone_cache is None:
        try:
            with open(_ZONE_CACHE_FILE) as f:
                _zone_cache = json.load(f)
        except Exception:
            _zone_cache = {}
    return _zone_cache


def _save_zone_cache():
    # Atomic write (temp file in the same dir + os.replace) so two GUI map jobs
    # rendering at once can't interleave into a half-written file -- a torn
    # nws_zone_geom.json would fail to parse next load and silently drop the whole
    # accumulated cache. os.replace is atomic on the same filesystem.
    try:
        d = os.path.dirname(_ZONE_CACHE_FILE)
        os.makedirs(d, exist_ok=True)
        tmp = f"{_ZONE_CACHE_FILE}.{os.getpid()}.tmp"
        with open(tmp, "w") as f:
            json.dump(_zone_cache, f)
        os.replace(tmp, _ZONE_CACHE_FILE)
    except Exception as e:
        log.debug("zone cache save skipped (%s)", e)
        try:
            os.remove(tmp)
        except Exception:
            pass


def _zone_type(zid):
    # UGC 3rd char: Z -> forecast zone, C -> county zone.
    return "county" if len(zid) >= 3 and zid[2] == "C" else "forecast"


def _resolve_zone_geoms(zone_ids, timeout=15):
    """{zone_id: [rings]} for the given UGC ids, filling any cache misses from
    the per-zone NWS endpoint in parallel. Only successful fetches are cached, so
    a transient failure simply retries next render."""
    cache = _load_zone_cache()
    missing = sorted({z for z in zone_ids if z not in cache})
    if missing:
        def _one(zid):
            try:
                r = requests.get(f"{ZONE_URL}/{_zone_type(zid)}/{zid}", timeout=timeout,
                                 headers={"User-Agent": _UA, "Accept": "application/geo+json"})
                if r.status_code == 200:
                    return zid, _geojson_rings(r.json().get("geometry"))
            except Exception:
                pass
            return zid, None
        got = 0
        with ThreadPoolExecutor(max_workers=12) as ex:
            for zid, rings in ex.map(_one, missing):
                if rings:
                    cache[zid] = rings
                    got += 1
        if got:
            _save_zone_cache()
            log.info("Resolved %d/%d new NWS zone geometries.", got, len(missing))
    return cache


def _shape_rings(geom):
    """Exterior rings of a shapely Polygon/MultiPolygon as [(lon,lat),...] lists."""
    if geom is None or geom.is_empty:
        return []
    if geom.geom_type == "Polygon":
        return [list(geom.exterior.coords)]
    if geom.geom_type in ("MultiPolygon", "GeometryCollection"):
        return [list(g.exterior.coords) for g in geom.geoms
                if getattr(g, "geom_type", "") == "Polygon"]
    return []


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
        if f.get("geometry") is not None:
            continue                              # polygon-carrying -> storm path
        p = f.get("properties", {}) or {}
        event = p.get("event", "") or ""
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
        ids.update(zids)
        per_alert.append((p, zids))
    if not per_alert:
        return []
    geoms = _resolve_zone_geoms(sorted(ids), timeout=min(timeout, 15))
    alerts = []
    for p, zids in per_alert:
        polys = []
        for zid in zids:
            for ring in geoms.get(zid, []):
                if len(ring) >= 3:
                    try:
                        polys.append(ShpPolygon(ring).buffer(0))   # heal self-intersections
                    except Exception:
                        pass
        if not polys:
            continue
        try:
            rings = _shape_rings(unary_union(polys))
        except Exception:
            rings = [list(pp.exterior.coords) for pp in polys]
        rings = [rr for rr in rings if _ring_hits_extent(rr, extent)]
        if not rings:
            continue
        event = p.get("event", "") or ""
        alerts.append({
            "event": event, "severity": p.get("severity", "") or "",
            "headline": p.get("headline", "") or "",
            "color": decide_alert_color(event, p.get("severity", ""),
                                        p.get("headline", ""), p.get("description", "")),
            "rank": _SEVERITY_RANK.get(event, 10), "tag": _alert_tag(p),
            "rings": rings, "zone": True,
        })
    return alerts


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
    alerts = _build_polygon_alerts(feats, extent, statements, tiers, convective)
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
    alerts.sort(key=lambda a: a["rank"])
    return alerts, valid


# ---------------------------------------------------------------------------
# Draw
# ---------------------------------------------------------------------------
def alert_legend_handles(alerts, limit=8):
    """Ordered (most-severe-first) legend Patches for pre-fetched `alerts`, plus
    the count of events beyond `limit`. Shared by draw_alerts' own legend and by
    callers that build ONE combined legend (e.g. the CONUS WWA product, which
    merges these with the SPC watch/MD handles)."""
    seen = {}
    for a in alerts:
        seen.setdefault(a["event"], wwa_style(a["event"], a["color"]))
    ordered = sorted(seen.items(), key=lambda kv: -_SEVERITY_RANK.get(kv[0], 10))
    handles = [mpatches.Patch(facecolor=mcolors.to_rgba(c, 0.35), edgecolor=c,
                              linewidth=2, hatch=h, label=ev,
                              linestyle="--" if _is_statement(ev) else "-")
               for ev, (c, h) in ordered[:limit]]
    return handles, max(0, len(ordered) - limit)


def _tag_polygon(ax, alert, color, extent, zorder):
    """Drop the alert's storm tag ('40 mph  1.00" hail') as a small chip at the
    centroid of its largest ring -- how the SPS's sub-severe gust/hail numbers get
    onto the map, since the product itself is just a polygon. Skipped when the
    centroid falls outside `extent`. Best-effort: never raises."""
    try:
        big = max(alert["rings"], key=lambda r: ShpPolygon(r).area)
        cen = ShpPolygon(big).centroid
        if extent:
            lon_min, lon_max, lat_min, lat_max = extent
            if not (lon_min <= cen.x <= lon_max and lat_min <= cen.y <= lat_max):
                return
        ax.text(cen.x, cen.y, alert["tag"], ha="center", va="center",
                fontsize=7, fontweight="bold", color="black", zorder=zorder,
                transform=ccrs.PlateCarree(),
                bbox=dict(boxstyle="round,pad=0.18", facecolor=color,
                          edgecolor="black", linewidth=0.8, alpha=0.9))
    except Exception:
        pass


def draw_alerts(ax, alerts, extent=None, *, legend=True, zorder=6.0,
                accent="#00BFFF", label_statements=True):
    """Draw pre-fetched `alerts` onto PlateCarree axis `ax`: a translucent fill
    plus a bold outline (black-stroked so it reads over both dark bed and bright
    echoes), highest-severity last. Statements (SPS/MWS) draw DASHED at a lighter
    fill and, with label_statements, carry a chip with their storm tag ("40 mph"),
    so they stay visibly a notch below the solid warning boxes. Adds a compact
    hazard legend unless legend=False. Returns the number of alerts drawn. Pure
    draw -- no network."""
    if not alerts:
        return 0
    stroke = [pe.withStroke(linewidth=4.2, foreground="black")]
    seen = {}                                       # event -> (color, hatch), for legend
    for a in alerts:
        color, hatch = wwa_style(a["event"], a["color"])
        seen.setdefault(a["event"], (color, hatch))
        # Zone-based winter/cold areas are broad, so draw them lighter and
        # thinner -- a backdrop under the tight, bold storm-based warning boxes.
        # Statements sit between the two: real storm polygons, but informational.
        is_zone = a.get("zone")
        is_stmt = _is_statement(a["event"])
        fill_a = 0.09 if is_zone else (0.11 if is_stmt else 0.14)
        lw = 1.7 if is_zone else (2.0 if is_stmt else 2.4)
        ls = STATEMENT_DASH if is_stmt else "-"
        for ring in a["rings"]:
            ax.add_patch(mpatches.Polygon(
                ring, closed=True, facecolor=color, edgecolor="none",
                alpha=fill_a, zorder=zorder, transform=ccrs.PlateCarree()))
            outline = mpatches.Polygon(
                ring, closed=True, facecolor="none", edgecolor=color,
                linewidth=lw, alpha=0.96, zorder=zorder + 0.02, hatch=hatch,
                linestyle=ls, transform=ccrs.PlateCarree())
            outline.set_path_effects(stroke)
            ax.add_patch(outline)
        if label_statements and is_stmt and a.get("tag"):
            _tag_polygon(ax, a, color, extent, zorder + 0.06)

    if legend and seen:
        handles, extra = alert_legend_handles(alerts)
        leg = ax.legend(handles=handles, loc="lower left", fontsize=8,
                        title=f"Active Hazards{f'  (+{extra} more)' if extra > 0 else ''}",
                        framealpha=0.82, facecolor="#0b1016", edgecolor=accent,
                        labelcolor="white", borderpad=0.6)
        if leg:
            leg.set_zorder(50)                      # above roads/cities/shields
            leg.get_title().set_color("white")
            leg.get_title().set_fontsize(9)
            leg.get_title().set_fontweight("bold")
    return len(alerts)


def draw_wwa_overlay(ax, extent, *, timeout=15, legend=True, winter=True,
                     accent="#00BFFF", statements=True, tiers=None,
                     convective=None):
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
        n = draw_alerts(ax, alerts, extent, legend=legend, accent=accent)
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
def draw_spc_watches(ax, extent, *, watch_zorder=6.2):
    """Fetch + draw active SPC watches (parallelogram outlines) onto PlateCarree
    axis `ax`, filtered to `extent` (lon_min, lon_max, lat_min, lat_max) but NOT
    clipped -- a box that touches the view is drawn whole. Returns
    {'watches': n, 'handles': [Patch, ...]} so the caller can fold the legend
    entries into a combined 'Active Hazards' legend. Never raises: on any failure
    it logs and returns what it managed to draw."""
    stroke = [pe.withStroke(linewidth=3.6, foreground="black")]
    handles = {}                                    # label -> Patch (dedup)
    n_watch = 0
    for feat in fetch_spc_watches():
        props = feat.get("properties", {}) or {}
        color, label = _watch_style(props)
        drew = False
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
            drew = True
        if drew:
            n_watch += 1
            handles.setdefault(label, mpatches.Patch(
                facecolor=mcolors.to_rgba(color, 0.15), edgecolor=color,
                linewidth=2.2, label=label))
    log.info("SPC watches: %d in view.", n_watch)
    return {"watches": n_watch, "handles": list(handles.values())}


def draw_spc_mcds(ax, extent, *, md_zorder=6.4, label_mds=True):
    """Fetch + draw active SPC Mesoscale Discussions (dashed violet polygons with
    'MD ###' tags) onto PlateCarree axis `ax`, filtered to `extent` but NOT
    clipped. The severe-convective counterpart to the teal WPC MPDs; both are the
    content of the dedicated Mesoscale Discussions chart. Returns
    {'mds': n, 'handles': [Patch, ...]}. Never raises."""
    stroke = [pe.withStroke(linewidth=3.6, foreground="black")]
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
                        zorder=md_zorder + 0.1, transform=ccrs.PlateCarree(),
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


def draw_wpc_mpds(ax, extent, *, mpd_zorder=6.3, label_mpds=True):
    """Fetch + draw active WPC Mesoscale Precipitation Discussions (dashed teal
    polygons with 'MPD ###' tags) onto PlateCarree axis `ax`, filtered to `extent`
    (lon_min, lon_max, lat_min, lat_max) but NOT clipped -- a polygon that touches
    the view is drawn whole. These are WPC's heavy-rain / flash-flood counterpart
    to the violet SPC MCDs. Returns {'mpds': n, 'handles': [Patch, ...]} so the
    caller can fold the legend entry into one combined 'Active Hazards' legend.
    Never raises: on any failure it logs and returns what it managed to draw."""
    stroke = [pe.withStroke(linewidth=3.6, foreground="black")]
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
                        zorder=mpd_zorder + 0.1, transform=ccrs.PlateCarree(),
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


def _fmt_z(iso):
    """'HH:MMZ' from an ISO8601 UTC timestamp, or '' if unparseable."""
    if not iso:
        return ""
    try:
        s = str(iso).replace("Z", "+00:00")
        return datetime.fromisoformat(s).astimezone(timezone.utc).strftime("%H:%MZ")
    except Exception:
        return ""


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


def print_discussion_summaries(extent, *, printer=print, fetch_text=True):
    """Print a compact terminal summary block for every active SPC MCD / WPC MPD
    intersecting `extent`. Returns the number printed. Never raises."""
    try:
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
