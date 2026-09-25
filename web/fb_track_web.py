#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""
FrostByte interactive track map — the bridge between a tropical spaghetti run
and the browser-side viewer (gui_web/track_viewer.html).

Why this exists
---------------
A spaghetti plot's whole job is to show disagreement, and the moment it does
its job the forecaster wants to take it apart: which line is the GFS, what does
the map look like without the ensemble mass, where exactly does HWRF put the
center at 72 h. None of that is possible in a PNG. Toggling a model off is the
single most-wanted thing on a spaghetti plot and the one thing a picture cannot
do.

So a track run ALSO drops a self-contained HTML file next to the PNG: the same
tracks, redrawn in the browser with a clickable legend, a hover readout of
tau / position / intensity at every point, and pan and zoom.

Geography
---------
The coastline comes from fb_pickmap_geo via fb_web_assets — one
copy of the polylines serves the picker and every track map. The frame is plain
equirectangular, which is what the picker uses and what a basin-scale track map
wants; no projection library reaches the browser.

Contract
--------
    import fb_track_web
    html = fb_track_web.emit(out_dir, basename, meta=..., tracks=[...],
                             history=..., official=..., cone=..., png_name=...)

Tracks are built with `track()`, which takes the same dict shape the tropical
products already carry internally ({'lat', 'lon', 'fhr', 'vmax', 'mslp'}), so a
product hands over what it already has.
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

import fb_web_assets

logger = logging.getLogger(__name__)

try:
    import fb_paths
    _BASE_DIR = fb_paths.BASE_DIR
except Exception:                                   # standalone / test import
    _BASE_DIR = _fb_sources.ROOT

TEMPLATE = os.path.join(_BASE_DIR, "gui_web", "track_viewer.html")
PLACEHOLDER = "__FB_TRACK_DATA__"
COAST_TOKEN = "__FB_COAST_JS__"

# Saffir-Simpson fills, straight off tropical_atl.get_category_color so a dot
# on the interactive map is the color the figure gave that same point.
CATEGORY_COLORS = [
    (34,  "#00BFFF", "TD"),
    (64,  "#00FA9A", "TS"),
    (83,  "#FFD700", "Cat 1"),
    (96,  "#FFA500", "Cat 2"),
    (113, "#FF4500", "Cat 3"),
    (137, "#DA70D6", "Cat 4"),
    (999, "#000000", "Cat 5"),
]


def category(vmax_kt):
    """(color, label) for an intensity in knots, or (None, None) if unknown."""
    v = fb_web_assets.num(vmax_kt, 1)
    if v is None:
        return None, None
    for cap, color, label in CATEGORY_COLORS:
        if v < cap:
            return color, label
    return CATEGORY_COLORS[-1][1], CATEGORY_COLORS[-1][2]


# ---------------------------------------------------------------------------
def _unwrap(lons):
    """Put a track in one continuous longitude frame.

    A West Pacific track crosses the dateline and ATCF stores E-lon as
    (E - 360), so a raw draw stretches a line clear across the map — the same
    ~360 degree jump tropical_atl normalizes before it draws the cone. Each
    step is pulled to within 180 degrees of the previous one, which keeps a
    track continuous without deciding on a global frame."""
    out, prev = [], None
    for v in lons:
        if v is None:
            out.append(None)
            continue
        if prev is not None:
            while v - prev > 180:
                v -= 360
            while prev - v > 180:
                v += 360
        out.append(v)
        prev = v
    return out


def track(key, label, group, data, color="#00BFFF", width=1.6, dash=None,
          init=None):
    """One model's track.

    `data` is the dict the tropical products already build:
    {'lat', 'lon', 'fhr', 'vmax', 'mslp'} of equal-length sequences. Points
    with no position are dropped — the viewer draws and hit-tests without
    guarding every element, and a track is a line through places it actually
    forecast."""
    lat = fb_web_assets.col((data or {}).get("lat"), 3)
    lon = fb_web_assets.col((data or {}).get("lon"), 3)
    fhr = fb_web_assets.col((data or {}).get("fhr"), 1)
    vmax = fb_web_assets.col((data or {}).get("vmax"), 1)
    mslp = fb_web_assets.col((data or {}).get("mslp"), 1)

    n = min(len(lat), len(lon))
    keep = [i for i in range(n) if lat[i] is not None and lon[i] is not None]

    def pick(seq):
        return [seq[i] if i < len(seq) else None for i in keep]

    return {"key": key, "label": label, "group": group, "color": color,
            "width": float(width), "dash": list(dash) if dash else None,
            "init": init,
            "lat": [lat[i] for i in keep],
            "lon": _unwrap([lon[i] for i in keep]),
            "fhr": pick(fhr), "vmax": pick(vmax), "mslp": pick(mslp)}


