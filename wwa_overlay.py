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

Zone-based products (most winter/heat watches & advisories) carry no geometry in
the alerts feed -- they reference UGC zones -- so they're skipped here; resolving
those needs the NWS zone shapefile, a separate follow-up.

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

# Winter/cold WWAs are ZONE-based (no polygon in the alerts feed -- they list
# forecast/county zones), so they're fetched + resolved separately from the
# storm-based warnings. This is the winter suite the radar overlay adds.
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

# Draw order: higher rank paints last (on top), so a Tornado Warning is never
# buried under a Flood Advisory sharing the same ground. Winter/cold WWAs rank
# below the convective warnings (they're broad zone areas, drawn as a backdrop).
_SEVERITY_RANK = {
    "Tornado Warning": 100, "Extreme Wind Warning": 95, "Tsunami Warning": 95,
    "Severe Thunderstorm Warning": 80, "Snow Squall Warning": 78,
    "Flash Flood Warning": 70, "Special Marine Warning": 60,
    "Dust Storm Warning": 55, "Flood Warning": 40, "Flood Advisory": 20,
    # winter / cold (below convective)
    "Blizzard Warning": 52, "Ice Storm Warning": 50, "Winter Storm Warning": 45,
    "Lake Effect Snow Warning": 44, "Freezing Rain Advisory": 36,
    "Winter Weather Advisory": 34, "Blizzard Watch": 32, "Winter Storm Watch": 30,
    "Lake Effect Snow Watch": 29, "Lake Effect Snow Advisory": 28,
    "Extreme Cold Warning": 27, "Wind Chill Warning": 26, "Hard Freeze Warning": 24,
    "Freeze Warning": 22, "Wind Chill Advisory": 18, "Cold Weather Advisory": 16,
    "Freeze Watch": 15, "Hard Freeze Watch": 15, "Frost Advisory": 14,
}


def decide_alert_color(event, severity, headline="", description=""):
    """Map an NWS alert to its display color (FrostByte GA-map convention)."""
    event = event or ""; headline = headline or ""; description = description or ""
    is_fire = ("Fire" in event or "Red Flag" in event
               or "Fire Danger" in headline or "Fire Danger" in description)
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


def fetch_active_alerts(extent, timeout=15, events=None, include_statements=False):
    """Return (alerts, valid_str) for active NWS alerts with polygon geometry
    intersecting `extent` (lon_min, lon_max, lat_min, lat_max). Each alert is
    {event, severity, headline, color, rank, rings:[[(lon,lat),...]]}. `events`
    optionally restricts to a comma-joined NWS event list (lighter payload).
    Informational "... Statement" products (Special/Marine/Severe Weather
    Statement) are dropped unless include_statements=True -- they aren't WWAs and
    would just add gray boxes. Raises on network error -- callers wrap this."""
    params = {"status": "actual", "message_type": "alert"}
    if events:
        params["event"] = ",".join(events)
    r = requests.get(ALERTS_URL, params=params, timeout=timeout,
                     headers={"User-Agent": _UA, "Accept": "application/geo+json"})
    r.raise_for_status()
    feats = r.json().get("features", [])
    alerts = []
    for f in feats:
        p = f.get("properties", {}) or {}
        event = p.get("event", "") or ""
        if not include_statements and event.endswith("Statement"):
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
            "rings": rings,
        })
    alerts.sort(key=lambda a: a["rank"])           # low rank first -> severe on top
    valid = datetime.now(timezone.utc).strftime("%H:%M UTC")
    return alerts, valid


# ---------------------------------------------------------------------------
# Zone-based alerts (winter/cold): resolve UGC forecast/county zones to geometry
# via the per-zone endpoint (the /zones list endpoint drops geometry), cached to
# disk since zone shapes are static.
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
    try:
        os.makedirs(os.path.dirname(_ZONE_CACHE_FILE), exist_ok=True)
        with open(_ZONE_CACHE_FILE, "w") as f:
            json.dump(_zone_cache, f)
    except Exception as e:
        log.debug("zone cache save skipped (%s)", e)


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


