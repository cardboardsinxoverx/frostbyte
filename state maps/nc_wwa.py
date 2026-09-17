#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""Standalone North Carolina WWA map (NWS Watches / Warnings / Advisories).

Split out of nc_wx.py so the main NC surface map isn't overloaded. Reuses
the exact FrostByte NC base map via nc_wx.build_nc_base_map and draws ONLY
the active NWS alert polygons on top. Keeps the reactive header banner (flips to
"TORNADO WARNING" red mode, etc.) that used to live on the main map.

Run:
    .venv-1/bin/python nc_wwa.py                    # convective hazards
    .venv-1/bin/python nc_wwa.py --non-convective   # synoptic watches + warnings
    .venv-1/bin/python nc_wwa.py --advisories       # advisories only
"""
import os
import sys
import logging

# Make sibling modules (nc_wx, city_cards) importable no matter the CWD.
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from nc_wx import (build_nc_base_map, load_nws_zone_lookup, get_nws_alerts,
                       decide_alert_color, determine_headline, save_frostbyte_figure,
                       outline_legend, load_json_cache, save_json_cache,
                       get_north_carolina_polygon, add_radar_stack_with_colorbars,
                       ALERT_CACHE_DURATION, HEADER_ACCENT)
import nc_wx as base        # _label_alert_polygon reads base.MAP_EXTENT; without this the
                            # NameError was caught by its own handler and every hazard
                            # chip was quietly dropped from the map.

import requests
import matplotlib.patches as mpatches
import matplotlib.colors as mcolors
import matplotlib.patheffects as pe
import cartopy.crs as ccrs
from datetime import datetime
from shapely.geometry import Polygon as ShpPolygon
import fb_statekey                    # the key band under the map

# SPC watches (keyless, from IEM -- same host the METAR/radar feeds use):
# parallelogram boxes. Mesoscale discussions (SPC MCDs / WPC MPDs) now live on
# the dedicated Mesoscale Discussions chart (weather_maps.py `md`), not here.
SPC_WATCH_URL = "https://mesonet.agron.iastate.edu/json/spcwatch.py"


def _geojson_rings(geom):
    """Exterior-ring coordinate lists for a GeoJSON Polygon / MultiPolygon."""
    if not geom:
        return []
    t = geom.get('type')
    c = geom.get('coordinates')
    if t == 'Polygon' and c:
        return [c[0]]
    if t == 'MultiPolygon' and c:
        return [poly[0] for poly in c if poly]
    return []


def fetch_spc_watches():
    """Active SPC watches (parallelogram boxes) from IEM. Returns [] on error."""
    try:
        r = requests.get(SPC_WATCH_URL, timeout=15)
        if r.status_code == 200:
            return r.json().get('features', [])
    except Exception as e:
        logging.warning(f"SPC watch fetch failed: {e}")
    return []


def _watch_style(props):
    """(color, legend label) for an SPC watch, robust to the exact schema:
    prefer a 'type' field (TOR/SVR), else scan the properties for keywords."""
    t = str(props.get('type', '')).upper()
    if t == 'TOR' or 'TORNADO' in t:
        return '#FF0000', 'Tornado Watch (SPC)'
    if t == 'SVR' or 'SEVERE' in t:
        return '#FF9900', 'Svr T-storm Watch (SPC)'
    blob = ' '.join(str(v) for v in props.values()).upper()
    if 'TORNADO' in blob:
        return '#FF0000', 'Tornado Watch (SPC)'
    if 'SEVERE' in blob or 'SVR' in blob:
        return '#FF9900', 'Svr T-storm Watch (SPC)'
    return '#FF8C00', 'SPC Watch'


# --- Flood-family GREEN palette -------------------------------------------------
# Every flood WWA renders in a dedicated green family (kept clear of the storm
# red/gold and winter blue palettes). Within the family the SHADE darkens and the
# HATCH changes with the product so the four flood tiers never read alike:
#   hatch GEOMETRY  -> flash ('x') vs. areal / river ('/') flooding
#   hatch DENSITY + darker shade -> Warning (denser/darker) vs. Watch
FLOOD_STYLES = {
    "Flash Flood Warning": ("#00441B", "xxx"),  # darkest green, dense cross  (most urgent)
    "Flood Warning":       ("#006D2C", "///"),  # deep green,    dense diagonal
    "Flash Flood Watch":   ("#238B45", None),   # mid green,     NO hatch (watch)
    "Flood Watch":         ("#41AB5D", None),   # lighter green, NO hatch (watch)
    "Flood Advisory":      ("#74C476", None),   # pale green,    NO hatch (advisory)
}


def _flood_style(event):
    """(color, hatch) for a flood-family event, else None for non-flood events.

    Exact products match FLOOD_STYLES; any other flood product (Coastal Flood,
    River Flood, ...) still lands in the green family via a coarse warn/watch/
    advisory bucket."""
    if not event or "Flood" not in event:
        return None
    if event in FLOOD_STYLES:
        return FLOOD_STYLES[event]
    if "Warning" in event:
        return ("#006D2C", "///")
    if "Watch" in event:
        return ("#41AB5D", None)
    return ("#74C476", None)


# Tropical-cyclone wind hazards (hurricane / tropical storm / storm surge) share
# ONE magenta band; the tier hatch below splits warning vs. watch. Kept clear of
# the severe-storm reds and the purple "extreme" tier so a tropical product never
# reads as a thunderstorm.
TROPICAL_COLOR = "#FF00FF"

# --- Statement products (SPS / MWS) --------------------------------------------
# The Special Weather Statement is the sub-severe heads-up -- "a strong
# thunderstorm will impact ...", 40-50 mph gusts and pea hail, plus snow squalls,
# dense fog and gusty winds. It isn't part of the Warning/Watch/Advisory triad,
# but it ships the same storm-based polygon a warning does, so it belongs on this
# map. The Marine Weather Statement is its over-water counterpart. Both get their
# own CHARTREUSE band -- nowhere near the severe-thunderstorm dark red (#A50000),
# the tornado red or the SPC watch orange -- and draw DASHED (see the plot loop),
# so a statement can never be read as a severe warning at a glance. Matches the
# shared wwa_overlay.STATEMENT_COLORS the radar/CONUS charts use.
STATEMENT_COLORS = {
    "Special Weather Statement": "#7FFF00",   # chartreuse
    "Marine Weather Statement":  "#00FF7F",   # spring green (marine sibling)
}
STATEMENT_HATCH = None          # no hatch: the dashed outline is the cue


def _is_statement(event):
    """True for the statement products this map styles (SPS / MWS)."""
    return (event or "") in STATEMENT_COLORS


# --- Product TIERS -------------------------------------------------------------
# Watches + warnings are the actionable hazards; advisories (plus the non-triad
# alerts like Air Quality) are the broad, low-urgency tier. The two ride SEPARATE
# maps (bare run vs. --advisories), because together the sprawling advisory areas
# bury the tight storm boxes. The SPS/MWS statements group with the WATCHES AND
# WARNINGS: a strong-storm SPS is the sub-severe rung right below a Severe
# Thunderstorm Warning, so it belongs beside the warning boxes. Mirrors
# wwa_overlay.alert_tier, the shared source of truth the CONUS/radar charts use.
TIER_WARNING, TIER_WATCH, TIER_ADVISORY, TIER_STATEMENT = (
    "warning", "watch", "advisory", "statement")
WATCH_WARN_TIERS = (TIER_WARNING, TIER_WATCH, TIER_STATEMENT)
ADVISORY_TIERS = (TIER_ADVISORY,)


def _alert_tier(event):
    """'warning' | 'watch' | 'statement' | 'advisory' for an NWS event name."""
    e = event or ""
    if _is_statement(e):
        return TIER_STATEMENT
    if e.endswith("Warning"):
        return TIER_WARNING
    if e.endswith("Watch"):
        return TIER_WATCH
    return TIER_ADVISORY


# --- CONVECTIVE vs NON-CONVECTIVE ----------------------------------------------
# The second split axis: thunderstorm-driven, short-fused, storm-based products
# (what you watch radar for) vs. the broad synoptic hazards (winter, heat/cold,
# wind, fog, fire, marine, tropical, coastal). Flash flooding rides with
# convection -- same storm, same timescale; areal/river/coastal flooding is
# hydrology and stays non-convective. There is no convective ADVISORY: NWS has
# no "Severe Thunderstorm Advisory" -- the sub-severe convective rung is the SPS
# (a Statement), so the advisory tier is non-convective by construction.
# Mirrors wwa_overlay.is_convective.
CONVECTIVE_EVENTS = {
    "Tornado Warning", "Tornado Watch",
    "Severe Thunderstorm Warning", "Severe Thunderstorm Watch",
    "Special Marine Warning",          # thunderstorm over water
    "Snow Squall Warning",             # convective snow band, short-fused polygon
    "Flash Flood Warning", "Flash Flood Watch",
    "Dust Storm Warning",              # haboob = convective outflow
}


def _is_convective(alert):
    """True if this alert is a thunderstorm-driven hazard.

    Statements need more than the name: NWS files BOTH the strong-thunderstorm
    SPS and the non-convective one (dense fog, gusty winds) under the same
    "Special Weather Statement" event. The convective one is issued as its own
    storm-based POLYGON, the other by UGC zone -- and get_nws_alerts resolves
    zone products through the UGC lookup, flagging them 'zone'."""
    event = alert.get("event", "") or ""
    if _is_statement(event):
        return not alert.get("zone")
    return event in CONVECTIVE_EVENTS


def _tier_hatch(event):
    """Product-tier hatch: diagonal for a WARNING, nothing for anything else.
    Texturing the other tiers made a county-wide watch or a state-sized advisory
    read as loud as the storm-based warning inside it; colour and fill place
    them, and a statement additionally draws dashed. Mirrors
    wwa_overlay._tier_hatch."""
    return "///" if "Warning" in (event or "") else None


def _wwa_style(event, base_color):
    """Final (color, hatch) for an alert polygon, layered on decide_alert_color:
      * Flood family    -> green shade + flash/areal hatch (FLOOD_STYLES).
      * Tornado Warning -> its own vivid red, split out of the purple 'extreme'
        tier it otherwise shares with hurricane / tsunami warnings.
      * Tropical (hurricane / tropical storm / storm surge) -> one magenta band.
    Every other event keeps its base color; all non-flood events pick up the
    Warning/Watch/Advisory tier hatch."""
    event = event or ""
    fstyle = _flood_style(event)
    if fstyle:
        return fstyle
    if _is_statement(event):
        return STATEMENT_COLORS[event], STATEMENT_HATCH
    hatch = _tier_hatch(event)
    if event == "Tornado Warning":
        return "#FF0000", hatch
    if event == "Tornado Watch":
        return "#FFFF00", hatch          # NWS yellow -- splits it from the severe-storm red
    if "Hurricane" in event or "Tropical Storm" in event or "Storm Surge" in event:
        return TROPICAL_COLOR, hatch
    return base_color, hatch


# --- Making the polygon FINDABLE ------------------------------------------------
# Color alone loses on this map: the flood family is green and it draws over a
# green MRMS reflectivity field, so a Flash Flood Warning's dark green box can sit
# invisible on top of the very echoes that caused it. Two fixes, neither of which
# touches the palette above:
#   1. a BLACK CASING under the rim (path effect) -- a hard edge reads over bright
#      echo, white terrain and dark ocean alike, whatever hue the product owns;
#   2. a NAME CHIP on the polygon itself, so you don't have to match a texture
#      against the legend swatch to know what you're looking at.
HAZARD_LABEL_ZORDER = 32        # above the city cards (30/31) -- the hazard wins

# Long product names ride two lines so the chip stays inside a storm-sized box.
_LABEL_WRAP = {
    "Flash Flood Warning": "FLASH FLOOD\nWARNING",
    "Flood Warning": "FLOOD\nWARNING",
    "Flash Flood Watch": "FLASH FLOOD\nWATCH",
    "Flood Watch": "FLOOD\nWATCH",
    "Flood Advisory": "FLOOD\nADVISORY",
    "Severe Thunderstorm Warning": "SEVERE\nT-STORM WARNING",
    "Severe Thunderstorm Watch": "SEVERE\nT-STORM WATCH",
    "Special Weather Statement": "SPECIAL WEATHER\nSTATEMENT",
    "Marine Weather Statement": "MARINE WEATHER\nSTATEMENT",
    "Special Marine Warning": "SPECIAL MARINE\nWARNING",
}


def _label_text(event):
    """Chip wording for an event: two lines for the long products, else caps."""
    return _LABEL_WRAP.get(event, (event or "HAZARD").upper())


def _ink(color):
    """Black or white text, whichever holds up on `color` (sRGB luminance)."""
    r, g, b = mcolors.to_rgb(color)
    return 'black' if (0.299 * r + 0.587 * g + 0.114 * b) > 0.55 else 'white'


def _label_alert_polygon(ax, rings, event, color, clip_patch=None, placed=None):
    """Drop a name chip on the biggest of `rings` so the hazard is findable
    without decoding the legend.

    The chip rides just ABOVE the polygon's top edge (the way the SPC watch boxes
    carry their 'WW ###'), because a storm-based warning is often no bigger than
    the label -- centering it would hide the very box it's pointing at. It falls
    below the polygon, then inside it (representative_point, which is guaranteed
    interior even on a crescent-shaped warning), when the top edge is against the
    map frame. Chips that would stack get nudged clear. Never raises."""
    try:
        polys = []
        for ring in rings:
            if len(ring) < 3:
                continue
            p = ShpPolygon(ring)
            if not p.is_valid:
                p = p.buffer(0)
            if not p.is_empty and p.area > 0:
                polys.append(p)
        if not polys:
            return
        big = max(polys, key=lambda p: p.area)
        minx, miny, maxx, maxy = big.bounds
        lon_min, lon_max, lat_min, lat_max = getattr(
            base, 'MAP_EXTENT', [minx - 1, maxx + 1, miny - 1, maxy + 1])
        # Every offset below is a FRACTION of the map's own span, not a fixed
        # number of degrees: a chip is a fixed size on the page, so what it
        # covers in degrees depends on the state. Fractions keep the spacing
        # identical from Louisiana's 5.7-deg window to North Carolina's 9.6.
        dlon, dlat = lon_max - lon_min, lat_max - lat_min
        pad, step, margin = 0.018 * dlat, 0.061 * dlat, 0.08 * dlat
        x, y, va = (minx + maxx) / 2, maxy + pad, 'bottom'
        if y > lat_max - margin:                    # no room above -> hang it below
            x, y, va, step = (minx + maxx) / 2, miny - pad, 'top', -step
        if va == 'top' and y < lat_min + margin:    # nor below -> sit inside it
            pt = big.representative_point()
            x, y, va, step = pt.x, pt.y, 'center', -abs(step)
        x = min(max(x, lon_min + 0.074 * dlon),     # keep the chip off the frame
                lon_max - 0.074 * dlon)
        if placed is not None:
            # At most two steps clear of an existing chip, then place it anyway:
            # a label that keeps walking to find room ends up naming empty ground
            # nowhere near its own polygon, which is worse than a slight overlap.
            for _ in range(2):
                if not any(abs(x - px) < 0.098 * dlon and abs(y - py) < 0.054 * dlat
                           for px, py in placed):
                    break
                y += step
            placed.append((x, y))
        txt = ax.text(x, y, _label_text(event), ha='center', va=va,
                      fontsize=7.5, fontweight='bold', color=_ink(color),
                      linespacing=1.15, zorder=HAZARD_LABEL_ZORDER,
                      transform=ccrs.PlateCarree(),
                      bbox=dict(boxstyle="round,pad=0.28", facecolor=color,
                                edgecolor='black', linewidth=1.1, alpha=0.93))
        txt.set_path_effects([pe.withStroke(linewidth=2.0, foreground='black')]
                             if _ink(color) == 'white' else
                             [pe.withStroke(linewidth=2.0, foreground='white')])
        if clip_patch:
            txt.set_clip_path(clip_patch)
    except Exception as e:
        logging.warning(f"Hazard label skipped ({event}): {e}")


def _clip_polygon_to_pa(poly_coords, al_poly):
    """Return a list of NC-only exterior rings for one alert polygon, clipped to
    the North Carolina boundary. [] if the polygon doesn't touch AL. This is what keeps
    multi-state alerts (issued for NC + neighbors) from bleeding across the border
    on the WWA map -- only the North Carolina slice is drawn."""
    if al_poly is None:
        return [poly_coords]
    try:
        p = ShpPolygon(poly_coords)
        if not p.is_valid:
            p = p.buffer(0)
        inter = p.intersection(al_poly)
        if inter.is_empty:
            return []
        if inter.geom_type == 'Polygon':
            geoms = [inter]
        elif inter.geom_type in ('MultiPolygon', 'GeometryCollection'):
            geoms = list(inter.geoms)
        else:
            geoms = []
        return [list(g.exterior.coords) for g in geoms
                if getattr(g, 'geom_type', '') == 'Polygon' and not g.is_empty]
    except Exception:
        return [poly_coords]


def generate_nc_wwa_map(kind='conv'):
    """Render ONE slice of the North Carolina hazard picture:
        kind='conv'     -> the thunderstorm hazards: tornado / severe tstorm
                           watches + warnings, flash flood, snow squall, special
                           marine, dust storm, and the storm-based Special /
                           Marine Weather Statements, plus the SPC watch boxes.
                           Every tier -- no convective ADVISORY product exists.
        kind='nonconv'  -> synoptic watches + warnings: winter, heat and cold,
                           wind, fire, marine, tropical, coastal.
        kind='advisory' -> the advisory tier (all non-convective).
    Same base map, radar stack and clipping in every case -- only the alert set,
    the banner/badge and the output name change."""
    advisory = (kind == 'advisory')
    conv = (kind == 'conv')
    print("\n" + "=" * 40)
    kind_label = {'conv': 'CONVECTIVE HAZARDS',
                  'nonconv': 'NON-CONVECTIVE WATCHES / WARNINGS',
                  'advisory': 'ADVISORIES'}[kind]
    print(f" ⚠  NORTH CAROLINA {kind_label} MAP ")
    print("=" * 40)

    now = datetime.now().strftime('%Y-%m-%d %I:%M %p')

    # --- Fetch alerts first. SHORT 2-min cache (ALERT_CACHE_DURATION), NOT the
    #     1-hour CACHE_DURATION_SECONDS: warnings are short-fused, so this map must
    #     stay near-live or it'll show expired warnings / miss brand-new ones. ---
    print("• Fetching NWS alerts...", flush=True)
    nws_zone_lookup = load_nws_zone_lookup(state="NC")
    cached_alerts = load_json_cache("alerts_nc_cache.json", ALERT_CACHE_DURATION)
    alerts = cached_alerts if cached_alerts else get_nws_alerts('NC', nws_zone_lookup)
    if alerts and not cached_alerts:
        save_json_cache("alerts_nc_cache.json", alerts)
    # Recompute display colors on every render (incl. cache-loaded) so color
    # tweaks aren't frozen into the (2-min) cache.
    for a in alerts:
        a['color'] = decide_alert_color(a.get('event', ''), a.get('severity', ''),
                                        a.get('headline', ''))
    # Split the tiers: this map carries ONE of them (the shared 2-min alert
    # cache above holds every active alert, so both maps ride the same fetch).
    # Convective chart takes every tier (no convective advisory exists); the
    # other two are the non-convective half, split warn/watch vs. advisory.
    tiers = None if conv else (ADVISORY_TIERS if advisory else WATCH_WARN_TIERS)
    alerts = [a for a in alerts
              if (tiers is None or _alert_tier(a.get('event', '')) in tiers)
              and _is_convective(a) is conv]
    print(f"  {len(alerts)} active {kind_label.lower()} polygon(s).")

    # --- State outline + SPC watch boxes, fetched BEFORE the banner. A watch
    #     that clips the state belongs in the headline even when the NWS feed
    #     carries no county watch for it (an SPC box can overlap a state whose
    #     counties aren't in the watch), and the drawing loops below reuse both
    #     rather than fetching twice. ---
    al_poly = get_north_carolina_polygon()
    spc_watches = []
    if conv:
        print("• Fetching SPC watches...", flush=True)
        spc_watches = fetch_spc_watches()
    banner_alerts = list(alerts)
    for _feat in spc_watches:
        _wcolor, _wlabel = _watch_style(_feat.get('properties', {}) or {})
        if any(_clip_polygon_to_pa(_ring, al_poly)
               for _ring in _geojson_rings(_feat.get('geometry'))):
            banner_alerts.append({'event': 'Tornado Watch' if 'Tornado' in _wlabel
                                   else 'Severe Thunderstorm Watch'})

    # --- Reactive banner (same logic the main map used to carry) ---
    head_title, head_bg, head_text = determine_headline(banner_alerts, None)
    if head_bg == HEADER_ACCENT:   # default cyan / no priority event -> tier title
        head_title = {
            'conv': "North Carolina · Convective Watches, Warnings & Statements",
            'nonconv': "North Carolina · Non-Convective Watches & Warnings",
            'advisory': "North Carolina · Advisories"}[kind]

    print("• Building FrostByte NC base map...", flush=True)
    fig, ax, clip_patch = build_nc_base_map(
        head_title, f"NWS Active Alerts · Generated: {now}",
        header_bg=head_bg, header_text=head_text,
        right_badge={'conv': "WWA", 'nonconv': "SYN", 'advisory': "ADV"}[kind],
        # Interstate shields ride at 5.5 -- ABOVE the alert fills/hatches (5.0-5.25)
        # so the highway reference reads through a hazard, but still UNDER the
        # non-state gray veil (6.5) so out-of-state shields stay dimmed.
        shield_zorder=5.5, key_rows=fb_statekey.WWA_ROWS)

    # --- Live radar + left-margin reflectivity colorbars (the same winterized
    #     MRMS stack the main NC surface map carries). Radar paints at zorder 3.5:
    #     UNDER the non-NC gray veil AND under the alert polygons (zorder 5+), so
    #     it shows what's actually falling without ever upstaging the hazards. The
    #     four colorbars (Rain / Frz Rain / Ice-Sleet / Snow) go down the left
    #     margin, outside the map frame, clear of the "Active Hazards" legend. ---
    print("• Overlaying MRMS radar + colorbars...", flush=True)
    radar_valid = add_radar_stack_with_colorbars(fig, ax, clip_patch)
    print(f"  radar valid {radar_valid} UTC." if radar_valid
          else "  radar: no echoes / unavailable.")

    # --- Plot alert polygons, CLIPPED TO NORTH CAROLINA (fill + hatched border). Only
    #     the NC slice of any multi-state alert is drawn, so no other states'
    #     WWAs appear. Opacity is bumped vs. the old main-map overlay since alerts
    #     are the whole point of this map. ---
    print("• Plotting alert polygons (NC-clipped)...", flush=True)
    alert_handles = {}
    label_spots = []                                # chip anti-collision (see _label_alert_polygon)
    fl_alert_count = 0
    for alert in alerts:
        try:
            event_name = alert.get('event', 'Unknown')
            base_color = alert.get('color', '#808080')
            # Per-product WWA styling (see _wwa_style): flood greens, tornado/tropical
            # color splits, and a Warning/Watch/Advisory tier hatch for everything else.
            base_color, hatch = _wwa_style(event_name, base_color)
            # Statements draw dashed at a lighter fill -- informational, a notch
            # below the solid watch/warning boxes.
            is_stmt = _is_statement(event_name)
            is_warn = _alert_tier(event_name) == TIER_WARNING
            # A warning is the thing in effect right now: heaviest fill, thickest
            # rim. Zone-wide watches/advisories stay lighter so they read as the
            # backdrop the storm-based boxes sit on.
            fill_a = 0.18 if is_stmt else (0.32 if is_warn else 0.24)
            lw = 2.6 if is_stmt else (3.6 if is_warn else 3.0)
            ls = (0, (6, 3)) if is_stmt else '-'
            # Casing under the rim so the hazard's edge survives bright radar
            # echo, white terrain and the dark ocean alike. A WARNING gets the
            # full black-then-white sandwich -- the flood family is green and it
            # draws over green reflectivity, so a dark-green rim needs the white
            # ring between it and the echo or the box vanishes into the storm
            # that caused it. Lesser tiers take the black casing only; they're
            # broad areas and shouldn't out-shout the box inside them.
            casing = [pe.withStroke(linewidth=lw + 3.6, foreground='black')]
            if is_warn:
                casing.append(pe.withStroke(linewidth=lw + 1.8, foreground='white'))
            drew_any = False
            drew_rings = []
            for poly_coords in alert.get('polygons', []):
                for fl_ring in _clip_polygon_to_pa(poly_coords, al_poly):
                    if len(fl_ring) < 3:
                        continue
                    p_fill = mpatches.Polygon(fl_ring, closed=True, facecolor=base_color,
                                              edgecolor='none', alpha=fill_a, zorder=5,
                                              transform=ccrs.PlateCarree())
                    ax.add_patch(p_fill)
                    p_hatch = mpatches.Polygon(fl_ring, closed=True, facecolor='none',
                                               edgecolor=base_color, linewidth=lw, alpha=1.0,
                                               hatch=hatch, zorder=5.01, linestyle=ls,
                                               transform=ccrs.PlateCarree())
                    p_hatch.set_path_effects(casing)
                    ax.add_patch(p_hatch)
                    if clip_patch:
                        p_fill.set_clip_path(clip_patch)
                        p_hatch.set_clip_path(clip_patch)
                    drew_rings.append(fl_ring)
                    drew_any = True
            if drew_any:
                # Name chip on the polygon: what it is, where it is, no legend
                # round-trip. Only the state-clipped rings get one, so a chip can
                # never land on the slice of the alert that isn't drawn.
                _label_alert_polygon(ax, drew_rings, event_name, base_color,
                                     clip_patch, label_spots)
                # The plate below the map lists what actually DREW -- an alert
                # whose zones all fell outside the state resolves fine but has
                # no business in this state's product list.
                alert['_drew'] = True
                fl_alert_count += 1
                if event_name not in alert_handles:
                    alert_handles[event_name] = mpatches.Patch(
                        facecolor=mcolors.to_rgba(base_color, 0.3), edgecolor=base_color,
                        linewidth=2, hatch=hatch, label=event_name,
                        linestyle='--' if is_stmt else '-')
        except Exception as e:
            logging.warning(f"Failed to plot alert polygon: {e}")
    print(f"  {fl_alert_count} alert(s) with North Carolina coverage.")

    # --- SPC watches (parallelogram boxes). WFO county-based watches
    #     already arrive via the NWS alerts feed above; this adds the
    #     SPC-issued watch OUTLINE, NC-clipped so no out-of-state area
    #     shows. Mesoscale discussions live on the `md` chart now. ---
    # SPC watches are convective by definition -- convective map only. They were
    # fetched above, before the banner, so the headline could see them.

    n_watch = 0
    for feat in spc_watches:
        props = feat.get('properties', {}) or {}
        color, label = _watch_style(props)
        drew = False
        for ring in _geojson_rings(feat.get('geometry')):
            for fl_ring in _clip_polygon_to_pa(ring, al_poly):
                if len(fl_ring) < 3:
                    continue
                fill = mpatches.Polygon(fl_ring, closed=True, facecolor=color,
                                        edgecolor='none', alpha=0.10, zorder=5.2,
                                        transform=ccrs.PlateCarree())
                ax.add_patch(fill)
                box = mpatches.Polygon(fl_ring, closed=True, facecolor='none',
                                       edgecolor=color, linewidth=3.0, alpha=0.95,
                                       zorder=5.25, transform=ccrs.PlateCarree())
                ax.add_patch(box)
                if clip_patch:
                    fill.set_clip_path(clip_patch)
                    box.set_clip_path(clip_patch)
                drew = True
        if drew:
            n_watch += 1
            if label not in alert_handles:
                alert_handles[label] = mpatches.Patch(
                    facecolor=mcolors.to_rgba(color, 0.15), edgecolor=color,
                    linewidth=2.2, label=label)
    if not advisory:
        print(f"  {n_watch} SPC watch(es) over NC.")

    # --- All-clear banner (the message, not a key -- it stays on the map) ---
    if not alert_handles:
        ax.text(0.5, 0.5, {'conv': "No Active Convective\nWatches or Warnings",
                           'nonconv': "No Active Non-Convective\nWatches or Warnings",
                           'advisory': "No Active\nAdvisories"}[kind],
                transform=ax.transAxes, ha='center', va='center', fontsize=20,
                fontweight='bold', color='white', zorder=100,
                bbox=dict(boxstyle="round,pad=0.6", facecolor='#006400',
                          edgecolor='white', linewidth=2, alpha=0.92),
                path_effects=[pe.withStroke(linewidth=3, foreground='black')])

    # --- Key band under the map ---
    # The base-layer swatch rides in the band whether or not there are hazards
    # above it. It used to fall back to a plate in a corner of the state on the
    # quiet days, which is most days -- so the corner the band was built to free
    # was occupied nearly all the time anyway. On a quiet day the band now
    # carries the one entry, and the title follows suit: "Active Hazards" over a
    # lone Urban Area swatch would be naming the wrong thing.
    key_handles = sorted(alert_handles.values(), key=lambda x: x.get_label())
    key_handles.append(mpatches.Patch(facecolor='#111111', edgecolor='#555555',
                                      lw=0.6, alpha=0.55, label='Urban Area'))
    fb_statekey.draw_key_bands(fig, ax, [
        fb_statekey.KeySpec(key_handles,
                            title="Active Hazards" if alert_handles else "Map Key",
                            rows=fb_statekey.WWA_ROWS[0], fontsize=8.5,
                            labelcolor='black', title_color='red',
                            edgecolor='red', stroke=None),
    ], accent='red', outline=lambda l: outline_legend(l, accent='red'))
    # ^ upper-right, NOT the helper's lower-right default: this map's own
    #   legend already owns the lower-right corner and the watermark owns the
    #   lower-left. Upper-right is veiled neighbour / open water on this frame;
    #   PA and AL make the same move to upper-LEFT, where their clear corner is.

    # --- Hazard-list plate, composited BENEATH the map (state_hazard_panel):
    #     the digest with full hazard wording on the convective chart, an index
    #     by issuing office on the two synoptic ones. Best-effort -- the plate
    #     can never cost the map its render. ---
    try:
        import state_hazard_panel as _hazard_panel
        _watch_rows = []
        for _feat in spc_watches:
            _p = _feat.get('properties', {}) or {}
            if any(_clip_polygon_to_pa(_r, al_poly)
                   for _r in _geojson_rings(_feat.get('geometry'))):
                _watch_rows.append({'label': _watch_style(_p)[1],
                                    'number': _p.get('number', ''),
                                    'hazard': ''})
        _panel_block = _hazard_panel.build_block(
            [a for a in alerts if a.get('_drew')], kind=kind,
                                                 watches=_watch_rows,
                                                 state="North Carolina")
    except Exception as _e:
        logging.warning(f"Hazard plate skipped: {_e}")
        _panel_block = None

    print("• Saving...", flush=True)
    save_frostbyte_figure(fig, {'conv': "nc_wwa_alerts",
                                'nonconv': "nc_wwanc_alerts",
                                'advisory': "nc_wwaadv_alerts"}[kind], panel=_panel_block)
    print(f"✅ {kind_label.title()} map complete.\n")


if __name__ == "__main__":
    # Bare run = the convective map; --non-convective and --advisories render
    # the other two slices (see generate_nc_wwa_map).
    _args = sys.argv[1:]
    _kind = ('advisory' if '--advisories' in _args
             else 'nonconv' if ('--non-convective' in _args
                                or '--nonconvective' in _args)
             else 'conv')
    try:
        generate_nc_wwa_map(_kind)
    except KeyboardInterrupt:
        logging.info("WWA map canceled by user.")
        raise SystemExit(130)
    except Exception as e:
        logging.error(f"WWA map failed: {e}", exc_info=True)
        print(f"--- WWA MAP ERROR: {e} ---")
        # Exit nonzero: the launcher reads 0 as "Completed successfully", and
        # the batch and rota lanes would log a map that was never drawn as a
        # clean run.
        raise SystemExit(1)