def group(key, label, color, kind="model"):
    """A legend group. `kind` is 'model' (each track gets its own chip) or
    'ensemble' (the whole group is one chip — 51 EPS chips is not a legend)."""
    return {"key": key, "label": label, "color": color, "kind": kind}


def _frame(tracks, history, official, pad=2.0):
    """The lon/lat box every drawn thing fits inside, with a margin. The viewer
    zooms and pans inside this, so it is the map's world — computed here rather
    than in JS so an empty or single-point run still produces a sane box."""
    lons, lats = [], []
    for t in tracks or []:
        lons += [v for v in t["lon"] if v is not None]
        lats += [v for v in t["lat"] if v is not None]
    for extra in (history, official):
        if extra:
            lons += [v for v in extra.get("lon") or [] if v is not None]
            lats += [v for v in extra.get("lat") or [] if v is not None]
    if not lons or not lats:
        return [-100.0, -20.0, 5.0, 45.0]           # a plain Atlantic window
    lo0, lo1 = min(lons) - pad, max(lons) + pad
    la0, la1 = min(lats) - pad, max(lats) + pad
    # A storm that has barely moved would otherwise open on a box a few tenths
    # of a degree wide, which reads as a rendering fault rather than a tight
    # forecast.
    if lo1 - lo0 < 6:
        c = (lo0 + lo1) / 2
        lo0, lo1 = c - 3, c + 3
    if la1 - la0 < 6:
        c = (la0 + la1) / 2
        la0, la1 = c - 3, c + 3
    return [round(lo0, 3), round(lo1, 3), round(la0, 3), round(la1, 3)]


def _hazard_wire(hazards):
    """Watch/warning areas -> the viewer's wire shape.

    In: [{'event', 'color', 'marine', 'geom': shapely}] — the list
    fetch_and_plot_wwa builds while it paints the PNG: zone-resolved land
    fills, the MARINE zone areas the PNG deliberately does not paint (an
    opaque ocean fill would bury the chart; the viewer's fills are
    translucent and toggleable, which is where they belong), and NHC's
    breakpoint segments. Out: rings (exterior + holes, drawn evenodd so a
    hole stays a hole) for areas, polylines for breakpoint lines, 3-decimal
    coords. None when nothing survives."""
    out = []
    for h in hazards or []:
        g = (h or {}).get("geom")
        gt = getattr(g, "geom_type", "")
        entry = {"event": str(h.get("event", "")),
                 "color": str(h.get("color", "#FF00FF")),
                 "marine": bool(h.get("marine"))}
        try:
            if gt in ("LineString", "MultiLineString"):
                lines = [g] if gt == "LineString" else list(g.geoms)
                entry["lines"] = [
                    [[round(float(x), 3), round(float(y), 3)]
                     for x, y in ln.coords]
                    for ln in lines if len(ln.coords) >= 2]
                if not entry["lines"]:
                    continue
            elif gt in ("Polygon", "MultiPolygon", "GeometryCollection"):
                polys = ([g] if gt == "Polygon" else
                         [p for p in g.geoms
                          if getattr(p, "geom_type", "") == "Polygon"])
                rings = []
                for p in polys:
                    for ring in [p.exterior] + list(p.interiors):
                        pts = [[round(float(x), 3), round(float(y), 3)]
                               for x, y in ring.coords]
                        if len(pts) >= 4:
                            rings.append(pts)
                if not rings:
                    continue
                entry["rings"] = rings
            else:
                continue
        except Exception:                                     # noqa: BLE001
            continue
        out.append(entry)
    return out or None