def fetch_zone_alerts(extent, timeout=20, events=None):
    """Return the zone-based (winter/cold) alerts intersecting `extent`. Each
    alert's affected forecast/county zones are resolved to geometry and UNIONED
    (so the warning area shows as one clean boundary, not a mesh of county lines).
    Raises on the alerts fetch -- callers wrap this."""
    events = events or WINTER_ZONE_EVENTS
    r = requests.get(ALERTS_URL, timeout=timeout,
                     params={"status": "actual", "message_type": "alert",
                             "event": ",".join(events)},
                     headers={"User-Agent": _UA, "Accept": "application/geo+json"})
    r.raise_for_status()
    per_alert, ids = [], set()
    for f in r.json().get("features", []):
        if f.get("geometry") is not None:
            continue                              # polygon-carrying -> storm path
        p = f.get("properties", {}) or {}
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
            "rank": _SEVERITY_RANK.get(event, 10), "rings": rings, "zone": True,
        })
    return alerts


def fetch_alerts(extent, timeout=15, winter=True):
    """Merged (storm-based polygon + optional winter/cold zone-based) alerts for
    `extent`, sorted so severe paints last. Returns (alerts, valid_str). The
    storm-based fetch's failure propagates; winter is best-effort (logged, then
    skipped) so a zone-endpoint hiccup never blanks the convective warnings."""
    alerts, valid = fetch_active_alerts(extent, timeout=timeout)
    if winter:
        try:
            alerts = alerts + fetch_zone_alerts(extent, timeout=max(timeout, 20))
        except Exception as e:
            log.warning("Winter zone alerts skipped (%s)", e)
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
                              linewidth=2, hatch=h, label=ev)
               for ev, (c, h) in ordered[:limit]]
    return handles, max(0, len(ordered) - limit)


def draw_alerts(ax, alerts, extent=None, *, legend=True, zorder=6.0,
                accent="#00BFFF"):
    """Draw pre-fetched `alerts` onto PlateCarree axis `ax`: a translucent fill
    plus a bold outline (black-stroked so it reads over both dark bed and bright
    echoes), highest-severity last. Adds a compact hazard legend unless
    legend=False. Returns the number of alerts drawn. Pure draw -- no network."""
    if not alerts:
        return 0
    stroke = [pe.withStroke(linewidth=4.2, foreground="black")]
    seen = {}                                       # event -> (color, hatch), for legend
    for a in alerts:
        color, hatch = wwa_style(a["event"], a["color"])
        seen.setdefault(a["event"], (color, hatch))
        # Zone-based winter/cold areas are broad, so draw them lighter and
        # thinner -- a backdrop under the tight, bold storm-based warning boxes.
        is_zone = a.get("zone")
        fill_a = 0.09 if is_zone else 0.14
        lw = 1.7 if is_zone else 2.4
        for ring in a["rings"]:
            ax.add_patch(mpatches.Polygon(
                ring, closed=True, facecolor=color, edgecolor="none",
                alpha=fill_a, zorder=zorder, transform=ccrs.PlateCarree()))
            outline = mpatches.Polygon(
                ring, closed=True, facecolor="none", edgecolor=color,
                linewidth=lw, alpha=0.96, zorder=zorder + 0.02, hatch=hatch,
                transform=ccrs.PlateCarree())
            outline.set_path_effects(stroke)
            ax.add_patch(outline)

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
                     accent="#00BFFF"):
    """Fetch + draw in one call (storm-based + optional winter/cold zone-based).
    Returns (n_drawn, valid_str). Never raises: on any failure it logs and
    returns (0, None) so the host map still renders."""
    try:
        alerts, valid = fetch_alerts(extent, timeout=timeout, winter=winter)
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
# SPC watches + Mesoscale Discussions -- draw (for the CONUS/sector WWA product)
# ---------------------------------------------------------------------------
def draw_spc_overlays(ax, extent, *, watch_zorder=6.2, md_zorder=6.4,
                      label_mds=True):
    """Fetch + draw active SPC watches (parallelogram outlines) and Mesoscale
    Discussions (dashed violet polygons with 'MD ###' tags) onto PlateCarree
    axis `ax`, filtered to `extent` (lon_min, lon_max, lat_min, lat_max) but NOT
    clipped -- a polygon that touches the view is drawn whole. Returns
    {'watches': n, 'mds': n, 'handles': [Patch, ...]} so the caller can fold the
    legend entries into one combined 'Active Hazards' legend. Never raises: on
    any failure it logs and returns what it managed to draw."""
    stroke = [pe.withStroke(linewidth=3.6, foreground="black")]
    handles = {}                                    # label -> Patch (dedup)

    # --- SPC watches (parallelogram boxes) ---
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

    # --- SPC Mesoscale Discussions (dashed violet polygons + 'MD ###' tags) ---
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

    log.info("SPC overlays: %d watch(es), %d mesoscale discussion(s) in view.",
             n_watch, n_md)
    return {"watches": n_watch, "mds": n_md, "handles": list(handles.values())}