def build_payload(meta, tracks, groups=None, history=None, official=None,
                  cone=None, png_name=None, hazards=None):
    """Assemble the JSON payload the viewer reads.

    meta     : dict — title, subtitle, storm_id, storm_name, stamp, generated
    tracks   : [track(...)] — the guidance
    groups   : [group(...)] — legend grouping; inferred from the tracks if None
    history  : {'lat','lon','vmax'} best-track history behind the fix
    official : {'lat','lon','fhr','vmax','mslp'} the official forecast
    cone     : [[lon, lat], ...] forecast cone polygon
    hazards  : _hazard_wire output — watch/warning fills and breakpoint lines
    """
    tracks = [t for t in (tracks or []) if t["lat"]]

    def _line(d, nd=3):
        if not d:
            return None
        lat = fb_web_assets.col(d.get("lat"), nd)
        lon = fb_web_assets.col(d.get("lon"), nd)
        n = min(len(lat), len(lon))
        keep = [i for i in range(n) if lat[i] is not None and lon[i] is not None]
        if not keep:
            return None
        out = {"lat": [lat[i] for i in keep],
               "lon": _unwrap([lon[i] for i in keep])}
        for extra in ("fhr", "vmax", "mslp"):
            vals = fb_web_assets.col(d.get(extra), 1)
            if vals:
                out[extra] = [vals[i] if i < len(vals) else None for i in keep]
        return out

    hist = _line(history)
    offl = _line(official)

    if groups is None:
        seen, groups = {}, []
        for t in tracks:
            if t["group"] in seen:
                continue
            seen[t["group"]] = 1
            groups.append(group(t["group"], t["group"].title(), t["color"]))

    poly = None
    if cone:
        pts = [[fb_web_assets.num(p[0], 3), fb_web_assets.num(p[1], 3)]
               for p in cone if p is not None and len(p) >= 2]
        pts = [p for p in pts if p[0] is not None and p[1] is not None]
        if len(pts) >= 3:
            poly = pts

    return fb_web_assets.clean({
        "meta": dict(meta or {}),
        "frame": _frame(tracks, hist, offl),
        "groups": groups,
        "tracks": tracks,
        "history": hist,
        "official": offl,
        "cone": poly,
        "hazards": hazards,
        "categories": [{"max": c, "color": col, "label": lab}
                       for c, col, lab in CATEGORY_COLORS],
        "png": png_name,
    })


def write_viewer(payload, out_path, template=None):
    """Bake `payload`, the shared core and the coastline into the template."""
    return fb_web_assets.bake(
        template or TEMPLATE, out_path, payload, PLACEHOLDER,
        assets={COAST_TOKEN: fb_web_assets.coastline_js()})


def emit(out_dir, basename, **kwargs):
    """Build the payload and write `<out_dir>/<basename>.html`. Returns the
    path, and prints the marker the GUI's job runner scrapes."""
    payload = build_payload(**kwargs)
    out_path = os.path.join(out_dir, f"{basename}.html")
    write_viewer(payload, out_path)
    logger.info("Interactive track map written to: %s", out_path)
    print(f"🌐 Interactive: {out_path}", flush=True)
    return out_path


# ---------------------------------------------------------------------------
# Product adapter
#
# tropical_atl / tropical_epac / tropical_wpac each carry their own copy of
# create_plot with an identical signature, so the export lives HERE and each
# basin calls it in one line. Three pasted copies of this would drift the
# moment one basin's legend or cone changed — the thing that already happened
# to those modules once (see the .pre_epac_port backups).
# ---------------------------------------------------------------------------
def _official_track(fc):
    """The official forecast, in the {'lat','lon','fhr','vmax','mslp'} shape
    build_payload's `_line` reads. None when there is nothing drawable.

    TWO SHAPES, and getting this wrong is silent. What every basin actually
    hands over is a DICT OF PARALLEL SEQUENCES —

        {'lat': ndarray, 'lon': ndarray, 'fhr': ndarray, ...}

    which is what create_plot itself indexes (`cone_fc['lat']`) and what
    build_consensus_forecast returns. This used to read it as a LIST OF
    PER-TAU DICTS and filter with `isinstance(f, dict)`; iterating a dict
    yields its KEYS, no key is a dict, so the filter came back empty and
    `official` was None on every viewer this module has ever written — in
    every basin, including the JTWC cone product, whose whole subject is
    the official track. Nothing raised: the toolbar just had an Official
    button lit over an overlay that was never in the payload.

    The list-of-dicts branch stays, because it costs three lines and the
    next caller may well be shaped that way. Key names are forgiven on both
    roads (fhr/tau, vmax/wind, mslp/pres) — that part was always right.
    """
    if not fc:
        return None

    def _pick(get, *names):
        for n in names:
            v = get(n)
            if v is not None:
                return v
        return None

    try:
        if isinstance(fc, dict):
            got = {"lat": fc.get("lat"), "lon": fc.get("lon"),
                   "fhr": _pick(fc.get, "fhr", "tau"),
                   "vmax": _pick(fc.get, "vmax", "wind"),
                   "mslp": _pick(fc.get, "mslp", "pres")}
            return got if got["lat"] is not None and got["lon"] is not None \
                else None
        rows = [f for f in fc if isinstance(f, dict)]
        if not rows:
            return None
        return {
            "lat": [f.get("lat") for f in rows],
            "lon": [f.get("lon") for f in rows],
            "fhr": [_pick(f.get, "fhr", "tau") for f in rows],
            "vmax": [_pick(f.get, "vmax", "wind") for f in rows],
            "mslp": [_pick(f.get, "mslp", "pres") for f in rows],
        }
    except Exception:                                         # noqa: BLE001
        # A shape neither road understands costs the overlay, never the
        # export: the PNG is already saved and reported by the time this runs.
        return None


def emit_from_product(tracks, colors, png_path, storm_id, storm_name,
                      title_suffix, official_forecast=None, obs_lats=None,
                      obs_lons=None, obs_vmax=None, is_ensemble=False,
                      ensemble_name=None, cone_lons=None, cone_lats=None,
                      out_dir=None, stamp=None, hazards=None):
    """Emit a viewer from what create_plot already has in hand.

    Colors match the figure exactly: the map walks tab20 in `tracks` order, so
    the same index gives the same hue and a model is the color the forecaster
    just saw on the PNG. Ensemble members are the exception — the figure colors
    those by MSLP along the line, which a legend chip cannot represent, so they
    travel as one muted group and keep their per-point intensity in the hover
    readout instead.
    """
    import matplotlib.colors as mcolors

    group_key = ((ensemble_name or "ensemble").lower().replace(" ", "_")
                 if is_ensemble else "deterministic")
    out = []
    for i, (model, tr) in enumerate((tracks or {}).items()):
        try:
            color = ("#7f8fa6" if is_ensemble
                     else mcolors.to_hex(colors[i % len(colors)]))
        except Exception:                                     # noqa: BLE001
            color = "#00BFFF"
        out.append(track(str(model).lower().replace(" ", "_"), str(model),
                         group_key, tr, color=color,
                         width=1.2 if is_ensemble else 2.0,
                         init=(tr or {}).get("init")))

    groups = [group(group_key,
                    (ensemble_name or "Ensemble") if is_ensemble else "Deterministic",
                    "#7f8fa6" if is_ensemble else "#00BFFF",
                    "ensemble" if is_ensemble else "model")]

    history = None
    if obs_lats is not None and obs_lons is not None and len(obs_lats):
        history = {"lat": obs_lats, "lon": obs_lons, "vmax": obs_vmax}

    official = _official_track(official_forecast)

    cone = None
    if cone_lons is not None and cone_lats is not None:
        try:
            cone = [[float(a), float(b)] for a, b in zip(cone_lons, cone_lats)]
        except Exception:                                     # noqa: BLE001
            cone = None

    base = os.path.splitext(os.path.basename(png_path))[0]
    return emit(
        out_dir or os.path.dirname(png_path) or ".", base,
        meta={"title": f"{storm_name} ({storm_id}) — {title_suffix}",
              "subtitle": (f"{len(out)} tracks"
                           + (f" · {ensemble_name}" if ensemble_name else "")),
              "storm_id": storm_id, "storm_name": storm_name,
              "stamp": stamp or "", "slug": base},
        tracks=out, groups=groups, history=history, official=official,
        cone=cone, png_name=os.path.basename(png_path),
        hazards=_hazard_wire(hazards))
